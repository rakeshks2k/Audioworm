"""Isolated EPUB (2 & 3) extraction, HTML-to-text cleanup, and cover discovery."""

from __future__ import annotations

import multiprocessing
import posixpath
import re
import threading
import urllib.parse
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from app.core.chapters import (
    EditableChapter,
    _is_front_matter_noise,
    count_words,
    detect_chapters,
)
from app.core.languages import language_from_bcp47
from app.core.pdf_import import normalize_extracted_line
from app.core.security import (
    EPUB_TIMEOUT_SEC,
    MAX_EPUB_BYTES,
    MAX_EPUB_CHARS,
    MAX_EPUB_ENTRIES,
    MAX_EPUB_ENTRY_BYTES,
    MAX_EPUB_UNCOMPRESSED_BYTES,
    MAX_IMAGE_BYTES,
    install_no_network_guard,
)

_FONT_EXTENSIONS = frozenset({".ttf", ".otf", ".woff", ".woff2", ".eot"})
_IMAGE_REF_RE = re.compile(
    r"""(?:src|xlink:href|href)\s*=\s*["']([^"']+\.(?:jpe?g|png|webp|gif))["']""",
    re.IGNORECASE,
)

_SKIP_TAGS = frozenset({"head", "script", "style", "svg", "noscript", "rt", "rp"})
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "caption",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)
_HEADING_TAGS = frozenset({"h1", "h2", "h3"})


