"""Regression tests for Phase P2 QA fixes (BUG-18, 23, 24, 27)."""

from __future__ import annotations

import io
import struct
from pathlib import Path

import numpy as np

from app.core.audio_store import (
    _adapt_audio_block,
    _strip_mp3_trailing_tags,
)
from app.core.storage import BookStorage, ChapterInput


def test_bug18_adapt_audio_block_antialias_downsample() -> None:
    """Downsampling a tone above target Nyquist should be strongly attenuated."""
    src_sr = 48000
    dst_sr = 24000
    t = np.arange(4800, dtype=np.float32) / src_sr
    # 18 kHz tone > 12 kHz target Nyquist
    high_tone = np.sin(2.0 * np.pi * 18000.0 * t).astype(np.float32)
    out = _adapt_audio_block(high_tone, src_sr, dst_sr, 1)
    assert out.shape == (2400, 1)
    assert float(np.sqrt(np.mean(out**2))) < 0.25


def test_bug23_rebase_legacy_audio_paths_uses_last_library_segment(
    tmp_path: Path,
) -> None:
    """Rebasing finds the last 'library' segment even if an ancestor is named 'library'."""
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        "Moved Book",
        "Tester",
        2,
        [ChapterInput("Ch 1", "Hello.", 1)],
    )
    ch_id = int(store.get_chapters(book_id, include_text=False)[0]["id"])
    real_audio = store.audio_dir(book_id) / "ch000.mp3"
    real_audio.parent.mkdir(parents=True, exist_ok=True)
    real_audio.write_bytes(b"MP3DATA")

    legacy_path = str(
        Path("D:/library/OldRoot/Audioworm/library") / book_id / "audio" / "ch000.mp3"
    )
    with store._connect() as conn:
        conn.execute(
            "UPDATE chapters SET audio_path = ? WHERE id = ?",
            (legacy_path, ch_id),
        )

    store._rebase_legacy_audio_paths()
    updated = store.get_chapters(book_id, include_text=False)[0]["audio_path"]
    assert Path(updated).resolve() == real_audio.resolve()


def test_bug24_sweep_removes_orphaned_stale_audio_files(tmp_path: Path) -> None:
    """_sweep_trash_dirs() removes orphaned *.stale audio files."""
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book("Stale Cleanup", "Tester", 1, [ChapterInput("C1", "A", 1)])
    stale = store.audio_dir(book_id) / "ch000.mp3.stale"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"OLD")
    assert stale.exists()

    store._sweep_trash_dirs()
    assert not stale.exists()


def test_bug27_strip_mp3_trailing_tags_id3v1_apev2_lyrics3() -> None:
    """ID3v1, APEv2, and Lyrics3v2 trailing metadata are stripped cleanly."""
    payload = b"\xff\xfb\x90\x00" + b"\x00" * 64
    ape_body = b"key=val\x00"
    ape_size = len(ape_body) + 32  # body + footer
    ape_header = (
        b"APETAGEX" + struct.pack("<IIII", 2000, ape_size, 1, (1 << 31)) + b"\x00" * 8
    )
    ape_footer = (
        b"APETAGEX" + struct.pack("<IIII", 2000, ape_size, 1, (1 << 31)) + b"\x00" * 8
    )
    ape_tag = ape_header + ape_body + ape_footer
    lyrics_body = b"LYRICSBEGININD00003100"
    lyrics_tag = lyrics_body + f"{len(lyrics_body):06d}".encode("ascii") + b"LYRICS200"
    id3v1 = b"TAG" + b"\x00" * 125

    blob = payload + ape_tag + lyrics_tag + id3v1
    inp = io.BytesIO(blob)
    trimmed_end = _strip_mp3_trailing_tags(inp, 0, len(blob))  # type: ignore[arg-type]
    assert trimmed_end == len(payload)
