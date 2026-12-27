"""Unit tests for binary-search segment sync, clamping, and position persistence."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QApplication

from app.core.audio_import import copy_audiobook_files, probe_audiobook_sources
from app.core.audio_store import ChapterAudioAccumulator
from app.core.player_controller import (
    PlayerController,
    clamp_playback_rate,
    clamp_volume,
    find_segment_at_char,
    find_segment_index_at_ms,
)
from app.core.segmenter import TextSegment
from app.core.storage import (
    BookStorage,
    ChapterInput,
    ImportedAudioChapterInput,
    validate_uuid,
)
from app.core.tts_engine import SAMPLE_RATE
from tests.test_audio_import import build_test_m4b


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_binary_search_ms_and_char_lookup() -> None:
    segments = [
        {"idx": 0, "char_start": 0, "char_end": 12, "start_ms": 0, "end_ms": 900},
        {"idx": 1, "char_start": 14, "char_end": 30, "start_ms": 1150, "end_ms": 2400},
        {"idx": 2, "char_start": 32, "char_end": 50, "start_ms": 3000, "end_ms": 4200},
    ]
    assert find_segment_index_at_ms(segments, 0) == 0
    assert find_segment_index_at_ms(segments, 500) == 0
    # During 250ms inter-sentence pause stays on segment 0 (no flicker)
    assert find_segment_index_at_ms(segments, 1000) == 0
    assert find_segment_index_at_ms(segments, 1150) == 1
    assert find_segment_index_at_ms(segments, 2800) == 1
    assert find_segment_index_at_ms(segments, 3500) == 2
    assert find_segment_index_at_ms([], 100) is None

    assert find_segment_at_char(segments, 5)["idx"] == 0  # type: ignore[index]
    assert find_segment_at_char(segments, 18)["idx"] == 1  # type: ignore[index]
    assert find_segment_at_char(segments, 40)["idx"] == 2  # type: ignore[index]


def test_clamping_and_position_restore(tmp_path: Path) -> None:
    _get_app()
    assert clamp_playback_rate(0.1) == 0.2
    assert clamp_playback_rate(0.2) == 0.2
    assert clamp_playback_rate(5.0) == 3.0
    assert clamp_volume(-1.0) == 0.0
    assert clamp_volume(2.5) == 1.0

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Resume Book",
        author="Tester",
        page_count=2,
        chapters=[
            ChapterInput("Chapter 1", "Sentence one. Sentence two.", 4),
            ChapterInput("Chapter 2", "Second chapter text.", 3),
        ],
    )
    chapters = store.get_chapters(book_id)
    for ch in chapters:
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, "Sentence one.", 0, 13, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
        )
        acc.add_segment(
            TextSegment(1, "Sentence two.", 14, 27, "paragraph"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, timings = acc.write_atomic(
            store.chapter_audio_path(book_id, int(ch["idx"]))
        )
        store.save_chapter_audio(book_id, int(ch["id"]), fp, dur, timings)

    ctrl1 = PlayerController(store)
    ctrl1.load_book(book_id, chapter_idx=1, position_ms=2500, autoplay=False)
    ctrl1.set_playback_rate(1.25)
    ctrl1.save_position_now()

    # Reopen in a fresh controller and let QMediaPlayer reach LoadedMedia
    ctrl2 = PlayerController(store)
    assert ctrl2.rate == 1.25
    assert ctrl2.load_book(book_id, autoplay=False)
    for _ in range(30):
        QApplication.processEvents()
        if ctrl2._pending_seek_ms is None:
            break
        import time

        time.sleep(0.02)
    assert ctrl2.current_chapter_idx == 1
    assert abs(ctrl2.position_ms() - 2500) < 100

    # Sleep timer countdown & end-of-chapter pause
    ctrl2.set_sleep_timer_minutes(15)
    assert ctrl2.sleep_timer_label() == "15m"
    ctrl2.set_sleep_end_of_chapter(True)
    assert ctrl2.sleep_timer_label() == "End of ch."
    ctrl2.cancel_sleep_timer()
    assert ctrl2.sleep_timer_label() == ""

    # Bookmarks CRUD
    bm_id = store.add_bookmark(book_id, 1, 2500, "Important quote")
    bms = store.list_bookmarks(book_id)
    assert len(bms) == 1
    assert bms[0]["note"] == "Important quote"
    store.delete_bookmark(bm_id)
    assert store.list_bookmarks(book_id) == []


def test_imported_m4b_virtual_chapter_seeking_and_rollover(tmp_path: Path) -> None:
    _get_app()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    m4b_path = src_dir / "odyssey.m4b"
    build_test_m4b(
        m4b_path,
        seconds=6,
        chapters_chpl=[(0, "Part I"), (2, "Part II"), (4, "Part III")],
    )
    extracted = probe_audiobook_sources([m4b_path])
    assert len(extracted.chapters) == 3

    store = BookStorage(tmp_path / "data")
    book_id = validate_uuid("cccccccc-dddd-4eee-8fff-111111111111")
    store.ensure_book_dirs(book_id)
    copied_rows = copy_audiobook_files(extracted.chapters, store.audio_dir(book_id))
    ch_inputs = [
        ImportedAudioChapterInput(
            title=ch_title,
            audio_path=dest_path,
            audio_start_ms=start_ms,
            duration_ms=dur_ms,
        )
        for ch_title, dest_path, start_ms, dur_ms in copied_rows
    ]
    store.create_imported_audiobook(
        title=extracted.title,
        author=extracted.author,
        source_format="m4b",
        chapters=ch_inputs,
        book_id=book_id,
    )

    ctrl = PlayerController(store)
    assert ctrl.load_book(book_id, chapter_idx=1, position_ms=500, autoplay=False)
    for _ in range(40):
        QApplication.processEvents()
        if ctrl._pending_seek_ms is None:
            break
        time.sleep(0.02)

    assert ctrl.current_chapter_idx == 1
    assert ctrl.duration_ms() == 2000
    assert abs(ctrl.position_ms() - 500) < 150
    assert abs(int(ctrl._player.position()) - 2500) < 150

    ctrl.seek_ms(1200)
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.01)
    assert abs(int(ctrl._player.position()) - 3200) < 150
    assert abs(ctrl.position_ms() - 1200) < 150

    # Switching chapters within the same M4B reuses source and seeks to chapter offset
    ctrl.next_chapter()
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.01)
    assert ctrl.current_chapter_idx == 2
    assert abs(int(ctrl._player.position()) - 4000) < 150

    # Save & reopen preserves exact chapter and chapter-relative position
    ctrl.seek_ms(600)
    ctrl.save_position_now()
    ctrl2 = PlayerController(store)
    assert ctrl2.load_book(book_id, autoplay=False)
    for _ in range(40):
        QApplication.processEvents()
        if ctrl2._pending_seek_ms is None:
            break
        time.sleep(0.02)
    assert ctrl2.current_chapter_idx == 2
    assert abs(ctrl2.position_ms() - 600) < 150

    # Rollover helper advances seamlessly across adjacent virtual boundary & honors sleep stop
    ctrl.load_chapter(0, start_ms=1900, autoplay=False)
    ctrl._advance_virtual_chapter_or_finish(raw_pos=2020)
    assert ctrl.current_chapter_idx == 1
    ctrl.set_sleep_end_of_chapter(True)
    ctrl._advance_virtual_chapter_or_finish(raw_pos=4000)
    assert ctrl.sleep_timer_label() == ""
    assert ctrl.current_chapter_idx == 1


def test_dual_player_chapter_crossfade_transition(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Crossfade Book",
        author="Tester",
        page_count=2,
        chapters=[
            ChapterInput("Chapter 1", "First chapter text.", 3),
            ChapterInput("Chapter 2", "Second chapter text.", 3),
        ],
    )
    for ch in store.get_chapters(book_id):
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, "Sentence one.", 0, 13, "paragraph"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, timings = acc.write_atomic(
            store.chapter_audio_path(book_id, int(ch["idx"]))
        )
        store.save_chapter_audio(book_id, int(ch["id"]), fp, dur, timings)

    ctrl = PlayerController(store)
    ctrl.set_volume(0.8)
    assert ctrl.load_book(book_id, chapter_idx=0, position_ms=0, autoplay=False)
    ctrl._preload_next_chapter(1)
    for _ in range(30):
        QApplication.processEvents()
        time.sleep(0.01)
    assert ctrl._preloaded_ch_idx == 1

    ctrl._start_chapter_crossfade()
    assert ctrl.current_chapter_idx == 1
    assert ctrl._xfade_timer.isActive()
    # Drive crossfade ticks to completion
    for _ in range(ctrl._xfade_steps_total + 1):
        ctrl._on_xfade_tick()
    assert not ctrl._xfade_timer.isActive()
    assert abs(ctrl._audio_out.volume() - 0.8) < 0.02
    ctrl.clear_book()


def test_clear_book_releases_audio_lock_for_regenerate(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Lock Release Book",
        author="Tester",
        page_count=1,
        chapters=[ChapterInput("Chapter 1", "Hello world.", 2)],
    )
    ch = store.get_chapters(book_id)[0]
    acc = ChapterAudioAccumulator()
    acc.add_segment(
        TextSegment(0, "Hello world.", 0, 12, "paragraph"),
        np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )
    fp, dur, timings = acc.write_atomic(store.chapter_audio_path(book_id, 0))
    store.save_chapter_audio(book_id, int(ch["id"]), fp, dur, timings)

    ctrl = PlayerController(store)
    ctrl.load_book(book_id, chapter_idx=0, position_ms=500, autoplay=True)
    for _ in range(25):
        QApplication.processEvents()
        time.sleep(0.02)

    ctrl.clear_book()
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, regenerate=True)
    assert not fp.exists()


def test_play_reloads_on_nomedia_and_m4b_offset_waits_for_seek(tmp_path: Path) -> None:
    from PySide6.QtCore import QUrl
    from PySide6.QtMultimedia import QMediaPlayer

    _get_app()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    m4b_path = src_dir / "odyssey.m4b"
    build_test_m4b(
        m4b_path,
        seconds=6,
        chapters_chpl=[(0, "Part I"), (2, "Part II"), (4, "Part III")],
    )
    extracted = probe_audiobook_sources([m4b_path])
    store = BookStorage(tmp_path / "data")
    book_id = validate_uuid("dddddddd-eeee-4fff-8aaa-111111111111")
    store.ensure_book_dirs(book_id)
    copied_rows = copy_audiobook_files(extracted.chapters, store.audio_dir(book_id))
    ch_inputs = [
        ImportedAudioChapterInput(
            title=ch_title,
            audio_path=dest_path,
            audio_start_ms=start_ms,
            duration_ms=dur_ms,
        )
        for ch_title, dest_path, start_ms, dur_ms in copied_rows
    ]
    store.create_imported_audiobook(
        title=extracted.title,
        author=extracted.author,
        source_format="m4b",
        chapters=ch_inputs,
        book_id=book_id,
    )

    ctrl = PlayerController(store)
    ctrl.set_volume(0.65)
    assert ctrl.load_book(book_id, chapter_idx=1, position_ms=0, autoplay=True)
    # Chapter 1 has non-zero M4B container offset (~2000 ms); load_chapter must queue seek before playing
    assert ctrl._chapter_offset_ms == 2000
    if ctrl._player.mediaStatus() not in (
        QMediaPlayer.MediaStatus.LoadedMedia,
        QMediaPlayer.MediaStatus.BufferedMedia,
    ):
        assert ctrl._pending_seek_ms == 0
        assert ctrl._pending_autoplay is True

    for _ in range(45):
        QApplication.processEvents()
        if (
            ctrl._pending_seek_ms is None
            and ctrl._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        ):
            break
        time.sleep(0.02)

    assert ctrl._pending_seek_ms is None
    assert abs(int(ctrl._player.position()) - 2000) < 400

    # Clearing the Qt media source (NoMedia) and calling play() should reload and recover cleanly
    ctrl._player.stop()
    ctrl._player.setSource(QUrl())
    QApplication.processEvents()
    assert ctrl._player.mediaStatus() == QMediaPlayer.MediaStatus.NoMedia
    ctrl.play()
    for _ in range(45):
        QApplication.processEvents()
        if ctrl._pending_seek_ms is None and not ctrl._player.source().isEmpty():
            break
        time.sleep(0.02)

    assert not ctrl._player.source().isEmpty()
    assert ctrl._audio_out is not None
    assert round(float(ctrl._audio_out.volume()), 2) == 0.65
    ctrl.clear_book()
