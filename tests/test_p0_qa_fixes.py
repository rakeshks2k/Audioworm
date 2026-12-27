"""Regression tests for Phase P0 QA fixes (BUG-02 through BUG-07, BUG-13/14/16)."""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from app.core.audio_store import export_audio_slice
from app.core.generator import _generation_worker
from app.core.storage import BookStorage, ChapterInput
from app.core.translator import NllbTranslator
from app.core.zonos3_engine import Zonos3Engine


def test_bug02_falsy_zero_strengths_preserved_in_worker(tmp_path: Path) -> None:
    """accent_strength=0.0 and emotion_strength=0.0 must not turn into 1.0."""
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Zero Strength Book",
        "Tester",
        4,
        [ChapterInput("Ch 1", "Hello world.", 2)],
        language="en_us",
    )
    store.prepare_generation(
        book_id,
        voice="zonos_savannah",
        speed=1.0,
        accent="british",
        accent_strength=0.0,
        emotion="happy",
        emotion_strength=0.0,
    )
    seen: list[tuple[float, float]] = []

    class _FakeEngine:
        sample_rate = 24000
        resolved_backend = "cpu"
        last_synth_stats = None

        def synthesize(self, text: str, **kwargs):
            seen.append(
                (float(kwargs["accent_strength"]), float(kwargs["emotion_strength"]))
            )
            return np.zeros(2400, dtype=np.float32)

        def close(self) -> None:
            pass

    q: queue.Queue = queue.Queue()
    _generation_worker(
        str(store.root_dir),
        book_id,
        str(tmp_path),
        "zonos3",
        q,
        threading.Event(),
        threading.Event(),
        engine_override=_FakeEngine(),
    )
    assert seen
    assert seen[0] == (0.0, 0.0)


def test_bug03_and_bug07_translator_decode_cap_and_cpu_vmap_fallback() -> None:
    """max_decoding_length respects up to 512 and clears stale use_vmap on CPU fallback."""
    calls: list[dict] = []

    class _FakeCT2:
        def __init__(self, fail_first: bool = False) -> None:
            self.fail_first = fail_first

        def translate_batch(self, batch_inputs, **kwargs):
            calls.append(dict(kwargs))
            if self.fail_first:
                self.fail_first = False
                raise RuntimeError("CUDA OOM")
            return [SimpleNamespace(hypotheses=[["eng_Latn", "hello"]])]

    # BUG-03: cap allows up to 512 (not silently clamped to 256)
    tr = object.__new__(NllbTranslator)
    tr.resolved_device = "cpu"
    tr._active_vmap_script = None
    tr._translator = _FakeCT2(fail_first=False)
    tr._ensure_translator_for_target = lambda _tgt: None  # type: ignore[method-assign]
    tr._decode_pieces = lambda pieces, _tgt: " ".join(pieces)  # type: ignore[method-assign]

    tr._run_ct2_batch([["a"]], "eng_Latn", beam_size=1, max_decoding_length=420)
    assert calls[-1]["max_decoding_length"] == 420

    # BUG-07: CUDA -> CPU fallback dropping vmap must drop use_vmap kwarg before retry
    calls.clear()
    tr.resolved_device = "cuda"
    tr._active_vmap_script = "Knda"
    tr._translator = _FakeCT2(fail_first=True)

    def _fake_fallback() -> None:
        tr.resolved_device = "cpu"
        tr._active_vmap_script = None

    tr._fallback_to_cpu = _fake_fallback  # type: ignore[method-assign]
    tr._run_ct2_batch([["a"]], "kan_Knda", beam_size=1, max_decoding_length=300)
    assert len(calls) == 2
    assert calls[0].get("use_vmap") is True
    assert "use_vmap" not in calls[1]


def test_bug04_zonos3_abort_for_cancel_does_not_restart() -> None:
    """abort_for_cancel() stops retry loop without restarting zonos3-worker.exe."""
    eng = object.__new__(Zonos3Engine)
    eng._abort_event = threading.Event()
    eng._stdout_queue = queue.Queue()
    eng._stderr_tail = []
    eng._last_restart_flag = False
    eng._proc = None

    starts = 0

    class _DeadStdin:
        def write(self, _s: str) -> None:
            raise BrokenPipeError("worker terminated")

        def flush(self) -> None:
            pass

    def _fake_ensure_running() -> None:
        nonlocal starts
        starts += 1
        eng._proc = SimpleNamespace(stdin=_DeadStdin(), stdout=object())  # type: ignore[assignment]
        eng._abort_event.set()  # Simulate user cancelling while request is in flight

    terminated = 0

    def _fake_terminate() -> None:
        nonlocal terminated
        terminated += 1
        eng._proc = None

    eng._ensure_running = _fake_ensure_running  # type: ignore[method-assign]
    eng._terminate_proc = _fake_terminate  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="cancelled"):
        eng._send_request_with_retry({"cmd": "synth"})

    assert starts == 1
    assert eng._last_restart_flag is False
    assert terminated >= 1


