"""Regression tests for bookmark delete focus, pronunciation scrollbar, and reader cards."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from app.core.pronunciation import PronunciationRule
from app.core.storage import BookStorage, ChapterInput
from app.ui.main_window import MainWindow
from app.ui.pronunciation_dialog import PronunciationDialog
from app.ui.reader_view import _ClickableBookmarkCard, _ElidingLabel
from app.ui.theme import install_focus_visible_filter, resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_delete_bookmark_does_not_outline_library_nav_button(tmp_path: Path) -> None:
    """Deleting a focused bookmark card must not shift keyboard focus to Library."""
    app = _get_app()
    install_focus_visible_filter(app)
    store = BookStorage(tmp_path / "lib")
    book_id = store.create_book(
        "Focus Check Book",
        "Tester",
        2,
        [ChapterInput("Chapter 1", "Alpha beta gamma delta epsilon.", 5)],
    )
    store.add_bookmark(book_id, 0, 0, note="Note 1", char_offset=6, excerpt="beta")

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win._open_reader_for_book_variant(book_id, None, from_book_page=False)
        win.reader_view.bookmarks_btn.setChecked(True)
        QApplication.processEvents()

        lib_btn = win.nav_library
        del_btn = win.reader_view.bm_list_host.findChild(QPushButton, "ReaderBookmarkDel")
        assert del_btn is not None
        del_btn.setFocus(Qt.FocusReason.MouseFocusReason)
        QTest.mouseClick(del_btn, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert store.list_bookmarks(book_id) == []
        assert app.focusWidget() is not lib_btn
        assert lib_btn.property("focusVisible") != "true"
    finally:
        win.player.clear_book()
        win.close()


def test_pronunciation_dialog_hides_horizontal_scrollbar_with_many_rows(
    tmp_path: Path,
) -> None:
    """Adding enough rules to trigger vertical scrolling never shows a horizontal bar."""
    _get_app()
    store = BookStorage(tmp_path / "lib")
    for i in range(12):
        store.add_pronunciation_rule(
            PronunciationRule(
                f"pattern_{i}_long_word",
                f"spoken_{i}_replacement",
                match_type="word",
            )
        )
    dlg = PronunciationDialog(store, resolve_tokens("dark"))
    dlg.show()
    QApplication.processEvents()
    try:
        assert (
            dlg.table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        assert not dlg.table.horizontalScrollBar().isVisible()
        total_w = sum(dlg.table.columnWidth(c) for c in range(dlg.table.columnCount()))
        assert total_w <= dlg.table.viewport().width()
    finally:
        dlg.reject()
        dlg.deleteLater()
        QApplication.processEvents()


def test_reader_bookmark_card_shows_note_excerpt_chapter_and_highlights_exact_text(
    tmp_path: Path,
) -> None:
    """Bookmark card displays note, selected text, elided chapter name, and highlights target."""
    _get_app()
    store = BookStorage(tmp_path / "lib")
    long_title = "GOVERNMENT OF KARNATAKA TRANSPORT DEPARTMENT RECEIPT ARCHIVE"
    body = "Intro text before target. Exact selected phrase sits right here. Trailing text."
    book_id = store.create_book(
        "Bookmark Card Test",
        "Tester",
        2,
        [ChapterInput(long_title, body, 12)],
    )
    target_phrase = "Exact selected phrase"
    target_off = body.index(target_phrase)
    bm_id = store.add_bookmark(
        book_id,
        0,
        0,
        note="My very long bookmark note that should elide gracefully at the end",
        char_offset=target_off,
        excerpt=target_phrase,
    )
    assert bm_id > 0

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win._open_reader_for_book_variant(book_id, None, from_book_page=False)
        win.reader_view.bookmarks_btn.setChecked(True)
        QApplication.processEvents()

        cards = win.reader_view.bm_list_host.findChildren(
            _ClickableBookmarkCard, "ReaderBookmarkCard"
        )
        assert len(cards) == 1
        card = cards[0]
        labels = card.findChildren(_ElidingLabel)
        assert len(labels) == 3
        title_lbl, excerpt_lbl, loc_lbl = labels
        assert "My very long bookmark note" in title_lbl.full_text()
        assert target_phrase in excerpt_lbl.full_text()
        assert long_title in loc_lbl.full_text()

        # Clicking elides long text cleanly via QFontMetrics and never clips vertically
        for lbl in labels:
            assert lbl.height() >= lbl.fontMetrics().height()

        bm_row = store.list_bookmarks(book_id)[0]
        win.reader_view.jump_to_bookmark(bm_row)
        QApplication.processEvents()
        assert win.reader_view._bm_highlight_span is not None
        b_start, b_end = win.reader_view._bm_highlight_span
        doc_text = win.reader_view.text_edit.document().toPlainText()
        assert doc_text[b_start:b_end] == target_phrase
        assert win.reader_view.text_edit.extraSelections()
    finally:
        win.player.clear_book()
        win.close()
