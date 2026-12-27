"""Regression tests for frozen sentencepiece DLL bundling and cross-language progress UX."""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from app.core.generator import GenerationEvent
from app.core.storage import BookStorage, ChapterInput
from app.core.translation_job import TranslationEvent, _translation_worker
from app.ui.main_window import MainWindow


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_spec_bundles_sentencepiece_libs_dlls_verbatim() -> None:
    spec_text = (Path(__file__).resolve().parents[1] / "audioworm.spec").read_text(
        encoding="utf-8"
    )
    assert "sentencepiece.libs" in spec_text
    assert 'datas.append((str(_dll), "sentencepiece.libs"))' in spec_text

    # Confirm the source venv ships msvcp140-*.dll alongside vcomp140-*.dll
    import sentencepiece

    sp_libs = Path(sentencepiece.__file__).resolve().parent.parent / "sentencepiece.libs"
    assert sp_libs.is_dir()
    dlls = {p.name.lower() for p in sp_libs.glob("*.dll")}
    assert any(name.startswith("msvcp140") for name in dlls)
    assert any(name.startswith("vcomp140") for name in dlls)


def test_translation_worker_emits_loading_model_before_init(
    tmp_path: Path, monkeypatch
) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Sample Book",
        "Author",
        1,
        [ChapterInput("Chapter One", "Hello world. Second sentence.", 4)],
    )
    tid = store.create_or_get_translation(book_id, "en_us", "es")

    class _FakeQueue:
        def __init__(self) -> None:
            self.items: list[dict] = []

        def put(self, item: dict) -> None:
            self.items.append(item)

    class _FakeTranslator:
        resolved_device = "cpu"
        device_reason = "mock"

        def __init__(self, **_kwargs) -> None:
            # Verify loading_model was already emitted BEFORE NllbTranslator finishes init
            assert any(e.get("kind") == "loading_model" for e in q.items)

        def translate_title(self, title: str, *_args, **_kwargs) -> str:
            return f"[es] {title}"

        def prepare_chapter(self, text: str, _src: str):
            return SimpleNamespace(work_plan=[1.0])

        def translate_text(self, text: str, *_args, batch_cb=None, **_kwargs) -> str:
            if batch_cb is not None:
                batch_cb(
                    SimpleNamespace(
                        work_units=1.0,
                        elapsed_sec=0.05,
                        resolved_device="cpu",
                    )
                )
            return "[es] " + text

        def close(self) -> None:
            pass

    q = _FakeQueue()
    pause_ev = threading.Event()
    cancel_ev = threading.Event()
    monkeypatch.setattr("app.core.translation_job.NllbTranslator", _FakeTranslator)
    _translation_worker(
        str(tmp_path),
        book_id,
        tid,
        str(tmp_path),
        q,  # type: ignore[arg-type]
        pause_ev,
        cancel_ev,
    )
    kinds = [e["kind"] for e in q.items]
    assert kinds[0] == "loading_model"
    assert "chapter_started" in kinds
    assert "translation_done" in kinds
    assert isinstance(queue.Queue(), queue.Queue)


