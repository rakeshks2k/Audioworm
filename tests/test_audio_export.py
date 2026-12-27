"""Tests for single-file combined book export and per-chapter audio export."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mutagen.id3 import ID3
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QPushButton

from app.core.audio_store import ChapterAudioAccumulator
from app.core.segmenter import TextSegment
from app.core.storage import BookStorage, ChapterInput, ImportedAudioChapterInput
from app.core.tts_engine import SAMPLE_RATE
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _save_tts_chapter(
    store: BookStorage, book_id: str, ch_id: int, ch_idx: int, seconds: float
) -> Path:
    acc = ChapterAudioAccumulator()
    samples = np.full(int(SAMPLE_RATE * seconds), 0.05, dtype=np.float32)
    acc.add_segment(
        TextSegment(0, f"Chapter {ch_idx + 1} line.", 0, 15, "sentence"),
        samples,
        "zonos_savannah",
        is_last=True,
    )
    fp, dur_ms, timings = acc.write_atomic(store.chapter_audio_path(book_id, ch_idx))
    store.save_chapter_audio(book_id, ch_id, fp, dur_ms, timings)
    return fp


def test_export_full_audio_merges_chapters_and_writes_id3(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Export Test Novel",
        "Jane Writer",
        10,
        [
            ChapterInput("Chapter 1", "First chapter prose.", 3),
            ChapterInput("Chapter 2", "Second chapter prose.", 3),
        ],
    )
    chs = store.get_chapters(book_id, include_text=False)
    _save_tts_chapter(store, book_id, int(chs[0]["id"]), 0, 1.0)
    _save_tts_chapter(store, book_id, int(chs[1]["id"]), 1, 1.5)

    assert store.default_export_filename(book_id, -1) == "Export Test Novel.mp3"
    assert store.default_export_filename(book_id, 0) == "01 - Chapter 1.mp3"

    dest = store.export_full_audio(book_id, tmp_path / "exports" / "Export Test Novel.mp3")
    assert dest.is_file()
    info = sf.info(str(dest))
    # 1.0s + 0.25s tail + 0.5s chapter gap + 1.5s + 0.25s tail >= 3.0s
    assert info.duration >= 2.8

    tags = ID3(str(dest))
    assert str(tags.get("TIT2")) == "Export Test Novel"
    assert str(tags.get("TPE1")) == "Jane Writer"

    ch2_out = store.export_chapter_audio(book_id, 1, tmp_path / "exports" / "Ch2.mp3")
    assert ch2_out.is_file()
    assert 1.3 <= sf.info(str(ch2_out)).duration <= 2.2


def test_export_sliced_mp3_and_m4b_guard(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)

    # Multi-chapter shared MP3 slices cleanly per chapter
    mp3_id = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
    shared_mp3 = store.audio_dir(mp3_id) / "book.mp3"
    shared_mp3.parent.mkdir(parents=True, exist_ok=True)
    sf.write(
        str(shared_mp3),
        np.zeros(SAMPLE_RATE * 4, dtype=np.float32),
        SAMPLE_RATE,
        format="MP3",
    )
    store.create_imported_audiobook(
        title="Shared MP3 Book",
        author="Host",
        source_format="mp3",
        chapters=[
            ImportedAudioChapterInput("Part 1", shared_mp3, 0, 1500),
            ImportedAudioChapterInput("Part 2", shared_mp3, 1500, 2500),
        ],
        book_id=mp3_id,
    )
    slice_out = store.export_chapter_audio(mp3_id, 1, tmp_path / "part2.mp3")
    assert slice_out.is_file()
    assert 2.2 <= sf.info(str(slice_out)).duration <= 2.8

    # Shared M4B exports whole container, rejects single-chapter slicing cleanly
    m4b_src = tmp_path / "source.m4b"
    m4b_src.write_bytes(b"ftypM4B " + b"\x00" * 64)
    m4b_dest = store.audio_dir("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee") / "book.m4b"
    m4b_dest.parent.mkdir(parents=True, exist_ok=True)
    m4b_dest.write_bytes(m4b_src.read_bytes())
    m4b_id = store.create_imported_audiobook(
        title="Container Book",
        author="Author",
        source_format="m4b",
        chapters=[
            ImportedAudioChapterInput("Ch 1", m4b_dest, 0, 1000),
            ImportedAudioChapterInput("Ch 2", m4b_dest, 1000, 1000),
        ],
        book_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
    )
    full_m4b = store.export_full_audio(m4b_id, tmp_path / "Container Book.m4b")
    assert full_m4b.is_file() and full_m4b.suffix == ".m4b"
    with pytest.raises(ValueError, match="M4B"):
        store.export_chapter_audio(m4b_id, 0, tmp_path / "ch1.mp3")


def test_book_page_export_controls_and_main_window_worker(
    tmp_path: Path, monkeypatch
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "UI Export Book",
        "Writer",
        5,
        [
            ChapterInput("Chapter 1", "One sentence.", 2),
            ChapterInput("Chapter 2", "Two sentences.", 2),
        ],
    )
    chs = store.get_chapters(book_id, include_text=False)

    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    try:
        # Unready book removes outer Export button, hides Export full audio in overflow menu, & hides chapter export buttons
        win._open_book_page(book_id)
        assert not hasattr(win.book_page, "export_btn")
        assert not hasattr(win.book_page, "variant_lbl")
        exp_unready = [
            a
            for a in win.book_page._build_overflow_menu().actions()
            if a.text() == "Export full audio"
        ]
        assert exp_unready == []
        ch_exports = win.book_page.list_host.findChildren(
            QPushButton, "ChapterExportButton"
        )
        assert len(ch_exports) == 2
        assert all(b.isHidden() and not b.isEnabled() for b in ch_exports)

        # Make chapter 0 and 1 ready
        _save_tts_chapter(store, book_id, int(chs[0]["id"]), 0, 0.8)
        _save_tts_chapter(store, book_id, int(chs[1]["id"]), 1, 0.8)
        win._open_book_page(book_id)
        QApplication.processEvents()

        overflow_ready = [
            a
            for a in win.book_page._build_overflow_menu().actions()
            if a.text() == "Export full audio"
        ]
        assert len(overflow_ready) == 1

        # Verify signal emissions from overflow Export full audio action and per-chapter Export button
        got: list[tuple[str, int, object]] = []
        win.book_page.export_variant_requested.disconnect()
        win.book_page.export_variant_requested.connect(
            lambda bid, ci, tid: got.append((bid, ci, tid))
        )
        overflow_ready[0].trigger()
        assert got[-1] == (book_id, -1, None)

        ch_exports = [
            win.book_page.list_layout.itemAt(i)
            .widget()
            .findChild(QPushButton, "ChapterExportButton")
            for i in range(win.book_page.list_layout.count())
        ]
        assert all(b is not None and b.isEnabled() for b in ch_exports)
        assert ch_exports[0] is not None
        ch_exports[0].click()
        assert got[-1] == (book_id, 0, None)

        # Clicking the chapter row opens the chapter menu with "Export chapter audio"
        import app.ui.book_page as bp_mod

        opened_menus: list[list[str]] = []

        class _FakeMenu(QMenu):
            def exec(self, *_args, **_kwargs):  # type: ignore[override]
                opened_menus.append([a.text() for a in self.actions()])
                exp_act = next(
                    (a for a in self.actions() if a.text() == "Export chapter audio"),
                    None,
                )
                if exp_act is not None:
                    exp_act.trigger()
                return None

        monkeypatch.setattr(bp_mod, "QMenu", _FakeMenu)
        row0 = win.book_page.list_layout.itemAt(0).widget()
        assert row0 is not None
        QApplication.processEvents()
        row0.customContextMenuRequested.emit(row0.rect().center())
        assert opened_menus and "Export chapter audio" in opened_menus[0]
        assert got[-1] == (book_id, 0, None)

        # Reconnect real handler and test MainWindow full combined export end-to-end via three-dots menu
        win.book_page.export_variant_requested.disconnect()
        win.book_page.export_variant_requested.connect(win._export_audio)
        target_file = tmp_path / "Combined Output.mp3"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *_a, **_kw: (str(target_file), "MP3 Audio (*.mp3)"),
        )
        overflow_act = next(
            a
            for a in win.book_page._build_overflow_menu().actions()
            if a.text() == "Export full audio"
        )
        overflow_act.trigger()

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if (
                win._export_thread is not None
                and not win._export_thread.isRunning()
                and target_file.is_file()
            ):
                break
            time.sleep(0.05)

        assert target_file.is_file()
        assert sf.info(str(target_file)).duration >= 1.8
    finally:
        win.close()
