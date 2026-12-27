"""Phase 1 performance and PySide6 UI integration tests."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.chapters import detect_chapters
from app.core.pdf_import import extract_pdf_isolated, generate_fallback_cover
from app.core.storage import BookStorage, ChapterInput
from app.ui.main_window import MainWindow
from tests.test_pdf_import import build_text_pdf


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_300_page_pdf_imports_under_30_seconds(tmp_path: Path) -> None:
    pdf_path = tmp_path / "book_300_pages.pdf"
    pages = [
        [
            "Sample 300 Page Book",
            (
                f"Chapter {i // 20 + 1}"
                if i % 20 == 0
                else f"Section detail on page {i + 1}."
            ),
            "The morning light drifted quietly across the valley while travelers walked.",
            "Every mile brought fresh cedar scent from the distant mountain ridge.",
            str(i + 1),
        ]
        for i in range(300)
    ]
    build_text_pdf(pdf_path, pages)

    t0 = time.perf_counter()
    extracted = extract_pdf_isolated(pdf_path)
    chapters = detect_chapters(extracted.pages_clean, extracted.outline)
    elapsed = time.perf_counter() - t0

    assert extracted.page_count == 300
    assert len(chapters) >= 15
    print(f"[TIMING] 300_page_import={elapsed:.2f}s")
    assert elapsed < 30.0, f"300-page import took {elapsed:.2f}s"


def test_20_books_load_under_1_second_and_ui_works(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    ids: list[str] = []
    for i in range(20):
        bid = store.create_book(
            title=f"Book Number {i:02d}",
            author=f"Author {i}",
            page_count=120,
            chapters=[
                ChapterInput(title="Chapter 1", text="Sample words " * 20, word_count=40)
            ],
        )
        generate_fallback_cover(f"Book {i}", store.cover_path(bid))
        ids.append(bid)

    t0 = time.perf_counter()
    win = MainWindow(store)
    win.show()
    QApplication.processEvents()
    startup_sec = time.perf_counter() - t0
    print(f"[TIMING] mainwindow_startup_with_20_books={startup_sec:.3f}s")
    assert startup_sec < 3.0, f"Startup took {startup_sec:.2f}s"

    t1 = time.perf_counter()
    win.library_view.refresh()
    QApplication.processEvents()
    load_sec = time.perf_counter() - t1
    print(f"[TIMING] 20_books_library_load={load_sec:.3f}s")
    assert load_sec < 1.0, f"20-book Library load took {load_sec:.2f}s"
    assert len(win.library_view._books) == 20

    # Search filter
    win.library_view.search_input.setText("Number 07")
    QApplication.processEvents()
    assert len(win.library_view._books) == 1

    # Theme switch (Dark <-> Light)
    win._on_theme_changed("light")
    win._on_theme_changed("dark")

    # Open book page & switch to settings
    win._open_book_page(ids[0])
    assert win.book_page.title_lbl.text() == "Book Number 00"
    win._switch_nav("settings")

    # Delete a book and confirm disk freed
    before_bytes = store.library_disk_usage_bytes()
    store.delete_book(ids[0])
    after_bytes = store.library_disk_usage_bytes()
    assert after_bytes < before_bytes
    win.close()