def test_progress_panels_persist_across_language_dropdown_switches(
    tmp_path: Path,
) -> None:
    _app()
    store = BookStorage(tmp_path)
    book_a = store.create_book(
        "Book A",
        "Author A",
        2,
        [
            ChapterInput("Chapter 1", "Hello world. Second sentence.", 4),
            ChapterInput("Chapter 2", "Third sentence here.", 3),
        ],
    )
    book_b = store.create_book(
        "Book B",
        "Author B",
        1,
        [ChapterInput("Chapter 1", "Other book text.", 3)],
    )
    tid_es = store.create_or_get_translation(book_a, "en_us", "es")
    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    QApplication.processEvents()
    try:
        bp = win.book_page
        bp.load_book(book_a, is_translating=True, is_paused=False)

        # 1. Loading model shows pulsing indeterminate bar + cross-language hint on Original
        bp.update_translation_event(
            TranslationEvent(
                kind="loading_model",
                book_id=book_a,
                translation_id=tid_es,
                target_language="es",
                total_chapters=2,
                done_chapters=0,
                message="Loading offline translation model...",
            ),
            is_paused=False,
        )
        assert not bp.trans_panel.isHidden()
        assert bp.trans_live_progress.minimum() == 0
        assert bp.trans_live_progress.maximum() == 0
        assert "Loading offline translation model" in bp.trans_status_lbl.text()
        assert not bp.trans_variant_hint_lbl.isHidden()
        assert "Spanish" in bp.trans_variant_hint_lbl.text()
        assert "dropdown" in bp.trans_variant_hint_lbl.text().lower()

        # 2. Active chapter progress switches to determinate bar with % and stays visible
        #    while top duplicate trans_hero_box stays hidden!
        bp.update_translation_event(
            TranslationEvent(
                kind="progress",
                book_id=book_a,
                translation_id=tid_es,
                target_language="es",
                chapter_idx=0,
                chapter_pct=50,
                total_chapters=2,
                done_chapters=0,
                eta_seconds=90,
            ),
            is_paused=False,
        )
        assert bp.trans_live_progress.maximum() == 200
        assert bp.trans_live_progress.value() == 50
        assert "25%" in bp.trans_status_lbl.text()
        assert bp.trans_hero_box.isHidden()
        assert not bp.trans_pause_btn.isHidden()
        assert not bp.trans_cancel_btn.isHidden()

        # 3. Switch dropdown to Spanish -> panel stays visible, hint & duplicate hero bar stay hidden
        es_idx = bp.variant_combo.findData(tid_es)
        assert es_idx >= 0
        bp.variant_combo.setCurrentIndex(es_idx)
        QApplication.processEvents()
        assert not bp.trans_panel.isHidden()
        assert bp.trans_live_progress.value() == 50
        assert bp.trans_hero_box.isHidden()
        assert bp.trans_variant_hint_lbl.isHidden()

        # 4. Switch dropdown back to Original -> panel stays visible, hint reappears
        bp.variant_combo.setCurrentIndex(0)
        QApplication.processEvents()
        assert not bp.trans_panel.isHidden()
        assert bp.trans_live_progress.value() == 50
        assert not bp.trans_variant_hint_lbl.isHidden()
        assert "Spanish" in bp.trans_variant_hint_lbl.text()

        # 5. Pause keeps Resume button synced across dropdown switch
        bp.update_translation_event(
            TranslationEvent(
                kind="progress",
                book_id=book_a,
                translation_id=tid_es,
                target_language="es",
                chapter_idx=0,
                chapter_pct=50,
                total_chapters=2,
                done_chapters=0,
                eta_seconds=90,
            ),
            is_paused=True,
        )
        assert bp.trans_pause_btn.text() == "Resume"
        bp.variant_combo.setCurrentIndex(es_idx)
        QApplication.processEvents()
        assert bp.trans_pause_btn.text() == "Resume"
        assert not bp.trans_panel.isHidden()

        # 6. translation_done keeps user's current selection (switch back to Original first)
        bp.variant_combo.setCurrentIndex(0)
        QApplication.processEvents()
        bp.update_translation_event(
            TranslationEvent(
                kind="translation_done",
                book_id=book_a,
                translation_id=tid_es,
                target_language="es",
                total_chapters=2,
                done_chapters=2,
            )
        )
        assert bp.selected_translation_id() is None
        assert bp.trans_panel.isHidden()
        assert bp.trans_variant_hint_lbl.isHidden()

        # 7. Audio generation for Spanish while viewing Original shows hint & persists
        bp.load_book(book_a, is_generating=True, is_paused=False)
        bp.update_generation_event(
            GenerationEvent(
                kind="progress",
                book_id=book_a,
                chapter_idx=0,
                chapter_pct=40,
                total_chapters=2,
                ready_chapters=0,
                translation_id=tid_es,
                target_language="es",
            )
        )
        assert not bp.gen_panel.isHidden()
        assert not bp.gen_variant_hint_lbl.isHidden()
        assert "Spanish" in bp.gen_variant_hint_lbl.text()
        assert "dropdown" in bp.gen_variant_hint_lbl.text().lower()
        bp.variant_combo.setCurrentIndex(es_idx)
        QApplication.processEvents()
        assert not bp.gen_panel.isHidden()
        assert bp.gen_variant_hint_lbl.isHidden()

        # 8. Switching to a completely different book clears & hides both panels
        bp.load_book(book_b, is_generating=False, is_translating=False)
        assert bp.gen_panel.isHidden()
        assert bp.trans_panel.isHidden()
        assert bp.gen_variant_hint_lbl.isHidden()
        assert bp.trans_variant_hint_lbl.isHidden()
    finally:
        win.close()


