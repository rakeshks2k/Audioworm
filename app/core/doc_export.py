"""Offline PDF and EPUB 3 document export helpers for Audioworm."""

from __future__ import annotations

import html
import os
import re
import tempfile
import uuid
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QMarginsF, Qt, QThread
from PySide6.QtGui import (
    QFont,
    QGuiApplication,
    QPageLayout,
    QPageSize,
    QPdfWriter,
    QTextDocument,
)

from app.core.languages import get_language_option

_FONT_STACK = (
    '"Cambria", "Nirmala UI", "Microsoft YaHei", "Yu Gothic UI", '
    '"Malgun Gothic", "Segoe UI", serif'
)


def _to_bcp47(lang_code: str) -> str:
    raw = str(lang_code or "en_us").strip()
    if raw == "cmn":
        return "zh-Hans"
    if raw == "yue":
        return "zh-Hant"
    parts = raw.split("_")
    if len(parts) == 2:
        return f"{parts[0].lower()}-{parts[1].upper()}"
    return raw.lower() or "en"


_XML_INVALID_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_escape(text: str) -> str:
    """Strip illegal XML 1.0 control characters and escape XML entities."""
    return html.escape(_XML_INVALID_CTRL_RE.sub("", str(text or "")))


def _cover_mime_and_ext(cover_path: Path) -> tuple[str, str]:
    suffix = cover_path.suffix.lower()
    if suffix == ".png":
        return "image/png", "cover.png"
    if suffix == ".webp":
        return "image/webp", "cover.webp"
    if suffix == ".gif":
        return "image/gif", "cover.gif"
    return "image/jpeg", "cover.jpg"


def _split_paragraphs(text: str) -> list[str]:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    blocks = [b.strip() for b in re.split(r"\n\s*\n+", normalized) if b.strip()]
    if len(blocks) <= 1 and "\n" in normalized:
        lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]
        if lines:
            return lines
    return blocks


def _chapter_html_body(title: str, text: str, *, include_page_break: bool = False) -> str:
    h2_style = ' style="page-break-before: always;"' if include_page_break else ""
    paras = _split_paragraphs(text)
    if not paras:
        para_html = "<p></p>"
    else:
        para_html = "\n".join(
            f"<p>{html.escape(p).replace(chr(10), '<br/>')}</p>" for p in paras
        )
    return f"<div>\n<h2{h2_style}>{html.escape(title)}</h2>\n{para_html}\n</div>"


