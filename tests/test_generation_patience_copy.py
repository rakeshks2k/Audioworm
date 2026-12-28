"""Tests for offline audio generation time and background-run messaging."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.generator import GenerationEvent
from app.core.storage import BookStorage, ChapterInput
from app.ui import strings
from app.ui.add_book_dialog import AddBookDialog
from app.ui.book_page import BookPage
from app.ui.theme import build_stylesheet, resolve_tokens
from app.ui.translate_dialog import TranslateDialog
from app.ui.voice_preview import VoicePickerDialog


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_generation_patience_copy_mentions_capability_without_em_dash() -> None:
    text = strings.GEN_TIME_NOTE
    assert "—" not in text
    low = text.lower()
    assert "capability" in low
    assert "device" in low
    assert "patient" in low
    assert "background" in low


def test_generation_time_note_sits_under_header_across_dialogs(tmp_path: Path) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    app.setStyleSheet(build_stylesheet(tokens))
    store = BookStorage(tmp_path)

    # VoicePickerDialog: plain Caption subtitle directly under title, above selector
    vp = VoicePickerDialog(
        tokens,
        "Test Book",
        "Sample preview text.",
        "zonos_savannah",
        1.0,
        storage=store,
    )
    vp.show()
    QApplication.processEvents()
    assert not vp.gen_time_note.isHidden()
    assert vp.gen_time_note.text() == strings.GEN_TIME_NOTE
    assert vp.gen_time_note.objectName() == "Caption"
    assert vp.gen_time_note.y() < vp.selector.mapTo(vp, vp.selector.rect().topLeft()).y()
    vp.close()

    # TranslateDialog: hidden on Screen 1, visible under header on Screen 2
    from unittest.mock import patch

    with patch("app.ui.translate_dialog.is_translation_model_available", return_value=True):
        td = TranslateDialog(
            store,
            tokens,
            "Test Book",
            source_language="en_us",
            default_target_language="es",
            default_generate_audio=False,
            models_ok=True,
        )
        td.show()
        QApplication.processEvents()
        assert td.gen_time_note.isHidden()

        td.generate_audio_chk.setChecked(True)
        td.start_btn.click()
        QApplication.processEvents()
        assert not td.gen_time_note.isHidden()
        assert td.gen_time_note.text() == strings.GEN_TIME_NOTE
        assert td.gen_time_note.y() >= td.subtitle_lbl.y()
        assert td.gen_time_note.y() < td.stack.y()
        td.close()

    # AddBookDialog: hidden on Steps 1-3, visible directly under "Choose voice and delivery"
    ad = AddBookDialog(store, tokens, models_ok=True)
    ad.show()
    QApplication.processEvents()
    assert ad.gen_time_note.isHidden()
    ad._want_audio_opt = True
    ad._set_step(2)
    QApplication.processEvents()
    assert ad.gen_time_note.isHidden()
    ad._set_step(3)
    QApplication.processEvents()
    assert not ad.gen_time_note.isHidden()
    assert ad.gen_time_note.text() == strings.GEN_TIME_NOTE
    assert ad.gen_time_note.objectName() == "Caption"
    assert ad.gen_time_note.y() > ad.voice_section_title.y()
    assert ad.gen_time_note.y() < ad.voice_selector.y()
    ad._want_audio_opt = False
    ad._sync_mode_state()
    QApplication.processEvents()
    assert ad.gen_time_note.isHidden()
    ad.close()


def test_book_page_gen_panel_stays_compact_without_patience_note(
    tmp_path: Path,
) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    app.setStyleSheet(build_stylesheet(tokens))
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Patience Book",
        author="Author",
        page_count=10,
        chapters=[
            ChapterInput(title="Chapter 1", text="Hello world.", word_count=2),
            ChapterInput(title="Chapter 2", text="Next chapter.", word_count=2),
        ],
        voice="zonos_savannah",
        speed=1.0,
    )

    bp = BookPage(store, tokens)
    bp.load_book(book_id)
    bp.show()
    QApplication.processEvents()

    ev = GenerationEvent(
        kind="progress",
        book_id=book_id,
        chapter_idx=0,
        chapter_pct=35,
        ready_chapters=0,
        total_chapters=2,
        eta_seconds=120,
    )
    bp.update_generation_event(ev, is_paused=False)
    QApplication.processEvents()
    assert not bp.gen_panel.isHidden()
    assert not hasattr(bp, "gen_hint_lbl")
    bp.close()
