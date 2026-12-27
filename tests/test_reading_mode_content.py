"""Tests for 3.2 Reading Mode Content: text-only filtering and Translate access."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.storage import BookStorage, ChapterInput, ImportedAudioChapterInput
from app.ui import strings
from app.ui.library_view import BookCard
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_reading_mode_shows_only_text_books_and_exposes_translate(
    tmp_path: Path, monkeypatch
) -> None:
    _get_app()
    store = BookStorage(tmp_path)

    pdf_id = store.create_book(
        "Readable PDF",
        "PDF Author",
        4,
        [ChapterInput("Ch 1", "Readable PDF paragraph.", 3)],
        source_type="pdf_tts",
        source_format="pdf",
    )
    epub_id = store.create_book(
        "Readable EPUB",
        "EPUB Author",
        0,
        [ChapterInput("Ch 1", "Readable EPUB paragraph.", 3)],
        source_type="epub_tts",
        source_format="epub",
    )

    audio_id_str = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    audio_dir = store.audio_dir(audio_id_str)
    audio_dir.mkdir(parents=True, exist_ok=True)
    m4b_file = audio_dir / "book.m4b"
    m4b_file.write_bytes(b"ftypM4B " + b"\x00" * 32)
    audio_id = store.create_imported_audiobook(
        "Audio Only Book",
        "Narrator",
        "m4b",
        [ImportedAudioChapterInput("Track 1", m4b_file, 0, 12000)],
        book_id=audio_id_str,
    )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # Library shows all 3 books; context menu has Translate ONLY for PDF & EPUB
        win._switch_nav("library")
        assert len(win.library_view._books) == 3
        lib_cards: dict[str, BookCard] = {}
        for idx in range(win.library_view.grid_layout.count()):
            w = win.library_view.grid_layout.itemAt(idx).widget()
            if isinstance(w, BookCard):
                lib_cards[w.book_id] = w

        assert set(lib_cards.keys()) == {pdf_id, epub_id, audio_id}
        for bid in (pdf_id, epub_id):
            actions = [
                a.text() for a in lib_cards[bid]._build_context_menu().actions() if a.text()
            ]
            assert strings.ACTION_TRANSLATE in actions
            assert strings.ACTION_CHANGE_COVER not in actions
        audio_actions = [
            a.text()
            for a in lib_cards[audio_id]._build_context_menu().actions()
            if a.text()
        ]
        assert strings.ACTION_TRANSLATE not in audio_actions
        assert strings.ACTION_REGENERATE_AUDIO not in audio_actions
        assert strings.ACTION_CHANGE_COVER not in audio_actions

        # BookPage hides Generate audio & Reading Mode for audiobook-only; overflow omits Translate, Regenerate & Change cover
        win._open_book_page(audio_id)
        assert win.book_page.read_btn.isHidden()
        assert win.book_page.gen_btn.isHidden()
        audio_overflow = [
            a.text() for a in win.book_page._build_overflow_menu().actions() if a.text()
        ]
        assert strings.ACTION_READING_MODE not in audio_overflow
        assert strings.ACTION_EDIT_METADATA in audio_overflow
        assert strings.ACTION_TRANSLATE not in audio_overflow
        assert strings.ACTION_REGENERATE_AUDIO not in audio_overflow
        assert strings.ACTION_CHANGE_COVER not in audio_overflow

        # Pressing R (toggle_reading_mode) on an audiobook-only BookPage opens Reading Mode shelf
        win.toggle_reading_mode()
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.stack.currentWidget() is win.reader_view.shelf_page

        # Reading Mode shelf includes ONLY PDF and EPUB (never audiobook-only)
        shelf_ids = {b["id"] for b in win.reader_view._shelf_books}
        assert shelf_ids == {pdf_id, epub_id}
        assert audio_id not in shelf_ids

        # Searching for the audiobook title in Reading Mode still excludes it
        win.reader_view.shelf_search_input.setText("Audio Only")
        assert win.reader_view._shelf_books == []
        win.reader_view.shelf_search_input.clear()

        # Attempting to open audiobook-only in Reading Mode is blocked
        win.reader_view.open_book(audio_id)
        assert win.reader_view.stack.currentWidget() is win.reader_view.shelf_page

        # Reading Mode shelf cards include Translate action and emit translate_requested
        shelf_cards: dict[str, BookCard] = {}
        for idx in range(win.reader_view.shelf_grid.count()):
            w = win.reader_view.shelf_grid.itemAt(idx).widget()
            if isinstance(w, BookCard):
                shelf_cards[w.book_id] = w
        assert set(shelf_cards.keys()) == {pdf_id, epub_id}

        opened_translate_titles: list[str] = []

        class _StubTranslateDialog:
            def __init__(self, _storage, _tokens, book_title, **_kw) -> None:
                opened_translate_titles.append(book_title)

            def exec(self) -> int:
                return 0

        monkeypatch.setattr("app.ui.main_window.TranslateDialog", _StubTranslateDialog)
        epub_menu = shelf_cards[epub_id]._build_context_menu()
        epub_texts = [a.text() for a in epub_menu.actions() if a.text()]
        assert strings.ACTION_TRANSLATE in epub_texts
        assert strings.ACTION_PLAY not in epub_texts
        trans_action = next(
            a for a in epub_menu.actions() if a.text() == strings.ACTION_TRANSLATE
        )
        trans_action.trigger()
        assert opened_translate_titles == ["Readable EPUB"]

        # Opening EPUB (and PDF) in Reading Mode canvas keeps Translate button visible
        win._open_reader_for_book(epub_id)
        assert win.reader_view.stack.currentWidget() is win.reader_view.canvas
        assert not win.reader_view.translate_btn.isHidden()

        win._open_book_page(epub_id)
        assert not win.book_page.read_btn.isHidden()
        assert not hasattr(win.book_page, "translate_btn")
        assert not hasattr(win.book_page, "edit_btn")
        epub_overflow = [
            a.text() for a in win.book_page._build_overflow_menu().actions() if a.text()
        ]
        assert strings.ACTION_READING_MODE not in epub_overflow
        assert strings.ACTION_EDIT_METADATA in epub_overflow
        assert strings.ACTION_TRANSLATE in epub_overflow
        assert strings.ACTION_CHANGE_COVER not in epub_overflow
    finally:
        win.player.clear_book()
        win.close()
