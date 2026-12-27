"""Tests for sentence segmenter: abbreviations, quotes, long splits, and char offsets."""

from __future__ import annotations

from app.core.segmenter import MAX_SEGMENT_CHARS, segment_chapter_text


def test_abbreviations_and_quotes_stay_intact() -> None:
    text = (
        "Chapter 1: Arrival\n\n"
        'Dr. Vance met Mr. No. 4 at the gate. "Are you ready?" she asked quietly. '
        "They walked inside together."
    )
    segs = segment_chapter_text(text)
    assert segs[0].text == "Chapter 1: Arrival"
    assert segs[0].break_after == "heading"
    assert any("Dr. Vance met Mr. No. 4 at the gate." in s.text for s in segs)
    assert any('"Are you ready?"' in s.text for s in segs)
    assert segs[-1].break_after == "paragraph"

    for seg in segs:
        sliced = " ".join(text[seg.char_start : seg.char_end].split())
        assert sliced == seg.text


def test_merges_short_sentences_and_splits_long_sentences() -> None:
    long_sentence = (
        "When the early morning fog lifted across the quiet harbor, "
        + ", ".join(["sailors checked the rigging carefully"] * 12)
        + "."
    )
    text = f"Hi! Look.\n\n{long_sentence}"
    segs = segment_chapter_text(text)

    # Short sentences inside paragraph 1 merged into one segment
    assert segs[0].text == "Hi! Look."
    assert segs[0].break_after == "paragraph"

    # Long sentence split into chunks <= MAX_SEGMENT_CHARS
    long_segs = segs[1:]
    assert len(long_segs) >= 2
    for seg in long_segs:
        assert len(seg.text) <= MAX_SEGMENT_CHARS
        sliced = " ".join(text[seg.char_start : seg.char_end].split())
        assert sliced == seg.text
    assert long_segs[-1].break_after == "paragraph"
