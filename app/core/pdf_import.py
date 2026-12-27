"""Isolated PDF extraction, text cleanup, and hostile-image cover sanitization."""

from __future__ import annotations

import io
import multiprocessing
import os
import re
import threading
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from app.core.security import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_PDF_BYTES,
    MAX_PDF_CHARS,
    MAX_PDF_PAGES,
    PDF_TIMEOUT_SEC,
    install_no_network_guard,
)

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

COVER_WIDTH = 600
COVER_HEIGHT = 600

_LIGATURES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\u00a0": " ",
    }
)

_PAGE_NUM_RE = re.compile(r"^(?:page\s*)?[-~*]?\s*(?:\d{1,4})\s*[-~*]?$", re.IGNORECASE)
_SPACES_RE = re.compile(r"[ \t]+")
_DIGITS_RE = re.compile(r"\d+")
_ASCII_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HEADING_HINT_RE = re.compile(
    r"^(?:(?:chapter|part|book|section|prologue|epilogue|introduction|preface|"
    r"chapitre|kapitel|cap[ií]tulo|capitolo|глава|अध्याय|भाग|परिच्छेद|باب|فصل)\b|"
    r"第\s*[0-9一二三四五六七八九十百千]+\s*[章回節部])",
    re.IGNORECASE,
)


class PdfImportError(Exception):
    """Safe, user-facing PDF import failure carrying an error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class CoverImageError(Exception):
    """Safe, user-facing cover image failure carrying an error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OutlineItem:
    """Top-level PDF bookmark entry."""

    title: str
    page_index: int


@dataclass(frozen=True)
class ExtractedPdf:
    """Validated, cleaned output from isolated PDF import."""

    title: str
    author: str
    page_count: int
    pages_clean: list[str]
    outline: list[OutlineItem]
    cover_png_bytes: bytes | None


def validate_pdf_path(pdf_path: Path) -> None:
    """Validate extension, file size, and %PDF magic bytes before touching content."""
    if not pdf_path.is_file():
        raise PdfImportError("corrupt")
    if pdf_path.suffix.lower() != ".pdf":
        raise PdfImportError("not_a_pdf")
    size = pdf_path.stat().st_size
    if size <= 0:
        raise PdfImportError("corrupt")
    if size > MAX_PDF_BYTES:
        raise PdfImportError("too_large")
    with pdf_path.open("rb") as handle:
        header = handle.read(8)
    if not header.startswith(b"%PDF"):
        raise PdfImportError("invalid_magic")


