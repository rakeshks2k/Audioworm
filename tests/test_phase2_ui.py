"""Phase 2 UI tests: voice preview <5s latency and background generation UI flow."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from app.core.storage import BookStorage, ChapterInput, extract_preview_excerpt
from app.core.tts_engine import ENGINE_ZONOS3
from app.ui.main_window import MainWindow
from app.ui.theme import resolve_tokens
from app.ui.voice_preview import VoiceSelectorWidget, split_preview_chunks


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_voice_preview_starts_within_5_seconds(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")

    book_text = (
        "Chapter 1\n\n"
        "Morning sunlight spilled across the quiet harbor as the ferry pulled away from the wooden pier. "
        "Seagulls circled above the breakwater while passengers buttoned their coats against the crisp autumn breeze."
    )
    sample_text = extract_preview_excerpt([book_text])
    chunks = split_preview_chunks(sample_text)
    assert len(chunks) >= 2
    assert "harbor" in sample_text
    assert "mind-killer" not in sample_text.lower()

    widget = VoiceSelectorWidget(
        tokens,
        default_engine=ENGINE_ZONOS3,
        default_voice="zonos_savannah",
        storage=store,
    )
    widget.set_preview_text(sample_text)
    assert widget._preview_text == sample_text
    assert "Sample:" in widget.preview_status.text()
    widget.warmup()
    # Wait briefly for Step-2 background warmup to finish as in normal user flow
    deadline = time.monotonic() + 10.0
    while widget._preview_thread.isRunning() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.05)

    first_chunk_time: list[float] = []
    emitted_paths: list[Path] = []
    t0 = time.perf_counter()

    def on_chunk(path: str, _req: int) -> None:
        emitted_paths.append(Path(path))
        if not first_chunk_time:
            first_chunk_time.append(time.perf_counter() - t0)

    widget._preview_thread.chunk_ready.connect(on_chunk)
    widget._toggle_preview()

    loop = QEventLoop()
    widget._preview_thread.finished_all.connect(loop.quit)
    QTimer.singleShot(20000, loop.quit)
    loop.exec()

    assert first_chunk_time, "Preview never produced an audio chunk"
    print(f"[TIMING] warm_preview_first_chunk={first_chunk_time[0]:.2f}s")
    assert first_chunk_time[0] < 5.0
    assert emitted_paths and all(p.is_file() for p in emitted_paths)

    # No persistent preview_cache directory should be stored on disk
    assert not (tmp_path / "preview_cache").exists()

    widget.stop_preview()
    widget.cleanup()


def test_mainwindow_background_generation_and_startup_resume(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="UI Gen Test",
        author="Tester",
        page_count=2,
        chapters=[
            ChapterInput("Chapter 1", "Chapter 1\n\nMorning sun rose.", 5),
            ChapterInput("Chapter 2", "Chapter 2\n\nEvening stars shone.", 5),
        ],
        voice="zonos_imogen",
        speed=1.1,
    )
    # Mark book incomplete to test startup auto-resume
    store.prepare_generation(book_id, voice="zonos_imogen", speed=1.1, regenerate=False)

    win = MainWindow(store, verify_models_on_start=True)
    win._open_book_page(book_id)

    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        QApplication.processEvents()
        book = store.get_book(book_id)
        if book and book["status"] == "ready":
            break
        time.sleep(0.1)

    win.close()
    book = store.get_book(book_id)
    assert book is not None and book["status"] == "ready"
    chapters = store.get_chapters(book_id)
    assert all(c["status"] == "ready" for c in chapters)
