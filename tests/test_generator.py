"""Real ZONOS3-Mini end-to-end generation and forced-crash resume tests."""

from __future__ import annotations

import time
from pathlib import Path

from app.core.generator import GenerationJob
from app.core.storage import BookStorage, ChapterInput


def test_real_zonos3_generation_and_crash_resume(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Crash Resume Tale",
        author="Test Author",
        page_count=4,
        chapters=[
            ChapterInput(
                title="Chapter 1",
                text="Chapter 1\n\nMorning light crossed the quiet hills.",
                word_count=8,
            ),
            ChapterInput(
                title="Chapter 2",
                text=(
                    "Chapter 2\n\n"
                    "The small wooden boat glided smoothly past the stone pier. "
                    "Lanterns shimmered along the distant shore while gulls circled overhead. "
                    "Everyone aboard listened to the steady rhythm of the oars."
                ),
                word_count=31,
            ),
        ],
        voice="zonos_savannah",
        speed=1.05,
    )

    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.05, regenerate=False)
    job1 = GenerationJob(store, book_id)
    job1.start()

    # Wait until Chapter 1 finishes, then force-kill mid-Chapter 2
    ch1_done = False
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        for ev in job1.poll_events():
            if ev.kind == "chapter_done" and ev.chapter_idx == 0:
                ch1_done = True
                break
        if ch1_done:
            break
        time.sleep(0.1)

    assert ch1_done, "Chapter 1 did not finish in time"
    # Give worker a moment to enter Chapter 2 then force-kill it
    time.sleep(0.3)
    job1.kill_for_test()

    # Verify Chapter 1 audio is saved & ready, and book is still incomplete
    ch1_row = store.get_chapters(book_id)[0]
    assert ch1_row["status"] == "ready"
    ch1_file = Path(ch1_row["audio_path"])
    assert ch1_file.is_file()
    ch1_mtime = ch1_file.stat().st_mtime_ns
    assert book_id in store.list_incomplete_generating_books()

    # Resume generation; Chapter 1 must NOT be regenerated
    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.05, regenerate=False)
    job2 = GenerationJob(store, book_id)
    job2.start()

    book_done = False
    resumed_events = []
    deadline2 = time.monotonic() + 60.0
    while time.monotonic() < deadline2:
        for ev in job2.poll_events():
            resumed_events.append(ev)
            if ev.kind == "book_done":
                book_done = True
                break
        if book_done:
            break
        time.sleep(0.1)
    job2.join(timeout=5)

    assert book_done, f"Resumed job did not complete; events={resumed_events}"
    # Chapter 0 should never have emitted chapter_started on resume
    started_indices = [e.chapter_idx for e in resumed_events if e.kind == "chapter_started"]
    assert 0 not in started_indices
    assert 1 in started_indices

    # Chapter 1 file untouched; Chapter 2 file exists and book is ready
    assert ch1_file.stat().st_mtime_ns == ch1_mtime
    book = store.get_book(book_id)
    assert book is not None and book["status"] == "ready"
    chapters = store.get_chapters(book_id)
    assert all(c["status"] == "ready" and Path(c["audio_path"]).is_file() for c in chapters)


def test_cancel_and_regenerate_flow(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Cancel Flow",
        author="Tester",
        page_count=2,
        chapters=[
            ChapterInput(
                "Ch 1",
                "First sentence is here. Second sentence follows. Third sentence ends it.",
                11,
            ),
            ChapterInput(
                "Ch 2",
                "Fourth sentence starts chapter two. Fifth sentence continues cleanly.",
                10,
            ),
        ],
    )
    store.prepare_generation(book_id, voice="zonos_wyatt", speed=1.0, regenerate=False)
    job = GenerationJob(store, book_id)
    job.start()
    time.sleep(1.5)
    job.cancel()
    job.join(timeout=15)

    book = store.get_book(book_id)
    assert book is not None
    assert book["status"] in ("needs_audio", "ready")

    # Regenerate replaces everything cleanly
    store.prepare_generation(book_id, voice="zonos_wyatt", speed=1.0, regenerate=True)
    job2 = GenerationJob(store, book_id)
    job2.start()
    done = False
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        if any(e.kind == "book_done" for e in job2.poll_events()):
            done = True
            break
        time.sleep(0.1)
    job2.join(timeout=5)
    assert done
    assert store.get_book(book_id)["status"] == "ready"  # type: ignore[index]
