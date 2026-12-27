"""Tests for M4B and MP3 audiobook metadata, chapter, cover extraction, and safe copy."""

from __future__ import annotations

import io
import struct
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mutagen.id3 import APIC, CHAP, TALB, TIT2, TPE1, TRCK
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from app.core.audio_import import (
    AudioImportError,
    copy_audiobook_files,
    probe_audiobook_sources,
)


def _atom(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), tag) + payload


def _full_atom(tag: bytes, ver: int, flags: int, payload: bytes) -> bytes:
    return _atom(tag, struct.pack(">I", (ver << 24) | flags) + payload)


def _tiny_png_bytes() -> bytes:
    img = Image.new("RGB", (32, 48), color=(43, 182, 115))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_test_m4b(
    out_path: Path,
    *,
    seconds: int = 6,
    chapters_chpl: list[tuple[int, str]] | None = None,
    chapters_qt: list[tuple[int, str]] | None = None,
    with_drm: bool = False,
) -> None:
    """Create a valid minimal ISO-BMFF M4B with optional Nero chpl, QT chap, or sinf."""
    sr = 24000
    samples_per_pkt = 4096
    n_pkts = max(1, (seconds * sr + samples_per_pkt - 1) // samples_per_pkt)
    t = np.arange(n_pkts * samples_per_pkt, dtype=np.float32) / sr
    pcm = (np.sin(2 * np.pi * 330.0 * t) * 4000).astype(">i2")
    audio_chunks = [
        bytes([0x00, 0x00, 0x12])
        + pcm[i * samples_per_pkt : (i + 1) * samples_per_pkt].tobytes()
        for i in range(n_pkts)
    ]
    audio_sizes = [len(c) for c in audio_chunks]

    alac_cfg = struct.pack(
        ">IBBBBBBHIII",
        samples_per_pkt,
        0,
        16,
        40,
        10,
        14,
        1,
        255,
        max(audio_sizes),
        sr * 16,
        sr,
    )
    alac_inner = _full_atom(b"alac", 0, 0, alac_cfg)
    extra_drm = _atom(b"sinf", b"\x00" * 8) if with_drm else b""
    stsd_entry = (
        struct.pack(
            ">I4s6sH", 8 + 28 + len(alac_inner) + len(extra_drm), b"alac", b"\x00" * 6, 1
        )
        + struct.pack(">HHIHH", 0, 0, 0, 1, 16)
        + struct.pack(">hhI", 0, 0, sr << 16)
        + alac_inner
        + extra_drm
    )

    qt_samples: list[bytes] = []
    if chapters_qt:
        for _start_s, title in chapters_qt:
            raw_t = title.encode("utf-8")
            qt_samples.append(struct.pack(">H", len(raw_t)) + raw_t)

    mdat_body = b"".join(audio_chunks) + b"".join(qt_samples)
    identity_mat = (
        b"\x00\x01\x00\x00"
        + b"\x00" * 12
        + b"\x00\x01\x00\x00"
        + b"\x00" * 12
        + b"\x40\x00\x00\x00"
    )

    def _build_moov(audio_offset: int, text_offset: int) -> bytes:
        stsd = _full_atom(b"stsd", 0, 0, struct.pack(">I", 1) + stsd_entry)
        stts = _full_atom(b"stts", 0, 0, struct.pack(">III", 1, n_pkts, samples_per_pkt))
        stsc = _full_atom(b"stsc", 0, 0, struct.pack(">IIII", 1, 1, n_pkts, 1))
        stsz = _full_atom(
            b"stsz",
            0,
            0,
            struct.pack(">II", 0, n_pkts)
            + b"".join(struct.pack(">I", s) for s in audio_sizes),
        )
        stco = _full_atom(b"stco", 0, 0, struct.pack(">II", 1, audio_offset))
        stbl = _atom(b"stbl", stsd + stts + stsc + stsz + stco)
        smhd = _full_atom(b"smhd", 0, 0, b"\x00" * 4)
        url_ = _full_atom(b"url ", 0, 1, b"")
        dref = _full_atom(b"dref", 0, 0, struct.pack(">I", 1) + url_)
        dinf = _atom(b"dinf", dref)
        minf = _atom(b"minf", smhd + dinf + stbl)
        total_audio_ts = n_pkts * samples_per_pkt
        mdhd = _full_atom(
            b"mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, sr, total_audio_ts, 0x55C4, 0)
        )
        hdlr = _full_atom(
            b"hdlr", 0, 0, struct.pack(">I4s12s", 0, b"soun", b"\x00" * 12) + b"Sound\x00"
        )
        mdia = _atom(b"mdia", mdhd + hdlr + minf)
        tkhd = _full_atom(
            b"tkhd",
            0,
            3,
            struct.pack(
                ">IIIII8sHHHHH36sII",
                0,
                0,
                1,
                0,
                total_audio_ts,
                b"\x00" * 8,
                0,
                0,
                0x0100,
                0,
                0,
                identity_mat,
                0,
                0,
            ),
        )
        tref = _atom(b"tref", _atom(b"chap", struct.pack(">I", 2))) if chapters_qt else b""
        trak1 = _atom(b"trak", tkhd + tref + mdia)

        trak2 = b""
        if chapters_qt:
            qt_durs: list[int] = []
            for idx, (st_s, _) in enumerate(chapters_qt):
                nxt_s = chapters_qt[idx + 1][0] if idx + 1 < len(chapters_qt) else seconds
                qt_durs.append(max(1, nxt_s - st_s) * 1000)
            q_stts = _full_atom(
                b"stts",
                0,
                0,
                struct.pack(">I", len(qt_durs))
                + b"".join(struct.pack(">II", 1, d) for d in qt_durs),
            )
            q_stsz = _full_atom(
                b"stsz",
                0,
                0,
                struct.pack(">II", 0, len(qt_samples))
                + b"".join(struct.pack(">I", len(s)) for s in qt_samples),
            )
            q_stsc = _full_atom(
                b"stsc", 0, 0, struct.pack(">IIII", 1, 1, len(qt_samples), 1)
            )
            q_stco = _full_atom(b"stco", 0, 0, struct.pack(">II", 1, text_offset))
            q_stsd = _full_atom(b"stsd", 0, 0, struct.pack(">I", 0))
            q_stbl = _atom(b"stbl", q_stsd + q_stts + q_stsc + q_stsz + q_stco)
            q_minf = _atom(b"minf", dinf + q_stbl)
            q_mdhd = _full_atom(
                b"mdhd",
                0,
                0,
                struct.pack(">IIIIHH", 0, 0, 1000, sum(qt_durs), 0x55C4, 0),
            )
            q_hdlr = _full_atom(
                b"hdlr",
                0,
                0,
                struct.pack(">I4s12s", 0, b"text", b"\x00" * 12) + b"Chap\x00",
            )
            q_mdia = _atom(b"mdia", q_mdhd + q_hdlr + q_minf)
            q_tkhd = _full_atom(
                b"tkhd",
                0,
                0,
                struct.pack(
                    ">IIIII8sHHHHH36sII",
                    0,
                    0,
                    2,
                    0,
                    sum(qt_durs),
                    b"\x00" * 8,
                    0,
                    0,
                    0,
                    0,
                    0,
                    identity_mat,
                    0,
                    0,
                ),
            )
            trak2 = _atom(b"trak", q_tkhd + q_mdia)

        mvhd = _full_atom(
            b"mvhd",
            0,
            0,
            struct.pack(
                ">IIIIIIH10s36s24sI",
                0,
                0,
                sr,
                total_audio_ts,
                0x00010000,
                0x01000000,
                0,
                b"\x00" * 10,
                identity_mat,
                b"\x00" * 24,
                3,
            ),
        )
        udta = b""
        if chapters_chpl:
            entries = b""
            for st_s, title in chapters_chpl:
                tb = title.encode("utf-8")
                entries += struct.pack(">QB", st_s * 10_000_000, len(tb)) + tb
            udta = _atom(
                b"udta",
                _full_atom(
                    b"chpl", 1, 0, struct.pack(">BI", 0, len(chapters_chpl)) + entries
                ),
            )
        return _atom(b"moov", mvhd + trak1 + trak2 + udta)

    ftyp = _atom(b"ftyp", b"M4B " + struct.pack(">I", 0) + b"M4B mp42isom")
    moov_tmp = _build_moov(0, 0)
    audio_off = len(ftyp) + len(moov_tmp) + 8
    text_off = audio_off + sum(audio_sizes)
    moov = _build_moov(audio_off, text_off)
    out_path.write_bytes(ftyp + moov + _atom(b"mdat", mdat_body))


def _write_mp3(path: Path, seconds: float = 2.0) -> None:
    sr = 24000
    t = np.linspace(0, seconds, int(sr * seconds), endpoint=False, dtype=np.float32)
    wav = (0.1 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)
    sf.write(str(path), wav, sr, format="MP3")


def test_probe_m4b_chpl_tags_and_cover(tmp_path: Path) -> None:
    m4b_path = tmp_path / "harbor_book.m4b"
    build_test_m4b(
        m4b_path,
        seconds=6,
        chapters_chpl=[(0, "Prologue"), (3, "Chapter One")],
    )
    tagger = MP4(m4b_path)
    tagger["\xa9alb"] = ["The Harbor"]
    tagger["aART"] = ["E. Vance"]
    tagger["covr"] = [MP4Cover(_tiny_png_bytes(), imageformat=MP4Cover.FORMAT_PNG)]
    tagger.save()

    extracted = probe_audiobook_sources([m4b_path])
    assert extracted.title == "The Harbor"
    assert extracted.author == "E. Vance"
    assert extracted.source_format == "m4b"
    assert extracted.cover_bytes is not None
    assert [c.title for c in extracted.chapters] == ["Prologue", "Chapter One"]
    assert extracted.chapters[0].start_ms == 0
    assert extracted.chapters[0].duration_ms == 3000
    assert extracted.chapters[1].start_ms == 3000
    assert extracted.chapters[1].duration_ms >= 3000

    dest_audio = tmp_path / "dest_audio"
    copied = copy_audiobook_files(extracted.chapters, dest_audio)
    assert len(copied) == 2
    assert copied[0][1] == copied[1][1]  # shared single M4B copy
    assert copied[0][1].is_file()


def test_probe_m4b_quicktime_chap_track_fallback(tmp_path: Path) -> None:
    m4b_path = tmp_path / "qt_chapters.m4b"
    build_test_m4b(
        m4b_path,
        seconds=6,
        chapters_qt=[(0, "Opening Scene"), (2, "Midnight Train")],
    )
    extracted = probe_audiobook_sources([m4b_path])
    assert [c.title for c in extracted.chapters] == ["Opening Scene", "Midnight Train"]
    assert [c.start_ms for c in extracted.chapters] == [0, 2000]


def test_probe_drm_m4b_rejected(tmp_path: Path) -> None:
    drm_path = tmp_path / "locked.m4b"
    build_test_m4b(drm_path, seconds=4, with_drm=True)
    with pytest.raises(AudioImportError) as exc_info:
        probe_audiobook_sources([drm_path])
    assert exc_info.value.code == "drm_protected"


def test_probe_multifile_mp3_folder_sorting_and_cover(tmp_path: Path) -> None:
    book_dir = tmp_path / "The Clockwork Novel"
    book_dir.mkdir()
    (book_dir / "folder.jpg").write_bytes(_tiny_png_bytes())

    for track_num, fname, ch_name in [
        ("10", "part_10.mp3", "Epilogue"),
        ("2", "part_2.mp3", "Rising Tide"),
        ("1", "part_1.mp3", "Dawn"),
    ]:
        p = book_dir / fname
        _write_mp3(p, seconds=2.0)
        m = MP3(p)
        m.add_tags()
        m.tags.add(TALB(encoding=3, text="Clockwork Chronicles"))
        m.tags.add(TPE1(encoding=3, text="N. Narrator"))
        m.tags.add(TRCK(encoding=3, text=track_num))
        m.tags.add(TIT2(encoding=3, text=ch_name))
        m.save()

    extracted = probe_audiobook_sources([book_dir])
    assert extracted.source_format == "mp3"
    assert extracted.title == "Clockwork Chronicles"
    assert extracted.author == "N. Narrator"
    assert extracted.cover_bytes is not None
    assert [c.title for c in extracted.chapters] == ["Dawn", "Rising Tide", "Epilogue"]
    assert all(c.start_ms == 0 and c.duration_ms >= 1900 for c in extracted.chapters)


def test_probe_single_mp3_with_chap_frames_and_errors(tmp_path: Path) -> None:
    mp3_path = tmp_path / "single.mp3"
    _write_mp3(mp3_path, seconds=4.0)
    m = MP3(mp3_path)
    m.add_tags()
    m.tags.add(TIT2(encoding=3, text="Solo Audio"))
    m.tags.add(
        APIC(encoding=3, mime="image/png", type=3, desc="cover", data=_tiny_png_bytes())
    )
    m.tags.add(
        CHAP(
            element_id="c0",
            start_time=0,
            end_time=2000,
            start_offset=0xFFFFFFFF,
            end_offset=0xFFFFFFFF,
            sub_frames=[TIT2(encoding=3, text="Part A")],
        )
    )
    m.tags.add(
        CHAP(
            element_id="c1",
            start_time=2000,
            end_time=4000,
            start_offset=0xFFFFFFFF,
            end_offset=0xFFFFFFFF,
            sub_frames=[TIT2(encoding=3, text="Part B")],
        )
    )
    m.save()

    extracted = probe_audiobook_sources([mp3_path])
    assert extracted.title == "Solo Audio"
    assert extracted.cover_bytes is not None
    assert [c.title for c in extracted.chapters] == ["Part A", "Part B"]

    fake = tmp_path / "bad.mp3"
    fake.write_bytes(b"NOT_AN_AUDIO_FILE")
    with pytest.raises(AudioImportError):
        probe_audiobook_sources([fake])

    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")
    with pytest.raises(AudioImportError):
        probe_audiobook_sources([txt])
