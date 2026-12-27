"""Regression tests for inline Character Voices wizard screens, state, and detection."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.casting import (
    CastMember,
    analyze_book_cast,
    extract_character_preview_lines,
    merge_cast_with_saved,
    segment_chapter_with_cast,
)
from app.core.chapters import EditableChapter
from app.core.pdf_import import ExtractedPdf
from app.core.storage import BookStorage, ChapterInput
from app.core.tts_engine import ENGINE_ZONOS3
from app.ui import strings
from app.ui.add_book_dialog import AddBookDialog
from app.ui.cast_view import VoiceCastDialog
from app.ui.theme import build_stylesheet, resolve_tokens
from app.ui.voice_preview import PreviewThread, VoicePickerDialog


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_add_dialog(tmp_path: Path, chapters: list[EditableChapter]) -> AddBookDialog:
    store = BookStorage(tmp_path)
    dlg = AddBookDialog(store, resolve_tokens("dark"), models_ok=True)
    dlg._extracted = ExtractedPdf(
        title="Test Story",
        author="Tester",
        page_count=2,
        pages_clean=[c.text for c in chapters],
        outline=[],
        cover_png_bytes=None,
    )
    dlg._chapters = chapters
    dlg._chapters_version += 1
    dlg._set_step(1)
    dlg._go_next()
    dlg._go_next()
    dlg.show()
    QApplication.processEvents()
    return dlg


def test_add_book_inline_character_voices_step_no_popup(tmp_path: Path) -> None:
    _get_app()
    chapters = [
        EditableChapter(
            "Chapter 1",
            "Chapter 1\n\n"
            + ("The rain fell over the quiet harbor stones. " * 25)
            + '\n\n"We have to leave now," Clara whispered.\n\n'
            '"Not without the map," Julian insisted.',
            200,
        )
    ]
    dlg = _make_add_dialog(tmp_path, chapters)
    try:
        assert dlg.stack.currentIndex() == 3
        assert len(dlg.stepper.step_labels) == 4
        assert dlg.smart_voice_chk.isEnabled()
        assert not dlg.smart_voice_chk.isChecked()
        assert dlg.next_btn.text() == strings.BTN_GENERATE
        assert "2 detected" in dlg.smart_voice_badge.text()

        # Checking Character Voices expands stepper 4 -> 5 and changes CTA to Next (NO popup!)
        with patch.object(
            VoiceCastDialog, "exec", side_effect=AssertionError("must not open popup")
        ):
            dlg.smart_voice_chk.click()
            QApplication.processEvents()

            assert dlg.stack.currentIndex() == 3
            assert dlg.smart_voice_chk.isChecked()
            assert len(dlg.stepper.step_labels) == 4
            assert dlg.next_btn.text() == strings.BTN_NEXT

            # Clicking Next moves inline to Character Voices screen (index 4), stepper stays 4
            dlg.next_btn.click()
            QApplication.processEvents()

        assert dlg.stack.currentIndex() == 4
        assert len(dlg.stepper.step_labels) == 4
        assert dlg.back_btn.isHidden()
        assert dlg.single_narrator_btn.isVisible()
        assert dlg.single_narrator_btn.x() > dlg.cancel_btn.x()
        assert dlg.single_narrator_btn.x() < dlg.next_btn.x()
        assert dlg.next_btn.text() == strings.BTN_GENERATE
        assert len(dlg.cast_panel._cast) == 2

        # Customize Clara inline -> submit directly saves custom voice with NO popup
        w_idx = dlg.cast_panel._combos[0].findData("zonos_willow")
        assert w_idx >= 0
        dlg.cast_panel._combos[0].setCurrentIndex(w_idx)
        n_idx = dlg.cast_panel._emotion_combos[0].findData("neutral")
        dlg.cast_panel._emotion_combos[0].setCurrentIndex(n_idx)
        dlg.cast_panel._pitch_sliders[0].setValue(0)

        # Submitting from Character Voices screen saves directly with NO popup
        with patch.object(
            VoiceCastDialog, "exec", side_effect=AssertionError("must not open popup")
        ):
            dlg.next_btn.click()
            QApplication.processEvents()

        books = dlg.storage.list_books()
        assert len(books) == 1
        assert bool(books[0]["smart_voice"]) is True
        saved = {r["character_name"]: r for r in dlg.storage.get_book_cast(books[0]["id"])}
        assert saved["Clara"]["voice"] == "zonos_willow"
        assert saved["Clara"]["emotion"] == "neutral"
        assert saved["Clara"]["pitch"] == 0.0
    finally:
        dlg.reject()


def test_add_book_step5_single_narrator_and_zero_dialogue(tmp_path: Path) -> None:
    _get_app()
    # Zero dialogue disables card cleanly with unmistakable muted state
    empty_dlg = _make_add_dialog(
        tmp_path,
        [
            EditableChapter(
                "Chapter 1",
                "Chapter 1\n\nThis handbook explains indexing and cache locality in depth.",
                12,
            )
        ],
    )
    try:
        assert not empty_dlg.smart_voice_chk.isEnabled()
        assert not empty_dlg.smart_voice_chk.isChecked()
        assert "No dialogue detected" in empty_dlg.smart_voice_hint.text()
        assert "0 detected" in empty_dlg.smart_voice_badge.text()
        assert (
            empty_dlg.tokens.text_secondary in empty_dlg.smart_voice_title_lbl.styleSheet()
        )
        assert empty_dlg.smart_voice_card.cursor().shape() == Qt.CursorShape.ArrowCursor
    finally:
        empty_dlg.reject()

    # Use single narrator from Step 5 unchecks Character Voices & collapses stepper to 4
    dlg = _make_add_dialog(
        tmp_path / "b",
        [
            EditableChapter(
                "Chapter 1",
                '"Wait here," Clara whispered.\n\n"Alright," Julian replied.',
                10,
            )
        ],
    )
    try:
        dlg.smart_voice_chk.click()
        dlg.next_btn.click()
        QApplication.processEvents()
        assert dlg.stack.currentIndex() == 4
        dlg.single_narrator_btn.click()
        QApplication.processEvents()
        assert dlg.stack.currentIndex() == 3
        assert not dlg.smart_voice_chk.isChecked()
        assert len(dlg.stepper.step_labels) == 4
        assert dlg.next_btn.text() == strings.BTN_GENERATE
    finally:
        dlg.reject()


def test_voice_picker_inline_two_screen_stack_and_saved_cast(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    text = (
        "Chapter 1\n\n"
        '"Watch the gate," Elena murmured.\n\n'
        '"I hear footsteps," Victor stammered.'
    )
    book_id = store.create_book(
        title="Gate Watch",
        author="Author",
        page_count=1,
        chapters=[ChapterInput("Ch 1", text, 15)],
        voice="zonos_wyatt",
        engine=ENGINE_ZONOS3,
    )
    store.save_book_cast(
        book_id,
        "fiction",
        True,
        [
            CastMember(
                "Elena",
                "Female",
                "zonos_imogen",
                1,
                accent="auto",
                emotion="neutral",
                pitch=0.0,
            ),
            CastMember(
                "Victor",
                "Male",
                "zonos_cillian",
                1,
                accent="irish",
                emotion="dramatic",
                pitch=-0.4,
            ),
        ],
    )
    saved = store.get_book_cast(book_id)
    dlg = VoicePickerDialog(
        resolve_tokens("dark"),
        "Gate Watch",
        text,
        "zonos_wyatt",
        1.0,
        default_smart_voice=True,
        storage=store,
        book_id=book_id,
        chapter_texts=[text],
        saved_cast=saved,
        allow_character_voices=True,
    )
    try:
        dlg.show()
        QApplication.processEvents()
        assert dlg.stack.currentIndex() == 0
        assert dlg.smart_voice_chk.isChecked()
        assert "Configured" in dlg.smart_voice_badge.text()
        assert dlg.primary_btn.text() == strings.BTN_NEXT

        with patch.object(
            VoiceCastDialog, "exec", side_effect=AssertionError("must not open popup")
        ):
            dlg.primary_btn.click()
            QApplication.processEvents()

        assert dlg.stack.currentIndex() == 1
        assert dlg.back_btn.isHidden()
        assert dlg.single_narrator_btn.isVisible()
        assert dlg.primary_btn.text() == strings.BTN_GENERATE

        by_name = {m.character_name: i for i, m in enumerate(dlg.cast_panel._cast)}
        ei = by_name["Elena"]
        assert dlg.cast_panel._accent_combos[ei].currentData() == "auto"
        assert dlg.cast_panel._emotion_combos[ei].currentData() == "neutral"
        assert dlg.cast_panel._pitch_sliders[ei].value() == 0
        vi = by_name["Victor"]
        assert dlg.cast_panel._accent_combos[vi].currentData() == "irish"
        assert dlg.cast_panel._emotion_combos[vi].currentData() == "dramatic"
        assert dlg.cast_panel._pitch_sliders[vi].value() == -4

        dlg.single_narrator_btn.click()
        QApplication.processEvents()
        assert dlg.stack.currentIndex() == 0
        assert not dlg.smart_voice_chk.isChecked()
        assert dlg.primary_btn.text() == strings.BTN_GENERATE
        assert dlg.resulting_cast() == []
    finally:
        dlg.reject()


def test_expanded_speech_verbs_and_merge_helper() -> None:
    analysis = analyze_book_cast(
        [
            '"Stay quiet," Nora hissed.\n\n'
            '"I cannot," Devon pleaded.\n\n'
            '"Then run," Marco bellowed.'
        ]
    )
    names = {m.character_name for m in analysis.cast}
    assert {"Nora", "Devon", "Marco"} <= names

    merged = merge_cast_with_saved(
        analysis.cast,
        [CastMember("Nora", "Female", "zonos_morgana", 1, "british", "calm", -0.2)],
        engine="zonos3",
    )
    nora = next(m for m in merged if m.character_name == "Nora")
    assert nora.voice == "zonos_morgana"
    assert nora.accent == "british"
    assert nora.emotion == "calm"
    assert nora.pitch == -0.2


def test_colon_script_dialogue_and_card_click_non_blocking(tmp_path: Path) -> None:
    script_text = (
        'Note: "Ignore headings like this."\n\n'
        'Paul: "Why do I keep seeing things?" '
        'Lady Jessica: "Perhaps you understand more than others." '
        'Paul: "Then why accept?"\n\n'
        'Chani: "Dreams do not make you one of us."'
    )
    analysis = analyze_book_cast([script_text], language="en_us")
    by_name = {m.character_name: m for m in analysis.cast}
    assert {"Paul", "Jessica", "Chani"} == set(by_name)
    assert by_name["Paul"].line_count == 2
    assert by_name["Jessica"].gender == "Female"
    assert "Note" not in by_name

    segs = segment_chapter_with_cast(
        script_text,
        narrator_voice="zonos_savannah",
        cast_map={k: v.voice for k, v in by_name.items()},
        smart_voice=True,
    )
    voiced = [(s.text, spk) for s, _v, spk in segs if spk]
    assert [spk for _t, spk in voiced] == ["paul", "jessica", "paul", "chani"]

    dashed = '—Paul: "Hold position." •Jessica: "They are coming."'
    assert {m.character_name for m in analyze_book_cast([dashed]).cast} == {
        "Paul",
        "Jessica",
    }

    _get_app()
    tokens = resolve_tokens("dark")
    assert "QCheckBox::indicator:disabled" in build_stylesheet(tokens)

    dlg = _make_add_dialog(tmp_path, [EditableChapter("Chapter 1", script_text, 40)])
    try:
        assert dlg.smart_voice_chk.isEnabled()
        assert dlg.smart_voice_chk.width() >= 24
        assert dlg.smart_voice_chk.height() >= 24
        assert "3 detected" in dlg.smart_voice_badge.text()

        # Clicking anywhere on the card toggles & expands stepper (NO popup!)
        QTest.mouseClick(
            dlg.smart_voice_card,
            Qt.MouseButton.LeftButton,
            pos=dlg.smart_voice_card.rect().center(),
        )
        QApplication.processEvents()
        assert dlg.smart_voice_chk.isChecked()
        assert dlg.stack.currentIndex() == 3
        assert len(dlg.stepper.step_labels) == 4

        with (
            patch.object(PreviewThread, "isRunning", return_value=True),
            patch.object(
                PreviewThread,
                "wait",
                side_effect=AssertionError("park_idle_engine must not block GUI thread"),
            ),
            patch.object(
                PreviewThread,
                "request_warmup",
                side_effect=AssertionError("cast step must not eagerly warm second worker"),
            ),
        ):
            dlg.next_btn.click()
            QApplication.processEvents()
        assert dlg.stack.currentIndex() == 4
    finally:
        dlg.reject()


def test_unquoted_all_caps_script_dialogue_and_negative_guards(tmp_path: Path) -> None:
    script = (
        "DUNE\n\n"
        "The room was dark. PAUL: Mother? Lady Jessica entered the room. "
        "JESSICA: You're awake early. PAUL: I saw her again. JESSICA: Who? "
        "PAUL: The girl. The one from my dreams. She was standing in the desert. "
        "Jessica studied his face. JESSICA: Dreams can be strange things, Paul. "
        "PAUL: She looked at me. Then everything disappeared. "
        "A moment of silence passed.\n\n"
        "JESSICA: Perhaps one day you'll understand.\n\n"
        "PAUL: That's what you always say."
    )
    analysis = analyze_book_cast([script], language="en_us")
    assert analysis.book_type == "fiction"
    by_name = {m.character_name: m for m in analysis.cast}
    assert set(by_name) == {"Paul", "Jessica"}
    assert by_name["Paul"].gender == "Male"
    assert by_name["Paul"].line_count == 5
    assert by_name["Jessica"].gender == "Female"
    assert by_name["Jessica"].line_count == 4

    previews = extract_character_preview_lines([script], ["Paul", "Jessica"])
    assert len(previews["Paul"]) >= 12
    assert "understand" in previews["Jessica"] or "awake early" in previews["Jessica"]

    cast_map = {k: v.voice for k, v in by_name.items()}
    segs = segment_chapter_with_cast(
        script, narrator_voice="zonos_savannah", cast_map=cast_map, smart_voice=True
    )
    by_spk = [(s.text, spk) for s, _v, spk in segs]
    assert any(spk == "paul" and "She looked at me." in txt for txt, spk in by_spk)
    assert any(
        spk is None and "Lady Jessica entered the room." in txt for txt, spk in by_spk
    )
    assert any(spk is None and "Jessica studied his face." in txt for txt, spk in by_spk)
    assert any(spk is None and "A moment of silence passed." in txt for txt, spk in by_spk)
    assert any(spk == "jessica" and "Perhaps one day" in txt for txt, spk in by_spk)
    for s, _v, _spk in segs:
        assert script[s.char_start : s.char_end].strip()

    non_dialogue = [
        "NOTE: Please keep this document safe.\n\n"
        "RESULT: PASS\n\nSCORE: 13 / 15\n\nAMOUNT: 50.00\n\n"
        "Applicant Name : JANE DOE\n\n"
        "ERROR: Connection timed out.\n\n"
        "BUG: Button misaligned."
    ]
    nd = analyze_book_cast(non_dialogue, language="en_us")
    assert nd.book_type == "non_fiction"
    assert nd.cast == []

    _get_app()
    dlg = _make_add_dialog(tmp_path, [EditableChapter("DUNE", script, 90)])
    try:
        assert dlg.smart_voice_chk.isEnabled()
        assert "Fiction · 2 detected" == dlg.smart_voice_badge.text()
        dlg.smart_voice_chk.click()
        dlg.next_btn.click()
        QApplication.processEvents()
        assert dlg.stack.currentIndex() == 4
        assert {m.character_name for m in dlg.cast_panel._cast} == {"Paul", "Jessica"}
    finally:
        dlg.reject()