class EpubImportError(Exception):
    """Safe, user-facing EPUB import failure carrying an error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ExtractedEpub:
    """Validated, cleaned output from isolated EPUB import."""

    title: str
    author: str
    language: str | None
    chapters: list[EditableChapter]
    cover_bytes: bytes | None


@dataclass(frozen=True)
class _ManifestItem:
    item_id: str
    zip_path: str
    media_type: str
    properties: frozenset[str]


@dataclass(frozen=True)
class _TocEntry:
    title: str
    zip_path: str
    fragment: str


@dataclass(frozen=True)
class _SpineDocument:
    zip_path: str
    linear: bool
    paragraphs: list[str]
    anchors: dict[str, int]
    heading_title: str


def validate_epub_path(epub_path: Path) -> None:
    """Validate extension, file size, and ZIP magic bytes before opening archive."""
    if not epub_path.is_file():
        raise EpubImportError("corrupt")
    if epub_path.suffix.lower() != ".epub":
        raise EpubImportError("not_an_epub")
    size = epub_path.stat().st_size
    if size <= 0:
        raise EpubImportError("corrupt")
    if size > MAX_EPUB_BYTES:
        raise EpubImportError("too_large")
    with epub_path.open("rb") as handle:
        header = handle.read(4)
    if header not in (b"PK\x03\x04", b"PK\x05\x06"):
        raise EpubImportError("invalid_magic")


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    if ":" in tag:
        return tag.rsplit(":", 1)[1].lower()
    return tag.lower()


def _normalize_zip_member(raw_name: str) -> str | None:
    if "\x00" in raw_name:
        return None
    cleaned = raw_name.replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or ":" in cleaned.split("/", 1)[0]:
        return None
    norm = posixpath.normpath(cleaned)
    if norm in (".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None
    return norm


def _resolve_zip_path(base_dir: str, href: str) -> tuple[str, str]:
    """Resolve an OPF/TOC relative href (possibly URL-encoded with #fragment)."""
    raw_path, _, fragment = href.partition("#")
    decoded = urllib.parse.unquote(raw_path.strip())
    if not decoded:
        return "", urllib.parse.unquote(fragment.strip())
    joined = posixpath.join(base_dir, decoded) if base_dir else decoded
    norm = _normalize_zip_member(joined)
    if norm is None:
        return "", ""
    return norm, urllib.parse.unquote(fragment.strip())


_DISPLAY_NONE_RE = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


_MAX_XML_DEPTH = 128


def _parse_xml(raw_bytes: bytes) -> ET.Element:
    """Parse XML strictly using Expat, forbidding internal DTDs, entities, and external refs.

    Encoding-independent (blocks BOM-less UTF-16/UTF-32 entity declarations as well as UTF-8)
    while still allowing standard EPUB 2 PUBLIC DOCTYPE headers with no internal subset.
    """
    parser = expat.ParserCreate(namespace_separator="}")
    tb = ET.TreeBuilder()
    depth = 0

    def _forbid(*_args: Any, **_kwargs: Any) -> Any:
        raise EpubImportError("corrupt")

    def _check_doctype(
        _name: str, _sysid: str | None, _pubid: str | None, has_internal_subset: int
    ) -> None:
        if has_internal_subset:
            raise EpubImportError("corrupt")

    def _start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > _MAX_XML_DEPTH:
            raise EpubImportError("corrupt")
        if "}" in tag:
            uri, local = tag.rsplit("}", 1)
            tag = f"{{{uri}}}{local}"
        norm_attrs: dict[str, str] = {}
        for k, v in attrs.items():
            if "}" in k:
                uri, local = k.rsplit("}", 1)
                k = f"{{{uri}}}{local}"
            norm_attrs[k] = v
        tb.start(tag, norm_attrs)

    def _end(tag: str) -> None:
        nonlocal depth
        depth = max(0, depth - 1)
        if "}" in tag:
            uri, local = tag.rsplit("}", 1)
            tag = f"{{{uri}}}{local}"
        tb.end(tag)

    parser.StartDoctypeDeclHandler = _check_doctype
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.NotationDeclHandler = _forbid
    parser.ExternalEntityRefHandler = lambda *_args: 0
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = tb.data
    try:
        parser.Parse(raw_bytes, True)
        root = tb.close()
    except EpubImportError:
        raise
    except (expat.ExpatError, ET.ParseError, ValueError) as exc:
        raise EpubImportError("corrupt") from exc
    if root is None:
        raise EpubImportError("corrupt")
    return root


def _decode_text(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("cp1252", errors="replace")


class _EpubArchive:
    """Bounds-checked reader over a ZIP-backed EPUB archive."""

    def __init__(self, zf: zipfile.ZipFile) -> None:
        self._zf = zf
        self._total_read = 0
        self._entries: dict[str, zipfile.ZipInfo] = {}
        self._entries_lower: dict[str, zipfile.ZipInfo] = {}

        infos = zf.infolist()
        if len(infos) > MAX_EPUB_ENTRIES:
            raise EpubImportError("too_large")

        for info in infos:
            if info.is_dir():
                continue
            norm = _normalize_zip_member(info.filename)
            if norm is None:
                raise EpubImportError("corrupt")
            self._entries[norm] = info
            self._entries_lower.setdefault(norm.lower(), info)

    def has_entry(self, path: str) -> bool:
        norm = _normalize_zip_member(path)
        if norm is None:
            return False
        return norm in self._entries or norm.lower() in self._entries_lower

    def read_bytes(self, path: str, max_bytes: int | None = None) -> bytes:
        limit = MAX_EPUB_ENTRY_BYTES if max_bytes is None else max_bytes
        norm = _normalize_zip_member(path)
        if norm is None:
            raise EpubImportError("corrupt")
        info = self._entries.get(norm) or self._entries_lower.get(norm.lower())
        if info is None:
            raise FileNotFoundError(norm)
        if info.file_size > limit:
            raise EpubImportError("too_large")
        if self._total_read + info.file_size > MAX_EPUB_UNCOMPRESSED_BYTES:
            raise EpubImportError("too_large")

        remaining_budget = MAX_EPUB_UNCOMPRESSED_BYTES - self._total_read
        read_limit = min(limit, remaining_budget)
        if read_limit < 0:
            raise EpubImportError("too_large")
        with self._zf.open(info, "r") as handle:
            data = handle.read(read_limit + 1)
        if len(data) > read_limit:
            raise EpubImportError("too_large")
        self._total_read += len(data)
        return data


class _HtmlTextExtractor(HTMLParser):
    """Block- and fragment-aware XHTML/HTML to paragraph-list extractor."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self.anchors: dict[str, int] = {}
        self.heading_title: str = ""
        self._buf: list[str] = []
        self._buf_has_text = False
        self._skip_depth = 0
        self._hidden_depth = 0
        self._heading_buf: list[str] | None = None
        self._pending_anchors: list[str] = []

    def _flush_paragraph(self) -> None:
        raw = "".join(self._buf)
        self._buf.clear()
        self._buf_has_text = False
        if not raw.strip():
            return
        lines = [normalize_extracted_line(ln) for ln in raw.split("\n")]
        cleaned = "\n".join(ln for ln in lines if ln)
        if not cleaned:
            return
        para_idx = len(self.paragraphs)
        for anchor in self._pending_anchors:
            self.anchors.setdefault(anchor, para_idx)
        self._pending_anchors.clear()
        self.paragraphs.append(cleaned)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if self._skip_depth > 0:
            if t in _SKIP_TAGS:
                self._skip_depth += 1
            return
        if t in _SKIP_TAGS:
            self._skip_depth = 1
            return

        if self._hidden_depth > 0:
            if t not in _VOID_TAGS:
                self._hidden_depth += 1
            return
        if "hidden" in attr_map or (
            "style" in attr_map and _DISPLAY_NONE_RE.search(attr_map["style"])
        ):
            if t not in _VOID_TAGS:
                self._hidden_depth = 1
            return

        if t in _BLOCK_TAGS:
            self._flush_paragraph()

        anchor_id = attr_map.get("id", "").strip()
        if anchor_id:
            if t in _BLOCK_TAGS or not self._buf_has_text:
                self._pending_anchors.append(anchor_id)
            else:
                self.anchors.setdefault(anchor_id, len(self.paragraphs))
        if t == "a":
            anchor_name = attr_map.get("name", "").strip()
            if anchor_name:
                if not self._buf_has_text:
                    self._pending_anchors.append(anchor_name)
                else:
                    self.anchors.setdefault(anchor_name, len(self.paragraphs))

        if t == "br":
            self._buf.append("\n")
        elif t in _HEADING_TAGS and not self.heading_title and self._heading_buf is None:
            self._heading_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t in _SKIP_TAGS:
                self._skip_depth -= 1
            return
        if self._hidden_depth > 0:
            if t not in _VOID_TAGS:
                self._hidden_depth -= 1
            return

        if t in _HEADING_TAGS and self._heading_buf is not None:
            candidate = normalize_extracted_line("".join(self._heading_buf))
            self._heading_buf = None
            if candidate and not self.heading_title:
                self.heading_title = candidate[:120]

        if t in _BLOCK_TAGS:
            self._flush_paragraph()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or self._hidden_depth > 0:
            return
        if self._heading_buf is not None:
            self._heading_buf.append(data)
        self._buf.append(data)
        if not self._buf_has_text and data.strip():
            self._buf_has_text = True

    def finalize(self) -> tuple[list[str], dict[str, int], str]:
        self._flush_paragraph()
        # Any trailing anchors at the very end map to len(paragraphs)
        for anchor in self._pending_anchors:
            self.anchors.setdefault(anchor, len(self.paragraphs))
        self._pending_anchors.clear()
        return self.paragraphs, self.anchors, self.heading_title


class _NavHtmlTocParser(HTMLParser):
    """Extract hierarchical TOC entries from an EPUB 3 nav.xhtml document."""

    def __init__(self, nav_dir: str) -> None:
        super().__init__(convert_charrefs=True)
        self._nav_dir = nav_dir
        self._in_toc_nav = False
        self._nav_depth = 0
        self._fallback_entries: list[tuple[int, str, str]] = []
        self._toc_entries: list[tuple[int, str, str]] = []
        self._in_any_nav = False
        self._any_nav_depth = 0
        self._ol_depth = 0
        self._in_link = False
        self._link_href = ""
        self._link_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "nav":
            epub_type = attr_map.get("epub:type", "") or attr_map.get("role", "")
            tokens = {tok.lower() for tok in epub_type.split()}
            if "toc" in tokens and not self._in_toc_nav and not self._toc_entries:
                self._in_toc_nav = True
                self._nav_depth = 1
                self._ol_depth = 0
                return
            if self._in_toc_nav:
                self._nav_depth += 1
            elif self._in_any_nav:
                self._any_nav_depth += 1
            elif not self._fallback_entries:
                self._in_any_nav = True
                self._any_nav_depth = 1
                self._ol_depth = 0
                return

        if not (self._in_toc_nav or self._in_any_nav):
            return
        if t == "ol":
            self._ol_depth += 1
        elif t == "a":
            self._in_link = True
            self._link_href = attr_map.get("href", "").strip()
            self._link_buf.clear()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "a" and self._in_link:
            self._in_link = False
            label = normalize_extracted_line("".join(self._link_buf))
            self._link_buf.clear()
            if label and self._link_href and not self._link_href.startswith("#"):
                target = self._toc_entries if self._in_toc_nav else self._fallback_entries
                target.append((self._ol_depth, label, self._link_href))
        elif t == "ol" and (self._in_toc_nav or self._in_any_nav):
            self._ol_depth = max(0, self._ol_depth - 1)
        elif t == "nav":
            if self._in_toc_nav:
                self._nav_depth -= 1
                if self._nav_depth <= 0:
                    self._in_toc_nav = False
            elif self._in_any_nav:
                self._any_nav_depth -= 1
                if self._any_nav_depth <= 0:
                    self._in_any_nav = False

    def handle_data(self, data: str) -> None:
        if self._in_link:
            self._link_buf.append(data)

    def entries(self) -> list[_TocEntry]:
        raw = self._toc_entries or self._fallback_entries
        if not raw:
            return []
        min_depth = min(d for d, _, _ in raw)
        top = [(lbl, href) for d, lbl, href in raw if d == min_depth]
        # Promote children if a single wrapper item (e.g. "Contents" / book title) owns sub-chapters
        if len(top) == 1:
            sub = [(lbl, href) for d, lbl, href in raw if d == min_depth + 1]
            if len(sub) >= 2:
                top = sub
        result: list[_TocEntry] = []
        for lbl, href in top:
            zpath, frag = _resolve_zip_path(self._nav_dir, href)
            if zpath:
                result.append(_TocEntry(title=lbl[:120], zip_path=zpath, fragment=frag))
        return result


def _check_drm_encryption(archive: _EpubArchive) -> None:
    if archive.has_entry("META-INF/rights.xml"):
        raise EpubImportError("encrypted")
    if not archive.has_entry("META-INF/encryption.xml"):
        return
    try:
        raw = archive.read_bytes("META-INF/encryption.xml", max_bytes=1024 * 1024)
        root = _parse_xml(raw)
    except EpubImportError:
        raise
    except Exception as exc:
        raise EpubImportError("encrypted") from exc

    for elem in root.iter():
        if _local_name(elem.tag) != "encrypteddata":
            continue
        cipher_uris = [
            sub.attrib.get("URI", "").strip()
            for sub in elem.iter()
            if _local_name(sub.tag) == "cipherreference"
        ]
        if not cipher_uris:
            raise EpubImportError("encrypted")
        for uri in cipher_uris:
            clean = urllib.parse.unquote(uri.split("#", 1)[0]).lower()
            ext = posixpath.splitext(clean)[1]
            if ext not in _FONT_EXTENSIONS:
                raise EpubImportError("encrypted")


def _parse_ncx_toc(raw_bytes: bytes, ncx_dir: str) -> list[_TocEntry]:
    root = _parse_xml(raw_bytes)
    nav_map = next(
        (el for el in root.iter() if _local_name(el.tag) == "navmap"),
        None,
    )
    if nav_map is None:
        return []

    def _extract_navpoint(np: ET.Element) -> _TocEntry | None:
        label = ""
        src = ""
        for child in np:
            lname = _local_name(child.tag)
            if lname == "navlabel":
                text_el = next(
                    (el for el in child.iter() if _local_name(el.tag) == "text"),
                    None,
                )
                if text_el is not None and text_el.text:
                    label = normalize_extracted_line(text_el.text)
            elif lname == "content":
                src = child.attrib.get("src", "").strip()
        if not label or not src:
            return None
        zpath, frag = _resolve_zip_path(ncx_dir, src)
        if not zpath:
            return None
        return _TocEntry(title=label[:120], zip_path=zpath, fragment=frag)

    top_points = [el for el in nav_map if _local_name(el.tag) == "navpoint"]
    if len(top_points) == 1:
        nested = [el for el in top_points[0] if _local_name(el.tag) == "navpoint"]
        if len(nested) >= 2:
            top_points = nested

    entries: list[_TocEntry] = []
    for np in top_points:
        entry = _extract_navpoint(np)
        if entry is not None:
            entries.append(entry)
    return entries


def _has_fewer_words(paragraphs: list[str], limit: int) -> bool:
    total = 0
    for p in paragraphs:
        total += count_words(p)
        if total >= limit:
            return False
    return True


def _extract_cover_bytes(
    archive: _EpubArchive,
    manifest_by_id: dict[str, _ManifestItem],
    cover_meta_id: str,
    spine_docs: list[_SpineDocument],
    raw_html_by_path: dict[str, str],
) -> bytes | None:
    candidate_paths: list[str] = []

    for item in manifest_by_id.values():
        if "cover-image" in item.properties and item.media_type.startswith("image/"):
            candidate_paths.append(item.zip_path)

    if cover_meta_id and cover_meta_id in manifest_by_id:
        item = manifest_by_id[cover_meta_id]
        if item.media_type.startswith("image/"):
            candidate_paths.append(item.zip_path)

    for item in manifest_by_id.values():
        if not item.media_type.startswith("image/"):
            continue
        if (
            "cover" in item.item_id.lower()
            or "cover" in posixpath.basename(item.zip_path).lower()
        ):
            candidate_paths.append(item.zip_path)

    # Fallback: check first spine HTML if it looks like a cover wrapper
    if spine_docs:
        first_path = spine_docs[0].zip_path
        first_html = raw_html_by_path.get(first_path, "")
        if first_html and (
            "cover" in posixpath.basename(first_path).lower()
            or _has_fewer_words(spine_docs[0].paragraphs, 25)
        ):
            first_dir = posixpath.dirname(first_path)
            for match in _IMAGE_REF_RE.finditer(first_html):
                img_path, _ = _resolve_zip_path(first_dir, match.group(1))
                if img_path:
                    candidate_paths.append(img_path)

    seen: set[str] = set()
    for cpath in candidate_paths:
        if cpath in seen:
            continue
        seen.add(cpath)
        try:
            raw = archive.read_bytes(cpath, max_bytes=MAX_IMAGE_BYTES)
            if raw:
                return raw
        except FileNotFoundError, EpubImportError:
            continue
    return None


def _slice_spine_range(
    spine_docs: list[_SpineDocument],
    start_doc: int,
    start_para: int,
    end_doc: int,
    end_para: int | None,
) -> str:
    chunks: list[str] = []
    for idx in range(start_doc, min(end_doc + 1, len(spine_docs))):
        paras = spine_docs[idx].paragraphs
        lo = start_para if idx == start_doc else 0
        hi = end_para if (idx == end_doc and end_para is not None) else len(paras)
        lo = max(0, min(lo, len(paras)))
        hi = max(lo, min(hi, len(paras)))
        if hi > lo:
            chunks.extend(paras[lo:hi])
    return "\n\n".join(p for p in chunks if p.strip())


def _build_chapters_from_epub(
    spine_docs: list[_SpineDocument],
    toc_entries: list[_TocEntry],
    nav_paths: set[str],
) -> list[EditableChapter]:
    path_to_doc_idx = {doc.zip_path: i for i, doc in enumerate(spine_docs)}

    # Resolve TOC entries onto (doc_idx, para_idx) coordinates in reading order
    resolved: list[tuple[int, int, str]] = []
    for entry in toc_entries:
        doc_idx = path_to_doc_idx.get(entry.zip_path)
        if doc_idx is None:
            continue
        doc = spine_docs[doc_idx]
        para_idx = doc.anchors.get(entry.fragment, 0) if entry.fragment else 0
        resolved.append((doc_idx, para_idx, entry.title))

    resolved.sort(key=lambda item: (item[0], item[1]))
    deduped: list[tuple[int, int, str]] = []
    for doc_idx, para_idx, title in resolved:
        if deduped and (doc_idx, para_idx) == (deduped[-1][0], deduped[-1][1]):
            continue
        deduped.append((doc_idx, para_idx, title))

    chapters: list[EditableChapter] = []
    if len(deduped) >= 1:
        first_doc, first_para, _ = deduped[0]
        if first_doc > 0 or first_para > 0:
            intro = _slice_spine_range(spine_docs, 0, 0, first_doc, first_para)
            if intro and not _is_front_matter_noise("Front Matter", intro):
                chapters.append(
                    EditableChapter(
                        title="Introduction",
                        text=intro,
                        word_count=count_words(intro),
                    )
                )

        for i, (s_doc, s_para, title) in enumerate(deduped):
            if i + 1 < len(deduped):
                e_doc, e_para, _ = deduped[i + 1]
            else:
                e_doc, e_para = len(spine_docs) - 1, None
            body = _slice_spine_range(spine_docs, s_doc, s_para, e_doc, e_para)
            if not body or _is_front_matter_noise(title, body):
                continue
            chapters.append(
                EditableChapter(
                    title=title[:120] or f"Part {len(chapters) + 1}",
                    text=body,
                    word_count=count_words(body),
                )
            )

    if chapters:
        return chapters

    # Fallback when TOC is absent or unusable: use spine documents or heading detection
    narrative_docs = [
        doc for doc in spine_docs if doc.zip_path not in nav_paths and doc.paragraphs
    ]
    if not narrative_docs:
        narrative_docs = [doc for doc in spine_docs if doc.paragraphs]

    if len(narrative_docs) <= 2:
        combined = ["\n\n".join(doc.paragraphs) for doc in narrative_docs if doc.paragraphs]
        detected = detect_chapters(combined)
        if detected:
            return detected

    fallback: list[EditableChapter] = []
    for doc in narrative_docs:
        text = "\n\n".join(doc.paragraphs).strip()
        if not text:
            continue
        title = doc.heading_title or f"Part {len(fallback) + 1}"
        if _is_front_matter_noise(title, text) and len(narrative_docs) > 1:
            continue
        fallback.append(
            EditableChapter(
                title=title[:120],
                text=text,
                word_count=count_words(text),
            )
        )
    return fallback


def _parse_epub_sync(epub_path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(epub_path, "r") as zf:
        archive = _EpubArchive(zf)
        _check_drm_encryption(archive)

        try:
            container_raw = archive.read_bytes(
                "META-INF/container.xml", max_bytes=1024 * 1024
            )
        except FileNotFoundError as exc:
            raise EpubImportError("corrupt") from exc

        container_root = _parse_xml(container_raw)
        opf_path = ""
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path", "").strip()
                if candidate:
                    norm = _normalize_zip_member(candidate)
                    if norm is None:
                        raise EpubImportError("corrupt")
                    opf_path = norm
                    break
        if not opf_path:
            raise EpubImportError("corrupt")

        try:
            opf_raw = archive.read_bytes(opf_path, max_bytes=4 * 1024 * 1024)
        except FileNotFoundError as exc:
            raise EpubImportError("corrupt") from exc

        opf_root = _parse_xml(opf_raw)
        opf_dir = posixpath.dirname(opf_path)

        raw_title = ""
        creators: list[str] = []
        raw_language = ""
        cover_meta_id = ""
        manifest_by_id: dict[str, _ManifestItem] = {}
        spine_refs: list[tuple[str, bool]] = []
        spine_toc_id = ""

        for elem in opf_root:
            lname = _local_name(elem.tag)
            if lname == "metadata":
                for meta in elem.iter():
                    mlname = _local_name(meta.tag)
                    if mlname == "title" and not raw_title and (meta.text or "").strip():
                        raw_title = meta.text.strip()  # type: ignore[union-attr]
                    elif mlname == "creator" and (meta.text or "").strip():
                        creators.append(meta.text.strip())  # type: ignore[union-attr]
                    elif (
                        mlname == "language"
                        and not raw_language
                        and (meta.text or "").strip()
                    ):
                        raw_language = meta.text.strip()  # type: ignore[union-attr]
                    elif mlname == "meta":
                        mname = meta.attrib.get("name", "").strip().lower()
                        mcontent = meta.attrib.get("content", "").strip()
                        if mname == "cover" and mcontent and not cover_meta_id:
                            cover_meta_id = mcontent
                        elif mcontent.lower() == "cover" and mname and not cover_meta_id:
                            cover_meta_id = mname
            elif lname == "manifest":
                for item in elem:
                    if _local_name(item.tag) != "item":
                        continue
                    iid = item.attrib.get("id", "").strip()
                    href = item.attrib.get("href", "").strip()
                    mtype = item.attrib.get("media-type", "").strip().lower()
                    props = frozenset(
                        p.lower() for p in item.attrib.get("properties", "").split() if p
                    )
                    if not iid or not href:
                        continue
                    zpath, _ = _resolve_zip_path(opf_dir, href)
                    if zpath:
                        manifest_by_id[iid] = _ManifestItem(
                            item_id=iid,
                            zip_path=zpath,
                            media_type=mtype,
                            properties=props,
                        )
            elif lname == "spine":
                spine_toc_id = elem.attrib.get("toc", "").strip()
                for ref in elem:
                    if _local_name(ref.tag) != "itemref":
                        continue
                    idref = ref.attrib.get("idref", "").strip()
                    linear = ref.attrib.get("linear", "yes").strip().lower() != "no"
                    if idref:
                        spine_refs.append((idref, linear))

        if not spine_refs:
            raise EpubImportError("corrupt")

        nav_paths = {
            item.zip_path for item in manifest_by_id.values() if "nav" in item.properties
        }

        spine_docs: list[_SpineDocument] = []
        raw_html_by_path: dict[str, str] = {}
        total_chars = 0
        for idref, linear in spine_refs:
            mitem = manifest_by_id.get(idref)
            if mitem is None or mitem.zip_path in nav_paths:
                continue
            if "html" not in mitem.media_type and not mitem.zip_path.lower().endswith(
                (".xhtml", ".html", ".htm")
            ):
                continue
            try:
                raw_doc = archive.read_bytes(mitem.zip_path)
            except FileNotFoundError:
                continue
            text_html = _decode_text(raw_doc)
            if len(spine_docs) == 0:
                raw_html_by_path[mitem.zip_path] = text_html
            parser = _HtmlTextExtractor()
            parser.feed(text_html)
            parser.close()
            paras, anchors, heading = parser.finalize()
            doc_chars = sum(len(p) for p in paras)
            total_chars += doc_chars
            if total_chars > MAX_EPUB_CHARS:
                raise EpubImportError("text_limit")
            spine_docs.append(
                _SpineDocument(
                    zip_path=mitem.zip_path,
                    linear=linear,
                    paragraphs=paras,
                    anchors=anchors,
                    heading_title=heading,
                )
            )

        alnum_count = 0
        for doc in spine_docs:
            for p in doc.paragraphs:
                for ch in p:
                    if ch.isalnum():
                        alnum_count += 1
                        if alnum_count >= 50:
                            break
                if alnum_count >= 50:
                    break
            if alnum_count >= 50:
                break
        if alnum_count < 50:
            raise EpubImportError("no_text")

        toc_entries: list[_TocEntry] = []
        for item in manifest_by_id.values():
            if "nav" in item.properties:
                try:
                    nav_raw = archive.read_bytes(item.zip_path)
                    nav_parser = _NavHtmlTocParser(posixpath.dirname(item.zip_path))
                    nav_parser.feed(_decode_text(nav_raw))
                    nav_parser.close()
                    toc_entries = nav_parser.entries()
                except FileNotFoundError, EpubImportError:
                    toc_entries = []
                if toc_entries:
                    break

        if not toc_entries:
            ncx_item = manifest_by_id.get(spine_toc_id) if spine_toc_id else None
            if ncx_item is None:
                ncx_item = next(
                    (
                        item
                        for item in manifest_by_id.values()
                        if item.media_type == "application/x-dtbncx+xml"
                        or item.zip_path.lower().endswith(".ncx")
                    ),
                    None,
                )
            if ncx_item is not None:
                try:
                    ncx_raw = archive.read_bytes(ncx_item.zip_path)
                    toc_entries = _parse_ncx_toc(
                        ncx_raw, posixpath.dirname(ncx_item.zip_path)
                    )
                except FileNotFoundError, EpubImportError:
                    toc_entries = []

        chapters = _build_chapters_from_epub(spine_docs, toc_entries, nav_paths)
        if not chapters:
            raise EpubImportError("no_text")

        cover_bytes = _extract_cover_bytes(
            archive, manifest_by_id, cover_meta_id, spine_docs, raw_html_by_path
        )

        title = normalize_extracted_line(raw_title) or epub_path.stem
        author = normalize_extracted_line(", ".join(creators))
        lang_code = language_from_bcp47(raw_language)

        return {
            "ok": True,
            "title": title[:200],
            "author": author[:200],
            "language": lang_code,
            "chapters": [(ch.title, ch.text, ch.word_count) for ch in chapters],
            "cover_bytes": cover_bytes,
        }


def _epub_worker(epub_path_str: str, result_queue: multiprocessing.Queue[Any]) -> None:
    """Worker process entry point for untrusted EPUB parsing."""
    install_no_network_guard()
    try:
        payload = _parse_epub_sync(Path(epub_path_str))
        result_queue.put(payload)
    except EpubImportError as exc:
        result_queue.put({"ok": False, "error": exc.code})
    except zipfile.BadZipFile, OSError, ValueError:
        result_queue.put({"ok": False, "error": "corrupt"})
    except Exception:
        result_queue.put({"ok": False, "error": "corrupt"})


def extract_epub_isolated(
    epub_path: Path,
    timeout_sec: int = EPUB_TIMEOUT_SEC,
    *,
    cancel_event: threading.Event | None = None,
) -> ExtractedEpub:
    """Validate and extract an EPUB in a separate worker process with a strict timeout."""
    from app.core.worker_pool import IsolatedWorkerError, run_isolated_worker

    validate_epub_path(epub_path)

    try:
        payload = run_isolated_worker(
            _epub_worker,
            (str(epub_path),),
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )
    except IsolatedWorkerError as exc:
        raise EpubImportError(exc.code) from exc

    if not isinstance(payload, dict) or not payload.get("ok"):
        raise EpubImportError(str((payload or {}).get("error", "corrupt")))

    chapters = [
        EditableChapter(title=t, text=txt, word_count=int(wc))
        for t, txt, wc in payload["chapters"]
    ]
    return ExtractedEpub(
        title=str(payload["title"]),
        author=str(payload["author"]),
        language=payload.get("language"),
        chapters=chapters,
        cover_bytes=payload.get("cover_bytes"),
    )
