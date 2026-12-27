"""Chapter detection (PDF outline, heading regex, 5,000-word fallback) and editing."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.pdf_import import OutlineItem
from app.core.storage import ChapterInput

FALLBACK_WORDS_PER_PART = 5000

_NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    "thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|"
    "thirty|forty|fifty"
)
_CHAPTER_HEADING_RE = re.compile(
    rf"^(?:(?:chapter|part|book|chapitre|kapitel|cap[ií]tulo|capitolo|глава|अध्याय|भाग|परिच्छेद|باب|فصل)\s+(?:[0-9०-९]+|[ivxlcdm]+|{_NUMBER_WORDS})\b(?:\s*[:.\-]\s*.*)?|第\s*[0-9一二三四五六七八九十百千]+\s*[章回節部].*)$",
    re.IGNORECASE,
)
_NUMBERED_HEADING_RE = re.compile(r"^(?:\d{1,3}|[IVXLC]{1,6})[.)]\s+\S[^\n]{1,70}$")
_TOC_LINE_RE = re.compile(r"(?<!\.)\.{3,}[^\S\n]*\d+[^\S\n]*$")
_FRONT_MATTER_TITLE_RE = re.compile(
    r"^(?:cover|title\s*page|copyright|table\s*of\s*contents|contents|dedication)$",
    re.IGNORECASE,
)


@dataclass
class EditableChapter:
    """Mutable chapter model used in Step 2 review before saving/generating."""

    title: str
    text: str
    word_count: int

    def to_input(self) -> ChapterInput:
        return ChapterInput(title=self.title, text=self.text, word_count=self.word_count)


def _is_unspaced_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0x0E00 <= cp <= 0x0E7F
    )


def count_words(text: str) -> int:
    """Return word count of plain text, scaling unspaced scripts (CJK/Thai) accurately."""
    tokens = text.split()
    if not tokens:
        return 0
    if text.isascii():
        return len(tokens)
    total = 0
    for tok in tokens:
        if tok.isascii():
            total += 1
            continue
        unspaced_cnt = sum(1 for ch in tok if _is_unspaced_char(ch))
        if unspaced_cnt >= 3:
            total += max(1, (unspaced_cnt + 1) // 2)
        else:
            total += 1
    return total


def estimate_listening_seconds(word_count: int, speed: float = 1.0) -> int:
    """Estimate spoken seconds assuming ~150 words per minute at 1.0x."""
    safe_speed = max(0.5, float(speed))
    return int(round((max(0, word_count) / 150.0) * 60.0 / safe_speed))


def format_timecode(ms: int) -> str:
    """Format milliseconds into player-consistent M:SS or H:MM:SS timecode."""
    total_sec = max(0, int(ms // 1000))
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def format_minutes_label(ms: int, *, estimated: bool = False) -> str:
    """Format duration milliseconds cleanly into minutes (e.g. '4 min' or '~1 hr 5 min')."""
    total_sec = max(0, int(ms // 1000))
    prefix = "~" if estimated else ""
    if not estimated and 0 < total_sec < 60:
        return "< 1 min"
    if total_sec == 0:
        return f"{prefix}0 min"
    mins = max(1, int(round(total_sec / 60)))
    if mins < 60:
        return f"{prefix}{mins} min"
    hrs, rem = divmod(mins, 60)
    return f"{prefix}{hrs} hr {rem} min" if rem else f"{prefix}{hrs} hr"


def format_cover_duration(ms: int) -> str:
    """Format audio duration into compact cover badge copy (e.g. '20h 10m', '45m')."""
    if ms <= 0:
        return ""
    total_sec = int(ms // 1000)
    if total_sec < 60:
        return "< 1m"
    mins = int(round(total_sec / 60))
    hrs, rem = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {rem}m" if rem else f"{hrs}h"
    return f"{mins}m"


def compute_chapter_timings(
    chapters: Sequence[Mapping[str, Any]],
) -> list[tuple[int, int, bool, bool]]:
    """Compute (start_ms, dur_ms, start_estimated, dur_estimated) per chapter in order."""
    out: list[tuple[int, int, bool, bool]] = []
    cum_ms = 0
    prior_estimated = False
    for ch in chapters:
        dur_ms = int(ch.get("duration_ms") or 0)
        dur_estimated = dur_ms <= 0
        eff_dur_ms = (
            dur_ms
            if dur_ms > 0
            else estimate_listening_seconds(int(ch.get("word_count") or 0)) * 1000
        )
        explicit_start = int(ch.get("audio_start_ms") or 0)
        if explicit_start > 0:
            start_ms = explicit_start
            start_estimated = False
        else:
            start_ms = cum_ms
            start_estimated = prior_estimated and cum_ms > 0
        out.append((start_ms, eff_dur_ms, start_estimated, dur_estimated))
        cum_ms = start_ms + eff_dur_ms
        if dur_estimated:
            prior_estimated = True
    return out


def format_chapter_meta(
    start_ms: int,
    duration_ms: int,
    *,
    start_estimated: bool = False,
    dur_estimated: bool = False,
) -> str:
    """Format consistent chapter row timing text: start timecode + minute length."""
    tc = format_timecode(start_ms)
    start_str = f"~{tc}" if start_estimated else tc
    dur_str = format_minutes_label(duration_ms, estimated=dur_estimated)
    return f"{start_str} · {dur_str}"


def format_bookmark_location(
    chapter_idx: int,
    *,
    chapter_title: str = "",
    position_ms: int = 0,
    char_offset: int = -1,
    language_label: str = "",
) -> str:
    """Format consistent bookmark location copy for BookPage and ReaderView."""
    clean_title = chapter_title.strip()
    base = (
        f"Ch. {chapter_idx + 1} · {clean_title}"
        if clean_title
        else f"Chapter {chapter_idx + 1}"
    )
    parts: list[str] = [base]
    clean_lang = language_label.strip()
    if clean_lang:
        parts.append(clean_lang)
    if position_ms > 0 or char_offset < 0:
        parts.append(format_timecode(max(0, position_ms)))
    return " · ".join(parts)


def join_pages(pages: list[str]) -> str:
    """Join cleaned pages in O(n) while healing mid-sentence wraps across page boundaries."""
    parts: list[list[str]] = []
    last_char = ""
    last_prev_char = ""
    for raw_page in pages:
        page = raw_page.strip()
        if not page:
            continue
        if not parts:
            parts.append([page])
        elif (
            last_char == "-"
            and len(last_prev_char) == 1
            and last_prev_char.isalpha()
            and page[0].islower()
        ):
            prev_chunk = parts[-1][-1]
            if len(prev_chunk) > 1:
                parts[-1][-1] = prev_chunk[:-1]
            else:
                parts[-1].pop()
            parts[-1].append(page)
        elif (
            last_char not in '.!?"\n।॥。！？؟۔'
            and _is_unspaced_char(last_char)
            and _is_unspaced_char(page[0])
        ):
            parts[-1].append(page)
        elif last_char not in '.!?"\n।॥。！？؟۔' and (
            page[0].islower() or (not page[0].isupper() and not page[0].isdigit())
        ):
            parts[-1].append(" ")
            parts[-1].append(page)
        else:
            parts.append([page])
        last_char = page[-1]
        last_prev_char = page[-2] if len(page) >= 2 else ""
    return "\n\n".join("".join(chunks) for chunks in parts)


def _is_front_matter_noise(title: str, text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    words = count_words(stripped)
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    toc_lines = sum(1 for ln in lines if _TOC_LINE_RE.search(ln))
    if lines and toc_lines >= max(3, len(lines) // 2):
        return True
    lower = stripped.lower()
    if words < 250 and (
        _FRONT_MATTER_TITLE_RE.match(title.strip())
        or ("all rights reserved" in lower and ("isbn" in lower or "copyright" in lower))
    ):
        return True
    return False


def _strip_toc_paragraphs(text: str) -> str:
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    kept: list[str] = []
    for para in paragraphs:
        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if lines and sum(1 for ln in lines if _TOC_LINE_RE.search(ln)) >= max(
            2, len(lines) // 2
        ):
            continue
        kept.append(para)
    return "\n\n".join(kept)


def _detect_from_outline(
    pages_clean: list[str], outline: list[OutlineItem]
) -> list[EditableChapter]:
    if not outline:
        return []

    sorted_items = sorted(outline, key=lambda item: item.page_index)
    deduped: list[OutlineItem] = []
    for item in sorted_items:
        if item.page_index < 0 or item.page_index >= len(pages_clean):
            continue
        if deduped and item.page_index == deduped[-1].page_index:
            continue
        deduped.append(item)

    if not deduped:
        return []

    chapters: list[EditableChapter] = []
    if deduped[0].page_index > 0:
        front_text = join_pages(pages_clean[: deduped[0].page_index])
        if front_text and not _is_front_matter_noise("Front Matter", front_text):
            chapters.append(
                EditableChapter(
                    title="Introduction",
                    text=front_text,
                    word_count=count_words(front_text),
                )
            )

    for i, item in enumerate(deduped):
        start_pg = item.page_index
        end_pg = deduped[i + 1].page_index if i + 1 < len(deduped) else len(pages_clean)
        body = _strip_toc_paragraphs(join_pages(pages_clean[start_pg:end_pg]))
        if _is_front_matter_noise(item.title, body):
            continue
        chapters.append(
            EditableChapter(
                title=item.title.strip() or f"Part {len(chapters) + 1}",
                text=body,
                word_count=count_words(body),
            )
        )

    return chapters


def _is_all_caps_heading(para: str) -> bool:
    if "\n" in para or len(para) > 70:
        return False
    if para.endswith((".", ",", ";", "?", "।", "॥", "。", "！", "？", "؟", "۔")):
        return False
    upper_letters = [c for c in para if c.isupper()]
    if len(upper_letters) < 4 or any(c.islower() for c in para):
        return False
    if _FRONT_MATTER_TITLE_RE.match(para):
        return False
    return True


def _is_heading_paragraph(para: str, near_page_start: bool) -> bool:
    if "\n" in para or len(para) > 90:
        return False
    if _TOC_LINE_RE.search(para):
        return False
    if _CHAPTER_HEADING_RE.match(para) or _NUMBERED_HEADING_RE.match(para):
        return True
    if near_page_start and _is_all_caps_heading(para):
        return True
    return False


def _detect_from_headings(pages_clean: list[str]) -> list[EditableChapter]:
    # Track paragraphs together with whether each appeared near top of a page
    tagged_paras: list[tuple[str, bool]] = []
    for page in pages_clean:
        paras = [p.strip() for p in page.split("\n\n") if p.strip()]
        for p_idx, para in enumerate(paras):
            tagged_paras.append((para, p_idx <= 1))

    heading_positions: list[int] = [
        idx
        for idx, (para, near_top) in enumerate(tagged_paras)
        if _is_heading_paragraph(para, near_top)
    ]

    if not heading_positions:
        return []
    if len(heading_positions) == 1 and heading_positions[0] > 5:
        return []

    chapters: list[EditableChapter] = []
    if heading_positions[0] > 0:
        intro_text = _strip_toc_paragraphs(
            "\n\n".join(p for p, _ in tagged_paras[: heading_positions[0]])
        )
        if intro_text and not _is_front_matter_noise("Front Matter", intro_text):
            chapters.append(
                EditableChapter(
                    title="Introduction",
                    text=intro_text,
                    word_count=count_words(intro_text),
                )
            )

    for i, pos in enumerate(heading_positions):
        end_pos = (
            heading_positions[i + 1]
            if i + 1 < len(heading_positions)
            else len(tagged_paras)
        )
        title = tagged_paras[pos][0]
        body_paras = [p for p, _ in tagged_paras[pos + 1 : end_pos]]
        full_text = _strip_toc_paragraphs(
            "\n\n".join([title, *body_paras]) if body_paras else title
        )
        if not full_text.strip():
            continue
        chapters.append(
            EditableChapter(
                title=title[:120],
                text=full_text,
                word_count=count_words(full_text),
            )
        )

    return chapters if len(chapters) >= 1 else []


def _split_fallback(
    pages_clean: list[str], target_words: int = FALLBACK_WORDS_PER_PART
) -> list[EditableChapter]:
    full_text = _strip_toc_paragraphs(join_pages(pages_clean))
    paragraphs = [p.strip() for p in full_text.split("\n\n") if p.strip()]
    if not paragraphs:
        return []

    chapters: list[EditableChapter] = []
    bucket: list[str] = []
    bucket_words = 0

    for para in paragraphs:
        w = count_words(para)
        if (
            bucket
            and bucket_words + w > target_words
            and bucket_words >= int(target_words * 0.6)
        ):
            text = "\n\n".join(bucket)
            chapters.append(
                EditableChapter(
                    title=f"Part {len(chapters) + 1}",
                    text=text,
                    word_count=count_words(text),
                )
            )
            bucket = [para]
            bucket_words = w
        else:
            bucket.append(para)
            bucket_words += w

    if bucket:
        text = "\n\n".join(bucket)
        chapters.append(
            EditableChapter(
                title=f"Part {len(chapters) + 1}",
                text=text,
                word_count=count_words(text),
            )
        )
    return chapters


def detect_chapters(
    pages_clean: list[str],
    outline: list[OutlineItem] | None = None,
    fallback_words: int = FALLBACK_WORDS_PER_PART,
) -> list[EditableChapter]:
    """Detect chapters via outline, heading regexes, or 5,000-word fallback."""
    from_outline = _detect_from_outline(pages_clean, outline or [])
    if from_outline:
        return from_outline

    from_headings = _detect_from_headings(pages_clean)
    if from_headings:
        return from_headings

    return _split_fallback(pages_clean, target_words=fallback_words)


def rename_chapter(
    chapters: list[EditableChapter], index: int, new_title: str
) -> list[EditableChapter]:
    """Return a copy with the chapter at index renamed."""
    updated = list(chapters)
    clean_title = new_title.strip()
    if 0 <= index < len(updated) and clean_title:
        ch = updated[index]
        updated[index] = EditableChapter(
            title=clean_title[:120], text=ch.text, word_count=ch.word_count
        )
    return updated


def merge_with_next(chapters: list[EditableChapter], index: int) -> list[EditableChapter]:
    """Merge chapter at index with index + 1."""
    if not (0 <= index < len(chapters) - 1):
        return list(chapters)
    first = chapters[index]
    second = chapters[index + 1]
    merged_text = "\n\n".join(t for t in (first.text.strip(), second.text.strip()) if t)
    merged = EditableChapter(
        title=first.title,
        text=merged_text,
        word_count=count_words(merged_text),
    )
    return [*chapters[:index], merged, *chapters[index + 2 :]]


def delete_chapter(chapters: list[EditableChapter], index: int) -> list[EditableChapter]:
    """Delete chapter at index, refusing to drop the final remaining chapter."""
    if len(chapters) <= 1 or not (0 <= index < len(chapters)):
        return list(chapters)
    return [*chapters[:index], *chapters[index + 1 :]]
