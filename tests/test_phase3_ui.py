"""Phase 3 UI integration tests: PlayerBar controls and Reading Mode sync."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.generator import GenerationJob
from app.core.storage import BookStorage, ChapterInput
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_player_and_reading_mode_sync_real_tts(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    chapter_text = (
        "Chapter 1\n\n"
        "<b>Plain</b> text stays literal here. "
        "The wooden lantern glowed beside the quiet harbor. "
        "Waves brushed softly against the stone pier."
    )
    book_id = store.create_book(
        title="Synced Reading Book",
        author="Reader Test",
        page_count=2,
        chapters=[ChapterInput("Chapter 1", chapter_text, 20)],
        voice="zonos_savannah",
        speed=1.0,
    )
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, regenerate=False)
    job = GenerationJob(store, book_id)
    job.start()
    deadline = time.monotonic() + 60.0
    done = False
    while time.monotonic() < deadline:
        if any(e.kind == "book_done" for e in job.poll_events()):
            done = True
            break
        time.sleep(0.1)
    job.join(timeout=5)
    assert done

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1000, 640)
    win.show()
    QApplication.processEvents()

    # Load and play in Reading Mode (player visible by default when audio is ready)
    win._play_book(book_id)
    win._open_reader_for_book(book_id)
    QApplication.processEvents()

    assert win.player_bar.isVisible()
    assert win.reader_view.show_player_btn.isChecked()
    assert "<b>Plain</b>" in win.reader_view.text_edit.toPlainText()

    # Mute volume for test environment and let playback advance
    win.player.set_volume(0.0)
    win.player.set_playback_rate(1.25)
    assert win.player.rate == 1.25

    segments = win.player.segments
    assert len(segments) >= 3

    # Seek into middle of final sentence and verify highlight matches
    last_seg = segments[-1]
    win.player.seek_ms(int(last_seg["start_ms"]) + 100)
    QApplication.processEvents()
    assert win.reader_view._active_seg_idx == len(segments) - 1
    selections = win.reader_view.text_edit.extraSelections()
    assert len(selections) == 1
    assert selections[0].format.background().color().alpha() == 46

    # Seeking via player controller updates highlight back to sentence 1 (clicking text does NOT trigger playback)
    assert not hasattr(win.reader_view, "_on_char_clicked")
    target_seg = segments[1]
    win.player.seek_ms(int(target_seg["start_ms"]))
    QApplication.processEvents()
    assert abs(win.player.position_ms() - int(target_seg["start_ms"])) < 600

    # Test Reading Mode theme, font size (A+ / A- actually renders larger/smaller), and line width controls
    base_rect_h = win.reader_view.text_edit.cursorRect(
        win.reader_view.text_edit.textCursor()
    ).height()
    win.reader_view.font_plus_btn.click()
    QApplication.processEvents()
    assert win.reader_view._font_size == 20
    assert "font-size: 20px;" in win.reader_view.text_edit.styleSheet()
    larger_rect_h = win.reader_view.text_edit.cursorRect(
        win.reader_view.text_edit.textCursor()
    ).height()
    assert larger_rect_h > base_rect_h

    win.reader_view.font_minus_btn.click()
    QApplication.processEvents()
    assert win.reader_view._font_size == 18
    assert "font-size: 18px;" in win.reader_view.text_edit.styleSheet()
    restored_rect_h = win.reader_view.text_edit.cursorRect(
        win.reader_view.text_edit.textCursor()
    ).height()
    assert restored_rect_h < larger_rect_h

    idx_sepia = win.reader_view.theme_combo.findData("sepia")
    win.reader_view.theme_combo.setCurrentIndex(idx_sepia)
    assert win.reader_view._reader_theme == "sepia"

    # Manual scroll shows "Jump to current" pill, clicking resumes
    win.reader_view._on_user_scroll(10)
    assert win.reader_view._auto_scroll_paused is True
    assert win.reader_view.jump_btn.isVisible()
    win.reader_view._resume_auto_scroll()
    assert win.reader_view._auto_scroll_paused is False
    assert not win.reader_view.jump_btn.isVisible()

    # Pause and verify position saved on close
    win.player.pause()
    saved_pos = win.player.position_ms()
    win.close()

    reloaded = store.get_book(book_id)
    assert reloaded is not None
    assert int(reloaded["position_ms"]) == saved_pos


def test_full_book_scroll_sync_and_chapter_switching(tmp_path: Path) -> None:
    import numpy as np
    import soundfile as sf

    from app.core.audio_store import SegmentTiming

    _get_app()
    store = BookStorage(tmp_path)
    ch1_text = "First chapter opening sentence. Second sentence here."
    ch2_text = "Second chapter begins now. Final sentence closes the book."
    book_id = store.create_book(
        title="Multi Chapter Reader",
        author="Reader Test",
        page_count=4,
        chapters=[
            ChapterInput("Chapter One", ch1_text, 7),
            ChapterInput("Chapter Two", ch2_text, 9),
        ],
        voice="zonos_savannah",
        speed=1.0,
    )
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, regenerate=False)
    chs = store.get_chapters(book_id, include_text=True)
    for idx, ch in enumerate(chs):
        wav_path = store.audio_dir(book_id) / f"ch_{idx + 1:03d}.flac"
        sf.write(str(wav_path), np.zeros(44100, dtype=np.float32), 44100)
        txt = str(ch["text"])
        first_end = txt.index(".") + 1
        store.save_chapter_audio(
            book_id,
            int(ch["id"]),
            wav_path,
            1000,
            [
                SegmentTiming(0, txt[:first_end], 0, first_end, 0, 500, "zonos_savannah"),
                SegmentTiming(
                    1,
                    txt[first_end + 1 :],
                    first_end + 1,
                    len(txt),
                    500,
                    1000,
                    "zonos_savannah",
                ),
            ],
        )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        win._open_reader_for_book(book_id)
        QApplication.processEvents()

        # Full book mode loads both chapters with exact span mapping
        doc = win.reader_view.text_edit.toPlainText()
        assert ch1_text in doc
        assert ch2_text in doc
        assert len(win.reader_view._chapter_spans) == 2

        # Controller loading chapter 2 updates active highlight in chapter 2
        win.player.load_book(book_id, chapter_idx=1, position_ms=600, autoplay=False)
        QApplication.processEvents()
        assert win.player.current_chapter_idx == 1
        assert win.reader_view._active_seg_idx == 1
        sels = win.reader_view.text_edit.extraSelections()
        assert len(sels) == 1
        assert "Final sentence" in sels[0].cursor.selectedText()

        # Switching to Chapters mode keeps user on Chapter 2
        ch_idx = win.reader_view.view_mode_combo.findData("chapters")
        win.reader_view.view_mode_combo.setCurrentIndex(ch_idx)
        assert win.reader_view._current_chapter_idx == 1
        assert ch2_text in win.reader_view.text_edit.toPlainText()
        assert ch1_text not in win.reader_view.text_edit.toPlainText()
    finally:
        win.player.clear_book()
        win.close()
