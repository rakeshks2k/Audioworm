"""Segment timing accumulator and atomic MP3/FLAC audio writer."""

from __future__ import annotations

import io
import logging
import os
import struct
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf

from app.core.segmenter import TextSegment
from app.core.tts_engine import SAMPLE_RATE

BREAK_SILENCE_MS: dict[str, int] = {
    "clause": 55,
    "sentence": 250,
    "paragraph": 600,
    "heading": 900,
}

TARGET_SPEECH_RMS = 0.11
MIN_SPEECH_RMS = 0.015
MAX_GAIN_UP = 2.4
MIN_GAIN_DOWN = 0.40
PEAK_CEILING = 0.92


def _level_speech_rms(samples: np.ndarray, *, inplace: bool = False) -> np.ndarray:
    """Gently level active speech RMS toward TARGET_SPEECH_RMS with soft peak limiting."""
    if len(samples) < 32:
        return samples
    # Strided active-energy check cuts mask/copy allocations on long utterances
    # while staying accurate for speech RMS estimation.
    probe = samples[::4] if len(samples) > 16384 else samples
    active = probe[np.abs(probe) > 0.004]
    if len(active) < 32:
        return samples
    rms = float(np.sqrt(float(np.dot(active, active)) / len(active)))
    if rms < MIN_SPEECH_RMS:
        return samples
    gain = max(MIN_GAIN_DOWN, min(MAX_GAIN_UP, TARGET_SPEECH_RMS / rms))
    if inplace and samples.dtype == np.float32 and samples.flags.writeable:
        samples *= gain
        leveled = samples
    else:
        leveled = (samples * gain).astype(np.float32, copy=False)
    peak = max(float(leveled.max()), -float(leveled.min()))
    if peak > PEAK_CEILING:
        # Soft-knee limiter preserving transients without harsh digital clipping
        scale = np.float32(0.95 / PEAK_CEILING)
        np.multiply(leveled, scale, out=leveled)
        np.tanh(leveled, out=leveled)
        np.multiply(leveled, np.float32(PEAK_CEILING), out=leveled)
    return leveled


@lru_cache(maxsize=16)
def _fade_window(sample_rate: int, fade_ms: int, fade_in: bool) -> np.ndarray:
    n = max(0, int(round((fade_ms / 1000.0) * sample_rate)))
    if n <= 1:
        return np.empty(0, dtype=np.float32)
    t = np.linspace(0.0, np.pi * 0.5, n, dtype=np.float32)
    return (np.sin(t) ** 2 if fade_in else np.cos(t) ** 2).astype(np.float32)


@lru_cache(maxsize=16)
def _silence_buffer(sample_rate: int, pause_ms: int) -> np.ndarray:
    n = max(0, int(round((pause_ms / 1000.0) * sample_rate)))
    if n <= 0:
        return np.empty(0, dtype=np.float32)
    buf = np.zeros(n, dtype=np.float32)
    buf.setflags(write=False)
    return buf


