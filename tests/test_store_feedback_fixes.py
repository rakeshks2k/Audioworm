"""Regression tests for logo framing, Generate button visibility, and reader widths."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from PySide6.QtWidgets import QApplication

from app.core.storage import BookStorage, ChapterInput
from app.core.translation_job import TranslationEvent
from app.ui.main_window import MainWindow
from app.ui.reader_view import (
    READER_WIDTH_OPTIONS,
    _compute_reader_column_width,
)
from app.ui.voice_preview import GenerationCoordinator


def _get_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _menu_texts(menu) -> list[str]:
    return [act.text() for act in menu.actions() if act.text()]


def test_app_logo_is_full_bleed_without_dark_border() -> None:
    logo_path = Path("assets/logo.png")
    assert logo_path.is_file()
    with Image.open(logo_path) as im:
        rgba = im.convert("RGBA")
        assert rgba.width == rgba.height >= 512
        # Every corner pixel must be fully opaque and not the old #121413 border
        for x, y in (
            (0, 0),
            (rgba.width - 1, 0),
            (0, rgba.height - 1),
            (rgba.width - 1, rgba.height - 1),
        ):
            r, g, b, a = rgba.getpixel((x, y))
            assert a == 255
            assert not (r <= 25 and g <= 25 and b <= 25)


def test_generate_button_hidden_during_translation_queue_and_audio_gen(
    tmp_path: Path,
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_a = store.create_book(
        "Book A",
        "Author A",
        4,
        [
            ChapterInput("Chapter 1", "Hello world one.", 3),
            ChapterInput("Chapter 2", "Hello world two.", 3),
        ],
    )
    book_b = store.create_book(
        "Book B",
        "Author B",
        2,
        [ChapterInput("Chapter 1", "Another book.", 2)],
    )
    es_tid = store.create_or_get_translation(book_a, "en_us", "es")
    es_chs = store.get_translation_chapters(es_tid, include_text=False)
    for ch in es_chs:
        store.save_chapter_translation_text(es_tid, int(ch["id"]), "Cap", "Hola mundo.", 2)
    store.set_translation_text_status(es_tid, "ready")

    win = MainWindow(store, verify_models_on_start=False)
    try:
        bp = win.book_page

        # 1. Idle book with no audio shows Generate audio (hero + overflow)
        bp.load_book(book_a, is_generating=False, is_translating=False, is_audio_queued=False)
        assert not bp.gen_btn.isHidden()
        assert "Generate audio" in _menu_texts(bp._build_overflow_menu())

        # 2. Translating without queued audio hides hero button and overflow action
        bp.load_book(book_a, is_generating=False, is_translating=True, is_audio_queued=False)
        assert bp.gen_btn.isHidden()
        assert "Generate audio" not in _menu_texts(bp._build_overflow_menu())

        # 3. Translation finished, audio queued (transition gap) stays hidden (zero flicker)
        bp.load_book(book_a, is_generating=False, is_translating=False, is_audio_queued=True)
        assert bp.gen_btn.isHidden()
        assert "Generate audio" not in _menu_texts(bp._build_overflow_menu())

        # 4. Direct live translation_done while audio is queued keeps it hidden
        bp.update_translation_event(
            TranslationEvent(
                kind="translation_done",
                book_id=book_a,
                translation_id=es_tid,
                target_language="es",
                total_chapters=2,
                done_chapters=2,
            )
        )
        assert bp.gen_btn.isHidden()

        # 5. Active audio generation keeps hero button & overflow hidden
        bp.load_book(book_a, is_generating=True, is_translating=False, is_audio_queued=False)
        assert bp.gen_btn.isHidden()
        assert "Generate audio" not in _menu_texts(bp._build_overflow_menu())

        # 6. Translation variant also hides Generate audio when book job is active
        bp.select_translation(es_tid)
        assert bp.gen_btn.isHidden()
        assert "Generate audio" not in _menu_texts(bp._build_overflow_menu())

        # 7. After jobs finish/cancel on a ready translation with no audio, button returns
        bp.load_book(book_a, is_generating=False, is_translating=False, is_audio_queued=False)
        assert not bp.gen_btn.isHidden()
        assert "Generate audio" in _menu_texts(bp._build_overflow_menu())

        # 8. Unrelated idle book B still shows Generate audio
        bp.load_book(book_b, is_generating=False, is_translating=False, is_audio_queued=False)
        assert not bp.gen_btn.isHidden()

        # 9. Reading Mode hides gen_audio_btn on ready translation while job is active/queued
        rv = win.reader_view
        rv.open_book(book_a, translation_id=es_tid, from_book_page=False)
        assert not rv.gen_audio_btn.isHidden()
        rv.set_book_job_active(book_a, True)
        assert rv.gen_audio_btn.isHidden()
        rv.set_book_job_active(book_a, False)
        assert not rv.gen_audio_btn.isHidden()
    finally:
        win.close()


def test_coordinator_handoff_starts_audio_before_emitting_idle_state(
    tmp_path: Path, monkeypatch
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Handoff Book",
        "Author",
        1,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
    )
    tid = store.create_or_get_translation(book_id, "en_us", "es")

    coord = GenerationCoordinator(store)
    observed: list[tuple[bool, bool, bool]] = []
    started_audio: list[tuple[str, int]] = []

    class _FakeDoneTransJob:
        def poll_events(self):
            return [
                TranslationEvent(
                    kind="translation_done",
                    book_id=book_id,
                    translation_id=tid,
                    target_language="es",
                    total_chapters=1,
                    done_chapters=1,
                )
            ]

        def is_running(self) -> bool:
            return False

        def join(self, timeout: float | None = None) -> None:
            del timeout

        def close(self) -> None:
            pass

    def _fake_start_translation_audio(bid: str, target_tid: int, **kwargs):
        del kwargs
        started_audio.append((bid, target_tid))
        coord._active_book_id = bid
        coord._job = SimpleNamespace(is_running=lambda: True, poll_events=lambda: [])  # type: ignore[assignment]
        return True

    monkeypatch.setattr(coord, "start_translation_audio", _fake_start_translation_audio)
    coord._trans_job = _FakeDoneTransJob()  # type: ignore[assignment]
    coord._active_trans_book_id = book_id
    coord._active_trans_id = tid
    coord._pending_audio_after_trans = {
        "book_id": book_id,
        "translation_id": tid,
        "regenerate": False,
        "voice": "zonos_savannah",
        "speed": 1.0,
        "device_mode": "auto",
        "accent": "auto",
        "accent_strength": 1.0,
        "emotion": "neutral",
        "emotion_strength": 1.0,
        "pitch": 0.0,
        "expressiveness": 0.0,
    }
    coord.translation_state_changed.connect(
        lambda bid: observed.append(
            (coord.is_translating(bid), coord.has_queued_audio(bid), coord.is_generating(bid))
        )
    )

    coord._poll()
    assert started_audio == [(book_id, tid)]
    assert observed == [(False, False, True)]
    assert coord.has_queued_audio(book_id) is False


def test_reader_width_presets_scale_responsively() -> None:
    narrow, medium, wide = (w for _, w in READER_WIDTH_OPTIONS)

    # Windowed 1000 px (~768 px available)
    n_sm = _compute_reader_column_width(768, narrow)
    m_sm = _compute_reader_column_width(768, medium)
    w_sm = _compute_reader_column_width(768, wide)
    assert n_sm < m_sm <= w_sm <= 768 - 48

    # Desktop/fullscreen widths: strictly increasing and Wide uses space generously
    for avail in (1268, 1428, 1908, 2548):
        n = _compute_reader_column_width(avail, narrow)
        m = _compute_reader_column_width(avail, medium)
        w = _compute_reader_column_width(avail, wide)
        assert n < m < w <= avail - 48

    # 1080p fullscreen uses >= 83% of available width on Wide (was 820 px / 43%)
    w_1080p = _compute_reader_column_width(1908, wide)
    assert w_1080p == 1600
    assert w_1080p / 1908 >= 0.83
