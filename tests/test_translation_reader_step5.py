"""Tests for Step 5 (Translation Reading Mode & Packaging): ReaderView variants and MainWindow."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.core.player_controller import PlayerController
from app.core.storage import BookStorage, ChapterInput
from app.ui.main_window import MainWindow
from app.ui.reader_view import ReaderView
from app.ui.theme import resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _make_dummy_mp3(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Minimal valid-looking header frame padding for file existence checks
    path.write_bytes(b"ID3" + b"\x00" * 128)


def test_reader_view_variant_switching_rtl_and_signals(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "My Story",
        "Author",
        1,
        [ChapterInput("Chapter 1", "Hello friend. Welcome home.", 4)],
        language="en_us",
    )
    kn_id = store.create_or_get_translation(book_id, "en_us", "kn")
    kn_ch = store.get_translation_chapters(kn_id, include_text=False)[0]
    store.save_chapter_translation_text(
        kn_id, int(kn_ch["id"]), "ಅಧ್ಯಾಯ 1", "ಹಲೋ ಗೆಳೆಯ.", 2
    )
    store.set_translation_text_status(kn_id, "ready")

    ar_id = store.create_or_get_translation(book_id, "en_us", "ar")
    ar_ch = store.get_translation_chapters(ar_id, include_text=False)[0]
    store.save_chapter_translation_text(
        ar_id, int(ar_ch["id"]), "الفصل ١", "مرحبا يا صديقي.", 3
    )
    store.set_translation_text_status(ar_id, "ready")

    controller = PlayerController(store)
    reader = ReaderView(store, controller, resolve_tokens("light"))
    reader.open_book(book_id)

    assert reader.variant_combo.count() == 3
    assert reader.variant_combo.currentData() is None
    assert "Hello friend." in reader.text_edit.toPlainText()
    assert reader.text_edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert reader.gen_audio_btn.isHidden()

    # Switch to Kannada translation in Reader top bar
    kn_idx = reader.variant_combo.findData(kn_id)
    assert kn_idx >= 1
    reader.variant_combo.setCurrentIndex(kn_idx)
    assert reader._translation_id == kn_id
    assert "ಹಲೋ ಗೆಳೆಯ." in reader.text_edit.toPlainText()
    assert reader.text_edit.layoutDirection() == Qt.LayoutDirection.LeftToRight
    assert not reader.gen_audio_btn.isHidden()
    assert not hasattr(reader, "listen_btn")
    assert reader.show_player_btn.isHidden()
    assert reader.audio_status_lbl.text() == "No audio"

    # Clicking Generate audio and Translate emit expected signals
    got_gen: list[tuple[str, int]] = []
    got_trans: list[str] = []
    reader.generate_translation_requested.connect(
        lambda bid, tid: got_gen.append((bid, tid))
    )
    reader.translate_requested.connect(got_trans.append)
    reader.gen_audio_btn.click()
    reader.translate_btn.click()
    assert got_gen == [(book_id, kn_id)]
    assert got_trans == [book_id]

    # Switch to Arabic translation -> RTL text direction applied
    ar_idx = reader.variant_combo.findData(ar_id)
    reader.variant_combo.setCurrentIndex(ar_idx)
    assert reader._translation_id == ar_id
    assert "مرحبا يا صديقي." in reader.text_edit.toPlainText()
    assert reader.text_edit.layoutDirection() == Qt.LayoutDirection.RightToLeft

    controller.clear_book()


def test_reader_translation_segments_and_variant_sync_isolation(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Dual Book",
        "Author",
        1,
        [ChapterInput("Chapter 1", "First sentence. Second sentence.", 4)],
        language="en_us",
    )
    orig_ch = store.get_chapters(book_id, include_text=False)[0]
    orig_audio = store.audio_dir(book_id) / "chapter_000.mp3"
    _make_dummy_mp3(orig_audio)
    store.save_chapter_audio(
        book_id,
        int(orig_ch["id"]),
        orig_audio,
        2000,
        [
            SimpleNamespace(
                idx=0,
                text="First sentence.",
                char_start=0,
                char_end=15,
                start_ms=0,
                end_ms=1000,
                voice="af_heart",
            ),
            SimpleNamespace(
                idx=1,
                text="Second sentence.",
                char_start=16,
                char_end=32,
                start_ms=1000,
                end_ms=2000,
                voice="af_heart",
            ),
        ],
    )

    kn_id = store.create_or_get_translation(book_id, "en_us", "kn")
    kn_ch = store.get_translation_chapters(kn_id, include_text=False)[0]
    kn_text = "ಮೊದಲ ವಾಕ್ಯ. ಎರಡನೇ ವಾಕ್ಯ."
    store.save_chapter_translation_text(kn_id, int(kn_ch["id"]), "ಅಧ್ಯಾಯ 1", kn_text, 4)
    store.set_translation_text_status(kn_id, "ready")
    kn_audio = store.translation_chapter_audio_path(book_id, "kn", 0)
    _make_dummy_mp3(kn_audio)
    store.save_translation_chapter_audio(
        book_id,
        kn_id,
        int(kn_ch["id"]),
        "kn",
        kn_audio,
        2400,
        [
            SimpleNamespace(
                idx=0,
                text="ಮೊದಲ ವಾಕ್ಯ.",
                char_start=0,
                char_end=11,
                start_ms=0,
                end_ms=1200,
                voice="zonos_savannah",
            ),
            SimpleNamespace(
                idx=1,
                text="ಎರಡನೇ ವಾಕ್ಯ.",
                char_start=12,
                char_end=24,
                start_ms=1200,
                end_ms=2400,
                voice="zonos_savannah",
            ),
        ],
    )

    controller = PlayerController(store)
    reader = ReaderView(store, controller, resolve_tokens("light"))

    # Player holds Original audio; Reader opens Kannada variant
    assert controller.load_book(book_id, autoplay=False)
    assert controller.translation_id is None
    reader.open_book(book_id, translation_id=kn_id)
    assert not reader._is_controller_on_current_variant()
    assert not reader.show_player_btn.isHidden()
    assert reader.audio_status_lbl.text() == "Audio ready"

    # Segment change on Original audio must NOT highlight Kannada text
    reader._on_active_segment_changed(1)
    assert reader._active_seg_idx == -1

    # Switching playback to Kannada variant loads Kannada segments and isolates Original
    assert controller.load_book(
        book_id, chapter_idx=0, translation_id=kn_id, autoplay=False
    )
    assert controller.translation_id == kn_id
    assert reader._is_controller_on_current_variant()

    # Verify clicking inside ReaderTextEdit does not auto-play or hijack playback
    assert not hasattr(reader, "_on_char_clicked")
    assert not controller.is_playing()

    # Now segment highlighting uses Kannada translation_segments
    reader._on_active_segment_changed(1)
    assert reader._active_seg_idx == 1
    assert reader._segments_for_chapter(0)[1]["text"] == "ಎರಡನೇ ವಾಕ್ಯ."

    controller.clear_book()


def test_main_window_opens_translation_in_reader_and_spec_valid(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Window Book",
        "Author",
        1,
        [ChapterInput("Ch 1", "Hello world.", 2)],
        language="en_us",
    )
    kn_id = store.create_or_get_translation(book_id, "en_us", "kn")
    kn_ch = store.get_translation_chapters(kn_id, include_text=False)[0]
    store.save_chapter_translation_text(kn_id, int(kn_ch["id"]), "Ch 1", "ಹಲೋ ಪ್ರಪಂಚ.", 2)
    store.set_translation_text_status(kn_id, "ready")

    win = MainWindow(store)
    try:
        win._open_reader_for_book_variant(book_id, kn_id)
        assert win.stack.currentWidget() is win.reader_view
        assert win.reader_view._translation_id == kn_id
        assert "ಹಲೋ ಪ್ರಪಂಚ." in win.reader_view.text_edit.toPlainText()
    finally:
        win.close()

    spec_text = Path("audioworm.spec").read_text(encoding="utf-8")
    ast.parse(spec_text)
    for required in (
        "models/nllb200",
        "ctranslate2",
        "sentencepiece",
        "app.core.translator",
    ):
        assert required in spec_text
