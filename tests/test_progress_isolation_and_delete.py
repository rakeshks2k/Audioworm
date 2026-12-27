"""Regression tests for cross-book progress isolation and lock-safe deletion."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from app.core.generator import GenerationEvent
from app.core.storage import BookStorage, ChapterInput
from app.core.translation_job import TranslationEvent
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_book_page_progress_panels_isolated_across_books(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path / "data")
    book_a = store.create_book(
        "Book A", "Author A", 4, [ChapterInput("Ch 1", "Text A.", 2)]
    )
    book_b = store.create_book(
        "Book B", "Author B", 4, [ChapterInput("Ch 1", "Text B.", 2)]
    )
    win = MainWindow(store, verify_models_on_start=False)
    try:
        win.show()
        win._open_book_page(book_a)
        QApplication.processEvents()

        # Simulate active translation event on Book A
        tev = TranslationEvent(
            kind="progress",
            book_id=book_a,
            translation_id=99,
            target_language="es",
            chapter_idx=0,
            chapter_pct=45,
            done_chapters=0,
            total_chapters=1,
            eta_seconds=20.0,
            message="Translating...",
        )
        win.book_page.update_translation_event(tev, is_paused=False)
        assert not win.book_page.trans_panel.isHidden()
        assert "Translating" in win.book_page.trans_status_lbl.text()

        # Switching to Book B must hide and clear trans_panel and gen_panel
        win._open_book_page(book_b)
        QApplication.processEvents()
        assert win.book_page.trans_panel.isHidden()
        assert win.book_page.trans_status_lbl.text() == ""
        assert win.book_page.trans_live_progress.value() == 0
        assert win.book_page.gen_panel.isHidden()
        assert win.book_page.gen_status_lbl.text() == ""
        assert win.book_page.trans_hero_box.isHidden()

        # Simulate active audio generation event on Book A while viewing Book B -> ignored
        gev = GenerationEvent(
            kind="progress",
            book_id=book_a,
            chapter_idx=0,
            chapter_pct=60,
            ready_chapters=0,
            total_chapters=1,
            eta_seconds=12.0,
            message="Generating...",
        )
        win.book_page.update_generation_event(gev, is_paused=False)
        assert win.book_page.gen_panel.isHidden()

        # Translation-only state on Book B must show trans_panel, NOT gen_panel
        win.book_page.load_book(book_b, is_generating=False, is_translating=True)
        QApplication.processEvents()
        assert not win.book_page.trans_panel.isHidden()
        assert win.book_page.gen_panel.isHidden()
    finally:
        win.close()


def test_reader_view_clears_translation_badge_on_book_switch(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path / "data")
    book_a = store.create_book(
        "Book A", "Author A", 4, [ChapterInput("Ch 1", "Text A.", 2)]
    )
    book_b = store.create_book(
        "Book B", "Author B", 4, [ChapterInput("Ch 1", "Text B.", 2)]
    )
    win = MainWindow(store, verify_models_on_start=False)
    try:
        win.reader_view.open_book(book_a, from_book_page=False)
        win.reader_view.update_translation_progress(
            book_a, 1, "Translating to Spanish...", active=True
        )
        assert not win.reader_view.trans_progress_box.isHidden()

        win.reader_view.open_book(book_b, from_book_page=False)
        assert win.reader_view.trans_progress_box.isHidden()
        assert win.reader_view.trans_progress_lbl.text() == ""
    finally:
        win.close()


def test_delete_releases_player_and_generator_before_storage_delete(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Locked Book", "Author", 2, [ChapterInput("Ch 1", "Hello.", 1)]
    )
    win = MainWindow(store, verify_models_on_start=False)
    order: list[str] = []
    try:
        win.player._book_id = book_id  # simulate loaded book holding audio file handle
        orig_clear = win.player.clear_book
        orig_delete = store.delete_book

        def _spy_clear() -> None:
            order.append("clear_book")
            orig_clear()

        def _spy_delete(bid: str) -> None:
            order.append("delete_book")
            orig_delete(bid)

        with (
            patch.object(win.player, "clear_book", side_effect=_spy_clear),
            patch.object(store, "delete_book", side_effect=_spy_delete),
            patch.object(
                win.generator,
                "cancel_book",
                side_effect=lambda _b: order.append("cancel_book"),
            ),
        ):
            win.book_page._book_id = book_id
            win.book_page.before_book_removed.emit(book_id)
            store.delete_book(book_id)
            win.book_page.book_removed.emit(book_id)

        assert order == ["cancel_book", "clear_book", "delete_book"]
        assert store.get_book(book_id) is None
    finally:
        win.close()


def test_storage_delete_book_retries_transient_lock_and_quarantines_persistent_lock(
    tmp_path: Path,
) -> None:
    store = BookStorage(tmp_path / "data")
    book_1 = store.create_book(
        "Transient Lock", "Author", 1, [ChapterInput("Ch 1", "Hi.", 1)]
    )
    bdir_1 = store.book_dir(book_1)
    bdir_1.mkdir(parents=True, exist_ok=True)
    (bdir_1 / "locked.mp3").write_bytes(b"fake")

    real_rmtree = __import__("shutil").rmtree
    attempts = {"count": 0}

    def _flaky_rmtree(path, *args, **kwargs):
        if Path(path) == bdir_1 and attempts["count"] < 2:
            attempts["count"] += 1
            raise PermissionError("WinError 32 simulated")
        return real_rmtree(path, *args, **kwargs)

    with patch("app.core.storage.shutil.rmtree", side_effect=_flaky_rmtree):
        store.delete_book(book_1)

    assert attempts["count"] == 2
    assert not bdir_1.exists()
    assert store.get_book(book_1) is None

    # Persistent lock quarantines to .trash_* instead of crashing
    book_2 = store.create_book(
        "Persistent Lock", "Author", 1, [ChapterInput("Ch 1", "Hi.", 1)]
    )
    bdir_2 = store.book_dir(book_2)
    bdir_2.mkdir(parents=True, exist_ok=True)
    (bdir_2 / "locked.mp3").write_bytes(b"fake")

    def _always_locked(path, *args, **kwargs):
        if Path(path) == bdir_2:
            raise PermissionError("WinError 32 persistent")
        return real_rmtree(path, *args, **kwargs)

    with patch("app.core.storage.shutil.rmtree", side_effect=_always_locked):
        store.delete_book(book_2)

    assert not bdir_2.exists()
    assert store.get_book(book_2) is None
    trashed = [p for p in store.library_dir.iterdir() if p.name.startswith(".trash_")]
    assert len(trashed) == 1

    # Re-opening BookStorage sweeps the leftover .trash_* directory
    BookStorage(tmp_path / "data")
    assert not any(p.name.startswith(".trash_") for p in store.library_dir.iterdir())