def _pdf_worker(pdf_path_str: str, result_queue: multiprocessing.Queue[Any]) -> None:
    """Worker process entry point for untrusted PDF parsing and page-1 rendering."""
    install_no_network_guard()
    try:
        import pypdf
        import pypdfium2 as pdfium

        path = Path(pdf_path_str)
        reader = pypdf.PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            result_queue.put({"ok": False, "error": "encrypted"})
            return

        page_count = len(reader.pages)
        if page_count <= 0:
            result_queue.put({"ok": False, "error": "corrupt"})
            return
        if page_count > MAX_PDF_PAGES:
            result_queue.put({"ok": False, "error": "too_many_pages"})
            return

        meta = reader.metadata or {}
        raw_title = str(getattr(meta, "title", "") or meta.get("/Title", "") or "").strip()
        raw_author = str(
            getattr(meta, "author", "") or meta.get("/Author", "") or ""
        ).strip()

        pages_raw: list[str] = []
        total_chars = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total_chars += len(text)
            if total_chars > MAX_PDF_CHARS:
                result_queue.put({"ok": False, "error": "text_limit"})
                return
            pages_raw.append(text)

        need_alnum = 50 if page_count < 5 else max(50, page_count * 15)
        alnum_count = 0
        for p in pages_raw:
            for ch in p:
                if ch.isalnum():
                    alnum_count += 1
                    if alnum_count >= need_alnum:
                        break
            if alnum_count >= need_alnum:
                break
        if alnum_count < need_alnum:
            result_queue.put({"ok": False, "error": "scanned"})
            return

        outline_items: list[tuple[str, int]] = []
        try:
            raw_outline = reader.outline or []
            for entry in raw_outline:
                if isinstance(entry, list):
                    continue
                title = str(getattr(entry, "title", "") or "").strip()
                if not title:
                    continue
                try:
                    page_idx = reader.get_destination_page_number(entry)
                except Exception:
                    continue
                if isinstance(page_idx, int) and 0 <= page_idx < page_count:
                    outline_items.append((title, page_idx))
        except Exception:
            outline_items = []

        cover_png: bytes | None = None
        try:
            pdf_doc = pdfium.PdfDocument(str(path))
            try:
                if len(pdf_doc) > 0:
                    page0 = pdf_doc[0]
                    bitmap = None
                    pil_img = None
                    try:
                        w_pt, h_pt = page0.get_size()
                        max_side = max(float(w_pt), float(h_pt), 1.0)
                        scale = min(2.0, 2400.0 / max_side)
                        if scale > 0.0:
                            bitmap = page0.render(scale=scale)
                            pil_img = bitmap.to_pil()
                            buf = io.BytesIO()
                            pil_img.save(buf, format="PNG")
                            if buf.tell() <= MAX_IMAGE_BYTES:
                                cover_png = buf.getvalue()
                    finally:
                        if pil_img is not None:
                            pil_img.close()
                        if bitmap is not None and hasattr(bitmap, "close"):
                            bitmap.close()
                        page0.close()
            finally:
                pdf_doc.close()
        except Exception:
            cover_png = None

        result_queue.put(
            {
                "ok": True,
                "title": raw_title,
                "author": raw_author,
                "page_count": page_count,
                "pages_raw": pages_raw,
                "outline": outline_items,
                "cover_png": cover_png,
            }
        )
    except Exception:
        result_queue.put({"ok": False, "error": "corrupt"})


def normalize_extracted_line(text: str) -> str:
    """Normalize Unicode, expand common ligatures, strip control chars, and collapse spaces."""
    if text.isascii():
        cleaned = _ASCII_CTRL_RE.sub("", text)
        return _SPACES_RE.sub(" ", cleaned).strip()
    cleaned = unicodedata.normalize("NFC", text).translate(_LIGATURES)
    if cleaned.isascii():
        cleaned = _ASCII_CTRL_RE.sub("", cleaned)
    else:
        cleaned = "".join(
            ch
            for ch in cleaned
            if ch in ("\n", "\t", "\u200c", "\u200d") or unicodedata.category(ch)[0] != "C"
        )
    return _SPACES_RE.sub(" ", cleaned).strip()


_normalize_line_text = normalize_extracted_line


def _header_footer_key(line: str) -> str:
    return _DIGITS_RE.sub("#", line.strip().lower())


def clean_pages(pages_raw: list[str]) -> list[str]:
    """Strip running headers/footers and page numbers, fix hyphens, and join paragraphs."""
    split_pages: list[list[str]] = []
    for raw in pages_raw:
        lines = [
            _normalize_line_text(ln)
            for ln in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        ]
        split_pages.append(lines)

    top_counts: Counter[str] = Counter()
    bottom_counts: Counter[str] = Counter()
    num_pages = len(split_pages)

    if num_pages >= 3:
        for lines in split_pages:
            non_empty = [ln for ln in lines if ln]
            if not non_empty:
                continue
            for ln in non_empty[:2]:
                if len(ln) <= 90:
                    top_counts[_header_footer_key(ln)] += 1
            for ln in non_empty[-2:]:
                if len(ln) <= 90:
                    bottom_counts[_header_footer_key(ln)] += 1

    repeat_threshold = max(3, int(num_pages * 0.4))
    repeated_tops = {k for k, c in top_counts.items() if k and c >= repeat_threshold}
    repeated_bottoms = {k for k, c in bottom_counts.items() if k and c >= repeat_threshold}

    cleaned_pages: list[str] = []
    for lines in split_pages:
        non_empty_indices = [i for i, ln in enumerate(lines) if ln]
        drop_indices: set[int] = set()

        total_ne = len(non_empty_indices)
        for pos, idx in enumerate(non_empty_indices):
            ln = lines[idx]
            if _PAGE_NUM_RE.match(ln):
                drop_indices.add(idx)
                continue
            in_top = pos < 2
            in_bottom = pos >= total_ne - 2
            if not (in_top or in_bottom):
                continue
            key = _header_footer_key(ln)
            if (
                (in_top and key in repeated_tops) or (in_bottom and key in repeated_bottoms)
            ) and not _HEADING_HINT_RE.match(ln):
                drop_indices.add(idx)

        filtered = [ln for i, ln in enumerate(lines) if i not in drop_indices]
        cleaned_pages.append(_reflow_page_lines(filtered))

    return cleaned_pages


