"""Regression tests for Phase P1 QA fixes (BUG-08, 09, 11, 12, 15, 17)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.audio_import import AudioImportError, expand_audio_inputs
from app.core.pdf_import import normalize_extracted_line
from app.core.player_controller import PlayerController
from app.core.pronunciation import convert_roman_numerals
from app.core.storage import BookStorage, ChapterInput
from app.ui.theme import resolve_tokens
from app.ui.translate_dialog import TranslateDialog


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_bug08_translate_dialog_allows_editing_source_language(
    tmp_path: Path,
) -> None:
    """Users can correct a misdetected source language in TranslateDialog."""
    _get_app()
    store = BookStorage(tmp_path / "lib")
    tokens = resolve_tokens("dark")
    dlg = TranslateDialog(
        store,
        tokens,
        "French Novel",
        source_language="en_us",
        default_target_language="es",
        models_ok=True,
    )
    try:
        assert dlg.source_language() == "en_us"
        fr_idx = dlg.src_lang_combo.findData("fr_fr")
        assert fr_idx >= 0
        dlg.src_lang_combo.setCurrentIndex(fr_idx)
        assert dlg.source_language() == "fr_fr"
    finally:
        dlg.close()


def test_bug09_sleep_timer_resets_last_label(tmp_path: Path) -> None:
    """End-of-chapter sleep timer clears _last_sleep_label on completion."""
    _get_app()
    store = BookStorage(tmp_path / "lib")
    ctrl = PlayerController(store)
    emitted: list[str] = []
    ctrl.sleep_timer_changed.connect(emitted.append)

    ctrl._sleep_end_of_chapter = True
    ctrl._last_sleep_label = "End of chapter"
    ctrl._advance_virtual_chapter_or_finish(0)
    assert ctrl._sleep_end_of_chapter is False
    assert ctrl._last_sleep_label == ""
    assert emitted[-1] == ""


def test_bug11_normalize_extracted_line_preserves_zwj_zwnj_and_punctuation() -> None:
    """ZWNJ/ZWJ, em-dashes, and typographic quotes must survive import normalization."""
    ml = "അവൻ\u200d വന്നു — \u201cശരി\u201d"
    fa = "می\u200cروم"
    out_ml = normalize_extracted_line(ml)
    out_fa = normalize_extracted_line(fa)
    assert "\u200d" in out_ml
    assert "\u200c" in out_fa
    assert "—" in out_ml
    assert "\u201c" in out_ml and "\u201d" in out_ml


def test_bug12_roman_numerals_do_not_corrupt_i_dot_or_iv() -> None:
    """Avoid turning line-leading 'I.' or standalone medical 'IV' into digits."""
    assert convert_roman_numerals("I. went home early.") == "I. went home early."
    assert (
        convert_roman_numerals("The patient needed an IV drip.")
        == "The patient needed an IV drip."
    )
    assert convert_roman_numerals("Chapter IV") == "Chapter 4"
    assert convert_roman_numerals("IV. The Arrival") == "4. The Arrival"
    assert convert_roman_numerals("Part XII") == "Part 12"


def test_bug15_create_or_get_translation_preserves_ready_audio_metadata(
    tmp_path: Path,
) -> None:
    """Existing ready translations keep their voice/style metadata untouched."""
    store = BookStorage(tmp_path / "lib")
    bid = store.create_book(
        "Metadata Book",
        "Tester",
        2,
        [ChapterInput("Ch 1", "Hello world.", 2)],
        language="en_us",
    )
    tid = store.create_or_get_translation(
        bid,
        "en_us",
        "es",
        voice="zonos_wyatt",
        speed=1.15,
        accent="british",
        accent_strength=0.4,
    )
    with store._connect() as conn:
        conn.execute(
            "UPDATE book_translations SET audio_status = 'ready' WHERE id = ?",
            (tid,),
        )

    tid_again = store.create_or_get_translation(
        bid,
        "en_us",
        "es",
        voice="zonos_savannah",
        speed=0.9,
        accent="auto",
        accent_strength=1.0,
    )
    assert tid_again == tid
    tr = store.get_translation(tid)
    assert tr is not None
    assert tr["voice"] == "zonos_wyatt"
    assert tr["speed"] == pytest.approx(1.15)
    assert tr["accent"] == "british"
    assert tr["accent_strength"] == pytest.approx(0.4)


def test_bug17_expand_audio_inputs_multidisc_and_mixed_guards(tmp_path: Path) -> None:
    """Multi-disc MP3 subfolders are discovered; mixed/multi M4B folders fail clearly."""
    disc_root = tmp_path / "multidisc"
    (disc_root / "Disc 1").mkdir(parents=True)
    (disc_root / "Disc 2").mkdir(parents=True)
    f1 = disc_root / "Disc 1" / "01.mp3"
    f2 = disc_root / "Disc 1" / "02.mp3"
    f3 = disc_root / "Disc 2" / "01.mp3"
    for f in (f1, f2, f3):
        f.write_bytes(b"MP3")

    expanded = expand_audio_inputs([disc_root])
    assert expanded == [f1.resolve(), f2.resolve(), f3.resolve()]

    mixed_dir = tmp_path / "mixed"
    mixed_dir.mkdir()
    (mixed_dir / "a.mp3").write_bytes(b"MP3")
    (mixed_dir / "b.m4b").write_bytes(b"M4B")
    with pytest.raises(AudioImportError) as exc_mix:
        expand_audio_inputs([mixed_dir])
    assert exc_mix.value.code == "mixed_formats"

    multi_m4b = tmp_path / "multi_m4b"
    multi_m4b.mkdir()
    (multi_m4b / "part1.m4b").write_bytes(b"M4B")
    (multi_m4b / "part2.m4b").write_bytes(b"M4B")
    with pytest.raises(AudioImportError) as exc_m4b:
        expand_audio_inputs([multi_m4b])
    assert exc_m4b.value.code == "mixed_formats"
