"""UI integration tests for ImportAudiobookDialog, Library badges, BookPage, and Reader fallback."""

from __future__ import annotations

import time
from pathlib import Path

from mutagen.id3 import TALB, TIT2, TPE1, TRCK
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PySide6.QtWidgets import QApplication

from app.core.storage import BookStorage
from app.ui import strings
from app.ui.import_audio_dialog import ImportAudiobookDialog
from app.ui.library_view import BookCard
from app.ui.main_window import MainWindow
from app.ui.theme import resolve_tokens
from tests.test_audio_import import _tiny_png_bytes, _write_mp3, build_test_m4b


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(pred, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for Qt UI condition")


def test_import_audiobook_dialog_m4b_end_to_end(tmp_path: Path) -> None:
    _get_app()
    src_m4b = tmp_path / "lighthouse.m4b"
    build_test_m4b(
        src_m4b,
        seconds=4,
        chapters_chpl=[(0, "The Window"), (2, "Time Passes")],
    )
    mp4 = MP4(str(src_m4b))
    mp4["\xa9alb"] = ["To the Lighthouse"]
    mp4["\xa9ART"] = ["Virginia Woolf"]
    mp4["covr"] = [MP4Cover(_tiny_png_bytes(), imageformat=MP4Cover.FORMAT_PNG)]
    mp4.save()

    store = BookStorage(tmp_path / "data")
    tokens = resolve_tokens("light")
    dlg = ImportAudiobookDialog(store, tokens)

    # First check DRM rejection stays cleanly on Step 1 with inline error
    drm_m4b = tmp_path / "protected.m4b"
    build_test_m4b(drm_m4b, seconds=2, with_drm=True)
    dlg.start_probe([drm_m4b])
    _pump_until(lambda: bool(dlg.step1_error.text()))
    assert dlg.stack.currentIndex() == 0
    assert dlg.step1_error.isVisibleTo(dlg) or dlg.step1_error.text() != ""
    assert "DRM" in dlg.step1_error.text() or "copy-protected" in dlg.step1_error.text()

    # Now probe valid M4B
    imported_ids: list[str] = []
    dlg.audiobook_imported.connect(imported_ids.append)
    dlg.start_probe([src_m4b])
    _pump_until(lambda: dlg.stack.currentIndex() == 1)

    assert dlg.title_edit.text() == "To the Lighthouse"
    assert dlg.author_edit.text() == "Virginia Woolf"
    assert len(dlg._chapter_title_edits) == 2
    assert "M4B" in dlg.summary_lbl.text()

    # Edit title & chapter title before saving
    dlg.title_edit.setText("The Lighthouse Edited")
    dlg._chapter_title_edits[1].setText("Renamed Chapter Two")
    dlg._start_copy()
    _pump_until(lambda: len(imported_ids) == 1)

    book_id = imported_ids[0]
    book = store.get_book(book_id)
    assert book is not None
    assert book["title"] == "The Lighthouse Edited"
    assert book["source_type"] == "imported_audio"
    assert book["source_format"] == "m4b"
    assert store.cover_path(book_id).is_file()

    chs = store.get_chapters(book_id)
    assert [c["title"] for c in chs] == ["The Window", "Renamed Chapter Two"]
    assert Path(str(chs[0]["audio_path"])).is_file()
    dlg.close()

    # Verify LibraryView badge, BookPage UI rules, PlayerBar, and ReaderView fallback
    win = MainWindow(store, verify_models_on_start=False)
    try:
        win._on_audiobook_imported(book_id)
        assert win.library_view.grid_layout.count() == 1
        card = win.library_view.grid_layout.itemAt(0).widget()
        assert isinstance(card, BookCard)
        assert card.badge_label.isHidden()
        assert not card.duration_label.isHidden()

        assert win.stack.currentWidget() is win.book_page
        assert win.book_page.title_lbl.text() == "The Lighthouse Edited"
        assert "2 chapters" in win.book_page.stats_lbl.text()
        assert "M4B" not in win.book_page.stats_lbl.text()
        assert win.book_page.format_badge_lbl.text() == "M4B"
        assert win.book_page.full_ready_lbl.text() == "Audio ready"
        assert win.book_page.play_btn.isEnabled()
        assert win.book_page.read_btn.isHidden()
        assert strings.ACTION_READING_MODE not in [
            a.text() for a in win.book_page._build_overflow_menu().actions()
        ]
        assert win.book_page.gen_btn.isHidden()

        win._play_book(book_id)
        QApplication.processEvents()
        assert win.player.book_id == book_id
        assert not win.player_bar.isHidden()
        more_menu = win.player_bar._build_more_menu()
        reader_acts = [a for a in more_menu.actions() if "Reading Mode" in a.text()]
        assert len(reader_acts) == 1
        assert not reader_acts[0].isVisible()
        assert not reader_acts[0].isEnabled()

        # Audio-only book cannot open Reader canvas; Reading Mode tab shows empty shelf
        win._open_reader_for_book(book_id)
        assert win.stack.currentWidget() is win.book_page
        win._switch_nav("reader")
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view.shelf_stack.currentWidget() is win.reader_view.empty_widget
        assert win.reader_view.empty_title.text() == strings.READER_EMPTY_TITLE
    finally:
        win.player.clear_book()
        win.close()


def test_import_audiobook_dialog_mp3_folder(tmp_path: Path) -> None:
    _get_app()
    folder = tmp_path / "mp3_folder"
    folder.mkdir()
    for track_num, fname, ch_name in [
        ("1/2", "01.mp3", "Opening"),
        ("2/2", "02.mp3", "Closing"),
    ]:
        p = folder / fname
        _write_mp3(p, seconds=2.0)
        mp3 = MP3(p)
        mp3.add_tags()
        mp3.tags.add(TALB(encoding=3, text="Folder Tales"))
        mp3.tags.add(TPE1(encoding=3, text="M. Voice"))
        mp3.tags.add(TRCK(encoding=3, text=track_num))
        mp3.tags.add(TIT2(encoding=3, text=ch_name))
        mp3.save()

    store = BookStorage(tmp_path / "data")
    tokens = resolve_tokens("dark")
    dlg = ImportAudiobookDialog(store, tokens)
    imported_ids: list[str] = []
    dlg.audiobook_imported.connect(imported_ids.append)

    dlg.start_probe([folder])
    _pump_until(lambda: dlg.stack.currentIndex() == 1)
    assert dlg.title_edit.text() == "Folder Tales"
    assert dlg.author_edit.text() == "M. Voice"
    assert [e.text() for e in dlg._chapter_title_edits] == ["Opening", "Closing"]
    assert "MP3" in dlg.summary_lbl.text()

    dlg._start_copy()
    _pump_until(lambda: len(imported_ids) == 1)
    book = store.get_book(imported_ids[0])
    assert book is not None
    assert book["source_type"] == "imported_audio"
    assert book["source_format"] == "mp3"
    chs = store.get_chapters(imported_ids[0])
    assert len(chs) == 2
    assert Path(str(chs[0]["audio_path"])).name == "ch_001.mp3"
    assert Path(str(chs[1]["audio_path"])).name == "ch_002.mp3"
    dlg.close()