def test_cancel_shows_immediate_feedback_and_watchdog_terminates_hung_worker(
    tmp_path: Path,
) -> None:
    app = _app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        "Cancel Test",
        "Author",
        1,
        [ChapterInput("Chapter 1", "Hello world.", 2)],
    )
    tid = store.create_or_get_translation(book_id, "en_us", "es")
    store.set_translation_text_status(tid, "translating")

    class _HungTransJob:
        def __init__(self) -> None:
            self.alive = True
            self.cancel_called = False
            self.terminated = False
            self.closed = False

        def is_running(self) -> bool:
            return self.alive

        @property
        def is_paused(self) -> bool:
            return False

        def cancel(self) -> None:
            self.cancel_called = True

        def terminate_if_alive(self) -> bool:
            self.terminated = True
            self.alive = False
            return True

        def close(self) -> None:
            self.closed = True

    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    try:
        fake = _HungTransJob()
        win.generator._trans_job = fake  # type: ignore[assignment]
        win.generator._active_trans_book_id = book_id
        win.generator._active_trans_id = tid
        win._open_book_page(book_id)
        QApplication.processEvents()

        emitted: list[str] = []
        win.generator.translation_event_received.connect(lambda ev: emitted.append(ev.kind))

        win.generator.cancel()
        QApplication.processEvents()

        assert fake.cancel_called is True
        assert win.generator.is_cancelling_translation(book_id) is True
        assert "Cancelling" in win.book_page.trans_status_lbl.text()
        assert not win.book_page.trans_pause_btn.isEnabled()
        assert not win.book_page.trans_cancel_btn.isEnabled()

        # Simulate watchdog timeout firing
        win.generator._on_cancel_watchdog_timeout()
        QApplication.processEvents()

        assert fake.terminated is True
        assert fake.closed is True
        assert "cancelled" in emitted
        assert not win.generator.is_translating(book_id)
        assert win.book_page.trans_panel.isHidden()
        assert win.book_page.trans_hero_box.isHidden()
        assert store.get_translation(tid)["text_status"] == "waiting"  # type: ignore[index]

        # Even when explicitly selecting the cancelled 0/1 translation, no dead 0% top bar shows
        win.book_page.select_translation(tid)
        QApplication.processEvents()
        assert win.book_page.trans_hero_box.isHidden()
    finally:
        win.close()
        app.processEvents()


def test_translate_dialog_step2_has_no_large_vertical_gap(tmp_path: Path) -> None:
    from app.ui.theme import build_stylesheet, resolve_tokens
    from app.ui.translate_dialog import TranslateDialog

    app = _app()
    tokens = resolve_tokens("dark")
    app.setStyleSheet(build_stylesheet(tokens))
    store = BookStorage(tmp_path)
    td = TranslateDialog(
        store,
        tokens,
        "Gap Check",
        source_language="en_us",
        default_target_language="or",
        default_generate_audio=True,
    )
    td._set_step(1)
    td.show()
    app.processEvents()
    try:
        vh = td.voice_scroll.widget()
        gap = td.voice_scroll.viewport().height() - vh.sizeHint().height()
        assert gap <= 8, f"Unexpected vertical gap in TranslateDialog Screen 2: {gap}px"
    finally:
        td.close()
