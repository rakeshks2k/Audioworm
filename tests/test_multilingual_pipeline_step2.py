"""Tests for Step 2: multilingual TTS normalization, segmentation, PDF cleanup, and chapters."""

from __future__ import annotations

from app.core.chapters import count_words, detect_chapters, join_pages
from app.core.languages import ZONOS3_LANGUAGES
from app.core.pdf_import import clean_pages
from app.core.pronunciation import normalize_text_for_tts
from app.core.segmenter import (
    UNSPACED_MAX_SEGMENT_CHARS,
    segment_chapter_text,
)


def test_normalize_text_preserves_multilingual_punctuation() -> None:
    assert normalize_text_for_tts("नमस्ते दुनिया।") == "नमस्ते दुनिया।"
    assert normalize_text_for_tts("श्लोक समाप्त॥") == "श्लोक समाप्त॥"
    assert normalize_text_for_tts("你好，世界。") == "你好，世界。"
    assert normalize_text_for_tts("مرحبا، كيف حالك؟") == "مرحبا، كيف حالك؟"
    assert normalize_text_for_tts("ہیلو دنیا۔") == "ہیلو دنیا۔"
    assert normalize_text_for_tts("नमस्ते, दुनिया,") == "नमस्ते, दुनिया."
    assert normalize_text_for_tts("नमस्ते दुनिया") == "नमस्ते दुनिया."


def test_segment_chapter_text_for_all_44_languages() -> None:
    for opt in ZONOS3_LANGUAGES:
        segs = segment_chapter_text(opt.sample_text, language=opt.code)
        assert len(segs) >= 1, f"Failed to segment sample for {opt.code}"
        for seg in segs:
            sliced = " ".join(opt.sample_text[seg.char_start : seg.char_end].split())
            assert sliced == seg.text


def test_segment_hindi_tamil_arabic_and_unspaced_cjk() -> None:
    hindi = (
        "अध्याय 1\n\n"
        "यह पहला वाक्य है। क्या यह दूसरा वाक्य है? "
        "तीसरा वाक्य भी काफी स्पष्ट और सुंदर है।"
    )
    hi_segs = segment_chapter_text(hindi, language="hi")
    assert hi_segs[0].break_after == "heading"
    assert any("यह पहला वाक्य है।" in s.text for s in hi_segs)
    for seg in hi_segs:
        assert " ".join(hindi[seg.char_start : seg.char_end].split()) == seg.text

    tamil = "வணக்கம்। இது முதல் வாக்கியம்। இது இரண்டாவது வாக்கியம்?"
    ta_segs = segment_chapter_text(tamil, language="ta")
    assert len(ta_segs) >= 1
    for seg in ta_segs:
        assert " ".join(tamil[seg.char_start : seg.char_end].split()) == seg.text

    arabic = "مرحبا بالعالم. كيف حالك اليوم؟ أتمنى لك يوماً سعيداً!"
    ar_segs = segment_chapter_text(arabic, language="ar")
    assert len(ar_segs) >= 1
    for seg in ar_segs:
        assert " ".join(arabic[seg.char_start : seg.char_end].split()) == seg.text

    long_mandarin = "，".join(["今天天气非常好我们一起去公园散步吧"] * 12) + "。"
    zh_segs = segment_chapter_text(long_mandarin, language="cmn")
    assert len(zh_segs) >= 2
    for seg in zh_segs:
        assert len(seg.text) <= UNSPACED_MAX_SEGMENT_CHARS
        assert " ".join(long_mandarin[seg.char_start : seg.char_end].split()) == seg.text


def test_multilingual_pdf_reflow_word_count_and_chapters() -> None:
    # Hindi PDF pages with caseless wrapped lines & repeated running header
    pages_raw = [
        "हिंदी पुस्तक\nअध्याय 1\nयह कहानी एक छोटे से गाँव से\nशुरू होती है।\n1",
        "हिंदी पुस्तक\nअध्याय 2\nअगली सुबह सूरज निकला और\nसब लोग खुश थे।\n2",
        "हिंदी पुस्तक\nअध्याय 3\nशाम को सब अपने घर लौट आए।\n3",
    ]
    cleaned = clean_pages(pages_raw)
    assert all("हिंदी पुस्तक" not in p for p in cleaned)
    assert "यह कहानी एक छोटे से गाँव से शुरू होती है।" in cleaned[0]
    chapters = detect_chapters(cleaned)
    assert len(chapters) == 3
    assert chapters[0].title == "अध्याय 1"
    assert chapters[1].title == "अध्याय 2"

    # Unspaced CJK word count & page joining
    zh_text = "今天天气真好我们一起去散步。"
    assert count_words(zh_text) >= 6
    assert join_pages(["今天天气真", "好我们一起去。"]) == "今天天气真好我们一起去。"
    assert join_pages(["यह एक लंबा", "वाक्य है।"]) == "यह एक लंबा वाक्य है।"
