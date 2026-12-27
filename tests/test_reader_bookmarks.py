"""Tests for Reading Mode bookmarking, schema v9 migration, and revisiting saved spots."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import soundfile as sf
from PySide6.QtCore import QPoint
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from app.core.audio_store import SegmentTiming
from app.core.storage import CURRENT_SCHEMA_VERSION, BookStorage, ChapterInput
from app.ui.main_window import MainWindow
from app.ui.reader_view import READER_VIEW_CHAPTERS, READER_VIEW_FULL


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_bookmarks_v8_to_v9_migration_and_cascade(tmp_path: Path) -> None:
    root = tmp_path / "migrated"
    root.mkdir()
    db_path = root / "audioworm.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (8)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        BookStorage._migrate_v4(conn)
        BookStorage._migrate_v5(conn)
        BookStorage._migrate_v6(conn)
        BookStorage._migrate_v7(conn)
        BookStorage._migrate_v8(conn)

    store = BookStorage(root)
    assert CURRENT_SCHEMA_VERSION >= 9
    book_id = store.create_book(
        "Migration Book",
        "Author",
        1,
        [ChapterInput("Ch 1", "Paragraph one.\n\nParagraph two.", 4)],
    )
    tid = store.create_or_get_translation(book_id, "en_us", "fr_fr")

    bm_audio = store.add_bookmark(book_id, 0, 1200, "Audio spot")
    bm_text = store.add_bookmark(
        book_id,
        0,
        0,
        "Text spot",
        char_offset=16,
        translation_id=tid,
        excerpt="Paragraph two.",
    )
    assert bm_audio > 0 and bm_text > 0

    all_bms = store.list_bookmarks(book_id)
    assert len(all_bms) == 2
    orig_only = store.list_bookmarks(book_id, translation_id=None, filter_translation=True)
    assert [b["id"] for b in orig_only] == [bm_audio]
    assert orig_only[0]["char_offset"] == -1

    tr_only = store.list_bookmarks(book_id, translation_id=tid, filter_translation=True)
    assert [b["id"] for b in tr_only] == [bm_text]
    assert tr_only[0]["char_offset"] == 16
    assert tr_only[0]["excerpt"] == "Paragraph two."

    # Deleting translation cascades its bookmarks
    store.delete_book_translation(tid)
    remaining = store.list_bookmarks(book_id)
    assert [b["id"] for b in remaining] == [bm_audio]


def test_reader_save_revisit_delete_bookmarks_and_cross_mode(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    ch1 = "\n\n".join(
        f"Chapter one paragraph {i}. " + ("alpha beta gamma " * 6) for i in range(18)
    )
    ch2 = "\n\n".join(
        f"Chapter two paragraph {i}. "
        + ("Unique lantern marker sentence here. " if i == 10 else "delta epsilon zeta ")
        * 6
        for i in range(18)
    )
    book_id = store.create_book(
        "Long Reading Book",
        "Author",
        12,
        [
            ChapterInput("Chapter 1", ch1, 200),
            ChapterInput("Chapter 2", ch2, 200),
        ],
        source_type="epub_tts",
        source_format="epub",
    )
    kn_id = store.create_or_get_translation(book_id, "en_us", "kn")
    kn_chs = store.get_translation_chapters(kn_id, include_text=False)
    store.save_chapter_translation_text(
        kn_id,
        int(kn_chs[0]["id"]),
        "ಅಧ್ಯಾಯ 1",
        "ಮೊದಲ ಅಧ್ಯಾಯದ ವಾಕ್ಯಗಳು. " * 20,
        40,
    )
    store.save_chapter_translation_text(
        kn_id,
        int(kn_chs[1]["id"]),
        "ಅಧ್ಯಾಯ 2",
        "ಎರಡನೇ ಅಧ್ಯಾಯದ ಪ್ರಮುಖ ಸಾಲು. " * 20,
        40,
    )
    store.set_translation_text_status(kn_id, "ready")

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win._open_reader_for_book(book_id)
        QApplication.processEvents()
        reader = win.reader_view

        # Scroll down to the unique marker inside Chapter 2 in Full-book mode
        full_text = reader.text_edit.toPlainText()
        marker_pos = full_text.index("Unique lantern marker")
        c = QTextCursor(reader.text_edit.document())
        c.setPosition(marker_pos)
        rect = reader.text_edit.cursorRect(c)
        bar = reader.text_edit.verticalScrollBar()
        bar.setValue(bar.value() + rect.top() - 28)
        QApplication.processEvents()

        # Save bookmark without blocking modal prompt
        bm_id = reader.add_bookmark_at_current_position(
            prompt_note=False, note="Lantern spot"
        )
        assert bm_id is not None
        assert reader.bookmarks_btn.text() == "Bookmarks (1)"

        saved_bms = store.list_bookmarks(book_id)
        assert len(saved_bms) == 1
        bm = saved_bms[0]
        assert bm["chapter_idx"] == 1
        assert bm["char_offset"] > 0
        assert bm["translation_id"] is None
        assert bm["excerpt"]

        # Bookmarks drawer opens exclusively (closing Display) and lists bookmark card
        reader.panel_btn.setChecked(True)
        assert not reader.settings_panel.isHidden()
        reader.bookmarks_btn.setChecked(True)
        assert reader.settings_panel.isHidden()
        assert not reader.bookmarks_panel.isHidden()
        assert reader.bm_list_layout.count() == 1

        # Scroll back to top, switch to Chapters mode, and revisit saved bookmark
        bar.setValue(0)
        ch_mode_idx = reader.view_mode_combo.findData(READER_VIEW_CHAPTERS)
        reader.view_mode_combo.setCurrentIndex(ch_mode_idx)
        reader.show_chapter(0)
        QApplication.processEvents()
        assert reader._current_chapter_idx == 0

        reader.jump_to_bookmark(bm)
        QApplication.processEvents()
        assert reader._current_chapter_idx == 1
        top_pos = reader.text_edit.cursorForPosition(QPoint(16, 28)).position()
        assert abs(top_pos - int(bm["char_offset"])) < 120

        # Save a bookmark inside the Kannada translation variant, switch to Original, then revisit
        full_mode_idx = reader.view_mode_combo.findData(READER_VIEW_FULL)
        reader.view_mode_combo.setCurrentIndex(full_mode_idx)
        reader.open_book(book_id, 1, translation_id=kn_id)
        QApplication.processEvents()
        tr_bm_id = reader.add_bookmark_at_current_position(
            prompt_note=False, note="Kannada ch2"
        )
        assert tr_bm_id is not None

        reader.open_book(book_id, 0, translation_id=None)
        assert reader._translation_id is None
        tr_bm = next(b for b in store.list_bookmarks(book_id) if b["id"] == tr_bm_id)
        reader.jump_to_bookmark(tr_bm)
        assert reader._translation_id == kn_id
        assert reader._current_chapter_idx == 1

        # Revisiting from BookPage opens Reading Mode directly at the saved spot
        win._open_book_page(book_id)
        assert not win.book_page.bm_tab_btn.isHidden()

        # Editing bookmark in Reading Mode updates storage, card title, and BookPage row
        assert reader.edit_bookmark(bm_id, new_note="Edited reader note")
        QApplication.processEvents()
        updated_bm = next(b for b in store.list_bookmarks(book_id) if b["id"] == bm_id)
        assert updated_bm["note"] == "Edited reader note"
        assert reader.bm_list_layout.count() == 2
        assert reader.bm_count_lbl.text() == "2"
        assert all(
            btn.width() == 32 and btn.height() == 32
            for btn in reader.bm_list_host.findChildren(QPushButton, "ReaderBookmarkEdit")
        )
        assert all(
            btn.width() == 32 and btn.height() == 32
            for btn in reader.bm_list_host.findChildren(QPushButton, "ReaderBookmarkDel")
        )
        assert any(
            lbl.text() == "Edited reader note"
            for lbl in reader.bm_list_host.findChildren(QLabel, "ReaderBookmarkTitle")
        )
        assert len(reader.bm_list_host.findChildren(QPushButton, "ReaderBookmarkEdit")) == 2
        assert any(
            "Edited reader note" in btn.text()
            for btn in win.book_page.bm_host.findChildren(QPushButton)
        )

        # Editing bookmark from BookPage syncs back to Reading Mode drawer
        assert win.book_page.edit_bookmark(bm_id, new_note="Edited from book page")
        QApplication.processEvents()
        assert any(
            lbl.text() == "Edited from book page"
            for lbl in reader.bm_list_host.findChildren(QLabel, "ReaderBookmarkTitle")
        )
        updated_bm = next(b for b in store.list_bookmarks(book_id) if b["id"] == bm_id)

        win.book_page.bookmark_read_requested.emit(book_id, updated_bm)
        QApplication.processEvents()
        assert win.stack.currentWidget() is reader
        assert reader._translation_id is None
        assert reader._current_chapter_idx == 1

        # Deleting bookmarks updates drawer count and BookPage
        reader._delete_bookmark(bm_id)
        assert reader.bookmarks_btn.text() == "Bookmarks (1)"
        reader._delete_bookmark(tr_bm_id)
        assert reader.bookmarks_btn.text() == "Bookmarks"
        assert not reader.bm_empty_lbl.isHidden()
    finally:
        win.close()


def test_revisit_audio_only_bookmark_in_reading_mode(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    ch_text = "\n\n".join(
        [
            "Opening sentence that starts chapter one cleanly.",
            *[f"Filler paragraph {i} with enough words to scroll down." for i in range(25)],
            "Target audio sentence near the end of chapter.",
        ]
    )
    book_id = store.create_book(
        "Audio Bookmark Book",
        "Author",
        2,
        [ChapterInput("Chapter 1", ch_text, 120)],
    )
    ch = store.get_chapters(book_id, include_text=False)[0]
    wav = store.audio_dir(book_id) / "ch_001.flac"
    sf.write(str(wav), np.zeros(44100, dtype=np.float32), 44100)
    target_start = ch_text.index("Target audio sentence")
    store.save_chapter_audio(
        book_id,
        int(ch["id"]),
        wav,
        5000,
        [
            SegmentTiming(0, "Opening sentence.", 0, 50, 0, 1000, "zonos_savannah"),
            SegmentTiming(
                1,
                "Target audio sentence near the end of chapter.",
                target_start,
                len(ch_text),
                4000,
                5000,
                "zonos_savannah",
            ),
        ],
    )
    # Simulate an audio bookmark created from PlayerBar (char_offset == -1)
    bm_id = store.add_bookmark(book_id, 0, 4200, "Audio spot")
    bm = next(b for b in store.list_bookmarks(book_id) if b["id"] == bm_id)
    assert bm["char_offset"] == -1

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(900, 400)
    win.show()
    try:
        win._open_reader_for_book(book_id)
        QApplication.processEvents()
        win.reader_view.jump_to_bookmark(bm)
        QApplication.processEvents()
        assert win.reader_view.text_edit.verticalScrollBar().value() > 0
        span0 = win.reader_view._chapter_spans[0]
        target_cursor = QTextCursor(win.reader_view.text_edit.document())
        target_cursor.setPosition(span0.text_start + target_start)
        target_rect = win.reader_view.text_edit.cursorRect(target_cursor)
        vp_h = win.reader_view.text_edit.viewport().height()
        assert 0 <= target_rect.top() <= vp_h
    finally:
        win.close()


def test_add_bookmark_at_zero_position_and_book_page_shortcut(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Zero Bookmark Book",
        "Author",
        2,
        [ChapterInput("Chapter 1", "Opening sentence at zero. Second sentence.", 6)],
    )
    ch = store.get_chapters(book_id, include_text=False)[0]
    wav = store.audio_dir(book_id) / "chapter_000.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(wav), np.zeros(24000, dtype=np.float32), 24000)
    store.save_chapter_audio(
        book_id,
        int(ch["id"]),
        wav,
        1000,
        [SegmentTiming(0, "Opening sentence at zero.", 0, 25, 0, 500, "zonos_savannah")],
    )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # 1. Saving a bookmark while paused on BookPage (before player loads) saves at 0:00
        win._open_book_page(book_id)
        assert win.player.book_id is None
        bm1 = win._add_bookmark(prompt_note=False, note="Start from BookPage")
        assert bm1 is not None
        assert win.book_page.bm_tab_btn.text() == "Bookmarks (1)"

        # 2. Saving a bookmark from PlayerBar at 0:00 (char_start == 0) preserves char_offset == 0
        assert win.player.load_book(book_id, chapter_idx=0, position_ms=0, autoplay=False)
        bm2 = win._add_bookmark(prompt_note=False, note="")
        assert bm2 is not None
        saved = store.list_bookmarks(book_id)
        row2 = next(b for b in saved if b["id"] == bm2)
        assert row2["position_ms"] == 0
        assert row2["char_offset"] == 0
        assert row2["excerpt"] == "Opening sentence at zero."

        # 3. Audio bookmark with char_offset == -1 and position_ms == 0 still displays 0:00 in Reader drawer
        bm3 = store.add_bookmark(book_id, 0, 0, "Zero audio mark")
        win._open_reader_for_book(book_id)
        QApplication.processEvents()
        win.reader_view._refresh_bookmarks()
        captions = [
            lbl.text()
            for lbl in win.reader_view.bm_list_host.findChildren(
                __import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel
            )
            if lbl.text()
        ]
        assert any("0:00" in c for c in captions)
        assert bm3 is not None
    finally:
        win.player.clear_book()
        win.close()
