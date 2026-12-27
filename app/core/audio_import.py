"""Offline M4B and MP3 audiobook importer with chapter, tag, and cover extraction."""

from __future__ import annotations

import os
import re
import shutil
import struct
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from mutagen.mp3 import MP3
from mutagen.mp4 import MP4

from app.core.security import MAX_IMAGE_BYTES, install_no_network_guard, safe_join

AUDIO_PROBE_TIMEOUT_SEC = 60

SUPPORTED_AUDIO_EXTS = frozenset({".m4b", ".mp3"})
COVER_CANDIDATE_NAMES = (
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
)
MAX_AUDIO_IMPORT_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB safety ceiling
DISK_HEADROOM_BYTES = 50 * 1024 * 1024  # 50 MB buffer beyond imported files
COPY_CHUNK_BYTES = 1024 * 1024


class AudioImportError(Exception):
    """Safe, user-facing audiobook import error carrying a short code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class AudiobookChapterDraft:
    """Single editable chapter or track parsed before persisting to SQLite."""

    idx: int
    title: str
    source_file: Path
    start_ms: int
    duration_ms: int


@dataclass(frozen=True)
class ExtractedAudiobook:
    """Parsed metadata, chapters, and raw cover bytes for an imported audiobook."""

    title: str
    author: str
    source_format: str  # "m4b" | "mp3"
    total_duration_ms: int
    total_size_bytes: int
    cover_bytes: bytes | None
    chapters: list[AudiobookChapterDraft]


def _natural_key(text: str) -> tuple[object, ...]:
    parts = re.split(r"(\d+)", text.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)


def _clean_stem_title(stem: str) -> str:
    cleaned = re.sub(r"[_]+", " ", stem).strip()
    cleaned = re.sub(r"^\d{1,3}\s*[-.]\s*", "", cleaned).strip()
    return cleaned or stem.strip() or "Untitled"


def _parse_int_pair_tag(raw: str | None) -> int:
    if not raw:
        return 10**9
    head = str(raw).split("/", 1)[0].strip()
    m = re.match(r"(\d+)", head)
    return int(m.group(1)) if m else 10**9


def _iter_boxes(handle: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    pos = start
    while pos + 8 <= end:
        handle.seek(pos)
        hdr = handle.read(8)
        if len(hdr) < 8:
            break
        size32, box_type = struct.unpack(">I4s", hdr)
        payload_start = pos + 8
        if size32 == 1:
            ext = handle.read(8)
            if len(ext) < 8:
                break
            box_size = struct.unpack(">Q", ext)[0]
            payload_start = pos + 16
        elif size32 == 0:
            box_size = end - pos
        else:
            box_size = size32
        min_size = 16 if size32 == 1 else 8
        if box_size < min_size:
            break
        box_end = min(end, pos + box_size)
        if box_end < payload_start:
            break
        yield box_type, payload_start, box_end
        pos = box_end


def _detect_mp4_drm(path: Path) -> bool:
    """Scan ISO-BMFF container metadata atoms safely for FairPlay / DRM markers."""
    try:
        file_size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(12)
            if len(head) < 8 or head[4:8] != b"ftyp":
                return False

            def _scan_container(start: int, end: int, depth: int) -> bool:
                if depth > 10:
                    return False
                for btype, pstart, pend in _iter_boxes(handle, start, end):
                    if btype in (b"drms", b"sinf", b"schi", b"schm", b"encv", b"enca"):
                        return True
                    if btype in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
                        if _scan_container(pstart, pend, depth + 1):
                            return True
                    elif btype == b"stsd" and pstart + 8 <= pend:
                        # FullBox (4B) + entry_count (4B) precedes sample entry boxes
                        if _scan_container(pstart + 8, pend, depth + 1):
                            return True
                    elif btype in (b"mp4a", b"alac", b"samr") and pstart + 28 <= pend:
                        handle.seek(pstart + 8)
                        ver = int.from_bytes(handle.read(2), "big")
                        skip = 44 if ver == 1 else (64 if ver == 2 else 28)
                        if pstart + skip < pend and _scan_container(
                            pstart + skip, pend, depth + 1
                        ):
                            return True
                return False

            return _scan_container(0, file_size, 0)
    except OSError:
        return False


def _extract_quicktime_chap_chapters(
    path: Path, total_duration_ms: int
) -> list[tuple[int, str]]:
    """Parse QuickTime timed-text chapter track (tref -> chap) when chpl is absent."""
    try:
        file_size = path.stat().st_size
        with path.open("rb") as handle:
            moov_bounds: tuple[int, int] | None = None
            for btype, pstart, pend in _iter_boxes(handle, 0, file_size):
                if btype == b"moov":
                    moov_bounds = (pstart, pend)
                    break
            if moov_bounds is None:
                return []

            chap_ref_ids: set[int] = set()
            tracks: list[dict[str, object]] = []

            for btype, tstart, tend in _iter_boxes(handle, *moov_bounds):
                if btype != b"trak":
                    continue
                track_info: dict[str, object] = {
                    "id": -1,
                    "handler": b"",
                    "timescale": 1000,
                    "stbl": None,
                }
                for cb, cp, ce in _iter_boxes(handle, tstart, tend):
                    if cb == b"tkhd" and cp + 24 <= ce:
                        handle.seek(cp)
                        ver = struct.unpack(">B", handle.read(1))[0]
                        off = cp + (12 if ver == 0 else 20)
                        if off + 4 <= ce:
                            handle.seek(off)
                            track_info["id"] = struct.unpack(">I", handle.read(4))[0]
                    elif cb == b"tref":
                        for rb, rp, re_ in _iter_boxes(handle, cp, ce):
                            if rb == b"chap":
                                handle.seek(rp)
                                read_len = min(re_ - rp, 65536)
                                raw_ids = handle.read(read_len)
                                for (ref_id,) in struct.iter_unpack(
                                    ">I", raw_ids[: (len(raw_ids) // 4) * 4]
                                ):
                                    chap_ref_ids.add(ref_id)
                    elif cb == b"mdia":
                        for mb, mp, me in _iter_boxes(handle, cp, ce):
                            if mb == b"mdhd" and mp + 16 <= me:
                                handle.seek(mp)
                                ver = struct.unpack(">B", handle.read(1))[0]
                                ts_off = mp + (12 if ver == 0 else 20)
                                if ts_off + 4 <= me:
                                    handle.seek(ts_off)
                                    ts = struct.unpack(">I", handle.read(4))[0]
                                    track_info["timescale"] = max(1, ts)
                            elif mb == b"hdlr" and mp + 12 <= me:
                                handle.seek(mp + 8)
                                track_info["handler"] = handle.read(4)
                            elif mb == b"minf":
                                for nb, np_, ne in _iter_boxes(handle, mp, me):
                                    if nb == b"stbl":
                                        track_info["stbl"] = (np_, ne)
                tracks.append(track_info)

            chosen = None
            for tr in tracks:
                if tr["id"] in chap_ref_ids and tr["stbl"] is not None:
                    chosen = tr
                    break
            if chosen is None:
                for tr in tracks:
                    if tr["handler"] in (b"text", b"sbtl") and tr["stbl"] is not None:
                        chosen = tr
                        break
            if chosen is None:
                return []

            stbl_start, stbl_end = chosen["stbl"]  # type: ignore[misc]
            timescale = int(chosen["timescale"])  # type: ignore[arg-type]

            durations: list[int] = []
            sample_sizes: list[int] = []
            chunk_offsets: list[int] = []
            stsc_entries: list[tuple[int, int]] = []  # (first_chunk_1based, spc)

            _MAX_CHAP_ENTRIES = 5000
            for sb, sp, se in _iter_boxes(handle, stbl_start, stbl_end):
                if sb == b"stts" and sp + 8 <= se:
                    handle.seek(sp + 4)
                    cnt = struct.unpack(">I", handle.read(4))[0]
                    avail = max(0, se - (sp + 8))
                    to_read = min(cnt * 8, _MAX_CHAP_ENTRIES * 8, avail)
                    raw_stts = handle.read((to_read // 8) * 8)
                    for scnt, sdelta in struct.iter_unpack(">II", raw_stts):
                        rem = _MAX_CHAP_ENTRIES - len(durations)
                        if rem <= 0:
                            break
                        durations.extend([sdelta] * min(scnt, rem))
                elif sb == b"stsz" and sp + 12 <= se:
                    handle.seek(sp + 4)
                    fixed, cnt = struct.unpack(">II", handle.read(8))
                    if fixed > 0:
                        sample_sizes = [fixed] * min(cnt, _MAX_CHAP_ENTRIES)
                    else:
                        avail = max(0, se - (sp + 12))
                        to_read = min(cnt * 4, _MAX_CHAP_ENTRIES * 4, avail)
                        raw_sz = handle.read((to_read // 4) * 4)
                        sample_sizes = [sz for (sz,) in struct.iter_unpack(">I", raw_sz)]
                elif sb == b"stsc" and sp + 8 <= se:
                    handle.seek(sp + 4)
                    cnt = struct.unpack(">I", handle.read(4))[0]
                    avail = max(0, se - (sp + 8))
                    to_read = min(cnt * 12, _MAX_CHAP_ENTRIES * 12, avail)
                    raw_stsc = handle.read((to_read // 12) * 12)
                    stsc_entries = [
                        (fc, spc) for fc, spc, _sdi in struct.iter_unpack(">III", raw_stsc)
                    ]
                elif sb == b"stco" and sp + 8 <= se:
                    handle.seek(sp + 4)
                    cnt = struct.unpack(">I", handle.read(4))[0]
                    avail = max(0, se - (sp + 8))
                    to_read = min(cnt * 4, _MAX_CHAP_ENTRIES * 4, avail)
                    raw_off = handle.read((to_read // 4) * 4)
                    chunk_offsets = [off for (off,) in struct.iter_unpack(">I", raw_off)]
                elif sb == b"co64" and sp + 8 <= se:
                    handle.seek(sp + 4)
                    cnt = struct.unpack(">I", handle.read(4))[0]
                    avail = max(0, se - (sp + 8))
                    to_read = min(cnt * 8, _MAX_CHAP_ENTRIES * 8, avail)
                    raw_off = handle.read((to_read // 8) * 8)
                    chunk_offsets = [off for (off,) in struct.iter_unpack(">Q", raw_off)]

            if not sample_sizes or not chunk_offsets:
                return []

            # Expand chunk -> sample offsets cleanly
            n_samples = len(sample_sizes)
            sample_offsets: list[int] = []
            if not stsc_entries:
                stsc_entries = [(1, 1)]
            n_chunks = len(chunk_offsets)
            stsc_idx = 0
            for chunk_i in range(n_chunks):
                chunk_1based = chunk_i + 1
                while (
                    stsc_idx + 1 < len(stsc_entries)
                    and stsc_entries[stsc_idx + 1][0] <= chunk_1based
                ):
                    stsc_idx += 1
                spc = max(1, stsc_entries[stsc_idx][1])
                cur_off = chunk_offsets[chunk_i]
                for _ in range(spc):
                    if len(sample_offsets) >= n_samples:
                        break
                    s_idx = len(sample_offsets)
                    sample_offsets.append(cur_off)
                    cur_off += sample_sizes[s_idx]

            results: list[tuple[int, str]] = []
            elapsed_ts = 0
            for idx in range(min(len(sample_offsets), len(sample_sizes))):
                sz = sample_sizes[idx]
                start_ms = int(round((elapsed_ts / timescale) * 1000))
                if idx < len(durations):
                    elapsed_ts += durations[idx]
                if sz < 2 or sz > 4096:
                    continue
                handle.seek(sample_offsets[idx])
                raw = handle.read(sz)
                if len(raw) < 2:
                    continue
                txt_len = struct.unpack(">H", raw[:2])[0]
                txt_bytes = raw[2 : 2 + min(txt_len, len(raw) - 2)]
                if txt_bytes.startswith((b"\xfe\xff", b"\xff\xfe")):
                    title = txt_bytes.decode("utf-16", errors="ignore").strip()
                else:
                    title = txt_bytes.decode("utf-8", errors="ignore").strip()
                if title:
                    clamped_ms = (
                        min(total_duration_ms, max(0, start_ms))
                        if total_duration_ms > 0
                        else max(0, start_ms)
                    )
                    results.append((clamped_ms, title))
            return results
    except Exception:
        return []


def _normalize_chapter_spans(
    raw_starts: list[tuple[int, str]],
    source_file: Path,
    total_duration_ms: int,
    fallback_title: str,
) -> list[AudiobookChapterDraft]:
    if not raw_starts:
        return [
            AudiobookChapterDraft(
                idx=0,
                title=fallback_title or "Full Audiobook",
                source_file=source_file,
                start_ms=0,
                duration_ms=max(1, total_duration_ms),
            )
        ]

    ordered = sorted(raw_starts, key=lambda x: x[0])
    # Deduplicate timestamps within 20ms
    deduped: list[tuple[int, str]] = []
    for st_ms, ch_title in ordered:
        clamped = max(0, min(total_duration_ms, st_ms))
        if deduped and abs(clamped - deduped[-1][0]) < 20:
            continue
        deduped.append((clamped, ch_title.strip() or f"Chapter {len(deduped) + 1}"))

    drafts: list[AudiobookChapterDraft] = []
    for idx, (st_ms, ch_title) in enumerate(deduped):
        next_ms = deduped[idx + 1][0] if idx + 1 < len(deduped) else total_duration_ms
        dur = next_ms - st_ms
        if dur < 50 and total_duration_ms > 0:
            continue
        drafts.append(
            AudiobookChapterDraft(
                idx=len(drafts),
                title=ch_title,
                source_file=source_file,
                start_ms=st_ms,
                duration_ms=max(1, dur),
            )
        )
    if not drafts:
        return [
            AudiobookChapterDraft(
                idx=0,
                title=fallback_title or "Full Audiobook",
                source_file=source_file,
                start_ms=0,
                duration_ms=max(1, total_duration_ms),
            )
        ]
    return drafts


def _find_folder_cover(folder: Path) -> bytes | None:
    if not folder.is_dir():
        return None
    try:
        folder_resolved = folder.resolve()
    except OSError:
        return None
    for cand in COVER_CANDIDATE_NAMES:
        p = folder / cand
        try:
            if p.is_symlink() or not p.is_file():
                continue
            resolved = p.resolve()
            if resolved.parent != folder_resolved:
                continue
            if 0 < resolved.stat().st_size <= MAX_IMAGE_BYTES:
                return resolved.read_bytes()
        except OSError:
            continue
    return None


def _probe_m4b(path: Path) -> ExtractedAudiobook:
    if _detect_mp4_drm(path):
        raise AudioImportError(
            "drm_protected",
            "This M4B audiobook is copy-protected (DRM) and cannot be played offline.",
        )
    try:
        mp4 = MP4(str(path))
    except Exception as exc:
        raise AudioImportError(
            "corrupt", f"Could not read M4B audiobook metadata: {path.name}"
        ) from exc

    total_ms = int(round(float(getattr(mp4.info, "length", 0.0) or 0.0) * 1000))
    if total_ms <= 0:
        raise AudioImportError(
            "corrupt", f"Audiobook has no readable audio duration: {path.name}"
        )

    tags = mp4.tags or {}

    def _tag_str(*keys: str) -> str:
        for k in keys:
            val = tags.get(k)
            if val:
                first = val[0] if isinstance(val, (list, tuple)) else val
                text = str(first).strip()
                if text:
                    return text
        return ""

    title = _tag_str("\xa9alb", "\xa9nam") or _clean_stem_title(path.stem)
    author = _tag_str("aART", "\xa9ART")

    cover_bytes: bytes | None = None
    covr = tags.get("covr")
    if covr and len(covr) > 0:
        raw = bytes(covr[0])
        if 0 < len(raw) <= MAX_IMAGE_BYTES:
            cover_bytes = raw
    if cover_bytes is None:
        cover_bytes = _find_folder_cover(path.parent)

    raw_chapters: list[tuple[int, str]] = []
    if mp4.chapters:
        for idx, ch in enumerate(mp4.chapters):
            st_ms = int(round(float(getattr(ch, "start", 0.0) or 0.0) * 1000))
            ctitle = str(getattr(ch, "title", "") or "").strip() or f"Chapter {idx + 1}"
            raw_chapters.append((st_ms, ctitle))

    if not raw_chapters:
        raw_chapters = _extract_quicktime_chap_chapters(path, total_ms)

    chapters = _normalize_chapter_spans(raw_chapters, path, total_ms, title)
    return ExtractedAudiobook(
        title=title,
        author=author,
        source_format="m4b",
        total_duration_ms=total_ms,
        total_size_bytes=path.stat().st_size,
        cover_bytes=cover_bytes,
        chapters=chapters,
    )


def _extract_id3_tag(mp3: MP3, *keys: str) -> str:
    if not mp3.tags:
        return ""
    for k in keys:
        frame = mp3.tags.get(k)
        if frame is not None:
            txt = (
                str(frame.text[0]).strip()
                if getattr(frame, "text", None)
                else str(frame).strip()
            )
            if txt:
                return txt
    return ""


def _extract_id3_cover(mp3: MP3) -> bytes | None:
    if not mp3.tags:
        return None
    for key, frame in mp3.tags.items():
        if key.startswith("APIC"):
            data = getattr(frame, "data", b"") or b""
            if 0 < len(data) <= MAX_IMAGE_BYTES:
                return bytes(data)
    return None


def _probe_mp3_files(files: list[Path]) -> ExtractedAudiobook:
    # Store lightweight metadata tuples instead of keeping every MP3/APIC object in RAM
    parsed_items: list[tuple[tuple[object, ...], Path, int, str, str, str, str]] = []
    total_size = 0
    cover_bytes: bytes | None = None
    first_single_chaps: list[tuple[int, str]] = []
    is_single = len(files) == 1

    for p in files:
        try:
            mp3 = MP3(str(p))
        except Exception as exc:
            raise AudioImportError(
                "corrupt", f"Could not read MP3 audio file: {p.name}"
            ) from exc
        dur_ms = int(round(float(getattr(mp3.info, "length", 0.0) or 0.0) * 1000))
        if dur_ms <= 0:
            raise AudioImportError(
                "corrupt", f"MP3 file has no readable audio duration: {p.name}"
            )
        total_size += p.stat().st_size
        disc = _parse_int_pair_tag(_extract_id3_tag(mp3, "TPOS"))
        track = _parse_int_pair_tag(_extract_id3_tag(mp3, "TRCK"))
        sort_k = (disc, track, _natural_key(p.stem))
        album_tag = _extract_id3_tag(mp3, "TALB")
        title_tag = _extract_id3_tag(mp3, "TIT2")
        author_tag = _extract_id3_tag(mp3, "TPE2", "TPE1")
        if cover_bytes is None:
            cover_bytes = _extract_id3_cover(mp3)
        if is_single and mp3.tags:
            for k, frame in mp3.tags.items():
                if k.startswith("CHAP:"):
                    st_ms = int(getattr(frame, "start_time", 0) or 0)
                    sub_title = ""
                    sub_frames = getattr(frame, "sub_frames", {}) or {}
                    if "TIT2" in sub_frames:
                        sub_title = str(sub_frames["TIT2"]).strip()
                    first_single_chaps.append(
                        (st_ms, sub_title or f"Chapter {len(first_single_chaps) + 1}")
                    )
        parsed_items.append((sort_k, p, dur_ms, album_tag, title_tag, author_tag, ""))
        del mp3

    parsed_items.sort(key=lambda item: item[0])

    _sk0, first_path, first_dur_ms, first_album, first_title, first_author, _ = (
        parsed_items[0]
    )

    if is_single:
        book_title = first_album or first_title or _clean_stem_title(first_path.stem)
    else:
        book_title = first_album or _clean_stem_title(first_path.parent.name)
        if not book_title or book_title.lower() in ("downloads", "desktop", "music"):
            book_title = _clean_stem_title(first_path.stem)

    author = first_author

    if cover_bytes is None:
        cover_bytes = _find_folder_cover(first_path.parent)

    chapters: list[AudiobookChapterDraft] = []
    if is_single:
        chapters = _normalize_chapter_spans(
            first_single_chaps, first_path, first_dur_ms, book_title
        )
        total_duration_ms = first_dur_ms
    else:
        total_duration_ms = 0
        for idx, (_sk, p, dur_ms, _alb, title_tag, _auth, _unused) in enumerate(
            parsed_items
        ):
            ch_title = title_tag or _clean_stem_title(p.stem)
            chapters.append(
                AudiobookChapterDraft(
                    idx=idx,
                    title=ch_title,
                    source_file=p,
                    start_ms=0,
                    duration_ms=dur_ms,
                )
            )
            total_duration_ms += dur_ms

    return ExtractedAudiobook(
        title=book_title,
        author=author,
        source_format="mp3",
        total_duration_ms=total_duration_ms,
        total_size_bytes=total_size,
        cover_bytes=cover_bytes,
        chapters=chapters,
    )


def expand_audio_inputs(paths: Sequence[Path]) -> list[Path]:
    """Expand files/folders into validated .m4b / .mp3 file paths."""
    collected: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            raise AudioImportError("missing", f"File or folder not found: {p.name}")
        if p.is_dir():
            dir_m4bs: list[Path] = []
            dir_mp3s: list[Path] = []

            def _scan_dir(folder: Path, depth: int) -> None:
                entries = sorted(folder.iterdir(), key=lambda x: _natural_key(x.name))
                for c in entries:
                    if c.is_symlink():
                        continue
                    if c.is_dir() and depth < 2:
                        _scan_dir(c, depth + 1)
                        continue
                    if not c.is_file():
                        continue
                    suf = c.suffix.lower()
                    if suf == ".mp3":
                        dir_mp3s.append(c)
                    elif suf == ".m4b":
                        dir_m4bs.append(c)

            _scan_dir(p, 0)
            dir_mp3s.sort(key=lambda x: _natural_key(str(x.relative_to(p))))
            dir_m4bs.sort(key=lambda x: _natural_key(str(x.relative_to(p))))
            if dir_mp3s and dir_m4bs:
                raise AudioImportError(
                    "mixed_formats",
                    "Selected folder contains both .m4b and .mp3 files. Import one .m4b file or select .mp3 files.",
                )
            if dir_mp3s:
                collected.extend(dir_mp3s)
            elif len(dir_m4bs) > 1:
                raise AudioImportError(
                    "mixed_formats",
                    "Selected folder contains multiple .m4b files. Import one .m4b file at a time.",
                )
            elif dir_m4bs:
                collected.append(dir_m4bs[0])
            else:
                raise AudioImportError(
                    "empty",
                    "Selected folder contains no .m4b or .mp3 audiobook files.",
                )
        elif p.is_file():
            ext = p.suffix.lower()
            if ext not in SUPPORTED_AUDIO_EXTS:
                raise AudioImportError(
                    "unsupported",
                    f"Unsupported audio format '{ext}'. Choose .m4b or .mp3 files.",
                )
            if p.stat().st_size <= 0:
                raise AudioImportError("empty", f"Audio file is empty: {p.name}")
            collected.append(p)

    # Deduplicate preserving order
    unique: list[Path] = []
    seen: set[Path] = set()
    for item in collected:
        resolved = item.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)

    if not unique:
        raise AudioImportError("empty", "No audiobook files selected.")
    return unique


def probe_audiobook_sources(paths: Sequence[Path]) -> ExtractedAudiobook:
    """Validate and parse one M4B or one/more MP3 files into chapters and metadata."""
    files = expand_audio_inputs(paths)
    exts = {p.suffix.lower() for p in files}
    if ".m4b" in exts:
        if len(files) > 1:
            raise AudioImportError(
                "mixed_formats",
                "Import one .m4b file at a time, or select a set of .mp3 files.",
            )
        total_size = files[0].stat().st_size
        if total_size > MAX_AUDIO_IMPORT_BYTES:
            raise AudioImportError(
                "too_large", "This audiobook exceeds the 4 GB import limit."
            )
        return _probe_m4b(files[0])

    total_size = sum(f.stat().st_size for f in files)
    if total_size > MAX_AUDIO_IMPORT_BYTES:
        raise AudioImportError(
            "too_large", "Selected MP3 files exceed the 4 GB total import limit."
        )
    return _probe_mp3_files(files)


def _audio_probe_worker(path_strs: list[str], result_queue: object) -> None:
    """Spawned worker process entry point for untrusted M4B/MP3 probing."""
    install_no_network_guard()
    try:
        extracted = probe_audiobook_sources([Path(p) for p in path_strs])
        result_queue.put({"ok": True, "extracted": extracted})  # type: ignore[attr-defined]
    except AudioImportError as exc:
        result_queue.put({"ok": False, "code": exc.code, "detail": str(exc)})  # type: ignore[attr-defined]
    except Exception:
        result_queue.put(  # type: ignore[attr-defined]
            {
                "ok": False,
                "code": "corrupt",
                "detail": "Audioworm could not read the selected audiobook files.",
            }
        )


def probe_audiobook_sources_isolated(
    paths: Sequence[Path],
    timeout_sec: int = AUDIO_PROBE_TIMEOUT_SEC,
    *,
    cancel_event: threading.Event | None = None,
) -> ExtractedAudiobook:
    """Probe M4B/MP3 sources in an isolated spawned worker process with strict timeout."""
    from app.core.worker_pool import IsolatedWorkerError, run_isolated_worker

    raw_strs = [str(Path(p)) for p in paths]
    try:
        payload = run_isolated_worker(
            _audio_probe_worker,
            (raw_strs,),
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )
    except IsolatedWorkerError as exc:
        if exc.code == "timeout":
            raise AudioImportError(
                "timeout",
                "Timed out while reading the selected audiobook files.",
            ) from exc
        if exc.code == "cancelled":
            raise AudioImportError("cancelled", "Audiobook import was cancelled.") from exc
        raise AudioImportError(
            "corrupt", "Audioworm could not read the selected audiobook files."
        ) from exc

    if not isinstance(payload, dict) or not payload.get("ok"):
        code = str((payload or {}).get("code", "corrupt"))
        detail = str(
            (payload or {}).get(
                "detail", "Audioworm could not read the selected audiobook files."
            )
        )
        raise AudioImportError(code, detail)

    extracted = payload.get("extracted")
    if not isinstance(extracted, ExtractedAudiobook):
        raise AudioImportError(
            "corrupt", "Audioworm could not read the selected audiobook files."
        )
    return extracted


def copy_audiobook_files(
    chapters: Sequence[AudiobookChapterDraft],
    dest_audio_dir: Path,
    progress_cb: Callable[[int, int], None] | None = None,
) -> list[tuple[str, Path, int, int]]:
    """Stream-copy unique source audio files safely into book audio directory."""
    if not chapters:
        raise AudioImportError("empty", "Book must contain at least one chapter.")

    dest_audio_dir.mkdir(parents=True, exist_ok=True)
    unique_sources: list[Path] = []
    seen_sources: set[Path] = set()
    total_bytes = 0
    for ch in chapters:
        src = ch.source_file.resolve()
        if src not in seen_sources:
            seen_sources.add(src)
            unique_sources.append(src)
            total_bytes += src.stat().st_size

    free_bytes = shutil.disk_usage(dest_audio_dir).free
    if free_bytes < total_bytes + DISK_HEADROOM_BYTES:
        raise AudioImportError(
            "disk_full",
            "Not enough free disk space in your Audioworm library folder.",
        )

    copied_bytes = 0
    copy_ceiling = min(MAX_AUDIO_IMPORT_BYTES, max(0, total_bytes))
    copied_map: dict[Path, Path] = {}
    for file_idx, src in enumerate(unique_sources):
        ext = src.suffix.lower()
        safe_ext = ".m4b" if ext == ".m4b" else ".mp3"
        dest_file = safe_join(dest_audio_dir, f"ch_{file_idx + 1:03d}{safe_ext}")
        tmp_file = dest_file.with_name(f"{dest_file.name}.tmp")
        try:
            with src.open("rb") as fin, tmp_file.open("wb") as fout:
                while buf := fin.read(COPY_CHUNK_BYTES):
                    copied_bytes += len(buf)
                    if copied_bytes > copy_ceiling:
                        raise AudioImportError(
                            "too_large",
                            "Source audiobook file changed size during import and exceeded safety limits.",
                        )
                    fout.write(buf)
                    if progress_cb is not None:
                        progress_cb(copied_bytes, total_bytes)
            os.replace(tmp_file, dest_file)
        except Exception:
            tmp_file.unlink(missing_ok=True)
            raise
        copied_map[src] = dest_file

    persisted: list[tuple[str, Path, int, int]] = []
    for ch in chapters:
        dest_path = copied_map[ch.source_file.resolve()]
        persisted.append(
            (
                ch.title.strip() or f"Part {ch.idx + 1}",
                dest_path,
                max(0, int(ch.start_ms)),
                max(1, int(ch.duration_ms)),
            )
        )
    return persisted
