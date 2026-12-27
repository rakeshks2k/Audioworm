"""Tests for isolated PDF import, text cleanup, hostile PDFs, and cover sanitization."""

from __future__ import annotations

import io
from pathlib import Path

import pypdf
import pytest
from PIL import Image

from app.core import pdf_import
from app.core.chapters import detect_chapters
from app.core.pdf_import import (
    COVER_HEIGHT,
    COVER_WIDTH,
    CoverImageError,
    PdfImportError,
    extract_pdf_isolated,
    sanitize_cover_bytes,
    sanitize_cover_file,
)


def build_text_pdf(
    out_path: Path,
    pages_lines: list[list[str]],
    bookmarks: list[tuple[str, int]] | None = None,
    encrypt_password: str | None = None,
) -> None:
    """Build a valid uncompressed-content text PDF with optional outline bookmarks."""
    objects: list[bytes] = []
    page_obj_nums: list[int] = []

    # 1 = Catalog, 2 = Pages, 3 = Font
    objects.append(b"")  # placeholder 1
    objects.append(b"")  # placeholder 2
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )

    next_num = 4
    for lines in pages_lines:
        ops = ["BT", "/F1 11 Tf", "72 740 Td", "15 TL"]
        for i, line in enumerate(lines):
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj" if i == 0 else f"T* ({esc}) Tj")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")

        content_num = next_num
        page_num = next_num + 1
        next_num += 2
        page_obj_nums.append(page_num)

        objects.append(
            f"{content_num} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        )
        objects.append(
            f"{page_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_num} 0 R >>\nendobj\n".encode(
                "ascii"
            )
        )

    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects[1] = (
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_nums)} >>\nendobj\n".encode(
            "ascii"
        )
    )

    if bookmarks:
        outline_root_num = next_num
        first_item_num = next_num + 1
        item_nums = [first_item_num + i for i in range(len(bookmarks))]
        objects[0] = (
            f"1 0 obj\n<< /Type /Catalog /Pages 2 0 R /Outlines {outline_root_num} 0 R >>\nendobj\n".encode(
                "ascii"
            )
        )
        objects.append(
            f"{outline_root_num} 0 obj\n<< /Type /Outlines /First {item_nums[0]} 0 R "
            f"/Last {item_nums[-1]} 0 R /Count {len(item_nums)} >>\nendobj\n".encode(
                "ascii"
            )
        )
        for i, (title, pg_idx) in enumerate(bookmarks):
            num = item_nums[i]
            esc_title = title.replace("(", "\\(").replace(")", "\\)")
            prev_ref = f"/Prev {item_nums[i - 1]} 0 R " if i > 0 else ""
            next_ref = f"/Next {item_nums[i + 1]} 0 R " if i + 1 < len(item_nums) else ""
            target_page_obj = page_obj_nums[pg_idx]
            objects.append(
                f"{num} 0 obj\n<< /Title ({esc_title}) /Parent {outline_root_num} 0 R "
                f"{prev_ref}{next_ref}/Dest [{target_page_obj} 0 R /Fit] >>\nendobj\n".encode(
                    "ascii"
                )
            )
    else:
        objects[0] = b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    out_path.write_bytes(bytes(buf))

    if encrypt_password is not None:
        writer = pypdf.PdfWriter(clone_from=str(out_path))
        writer.encrypt(encrypt_password)
        with out_path.open("wb") as f:
            writer.write(f)


def test_sample_pdfs_cleanup_and_chapters(tmp_path: Path) -> None:
    # 1. Outlined PDF with running headers, page numbers, hyphen wraps
    outlined = tmp_path / "sample_outlined.pdf"
    build_text_pdf(
        outlined,
        pages_lines=[
            [
                "The Northern Compass",
                "Chapter 1: Departure",
                "Clara packed an extra-",
                "ordinary lantern before stepping out into the mist.",
                "Page 1",
            ],
            [
                "The Northern Compass",
                "She followed the river trail while distant bells",
                "rang across the quiet valley below.",
                "Page 2",
            ],
            [
                "The Northern Compass",
                "Chapter 2: Harbor Lights",
                "A small wooden ferry waited beside the stone pier",
                "ready to cross before midnight arrived.",
                "Page 3",
            ],
        ],
        bookmarks=[("Chapter 1: Departure", 0), ("Chapter 2: Harbor Lights", 2)],
    )
    res1 = extract_pdf_isolated(outlined)
    joined1 = "\n\n".join(res1.pages_clean)
    assert "The Northern Compass" not in joined1
    assert "Page 1" not in joined1
    assert "extraordinary" in joined1
    ch1 = detect_chapters(res1.pages_clean, res1.outline)
    assert [c.title for c in ch1] == [
        "Chapter 1: Departure",
        "Chapter 2: Harbor Lights",
    ]

    # 2. Un-outlined PDF with regex headings and repeated footers
    headed = tmp_path / "sample_headed.pdf"
    build_text_pdf(
        headed,
        pages_lines=[
            [
                "CHAPTER ONE",
                "Sunlight warmed the garden wall as birds",
                "gathered near the old fountain.",
                "Garden Chronicles - 1",
            ],
            [
                "Every morning brought a gentle breeze from the sea.",
                "Garden Chronicles - 2",
            ],
            [
                "Chapter 2: Nightfall",
                "Lanterns flickered along the quiet stone path",
                "as dusk settled over the orchard.",
                "Garden Chronicles - 3",
            ],
        ],
    )
    res2 = extract_pdf_isolated(headed)
    joined2 = "\n\n".join(res2.pages_clean)
    assert "Garden Chronicles" not in joined2
    ch2 = detect_chapters(res2.pages_clean, res2.outline)
    assert len(ch2) == 2
    assert "CHAPTER ONE" in ch2[0].title
    assert "Chapter 2" in ch2[1].title

    # 3. Unstructured PDF (no outline, no headings) -> fallback split
    plain = tmp_path / "sample_plain.pdf"
    para = " ".join(["word"] * 60) + "."
    build_text_pdf(
        plain,
        pages_lines=[[para, para], [para, para], [para, para]],
    )
    res3 = extract_pdf_isolated(plain)
    ch3 = detect_chapters(res3.pages_clean, res3.outline, fallback_words=150)
    assert len(ch3) >= 2
    assert ch3[0].title == "Part 1"
    assert ch3[1].title == "Part 2"


