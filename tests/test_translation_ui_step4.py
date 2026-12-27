"""Tests for Step 4 (Translation UI): TranslateDialog, AddBookDialog, and BookPage variants."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.chapters import EditableChapter
from app.core.pdf_import import ExtractedPdf
from app.core.storage import BookStorage, ChapterInput
from app.core.translator import is_translation_model_available
from app.ui.add_book_dialog import AddBookDialog
from app.ui.book_page import BookPage
from app.ui.theme import resolve_tokens
from app.ui.translate_dialog import TranslateDialog


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_translate_dialog_pair_validation_and_toggle(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    dlg = TranslateDialog(
        store,
        tokens,
        "Sample Book",
        source_language="en_us",
        default_target_language="kn",
    )
    assert dlg.source_language() == "en_us"
    assert not hasattr(dlg, "src_country_combo")
    assert hasattr(dlg, "src_lang_combo")
    assert dlg.src_lang_combo.currentData() == "en_us"
    assert "United States · US English (Latin script)" in dlg.src_lang_combo.currentText()
    assert dlg.target_language() == "kn"
    # Audio generation is unchecked by default on Screen 1 with zero stepper chrome
    assert not hasattr(dlg, "stepper")
    assert not hasattr(dlg, "summary_pill")
    assert dlg.generate_audio() is False
    assert dlg.current_step() == 0
    assert dlg.start_btn.text() == "Translate"
    assert dlg.left_btn.text() == "Cancel"
    assert dlg.left_btn.objectName() == "DialogSecondaryButton"

    if is_translation_model_available():
        assert dlg.start_btn.isEnabled()
        # Same FLORES target (en_gb -> eng_Latn) disables submit
        uk_idx = dlg.tgt_country_combo.findData("United Kingdom")
        dlg.tgt_country_combo.setCurrentIndex(uk_idx)
        assert not dlg.start_btn.isEnabled()

        # Switch back to India -> Kannada
        in_idx = dlg.tgt_country_combo.findData("India")
        dlg.tgt_country_combo.setCurrentIndex(in_idx)
        kn_idx = dlg.tgt_lang_combo.findData("kn")
        dlg.tgt_lang_combo.setCurrentIndex(kn_idx)
        assert dlg.start_btn.isEnabled()

    # Checking audio switches primary CTA to Next (no stepper added)
    dlg.generate_audio_chk.setChecked(True)
    assert dlg.start_btn.text() == "Next"
    assert dlg.current_step() == 0

    if is_translation_model_available():
        # Advance to Screen 2 (Voice & delivery)
        dlg.start_btn.click()
        assert dlg.current_step() == 1
        assert "Kannada" in dlg.subtitle_lbl.text()
        assert dlg.left_btn.text() == "Back"
        assert dlg.start_btn.text() == "Translate and generate"
        assert "&" not in dlg.start_btn.text()
        # Going Back preserves selections on Screen 1
        dlg.left_btn.click()
        assert dlg.current_step() == 0
        assert dlg.generate_audio() is True
        assert dlg.target_language() == "kn"

    # Unchecking restores text-only Translate CTA
    dlg.generate_audio_chk.setChecked(False)
    assert dlg.start_btn.text() == "Translate"
    dlg.reject()


def test_add_book_dialog_translate_and_generate_stages_pending_translation(
    tmp_path: Path,
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("light")
    dlg = AddBookDialog(store, tokens, models_ok=True)
    dlg._extracted = ExtractedPdf(
        title="English Novel",
        author="Author",
        page_count=2,
        pages_clean=["Chapter 1\n\nMorning sunlight filled the room."],
        outline=[],
        cover_png_bytes=None,
    )
    dlg._chapters = [EditableChapter("Chapter 1", "Morning sunlight filled the room.", 5)]
    dlg._set_step(1)
    dlg._go_next()

    from app.ui.add_book_dialog import (
        MODE_READ_LISTEN,
        MODE_READ_ONLY,
        MODE_TRANSLATE_LISTEN,
        MODE_TRANSLATE_READ,
    )

    assert dlg.selected_import_mode() == MODE_READ_LISTEN
    assert list(dlg.mode_cards.keys()) == [
        MODE_READ_ONLY,
        MODE_READ_LISTEN,
    ]
    assert "US English (Latin script)" in dlg.step3_summary.text()
    assert "\u2014" not in dlg.step3_summary.text()

    # Mode 1: Read only with Translate OFF hides language pickers and sets Save book CTA on Step 3
    dlg.mode_cards[MODE_READ_ONLY].click()
    assert dlg.selected_import_mode() == MODE_READ_ONLY
    assert not hasattr(dlg, "read_only_card")
    assert not hasattr(dlg, "listen_next_card")
    assert not dlg.translate_chk.isChecked()
    assert dlg.lang_config_card.isHidden()
    assert dlg.next_btn.text() == "Save book"
    assert dlg.next_btn.isEnabled()

    # Mode 2: With audio with Translate OFF advances to Step 4 (Voice) via Next
    dlg.mode_cards[MODE_READ_LISTEN].click()
    assert dlg.selected_import_mode() == MODE_READ_LISTEN
    assert dlg.lang_config_card.isHidden()
    assert dlg.next_btn.text() == "Next"

    if is_translation_model_available():
        # Turning Translate ON works for Read only and hides translated-audio checkbox
        dlg.mode_cards[MODE_READ_ONLY].click()
        dlg.translate_chk.setChecked(True)
        assert dlg.selected_import_mode() == MODE_TRANSLATE_READ
        assert not hasattr(dlg, "src_country_combo")
        assert hasattr(dlg, "src_lang_combo")
        assert not dlg.lang_config_card.isHidden()
        assert dlg.translate_audio_chk.isHidden()
        assert dlg.src_lang_combo.currentData() == "en_us"
        assert "US English (Latin script)" in dlg.src_lang_combo.currentText()
        assert dlg.next_btn.text() == "Translate & save"
        assert dlg.next_btn.isEnabled()

        # Choosing the same language as detected source disables submission
        us_idx = dlg.tgt_country_combo.findData("United States")
        dlg.tgt_country_combo.setCurrentIndex(us_idx)
        en_idx = dlg.tgt_lang_combo.findData("en_us")
        dlg.tgt_lang_combo.setCurrentIndex(en_idx)
        assert not dlg.next_btn.isEnabled()

        in_idx = dlg.tgt_country_combo.findData("India")
        dlg.tgt_country_combo.setCurrentIndex(in_idx)
        kn_idx = dlg.tgt_lang_combo.findData("kn")
        dlg.tgt_lang_combo.setCurrentIndex(kn_idx)
        assert dlg.next_btn.isEnabled()

        # Switching to With audio keeps Translate ON and reveals Generate audiobook in Kannada
        dlg.show()
        dlg.mode_cards[MODE_READ_LISTEN].click()
        QApplication.processEvents()
        assert dlg.translate_chk.isChecked()
        assert not dlg.lang_config_card.isHidden()
        assert not dlg.translate_audio_chk.isHidden()
        assert dlg.translate_audio_title_lbl.text() == "Generate audiobook in Kannada"
        assert dlg.translate_chk.x() > dlg.translate_title_lbl.x()
        assert dlg.translate_audio_chk.x() > dlg.translate_audio_title_lbl.x()
        assert not dlg.translate_audio_chk.isChecked()
        assert dlg.next_btn.text() == "Next"

        # Enabling translated audio enters Step 4 configured for Kannada
        dlg.translate_audio_chk.setChecked(True)
        assert dlg.selected_import_mode() == MODE_TRANSLATE_LISTEN
        assert dlg.next_btn.text() == "Next"
        assert dlg.next_btn.isEnabled()

        dlg._go_next()
        assert dlg.stack.currentIndex() == 3
        assert dlg.smart_voice_card.isHidden()
        assert dlg.voice_selector.selected_language() == "kn"
        assert dlg.next_btn.text() == "Translate & generate audio"
        assert dlg.next_btn.isEnabled()

        saved_events: list[tuple[str, bool]] = []
        dlg.book_saved.connect(lambda bid, sg, _v, _sp: saved_events.append((bid, sg)))
        dlg._go_next()

        assert len(saved_events) == 1
        book_id, start_gen = saved_events[0]
        assert start_gen is False
        pending = dlg.pending_translation()
        assert pending is not None
        src_lang, tgt_lang, _style, want_audio = pending
        assert src_lang == "en_us"
        assert tgt_lang == "kn"
        assert want_audio is True
        assert store.get_book(book_id)["language"] == "en_us"  # type: ignore[index]
        dlg.close()
        dlg.deleteLater()
        QApplication.processEvents()
    else:
        dlg.reject()
        dlg.deleteLater()
        QApplication.processEvents()


def test_add_book_dialog_translate_read_only_flow(tmp_path: Path) -> None:
    _get_app()
    if not is_translation_model_available():
        return
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    dlg = AddBookDialog(store, tokens, models_ok=True)
    dlg._extracted = ExtractedPdf(
        title="English Essay",
        author="Author",
        page_count=1,
        pages_clean=["Chapter 1\n\nCalm evenings by the coast."],
        outline=[],
        cover_png_bytes=None,
    )
    dlg._chapters = [EditableChapter("Chapter 1", "Calm evenings by the coast.", 5)]
    dlg._set_step(1)
    dlg._go_next()

    from app.ui.add_book_dialog import MODE_READ_ONLY

    dlg.mode_cards[MODE_READ_ONLY].click()
    dlg.translate_chk.setChecked(True)
    in_idx = dlg.tgt_country_combo.findData("India")
    dlg.tgt_country_combo.setCurrentIndex(in_idx)
    kn_idx = dlg.tgt_lang_combo.findData("kn")
    dlg.tgt_lang_combo.setCurrentIndex(kn_idx)
    assert dlg.next_btn.isEnabled()

    saved_events: list[tuple[str, bool]] = []
    dlg.book_saved.connect(lambda bid, sg, _v, _sp: saved_events.append((bid, sg)))
    dlg._save_book()

    assert saved_events and saved_events[0][1] is False
    pending = dlg.pending_translation()
    assert pending is not None
    src_lang, tgt_lang, _style, want_audio = pending
    assert src_lang == "en_us"
    assert tgt_lang == "kn"
    assert want_audio is False

    # With audio + Translate ON + translated-audio UNCHECKED -> original audio + text translation
    dlg2 = AddBookDialog(store, tokens, models_ok=True)
    dlg2._extracted = ExtractedPdf(
        title="Bilingual Audio",
        author="Author",
        page_count=1,
        pages_clean=["Chapter 1\n\nCalm evenings by the coast."],
        outline=[],
        cover_png_bytes=None,
    )
    dlg2._chapters = [EditableChapter("Chapter 1", "Calm evenings by the coast.", 5)]
    dlg2._set_step(1)
    dlg2._go_next()
    dlg2.translate_chk.setChecked(True)
    in_idx2 = dlg2.tgt_country_combo.findData("India")
    dlg2.tgt_country_combo.setCurrentIndex(in_idx2)
    kn_idx2 = dlg2.tgt_lang_combo.findData("kn")
    dlg2.tgt_lang_combo.setCurrentIndex(kn_idx2)
    assert not dlg2.translate_audio_chk.isChecked()
    dlg2._go_next()
    assert dlg2.stack.currentIndex() == 3
    assert "US English" in dlg2.voice_section_title.text()
    assert not dlg2.smart_voice_card.isHidden()

    ev2: list[tuple[str, bool]] = []
    dlg2.book_saved.connect(lambda bid, sg, _v, _sp: ev2.append((bid, sg)))
    dlg2._save_book()
    assert ev2 and ev2[0][1] is True
    pending2 = dlg2.pending_translation()
    assert pending2 is not None
    assert pending2[1] == "kn"
    assert pending2[3] is False
    for d in (dlg, dlg2):
        d.close()
        d.deleteLater()
    QApplication.processEvents()


def test_book_page_switches_saved_translation_variants(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    book_id = store.create_book(
        title="Dual Book",
        author="Writer",
        page_count=2,
        chapters=[ChapterInput("Chapter 1", "Hello world.", 2)],
        language="en_us",
    )
    trans_id = store.create_or_get_translation(book_id, "en_us", "kn")
    ct_id = store.get_pending_translation_text_chapters(trans_id)[0]["id"]
    store.save_chapter_translation_text(trans_id, ct_id, "ಅಧ್ಯಾಯ 1", "ಹಲೋ ವರ್ಲ್ಡ್.", 2)

    page = BookPage(store, tokens)
    page.load_book(book_id)
    assert page.variant_combo.count() == 2
    assert page.selected_translation_id() is None

    kn_idx = page.variant_combo.findData(trans_id)
    assert kn_idx >= 0
    page.variant_combo.setCurrentIndex(kn_idx)
    assert page.selected_translation_id() == trans_id
    assert "India" not in page.stats_lbl.text()
    assert "Kannada" not in page.stats_lbl.text()
    assert "India · Kannada" in page.variant_combo.currentText()

    gen_calls: list[tuple[str, int]] = []
    read_calls: list[tuple[str, object]] = []
    page.generate_translation_requested.connect(lambda b, t: gen_calls.append((b, t)))
    page.reading_mode_variant_requested.connect(lambda b, t: read_calls.append((b, t)))
    page._on_generate()
    page._on_read()
    assert gen_calls == [(book_id, trans_id)]
    assert read_calls == [(book_id, trans_id)]
    page.close()


def test_settings_view_persists_translation_quality_mode(tmp_path: Path) -> None:
    from app.ui.settings_view import SettingsView

    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    view = SettingsView(store, tokens)
    assert view.translation_quality_combo.currentData() == "balanced"
    fast_idx = view.translation_quality_combo.findData("fast")
    assert fast_idx >= 0
    view.translation_quality_combo.setCurrentIndex(fast_idx)
    assert store.get_translation_quality() == "fast"
    view.close()

    # Reopening Settings restores the persisted selection
    view2 = SettingsView(store, tokens)
    assert view2.translation_quality_combo.currentData() == "fast"
    view2.close()
