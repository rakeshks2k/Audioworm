"""Tests for Step 3 (Translation): TranslationJob, chained Kannada TTS, and PlayerController sync."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.generator import GenerationJob
from app.core.player_controller import PlayerController
from app.core.storage import BookStorage, ChapterInput
from app.core.translation_job import TranslationJob
from app.core.translator import is_translation_model_available


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_translation_job_reports_missing_model_cleanly(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Sample",
        "Author",
        1,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
        language="en_us",
    )
    trans_id = store.create_or_get_translation(book_id, "en_us", "kn")
    empty_models = tmp_path / "no_models"
    empty_models.mkdir()

    job = TranslationJob(store, book_id, trans_id, models_dir=empty_models)
    job.start()
    events = []
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        events.extend(job.poll_events())
        if any(e.kind == "error" for e in events):
            break
        time.sleep(0.05)
    job.join(timeout=5)
    assert any(
        e.kind == "error" and "Offline translation isn't installed" in e.message
        for e in events
    ), f"Events={events}"


def test_real_english_to_kannada_translate_then_generate_and_player_sync(
    tmp_path: Path,
) -> None:
    if not is_translation_model_available():
        pytest.skip("Optional models/nllb200 pack not installed")

    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Audioworm Test",
        author="Tester",
        page_count=1,
        chapters=[
            ChapterInput(
                "Chapter 1",
                "Hello friend. This book is read offline.",
                7,
            )
        ],
        language="en_us",
    )
    store.save_playback_position(book_id, 0, 1234, touch_last_played=False)

    trans_id = store.create_or_get_translation(
        book_id,
        source_language="en_us",
        target_language="kn",
        voice="zonos_savannah",
        speed=1.0,
    )

    # 1. Run TranslationJob (NLLB-200) -> saves Kannada text & exits to free RAM
    t_job = TranslationJob(store, book_id, trans_id)
    t_job.start()
    t_events = []
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        t_events.extend(t_job.poll_events())
        if any(e.kind in ("translation_done", "error") for e in t_events):
            break
        time.sleep(0.1)
    t_job.join(timeout=5)
    assert any(e.kind == "translation_done" for e in t_events), f"t_events={t_events}"

    trans_row = store.get_translation(trans_id)
    assert trans_row is not None
    assert trans_row["text_status"] == "ready"
    t_chapters = store.get_translation_chapters(trans_id, include_text=True)
    assert len(t_chapters) == 1
    assert any(0x0C80 <= ord(c) <= 0x0CFF for c in str(t_chapters[0]["text"]))

    # 2. Run GenerationJob on translation_id -> ZONOS3-Mini synthesizes Kannada audio
    store.prepare_translation_generation(trans_id, voice="zonos_savannah", speed=1.0)
    g_job = GenerationJob(store, book_id, translation_id=trans_id)
    g_job.start()
    g_events = []
    deadline2 = time.monotonic() + 60.0
    while time.monotonic() < deadline2:
        g_events.extend(g_job.poll_events())
        if any(e.kind in ("book_done", "error") for e in g_events):
            break
        time.sleep(0.1)
    g_job.join(timeout=5)
    assert any(e.kind == "book_done" for e in g_events), f"g_events={g_events}"

    done_trans = store.get_translation(trans_id)
    assert done_trans is not None and done_trans["audio_status"] == "ready"
    done_ch = store.get_translation_chapters(trans_id, include_text=False)[0]
    assert Path(str(done_ch["audio_path"])).is_file()
    assert len(store.get_translation_segments(int(done_ch["id"]))) >= 1

    # 3. PlayerController loads the Kannada translation variant & preserves original position
    player = PlayerController(store)
    assert player.load_book(book_id, translation_id=trans_id, autoplay=False)
    assert player.translation_id == trans_id
    assert player.target_language == "kn"
    assert len(player.segments) >= 1
    player.save_position_now()
    orig_book = store.get_book(book_id)
    assert orig_book is not None and int(orig_book["position_ms"]) == 1234
    player.clear_book()
