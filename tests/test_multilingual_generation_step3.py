"""Tests for Step 3: storage language persistence, casting guard, and real Hindi generation."""

from __future__ import annotations

import time
from pathlib import Path

from app.core.casting import analyze_book_cast, segment_chapter_with_cast
from app.core.generator import GenerationJob
from app.core.storage import BookStorage, ChapterInput


def test_storage_default_and_book_language_persistence(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    assert store.get_default_language() == "en_us"
    store.set_default_language("hi")
    assert store.get_default_language() == "hi"

    book_id = store.create_book(
        title="हिंदी कहानी",
        author="लेखक",
        page_count=3,
        chapters=[ChapterInput("अध्याय 1", "नमस्ते, यह एक परीक्षण है।", 5)],
    )
    book = store.get_book(book_id)
    assert book is not None
    assert book["language"] == "hi"

    store.update_book_voice_style(book_id, language="fr-fr")
    assert store.get_book(book_id)["language"] == "fr_fr"  # type: ignore[index]

    store.prepare_generation(book_id, voice="zonos_savannah", speed=1.0, language="cmn")
    assert store.get_book(book_id)["language"] == "cmn"  # type: ignore[index]


def test_casting_non_english_falls_back_to_narrator() -> None:
    hindi_text = 'अध्याय 1\n\n"नमस्ते!" राम ने कहा। "आप कैसे हैं?" सीता ने पूछा।'
    analysis = analyze_book_cast([hindi_text], language="hi")
    assert analysis.cast == []
    segs = segment_chapter_with_cast(
        hindi_text,
        narrator_voice="zonos_savannah",
        cast_map={"Ram": "zonos_wyatt"},
        smart_voice=True,
        language="hi",
    )
    assert len(segs) >= 1
    assert all(voice == "zonos_savannah" and spk is None for _seg, voice, spk in segs)


def test_real_zonos3_hindi_book_generation_end_to_end(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    hindi_chapter = "अध्याय 1\n\nनमस्ते। यह एक हिंदी ऑडियोबुक परीक्षण है।"
    book_id = store.create_book(
        title="Hindi Story",
        author="Tester",
        page_count=1,
        chapters=[ChapterInput("अध्याय 1", hindi_chapter, 9)],
        voice="zonos_savannah",
        speed=1.0,
        language="hi",
    )
    store.prepare_generation(
        book_id, voice="zonos_savannah", speed=1.0, regenerate=False, language="hi"
    )
    job = GenerationJob(store, book_id)
    job.start()

    done = False
    events = []
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        for ev in job.poll_events():
            events.append(ev)
            if ev.kind in ("book_done", "error"):
                done = True
                break
        if done:
            break
        time.sleep(0.1)
    job.join(timeout=5)

    assert any(e.kind == "book_done" for e in events), f"Events: {events}"
    book = store.get_book(book_id)
    assert book is not None and book["status"] == "ready"
    ch = store.get_chapters(book_id)[0]
    assert ch["status"] == "ready"
    assert Path(ch["audio_path"]).is_file()
    assert int(ch["duration_ms"]) > 500
    segs = store.get_chapter_segments(int(ch["id"]))
    assert len(segs) >= 1
    assert segs[-1]["end_ms"] > segs[0]["start_ms"]
