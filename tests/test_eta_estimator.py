"""Comprehensive tests for EtaEstimator, calibration persistence, and ETA formatting."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from app.core.eta_estimator import (
    CalibrationProfile,
    EtaEstimator,
    UnitObservation,
    calibration_lookup_keys,
    round_eta_seconds,
    script_group_for_language,
    select_calibration_profile,
    speed_bucket,
    tts_work_units,
)
from app.core.generator import GenerationEvent
from app.core.storage import BookStorage, ChapterInput
from app.core.translator import NllbTranslator, TranslationBatchMetrics
from app.ui.book_page import BookPage, format_eta
from app.ui.theme import resolve_tokens


def _get_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_warmup_and_outlier_rejection() -> None:
    est = EtaEstimator(backend="cuda", warmup_skip=2, min_samples=3, min_steady_sec=6.0)
    # Two slow cold-start warmup calls
    est.record(UnitObservation(work_units=100, elapsed_sec=18.0, backend="cuda"))
    est.record(UnitObservation(work_units=100, elapsed_sec=15.0, backend="cuda"))
    assert not est.is_ready()

    # Steady-state calls (~2.5s per 100 units)
    for _ in range(4):
        est.record(UnitObservation(work_units=100, elapsed_sec=2.5, backend="cuda"))
    assert est.is_ready()

    eta_before = est.estimate_remaining_seconds(
        remaining_normal_units=1000,
        remaining_normal_count=10,
        include_retries=False,
    )
    assert 20 <= eta_before <= 30

    # Single massive OS-sleep / stall outlier must NOT poison the ETA
    est.record(UnitObservation(work_units=100, elapsed_sec=600.0, backend="cuda"))
    eta_after = est.estimate_remaining_seconds(
        remaining_normal_units=1000,
        remaining_normal_count=10,
        include_retries=False,
    )
    assert eta_after == eta_before


def test_retry_and_restart_do_not_poison_base_throughput() -> None:
    est = EtaEstimator(backend="vulkan", warmup_skip=1, min_samples=3, min_steady_sec=5.0)
    est.record(UnitObservation(work_units=100, elapsed_sec=6.0, backend="vulkan"))
    for _ in range(5):
        est.record(UnitObservation(work_units=100, elapsed_sec=2.0, backend="vulkan"))

    base_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10
    )

    # Worker restart cold reload + 3x retry segment
    est.record(
        UnitObservation(work_units=100, elapsed_sec=45.0, restarted=True, backend="vulkan")
    )
    est.record(
        UnitObservation(work_units=100, elapsed_sec=6.5, attempts=3, backend="vulkan")
    )

    after_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10
    )
    # Only a modest bump from smoothed retry probability, NOT a 2x+ explosion
    assert after_eta < base_eta * 1.25


def test_two_term_model_handles_short_vs_long_segments() -> None:
    """t = 0.5 + 0.015 * u: short sentences cost much more per char than long ones."""
    est = EtaEstimator(
        backend="cpu",
        warmup_skip=0,
        min_samples=4,
        min_steady_sec=4.0,
        smoothing_alpha=1.0,
    )
    # Feed realistic mix of short and long units
    for u in (40, 200, 60, 180, 50, 210, 80, 160):
        t = 0.5 + 0.015 * u
        est.record(UnitObservation(work_units=u, elapsed_sec=t, backend="cpu"))

    # 20 short segments of 40 units each -> true = 20 * (0.5 + 0.6) = 22.0s
    short_eta = est.estimate_remaining_seconds(
        remaining_normal_units=800,
        remaining_normal_count=20,
        include_retries=False,
    )
    assert 19 <= short_eta <= 25

    # 4 long segments of 200 units each -> true = 4 * (0.5 + 3.0) = 14.0s
    long_eta = est.estimate_remaining_seconds(
        remaining_normal_units=800,
        remaining_normal_count=4,
        include_retries=False,
    )
    assert 12 <= long_eta <= 17


def test_backend_fallback_resets_immediately_and_loads_fallback_prior() -> None:
    cpu_prior = CalibrationProfile(
        intercept_sec=0.2,
        slope_sec_per_unit=0.10,
        rate_sec_per_unit=0.10,
        sample_count=20,
    )

    def _lookup(new_backend: str) -> CalibrationProfile | None:
        return cpu_prior if new_backend == "cpu" else None

    est = EtaEstimator(
        backend="cuda",
        warmup_skip=0,
        min_samples=2,
        min_steady_sec=1.0,
        smoothing_alpha=1.0,
        on_backend_change=_lookup,
    )
    for _ in range(4):
        est.record(UnitObservation(work_units=100, elapsed_sec=1.0, backend="cuda"))

    gpu_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10, include_retries=False
    )
    assert 8 <= gpu_eta <= 12

    # Sudden CUDA -> CPU fallback triggers immediate reset & switches to CPU prior (~10x slower)
    did_reset = est.record(UnitObservation(work_units=100, elapsed_sec=10.5, backend="cpu"))
    assert did_reset is True
    assert est.backend == "cpu"
    cpu_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10, include_retries=False
    )
    assert 95 <= cpu_eta <= 110


def test_sustained_thermal_throttling_triggers_regime_shift() -> None:
    est = EtaEstimator(
        backend="vulkan",
        warmup_skip=0,
        min_samples=3,
        min_steady_sec=2.0,
        regime_streak_threshold=5,
        smoothing_alpha=1.0,
    )
    for _ in range(8):
        est.record(UnitObservation(work_units=100, elapsed_sec=1.0, backend="vulkan"))

    fast_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10, include_retries=False
    )
    assert 9 <= fast_eta <= 11

    # 5 consecutive throttled units (2.0s instead of 1.0s) trigger regime transition
    for _ in range(5):
        est.record(UnitObservation(work_units=100, elapsed_sec=2.0, backend="vulkan"))

    slow_eta = est.estimate_remaining_seconds(
        remaining_normal_units=1000, remaining_normal_count=10, include_retries=False
    )
    assert 18 <= slow_eta <= 22


def test_calibration_persistence_and_hierarchical_lookup(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    est = EtaEstimator(backend="vulkan", warmup_skip=0, min_samples=3, min_steady_sec=1.0)
    for _ in range(5):
        est.record(UnitObservation(work_units=100, elapsed_sec=2.0, backend="vulkan"))
    est.record_chapter_encode(encode_sec=2.0, audio_sec=40.0)
    prof = est.export_profile()
    assert prof is not None

    keys = calibration_lookup_keys(
        "tts", "vulkan", script_group_for_language("hi"), speed_bucket(1.0)
    )
    store.save_eta_calibration(keys[0], prof.to_dict())

    loaded_store = store.get_eta_calibration_store()
    # Marathi shares the "indic" script group with Hindi!
    mr_keys = calibration_lookup_keys(
        "tts", "vulkan", script_group_for_language("mr"), speed_bucket(1.0)
    )
    prior = select_calibration_profile(loaded_store, mr_keys)
    assert prior is not None
    assert abs(prior.rate_sec_per_unit - 0.02) < 1e-4
    assert abs(prior.aux_sec_per_audio_sec - 0.05) < 1e-4

    # New estimator with prior is ready immediately before segment 1 finishes
    est2 = EtaEstimator(backend="vulkan", prior=prior)
    assert est2.is_ready()
    eta = est2.estimate_remaining_seconds(
        remaining_normal_units=500,
        remaining_normal_count=5,
        expected_remaining_audio_sec=100.0,
        include_retries=False,
    )
    assert 12 <= eta <= 18


def test_translator_batch_metrics_and_work_plan(tmp_path: Path) -> None:
    class _FakeSp:
        def encode(self, text: str, out_type: type = str) -> list[str]:
            del out_type
            return [f"▁{w}" for w in text.split()]

        def decode(self, tokens: list[str]) -> str:
            return " ".join(t.lstrip("▁") for t in tokens)

    class _FakeCt2:
        def translate_batch(self, source, target_prefix, **_kwargs):
            return [
                SimpleNamespace(hypotheses=[[tp[0], *s[:-2], "</s>"]])
                for s, tp in zip(source, target_prefix, strict=True)
            ]

    translator = NllbTranslator(models_dir=tmp_path, _translator=_FakeCt2(), _sp=_FakeSp())
    text = "Short.\n\n" + " ".join(["word"] * 40) + "."
    plan = translator.estimate_batch_work_plan(text, "en_us")
    assert len(plan) >= 1
    assert sum(plan) > 0

    captured: list[TranslationBatchMetrics] = []
    translator.translate_text(text, "en_us", "es", batch_cb=captured.append)
    assert len(captured) == len(plan)
    assert sum(m.work_units for m in captured) == sum(plan)
    assert all(m.elapsed_sec > 0 for m in captured)
    assert all(m.resolved_device == "mock" for m in captured)


def test_tts_work_units_and_format_eta_rounding() -> None:
    short_u, is_short = tts_work_units("Hello.", speed=1.0)
    assert is_short is True
    assert short_u > 0

    long_u, is_short_l = tts_work_units(
        "This is a much longer normal prose sentence.", speed=1.0
    )
    assert is_short_l is False
    assert long_u > short_u

    slow_u, _ = tts_work_units("This is a much longer normal prose sentence.", speed=0.5)
    assert slow_u > long_u

    assert round_eta_seconds(-1) == -1
    assert round_eta_seconds(43) == 40
    assert round_eta_seconds(5 * 3600 + 17 * 60) == 5 * 3600 + 15 * 60
    assert format_eta(-1) == "estimating time left..."
    assert format_eta(5) == "less than 10 seconds left"
    assert format_eta(43) == "about 40 seconds left"
    assert format_eta(5 * 3600 + 17 * 60) == "about 5 hr 15 min left"
    assert format_eta(120.0) == "about 2 minutes left"


def test_book_page_throttles_eta_jitter_within_same_chapter(tmp_path: Path) -> None:
    _get_app()
    tokens = resolve_tokens("dark")
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Throttle Test",
        "Author",
        2,
        [ChapterInput("Ch 1", "Hello world.", 2), ChapterInput("Ch 2", "Bye.", 1)],
    )
    bp = BookPage(store, tokens)
    bp.load_book(book_id)

    # First ETA shows immediately
    bp.update_generation_event(
        GenerationEvent(
            kind="progress",
            book_id=book_id,
            chapter_idx=0,
            chapter_pct=10,
            total_chapters=2,
            ready_chapters=0,
            eta_seconds=5 * 3600 + 15 * 60,
        )
    )
    assert "about 5 hr 15 min left" in bp.gen_status_lbl.text()

    # Immediate update in same chapter is throttled (no flicker)
    bp.update_generation_event(
        GenerationEvent(
            kind="progress",
            book_id=book_id,
            chapter_idx=0,
            chapter_pct=12,
            total_chapters=2,
            ready_chapters=0,
            eta_seconds=5 * 3600 + 45 * 60,
        )
    )
    assert "about 5 hr 15 min left" in bp.gen_status_lbl.text()

    # Moving to next chapter refreshes immediately
    bp.update_generation_event(
        GenerationEvent(
            kind="progress",
            book_id=book_id,
            chapter_idx=1,
            chapter_pct=5,
            total_chapters=2,
            ready_chapters=1,
            eta_seconds=4 * 3600 + 30 * 60,
        )
    )
    assert "about 4 hr 30 min left" in bp.gen_status_lbl.text()
    bp.close()


def test_translation_worker_pause_immunity_and_no_chapter_flash(
    tmp_path: Path, monkeypatch
) -> None:
    """Pausing mid-chapter must never inflate ETA, and chapter boundaries keep valid ETA."""
    import queue as queue_mod
    import threading
    import time

    from app.core import translation_job as tj

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Pause Test",
        "Author",
        4,
        [
            ChapterInput("Ch 1", " ".join(["First sentence."] * 30), 60),
            ChapterInput("Ch 2", " ".join(["Second sentence."] * 30), 60),
        ],
        language="en_us",
    )
    trans_id = store.create_or_get_translation(book_id, "en_us", "es")

    pause_ev = threading.Event()
    cancel_ev = threading.Event()
    ev_q: queue_mod.Queue[dict] = queue_mod.Queue()

    class _FakeWorkerTranslator:
        resolved_device = "cuda"

        def __init__(self, **_kwargs) -> None:
            pass

        def estimate_batch_work_plan(self, text: str, _src: str) -> list[float]:
            n = max(1, len(text) // 100)
            return [100.0] * n

        def translate_title(self, title: str, _s: str, _t: str) -> str:
            return title

        def translate_text(self, text: str, _s: str, _t: str, batch_cb=None, **_kw) -> str:
            batches = self.estimate_batch_work_plan(text, _s)
            for i, u in enumerate(batches):
                if batch_cb is not None:
                    # Simulate real pause occurring on batch 1 of chapter 0
                    if i == 1 and "First" in text:
                        pause_ev.set()

                        def _resume() -> None:
                            time.sleep(0.35)
                            pause_ev.clear()

                        threading.Thread(target=_resume, daemon=True).start()
                    batch_cb(
                        TranslationBatchMetrics(
                            done_items=i + 1,
                            total_items=len(batches),
                            batch_size=12,
                            src_chars=100,
                            max_src_tokens=10,
                            elapsed_sec=3.0,  # clean steady batch time
                            resolved_device="cuda",
                            work_units=u,
                        )
                    )
            return text

        def close(self) -> None:
            pass

    monkeypatch.setattr(tj, "NllbTranslator", _FakeWorkerTranslator)
    monkeypatch.setattr(tj, "install_no_network_guard", lambda: None)

    tj._translation_worker(
        str(tmp_path),
        book_id,
        trans_id,
        str(tmp_path),
        ev_q,
        pause_ev,
        cancel_ev,
    )

    events = []
    while not ev_q.empty():
        events.append(ev_q.get_nowait())

    assert any(e["kind"] == "translation_done" for e in events)
    # Chapter 1 start and Chapter 0 done MUST carry a valid ETA (no -1 flicker)
    ch0_done = next(
        e for e in events if e["kind"] == "chapter_done" and e["chapter_idx"] == 0
    )
    ch1_start = next(
        e for e in events if e["kind"] == "chapter_started" and e["chapter_idx"] == 1
    )
    assert ch0_done["eta_seconds"] > 0
    assert ch1_start["eta_seconds"] > 0
    # Calibration was persisted to BookStorage
    cal = store.get_eta_calibration_store()
    assert any(k.startswith("translate:cuda:") for k in cal)


def test_generation_worker_tracks_stats_persists_calibration_and_carries_eta(
    tmp_path: Path, monkeypatch
) -> None:
    """_generation_worker must isolate retries/restarts, persist calibration, and avoid -1 flash."""
    import queue as queue_mod
    import threading

    import numpy as np

    from app.core import generator as gen
    from app.core.zonos3_engine import SynthStats

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "TTS Worker ETA",
        "Author",
        4,
        [
            ChapterInput(
                "Ch 1",
                "\n\n".join(
                    [
                        "This is steady narration paragraph number one for testing.",
                        "This is steady narration paragraph number two for testing.",
                        "This is steady narration paragraph number three for testing.",
                        "This is steady narration paragraph number four for testing.",
                        "This is steady narration paragraph number five for testing.",
                        "This is steady narration paragraph number six for testing.",
                        "This is steady narration paragraph number seven for testing.",
                    ]
                ),
                63,
            ),
            ChapterInput(
                "Ch 2",
                "\n\n".join(
                    [
                        "Chapter two steady narration paragraph number one for testing.",
                        "Chapter two steady narration paragraph number two for testing.",
                    ]
                ),
                18,
            ),
        ],
        language="en_us",
    )
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, regenerate=False)

    pause_ev = threading.Event()
    cancel_ev = threading.Event()
    ev_q: queue_mod.Queue[dict] = queue_mod.Queue()

    class _FakeTtsEngine:
        sample_rate = 24000
        resolved_backend = "vulkan"

        def __init__(self) -> None:
            self.calls = 0
            self.last_synth_stats: SynthStats | None = None

        def synthesize(self, text: str, **_kw) -> np.ndarray:
            self.calls += 1
            eff = max(1.0, float(len(text)))
            # Call 3 simulates a 3x retry spike; must NOT poison base calibration
            is_retry = self.calls == 3
            self.last_synth_stats = SynthStats(
                attempts=3 if is_retry else 1,
                restarted=(self.calls == 4),
                backend="vulkan",
                elapsed_sec=20.0 if self.calls == 4 else (9.0 if is_retry else 4.0),
                audio_sec=2.0,
                effective_units=eff,
                is_short=len(text) < 25,
            )
            return np.zeros(2400, dtype=np.float32)

        def close(self) -> None:
            pass

    monkeypatch.setattr(gen, "create_tts_engine", lambda **_kw: _FakeTtsEngine())
    monkeypatch.setattr(gen, "install_no_network_guard", lambda: None)

    gen._generation_worker(
        str(tmp_path),
        book_id,
        str(tmp_path),
        "default",
        ev_q,
        pause_ev,
        cancel_ev,
    )

    events = []
    while not ev_q.empty():
        events.append(ev_q.get_nowait())

    assert any(e["kind"] == "book_done" for e in events)
    ch0_done = next(
        e for e in events if e["kind"] == "chapter_done" and e["chapter_idx"] == 0
    )
    ch1_start = next(
        e for e in events if e["kind"] == "chapter_started" and e["chapter_idx"] == 1
    )
    assert ch0_done["eta_seconds"] > 0
    assert ch1_start["eta_seconds"] > 0
    # Two remaining ~4s segments (~8s), NOT inflated to 20s+ by restart/retry spikes
    assert ch0_done["eta_seconds"] <= 14
    cal = store.get_eta_calibration_store()
    assert any(k.startswith("tts:vulkan:") for k in cal)