def _apply_edge_fades(
    samples: np.ndarray,
    sample_rate: int,
    fade_in_ms: int = 20,
    fade_out_ms: int = 25,
    *,
    inplace: bool = False,
) -> np.ndarray:
    """Apply smooth raised-cosine (sin^2 / cos^2) fade-in and fade-out to avoid pops."""
    if len(samples) < 8:
        return samples
    if inplace and samples.dtype == np.float32 and samples.flags.writeable:
        out = samples
    else:
        out = samples.copy()
    fin_w = _fade_window(sample_rate, fade_in_ms, True)
    fout_w = _fade_window(sample_rate, fade_out_ms, False)
    fin = min(len(fin_w), len(out) // 4)
    fout = min(len(fout_w), len(out) // 4)
    if fin > 1:
        if fin == len(fin_w):
            out[:fin] *= fin_w
        else:
            t = np.linspace(0.0, np.pi * 0.5, fin, dtype=np.float32)
            out[:fin] *= np.sin(t) ** 2
    if fout > 1:
        if fout == len(fout_w):
            out[-fout:] *= fout_w
        else:
            t = np.linspace(0.0, np.pi * 0.5, fout, dtype=np.float32)
            out[-fout:] *= np.cos(t) ** 2
    return out


@dataclass(frozen=True)
class SegmentTiming:
    """Audio timestamp alignment record persisted to SQLite segments table."""

    idx: int
    text: str
    char_start: int
    char_end: int
    start_ms: int
    end_ms: int
    voice: str


@lru_cache(maxsize=1)
def preferred_audio_format() -> str:
    """Return 'MP3' if supported by bundled libsndfile, otherwise 'FLAC'."""
    formats = sf.available_formats()
    return "MP3" if "MP3" in formats else "FLAC"


def preferred_audio_ext() -> str:
    """Return file extension matching preferred_audio_format()."""
    return "mp3" if preferred_audio_format() == "MP3" else "flac"


_ALLOWED_SOUNDFILE_FORMATS = frozenset({"MP3", "FLAC", "WAV"})


def _soundfile_format_for_path(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".").upper()
    if ext and ext in _ALLOWED_SOUNDFILE_FORMATS and ext in sf.available_formats():
        return ext
    return preferred_audio_format()


def _tag_mp3(
    path: Path,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    track: str = "",
) -> None:
    if path.suffix.lower() != ".mp3":
        return
    try:
        from mutagen.id3 import ID3, TALB, TIT2, TPE1, TRCK, ID3NoHeaderError

        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = ID3()
        if title:
            tags.add(TIT2(encoding=3, text=[title]))
        if artist:
            tags.add(TPE1(encoding=3, text=[artist]))
        if album:
            tags.add(TALB(encoding=3, text=[album]))
        if track:
            tags.add(TRCK(encoding=3, text=[track]))
        tags.save(str(path), v2_version=3)
    except Exception as exc:
        logging.getLogger("audioworm").warning(
            "Could not write MP3 tags for %s: %s", path.name, exc
        )


def _adapt_audio_block(
    block: np.ndarray, src_sr: int, dst_sr: int, dst_channels: int
) -> np.ndarray:
    if block.ndim == 1:
        block = block[:, np.newaxis]
    src_ch = block.shape[1]
    if src_ch != dst_channels:
        if dst_channels == 1:
            block = block.mean(axis=1, keepdims=True)
        elif src_ch == 1:
            block = np.repeat(block, dst_channels, axis=1)
        elif src_ch > dst_channels:
            block = block[:, :dst_channels]
        else:
            reps = (dst_channels + src_ch - 1) // src_ch
            block = np.tile(block, (1, reps))[:, :dst_channels]
    if src_sr != dst_sr and len(block) > 1:
        if dst_sr < src_sr and len(block) >= 16:
            # Windowed-sinc low-pass filter before decimation to prevent aliasing
            cutoff = 0.45 * (dst_sr / src_sr)
            taps = min(31, len(block) | 1)
            if taps >= 3 and taps % 2 == 0:
                taps -= 1
            if taps >= 3:
                mid = (taps - 1) / 2.0
                idx = np.arange(taps, dtype=np.float64) - mid
                kernel = 2.0 * cutoff * np.sinc(2.0 * cutoff * idx)
                kernel *= np.hanning(taps)
                k_sum = float(kernel.sum())
                if k_sum > 0.0:
                    kernel /= k_sum
                    block = np.column_stack(
                        [
                            np.convolve(block[:, c], kernel, mode="same")
                            for c in range(block.shape[1])
                        ]
                    )
        n_out = max(1, int(round(len(block) * dst_sr / src_sr)))
        x_old = np.linspace(0.0, 1.0, len(block), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        block = np.column_stack(
            [np.interp(x_new, x_old, block[:, c]) for c in range(block.shape[1])]
        )
    return np.clip(block, -1.0, 1.0).astype(np.float32, copy=False)


_MPEG1_L3_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MPEG2_L3_BITRATES = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MPEG1_SAMPLE_RATES = (44100, 48000, 32000, 0)
_MPEG2_SAMPLE_RATES = (22050, 24000, 16000, 0)
_MPEG25_SAMPLE_RATES = (11025, 12000, 8000, 0)


def _mpeg_l3_frame_len(data: bytes, offset: int) -> tuple[int, int] | None:
    """Return (frame_len_bytes, xing_offset) for a Layer III frame header, or None."""
    if offset + 4 > len(data):
        return None
    b0, b1, b2, b3 = data[offset], data[offset + 1], data[offset + 2], data[offset + 3]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return None
    version_id = (b1 >> 3) & 0x03  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    layer_id = (b1 >> 1) & 0x03  # 1=Layer III
    if version_id == 1 or layer_id != 1:
        return None
    br_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    pad = (b2 >> 1) & 0x01
    if br_idx in (0, 15) or sr_idx == 3:
        return None
    if version_id == 3:
        br = _MPEG1_L3_BITRATES[br_idx] * 1000
        sr = _MPEG1_SAMPLE_RATES[sr_idx]
        frame_len = (144 * br) // sr + pad
        mono = ((b3 >> 6) & 0x03) == 3
        xing_off = offset + 4 + (17 if mono else 32)
    else:
        br = _MPEG2_L3_BITRATES[br_idx] * 1000
        sr = (
            _MPEG2_SAMPLE_RATES[sr_idx] if version_id == 2 else _MPEG25_SAMPLE_RATES[sr_idx]
        )
        frame_len = (72 * br) // sr + pad
        mono = ((b3 >> 6) & 0x03) == 3
        xing_off = offset + 4 + (9 if mono else 17)
    if frame_len <= 4 or offset + frame_len > len(data):
        return None
    return frame_len, xing_off


def _mp3_audio_span(data: bytes) -> tuple[int, int, int] | None:
    """Return (start, end, frame_count) of raw Layer III audio frames without ID3/Xing."""
    start = 0
    end = len(data)
    # Strip ID3v2 header if present
    if end >= 10 and data[:3] == b"ID3":
        flags = data[5]
        size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        start = 10 + size + (10 if (flags & 0x10) else 0)
    # Strip ID3v1 128-byte footer if present
    if end - start >= 128 and data[end - 128 : end - 125] == b"TAG":
        end -= 128
    if start >= end:
        return None
    first = _mpeg_l3_frame_len(data, start)
    if first is None:
        return None
    frame_len, xing_off = first
    frame_count = 0
    if xing_off + 16 <= start + frame_len and data[xing_off : xing_off + 4] in (
        b"Xing",
        b"Info",
    ):
        x_flags = struct.unpack(">I", data[xing_off + 4 : xing_off + 8])[0]
        if x_flags & 0x01:
            frame_count = struct.unpack(">I", data[xing_off + 8 : xing_off + 12])[0]
        start += frame_len
        if start >= end or _mpeg_l3_frame_len(data, start) is None:
            return None
    return start, end, frame_count


@lru_cache(maxsize=8)
def _encoded_silence_mp3_frames(
    sample_rate: int, channels: int, gap_ms: int
) -> tuple[bytes, int]:
    """Generate raw silent MPEG Layer III frames (no ID3/Xing) and frame count."""
    gap_frames = max(0, int(round((gap_ms / 1000.0) * sample_rate)))
    if gap_frames <= 0:
        return b"", 0
    buf = io.BytesIO()
    zeros = (
        np.zeros(gap_frames, dtype=np.float32)
        if channels == 1
        else np.zeros((gap_frames, channels), dtype=np.float32)
    )
    sf.write(buf, zeros, sample_rate, format="MP3")
    raw = buf.getvalue()
    span = _mp3_audio_span(raw)
    if span is None:
        return b"", 0
    start, end, n_frames = span
    return raw[start:end], n_frames


def _strip_mp3_trailing_tags(inp: io.BufferedReader, start: int, end: int) -> int:
    """Trim trailing ID3v1, APEv2, and Lyrics3 footers from an MP3 byte span."""
    changed = True
    while changed and end > start:
        changed = False
        avail = end - start
        if avail >= 128:
            inp.seek(end - 128)
            if inp.read(3) == b"TAG":
                end -= 128
                changed = True
                continue
        if avail >= 32:
            inp.seek(end - 32)
            ape_footer = inp.read(32)
            if ape_footer[:8] == b"APETAGEX":
                tag_size = struct.unpack("<I", ape_footer[12:16])[0]
                flags = struct.unpack("<I", ape_footer[20:24])[0]
                has_header = bool(flags & (1 << 31))
                total_ape = tag_size + (32 if has_header else 0)
                if 32 <= total_ape <= avail:
                    end -= total_ape
                    changed = True
                    continue
        if avail >= 15:
            inp.seek(end - 9)
            tail9 = inp.read(9)
            if tail9 == b"LYRICS200" and avail >= 15:
                inp.seek(end - 15)
                size_raw = inp.read(6)
                if size_raw.isdigit():
                    total_lyr = int(size_raw) + 15
                    if 15 <= total_lyr <= avail:
                        end -= total_lyr
                        changed = True
                        continue
            if tail9 == b"LYRICSEND":
                lookback = min(avail, 5100)
                inp.seek(end - lookback)
                chunk = inp.read(lookback)
                pos = chunk.rfind(b"LYRICSBEGIN")
                if pos >= 0:
                    end -= lookback - pos
                    changed = True
                    continue
    return end


def _mp3_info_for_file(
    src: Path,
) -> tuple[int, int, int, bytes, int, tuple[int, int, int, int]] | None:
    """Return (start, end, frame_count, xing_bytes, xing_off, format_sig) without full read."""
    file_size = src.stat().st_size
    if file_size < 16:
        return None
    start = 0
    end = file_size
    with src.open("rb") as inp:
        head = inp.read(10)
        if len(head) == 10 and head[:3] == b"ID3":
            flags = head[5]
            size = (
                ((head[6] & 0x7F) << 21)
                | ((head[7] & 0x7F) << 14)
                | ((head[8] & 0x7F) << 7)
                | (head[9] & 0x7F)
            )
            start = 10 + size + (10 if (flags & 0x10) else 0)
        end = _strip_mp3_trailing_tags(inp, start, end)
        if start >= end:
            return None
        inp.seek(start)
        probe = inp.read(min(8192, end - start))
    first = _mpeg_l3_frame_len(probe, 0)
    if first is None:
        return None
    frame_len, xing_off = first
    if xing_off + 16 > frame_len or probe[xing_off : xing_off + 4] not in (
        b"Xing",
        b"Info",
    ):
        return None
    x_flags = struct.unpack(">I", probe[xing_off + 4 : xing_off + 8])[0]
    if not (x_flags & 0x01):
        return None
    frame_count = struct.unpack(">I", probe[xing_off + 8 : xing_off + 12])[0]
    if frame_count <= 0:
        return None
    start += frame_len
    if start >= end or _mpeg_l3_frame_len(probe, frame_len) is None:
        return None
    b1, b2, b3 = probe[frame_len + 1], probe[frame_len + 2], probe[frame_len + 3]
    fmt_sig = ((b1 >> 3) & 0x03, (b1 >> 1) & 0x03, (b2 >> 2) & 0x03, (b3 >> 6) & 0x03)
    return start, end, frame_count, probe[:frame_len], xing_off, fmt_sig


def _build_xing_header(
    template: bytes, xing_off: int, total_frames: int, total_bytes: int
) -> bytes:
    """Build a clean Xing VBR header frame with exact total frame and byte counts."""
    frame = bytearray(template)
    # Zero payload after Xing tag so stale chapter-1 TOC/LAME delay tags never mislead players
    tail_start = xing_off + 4
    frame[tail_start:] = b"\x00" * (len(frame) - tail_start)
    struct.pack_into(">III", frame, xing_off + 4, 0x00000003, total_frames, total_bytes)
    return bytes(frame)


def _try_lossless_mp3_merge(
    sources: Sequence[Path],
    tmp_path: Path,
    *,
    target_sr: int,
    target_ch: int,
    gap_ms: int,
) -> bool:
    """Fast lossless MP3 frame concatenation with rebuilt Xing header (no re-encoding)."""
    if not sources or any(s.suffix.lower() != ".mp3" for s in sources):
        return False
    gap_bytes, gap_frames = (
        _encoded_silence_mp3_frames(target_sr, target_ch, gap_ms)
        if gap_ms > 0
        else (b"", 0)
    )
    if gap_ms > 0 and (not gap_bytes or gap_frames <= 0):
        return False
    validated: list[tuple[Path, int, int, int]] = []
    xing_template = b""
    xing_off = 0
    expected_fmt_sig: tuple[int, int, int, int] | None = None
    total_frames = 0
    total_audio_bytes = 0
    for i, src in enumerate(sources):
        parsed = _mp3_info_for_file(src)
        if parsed is None:
            return False
        start, end, n_frames, x_frame, x_off, fmt_sig = parsed
        if i == 0:
            xing_template = x_frame
            xing_off = x_off
            expected_fmt_sig = fmt_sig
        elif fmt_sig != expected_fmt_sig:
            return False
        validated.append((src, start, end, n_frames))
        total_frames += n_frames
        total_audio_bytes += end - start
    if len(validated) > 1 and gap_bytes:
        total_frames += gap_frames * (len(validated) - 1)
        total_audio_bytes += len(gap_bytes) * (len(validated) - 1)
    header = _build_xing_header(
        xing_template,
        xing_off,
        total_frames,
        len(xing_template) + total_audio_bytes,
    )
    with tmp_path.open("wb") as out:
        out.write(header)
        for idx, (src, start, end, _nf) in enumerate(validated):
            with src.open("rb") as inp:
                inp.seek(start)
                remaining = end - start
                while remaining > 0:
                    chunk = inp.read(min(65536, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
            if gap_bytes and idx < len(validated) - 1:
                out.write(gap_bytes)
    return True


def merge_audio_files(
    sources: Sequence[Path],
    dest_path: Path,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    gap_ms: int = 500,
) -> Path:
    """Stream-concatenate chapter audio files atomically into one combined audio file."""
    valid_sources = [Path(s) for s in sources if Path(s).is_file()]
    if not valid_sources:
        raise ValueError("No valid audio chapter files found to merge.")

    target_sr = SAMPLE_RATE
    target_ch = 1
    uniform_format = True
    for i, src in enumerate(valid_sources):
        info = sf.info(str(src))
        src_sr = int(info.samplerate or SAMPLE_RATE)
        src_ch = min(2, int(info.channels or 1))
        if i == 0:
            target_sr = src_sr
            target_ch = src_ch
        elif src_sr != target_sr or src_ch != target_ch:
            uniform_format = False
            target_ch = max(target_ch, src_ch)

    fmt = _soundfile_format_for_path(dest_path)
    out_ext = f".{fmt.lower()}"
    final_path = Path(dest_path)
    if final_path.suffix.lower() != out_ext:
        final_path = final_path.with_suffix(out_ext)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = final_path.with_name(
        f"{final_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    gap_frames = max(0, int(round((gap_ms / 1000.0) * target_sr)))
    gap_buf = (
        np.zeros((gap_frames, target_ch), dtype=np.float32) if gap_frames > 0 else None
    )

    try:
        merged_lossless = False
        if fmt == "MP3" and uniform_format:
            try:
                merged_lossless = _try_lossless_mp3_merge(
                    valid_sources,
                    tmp_path,
                    target_sr=target_sr,
                    target_ch=target_ch,
                    gap_ms=gap_ms,
                )
            except Exception as exc:
                logging.getLogger("audioworm").warning(
                    "Lossless MP3 merge failed, falling back to re-encode: %s", exc
                )
                tmp_path.unlink(missing_ok=True)
                merged_lossless = False
        if not merged_lossless:
            with sf.SoundFile(
                str(tmp_path),
                mode="w",
                samplerate=target_sr,
                channels=target_ch,
                format=fmt,
            ) as out:
                for idx, src in enumerate(valid_sources):
                    with sf.SoundFile(str(src), mode="r") as inp:
                        src_sr = int(inp.samplerate or target_sr)
                        while True:
                            chunk = inp.read(65536, dtype="float32", always_2d=True)
                            if len(chunk) == 0:
                                break
                            out.write(
                                _adapt_audio_block(chunk, src_sr, target_sr, target_ch)
                            )
                    if gap_buf is not None and idx < len(valid_sources) - 1:
                        out.write(gap_buf)
        os.replace(tmp_path, final_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    _tag_mp3(final_path, title=title, artist=artist, album=album)
    return final_path


def export_audio_slice(
    src_path: Path,
    dest_path: Path,
    *,
    start_ms: int = 0,
    duration_ms: int = 0,
    title: str = "",
    artist: str = "",
    album: str = "",
    track: str = "",
) -> Path:
    """Export a single chapter file or time slice atomically via SoundFile."""
    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError(f"Audio source missing: {src}")

    fmt = _soundfile_format_for_path(dest_path)
    out_ext = f".{fmt.lower()}"
    final_path = Path(dest_path)
    if final_path.suffix.lower() != out_ext:
        final_path = final_path.with_suffix(out_ext)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = final_path.with_name(
        f"{final_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )

    try:
        with sf.SoundFile(str(src), mode="r") as inp:
            sr = int(inp.samplerate or SAMPLE_RATE)
            ch = max(1, min(2, int(inp.channels or 1)))
            start_frame = max(0, int(round((max(0, start_ms) / 1000.0) * sr)))
            if start_frame >= len(inp):
                raise ValueError("Slice start offset is beyond the end of the audio file.")
            if start_frame > 0:
                inp.seek(start_frame)
            remaining = (
                int(round((duration_ms / 1000.0) * sr))
                if duration_ms > 0
                else max(0, len(inp) - start_frame)
            )
            with sf.SoundFile(
                str(tmp_path),
                mode="w",
                samplerate=sr,
                channels=ch,
                format=fmt,
            ) as out:
                while remaining > 0:
                    to_read = min(65536, remaining)
                    chunk = inp.read(to_read, dtype="float32", always_2d=True)
                    if len(chunk) == 0:
                        break
                    if chunk.dtype == np.float32 and chunk.shape[1] == ch:
                        out.write(chunk)
                    else:
                        out.write(_adapt_audio_block(chunk, sr, sr, ch))
                    remaining -= len(chunk)
        os.replace(tmp_path, final_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    _tag_mp3(final_path, title=title, artist=artist, album=album, track=track)
    return final_path


class StreamingChapterAudioWriter:
    """Streams leveled segments directly into libsndfile for O(1) RAM and atomic rename."""

    def __init__(self, dest_path: Path, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._fmt = preferred_audio_format()
        ext = ".mp3" if self._fmt == "MP3" else ".flac"
        self.final_path = Path(dest_path).with_suffix(ext)
        self.final_path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp_path = self.final_path.with_name(
            f"{self.final_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        )
        self._file: sf.SoundFile | None = None
        self._total_samples = 0
        self._last_voice: str | None = None
        self.timings: list[SegmentTiming] = []
        self._closed = False
        self.encode_sec = 0.0

    def _ensure_open(self) -> sf.SoundFile:
        if self._file is None:
            self._file = sf.SoundFile(
                str(self._tmp_path),
                mode="w",
                samplerate=self.sample_rate,
                channels=1,
                format=self._fmt,
            )
        return self._file

    def add_segment(
        self,
        segment: TextSegment,
        samples: np.ndarray,
        voice: str,
        is_last: bool = False,
    ) -> None:
        """Level, fade, encode directly to temp file, and record segment timestamps."""
        raw = np.asarray(samples, dtype=np.float32).reshape(-1)
        mono = raw if (raw.flags.writeable and raw.dtype == np.float32) else raw.copy()
        if len(mono) > 0:
            mono = _level_speech_rms(mono, inplace=True)
            voice_switched = self._last_voice is not None and self._last_voice != voice
            fade_in_ms = 30 if (voice_switched or segment.idx == 0) else 20
            fade_out_ms = 40 if is_last else (30 if voice_switched else 25)
            mono = _apply_edge_fades(
                mono,
                self.sample_rate,
                fade_in_ms=fade_in_ms,
                fade_out_ms=fade_out_ms,
                inplace=True,
            )
            np.clip(mono, -1.0, 1.0, out=mono)
            self._last_voice = voice

        start_ms = int(round((self._total_samples / self.sample_rate) * 1000))
        t0 = time.perf_counter()
        out = self._ensure_open()
        if len(mono) > 0:
            out.write(mono)
            self._total_samples += len(mono)
        end_ms = int(round((self._total_samples / self.sample_rate) * 1000))

        self.timings.append(
            SegmentTiming(
                idx=segment.idx,
                text=segment.text,
                char_start=segment.char_start,
                char_end=segment.char_end,
                start_ms=start_ms,
                end_ms=max(start_ms, end_ms),
                voice=voice,
            )
        )

        pause_ms = 250 if is_last else BREAK_SILENCE_MS.get(segment.break_after, 250)
        pause_buf = _silence_buffer(self.sample_rate, pause_ms)
        if len(pause_buf) > 0:
            out.write(pause_buf)
            self._total_samples += len(pause_buf)
        self.encode_sec += max(0.0, time.perf_counter() - t0)

    @property
    def duration_ms(self) -> int:
        return int(round((self._total_samples / self.sample_rate) * 1000))

    def finalize(self) -> tuple[Path, int, list[SegmentTiming]]:
        """Flush, close, and atomically rename the temp audio file into place."""
        if self._closed:
            raise RuntimeError("StreamingChapterAudioWriter already closed.")
        t0 = time.perf_counter()
        try:
            out = self._ensure_open()
            if self._total_samples == 0:
                pad = _silence_buffer(self.sample_rate, 250)
                if len(pad) > 0:
                    out.write(pad)
                    self._total_samples += len(pad)
            out.flush()
            out.close()
            self._file = None
            os.replace(self._tmp_path, self.final_path)
            self._closed = True
        except Exception:
            self.abort()
            raise
        self.encode_sec += max(0.0, time.perf_counter() - t0)
        return self.final_path, self.duration_ms, list(self.timings)

    def abort(self) -> None:
        """Close and delete any partial temp file without touching final_path."""
        if self._file is not None:
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None
        self._closed = True
        self._tmp_path.unlink(missing_ok=True)


class ChapterAudioAccumulator:
    """Accumulates synthesized segments, tracks ms timestamps, and writes atomically."""

    def __init__(self, sample_rate: int = SAMPLE_RATE) -> None:
        self.sample_rate = sample_rate
        self._chunks: list[np.ndarray] = []
        self._total_samples = 0
        self._last_voice: str | None = None
        self.timings: list[SegmentTiming] = []

    def add_segment(
        self,
        segment: TextSegment,
        samples: np.ndarray,
        voice: str,
        is_last: bool = False,
    ) -> None:
        """Level, fade, and append audio samples plus natural break silence."""
        mono = np.asarray(samples, dtype=np.float32).reshape(-1)
        if len(mono) > 0:
            mono = _level_speech_rms(mono)
            voice_switched = self._last_voice is not None and self._last_voice != voice
            fade_in_ms = 30 if (voice_switched or segment.idx == 0) else 20
            fade_out_ms = 40 if is_last else (30 if voice_switched else 25)
            mono = _apply_edge_fades(
                mono, self.sample_rate, fade_in_ms=fade_in_ms, fade_out_ms=fade_out_ms
            )
            self._last_voice = voice

        start_ms = int(round((self._total_samples / self.sample_rate) * 1000))
        if len(mono) > 0:
            self._chunks.append(mono)
            self._total_samples += len(mono)
        end_ms = int(round((self._total_samples / self.sample_rate) * 1000))

        self.timings.append(
            SegmentTiming(
                idx=segment.idx,
                text=segment.text,
                char_start=segment.char_start,
                char_end=segment.char_end,
                start_ms=start_ms,
                end_ms=max(start_ms, end_ms),
                voice=voice,
            )
        )

        pause_ms = 250 if is_last else BREAK_SILENCE_MS.get(segment.break_after, 250)
        pause_buf = _silence_buffer(self.sample_rate, pause_ms)
        if len(pause_buf) > 0:
            self._chunks.append(pause_buf)
            self._total_samples += len(pause_buf)

    @property
    def duration_ms(self) -> int:
        return int(round((self._total_samples / self.sample_rate) * 1000))

    def build_waveform(self) -> np.ndarray:
        """Concatenate accumulated chunks into one clipped float32 mono buffer."""
        if not self._chunks:
            return np.zeros(int(self.sample_rate * 0.25), dtype=np.float32)
        audio = np.concatenate(self._chunks).astype(np.float32, copy=False)
        np.clip(audio, -1.0, 1.0, out=audio)
        return audio

    def write_atomic(
        self,
        dest_path: Path,
        transform_waveform=None,
    ) -> tuple[Path, int, list[SegmentTiming]]:
        """Encode chapter audio to a temp file and atomically rename to dest_path."""
        fmt = preferred_audio_format()
        ext = ".mp3" if fmt == "MP3" else ".flac"
        final_path = dest_path.with_suffix(ext)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = final_path.with_name(
            f"{final_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        )

        audio = self.build_waveform()
        if transform_waveform is not None:
            audio = transform_waveform(audio)
        try:
            sf.write(str(tmp_path), audio, self.sample_rate, format=fmt)
            os.replace(tmp_path, final_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        # Free chunk buffers immediately after encoding
        self._chunks.clear()
        return final_path, self.duration_ms, list(self.timings)