def test_ten_hostile_and_malformed_pdfs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Wrong extension
    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")
    with pytest.raises(PdfImportError, match="not_a_pdf"):
        extract_pdf_isolated(txt)

    # 2. 0-byte PDF
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(PdfImportError, match="corrupt"):
        extract_pdf_isolated(empty)

    # 3. Text file renamed to .pdf
    fake = tmp_path / "fake.pdf"
    fake.write_text("Not really a PDF file", encoding="utf-8")
    with pytest.raises(PdfImportError, match="invalid_magic"):
        extract_pdf_isolated(fake)

    # 4. Corrupt garbage with %PDF header
    garbage = tmp_path / "garbage.pdf"
    garbage.write_bytes(b"%PDF-1.7\n\x00\xff\xfeCORRUPT_BINARY_STREAM")
    with pytest.raises(PdfImportError, match="corrupt"):
        extract_pdf_isolated(garbage)

    # 5. Encrypted PDF
    encrypted = tmp_path / "secret.pdf"
    build_text_pdf(
        encrypted, [["Top secret text inside encrypted book."]], encrypt_password="pw"
    )
    with pytest.raises(PdfImportError, match="encrypted"):
        extract_pdf_isolated(encrypted)

    # 6. Scanned / empty-text PDF
    scanned = tmp_path / "scanned.pdf"
    build_text_pdf(scanned, [[""], ["   "]])
    with pytest.raises(PdfImportError, match="scanned"):
        extract_pdf_isolated(scanned)

    # 7. Missing file
    with pytest.raises(PdfImportError, match="corrupt"):
        extract_pdf_isolated(tmp_path / "missing.pdf")

    # 8. Oversized PDF (> MAX_PDF_BYTES)
    oversize = tmp_path / "huge.pdf"
    build_text_pdf(oversize, [["Hello world enough text for valid extraction test." * 3]])
    monkeypatch.setattr(pdf_import, "MAX_PDF_BYTES", 100)
    with pytest.raises(PdfImportError, match="too_large"):
        extract_pdf_isolated(oversize)
    monkeypatch.undo()

    # 9. Too many pages (> 2000 pages)
    many_pages = tmp_path / "2005pages.pdf"
    writer = pypdf.PdfWriter()
    for _ in range(2005):
        writer.add_blank_page(width=200, height=200)
    with many_pages.open("wb") as f:
        writer.write(f)
    with pytest.raises(PdfImportError, match="too_many_pages"):
        extract_pdf_isolated(many_pages)

    # 10. Broken xref pointer PDF
    broken_xref = tmp_path / "broken_xref.pdf"
    broken_xref.write_bytes(
        b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 99 0 R >>\n%%EOF"
    )
    with pytest.raises(PdfImportError, match="corrupt"):
        extract_pdf_isolated(broken_xref)


def test_cover_image_sanitization_and_hostile_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "cover.jpg"

    # Valid landscape PNG -> cropped 2:3 and resized to 600x900 JPEG
    img = Image.new("RGBA", (1200, 600), (43, 182, 115, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    # Append trailing polyglot bytes (e.g. fake ZIP/script payload)
    polyglot = buf.getvalue() + b"PK\x03\x04<script>alert(1)</script>"
    sanitize_cover_bytes(polyglot, dest)

    assert dest.is_file()
    out_bytes = dest.read_bytes()
    assert b"<script>" not in out_bytes
    with Image.open(dest) as clean:
        assert clean.format == "JPEG"
        assert clean.mode == "RGB"
        assert clean.size == (COVER_WIDTH, COVER_HEIGHT)

    # Corrupt image rejected
    with pytest.raises(CoverImageError, match="corrupt"):
        sanitize_cover_bytes(b"not an image at all", dest)

    # Oversized image file rejected (> MAX_IMAGE_BYTES)
    big_file = tmp_path / "big.png"
    big_file.write_bytes(buf.getvalue())
    monkeypatch.setattr(pdf_import, "MAX_IMAGE_BYTES", 50)
    with pytest.raises(CoverImageError, match="too_large"):
        sanitize_cover_file(big_file, dest)
    monkeypatch.undo()