def test_bug06_export_audio_slice_rejects_out_of_range_start(tmp_path: Path) -> None:
    """Out-of-range start_ms must never silently export from frame 0."""
    src = tmp_path / "src.wav"
    sf.write(str(src), np.ones(24000, dtype=np.float32) * 0.25, 24000)

    dest = tmp_path / "out.wav"
    with pytest.raises(ValueError, match="beyond the end"):
        export_audio_slice(src, dest, start_ms=5000, duration_ms=1000)
    assert not dest.exists()


def test_bug14_and_bug16_settings_cleanup_and_cancel_chapter_reset(
    tmp_path: Path,
) -> None:
    """delete_book/clear_all_data purge per-book settings; cancel resets in-flight chapters."""
    store = BookStorage(tmp_path / "lib")
    b1 = store.create_book(
        "Book One",
        "Author",
        2,
        [ChapterInput("Ch 1", "One.", 1), ChapterInput("Ch 2", "Two.", 1)],
    )
    b2 = store.create_book(
        "Book Two",
        "Author",
        2,
        [ChapterInput("Ch 1", "Three.", 1)],
    )
    store.save_reading_progress(b1, 0, 50)
    store.set_setting(f"audio_pos:{b1}:9", "0,1234")
    store.set_setting(f"last_played_variant:{b1}", "9")
    store.save_reading_progress(b2, 0, 25)
    store.set_setting("eta_calibration_v1", '{"cpu": {}}')

    # BUG-16: mark_book_after_cancel resets stuck 'generating' chapters back to 'waiting'
    ch_rows = store.get_chapters(b1, include_text=False)
    store.set_chapter_status(int(ch_rows[0]["id"]), "generating")
    store.mark_book_after_cancel(b1)
    assert store.get_chapters(b1, include_text=False)[0]["status"] == "waiting"

    # BUG-16: mark_translation_after_cancel resets 'translating' and 'generating' rows
    tid = store.create_or_get_translation(b1, "en_us", "es")
    t_rows = store.get_translation_chapters(tid, include_text=False)
    store.set_chapter_translation_text_status(int(t_rows[0]["id"]), "translating")
    store.set_chapter_translation_audio_status(int(t_rows[1]["id"]), "generating")
    store.mark_translation_after_cancel(tid)
    after = store.get_translation_chapters(tid, include_text=False)
    assert after[0]["text_status"] == "waiting"
    assert after[1]["audio_status"] == "waiting"

    # BUG-14: delete_book purges only that book's settings keys
    store.delete_book(b1)
    assert store.get_setting(f"reading_pos:{b1}", "") == ""
    assert store.get_setting(f"audio_pos:{b1}:9", "") == ""
    assert store.get_setting(f"last_played_variant:{b1}", "") == ""
    assert store.get_reading_progress(b2) == (0, 25)

    # BUG-14: clear_all_data purges remaining per-book keys and eta_calibration_v1
    store.clear_all_data()
    assert store.get_setting(f"reading_pos:{b2}", "") == ""
    assert store.get_setting("eta_calibration_v1", "") == ""


def test_pot01_zonos3_unicode_temp_path_synthesis(tmp_path: Path) -> None:
    """zonos3-worker.exe handles non-ASCII temp directories via 8.3 short paths."""
    from app.core.tts_engine import default_models_dir
    from app.core.zonos3_engine import _win_ascii_safe_path

    mdir = default_models_dir()
    if not (mdir / "zonos3" / "backbone-ptq.gguf").is_file():
        pytest.skip("ZONOS3 model weights not available")

    uni_dir = tmp_path / "aw_Jörg_नमस्ते"
    uni_dir.mkdir(parents=True, exist_ok=True)
    safe = _win_ascii_safe_path(uni_dir / "out.f32")
    assert safe.isascii()

    eng = Zonos3Engine(mdir, device_mode="cpu", verify_hashes=False)
    try:
        eng._tmp_out_path = uni_dir / "out.f32"
        wav = eng.synthesize(
            "Hello.",
            voice="zonos_savannah",
            speed=1.0,
            language="en_us",
            seed=7,
        )
        assert len(wav) > 0
    finally:
        eng.close()
