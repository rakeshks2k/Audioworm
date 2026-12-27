"""Tests for single-task, sequential, and busy notices in AddBookDialog Step 3 & 4."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.chapters import EditableChapter
from app.core.storage import BookStorage
from app.ui import strings
from app.ui.add_book_dialog import (
    MODE_READ_LISTEN,
    MODE_READ_ONLY,
    MODE_TRANSLATE_LISTEN,
    MODE_TRANSLATE_READ,
    AddBookDialog,
)
from app.ui.theme import build_stylesheet, resolve_tokens


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _seed_step3(dlg: AddBookDialog) -> None:
    dlg._chapters = [EditableChapter("Ch 1", "Hello world. Second sentence.", 4)]
    dlg._source_lang = "en_us"
    dlg._original_voice_lang = "en_us"
    dlg._set_target_language("es")
    dlg._set_step(2)
    QApplication.processEvents()


def test_step3_idle_shows_quiet_single_task_note_and_chained_card(tmp_path: Path) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    app.setStyleSheet(build_stylesheet(tokens))
    store = BookStorage(tmp_path)

    dlg = AddBookDialog(store, tokens, models_ok=True, active_task=None)
    dlg.show()
    _seed_step3(dlg)

    # Default idle (With audio): State A quiet note visible, B & C hidden
    assert dlg.busy_banner_card.isHidden()
    assert dlg.chained_order_card.isHidden()
    assert not dlg.task_order_note.isHidden()
    assert dlg.task_order_lbl.text() == strings.SINGLE_TASK_NOTE

    # Switching to Read only keeps quiet note visible (no layout jump)
    dlg.select_import_mode(MODE_READ_ONLY)
    QApplication.processEvents()
    assert not dlg.task_order_note.isHidden()
    assert dlg.chained_order_card.isHidden()
    assert dlg.next_btn.text() == strings.BTN_SAVE_BOOK

    # Chained: With audio + Translate (original audio) -> State B
    dlg.select_import_mode(MODE_READ_LISTEN)
    dlg.translate_chk.setChecked(True)
    dlg.translate_audio_chk.setChecked(False)
    QApplication.processEvents()
    if dlg.translate_chk.isEnabled():
        assert dlg.busy_banner_card.isHidden()
        assert dlg.task_order_note.isHidden()
        assert not dlg.chained_order_card.isHidden()
        assert dlg.chained_order_card.objectName() == "Card"
        assert dlg.chained_order_title.text() == "What happens next"
        assert dlg.chained_step1_pill.text() == "Translate to Spanish"
        assert dlg.chained_step2_pill.text() == "Generate US English audio"
        assert dlg.info_section_divider.isHidden()
        assert "1. Translate to Spanish" in dlg.step4_subtitle.text()

        # Check "Generate audiobook in Spanish" -> target audio pill updates live
        dlg.select_import_mode(MODE_TRANSLATE_LISTEN)
        QApplication.processEvents()
        assert dlg.chained_step1_pill.text() == "Translate to Spanish"
        assert dlg.chained_step2_pill.text() == "Generate Spanish audio"
        assert "2. Generate Spanish audio" in dlg.step4_subtitle.text()

        # Translate only (Read only + Translate) returns to quiet State A
        dlg.select_import_mode(MODE_TRANSLATE_READ)
        QApplication.processEvents()
        assert dlg.chained_order_card.isHidden()
        assert not dlg.task_order_note.isHidden()
        assert dlg.next_btn.text() == strings.BTN_TRANSLATE_SAVE

    dlg.close()


def test_step3_and_step4_busy_state_informs_user_and_updates_cta(tmp_path: Path) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    app.setStyleSheet(build_stylesheet(tokens))
    store = BookStorage(tmp_path)

    dlg = AddBookDialog(
        store,
        tokens,
        models_ok=True,
        active_task=("generating", "Children of Ruin"),
    )
    dlg.show()
    _seed_step3(dlg)

    # State C: busy banner visible at top, options remain usable, A/B hidden
    assert not dlg.busy_banner_card.isHidden()
    assert "Children of Ruin" in dlg.busy_banner_title.text()
    assert "generating audio" in dlg.busy_banner_title.text()
    assert dlg.chained_order_card.isHidden()
    assert dlg.task_order_note.isHidden()
    assert dlg.mode_cards[MODE_READ_LISTEN].isEnabled()

    # Proceeding to Step 4 shows "Save for later" instead of misleading "Generate audiobook"
    dlg._set_step(3)
    QApplication.processEvents()
    assert dlg.next_btn.text() == strings.BTN_SAVE_FOR_LATER

    # Translate-only on Step 3 also shows "Save for later" when busy
    dlg._set_step(2)
    dlg.select_import_mode(MODE_TRANSLATE_READ)
    QApplication.processEvents()
    if dlg.translate_chk.isEnabled():
        assert dlg.next_btn.text() == strings.BTN_SAVE_FOR_LATER

    dlg.close()


def test_translation_quality_copy_has_no_jargon() -> None:
    assert "greedy" not in strings.SETTINGS_TRANSLATION_QUALITY_FAST.lower()
    assert "decoding" not in strings.SETTINGS_TRANSLATION_QUALITY_FAST.lower()
    assert strings.SETTINGS_TRANSLATION_QUALITY_FAST == "Fast (quicker results)"