def export_book_to_pdf(
    dest_path: Path,
    *,
    title: str,
    author: str,
    chapters: Sequence[tuple[str, str]],
    language: str = "en_us",
) -> Path:
    """Render chapters into a paginated, Unicode/RTL-capable offline PDF file."""
    app = QGuiApplication.instance()
    if app is None:
        raise RuntimeError("PDF export requires an active Qt application instance.")
    if QThread.currentThread() != app.thread():
        raise RuntimeError("PDF export must run on the main Qt GUI thread.")

    dest = Path(dest_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    lang_opt = get_language_option(language)
    dir_attr = "rtl" if lang_opt.is_rtl else "ltr"

    sections = [
        _chapter_html_body(ch_title, ch_text, include_page_break=(i > 0))
        for i, (ch_title, ch_text) in enumerate(chapters)
    ]
    author_html = f'<p class="author">{html.escape(author)}</p>' if author.strip() else ""
    lang_note = f'<p class="meta">{html.escape(lang_opt.label)}</p>'
    doc_html = f"""<!DOCTYPE html>
<html dir="{dir_attr}">
<head>
<meta charset="utf-8"/>
<style>
  body {{
    font-family: {_FONT_STACK};
    font-size: 11.5pt;
    line-height: 1.65;
    color: #161A18;
  }}
  h1.book-title {{
    font-size: 22pt;
    font-weight: 700;
    margin-bottom: 6pt;
    margin-top: 12pt;
  }}
  p.author {{
    font-size: 12pt;
    color: #4B5550;
    margin-top: 0pt;
    margin-bottom: 4pt;
  }}
  p.meta {{
    font-size: 10pt;
    color: #6B7570;
    margin-top: 0pt;
    margin-bottom: 22pt;
  }}
  section.chapter-break {{
    page-break-before: always;
  }}
  h2 {{
    font-size: 15pt;
    font-weight: 700;
    margin-top: 14pt;
    margin-bottom: 10pt;
  }}
  p {{
    margin-top: 0pt;
    margin-bottom: 9pt;
    text-align: {"right" if lang_opt.is_rtl else "left"};
  }}
</style>
</head>
<body dir="{dir_attr}">
  <h1 class="book-title">{html.escape(title or "Untitled Book")}</h1>
  {author_html}
  {lang_note}
  {"".join(sections)}
</body>
</html>"""

    doc = QTextDocument()
    font = QFont("Cambria")
    font.setFamilies(
        [
            "Cambria",
            "Nirmala UI",
            "Microsoft YaHei",
            "Yu Gothic UI",
            "Malgun Gothic",
            "Segoe UI",
            "serif",
        ]
    )
    doc.setDefaultFont(font)
    opt = doc.defaultTextOption()
    opt.setTextDirection(
        Qt.LayoutDirection.RightToLeft
        if lang_opt.is_rtl
        else Qt.LayoutDirection.LeftToRight
    )
    doc.setDefaultTextOption(opt)
    doc.setHtml(doc_html)

    tmp_path: Path | None = None
    writer: QPdfWriter | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dest.parent,
            prefix=".export_",
            suffix=".pdf.tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)

        writer = QPdfWriter(str(tmp_path))
        writer.setTitle(title or "Untitled Book")
        writer.setCreator("Audioworm")
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setPageMargins(QMarginsF(18, 18, 18, 18), QPageLayout.Unit.Millimeter)
        doc.print_(writer)
        writer = None

        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        writer = None
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return dest


def export_book_to_epub(
    dest_path: Path,
    *,
    title: str,
    author: str,
    chapters: Sequence[tuple[str, str]],
    language: str = "en_us",
    cover_path: Path | None = None,
) -> Path:
    """Package chapters into a valid offline EPUB 3 archive at dest_path."""
    if not chapters:
        raise ValueError("Cannot export an EPUB with no chapters.")
    dest = Path(dest_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)

    clean_title = (
        _XML_INVALID_CTRL_RE.sub("", (title or "Untitled Book").strip()) or "Untitled Book"
    )
    clean_author = _XML_INVALID_CTRL_RE.sub("", (author or "").strip()) or "Unknown Author"
    lang_opt = get_language_option(language)
    bcp47 = _to_bcp47(lang_opt.code)
    dir_attr = "rtl" if lang_opt.is_rtl else "ltr"
    book_uuid = f"urn:uuid:{uuid.uuid4()}"
    modified_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    has_cover = bool(cover_path and cover_path.is_file() and cover_path.stat().st_size > 0)
    cover_mime, cover_name = (
        _cover_mime_and_ext(cover_path)
        if has_cover and cover_path is not None
        else ("image/jpeg", "cover.jpg")
    )

    style_css = f"""body {{
  font-family: Georgia, Cambria, serif;
  line-height: 1.65;
  margin: 1.2em;
}}
h1, h2 {{
  line-height: 1.3;
  margin-bottom: 0.8em;
}}
p {{
  margin: 0 0 0.85em 0;
  text-align: {"right" if lang_opt.is_rtl else "left"};
}}
"""

    chapter_meta: list[tuple[str, str]] = [
        (
            f"ch_{idx:03d}.xhtml",
            _XML_INVALID_CTRL_RE.sub("", (ch_title or f"Chapter {idx}").strip())
            or f"Chapter {idx}",
        )
        for idx, (ch_title, _ch_text) in enumerate(chapters, start=1)
    ]

    nav_items = "\n".join(
        f'      <li><a href="{fname}">{_xml_escape(ch_title)}</a></li>'
        for fname, ch_title in chapter_meta
    )
    nav_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{_xml_escape(bcp47)}" lang="{_xml_escape(bcp47)}" dir="{dir_attr}">
<head>
  <meta charset="utf-8"/>
  <title>{_xml_escape(clean_title)}</title>
  <link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body>
  <nav epub:type="toc" id="toc">
    <h1>Contents</h1>
    <ol>
{nav_items}
    </ol>
  </nav>
</body>
</html>
"""

    ncx_points = "\n".join(f"""    <navPoint id="navPoint-{i}" playOrder="{i}">
      <navLabel><text>{_xml_escape(ch_title)}</text></navLabel>
      <content src="{fname}"/>
    </navPoint>""" for i, (fname, ch_title) in enumerate(chapter_meta, start=1))
    toc_ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="{_xml_escape(book_uuid)}"/>
    <meta name="dtb:depth" content="1"/>
  </head>
  <docTitle><text>{_xml_escape(clean_title)}</text></docTitle>
  <navMap>
{ncx_points}
  </navMap>
</ncx>
"""

    manifest_items = [
        '    <item id="style" href="style.css" media-type="text/css"/>',
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
    ]
    if has_cover:
        manifest_items.append(
            f'    <item id="cover-image" href="{cover_name}" media-type="{cover_mime}" properties="cover-image"/>'
        )
    spine_items = []
    for idx, (fname, _) in enumerate(chapter_meta, start=1):
        item_id = f"ch_{idx:03d}"
        manifest_items.append(
            f'    <item id="{item_id}" href="{fname}" media-type="application/xhtml+xml"/>'
        )
        spine_items.append(f'    <itemref idref="{item_id}"/>')

    cover_meta = '\n    <meta name="cover" content="cover-image"/>' if has_cover else ""
    spine_dir_attr = ' page-progression-direction="rtl"' if lang_opt.is_rtl else ""
    content_opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">{_xml_escape(book_uuid)}</dc:identifier>
    <dc:title>{_xml_escape(clean_title)}</dc:title>
    <dc:creator>{_xml_escape(clean_author)}</dc:creator>
    <dc:language>{_xml_escape(bcp47)}</dc:language>
    <meta property="dcterms:modified">{modified_iso}</meta>{cover_meta}
  </metadata>
  <manifest>
{chr(10).join(manifest_items)}
  </manifest>
  <spine toc="ncx"{spine_dir_attr}>
{chr(10).join(spine_items)}
  </spine>
</package>
"""

    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=dest.parent,
            prefix=".export_",
            suffix=".epub.tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)

        with zipfile.ZipFile(tmp_path, "w") as zf:
            # EPUB OCF spec requires mimetype as the very first uncompressed entry
            zf.writestr(
                "mimetype",
                b"application/epub+zip",
                compress_type=zipfile.ZIP_STORED,
            )
            zf.writestr(
                "META-INF/container.xml",
                container_xml.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/style.css",
                style_css.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/nav.xhtml",
                nav_xhtml.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/toc.ncx",
                toc_ncx.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            zf.writestr(
                "OEBPS/content.opf",
                content_opf.encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
            )
            if has_cover and cover_path is not None:
                zf.write(
                    cover_path,
                    f"OEBPS/{cover_name}",
                    compress_type=zipfile.ZIP_STORED,
                )
            for (fname, safe_ch_title), (_raw_t, ch_text) in zip(
                chapter_meta, chapters, strict=True
            ):
                paras = _split_paragraphs(ch_text)
                body_ps = (
                    "\n".join(
                        f"  <p>{_xml_escape(p).replace(chr(10), '<br/>')}</p>"
                        for p in paras
                    )
                    or "  <p></p>"
                )
                xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{_xml_escape(bcp47)}" lang="{_xml_escape(bcp47)}" dir="{dir_attr}">
<head>
  <meta charset="utf-8"/>
  <title>{_xml_escape(safe_ch_title)}</title>
  <link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body dir="{dir_attr}">
  <h1>{_xml_escape(safe_ch_title)}</h1>
{body_ps}
</body>
</html>
"""
                zf.writestr(
                    f"OEBPS/{fname}",
                    xhtml.encode("utf-8"),
                    compress_type=zipfile.ZIP_DEFLATED,
                )

        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return dest
