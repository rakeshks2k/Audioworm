"""Tests for audio store timestamps, monotonic coverage, and atomic write safety."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.core.audio_store import ChapterAudioAccumulator, preferred_audio_ext
from app.core.segmenter import TextSegment
from app.core.tts_engine import SAMPLE_RATE


def test_timestamps_monotonic_and_atomic_write(tmp_path: Path) -> None:
    acc = ChapterAudioAccumulator()
    s0 = TextSegment(0, "Chapter 1", 0, 9, "heading")
    s1 = TextSegment(1, "First sentence.", 11, 26, "sentence")
    s2 = TextSegment(2, "Second sentence.", 27, 43, "paragraph")

    acc.add_segment(s0, np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1, "zonos_savannah")
    acc.add_segment(s1, np.ones(SAMPLE_RATE, dtype=np.float32) * 0.1, "zonos_savannah")
    acc.add_segment(
        s2,
        np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1,
        "zonos_savannah",
        is_last=True,
    )

    dest = tmp_path / "audio" / "ch_001.mp3"
    final_path, dur_ms, timings = acc.write_atomic(dest)

    assert final_path.suffix == f".{preferred_audio_ext()}"
    assert final_path.is_file()
    assert not list(final_path.parent.glob("*.tmp"))

    # Verify silence spacing: 500ms + 900ms + 1000ms + 250ms + 500ms + 250ms = 3400ms
    assert dur_ms == 3400
    assert timings[0].start_ms == 0 and timings[0].end_ms == 500
    assert timings[1].start_ms == 1400 and timings[1].end_ms == 2400
    assert timings[2].start_ms == 2650 and timings[2].end_ms == 3150

    for prev, nxt in zip(timings, timings[1:]):
        assert prev.end_ms < nxt.start_ms

    info = sf.info(str(final_path))
    assert info.samplerate == SAMPLE_RATE
    assert info.duration == pytest.approx(3.4, abs=0.15)


def test_failed_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    acc = ChapterAudioAccumulator()
    acc.add_segment(
        TextSegment(0, "Hello", 0, 5, "paragraph"),
        np.zeros(SAMPLE_RATE // 4, dtype=np.float32),
        "zonos_savannah",
        is_last=True,
    )

    def broken_write(path, *_args, **_kwargs):
        Path(path).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(sf, "write", broken_write)
    dest = tmp_path / "ch_001.mp3"
    with pytest.raises(OSError, match="disk full"):
        acc.write_atomic(dest)

    assert not dest.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_loudness_leveling_edge_fades_and_clause_breaks() -> None:
    acc = ChapterAudioAccumulator()
    t = np.linspace(0, 0.5, SAMPLE_RATE // 2, dtype=np.float32)
    quiet_tone = 0.05 * np.sin(2 * np.pi * 220 * t)
    loud_tone = 0.45 * np.sin(2 * np.pi * 220 * t)

    acc.add_segment(TextSegment(0, '"Yes,"', 0, 6, "clause"), quiet_tone, "zonos_imogen")
    acc.add_segment(
        TextSegment(1, "Arthur said.", 7, 19, "paragraph"),
        loud_tone,
        "zonos_rupert",
        is_last=True,
    )

    wave = acc.build_waveform()
    # First sample and segment transition edges start/end smoothly at zero (no click/pop)
    assert abs(float(wave[0])) < 1e-4
    seg0_end = SAMPLE_RATE // 2
    assert abs(float(wave[seg0_end - 1])) < 1e-4
    # Clause pause is 55 ms
    assert acc.timings[1].start_ms == 555

    # Loudness between quiet and loud character voices is balanced smoothly
    rms0 = float(np.sqrt(np.mean(wave[1000 : seg0_end - 1000] ** 2)))
    seg1_start = int(round(0.555 * SAMPLE_RATE))
    seg1_end = seg1_start + SAMPLE_RATE // 2
    rms1 = float(np.sqrt(np.mean(wave[seg1_start + 1000 : seg1_end - 1000] ** 2)))
    assert abs(rms0 - rms1) < 0.08


def test_streaming_writer_matches_timestamps_and_cleans_up_on_abort(tmp_path: Path) -> None:
    from app.core.audio_store import StreamingChapterAudioWriter

    dest = tmp_path / "audio" / "ch_001.mp3"
    writer = StreamingChapterAudioWriter(dest)
    s0 = TextSegment(0, "Chapter 1", 0, 9, "heading")
    s1 = TextSegment(1, "First sentence.", 11, 26, "sentence")
    s2 = TextSegment(2, "Second sentence.", 27, 43, "paragraph")

    writer.add_segment(
        s0, np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1, "zonos_savannah"
    )
    writer.add_segment(s1, np.ones(SAMPLE_RATE, dtype=np.float32) * 0.1, "zonos_savannah")
    writer.add_segment(
        s2,
        np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1,
        "zonos_savannah",
        is_last=True,
    )
    final_path, dur_ms, timings = writer.finalize()

    assert final_path.is_file()
    assert not list(final_path.parent.glob("*.tmp"))
    assert dur_ms == 3400
    assert timings[0].start_ms == 0 and timings[0].end_ms == 500
    assert timings[1].start_ms == 1400 and timings[1].end_ms == 2400
    assert timings[2].start_ms == 2650 and timings[2].end_ms == 3150

    info = sf.info(str(final_path))
    assert info.samplerate == SAMPLE_RATE
    assert info.duration == pytest.approx(3.4, abs=0.15)

    # Abort leaves no partial temp or final file
    dest2 = tmp_path / "audio" / "ch_002.mp3"
    w2 = StreamingChapterAudioWriter(dest2)
    w2.add_segment(s0, np.ones(SAMPLE_RATE // 2, dtype=np.float32) * 0.1, "zonos_savannah")
    w2.abort()
    assert not dest2.with_suffix(f".{preferred_audio_ext()}").exists()
    assert not list(dest2.parent.glob("*.tmp"))
