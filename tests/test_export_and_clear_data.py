"""Tests for MP3 generation, chapter export sanitization, and Clear All Data."""

from __future__ import annotations

import time
from pathlib import Path

from app.core.generator import GenerationJob
from app.core.storage import BookStorage, ChapterInput


def test_generation_export_and_clear_data(tmp_path: Path) -> None:
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        title="Stormy Sea",
        author="Sailor",
        page_count=2,
        chapters=[
            ChapterInput(
                "Ch 1: Gale / Harbor?",
                "Stormy waves crashed over the ship beside the harbor shore while the tide rose.",
                13,
            )
        ],
        voice="zonos_savannah",
        speed=1.0,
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

    # Export chapters with safe sanitized filename
    export_dir = tmp_path / "exported"
    exported = store.export_chapters(book_id, export_dir)
    assert len(exported) == 1
    assert exported[0].parent == export_dir.resolve()
    assert exported[0].name.startswith("01 - Ch 1 Gale Harbor")
    assert exported[0].is_file()

    # Clear all data deletes books and files
    store.add_bookmark(book_id, 0, 500, "Note")
    store.clear_all_data()
    assert store.list_books() == []
    assert store.list_bookmarks(book_id) == []
    assert store.library_disk_usage_bytes() == 0