def _is_heading_line(line: str) -> bool:
    if len(line) > 85 or not line:
        return False
    if _HEADING_HINT_RE.match(line):
        return True
    upper_letters = [c for c in line if c.isupper()]
    if (
        len(upper_letters) >= 4
        and not any(c.islower() for c in line)
        and not line.endswith((".", ",", ";"))
    ):
        return True
    return False


def _is_unspaced_script_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0x0E00 <= cp <= 0x0E7F
    )


def _reflow_page_lines(lines: list[str]) -> str:
    """Fix end-of-line hyphenation and unwrap paragraph lines in O(n) while keeping headings."""
    paragraphs: list[str] = []
    cur_parts: list[str] = []
    cur_len = 0

    def flush() -> None:
        nonlocal cur_len
        if cur_parts:
            text = "".join(cur_parts).strip()
            if text:
                paragraphs.append(text)
            cur_parts.clear()
            cur_len = 0

    for line in lines:
        if not line:
            flush()
            continue

        if _is_heading_line(line):
            flush()
            paragraphs.append(line)
            continue

        if not cur_parts:
            cur_parts.append(line)
            cur_len = len(line)
            continue

        last = cur_parts[-1]
        if (
            cur_len >= 2
            and last.endswith("-")
            and (last[-2] if len(last) >= 2 else "").isalpha()
            and line[0].islower()
        ):
            cur_parts[-1] = last[:-1]
            cur_parts.append(line)
            cur_len += len(line) - 1
        elif last[-1] in '.!?"।॥。！？؟۔' and not line[0].islower() and cur_len < 60:
            flush()
            cur_parts.append(line)
            cur_len = len(line)
        elif _is_unspaced_script_char(last[-1]) and _is_unspaced_script_char(line[0]):
            cur_parts.append(line)
            cur_len += len(line)
        else:
            cur_parts.append(" ")
            cur_parts.append(line)
            cur_len += 1 + len(line)

    flush()
    return "\n\n".join(paragraphs)


def extract_pdf_isolated(
    pdf_path: Path,
    timeout_sec: int = PDF_TIMEOUT_SEC,
    *,
    cancel_event: threading.Event | None = None,
) -> ExtractedPdf:
    """Validate and extract a PDF in a separate worker process with a strict timeout."""
    from app.core.worker_pool import IsolatedWorkerError, run_isolated_worker

    validate_pdf_path(pdf_path)

    try:
        payload = run_isolated_worker(
            _pdf_worker,
            (str(pdf_path),),
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )
    except IsolatedWorkerError as exc:
        raise PdfImportError(exc.code) from exc

    if not isinstance(payload, dict) or not payload.get("ok"):
        raise PdfImportError(str((payload or {}).get("error", "corrupt")))

    pages_clean = clean_pages(payload["pages_raw"])
    title = _normalize_line_text(payload["title"]) or pdf_path.stem
    author = _normalize_line_text(payload["author"])
    outline = [
        OutlineItem(title=_normalize_line_text(t), page_index=idx)
        for t, idx in payload["outline"]
        if _normalize_line_text(t)
    ]

    return ExtractedPdf(
        title=title[:200],
        author=author[:200],
        page_count=int(payload["page_count"]),
        pages_clean=pages_clean,
        outline=outline,
        cover_png_bytes=payload["cover_png"],
    )


