"""Regression tests for chapters overlay persistence, thumbnail play switch, and busy banner UI."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.audio_store import ChapterAudioAccumulator
from app.core.segmenter import TextSegment
from app.core.storage import BookStorage, ChapterInput
from app.core.tts_engine import SAMPLE_RATE
from app.ui.add_book_dialog import AddBookDialog, EditableChapter
from app.ui.main_window import MainWindow
from app.ui.theme import install_focus_visible_filter, resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _make_ready_book(store: BookStorage, title: str, chapters: int = 2) -> str:
    ch_inputs = [
        ChapterInput(f"Chapter {i + 1}", f"Text for chapter {i + 1}.", 4)
        for i in range(chapters)
    ]
    bid = store.create_book(title, "Tester", chapters, ch_inputs)
    rows = store.get_chapters(bid, include_text=False)
    for i, r in enumerate(rows):
        acc = ChapterAudioAccumulator()
        acc.add_segment(
            TextSegment(0, f"Text for chapter {i + 1}.", 0, 18, "sentence"),
            np.zeros(SAMPLE_RATE, dtype=np.float32),
            "zonos_savannah",
            is_last=True,
        )
        fp, dur, timings = acc.write_atomic(store.chapter_audio_path(bid, i))
        store.save_chapter_audio(bid, int(r["id"]), fp, dur, timings)
    return bid


def test_chapters_overlay_stays_open_when_playing_chapter(tmp_path: Path) -> None:
    """Clicking a chapter in the Chapters overlay must play it without closing the view."""
    _get_app()
    store = BookStorage(tmp_path / "lib")
    bid = _make_ready_book(store, "Overlay Stay Open", chapters=2)
    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    try:
        assert win.player.load_book(bid, chapter_idx=0, autoplay=False)
        win._toggle_chapters_overlay()
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.chapters_page

        win._on_overlay_chapter_selected(1)
        QApplication.processEvents()
        assert win.stack.currentWidget() is win.chapters_page
        assert win.player.current_chapter_idx == 1
        assert win.player_bar.chapters_btn.property("active") == "true"
    finally:
        win.player.clear_book()
        win.close()


def test_switching_books_via_library_thumbnail_play_no_nav_outline(
    tmp_path: Path,
) -> None:
    """Clicking play on another book's thumbnail switches books AND actively plays it."""
    import time

    from PySide6.QtMultimedia import QMediaPlayer

    app = _get_app()
    install_focus_visible_filter(app)
    store = BookStorage(tmp_path / "lib")
    book_a = _make_ready_book(store, "Book A", chapters=1)
    book_b = _make_ready_book(store, "Book B", chapters=1)

    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1100, 720)
    win.show()
    try:
        win.library_view.refresh()
        assert win.player.load_book(book_a, chapter_idx=0, autoplay=True)
        for _ in range(40):
            QApplication.processEvents()
            time.sleep(0.02)
            if win.player.is_playing():
                break
        assert win.player.is_playing()

        card_b = win.library_view._cards_by_id[book_b]
        card_b._ensure_play_btn()
        assert card_b.play_btn is not None
        card_b.play_btn.show()
        QApplication.processEvents()

        assert card_b.play_btn.focusPolicy() == Qt.FocusPolicy.NoFocus
        QTest.mouseClick(card_b.play_btn, Qt.MouseButton.LeftButton)
        for _ in range(50):
            QApplication.processEvents()
            time.sleep(0.02)

        assert win.player.book_id == book_b
        assert win.player._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        assert win.player.is_playing()
        assert win.nav_library.property("focusVisible") != "true"
        assert app.focusWidget() is not win.nav_library
    finally:
        win.player.clear_book()
        win.close()


def test_add_book_step3_busy_banner_and_singular_chapter_grammar(
    tmp_path: Path,
) -> None:
    """Busy banner uses pill + rounded icon box and summary uses singular '1 chapter'."""
    from app.core.pdf_import import ExtractedPdf

    _get_app()
    store = BookStorage(tmp_path / "lib")
    dlg = AddBookDialog(
        store,
        resolve_tokens("dark"),
        models_ok=True,
        active_task=("generating", "5774567626"),
    )
    dlg._extracted = ExtractedPdf(
        title="Single Chapter Book",
        author="Tester",
        page_count=1,
        pages_clean=["Hello world."],
        outline=[],
        cover_png_bytes=None,
    )
    dlg._chapters = [EditableChapter("Chapter 1", "Hello world.", 2)]
    dlg._set_step(1)
    dlg._go_next()
    dlg.show()
    QApplication.processEvents()
    try:
        assert "1 chapter (" in dlg.step3_summary.text()
        assert "1 chapters" not in dlg.step3_summary.text()
        assert not dlg.busy_banner_card.isHidden()
        assert not hasattr(dlg, "busy_banner_pill")
        qss = dlg.busy_banner_card.styleSheet()
        assert "border-left:" not in qss
        tokens = resolve_tokens("dark")
        assert tokens.surface in qss
        assert tokens.highlight_bg not in qss
    finally:
        dlg.reject()
        dlg.deleteLater()
        QApplication.processEvents()
