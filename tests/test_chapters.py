"""Tests for chapter detection strategies and Step 2 chapter editing."""

from __future__ import annotations

from app.core.chapters import (
    EditableChapter,
    count_words,
    delete_chapter,
    detect_chapters,
    estimate_listening_seconds,
    merge_with_next,
    rename_chapter,
)
from app.core.pdf_import import OutlineItem


def test_outline_ignores_front_matter_noise() -> None:
    pages = [
        "Copyright\n\nAll rights reserved. ISBN 12345.",
        "Table of Contents\n\nChapter 1 ........ 3\nChapter 2 ........ 10\nChapter 3 ........ 20",
        "Chapter 1\n\nThe journey began at sunrise across the hills.",
        "Chapter 2\n\nNight arrived over the quiet harbor.",
    ]
    outline = [
        OutlineItem("Copyright", 0),
        OutlineItem("Table of Contents", 1),
        OutlineItem("Chapter 1", 2),
        OutlineItem("Chapter 2", 3),
    ]
    chapters = detect_chapters(pages, outline)
    assert [c.title for c in chapters] == ["Chapter 1", "Chapter 2"]


def test_heading_regex_and_all_caps_detection() -> None:
    pages = [
        "PROLOGUE\n\nLong ago there stood a stone tower above the bay.",
        "Part II: The Crossing\n\nWaves rolled gently beneath the hull.",
        "3. Return Home\n\nEvery lantern in the village glowed.",
    ]
    chapters = detect_chapters(pages)
    assert len(chapters) == 3
    assert chapters[0].title == "PROLOGUE"
    assert chapters[1].title == "Part II: The Crossing"
    assert chapters[2].title == "3. Return Home"


def test_chapter_editing_operations() -> None:
    chapters = [
        EditableChapter("Ch 1", "First words here.", 3),
        EditableChapter("Ch 2", "Second words here.", 3),
        EditableChapter("Ch 3", "Third words here.", 3),
    ]
    renamed = rename_chapter(chapters, 0, "The Beginning")
    assert renamed[0].title == "The Beginning"

    merged = merge_with_next(renamed, 0)
    assert len(merged) == 2
    assert merged[0].title == "The Beginning"
    assert "Second words here." in merged[0].text
    assert merged[0].word_count == count_words(merged[0].text)

    deleted = delete_chapter(merged, 1)
    assert len(deleted) == 1
    # Cannot delete final remaining chapter
    still_one = delete_chapter(deleted, 0)
    assert len(still_one) == 1
    assert estimate_listening_seconds(150, speed=1.0) == 60
