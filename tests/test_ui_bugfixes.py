"""Regression tests for Reading Mode first-open grid, Play/Resume state, and chapter icons."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from app.core.audio_store import ChapterAudioAccumulator
from app.core.segmenter import TextSegment
from app.core.storage import BookStorage, ChapterInput
from app.core.tts_engine import SAMPLE_RATE
from app.ui import strings
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _wait_until(pred, timeout_sec: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_reading_mode_first_open_uses_multi_column_grid(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    for i in range(6):
        store.create_book(
            f"Book {i}",
            "Author",
            5,
            [ChapterInput("Ch 1", "Sample readable prose.", 3)],
        )

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1200, 760)
    win.show()
    QApplication.processEvents()
    try:
        # First-ever navigation to Reading Mode must arrange cards across multiple columns
        win._switch_nav("reader")
        assert _wait_until(lambda: win.reader_view._last_shelf_cols >= 3)
        grid = win.reader_view.shelf_grid
        assert grid.count() == 6
        positions = [grid.getItemPosition(i)[:2] for i in range(grid.count())]
        # Row 0 must contain multiple columns (not vertically stacked in col 0)
        row0_cols = {col for row, col in positions if row == 0}
        assert len(row0_cols) >= 3
    finally:
        win.close()


def test_unready_play_hidden_and_unready_chapter_play_disabled(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Partial Audio Book",
        "Author",
        4,
        [
            ChapterInput("Chapter 1", "First chapter text.", 3),
            ChapterInput("Chapter 2", "Second chapter text.", 3),
        ],
    )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # Zero audio generated -> main Play button and chapter Play buttons are hidden
        win._open_book_page(book_id)
        assert win.book_page.play_btn.isHidden()

        ch_buttons = win.book_page.list_host.findChildren(QPushButton, "IconButton")
        assert len(ch_buttons) == 2
        assert all(btn.isHidden() and not btn.isEnabled() for btn in ch_buttons)

        # Generate audio for Chapter 0 only -> hero Play visible, ch0 visible & enabled, ch1 hidden
        chs = store.get_chapters(book_id, include_text=False)
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, "First chapter text.", 0, 19, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, timings = acc.write_atomic(store.chapter_audio_path(book_id, 0))
        store.save_chapter_audio(book_id, int(chs[0]["id"]), fp, dur, timings)

        win._open_book_page(book_id)
        QApplication.processEvents()
        assert not win.book_page.play_btn.isHidden()
        assert win.book_page.play_btn.isEnabled()
        assert win.book_page.play_btn.text() == strings.ACTION_PLAY

        ch_buttons = [
            win.book_page.list_layout.itemAt(i)
            .widget()
            .findChild(QPushButton, "IconButton")
            for i in range(win.book_page.list_layout.count())
        ]
        assert len(ch_buttons) == 2
        assert ch_buttons[0] is not None and not ch_buttons[0].isHidden()
        assert ch_buttons[0].isEnabled() is True
        assert ch_buttons[0].toolTip() == strings.ACTION_PLAY
        assert ch_buttons[1] is not None and ch_buttons[1].isHidden()
        assert ch_buttons[1].isEnabled() is False

        # Chapter rows use uniform height, remove checkmarks and "Starts ", put timing on left, and show clock on waiting
        row0 = win.book_page.list_layout.itemAt(0).widget()
        row1 = win.book_page.list_layout.itemAt(1).widget()
        assert row0 is not None and row1 is not None
        assert row0.height() == row1.height() == 56
        assert all(
            lbl.accessibleName() != strings.STATUS_READY
            for lbl in row0.findChildren(QLabel)
        )
        assert any(
            lbl.accessibleName() == strings.STATUS_WAITING
            for lbl in row1.findChildren(QLabel)
        )
        row_texts = [
            lbl.text() for lbl in win.book_page.list_host.findChildren(QLabel) if lbl.text()
        ]
        assert strings.STATUS_READY not in row_texts
        assert strings.STATUS_WAITING not in row_texts
        assert "0:00 · < 1 min" in row_texts
        assert any(t.startswith("0:02 · ~") and "min" in t for t in row_texts)
        assert not win.book_page.full_ready_box.isHidden()
        assert win.book_page.full_ready_lbl.text() == "1/2 audio"

        # Generate remaining Chapter 1 -> "Full file is ready" shown once full file completes
        acc2 = ChapterAudioAccumulator()
        acc2.add_segment(
            TextSegment(0, "Second chapter text.", 0, 20, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp2, dur2, timings2 = acc2.write_atomic(store.chapter_audio_path(book_id, 1))
        store.save_chapter_audio(book_id, int(chs[1]["id"]), fp2, dur2, timings2)
        win._open_book_page(book_id)
        QApplication.processEvents()
        assert not win.book_page.full_ready_box.isHidden()
        assert win.book_page.full_ready_lbl.text() == "Audio ready"

        # Search bars across Library, Reading Mode shelf, and Chapters overlay place search icon on the left
        from PySide6.QtGui import QAction

        win.show()
        win._switch_nav("library")
        QApplication.processEvents()
        lib_le = win.library_view.search_input
        leading = lib_le.findChild(QAction, "_leading_search_action")
        assert leading is not None
        assert lib_le.findChild(QAction, "_trailing_search_action") is None
        icon_lbl = lib_le.findChild(QLabel, "_leading_search_icon_label")
        assert icon_lbl is not None
        assert icon_lbl.geometry().x() < lib_le.width() // 2

        for le in (
            win.reader_view.shelf_search_input,
            win.chapters_page.search_input,
        ):
            assert le.findChild(QAction, "_leading_search_action") is not None
            assert le.findChild(QAction, "_trailing_search_action") is None

        # Verify Chapters overlay has no "Waiting" text when loaded with partial chapters
        win.player.load_book(book_id, autoplay=False)
        win.chapters_page.refresh()
        win.chapters_page._chapters[1]["status"] = "waiting"
        win.chapters_page._chapters[1]["duration_ms"] = 0
        win.chapters_page._render_rows()
        overlay_texts = [
            lbl.text()
            for lbl in win.chapters_page.list_host.findChildren(QLabel)
            if lbl.text()
        ]
        assert strings.STATUS_WAITING not in overlay_texts
        assert "0:00 · < 1 min" in overlay_texts
        assert any(t.startswith("0:02 · ~") and "min" in t for t in overlay_texts)
        ov0 = win.chapters_page.list_layout.itemAt(0).widget()
        ov1 = win.chapters_page.list_layout.itemAt(1).widget()
        assert ov0 is not None and ov1 is not None
        assert ov0.height() == ov1.height() == 56
    finally:
        win.player.clear_book()
        win.close()


def test_book_page_resume_playback_and_live_state_sync(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Resume Sync Book",
        "Author",
        4,
        [
            ChapterInput("Chapter 1", "Sentence one.", 2),
            ChapterInput("Chapter 2", "Sentence two. Sentence three.", 4),
        ],
    )
    for ch in store.get_chapters(book_id, include_text=False):
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, "Part A.", 0, 7, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
        )
        acc.add_segment(
            TextSegment(1, "Part B.", 8, 15, "paragraph"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, timings = acc.write_atomic(
            store.chapter_audio_path(book_id, int(ch["idx"]))
        )
        store.save_chapter_audio(book_id, int(ch["id"]), fp, dur, timings)

    # Save progress in Chapter 1 at 1500 ms before opening MainWindow
    store.save_playback_position(book_id, 1, 1500, touch_last_played=True)

    win = MainWindow(store, verify_models_on_start=False)
    win.player.set_volume(0.0)
    try:
        # Cold Resume: no book loaded in player yet, DB has ch=1 pos=1500 -> shows Resume
        win._open_book_page(book_id)
        assert win.book_page.play_btn.text() == strings.ACTION_RESUME

        # Clicking Resume loads Chapter 1 at ~1500ms, starts playback, and updates button to Pause
        win.book_page.play_btn.click()
        assert _wait_until(lambda: win.player.is_playing())
        assert win.player.current_chapter_idx == 1
        assert abs(win.player.position_ms() - 1500) < 800
        assert win.book_page.play_btn.text() == "Pause"

        # Clicking Pause pauses playback and switches button back to Resume
        win.book_page.play_btn.click()
        assert _wait_until(lambda: not win.player.is_playing())
        assert win.book_page.play_btn.text() == strings.ACTION_RESUME
        paused_pos = win.player.position_ms()
        assert paused_pos >= 1200

        # Clicking Resume again resumes in-place without resetting position to 0
        win.book_page.play_btn.click()
        assert _wait_until(lambda: win.player.is_playing())
        assert win.book_page.play_btn.text() == "Pause"
        assert abs(win.player.position_ms() - paused_pos) < 800
    finally:
        win.player.clear_book()
        win.close()


def test_dropdown_selection_qss_back_button_popups_and_icons(tmp_path: Path) -> None:
    from PySide6.QtGui import QPalette

    from app.ui.add_book_dialog import AddSourceDialog
    from app.ui.theme import (
        build_stylesheet,
        confirm_dialog,
        prompt_text_dialog,
        resolve_tokens,
        warning_dialog,
    )

    app = _get_app()
    for mode in ("dark", "light", "sepia"):
        tokens = resolve_tokens(mode)
        qss = build_stylesheet(tokens)
        assert "QComboBox QAbstractItemView::item:selected" in qss
        assert "QComboBox QAbstractItemView::item:hover" in qss
        assert f"background-color: {tokens.brand_500}" in qss

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Branding Test Book",
        "Author",
        3,
        [ChapterInput("Ch 1", "Sample chapter prose.", 3)],
    )
    win = MainWindow(store, verify_models_on_start=False)
    try:
        # QPalette Highlight & HighlightedText track active ThemeTokens
        assert (
            app.palette().color(QPalette.ColorRole.Highlight).name().lower()
            == win.tokens.brand_500.lower()
        )

        # BookPage back button says "Library" with '<' icon; outer & overflow action buttons have icons
        win._open_book_page(book_id)
        assert win.book_page.back_btn.text() == "Library"
        assert not win.book_page.back_btn.icon().isNull()
        assert not hasattr(win.book_page, "edit_btn")
        assert not hasattr(win.book_page, "translate_btn")
        assert not hasattr(win.book_page, "export_btn")
        assert not hasattr(win.book_page, "variant_lbl")
        assert not win.book_page.read_btn.isHidden()
        assert win.book_page.format_badge_lbl.text() == "PDF"
        assert win.book_page.full_ready_lbl.text() == "No audio"
        for btn in (
            win.book_page.gen_btn,
            win.book_page.read_btn,
            win.book_page.more_btn,
            win.book_page.pause_btn,
            win.book_page.cancel_gen_btn,
        ):
            assert not btn.icon().isNull()
        overflow_acts = [
            a for a in win.book_page._build_overflow_menu().actions() if a.text()
        ]
        assert all(not a.icon().isNull() for a in overflow_acts)
        assert [a.text() for a in overflow_acts] == [
            strings.ACTION_EDIT_METADATA,
            strings.ACTION_TRANSLATE,
            strings.ACTION_GENERATE_AUDIO,
            strings.ACTION_REMOVE,
        ]

        # ReaderView action buttons and dropdown QSS rules carry icons & selected styles
        win._open_reader_for_book(book_id)
        QApplication.processEvents()

        # Switching Reading Mode to Sepia & Light while Settings is Dark applies Reader theme to title & ReaderColumn
        win._on_theme_changed("dark")
        sepia_idx = win.reader_view.theme_combo.findData("sepia")
        win.reader_view.theme_combo.setCurrentIndex(sepia_idx)
        assert (
            "QWidget#ReaderCanvas, QWidget#ReaderColumn, QWidget#ReaderTopBar"
            in win.reader_view.canvas.styleSheet()
        )
        assert win.tokens.sepia_bg in win.reader_view.canvas.styleSheet()
        assert win.tokens.sepia_text in win.reader_view.chapter_heading_lbl.styleSheet()
        light_idx = win.reader_view.theme_combo.findData("light")
        win.reader_view.theme_combo.setCurrentIndex(light_idx)
        assert resolve_tokens("light").bg in win.reader_view.canvas.styleSheet()
        assert (
            resolve_tokens("light").text in win.reader_view.chapter_heading_lbl.styleSheet()
        )
        for btn in (
            win.reader_view.shelf_btn,
            win.reader_view.translate_btn,
            win.reader_view.bookmarks_btn,
            win.reader_view.panel_btn,
            win.reader_view.fullscreen_btn,
        ):
            assert not btn.icon().isNull()
        assert not hasattr(win.reader_view, "add_bookmark_btn")
        assert not hasattr(win.reader_view, "panel_save_bm_btn")
        assert win.reader_view.panel_btn.text() == "Options"
        assert win.reader_view.variant_combo.parent() is win.reader_view.options_host
        assert win.reader_view.translate_btn.parent() is win.reader_view.options_host
        assert (
            "QComboBox#ReaderPanelCombo QAbstractItemView::item:selected"
            in win.reader_view.canvas.styleSheet()
        )

        # SettingsView action buttons carry icons
        for btn in (
            win.settings_view.open_folder_btn,
            win.settings_view.pronunciation_btn,
            win.settings_view.clear_data_btn,
        ):
            assert not btn.icon().isNull()

        # Dialogs & popup helpers have filled PrimaryButton CTAs and button icons
        src_dlg = AddSourceDialog(win.tokens, parent=win)
        assert not src_dlg.findChildren(QPushButton)[-1].icon().isNull()
        src_dlg.reject()

        # Verify popup helper signatures & PrimaryButton creation without blocking
        import inspect

        assert "PrimaryButton" in inspect.getsource(prompt_text_dialog)
        assert "PrimaryButton" in inspect.getsource(confirm_dialog)
        assert "PrimaryButton" in inspect.getsource(warning_dialog)
    finally:
        win.player.clear_book()
        win.close()


def test_generate_primary_cta_and_distinct_translation_vs_reading_progress(
    tmp_path: Path,
) -> None:
    from app.core.translation_job import TranslationEvent
    from app.ui.theme import build_stylesheet, resolve_tokens

    _get_app()
    assert "QProgressBar#TranslationProgressBar::chunk" in build_stylesheet(
        resolve_tokens("dark")
    )

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Progress Separation Book",
        "Author",
        6,
        [
            ChapterInput("Chapter 1", "Opening prose paragraph. " * 15, 45),
            ChapterInput("Chapter 2", "Middle prose paragraph. " * 15, 45),
        ],
    )
    chs = store.get_chapters(book_id, include_text=False)
    kn_id = store.create_or_get_translation(book_id, "en_us", "kn")
    kn_chs = store.get_translation_chapters(kn_id, include_text=False)
    store.save_chapter_translation_text(kn_id, int(kn_chs[0]["id"]), "ಅಧ್ಯಾಯ 1", "ಒಂದು", 1)

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # 1. Zero audio generated -> play_btn hidden & Generate audio promoted to PrimaryButton; progress hidden at 0%
        win._open_book_page(book_id)
        assert win.book_page.play_btn.isHidden()
        assert not win.book_page.gen_btn.isHidden()
        assert win.book_page.gen_btn.objectName() == "PrimaryButton"
        assert win.book_page.progress_box.isHidden()

        # 2. Reading progress saved in Reading Mode reflects cleanly on BookPage
        store.save_reading_progress(book_id, 1, 55)
        win._open_book_page(book_id)
        assert not win.book_page.progress_box.isHidden()
        assert win.book_page.read_progress_lbl.text() == "Ch 2 of 2"
        assert win.book_page.read_pct_lbl.text() == "55%"
        assert win.book_page.progress.value() == 55
        assert win.book_page.trans_hero_box.isHidden()

        # 3. Partial translation displays a separate amber TranslationProgressBar distinct from reading progress
        win.book_page.select_translation(kn_id)
        assert not win.book_page.trans_hero_box.isHidden()
        assert win.book_page.trans_hero_bar.objectName() == "TranslationProgressBar"
        assert (
            "Translation progress (Kannada) · 1/2 chapters (50%)"
            in win.book_page.trans_hero_lbl.text()
        )
        assert win.book_page.progress.value() == 0

        # Live translation event drives trans_panel (amber), NOT gen_panel (audio green)
        ev = TranslationEvent(
            kind="progress",
            book_id=book_id,
            translation_id=kn_id,
            target_language="kn",
            chapter_idx=1,
            total_chapters=2,
            done_chapters=1,
            chapter_pct=40,
            eta_seconds=12,
        )
        win.book_page.update_translation_event(ev)
        assert not win.book_page.trans_panel.isHidden()
        assert win.book_page.gen_panel.isHidden()
        assert win.book_page.trans_live_progress.objectName() == "TranslationProgressBar"
        assert "Translating to Kannada" in win.book_page.trans_status_lbl.text()

        # ReaderView hides top-bar reading progress while showing amber translation progress when active
        win._open_reader_for_book_variant(book_id, kn_id, from_book_page=True)
        QApplication.processEvents()
        assert not hasattr(win.reader_view, "read_progress_lbl")
        win.reader_view.update_translation_progress(
            book_id, kn_id, "Translating Kannada · Ch 2/2", active=True
        )
        assert not win.reader_view.trans_progress_box.isHidden()
        assert "Translating Kannada" in win.reader_view.trans_progress_lbl.text()

        # 4. Once audio exists for a chapter -> play_btn owns PrimaryButton and gen_btn reverts to secondary
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, "Opening prose paragraph.", 0, 24, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, tim = acc.write_atomic(store.chapter_audio_path(book_id, 0))
        store.save_chapter_audio(book_id, int(chs[0]["id"]), fp, dur, tim)
        win.book_page.select_translation(None)
        win._open_book_page(book_id)
        assert not win.book_page.play_btn.isHidden()
        assert win.book_page.play_btn.objectName() == "PrimaryButton"
        assert not win.book_page.gen_btn.isHidden()
        assert win.book_page.gen_btn.objectName() == ""
        assert win.book_page.gen_btn.text() == "Finish audio (1)"
    finally:
        win.player.clear_book()
        win.close()


def test_reader_back_options_no_click_play_and_right_click_bookmarking(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest

    from app.ui import reader_view as rv_mod

    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Reader Overhaul Book",
        "Author",
        4,
        [
            ChapterInput(
                "Chapter 1",
                "Opening paragraph.\n\n"
                + "\n\n".join(
                    f"Filler paragraph {i} with enough reading prose to span multiple lines."
                    for i in range(40)
                )
                + "\n\nTarget passage to bookmark cleanly.",
                360,
            ),
            ChapterInput("Chapter 2", "Second chapter text for switching.", 5),
        ],
    )
    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1000, 640)
    win.show()
    try:
        # 1. Library -> BookPage -> Reading Mode (outer button) -> Back returns to BookPage (not Library/shelf)
        win._open_book_page(book_id)
        assert win.stack.currentWidget() is win.book_page
        win.book_page.read_btn.click()
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.stack.currentWidget() is win.reader_view.canvas
        assert win.reader_view._return_to_book_page is True
        win.reader_view.shelf_btn.click()
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.book_page

        # 2. Reading Mode shelf -> card open -> Back returns to Reading Mode shelf
        win._switch_nav("reader")
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.stack.currentWidget() is win.reader_view.shelf_page
        win.reader_view._open_book_from_shelf(book_id)
        QApplication.processEvents()
        assert win.reader_view.stack.currentWidget() is win.reader_view.canvas
        assert win.reader_view._return_to_book_page is False
        win.reader_view.shelf_btn.click()
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.stack.currentWidget() is win.reader_view.shelf_page

        # 3. Options panel holds Language + Translate, top bar has no progress badge or add-bookmark button
        win._open_book_page(book_id)
        win.book_page.read_btn.click()
        QApplication.processEvents()
        assert win.reader_view.panel_btn.text() == "Options"
        assert not hasattr(win.reader_view, "read_progress_box")
        assert not hasattr(win.reader_view, "add_bookmark_btn")
        win.reader_view.panel_btn.click()
        QApplication.processEvents()
        assert not win.reader_view.settings_panel.isHidden()
        assert not win.reader_view.variant_combo.isHidden()
        assert not win.reader_view.translate_btn.isHidden()

        # 4. Left-clicking text in ReaderTextEdit uses IBeam cursor and does NOT start audio playback
        assert (
            win.reader_view.text_edit.viewport().cursor().shape()
            == Qt.CursorShape.IBeamCursor
        )
        play_calls = 0
        orig_load = win.player.load_book

        def _spy_load(*args, **kwargs):
            nonlocal play_calls
            play_calls += 1
            return orig_load(*args, **kwargs)

        monkeypatch.setattr(win.player, "load_book", _spy_load)
        QTest.mouseClick(
            win.reader_view.text_edit.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            QPoint(30, 30),
        )
        QApplication.processEvents()
        assert play_calls == 0
        assert not win.player.is_playing()

        # 5. Empty Bookmarks panel explains how to add bookmarks by right-clicking
        win.reader_view.bookmarks_btn.click()
        QApplication.processEvents()
        assert not win.reader_view.bookmarks_panel.isHidden()
        assert not win.reader_view.bm_empty_lbl.isHidden()
        assert "right-click" in win.reader_view.bm_empty_lbl.text().lower()

        # 6. Selecting text and choosing "Add to bookmark" in context menu saves bookmark & clicking jumps to it
        monkeypatch.setattr(
            rv_mod,
            "prompt_text_dialog",
            lambda *args, **kwargs: ("Selected Spot Note", True),
        )
        doc_text = win.reader_view.text_edit.toPlainText()
        target_start = doc_text.index("Target passage to bookmark cleanly.")
        cur = QTextCursor(win.reader_view.text_edit.document())
        cur.setPosition(target_start)
        cur.setPosition(
            target_start + len("Target passage"), QTextCursor.MoveMode.KeepAnchor
        )
        win.reader_view.text_edit.setTextCursor(cur)

        menu = win.reader_view.text_edit.build_context_menu(QPoint(40, 40))
        bm_actions = [a for a in menu.actions() if a.text() == "Add bookmark"]
        assert len(bm_actions) == 1
        assert not bm_actions[0].icon().isNull()
        bm_actions[0].trigger()
        QApplication.processEvents()

        saved = store.list_bookmarks(book_id)
        assert len(saved) == 1
        assert saved[0]["note"] == "Selected Spot Note"
        assert "Target passage" in saved[0]["excerpt"]
        assert win.reader_view.bm_empty_lbl.isHidden()

        win.reader_view.text_edit.verticalScrollBar().setValue(0)
        from app.ui.reader_view import _ClickableBookmarkCard

        cards = win.reader_view.bm_list_host.findChildren(
            _ClickableBookmarkCard, "ReaderBookmarkCard"
        )
        assert len(cards) == 1
        QTest.mouseClick(
            cards[0],
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            QPoint(16, 16),
        )
        QApplication.processEvents()
        assert win.reader_view.text_edit.verticalScrollBar().value() > 0
    finally:
        win.player.clear_book()
        win.close()


def test_library_card_cover_overlay_duration_unopened_and_center_play_pause(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtWidgets import QProgressBar

    from app.core.chapters import format_cover_duration
    from app.ui.library_view import CARD_COVER_H, CARD_COVER_W, BookCard

    assert format_cover_duration((20 * 3600 + 10 * 60) * 1000) == "20h 10m"
    assert format_cover_duration(3 * 3600 * 1000) == "3h"
    assert format_cover_duration(45 * 60 * 1000) == "45m"
    assert format_cover_duration(12 * 1000) == "< 1m"
    assert format_cover_duration(0) == ""

    _get_app()
    store = BookStorage(tmp_path)
    no_audio_id = store.create_book(
        "Unready PDF Book",
        "Author A",
        4,
        [ChapterInput("Ch 1", "Plain text.", 2)],
        source_type="pdf_tts",
        source_format="pdf",
    )
    audio_id = store.create_book(
        "Playable Audiobook",
        "Author B",
        6,
        [
            ChapterInput("Ch 1", "Chapter one text.", 3),
            ChapterInput("Ch 2", "Chapter two text.", 3),
        ],
        source_type="epub_tts",
        source_format="epub",
    )
    chs = store.get_chapters(audio_id, include_text=False)
    for idx, ch in enumerate(chs):
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, f"Chapter {idx + 1} text.", 0, 15, "sentence"),
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, _dur, tim = acc.write_atomic(store.chapter_audio_path(audio_id, idx))
        # Use 10h 05m per chapter => 20h 10m total across both chapters
        store.save_chapter_audio(
            audio_id, int(ch["id"]), fp, (10 * 3600 + 5 * 60) * 1000, tim
        )

    win = MainWindow(store, verify_models_on_start=False)
    win.player.set_volume(0.0)
    win.resize(1000, 640)
    win.show()
    try:
        win._switch_nav("library")
        QApplication.processEvents()
        cards = {c.book_id: c for c in win.library_view.grid_host.findChildren(BookCard)}
        assert set(cards.keys()) == {no_audio_id, audio_id}

        # 1. No external QProgressBar and no top-left badge on thumbnails; BookPage shows badges inside
        unready_card = cards[no_audio_id]
        assert unready_card.findChildren(QProgressBar) == []
        assert unready_card.badge_label.isHidden()
        assert unready_card.duration_label.isHidden()
        assert unready_card.progress_overlay.isHidden()

        win._open_book_page(no_audio_id)
        assert win.book_page.format_badge_lbl.text() == "PDF"
        assert win.book_page.full_ready_lbl.text() == "No audio"

        # 2. Unopened audiobook shows "20h 10m" pill and hides progress bar until opened
        audio_card = cards[audio_id]
        assert audio_card.badge_label.isHidden()
        assert not audio_card.duration_label.isHidden()
        assert audio_card.duration_label.text() == "20h 10m"
        assert audio_card.progress_overlay.isHidden()

        # 3. Centered Play button on hover toggles Play <-> Pause live
        win._switch_nav("library")
        QApplication.processEvents()
        audio_card = next(
            c
            for c in win.library_view.grid_host.findChildren(BookCard)
            if c.book_id == audio_id
        )
        audio_card.enterEvent(
            QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10))
        )
        assert audio_card.play_btn is not None
        assert not audio_card.play_btn.isHidden()
        center = audio_card.play_btn.geometry().center()
        assert abs(center.x() - CARD_COVER_W // 2) <= 2
        assert abs(center.y() - CARD_COVER_H // 2) <= 2
        assert audio_card.play_btn.toolTip() == strings.ACTION_PLAY

        audio_card.play_btn.click()
        assert _wait_until(lambda: win.player.is_playing())
        assert audio_card.play_btn.toolTip() == "Pause"

        audio_card.play_btn.click()
        assert _wait_until(lambda: not win.player.is_playing())
        assert audio_card.play_btn.toolTip() == strings.ACTION_PLAY

        # 4. Playback position in Chapter 2 yields ~50% cumulative cover overlay progress bar
        store.save_playback_position(audio_id, 1, 5000, touch_last_played=True)
        win.library_view.refresh()
        QApplication.processEvents()
        reloaded_card = next(
            c
            for c in win.library_view.grid_host.findChildren(BookCard)
            if c.book_id == audio_id
        )
        assert reloaded_card._progress_pct >= 50
        assert not reloaded_card.progress_overlay.isHidden()
        assert not reloaded_card.duration_label.isHidden()
    finally:
        win.player.clear_book()
        win.close()


def test_edit_book_dialog_no_overlap_button_styles_and_focus(tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint, QRect

    from app.ui.edit_book_dialog import EditBookDialog
    from app.ui.theme import resolve_tokens

    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Children of Memory",
        "Adrian Tchaikovsky",
        10,
        [ChapterInput(f"Chapter {i + 1}", "Sample text.", 2) for i in range(6)],
    )

    def _dlg_rect(dlg: EditBookDialog, w) -> QRect:
        tl = w.mapTo(dlg, QPoint(0, 0))
        return QRect(tl, w.size())

    dlg = EditBookDialog(store, book_id, resolve_tokens("dark"))
    dlg.show()
    QApplication.processEvents()
    try:
        assert dlg.focusWidget() is dlg.title_edit
        assert dlg.cover_btn.objectName() == "DialogSecondaryButton"
        assert dlg.reset_cover_btn.objectName() == "DialogGhostButton"
        assert dlg.cancel_btn.objectName() == "DialogSecondaryButton"
        assert dlg.save_btn.objectName() == "PrimaryButton"
        assert not dlg.cover_btn.icon().isNull()
        assert not dlg.reset_cover_btn.icon().isNull()
        assert not dlg.cancel_btn.icon().isNull()
        assert not dlg.save_btn.icon().isNull()

        # Buttons fit their text labels without truncation
        assert dlg.cover_btn.width() >= dlg.cover_btn.sizeHint().width()
        assert dlg.reset_cover_btn.width() >= dlg.reset_cover_btn.sizeHint().width()

        rects = {
            "cover": _dlg_rect(dlg, dlg.cover_preview),
            "change": _dlg_rect(dlg, dlg.cover_btn),
            "reset": _dlg_rect(dlg, dlg.reset_cover_btn),
            "title": _dlg_rect(dlg, dlg.title_edit),
            "author": _dlg_rect(dlg, dlg.author_edit),
            "cancel": _dlg_rect(dlg, dlg.cancel_btn),
            "save": _dlg_rect(dlg, dlg.save_btn),
        }
        names = list(rects.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                assert not rects[names[i]].intersects(
                    rects[names[j]]
                ), f"{names[i]} overlaps {names[j]}"

        # Cover actions sit strictly below the cover preview and above Title
        assert rects["change"].top() > rects["cover"].bottom()
        assert rects["reset"].top() > rects["cover"].bottom()
        assert rects["title"].top() > rects["change"].bottom()

        # Cancel sits cleanly left of Save in the right-aligned footer
        assert rects["cancel"].right() < rects["save"].left()
        assert rects["cancel"].left() > dlg.width() * 0.45
        assert rects["cancel"].top() > rects["author"].bottom()

        # Reset cover updates staged cover; Cancel leaves DB unchanged
        dlg.title_edit.setText("Should Not Persist")
        dlg._reset_cover()
        assert dlg._cover_changed is True
        dlg.reject()
        reloaded = store.get_book(book_id)
        assert reloaded is not None
        assert reloaded["title"] == "Children of Memory"
    finally:
        dlg.close()


def test_add_dialogs_layout_stepper_dropzone_and_cover_actions(tmp_path: Path) -> None:
    """Verify AddSourceDialog cards, full-space Step 1 drop zones, WizardStepper, and Step 2 cover controls."""
    from PySide6.QtCore import QPoint, QRect

    from app.ui.add_book_dialog import AddBookDialog, AddSourceDialog
    from app.ui.import_audio_dialog import ImportAudiobookDialog
    from app.ui.theme import resolve_tokens

    _get_app()
    tokens = resolve_tokens("dark")
    store = BookStorage(tmp_path)

    # 1. AddSourceDialog cards have generous height and do not clip or overlap
    src_dlg = AddSourceDialog(tokens)
    src_dlg.show()
    QApplication.processEvents()
    try:
        assert src_dlg.pdf_btn.height() >= 150
        assert src_dlg.audio_btn.height() >= 150
        pdf_rect = QRect(
            src_dlg.pdf_btn.mapTo(src_dlg, QPoint(0, 0)), src_dlg.pdf_btn.size()
        )
        aud_rect = QRect(
            src_dlg.audio_btn.mapTo(src_dlg, QPoint(0, 0)), src_dlg.audio_btn.size()
        )
        assert not pdf_rect.intersects(aud_rect)
        assert src_dlg.selected_kind == "pdf"
        src_dlg.audio_btn.click()
        assert src_dlg.selected_kind == "audio"
        src_dlg.pdf_btn.click()
        assert src_dlg.selected_kind == "pdf"
        src_dlg.next_btn.click()
        assert src_dlg.selected_kind == "pdf"
    finally:
        src_dlg.close()

    # 2. AddBookDialog: WizardStepper, full-height Step 1 drop zone, Step 2 Change + Reset cover
    book_dlg = AddBookDialog(store, tokens, models_ok=True)
    book_dlg.show()
    QApplication.processEvents()
    try:
        assert len(book_dlg.stepper.step_labels) == 4
        assert book_dlg.drop_zone.height() >= book_dlg.stack.height() * 0.85
        assert book_dlg.next_btn.isHidden()

        book_dlg._set_step(1)
        QApplication.processEvents()
        assert book_dlg.next_btn.isVisible()
        assert book_dlg.cover_btn.objectName() == "DialogSecondaryButton"
        assert book_dlg.reset_cover_btn.objectName() == "DialogGhostButton"
        assert not book_dlg.cover_btn.icon().isNull()
        assert not book_dlg.reset_cover_btn.icon().isNull()
        assert book_dlg.cover_btn.width() >= book_dlg.cover_btn.sizeHint().width()
        assert (
            book_dlg.reset_cover_btn.width() >= book_dlg.reset_cover_btn.sizeHint().width()
        )
        book_dlg._reset_cover()
        assert book_dlg._staged_cover.is_file()

        # Step 3 shows 2 mode cards (Read only vs With audio) + independent Translate toggle below
        from app.ui.add_book_dialog import (
            MODE_READ_LISTEN,
            MODE_READ_ONLY,
        )

        book_dlg._set_step(2)
        QApplication.processEvents()
        assert not book_dlg.stack.widget(2).isAncestorOf(book_dlg.voice_config_panel)
        assert book_dlg.stack.widget(3).isAncestorOf(book_dlg.voice_config_panel)
        cards = [
            book_dlg.mode_cards[m]
            for m in (
                MODE_READ_ONLY,
                MODE_READ_LISTEN,
            )
        ]
        for card in cards:
            assert card.isVisible()
            assert card.width() >= 220
            assert card.height() >= 76
        assert cards[0].y() == cards[1].y()
        assert cards[0].x() < cards[1].x()
        assert not book_dlg.translate_card.isHidden()
        assert book_dlg.translate_card.y() > cards[0].y()
        # Clicking Read only updates primary CTA and keeps Translate panel collapsed while unchecked
        cards[0].click()
        QApplication.processEvents()
        assert book_dlg.lang_config_card.isHidden()
        assert book_dlg.next_btn.text() == "Save book"
        # Audio mode shows Next on Step 3 and audio options on Step 4
        cards[1].click()
        QApplication.processEvents()
        assert book_dlg.next_btn.text() == "Next"
        book_dlg._set_step(3)
        QApplication.processEvents()
        assert book_dlg.voice_config_panel.isVisible()
        assert not hasattr(book_dlg.voice_selector, "country_combo")
        assert not hasattr(book_dlg.voice_selector, "language_combo")
        import re

        for idx in range(book_dlg.voice_selector.voice_combo.count()):
            lbl = book_dlg.voice_selector.voice_combo.itemText(idx)
            assert re.fullmatch(r"[A-Za-z]+ \((Female|Male)\)", lbl), lbl

        # Voice UI: 4 separate non-overlapping cards (Voice, Tone, Character Voices, Pronunciation)
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QScrollArea

        vs = book_dlg.voice_selector
        assert vs.language_hint_lbl.isHidden()
        assert vs.voice_card.isVisible()
        assert vs.style_panel.isVisible()
        assert book_dlg.smart_voice_card.isVisible()
        assert book_dlg.smart_voice_title_lbl.text() == "Character Voices"
        assert book_dlg.smart_voice_chk.accessibleName() == "Character Voices"
        assert book_dlg.smart_voice_chk.x() > book_dlg.smart_voice_title_lbl.x()
        assert "—" not in book_dlg.smart_voice_hint.text()
        assert vs.utility_card.isVisible()
        assert vs.advanced_tone_row.isHidden()
        assert vs.voice_card.y() + vs.voice_card.height() <= vs.style_panel.y()
        assert vs.style_panel.y() + vs.style_panel.height() <= book_dlg.smart_voice_card.y()
        assert (
            book_dlg.smart_voice_card.y() + book_dlg.smart_voice_card.height()
            <= vs.utility_card.y()
        )
        assert vs.accent_combo.y() == vs.emotion_combo.y()
        assert vs.accent_strength_slider.y() == vs.emotion_strength_slider.y()
        assert vs.accent_combo.width() >= 200
        assert vs.accent_strength_slider.width() >= 200
        step4_scroll = book_dlg.stack.widget(3).findChild(QScrollArea)
        assert step4_scroll is not None
        assert (
            step4_scroll.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

        vs.tune_toggle_btn.click()
        QApplication.processEvents()
        assert vs.advanced_tone_row.isVisible()
        assert vs.pitch_slider.width() >= 200
    finally:
        book_dlg.close()

    # 3. ImportAudiobookDialog: WizardStepper, full-height Step 1 drop zone, Step 2 Change + Reset cover
    aud_dlg = ImportAudiobookDialog(store, tokens)
    aud_dlg.show()
    QApplication.processEvents()
    try:
        assert len(aud_dlg.stepper.step_labels) == 2
        assert aud_dlg.drop_zone.height() >= aud_dlg.stack.height() * 0.85
        assert book_dlg.size() == aud_dlg.size()
        assert book_dlg.height() <= 600

        aud_dlg._set_step(1)
        QApplication.processEvents()
        assert aud_dlg.change_cover_btn.objectName() == "DialogSecondaryButton"
        assert aud_dlg.reset_cover_btn.objectName() == "DialogGhostButton"
        assert not aud_dlg.change_cover_btn.icon().isNull()
        assert not aud_dlg.reset_cover_btn.icon().isNull()
        assert (
            aud_dlg.change_cover_btn.width() >= aud_dlg.change_cover_btn.sizeHint().width()
        )
        assert aud_dlg.reset_cover_btn.width() >= aud_dlg.reset_cover_btn.sizeHint().width()
        aud_dlg._reset_cover()
        assert aud_dlg._staged_cover.is_file()
    finally:
        aud_dlg.close()


def test_player_bar_seek_slider_click_and_theme(tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from app.ui.player_bar import SeekSlider
    from app.ui.theme import resolve_tokens

    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Scrubber Book",
        "Tester",
        2,
        [ChapterInput("Chapter One", "Hello world. Second sentence here.", 5)],
    )
    ch = store.get_chapters(book_id)[0]
    acc = ChapterAudioAccumulator()
    audio = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
    acc.add_segment(
        TextSegment(0, "Hello world.", 0, len("Hello world."), "sentence"),
        audio,
        "zonos_savannah",
        is_last=False,
    )
    acc.add_segment(
        TextSegment(
            1,
            "Second sentence here.",
            len("Hello world.") + 1,
            len("Hello world. Second sentence here."),
            "sentence",
        ),
        audio,
        "zonos_savannah",
        is_last=True,
    )
    fp, dur_ms, timings = acc.write_atomic(
        store.chapter_audio_path(book_id, int(ch["idx"]))
    )
    store.save_chapter_audio(book_id, int(ch["id"]), fp, dur_ms, timings)

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        assert win.player.load_book(book_id, chapter_idx=0, position_ms=0, autoplay=False)
        assert _wait_until(lambda: win.player.duration_ms() >= 3500)

        slider = win.player_bar.seek_slider
        assert isinstance(slider, SeekSlider)
        assert slider.height() <= 22
        assert slider.width() >= 100

        mid = QPoint(slider.width() // 2, slider.height() // 2)
        QTest.mousePress(
            slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, mid
        )
        QTest.mouseRelease(
            slider, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, mid
        )
        QApplication.processEvents()

        expected_mid = win.player.duration_ms() // 2
        assert abs(slider.value() - expected_mid) < max(600, win.player.duration_ms() // 6)
        assert abs(win.player.position_ms() - expected_mid) < max(
            700, win.player.duration_ms() // 5
        )

        for mode in ("dark", "light", "sepia"):
            tok = resolve_tokens(mode)
            win.player_bar.apply_theme(tok)
            QApplication.processEvents()
            pixmap = slider.grab()
            assert not pixmap.isNull()
            assert slider.tokens.brand_500 == tok.brand_500
    finally:
        win.player.clear_book()
        win.close()


def test_book_page_chapter_row_left_meta_and_m4b_download_hiding(tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint

    from app.core.audio_import import copy_audiobook_files, probe_audiobook_sources
    from app.core.storage import ImportedAudioChapterInput, validate_uuid
    from tests.test_audio_import import build_test_m4b

    _get_app()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    m4b_path = src_dir / "anthology.m4b"
    build_test_m4b(
        m4b_path,
        seconds=4,
        chapters_chpl=[(0, "Part I"), (2, "Part II")],
    )
    extracted = probe_audiobook_sources([m4b_path])
    store = BookStorage(tmp_path / "data")
    book_id = validate_uuid("eeeeeeee-ffff-4aaa-8bbb-111111111111")
    store.ensure_book_dirs(book_id)
    copied_rows = copy_audiobook_files(extracted.chapters, store.audio_dir(book_id))
    store.create_imported_audiobook(
        title=extracted.title,
        author=extracted.author,
        source_format="m4b",
        chapters=[
            ImportedAudioChapterInput(
                title=ch_title,
                audio_path=dest_path,
                audio_start_ms=start_ms,
                duration_ms=dur_ms,
            )
            for ch_title, dest_path, start_ms, dur_ms in copied_rows
        ],
        book_id=book_id,
    )

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win._open_book_page(book_id)
        QApplication.processEvents()
        row0 = win.book_page.list_layout.itemAt(0).widget()
        row1 = win.book_page.list_layout.itemAt(1).widget()
        assert row0 is not None and row1 is not None
        assert row0.height() == row1.height() == 56

        play_btn = row0.findChild(QPushButton, "IconButton")
        play_btn1 = row1.findChild(QPushButton, "IconButton")
        export_btn = row0.findChild(QPushButton, "ChapterExportButton")
        assert play_btn is not None and not play_btn.isHidden() and play_btn.isEnabled()
        assert play_btn1 is not None and not play_btn1.isHidden() and play_btn1.isEnabled()
        # Shared multi-chapter M4B does not support per-chapter export -> Download button stays hidden
        assert (
            export_btn is not None and export_btn.isHidden() and not export_btn.isEnabled()
        )

        # No plain QWidget wrappers inside row cards (prevents dark background box)
        assert all(
            isinstance(ch, (QLabel, QPushButton))
            for ch in row0.children()
            if ch.isWidgetType()
        )

        # Metadata label sits horizontally beside the chapter title (not stacked below)
        title_lbl = next(lbl for lbl in row0.findChildren(QLabel) if lbl.text() == "Part I")
        dur_lbl = next(
            lbl
            for lbl in row0.findChildren(QLabel)
            if "·" in lbl.text() and "Starts" not in lbl.text()
        )
        assert abs(title_lbl.geometry().center().y() - dur_lbl.geometry().center().y()) <= 4
        assert (
            dur_lbl.mapTo(row0, QPoint(0, 0)).x() > title_lbl.mapTo(row0, QPoint(0, 0)).x()
        )
        assert dur_lbl.mapTo(row0, QPoint(0, 0)).x() < row0.width() // 2
        assert play_btn.x() > row0.width() * 2 // 3

        # Chapter button starts as Play, turns to Pause while chapter plays, and reverts when paused
        assert play_btn.toolTip() == strings.ACTION_PLAY
        assert play_btn1.toolTip() == strings.ACTION_PLAY
        play_btn.click()
        assert _wait_until(
            lambda: win.player.is_playing() and play_btn.toolTip() == "Pause"
        )
        assert play_btn1.toolTip() == strings.ACTION_PLAY

        play_btn.click()
        assert _wait_until(
            lambda: (not win.player.is_playing())
            and play_btn.toolTip() == strings.ACTION_PLAY
        )
    finally:
        win.player.clear_book()
        win.close()


def test_step2_no_per_chapter_word_count_and_closed_wheel_guard(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QCoreApplication, QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QComboBox, QLineEdit, QScrollArea, QSlider

    from app.core.chapters import EditableChapter
    from app.ui.add_book_dialog import AddBookDialog
    from app.ui.theme import install_wheel_guard, resolve_tokens

    app = _get_app()
    tokens = resolve_tokens("dark")
    store = BookStorage(tmp_path)

    # 1. AddBookDialog Step 2 omits per-chapter word count while keeping summary & cursor at 0
    dlg = AddBookDialog(store, tokens, models_ok=True)
    dlg._chapters = [
        EditableChapter(
            "PAST 1: JUST ANOTHER GENESIS WITH A VERY LONG CHAPTER TITLE",
            "One two three.",
            3,
        ),
        EditableChapter("EPIGRAPH", "Four five.", 2),
    ]
    dlg._set_step(1)
    dlg._render_chapters()
    try:
        assert "5 words" in dlg.chapters_summary.text()
        row_labels = [
            lbl.text() for lbl in dlg.chapters_host.findChildren(QLabel) if lbl.text()
        ]
        assert not any(" w (" in txt for txt in row_labels)
        edits = dlg.chapters_host.findChildren(QLineEdit)
        assert len(edits) == 2
        assert edits[0].cursorPosition() == 0
    finally:
        dlg.reject()

    # 2. Global wheel guard blocks closed QComboBox/QSlider changes and forwards scrolling
    flt = install_wheel_guard(app)
    assert install_wheel_guard(app) is flt
    scroll = QScrollArea()
    combo = QComboBox(scroll)
    combo.addItems(["One", "Two", "Three"])
    combo.setCurrentIndex(1)
    slider = QSlider(Qt.Orientation.Horizontal, scroll)
    slider.setRange(0, 10)
    slider.setValue(5)
    scroll.setWidget(combo)
    ev = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QCoreApplication.sendEvent(combo, ev)
    assert combo.currentIndex() == 1
    ev2 = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QCoreApplication.sendEvent(slider, ev2)
    assert slider.value() == 5
    scroll.deleteLater()
    slider.deleteLater()


def test_bookmarks_card_hierarchy_play_and_reader_consistency(tmp_path: Path) -> None:
    from app.core.chapters import format_bookmark_location

    _get_app()
    assert (
        format_bookmark_location(2, chapter_title="What Has Gone Before", position_ms=2000)
        == "Ch. 3 · What Has Gone Before · 0:02"
    )
    assert (
        format_bookmark_location(
            0,
            chapter_title="Opening",
            position_ms=0,
            char_offset=12,
            language_label="Kannada",
        )
        == "Ch. 1 · Opening · Kannada"
    )

    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Bookmark Design Book",
        "Designer",
        4,
        [
            ChapterInput("Opening Remarks", "Sentence one here.", 3),
            ChapterInput("Deep Dive", "Second chapter sentence.", 3),
        ],
    )
    chs = store.get_chapters(book_id, include_text=False)
    acc = ChapterAudioAccumulator()
    acc.add_segment(
        TextSegment(0, "Sentence one here.", 0, 18, "sentence"),
        np.zeros(SAMPLE_RATE * 3, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )
    fp, dur, timings = acc.write_atomic(store.chapter_audio_path(book_id, 0))
    store.save_chapter_audio(book_id, int(chs[0]["id"]), fp, dur, timings)

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog, QLineEdit

    from app.core.storage import BOOKMARK_NOTE_MAX_CHARS
    from app.ui.theme import WrappingJumpButton, prompt_text_dialog, resolve_tokens

    assert BOOKMARK_NOTE_MAX_CHARS == 300
    over_long_note = "b" * 340
    store.add_bookmark(
        book_id,
        0,
        2000,
        note="Key thesis point",
        excerpt="Sentence one here.",
    )
    store.add_bookmark(book_id, 0, 2500, note=over_long_note, excerpt="Ignored line.")
    store.add_bookmark(book_id, 1, 0, char_offset=5)
    saved_notes = [bm["note"] for bm in store.list_bookmarks(book_id)]
    assert len(saved_notes[1]) == 300

    # Verify prompt_text_dialog enforces max_length=300 and shows a live character counter
    tok = resolve_tokens("dark")
    seen_counter: list[tuple[int, str]] = []

    def _inspect_dialog() -> None:
        dlg = QApplication.activeModalWidget()
        if isinstance(dlg, QDialog):
            le = dlg.findChild(QLineEdit)
            if le is not None:
                le.setText("c" * 320)
                cnt = next(
                    (
                        lbl.text()
                        for lbl in dlg.findChildren(QLabel)
                        if "/ 300" in lbl.text()
                    ),
                    "",
                )
                seen_counter.append((le.maxLength(), cnt))
            dlg.accept()

    QTimer.singleShot(30, _inspect_dialog)
    typed, ok = prompt_text_dialog(
        None,
        "Add bookmark",
        "Note (optional)",
        tokens=tok,
        max_length=BOOKMARK_NOTE_MAX_CHARS,
    )
    assert ok and len(typed) == 300
    assert seen_counter == [(300, "300 / 300")]

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win._open_book_page(book_id)
        win.book_page._select_section("bookmarks")
        QApplication.processEvents()

        cards = [
            win.book_page.bm_layout.itemAt(i).widget()
            for i in range(win.book_page.bm_layout.count())
        ]
        assert len(cards) == 3
        noted_card, long_card, plain_card = cards[0], cards[1], cards[2]
        assert noted_card is not None and long_card is not None and plain_card is not None
        assert noted_card.objectName() == "BookmarkCard"
        assert long_card.objectName() == "BookmarkCard"
        assert plain_card.objectName() == "BookmarkCard"
        assert all(
            isinstance(ch, (QLabel, QPushButton))
            for ch in noted_card.children()
            if ch.isWidgetType()
        )

        # Noted card elevates note cleanly, omits the 3rd-line excerpt, and wraps vertically when long
        noted_jump = noted_card.findChild(WrappingJumpButton, "BookmarkJumpButton")
        assert noted_jump is not None
        assert noted_jump.text() == "Key thesis point"
        noted_labels = [lbl.text() for lbl in noted_card.findChildren(QLabel) if lbl.text()]
        assert "Ch. 1 · Opening Remarks · 0:02" in noted_labels
        assert "“Sentence one here.”" not in noted_labels
        assert not any(" at " in txt for txt in noted_labels)

        # Unbroken 300-char note extends card height without widening past the scroll viewport
        vp_w = win.book_page.bm_scroll.viewport().width()
        assert long_card.height() > noted_card.height()
        assert long_card.width() <= vp_w + 2
        del_btn = long_card.findChildren(QPushButton, "IconButton")[-1]
        assert del_btn.geometry().right() <= long_card.width()

        # Unnoted card shows chapter title as primary jump button + timecode beside it
        plain_jump = plain_card.findChild(WrappingJumpButton, "BookmarkJumpButton")
        assert plain_jump is not None
        assert plain_jump.text() == "Ch. 2 · Deep Dive"

        # Right-side action buttons include Play, Open in Reading Mode, Edit, Delete
        noted_tooltips = [
            b.toolTip()
            for b in noted_card.findChildren(QPushButton, "IconButton")
            if not b.isHidden()
        ]
        assert "Play from bookmark" in noted_tooltips
        assert "Open in Reading Mode" in noted_tooltips
        assert "Edit bookmark" in noted_tooltips
        assert "Delete bookmark" in noted_tooltips

        # ReaderView renders note, selected excerpt, and matching elided location copy
        win._open_reader_for_book_variant(book_id, None, from_book_page=True)
        QApplication.processEvents()
        reader_labels = [
            lbl.text()
            for lbl in win.reader_view.bm_list_host.findChildren(QLabel)
            if lbl.text()
        ]
        assert "Key thesis point" in reader_labels
        assert "\u201cSentence one here.\u201d" in reader_labels
        assert "Ch. 1 · Opening Remarks · 0:02" in reader_labels
    finally:
        win.player.clear_book()
        win.close()
