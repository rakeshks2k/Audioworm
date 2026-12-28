"""Regression tests for multi-language book isolation bugs."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtWidgets import QApplication

from app.core.audio_store import ChapterAudioAccumulator
from app.core.segmenter import TextSegment
from app.core.storage import BookStorage, ChapterInput
from app.core.tts_engine import SAMPLE_RATE
from app.ui.main_window import MainWindow


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_playing_translated_bookmark_preserves_translation_id(tmp_path: Path) -> None:
    _app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Multilingual Book",
        "Author",
        4,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
        language="en_us",
    )
    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    t_ch = store.get_translation_chapters(es_id, include_text=False)[0]
    store.save_chapter_translation_text(
        es_id, int(t_ch["id"]), "Capítulo 1", "Hola mundo.", 2
    )

    # Save real dummy audio for both original and Spanish so play button is enabled
    acc_orig = ChapterAudioAccumulator()
    acc_orig.add_segment(
        TextSegment(0, "Hello world.", 0, 12, "sentence"),
        np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )
    orig_path, orig_dur, orig_tim = acc_orig.write_atomic(
        store.chapter_audio_path(book_id, 0)
    )
    ch0 = store.get_chapters(book_id, include_text=False)[0]
    store.save_chapter_audio(book_id, int(ch0["id"]), orig_path, orig_dur, orig_tim)

    acc_es = ChapterAudioAccumulator()
    acc_es.add_segment(
        TextSegment(0, "Hola mundo.", 0, 11, "sentence"),
        np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )
    es_path, es_dur, es_tim = acc_es.write_atomic(
        store.translation_chapter_audio_path(book_id, "es", 0)
    )
    store.save_translation_chapter_audio(
        book_id, es_id, int(t_ch["id"]), "es", es_path, es_dur, es_tim
    )

    # Add one bookmark on the Spanish translation and one on the original
    store.add_bookmark(book_id, 0, 1200, "Spanish spot", translation_id=es_id)
    store.add_bookmark(book_id, 0, 500, "Original spot", translation_id=None)

    win = MainWindow(store, verify_models_on_start=False)
    try:
        win._open_book_page(book_id)
        captured: list[tuple[str, int, int, object]] = []
        win.book_page.bookmark_play_variant_requested.connect(
            lambda bid, ci, pm, tid: captured.append((bid, ci, pm, tid))
        )

        # Clicking bookmark via BookPage helper emits exact translation_id
        with patch.object(win.player, "load_book") as mock_load:
            win.book_page._emit_play_bookmark(0, 1200, es_id)
            mock_load.assert_called_once_with(
                book_id,
                chapter_idx=0,
                position_ms=1200,
                autoplay=True,
                translation_id=es_id,
            )

        with patch.object(win.player, "load_book") as mock_load:
            win.book_page._emit_play_bookmark(0, 500, None)
            mock_load.assert_called_once_with(
                book_id,
                chapter_idx=0,
                position_ms=500,
                autoplay=True,
                translation_id=None,
            )

        # Verify actual Play buttons inside rendered BookPage bookmarks emit right translation_id
        win.book_page._render_bookmarks()
        play_buttons = [
            btn
            for btn in win.book_page.bm_host.findChildren(
                __import__("PySide6.QtWidgets").QtWidgets.QPushButton, "IconButton"
            )
            if btn.toolTip() == "Play from bookmark"
        ]
        assert len(play_buttons) == 2
        captured.clear()
        for btn in play_buttons:
            btn.click()
        assert {tid for _b, _c, _p, tid in captured} == {es_id, None}
    finally:
        win.close()


def test_translation_playback_position_persists_resumes_and_isolates_original(
    tmp_path: Path,
) -> None:
    from app.core.player_controller import PlayerController
    from app.ui import strings

    _app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Resume Lang Book",
        "Author",
        6,
        [
            ChapterInput("Chapter 1", "One two.", 2),
            ChapterInput("Chapter 2", "Three four.", 2),
        ],
        language="en_us",
    )
    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    hi_id = store.create_or_get_translation(book_id, "en_us", "hi")

    # Save ready audio ONLY for Spanish & Hindi (original has NO audio yet!)
    for tid, lang in ((es_id, "es"), (hi_id, "hi")):
        for idx, t_ch in enumerate(store.get_translation_chapters(tid, include_text=False)):
            store.save_chapter_translation_text(
                tid, int(t_ch["id"]), f"Ch {idx + 1}", "Text.", 1
            )
            acc = ChapterAudioAccumulator()
            acc.add_segment(
                TextSegment(0, "Text.", 0, 5, "sentence"),
                np.zeros(SAMPLE_RATE * 4, dtype=np.float32),
                "zonos_savannah",
                is_last=True,
            )
            p, dur, tim = acc.write_atomic(
                store.translation_chapter_audio_path(book_id, lang, idx)
            )
            store.save_translation_chapter_audio(
                book_id, tid, int(t_ch["id"]), lang, p, dur, tim
            )

    # Save original reading/audio position separately
    store.save_playback_position(book_id, 0, 333, touch_last_played=False)

    # Play & save Spanish at Chapter 1, 1500 ms and Hindi at Chapter 0, 800 ms
    player = PlayerController(store)
    assert player.load_book(
        book_id, chapter_idx=1, position_ms=1500, autoplay=False, translation_id=es_id
    )
    player.save_position_now()
    assert player.load_book(
        book_id, chapter_idx=0, position_ms=800, autoplay=False, translation_id=hi_id
    )
    player.save_position_now()

    # Original untouched, Spanish & Hindi positions isolated
    orig_book = store.get_book(book_id)
    assert orig_book is not None and int(orig_book["position_ms"]) == 333
    assert store.get_translation_playback_position(book_id, es_id) == (1, 1500)
    assert store.get_translation_playback_position(book_id, hi_id) == (0, 800)

    # Book with ONLY translated audio is returned as last played with exact variant (Hindi)
    assert store.get_last_played_book_id() == book_id
    assert store.get_last_played_variant(book_id) == hi_id

    # Re-loading Spanish without explicit chapter/pos resumes at Chapter 1, 1500 ms
    assert player.load_book(book_id, autoplay=False, translation_id=es_id)
    assert player.current_chapter_idx == 1
    assert player.position_ms() == 1500
    player.clear_book()

    # BookPage shows Resume button on saved Spanish translation
    win = MainWindow(store, verify_models_on_start=False)
    try:
        win._open_book_page(book_id)
        win.book_page.select_translation(es_id)
        assert win.book_page.play_btn.text() == strings.ACTION_RESUME
        assert not win.book_page.progress_box.isHidden()
    finally:
        win.close()


def test_crash_resume_detects_and_resumes_incomplete_translation(tmp_path: Path) -> None:
    _app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Crash Trans Book",
        "Author",
        4,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
        language="en_us",
    )
    es_id = store.create_or_get_translation(
        book_id, "en_us", "es", voice="zonos_wyatt", speed=1.1
    )
    t_ch = store.get_translation_chapters(es_id, include_text=False)[0]
    store.save_chapter_translation_text(
        es_id, int(t_ch["id"]), "Capítulo 1", "Hola mundo.", 2
    )
    store.prepare_translation_generation(es_id, voice="zonos_wyatt", speed=1.1)

    incomplete = store.list_incomplete_translations()
    assert len(incomplete) == 1
    assert int(incomplete[0]["id"]) == es_id
    assert str(incomplete[0]["audio_status"]) == "generating"

    win = MainWindow(store, verify_models_on_start=False)
    try:
        with patch.object(
            win.generator, "start_translation_audio", return_value=True
        ) as mock_resume:
            win._on_models_verified(True, "")
            mock_resume.assert_called_once()
            args, kwargs = mock_resume.call_args
            assert args == (book_id, es_id)
            assert kwargs["regenerate"] is False
            assert kwargs["voice"] == "zonos_wyatt"
            assert kwargs["speed"] == 1.1
    finally:
        win.close()


def test_chapter_done_does_not_hijack_selected_language_and_delete_cleans_settings(
    tmp_path: Path,
) -> None:
    from app.core.translation_job import TranslationEvent

    _app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Multi Lang Book",
        "Author",
        4,
        [ChapterInput("Chapter 1", "Hello.", 1), ChapterInput("Chapter 2", "Bye.", 1)],
        language="en_us",
    )
    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    hi_id = store.create_or_get_translation(book_id, "en_us", "hi")
    store.save_reading_progress(book_id, 1, 55, translation_id=hi_id)
    store.save_translation_playback_position(
        book_id, hi_id, 1, 2400, touch_last_played=True
    )
    assert store.get_setting(f"reading_pos:{book_id}:{hi_id}") == "1,55"
    assert store.get_setting(f"audio_pos:{book_id}:{hi_id}") == "1,2400"
    assert store.get_setting(f"last_played_variant:{book_id}") == str(hi_id)

    win = MainWindow(store, verify_models_on_start=False)
    try:
        win._open_book_page(book_id)
        win.book_page.select_translation(es_id)
        assert win.book_page.selected_translation_id() == es_id

        # Hindi finishes chapter 0 in the background -> must NOT switch user away from Spanish!
        win.book_page.update_translation_event(
            TranslationEvent(
                kind="chapter_done",
                book_id=book_id,
                translation_id=hi_id,
                target_language="hi",
                chapter_idx=0,
                chapter_pct=100,
                total_chapters=2,
                done_chapters=1,
                eta_seconds=30,
            )
        )
        assert win.book_page.selected_translation_id() == es_id

        # Deleting Hindi cleans up its orphaned reading_pos, audio_pos, and last_played_variant keys
        store.delete_book_translation(hi_id)
        assert store.get_setting(f"reading_pos:{book_id}:{hi_id}") == ""
        assert store.get_setting(f"audio_pos:{book_id}:{hi_id}") == ""
        assert store.get_setting(f"last_played_variant:{book_id}") == ""
    finally:
        win.close()


def test_multilingual_ux_regenerate_player_label_and_cover_click(tmp_path: Path) -> None:
    _app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "UX Multi Book",
        "Author",
        4,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
        language="en_us",
    )
    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    t_ch = store.get_translation_chapters(es_id, include_text=False)[0]
    store.save_chapter_translation_text(
        es_id, int(t_ch["id"]), "Capítulo 1", "Hola mundo.", 2
    )
    acc = ChapterAudioAccumulator()
    acc.add_segment(
        TextSegment(0, "Hola mundo.", 0, 11, "sentence"),
        np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )
    es_path, es_dur, es_tim = acc.write_atomic(
        store.translation_chapter_audio_path(book_id, "es", 0)
    )
    store.save_translation_chapter_audio(
        book_id, es_id, int(t_ch["id"]), "es", es_path, es_dur, es_tim
    )

    win = MainWindow(store, verify_models_on_start=False)
    try:
        # 1. BookPage overflow menu offers "Regenerate Spanish audio" when ready
        win._open_book_page(book_id)
        win.book_page.select_translation(es_id)
        menu = win.book_page._build_overflow_menu()
        labels = [act.text() for act in menu.actions()]
        assert "Regenerate Spanish audio" in labels

        # 2. PlayerBar displays active language in chapter subtitle & tooltip
        assert win.player.load_book(book_id, autoplay=False, translation_id=es_id)
        assert "Spanish" in win.player_bar.chapter_lbl.toolTip()
        if QApplication.platformName() != "offscreen":
            assert "Spanish" in win.player_bar.chapter_lbl.text()
        assert "Spanish" in win.player_bar.title_lbl.toolTip()

        # 3. Clicking PlayerBar opens BookPage on the active Spanish variant
        win.book_page.select_translation(None)
        win._open_player_book_page(book_id)
        assert win.book_page.selected_translation_id() == es_id
    finally:
        win.close()
