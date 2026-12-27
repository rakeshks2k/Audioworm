"""Paragraph and sentence segmentation with exact character offsets for Reading Mode."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

import pysbd

from app.core.languages import DEFAULT_LANGUAGE, get_language_option, normalize_language

MAX_SEGMENT_CHARS = 220
UNSPACED_MAX_SEGMENT_CHARS = 110
MIN_MERGE_CHARS = 40
UNSPACED_MIN_MERGE_CHARS = 18

_PARAGRAPH_RE = re.compile(r"\S[\s\S]*?(?=\n\s*\n|\Z)")
_WS_COLLAPSE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_PUNCT_RE = re.compile(r"(?<=[,;:\u2014])\s+|(?<=[、，；：。！？।॥،؛])")
_UNICODE_SENTENCE_RE = re.compile(
    r'(?:[^।॥。！？؟۔.!?]++|[.!?]++(?!(?:["\'\u201d\u2019\u00bb\u300d\u300f)\]]*)(?:\s|$)))*'
    r'(?:[।॥。！？؟۔]+["\'\u201d\u2019\u00bb\u300d\u300f)\]]*|'
    r'[.!?]++["\'\u201d\u2019\u00bb\u300d\u300f)\]]*(?=\s|$)|$)',
    re.DOTALL,
)


@dataclass(frozen=True)
class TextSegment:
    """Single speakable sentence/clause anchored to chapter_text character offsets."""

    idx: int
    text: str
    char_start: int
    char_end: int
    break_after: str  # 'sentence', 'paragraph', 'heading'


@lru_cache(maxsize=32)
def _get_pysbd_segmenter(pysbd_lang: str) -> pysbd.Segmenter:
    return pysbd.Segmenter(language=pysbd_lang, clean=False)


def effective_max_chars_for_language(
    language: str = DEFAULT_LANGUAGE, max_chars: int = MAX_SEGMENT_CHARS
) -> int:
    """Cap segment size tighter for dense unspaced scripts (CJK/Thai)."""
    opt = get_language_option(language)
    if opt.is_unspaced:
        return min(max_chars, UNSPACED_MAX_SEGMENT_CHARS)
    return max_chars


def _segment_paragraph_sentences(
    para_str: str, language: str = DEFAULT_LANGUAGE
) -> list[str]:
    opt = get_language_option(language)
    if opt.pysbd_code:
        try:
            segs = _get_pysbd_segmenter(opt.pysbd_code).segment(para_str)
            if segs:
                return list(segs)
        except Exception:
            pass
    elif not opt.is_caseless and not opt.is_unspaced:
        # Latin-script languages without dedicated pysbd rules still benefit from English abbreviation rules
        try:
            segs = _get_pysbd_segmenter("en").segment(para_str)
            if segs:
                return list(segs)
        except Exception:
            pass

    matches = [
        m.group(0) for m in _UNICODE_SENTENCE_RE.finditer(para_str) if m.group(0).strip()
    ]
    return matches if matches else [para_str]


def _has_speakable_chars(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def _split_long_span(
    full_text: str, start: int, end: int, max_chars: int = MAX_SEGMENT_CHARS
) -> list[tuple[int, int]]:
    """Split a long span [start:end] into contiguous sub-spans <= max_chars."""
    if end - start <= max_chars:
        return [(start, end)]

    spans: list[tuple[int, int]] = []
    cur = start
    while cur < end:
        while cur < end and full_text[cur].isspace():
            cur += 1
        if cur >= end:
            break

        if end - cur <= max_chars:
            piece_end = end
            while piece_end > cur and full_text[piece_end - 1].isspace():
                piece_end -= 1
            if piece_end > cur:
                spans.append((cur, piece_end))
            break

        window = full_text[cur : cur + max_chars + 1]
        cut_offset = -1

        # Prefer punctuation boundary in the second/third portion of the window
        for m in _SENTENCE_SPLIT_PUNCT_RE.finditer(window):
            if m.start() >= max_chars // 3 and m.start() <= max_chars:
                cut_offset = m.start()

        # Fallback to last whitespace inside window
        if cut_offset <= 0:
            ws = window.rfind(" ", 1, max_chars + 1)
            if ws <= 0:
                ws = window.rfind("\n", 1, max_chars + 1)
            cut_offset = ws if ws > 0 else max_chars

        piece_end = cur + cut_offset
        while piece_end > cur and full_text[piece_end - 1].isspace():
            piece_end -= 1
        if piece_end <= cur:
            piece_end = min(end, cur + max_chars)

        spans.append((cur, piece_end))
        cur = piece_end

    return spans


def _looks_like_heading(para_text: str, is_first: bool) -> bool:
    if not is_first or "\n" in para_text or len(para_text) > 95:
        return False
    if para_text.endswith((".", "?", "!", "।", "॥", "。", "！", "？")):
        return bool(
            re.match(
                r"^(?:chapter|part|book|अध्याय|भाग|\d+\.)",
                para_text,
                re.IGNORECASE,
            )
        )
    return True


def segment_chapter_text(
    chapter_text: str,
    max_chars: int = MAX_SEGMENT_CHARS,
    language: str = DEFAULT_LANGUAGE,
) -> list[TextSegment]:
    """Split chapter text into <= max_chars segments with exact char_start/char_end."""
    if not chapter_text or not chapter_text.strip():
        return []

    resolved_lang = normalize_language(language)
    lang_opt = get_language_option(resolved_lang)
    eff_max = effective_max_chars_for_language(resolved_lang, max_chars)
    min_merge = UNSPACED_MIN_MERGE_CHARS if lang_opt.is_unspaced else MIN_MERGE_CHARS

    raw_items: list[tuple[int, int, str]] = []

    for para_idx, para_match in enumerate(_PARAGRAPH_RE.finditer(chapter_text)):
        p_start = para_match.start()
        p_end = para_match.end()
        para_str = chapter_text[p_start:p_end]
        if not _has_speakable_chars(para_str):
            continue

        is_heading = _looks_like_heading(para_str.strip(), para_idx == 0)
        sentences = _segment_paragraph_sentences(para_str, resolved_lang)

        para_spans: list[tuple[int, int]] = []
        cursor = 0
        for sent in sentences:
            stripped = sent.strip()
            if not stripped:
                continue
            found = para_str.find(stripped, cursor)
            if found < 0:
                found = para_str.find(sent, cursor)
                if found < 0:
                    continue
                s_start = p_start + found
                s_end = s_start + len(sent)
            else:
                s_start = p_start + found
                s_end = s_start + len(stripped)
            cursor = s_end - p_start

            if not _has_speakable_chars(chapter_text[s_start:s_end]):
                continue
            para_spans.append((s_start, s_end))

        if not para_spans:
            para_spans = [(p_start, p_end)]

        # Merge very short adjacent sentences inside the same paragraph
        merged_spans: list[tuple[int, int]] = []
        for s_start, s_end in para_spans:
            if (
                merged_spans
                and (
                    (merged_spans[-1][1] - merged_spans[-1][0]) < min_merge
                    or (s_end - s_start) < min_merge
                )
                and (s_end - merged_spans[-1][0]) <= eff_max
            ):
                prev_start, _ = merged_spans[-1]
                merged_spans[-1] = (prev_start, s_end)
            else:
                merged_spans.append((s_start, s_end))

        # Split any remaining span > eff_max
        final_spans: list[tuple[int, int]] = []
        for s_start, s_end in merged_spans:
            final_spans.extend(_split_long_span(chapter_text, s_start, s_end, eff_max))

        end_break = "heading" if is_heading else "paragraph"
        for i, (s_start, s_end) in enumerate(final_spans):
            brk = end_break if i == len(final_spans) - 1 else "sentence"
            raw_items.append((s_start, s_end, brk))

    segments: list[TextSegment] = []
    for s_start, s_end, brk in raw_items:
        text = _WS_COLLAPSE_RE.sub(" ", chapter_text[s_start:s_end]).strip()
        if not text or not _has_speakable_chars(text):
            continue
        segments.append(
            TextSegment(
                idx=len(segments),
                text=text,
                char_start=s_start,
                char_end=s_end,
                break_after=brk,
            )
        )
    return segments