_ALLOWED_IMAGE_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "GIF", "BMP"})


def _sanitize_pil_source(src: Path | io.BytesIO, dest_path: Path) -> None:
    import tempfile

    try:
        with Image.open(src) as probe:
            if (probe.format or "").upper() not in _ALLOWED_IMAGE_FORMATS:
                raise CoverImageError("corrupt")
            probe.verify()
    except CoverImageError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
    ) as exc:
        raise CoverImageError("corrupt") from exc

    if isinstance(src, io.BytesIO):
        src.seek(0)

    tmp_path: Path | None = None
    try:
        with Image.open(src) as img:
            if (img.format or "").upper() == "JPEG":
                img.draft("RGB", (COVER_WIDTH * 2, COVER_HEIGHT * 2))
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            if w <= 0 or h <= 0:
                raise CoverImageError("corrupt")

            # Crop before converting/compositing so RGBA peak RAM is bounded to display ratio
            target_ratio = COVER_WIDTH / COVER_HEIGHT
            current_ratio = w / h
            if current_ratio > target_ratio:
                new_w = max(1, int(round(h * target_ratio)))
                left = (w - new_w) // 2
                img = img.crop((left, 0, left + new_w, h))
            else:
                new_h = max(1, int(round(w / target_ratio)))
                top = (h - new_h) // 2
                img = img.crop((0, top, w, top + new_h))

            if img.width > COVER_WIDTH or img.height > COVER_HEIGHT:
                img = img.resize((COVER_WIDTH, COVER_HEIGHT), Image.Resampling.LANCZOS)

            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.getchannel("A"))
                rgb = bg
            else:
                rgb = img.convert("RGB")

            if rgb.size != (COVER_WIDTH, COVER_HEIGHT):
                rgb = rgb.resize((COVER_WIDTH, COVER_HEIGHT), Image.Resampling.LANCZOS)

            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=dest_path.parent,
                prefix=".cover_",
                suffix=".jpg.tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
            rgb.save(tmp_path, format="JPEG", quality=88, optimize=True)
            os.replace(tmp_path, dest_path)
            tmp_path = None
    except CoverImageError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
    ) as exc:
        raise CoverImageError("corrupt") from exc
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def sanitize_cover_bytes(raw_bytes: bytes, dest_path: Path) -> None:
    """Validate, verify, center-crop to 1:1 (600x600), and re-encode as JPEG."""
    if not raw_bytes or len(raw_bytes) > MAX_IMAGE_BYTES:
        raise CoverImageError(
            "too_large" if len(raw_bytes) > MAX_IMAGE_BYTES else "corrupt"
        )
    _sanitize_pil_source(io.BytesIO(raw_bytes), dest_path)


def sanitize_cover_file(image_path: Path, dest_path: Path) -> None:
    """Validate file size and sanitize an uploaded cover image into dest_path."""
    if not image_path.is_file():
        raise CoverImageError("corrupt")
    size = image_path.stat().st_size
    if size <= 0:
        raise CoverImageError("corrupt")
    if size > MAX_IMAGE_BYTES:
        raise CoverImageError("too_large")
    _sanitize_pil_source(image_path, dest_path)


def _load_fallback_cover_font(
    size: int = 24,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("Nirmala.ttc", "segoeui.ttf", "arial.ttf"):
        candidate = windir / name
        if candidate.is_file():
            try:
                return ImageFont.truetype(str(candidate), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def generate_fallback_cover(title: str, dest_path: Path) -> None:
    """Render a clean offline 600x600 fallback cover JPEG when page 1 cannot render."""
    img = Image.new("RGB", (COVER_WIDTH, COVER_HEIGHT), (27, 31, 29))
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [28, 28, COVER_WIDTH - 28, COVER_HEIGHT - 28], outline=(43, 182, 115), width=4
    )
    label = title.strip()[:42] or "Audioworm"
    font = _load_fallback_cover_font()
    draw.text((64, 290), label, fill=(241, 245, 243), font=font)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.tmp")
    try:
        img.save(tmp_path, format="JPEG", quality=88)
        os.replace(tmp_path, dest_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
