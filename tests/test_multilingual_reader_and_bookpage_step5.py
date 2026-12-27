"""Tests for Step 5: BookPage language display and ReaderView RTL / cross-script font setup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.core.player_controller import PlayerController
from app.core.storage import BookStorage, ChapterInput
from app.ui.book_page import BookPage
from app.ui.reader_view import ReaderView
from app.ui.theme import resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_book_page_omits_country_and_language_from_hero_stats(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    book_id = store.create_book(
        title="हिंदी किताब",
        author="लेखक",
        page_count=4,
        chapters=[ChapterInput("अध्याय 1", "नमस्ते। यह एक हिंदी परीक्षण है।", 6)],
        language="hi",
    )
    page = BookPage(store, tokens)
    page.load_book(book_id)
    assert "India" not in page.stats_lbl.text()
    assert "Hindi" not in page.stats_lbl.text()
    assert "1 chapter" in page.stats_lbl.text()
    assert "India · Hindi" in page.variant_combo.currentText()
    page.close()


def test_reader_view_cross_script_fonts_and_rtl_direction(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("light")
    controller = PlayerController(store)

    hi_id = store.create_book(
        title="Hindi Book",
        author="Author",
        page_count=1,
        chapters=[ChapterInput("अध्याय 1", "यह पहला वाक्य है।", 4)],
        language="hi",
    )
    ar_id = store.create_book(
        title="Arabic Book",
        author="Author",
        page_count=1,
        chapters=[ChapterInput("الفصل الأول", "مرحبا، هذه تجربة قراءة عربية.", 5)],
        language="ar",
    )

    reader = ReaderView(store, controller, tokens)
    assert "Nirmala UI" in reader.text_edit.font().families()

    reader.open_book(hi_id)
    assert reader.text_edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert (
        reader.text_edit.document().defaultTextOption().textDirection()
        == Qt.LayoutDirection.LeftToRight
    )

    reader.open_book(ar_id)
    assert reader.text_edit.layoutDirection() == Qt.LayoutDirection.RightToLeft
    assert (
        reader.text_edit.document().defaultTextOption().textDirection()
        == Qt.LayoutDirection.RightToLeft
    )

    controller._release_media_players()
    reader.close()
