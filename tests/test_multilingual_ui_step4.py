"""Tests for Step 4: Country-divided language UI, Settings persistence, and script auto-detection."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.chapters import EditableChapter
from app.core.pdf_import import ExtractedPdf
from app.core.storage import BookStorage
from app.ui.add_book_dialog import AddBookDialog
from app.ui.settings_view import SettingsView
from app.ui.theme import resolve_tokens
from app.ui.voice_preview import VoicePickerDialog


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_settings_has_no_country_or_language_pickers(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    view = SettingsView(store, tokens)

    assert not hasattr(view, "country_combo")
    assert not hasattr(view, "language_combo")
    assert hasattr(view, "voice_combo")
    assert hasattr(view, "gen_speed_slider")
    view.close()


def test_voice_selector_uses_readonly_language_and_gates_english_accents(
    tmp_path: Path,
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("light")
    dlg = VoicePickerDialog(
        tokens,
        "English Book",
        "Morning sunlight filled the quiet library.",
        default_voice="zonos_savannah",
        default_speed=1.0,
        default_language="en_gb",
        default_accent="british",
        storage=store,
    )
    sel = dlg.selector
    assert not hasattr(sel, "country_combo")
    assert not hasattr(sel, "language_combo")
    assert sel.language_hint_lbl.isHidden()
    assert sel.selected_country() == "United Kingdom"
    assert sel.selected_language() == "en_gb"
    assert sel.accent_combo.isEnabled()

    # Updating internal language programmatically updates accent gating cleanly
    sel.set_language("ja", auto_detected=False)
    assert sel.selected_language() == "ja"
    assert sel.language_hint_lbl.isHidden()
    assert not sel.accent_combo.isEnabled()
    kwargs = sel.style_kwargs()
    assert kwargs["language"] == "ja"
    assert kwargs["accent"] == "auto"
    dlg.reject()


def test_add_book_dialog_auto_detects_hindi_script(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    dlg = AddBookDialog(store, tokens, models_ok=True)
    dlg._extracted = ExtractedPdf(
        title="हिंदी उपन्यास",
        author="लेखक",
        page_count=2,
        pages_clean=["अध्याय 1\n\nयह एक सुंदर हिंदी कहानी है।"],
        outline=[],
        cover_png_bytes=None,
    )
    dlg._chapters = [
        EditableChapter(
            "अध्याय 1",
            "अध्याय 1\n\nयह एक सुंदर हिंदी कहानी है जो भारत के एक छोटे गाँव की है।",
            14,
        )
    ]
    dlg._set_step(1)
    dlg._go_next()

    assert dlg.stack.currentIndex() == 2
    assert "India · Hindi (Devanagari script)" in dlg.step3_summary.text()
    dlg._go_next()
    assert dlg.stack.currentIndex() == 3
    assert dlg.voice_selector.selected_country() == "India"
    assert dlg.voice_selector.selected_language() == "hi"
    assert dlg.voice_selector.language_hint_lbl.isHidden()
    assert not dlg.smart_voice_chk.isChecked()
    assert not dlg.smart_voice_chk.isEnabled()
    dlg.reject()
