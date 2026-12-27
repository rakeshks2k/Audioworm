"""Tests for Smart Voice (Lite): book type, casting, dialogue split, and multi-voice TTS."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.casting import (
    ZONOS3_FEMALE_POOL,
    ZONOS3_MALE_POOL,
    analyze_book_cast,
    segment_chapter_with_voices,
)
from app.core.generator import GenerationJob
from app.core.storage import BookStorage, ChapterInput
from app.ui.cast_view import VoiceCastDialog
from app.ui.theme import resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_fiction_vs_nonfiction_and_speaker_gender_guessing() -> None:
    non_fiction = [
        "Introduction\n\n"
        "Solar panels convert sunlight directly into electrical current using silicon cells. "
        "Efficiency depends on temperature, roof angle, and inverter conversion losses across "
        "residential installations over decades of operation."
    ]
    nf_analysis = analyze_book_cast(non_fiction)
    assert nf_analysis.book_type == "non_fiction"
    assert nf_analysis.suggested_narrator == "zonos_wyatt"

    fiction = [
        "Chapter 1\n\n"
        '"Where is the map?" Maria asked, adjusting her lantern.\n\n'
        '"Right beside the compass," Arthur said. He pointed toward the oak desk.\n\n'
        '"We leave at dawn," Maria replied.\n\n'
        '"Watch the tide," Xylar whispered quietly.'
    ]
    fic_analysis = analyze_book_cast(fiction)
    assert fic_analysis.book_type == "fiction"
    assert fic_analysis.suggested_narrator == "zonos_savannah"

    by_name = {m.character_name: m for m in fic_analysis.cast}
    assert by_name["Maria"].gender == "Female"
    assert by_name["Maria"].voice in ZONOS3_FEMALE_POOL
    assert by_name["Maria"].voice != fic_analysis.suggested_narrator
    assert by_name["Arthur"].gender == "Male"
    assert by_name["Arthur"].voice in ZONOS3_MALE_POOL
    # Unknown name with no pronouns falls back to narrator safely
    assert by_name["Xylar"].gender == "Unknown"
    assert by_name["Xylar"].voice == fic_analysis.suggested_narrator

    # Deterministic across repeated runs
    fic_analysis_2 = analyze_book_cast(fiction)
    assert fic_analysis_2.cast == fic_analysis.cast


def test_honorifics_gender_and_character_style_defaults() -> None:
    from app.core.casting import ZONOS3_FEMALE_POOL, ZONOS3_MALE_POOL, voice_gender

    chapters = [
        "Chapter 1\n\n"
        '"Take care in the corridor," Mrs. Bennet whispered.\n\n'
        '"Stand your ground!" Mr. Collins shouted.\n\n'
        '"I must not fear," Chani murmured.\n\n'
        '"Follow the ridge," Stilgar said.\n\n'
        '"Stay alert," Mrs. Bennet whispered.'
    ]
    analysis = analyze_book_cast(chapters, engine="zonos3")
    by_name = {m.character_name: m for m in analysis.cast}

    assert by_name["Bennet"].gender == "Female"
    assert by_name["Bennet"].voice in ZONOS3_FEMALE_POOL
    assert voice_gender(by_name["Bennet"].voice) == "Female"
    assert by_name["Bennet"].emotion == "suspenseful"
    assert by_name["Bennet"].accent in ("american", "british", "irish")

    assert by_name["Collins"].gender == "Male"
    assert by_name["Collins"].voice in ZONOS3_MALE_POOL
    assert voice_gender(by_name["Collins"].voice) == "Male"
    assert by_name["Collins"].emotion == "angry"
    assert by_name["Collins"].pitch <= 0.0

    assert by_name["Chani"].gender == "Female"
    assert by_name["Chani"].voice in ZONOS3_FEMALE_POOL
    assert by_name["Chani"].emotion == "suspenseful"

    assert by_name["Stilgar"].gender == "Male"
    assert by_name["Stilgar"].voice in ZONOS3_MALE_POOL
    assert by_name["Stilgar"].pitch <= 0.0


def test_dialogue_segmentation_and_cast_ui_and_real_multivoice_tts(
    tmp_path: Path,
) -> None:
    _get_app()
    text = (
        "Chapter 1\n\n"
        '"Ready to sail?" Maria asked.\n\n'
        '"Always ready," Arthur replied.'
    )
    analysis = analyze_book_cast([text], narrator_voice="zonos_savannah")
    cast_map = {m.character_name: m.voice for m in analysis.cast}
    segs_with_voices = segment_chapter_with_voices(
        text, narrator_voice="zonos_savannah", cast_map=cast_map, smart_voice=True
    )

    voices_used = {v for _s, v in segs_with_voices}
    assert "zonos_savannah" in voices_used
    assert cast_map["Maria"] in voices_used
    assert cast_map["Arthur"] in voices_used
    for seg, _v in segs_with_voices:
        sliced = " ".join(text[seg.char_start : seg.char_end].split())
        assert sliced == seg.text

    # Test VoiceCastDialog override & single-narrator toggle
    dlg = VoiceCastDialog(resolve_tokens("dark"), analysis.cast, "zonos_savannah", 1.0)
    idx_imogen = dlg._combos[0].findData("zonos_imogen")
    dlg._combos[0].setCurrentIndex(idx_imogen)
    updated = dlg.resulting_cast()
    assert updated[0].voice == "zonos_imogen"
    dlg._choose_single_narrator()
    assert dlg.resulting_cast() == []
    dlg._cleanup()

    # Real ZONOS3-Mini multi-voice generation without model reload
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Multi Voice Tale",
        author="Tester",
        page_count=1,
        chapters=[ChapterInput("Chapter 1", text, 10)],
        voice="zonos_savannah",
        speed=1.0,
    )
    store.save_book_cast(
        book_id,
        "fiction",
        True,
        [(m.character_name, m.gender, m.voice, m.line_count) for m in analysis.cast],
    )
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, regenerate=False)
    job = GenerationJob(store, book_id)
    job.start()
    done = False
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        if any(e.kind == "book_done" for e in job.poll_events()):
            done = True
            break
        time.sleep(0.1)
    job.join(timeout=5)
    assert done

    ch = store.get_chapters(book_id)[0]
    db_segs = store.get_chapter_segments(int(ch["id"]))
    assert len({s["voice"] for s in db_segs}) >= 2


def test_zonos3_voice_cast_dialog_controls_gender_sync_and_persistence(
    tmp_path: Path,
) -> None:
    from app.core.casting import voice_gender
    from app.core.tts_engine import ENGINE_ZONOS3

    _get_app()
    store = BookStorage(tmp_path)
    chapters = [
        "Chapter 1\n\n"
        '"Watch the ridge," Maria whispered.\n\n'
        '"Hold your fire!" Arthur shouted.'
    ]
    analysis = analyze_book_cast(chapters, engine=ENGINE_ZONOS3)
    dlg = VoiceCastDialog(
        resolve_tokens("dark"),
        analysis.cast,
        analysis.suggested_narrator,
        1.0,
        engine=ENGINE_ZONOS3,
        storage=store,
    )
    try:
        dlg.show()
        QApplication.processEvents()

        from PySide6.QtCore import QPoint

        # 3-row layout: Preview on line 1, Voice|Accent on line 2, Emotion|Pitch on line 3
        assert not hasattr(dlg, "_gender_combos")
        assert len(dlg._accent_combos) == 2
        assert len(dlg._emotion_combos) == 2
        assert len(dlg._pitch_sliders) == 2
        card = dlg._cards[0]
        prev_y = dlg._preview_buttons[0].mapTo(card, QPoint(0, 0)).y()
        voice_y = dlg._combos[0].mapTo(card, QPoint(0, 0)).y()
        accent_y = dlg._accent_combos[0].mapTo(card, QPoint(0, 0)).y()
        emo_y = dlg._emotion_combos[0].mapTo(card, QPoint(0, 0)).y()
        emo_cy = emo_y + dlg._emotion_combos[0].height() // 2
        pitch_cy = (
            dlg._pitch_sliders[0].mapTo(card, QPoint(0, 0)).y()
            + dlg._pitch_sliders[0].height() // 2
        )
        assert prev_y < voice_y
        assert voice_y == accent_y
        assert emo_y > voice_y
        assert abs(emo_cy - pitch_cy) <= 2
        assert dlg._combos[0].size() == dlg._accent_combos[0].size()
        assert dlg._combos[0].size() == dlg._emotion_combos[0].size()
        assert dlg._pitch_sliders[0].width() >= 200
        assert dlg._cards[0].y() + dlg._cards[0].height() <= dlg._cards[1].y()

        assert voice_gender(str(dlg._combos[0].currentData())) == "Female"
        assert dlg._emotion_combos[0].currentData() == "suspenseful"

        assert voice_gender(str(dlg._combos[1].currentData())) == "Male"
        assert dlg._emotion_combos[1].currentData() == "angry"

        # Switching to a Male voice automatically updates derived character gender
        m_idx = dlg._combos[0].findData("zonos_wyatt")
        assert m_idx >= 0
        dlg._combos[0].setCurrentIndex(m_idx)
        assert dlg.resulting_cast()[0].gender == "Male"

        # Overriding accent, emotion, pitch propagates into resulting_cast() & DB
        acc_idx = dlg._accent_combos[1].findData("british")
        emo_idx = dlg._emotion_combos[1].findData("dramatic")
        dlg._accent_combos[1].setCurrentIndex(acc_idx)
        dlg._emotion_combos[1].setCurrentIndex(emo_idx)
        dlg._pitch_sliders[1].setValue(-6)

        updated = dlg.resulting_cast()
        assert updated[1].accent == "british"
        assert updated[1].emotion == "dramatic"
        assert updated[1].pitch == -0.6

        book_id = store.create_book(
            title="Cast Styles Book",
            author="Tester",
            page_count=1,
            chapters=[ChapterInput("Ch 1", chapters[0], 10)],
            voice=analysis.suggested_narrator,
            engine=ENGINE_ZONOS3,
        )
        store.save_book_cast(book_id, "fiction", True, updated)
        saved = {r["character_name"]: r for r in store.get_book_cast(book_id)}
        assert saved["Arthur"]["accent"] == "british"
        assert saved["Arthur"]["emotion"] == "dramatic"
        assert saved["Arthur"]["pitch"] == -0.6
    finally:
        dlg._cleanup()


def test_split_quotes_and_pronoun_speaker_continuity() -> None:
    from app.core.casting import character_seed, segment_chapter_with_cast

    chapter = (
        '"I know," Maria said, "that we must leave before dawn."\n\n'
        '"Hold fast," Arthur replied. "The tide is rising."\n\n'
        '"Stay close to the rail," she whispered.'
    )
    cast_map = {"Maria": "zonos_imogen", "Arthur": "zonos_rupert"}
    segs = segment_chapter_with_cast(
        chapter, narrator_voice="zonos_savannah", cast_map=cast_map, smart_voice=True
    )

    by_text = {seg.text: (voice, spk, seg.break_after) for seg, voice, spk in segs}
    assert by_text['"I know,"'][:2] == ("zonos_imogen", "maria")
    assert by_text['"I know,"'][2] == "clause"
    assert by_text['"that we must leave before dawn."'][:2] == ("zonos_imogen", "maria")
    assert by_text['"Hold fast,"'][:2] == ("zonos_rupert", "arthur")
    assert by_text['"The tide is rising."'][:2] == ("zonos_rupert", "arthur")
    assert by_text['"Stay close to the rail,"'][:2] == ("zonos_imogen", "maria")

    assert character_seed("zonos_imogen", "maria") == character_seed(
        "zonos_imogen", "maria"
    )
    assert character_seed("zonos_imogen", "maria") != character_seed(
        "zonos_rupert", "arthur"
    )


def test_dynamic_document_and_character_preview_extraction() -> None:
    from app.core.casting import extract_character_preview_lines
    from app.core.storage import DEFAULT_PREVIEW_FALLBACK, extract_preview_excerpt
    from app.core.tts_engine import ENGINE_ZONOS3

    chapters = [
        "Chapter 1\n\n"
        "Rain battered the lantern glass above the wet cobblestones.\n\n"
        '"Watch the ridge carefully," Maria whispered.\n\n'
        '"Hold your fire until the fog lifts!" Arthur shouted.'
    ]
    excerpt = extract_preview_excerpt(chapters)
    assert "lantern glass" in excerpt
    assert not excerpt.startswith("Chapter 1")
    assert "mind-killer" not in excerpt.lower()
    assert extract_preview_excerpt([]) == DEFAULT_PREVIEW_FALLBACK

    lines = extract_character_preview_lines(chapters, ["Maria", "Arthur", "Ghost"])
    assert "Watch the ridge" in lines["Maria"]
    assert "Hold your fire" in lines["Arthur"]
    assert "Ghost" not in lines

    _get_app()
    analysis = analyze_book_cast(chapters, engine=ENGINE_ZONOS3)
    dlg = VoiceCastDialog(
        resolve_tokens("dark"),
        analysis.cast,
        analysis.suggested_narrator,
        1.0,
        engine=ENGINE_ZONOS3,
        chapter_texts=chapters,
    )
    try:
        assert "Watch the ridge" in dlg._row_samples.get("Maria", "")
        assert "Hold your fire" in dlg._row_samples.get("Arthur", "")
        assert "lantern glass" in dlg._fallback_preview_text
    finally:
        dlg._cleanup()
