"""Comprehensive tests for Audioworm rebrand, Sepia theme, square covers, metadata edit, mute/speed, chapters overlay, and PDF reader shelf."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QPushButton

from app.core.audio_import import copy_audiobook_files, probe_audiobook_sources
from app.core.pdf_import import COVER_HEIGHT, COVER_WIDTH
from app.core.storage import (
    BookStorage,
    ChapterInput,
    ImportedAudioChapterInput,
    validate_uuid,
)
from app.ui import strings
from app.ui.add_book_dialog import AddSourceDialog
from app.ui.book_page import BOOK_COVER_H, BOOK_COVER_W
from app.ui.edit_book_dialog import EditBookDialog
from app.ui.library_view import CARD_COVER_H, CARD_COVER_W
from app.ui.main_window import MainWindow
from app.ui.theme import SEPIA_TOKENS, load_app_icon, load_logo_pixmap, resolve_tokens
from tests.test_audio_import import build_test_m4b


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_rebrand_assets_square_dimensions_and_sepia_tokens(tmp_path: Path) -> None:
    _get_app()
    assert strings.APP_NAME == "Audioworm"
    assert not load_logo_pixmap(64).isNull()
    assert not load_app_icon().isNull()

    # Audible-style 1:1 square cover proportions everywhere
    assert COVER_WIDTH == COVER_HEIGHT == 600
    assert CARD_COVER_W == CARD_COVER_H == 180
    assert BOOK_COVER_W == BOOK_COVER_H == 220

    # App-wide Sepia theme tokens & Settings combo item
    assert resolve_tokens("sepia") is SEPIA_TOKENS
    store = BookStorage(tmp_path / "app")
    assert store.db_path.name == "audioworm.db"

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # No logo or title header above Library in sidebar
        assert win.sidebar.layout().itemAt(0).widget() is win.nav_library
        # Single Add book button in LibraryView (no separate Import button outside)
        assert not hasattr(win.library_view, "import_audio_btn")

        sepia_idx = win.settings_view.theme_combo.findData("sepia")
        assert sepia_idx >= 0
        win.settings_view.theme_combo.setCurrentIndex(sepia_idx)
        assert store.get_setting("theme") == "sepia"
        assert win.tokens is SEPIA_TOKENS

        chooser = AddSourceDialog(win.tokens, parent=win)
        assert chooser.selected_kind == "pdf"
        chooser.pdf_btn.click()
        assert chooser.selected_kind == "pdf"
        assert chooser.next_btn.isEnabled()
        chooser.next_btn.click()
        assert chooser.selected_kind == "pdf"
        chooser2 = AddSourceDialog(win.tokens, parent=win)
        chooser2.audio_btn.click()
        assert chooser2.selected_kind == "audio"
        chooser2.next_btn.click()
        assert chooser2.selected_kind == "audio"
    finally:
        win.close()


def test_audioworm_db_v5_to_v6_migration(tmp_path: Path) -> None:
    root = tmp_path / "migrated_root"
    root.mkdir()
    legacy_id = validate_uuid("11111111-2222-4333-8444-555555555555")
    with sqlite3.connect(str(root / "audioworm.db")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (5)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        BookStorage._migrate_v4(conn)
        BookStorage._migrate_v5(conn)
        conn.execute(
            """
            INSERT INTO books (
                id, title, author, page_count, voice, speed,
                created_at, last_played_at, position_ms, current_chapter, status
            ) VALUES (?, 'Legacy Title', 'Old Author', 4, 'zonos_savannah', 1.0,
                      '2026-01-01T00:00:00Z', '', 0, 0, 'ready')
            """,
            (legacy_id,),
        )

    store = BookStorage(root)
    assert store.db_path.name == "audioworm.db"
    assert store.db_path.is_file()
    book = store.get_book(legacy_id)
    assert book is not None and book["title"] == "Legacy Title"


def test_metadata_editor_player_controls_chapters_overlay_and_reader_shelf(
    tmp_path: Path,
) -> None:
    _get_app()
    store = BookStorage(tmp_path / "data")

    # 1. Create a PDF book (text only, no audio required to read!)
    pdf_id = store.create_book(
        title="Original PDF",
        author="Author A",
        page_count=12,
        chapters=[
            ChapterInput("Old Ch 1", "First chapter prose for silent reading.", 6),
            ChapterInput("Old Ch 2", "Second chapter prose.", 3),
        ],
    )

    # 2. Import a multi-chapter M4B audiobook
    m4b_src = tmp_path / "story.m4b"
    build_test_m4b(
        m4b_src, seconds=6, chapters_chpl=[(0, "Intro"), (2, "Middle"), (4, "End")]
    )
    extracted = probe_audiobook_sources([m4b_src])
    m4b_id = validate_uuid("99999999-8888-4777-8666-555555555555")
    store.ensure_book_dirs(m4b_id)
    copied = copy_audiobook_files(extracted.chapters, store.audio_dir(m4b_id))
    store.create_imported_audiobook(
        title="Original Audio",
        author="Audio Author",
        source_format="m4b",
        chapters=[ImportedAudioChapterInput(t, p, s, d) for t, p, s, d in copied],
        book_id=m4b_id,
    )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # Edit metadata dialog updates title, author, chapter names, and generates cover
        win._play_book(m4b_id)
        QApplication.processEvents()

        edit_dlg = EditBookDialog(store, m4b_id, win.tokens, parent=win)
        edit_dlg.title_edit.setText("Edited Audiobook")
        edit_dlg.author_edit.setText("New Narrator")
        edit_dlg._chapter_edits[0][1].setText("Opening Prelude")
        edit_dlg.save_and_close()
        win._on_book_metadata_saved(m4b_id)

        updated = store.get_book(m4b_id)
        assert updated is not None
        assert updated["title"] == "Edited Audiobook"
        assert updated["author"] == "New Narrator"
        assert store.get_chapters(m4b_id)[0]["title"] == "Opening Prelude"
        assert (
            win.player_bar.title_lbl.text() == "Edited Audiobook"
            or win.player_bar._full_book_title == "Edited Audiobook"
        )

        # Settings cards span full width and all 3 search bars have left-aligned search icons
        assert all(card.maximumWidth() > 10000 for card in win.settings_view._cards)
        for s_edit in (
            win.library_view.search_input,
            win.reader_view.shelf_search_input,
            win.chapters_page.search_input,
        ):
            assert s_edit.objectName() == "SearchInput"
            assert s_edit.findChild(QAction, "_leading_search_action") is not None

        # Bookmarks tab sits beside Chapters and switches the list below once bookmarked
        win._open_book_page(m4b_id)
        assert win.book_page.bm_tab_btn.isHidden()
        assert win.book_page.ch_tab_btn.isChecked()
        assert win.book_page.section_stack.currentWidget() is win.book_page.ch_scroll
        store.add_bookmark(m4b_id, 0, 1000, "Intro spot")
        win.book_page._render_bookmarks()
        assert not win.book_page.bm_tab_btn.isHidden()
        assert win.book_page.bm_tab_btn.text() == "Bookmarks (1)"
        win.book_page.bm_tab_btn.click()
        assert win.book_page.bm_tab_btn.isChecked()
        assert not win.book_page.ch_tab_btn.isChecked()
        assert win.book_page.section_stack.currentWidget() is win.book_page.bm_scroll
        assert win.book_page.bm_layout.count() == 1
        win.book_page.ch_tab_btn.click()
        assert win.book_page.section_stack.currentWidget() is win.book_page.ch_scroll
        bms = store.list_bookmarks(m4b_id)
        win.book_page._delete_bookmark(int(bms[0]["id"]))
        assert win.book_page.bm_tab_btn.isHidden()
        assert win.book_page.section_stack.currentWidget() is win.book_page.ch_scroll

        # Playback speed: +/- step by 0.1x and clicking speed pill cycles presets
        assert win.player_bar.height() == 104
        win.player.set_playback_rate(1.0)
        win.player_bar.speed_plus_btn.click()
        assert win.player.rate == 1.1
        assert win.player_bar.speed_btn.text() == "1.1x"
        win.player_bar.speed_minus_btn.click()
        assert win.player.rate == 1.0
        win.player_bar.speed_btn.click()
        assert win.player.rate == 1.25
        win.player_bar.speed_btn.click()
        assert win.player.rate == 1.5

        # Three-dots menu exposes Sleep timer and Reading Mode
        more_menu = win.player_bar._build_more_menu()
        menu_texts = [a.text() for a in more_menu.actions() if not a.isSeparator()]
        assert any("Sleep timer" in t for t in menu_texts)
        assert any("Reading Mode" in t for t in menu_texts)

        # Mute button toggles mute cleanly and auto-unmutes when volume increases
        assert not win.player.is_muted
        win.player_bar.mute_btn.click()
        assert win.player.is_muted
        win.player.set_volume(0.7)
        assert not win.player.is_muted

        # Chapters icon opens full-page overlay above PlayerBar (no Close button, Card rows)
        # and closes cleanly on second click, restoring the exact previous view.
        assert win.player_bar.cover_btn.objectName() == "PlayerCoverButton"
        assert win.player_bar.cover_btn.width() == win.player_bar.cover_btn.height() == 66
        assert not win.player_bar.cover_btn.icon().isNull()
        win._switch_nav("library")
        win.player_bar.chapters_btn.click()
        assert win.stack.currentWidget() is win.chapters_page
        assert win.player_bar.chapters_btn.property("active") == "true"
        assert win.player_bar.chapters_btn.toolTip() == "Close chapters"
        assert not hasattr(win.chapters_page, "close_btn")
        assert not any(
            btn.text().strip().lower() == "close"
            for btn in win.chapters_page.findChildren(QPushButton)
        )
        assert win.chapters_page.list_layout.count() == 3
        first_row = win.chapters_page.list_layout.itemAt(0).widget()
        assert first_row is not None and first_row.objectName() == "Card"
        assert first_row.height() == 56
        # In-place playback sync updates highlight without rebuilding rows
        win.chapters_page.sync_playback_state(1, True)
        assert win.chapters_page.list_layout.itemAt(0).widget() is first_row
        row1 = win.chapters_page.list_layout.itemAt(1).widget()
        assert row1 is not None
        assert win.tokens.brand_text in row1.title_label.styleSheet()
        # Second click on PlayerBar chapters button closes overlay back to Library
        win.player_bar.chapters_btn.click()
        assert win.stack.currentWidget() is win.library_view
        assert win.player_bar.chapters_btn.property("active") == "false"
        assert win.player_bar.chapters_btn.toolTip() == "Chapters"
        # Also restores BookPage when opened from BookPage
        win._open_book_page(pdf_id)
        win.player_bar.chapters_btn.click()
        assert win.stack.currentWidget() is win.chapters_page
        win.player_bar.chapters_btn.click()
        assert win.stack.currentWidget() is win.book_page

        # Reading Mode tab shows Library-style shelf of PDFs ONLY (excludes M4B),
        # keeps PlayerBar visible when an audiobook is loaded, and hides Needs-audio badge + hover play button
        win._switch_nav("reader")
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.stack.currentWidget() is win.reader_view.shelf_page
        assert not win.player_bar.isHidden()
        assert win.reader_view.shelf_grid.count() == 1
        assert len(win.reader_view._shelf_books) == 1
        assert win.reader_view._shelf_books[0]["id"] == pdf_id
        shelf_card = win.reader_view.shelf_grid.itemAt(0).widget()
        assert shelf_card is not None
        assert shelf_card.badge_label.isHidden()
        assert shelf_card._show_play_overlay is False
        assert shelf_card.play_btn is None

        # Opening PDF in Reading Mode stays read-only (does not hijack playing M4B),
        # keeps PlayerBar visible by default with Hide player toggle in Options
        win.resize(1200, 760)
        win.reader_view.open_book(pdf_id)
        QApplication.processEvents()
        assert win.reader_view.stack.currentWidget() is win.reader_view.canvas
        assert win.player.book_id == m4b_id
        assert not win.player_bar.isHidden()
        full_doc = win.reader_view.text_edit.toPlainText()
        assert "First chapter prose" in full_doc
        assert "Second chapter prose" in full_doc
        assert not hasattr(win.reader_view, "listen_btn")
        assert not win.reader_view.show_player_btn.isHidden()
        assert win.reader_view.show_player_btn.isChecked()
        assert win.reader_view.show_player_btn.text() == "Hide player"
        assert win.reader_view.audio_status_lbl.text() == "No audio"
        assert win.reader_view.settings_panel.isHidden()
        assert win.reader_view.text_edit.width() == win.reader_view.canvas.width()

        # Open right-side Display panel and verify layout switch inside panel
        win.reader_view.panel_btn.click()
        QApplication.processEvents()
        assert not win.reader_view.settings_panel.isHidden()

        # Switch to Chapters mode shows only the active chapter, then switch back
        ch_mode_idx = win.reader_view.view_mode_combo.findData("chapters")
        assert ch_mode_idx >= 0
        win.reader_view.view_mode_combo.setCurrentIndex(ch_mode_idx)
        assert store.get_setting("reader_view_mode") == "chapters"
        ch1_only = win.reader_view.text_edit.toPlainText()
        assert "First chapter prose" in ch1_only
        assert "Second chapter prose" not in ch1_only

        win.reader_view.chapter_combo.setCurrentIndex(1)
        ch2_only = win.reader_view.text_edit.toPlainText()
        assert "Second chapter prose" in ch2_only
        assert "First chapter prose" not in ch2_only

        full_mode_idx = win.reader_view.view_mode_combo.findData("full")
        win.reader_view.view_mode_combo.setCurrentIndex(full_mode_idx)
        assert store.get_setting("reader_view_mode") == "full"
        assert "First chapter prose" in win.reader_view.text_edit.toPlainText()
        assert "Second chapter prose" in win.reader_view.text_edit.toPlainText()

        # Full screen displays only reading text with chrome hidden, then restores cleanly
        win.reader_view.fullscreen_btn.click()
        assert win._reader_fullscreen is True
        assert win.sidebar.isHidden()
        assert win.player_bar.isHidden()
        assert win.reader_view.top_bar_widget.isHidden()
        assert win.reader_view.settings_panel.isHidden()
        assert win.reader_view.chapter_heading_lbl.isHidden()

        win._on_reader_fullscreen_toggled(False)
        assert win._reader_fullscreen is False
        assert not win.sidebar.isHidden()
        assert not win.reader_view.top_bar_widget.isHidden()
        assert not win.player_bar.isHidden()

        # Leaving Reading Mode restores PlayerBar when another audiobook is loaded
        win._switch_nav("library")
        assert not win.player_bar.isHidden()
    finally:
        win.player.clear_book()
        win.close()


def test_reader_show_player_and_clean_thumbnails_with_audio(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Audio Book",
        "Author",
        2,
        [ChapterInput("Chapter 1", "Hello world. Second sentence.", 4)],
    )
    ch = store.get_chapters(book_id, include_text=False)[0]
    mp3 = store.chapter_audio_path(book_id, 0)
    mp3.parent.mkdir(parents=True, exist_ok=True)
    mp3.write_bytes(b"ID3" + b"\x00" * 64)
    store.save_chapter_audio(book_id, int(ch["id"]), mp3, 1500, [])

    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    try:
        win._switch_nav("reader")
        assert win.player_bar.isHidden()
        shelf_card = win.reader_view.shelf_grid.itemAt(0).widget()
        assert shelf_card is not None
        assert shelf_card.badge_label.isHidden()
        assert shelf_card._show_play_overlay is False

        # Open book with audio: PlayerBar visible by default, Hide player option in Options
        win._open_reader_for_book(book_id)
        assert not win.player_bar.isHidden()
        assert win.player.book_id == book_id
        assert not win.reader_view.show_player_btn.isHidden()
        assert win.reader_view.show_player_btn.isChecked()
        assert win.reader_view.show_player_btn.text() == "Hide player"
        assert win.reader_view.audio_status_lbl.text() == "Paused"

        # Toggling Hide player OFF hides PlayerBar cleanly, toggling back ON restores it
        win.reader_view.show_player_btn.setChecked(False)
        assert win.player_bar.isHidden()
        assert win.reader_view.show_player_btn.text() == "Show player"
        win.reader_view.show_player_btn.setChecked(True)
        assert not win.player_bar.isHidden()
        assert win.reader_view.show_player_btn.text() == "Hide player"

        # Returning to Reading Mode shelf keeps PlayerBar visible when a book is loaded
        win.reader_view.show_shelf()
        assert not win.player_bar.isHidden()
        # Verify reading progress displays on the Reading Mode shelf card
        store.save_reading_progress(book_id, 0, 42)
        win.reader_view.refresh_shelf()
        card = win.reader_view.shelf_grid.itemAt(0).widget()
        assert card is not None
        assert card._progress_pct == 42
        assert not card.progress_overlay.isHidden()
        assert card.duration_label.isHidden()
    finally:
        win.player.clear_book()
        win.close()
