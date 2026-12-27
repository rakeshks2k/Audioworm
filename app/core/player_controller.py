"""Audio playback controller wrapping QMediaPlayer with Reading Mode binary-search sync."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer

from app.core.security import PathSafetyError, safe_join
from app.core.storage import VALID_SPEED_MAX, VALID_SPEED_MIN, BookStorage

SYNC_POLL_MS = 120
SAVE_INTERVAL_MS = 5000
SKIP_BACK_MS = 15000
SKIP_FORWARD_MS = 30000
CROSSFADE_MS = 400
CROSSFADE_STEP_MS = 25
PRELOAD_LEAD_MS = 2000


def clamp_playback_rate(rate: float) -> float:
    """Clamp playback speed to supported range [0.2, 3.0]."""
    return round(max(VALID_SPEED_MIN, min(VALID_SPEED_MAX, float(rate))), 2)


def clamp_volume(volume: float) -> float:
    """Clamp volume to [0.0, 1.0]."""
    return max(0.0, min(1.0, float(volume)))


def find_segment_index_at_ms(
    segments: Sequence[dict[str, Any]],
    position_ms: int,
    *,
    starts: Sequence[int] | None = None,
) -> int | None:
    """Binary search active sentence index for position_ms without inter-sentence flicker."""
    if not segments:
        return None
    pos = max(0, int(position_ms))
    if starts is None:
        starts = [int(s["start_ms"]) for s in segments]
    idx = bisect_right(starts, pos) - 1
    if idx < 0:
        return 0 if pos <= int(segments[0]["end_ms"]) else None
    return min(idx, len(segments) - 1)


def find_segment_at_char(
    segments: Sequence[dict[str, Any]],
    char_pos: int,
    *,
    starts: Sequence[int] | None = None,
) -> dict[str, Any] | None:
    """Binary search sentence containing or immediately preceding char_pos."""
    if not segments:
        return None
    pos = max(0, int(char_pos))
    if starts is None:
        starts = [int(s["char_start"]) for s in segments]
    idx = bisect_right(starts, pos) - 1
    idx = max(idx, 0)
    seg = segments[idx]
    if pos <= int(seg["char_end"]) + 3:
        return seg
    if idx + 1 < len(segments) and pos >= int(segments[idx + 1]["char_start"]) - 2:
        return segments[idx + 1]
    return seg


class PlayerController(QObject):
    """Coordinates QMediaPlayer, chapter transitions, position persistence, and sync."""

    book_changed = Signal(str)
    chapter_changed = Signal(int)
    playback_state_changed = Signal(bool)
    position_updated = Signal(int, int)  # position_ms, duration_ms
    active_segment_changed = Signal(int)  # segment idx or -1
    rate_changed = Signal(float)
    volume_changed = Signal(float)
    muted_changed = Signal(bool)
    sleep_timer_changed = Signal(str)  # '', '15m', 'End of ch.'
    error_occurred = Signal(str)

    def __init__(self, storage: BookStorage, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.storage = storage

        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._standby_player = QMediaPlayer(self)
        self._standby_audio_out = QAudioOutput(self)
        self._media_devices = QMediaDevices(self)
        self._media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)
        self._preloaded_ch_idx: int | None = None
        self._preloaded_ch_data: dict[str, Any] | None = None
        self._preloaded_audio_path: Path | None = None
        self._xfade_step: int = 0
        self._xfade_steps_total: int = max(1, CROSSFADE_MS // CROSSFADE_STEP_MS)
        self._xfade_timer = QTimer(self)
        self._xfade_timer.setInterval(CROSSFADE_STEP_MS)
        self._xfade_timer.timeout.connect(self._on_xfade_tick)

        self._book_id: str | None = None
        self._translation_id: int | None = None
        self._target_language: str = ""
        self._chapters: list[dict[str, Any]] = []
        self._chapter_by_idx: dict[int, dict[str, Any]] = {}
        self._audio_path_counts: Counter[str] = Counter()
        self._ready_chapter_indices: list[int] = []
        self._current_chapter_idx: int = 0
        self._segments: list[dict[str, Any]] = []
        self._seg_start_ms: list[int] = []
        self._active_segment_idx: int = -1
        self._pending_seek_ms: int | None = None
        self._pending_autoplay: bool = False
        self._pending_source_url: QUrl | None = None
        self._last_known_pos_ms: int = 0
        self._last_emitted_pos_dur: tuple[int, int] | None = None
        self._current_duration_ms: int = 0
        self._chapter_offset_ms: int = 0
        self._is_shared_container: bool = False
        self._current_audio_path: Path | None = None

        # Restore persisted playback rate & volume safely
        try:
            saved_rate = float(self.storage.get_setting("playback_rate", "1.0"))
        except ValueError:
            saved_rate = 1.0
        try:
            saved_vol = float(self.storage.get_setting("playback_volume", "0.85"))
        except ValueError:
            saved_vol = 0.85

        self._rate = clamp_playback_rate(saved_rate)
        self._volume = clamp_volume(saved_vol)
        self._muted = self.storage.get_setting("playback_muted", "0") == "1"

        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(SYNC_POLL_MS)
        self._sync_timer.timeout.connect(self._on_sync_tick)

        self._save_timer = QTimer(self)
        self._save_timer.setInterval(SAVE_INTERVAL_MS)
        self._save_timer.timeout.connect(self.save_position_now)

        self._prefs_save_timer = QTimer(self)
        self._prefs_save_timer.setSingleShot(True)
        self._prefs_save_timer.setInterval(300)
        self._prefs_save_timer.timeout.connect(self._flush_pending_prefs)
        self._dirty_rate: float | None = None
        self._dirty_volume: float | None = None

        self._sleep_remaining_sec: int = 0
        self._sleep_end_of_chapter: bool = False
        self._last_sleep_label: str = ""
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setInterval(1000)
        self._sleep_timer.timeout.connect(self._on_sleep_tick)

        self._wire_players()

    def _set_chapters(self, chapters: list[dict[str, Any]]) -> None:
        self._chapters = chapters
        self._chapter_by_idx = {int(c["idx"]): c for c in chapters}
        self._audio_path_counts = Counter(
            str(c.get("audio_path") or "") for c in chapters if c.get("audio_path")
        )
        self._ready_chapter_indices = sorted(
            int(c["idx"]) for c in chapters if c["status"] == "ready"
        )

    def _set_segments(self, segments: list[dict[str, Any]]) -> None:
        self._segments = segments
        self._seg_start_ms = [int(s["start_ms"]) for s in segments]

    def _flush_pending_prefs(self) -> None:
        if self._dirty_rate is not None:
            self.storage.set_setting("playback_rate", f"{self._dirty_rate:.2f}")
            self._dirty_rate = None
        if self._dirty_volume is not None:
            self.storage.set_setting("playback_volume", f"{self._dirty_volume:.2f}")
            self._dirty_volume = None

    def _wire_players(self) -> None:
        self._ensure_audio_output_ready()
        self._player.setAudioOutput(self._audio_out)
        self._standby_player.setAudioOutput(self._standby_audio_out)
        self._player.setPlaybackRate(self._rate)
        self._audio_out.setVolume(self._volume)
        self._audio_out.setMuted(self._muted)
        self._standby_player.setPlaybackRate(self._rate)
        self._standby_audio_out.setVolume(0.0)
        self._standby_audio_out.setMuted(self._muted)
        for p in (self._player, self._standby_player):
            p.playbackStateChanged.connect(
                lambda st, src=p: self._on_qt_state_changed(st, src)
            )
            p.mediaStatusChanged.connect(
                lambda st, src=p: self._on_qt_media_status(st, src)
            )
            p.durationChanged.connect(lambda d, src=p: self._on_qt_duration(d, src))
            p.errorOccurred.connect(
                lambda err, msg, src=p: self._on_qt_error(err, msg, src)
            )

    def _release_media_players(self, *, recreate: bool = True) -> None:
        """Destroy current QMediaPlayer instances so Windows FFmpeg file locks close."""
        for p in (self._player, self._standby_player):
            try:
                p.blockSignals(True)
                p.stop()
                p.setSource(QUrl())
                p.setAudioOutput(None)
            except Exception:
                pass
            p.deleteLater()
        if recreate:
            self._player = QMediaPlayer(self)
            self._standby_player = QMediaPlayer(self)
            self._wire_players()

    def shutdown(self) -> None:
        """Stop all timers and release media players without allocating replacements."""
        self._cancel_crossfade_and_standby()
        self._sync_timer.stop()
        self._save_timer.stop()
        self._prefs_save_timer.stop()
        self._sleep_timer.stop()
        self._release_media_players(recreate=False)

    def _on_audio_outputs_changed(self) -> None:
        self._ensure_audio_output_ready()

    def _ensure_audio_output_ready(self) -> None:
        """Keep QAudioOutput synced to the active system audio output, volume, and mute state."""
        default_dev = QMediaDevices.defaultAudioOutput()
        for out in (self._audio_out, self._standby_audio_out):
            if not default_dev.isNull() and out.device() != default_dev:
                out.setDevice(default_dev)
            out.setMuted(self._muted)
        if not self._xfade_timer.isActive():
            self._audio_out.setVolume(self._volume)
        self._standby_audio_out.setVolume(0.0)

    @property
    def book_id(self) -> str | None:
        return self._book_id

    @property
    def translation_id(self) -> int | None:
        return self._translation_id

    @property
    def target_language(self) -> str:
        return self._target_language

    @property
    def chapters(self) -> list[dict[str, Any]]:
        return list(self._chapters)

    @property
    def current_chapter_idx(self) -> int:
        return self._current_chapter_idx

    @property
    def segments(self) -> list[dict[str, Any]]:
        return self._segments

    @property
    def active_segment_idx(self) -> int:
        return self._active_segment_idx

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def volume(self) -> float:
        return self._volume

    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def position_ms(self) -> int:
        if self._pending_seek_ms is not None:
            return self._pending_seek_ms
        if (
            self._player.source().isEmpty()
            or self._player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
        ):
            return self._last_known_pos_ms
        rel = max(0, int(self._player.position()) - self._chapter_offset_ms)
        if self._is_shared_container and self._current_duration_ms > 0:
            return min(rel, self._current_duration_ms)
        return rel

    def duration_ms(self) -> int:
        if self._is_shared_container and self._current_duration_ms > 0:
            return self._current_duration_ms
        dur = int(self._player.duration())
        if dur > 0 and self._chapter_offset_ms > 0:
            return max(0, dur - self._chapter_offset_ms)
        return dur if dur > 0 else self._current_duration_ms

    def current_chapter(self) -> dict[str, Any] | None:
        return self._chapter_by_idx.get(self._current_chapter_idx)

    def _load_chapters_for_variant(
        self, book_id: str, translation_id: int | None
    ) -> list[dict[str, Any]]:
        if translation_id is None:
            return self.storage.get_chapters(book_id, include_text=False)
        rows = self.storage.get_translation_chapters(translation_id, include_text=False)
        normalized: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["status"] = str(row.get("audio_status") or "waiting")
            item["audio_start_ms"] = 0
            normalized.append(item)
        return normalized

    def _segments_for_loaded_chapter(self, ch_row_id: int) -> list[dict[str, Any]]:
        if self._translation_id is not None:
            return self.storage.get_translation_segments(ch_row_id)
        return self.storage.get_chapter_segments(ch_row_id)

    def _audio_root_for_current(self) -> Path:
        if self._book_id is None:
            raise RuntimeError("No book is currently loaded.")
        if self._translation_id is not None:
            return self.storage.translation_audio_dir(self._book_id, self._target_language)
        return safe_join(self.storage.book_dir(self._book_id), "audio")

    def load_book(
        self,
        book_id: str,
        chapter_idx: int | None = None,
        position_ms: int | None = None,
        autoplay: bool = False,
        *,
        translation_id: int | None = None,
    ) -> bool:
        """Load a book (or a saved translation variant) at the requested chapter & position."""
        book = self.storage.get_book(book_id)
        if book is None:
            return False

        target_lang = ""
        if translation_id is not None:
            trans = self.storage.get_translation(translation_id)
            if trans is None or str(trans["book_id"]) != book_id:
                return False
            target_lang = str(trans["target_language"])

        chapters = self._load_chapters_for_variant(book_id, translation_id)
        if not chapters:
            return False

        if self._book_id and (
            self._book_id != book_id or self._translation_id != translation_id
        ):
            self.save_position_now()

        self._book_id = book_id
        self._translation_id = translation_id
        self._target_language = target_lang
        self._set_chapters(chapters)

        saved_trans_pos = (
            self.storage.get_translation_playback_position(book_id, translation_id)
            if translation_id is not None
            else None
        )
        if chapter_idx is not None and chapter_idx >= 0:
            target_ch = int(chapter_idx)
        elif translation_id is None:
            target_ch = int(book.get("current_chapter") or 0)
        elif saved_trans_pos is not None:
            target_ch = int(saved_trans_pos[0])
        else:
            target_ch = 0
        if target_ch >= len(chapters):
            target_ch = 0

        # Ensure target chapter has audio if autoplay requested; else find first ready
        ready_chapters = [int(c["idx"]) for c in chapters if c["status"] == "ready"]
        if not any(int(c["idx"]) == target_ch and c["status"] == "ready" for c in chapters):
            if ready_chapters:
                target_ch = ready_chapters[0]
                target_pos = 0
            else:
                target_pos = 0
        else:
            if position_ms is not None:
                target_pos = max(0, int(position_ms))
            elif translation_id is None:
                target_pos = max(0, int(book.get("position_ms") or 0))
            elif saved_trans_pos is not None and int(saved_trans_pos[0]) == target_ch:
                target_pos = max(0, int(saved_trans_pos[1]))
            else:
                target_pos = 0

        self.book_changed.emit(book_id)
        return self.load_chapter(target_ch, start_ms=target_pos, autoplay=autoplay)

    def refresh_chapters(self) -> None:
        """Reload chapter metadata when background generation finishes another chapter."""
        if not self._book_id:
            return
        self._set_chapters(
            self._load_chapters_for_variant(self._book_id, self._translation_id)
        )

    def load_chapter(
        self, chapter_idx: int, start_ms: int = 0, autoplay: bool = False
    ) -> bool:
        """Load a specific chapter's audio and segments without resetting book context."""
        if not self._book_id:
            return False
        ch = self._chapter_by_idx.get(chapter_idx)
        if ch is None:
            return False
        self._cancel_crossfade_and_standby()

        self._current_chapter_idx = int(ch["idx"])
        self._set_segments(self._segments_for_loaded_chapter(int(ch["id"])))
        self._active_segment_idx = -1
        self._last_emitted_pos_dur = None
        self._chapter_offset_ms = max(0, int(ch.get("audio_start_ms") or 0))
        self._current_duration_ms = max(0, int(ch.get("duration_ms") or 0))
        safe_start = max(0, int(start_ms))
        if self._current_duration_ms > 0:
            safe_start = min(safe_start, max(0, self._current_duration_ms - 50))
        self._last_known_pos_ms = safe_start

        audio_str = str(ch.get("audio_path") or "")
        same_file_count = self._audio_path_counts.get(audio_str, 0) if audio_str else 0
        self._is_shared_container = bool(
            audio_str and (same_file_count > 1 or self._chapter_offset_ms > 0)
        )

        if ch.get("status") == "ready" and audio_str:
            audio_path = Path(audio_str)
            try:
                audio_dir = self._audio_root_for_current()
                resolved_audio = audio_path.resolve()
                resolved_audio.relative_to(audio_dir.resolve())
            except PathSafetyError, ValueError:
                self.error_occurred.emit("Audio file path is invalid.")
                return False
            if not resolved_audio.is_file():
                self.error_occurred.emit("Audio file is missing for this chapter.")
                return False

            reusing_source = (
                self._current_audio_path == resolved_audio
                and not self._player.source().isEmpty()
                and self._player.mediaStatus()
                not in (
                    QMediaPlayer.MediaStatus.NoMedia,
                    QMediaPlayer.MediaStatus.InvalidMedia,
                    QMediaPlayer.MediaStatus.EndOfMedia,
                )
            )
            self._current_audio_path = resolved_audio
            self._player.setPlaybackRate(self._rate)
            if reusing_source:
                self._pending_source_url = None
                if self._player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia:
                    self._pending_seek_ms = safe_start
                    self._pending_autoplay = autoplay
                else:
                    self._pending_seek_ms = None
                    self._pending_autoplay = False
                    self._player.setPosition(self._chapter_offset_ms + safe_start)
                    if autoplay:
                        self._ensure_audio_output_ready()
                        self._player.play()
                    else:
                        self._player.pause()
            else:
                new_url = QUrl.fromLocalFile(str(resolved_audio))
                self._pending_source_url = new_url
                self._pending_seek_ms = safe_start
                self._pending_autoplay = autoplay
                self._player.setSource(new_url)
                if (
                    autoplay
                    and self._player.source() == new_url
                    and self._player.mediaStatus()
                    in (
                        QMediaPlayer.MediaStatus.LoadedMedia,
                        QMediaPlayer.MediaStatus.BufferedMedia,
                    )
                ):
                    self._pending_source_url = None
                    target_ms = self._chapter_offset_ms + safe_start
                    if target_ms > 0:
                        self._player.setPosition(target_ms)
                    self._pending_seek_ms = None
                    self._pending_autoplay = False
                    self._ensure_audio_output_ready()
                    self._player.play()
        else:
            self._current_audio_path = None
            self._is_shared_container = False
            self._chapter_offset_ms = 0
            self._pending_source_url = None
            self._pending_seek_ms = None
            self._pending_autoplay = False
            self._player.stop()
            self._player.setSource(QUrl())

        self.chapter_changed.emit(self._current_chapter_idx)
        self.position_updated.emit(safe_start, self._current_duration_ms)
        self._update_active_segment(safe_start)
        return True

    def play(self) -> None:
        if not self._book_id:
            return
        ch = self.current_chapter()
        if ch is None or ch.get("status") != "ready":
            return
        if self._player.source().isEmpty() or self._player.mediaStatus() in (
            QMediaPlayer.MediaStatus.NoMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
            QMediaPlayer.MediaStatus.EndOfMedia,
        ):
            restart_ms = self._last_known_pos_ms
            if (
                self._current_duration_ms > 500
                and restart_ms >= self._current_duration_ms - 500
            ):
                restart_ms = 0
            self.load_chapter(
                self._current_chapter_idx,
                start_ms=restart_ms,
                autoplay=True,
            )
            return
        self._ensure_audio_output_ready()
        self._player.setPlaybackRate(self._rate)
        if (
            self._pending_seek_ms is not None
            or self._player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia
        ):
            self._pending_autoplay = True
            return
        self._player.play()

    def pause(self) -> None:
        self._cancel_crossfade_and_standby()
        self._player.pause()
        self.save_position_now()

    def toggle_play_pause(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def seek_ms(self, pos_ms: int) -> None:
        self._cancel_crossfade_and_standby()
        dur = self.duration_ms()
        clamped = max(0, min(pos_ms, dur)) if dur > 0 else max(0, pos_ms)
        self._last_known_pos_ms = clamped
        if not self._player.source().isEmpty():
            if self._player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia:
                self._pending_seek_ms = clamped
            else:
                self._player.setPosition(self._chapter_offset_ms + clamped)
        self.position_updated.emit(clamped, dur)
        self._update_active_segment(clamped)

    def skip_back(self, delta_ms: int = SKIP_BACK_MS) -> None:
        if not self._book_id:
            return
        pos = self.position_ms()
        if pos >= delta_ms:
            self.seek_ms(pos - delta_ms)
            return
        # Jump back into previous ready chapter if near start
        rem = delta_ms - pos
        prev_idx = self._find_adjacent_ready_chapter(-1)
        if prev_idx is not None:
            prev_ch = next(c for c in self._chapters if int(c["idx"]) == prev_idx)
            prev_dur = max(0, int(prev_ch.get("duration_ms") or 0))
            target = max(0, prev_dur - rem)
            self.load_chapter(prev_idx, start_ms=target, autoplay=self.is_playing())
        else:
            self.seek_ms(0)

    def skip_forward(self, delta_ms: int = SKIP_FORWARD_MS) -> None:
        if not self._book_id:
            return
        pos = self.position_ms()
        dur = self.duration_ms()
        if dur <= 0 or pos + delta_ms < dur:
            self.seek_ms(pos + delta_ms)
            return
        next_idx = self._find_adjacent_ready_chapter(+1)
        if next_idx is not None:
            self.load_chapter(next_idx, start_ms=0, autoplay=self.is_playing())
        else:
            self.seek_ms(dur)

    def previous_chapter(self) -> None:
        if not self._book_id:
            return
        # If more than 3 seconds into chapter, restart chapter; else go to previous
        if self.position_ms() > 3000:
            self.seek_ms(0)
            return
        prev_idx = self._find_adjacent_ready_chapter(-1)
        if prev_idx is not None:
            self.load_chapter(prev_idx, start_ms=0, autoplay=self.is_playing())
        else:
            self.seek_ms(0)

    def next_chapter(self) -> None:
        if not self._book_id:
            return
        next_idx = self._find_adjacent_ready_chapter(+1)
        if next_idx is not None:
            self.load_chapter(next_idx, start_ms=0, autoplay=self.is_playing())

    def flush_pending_prefs(self) -> None:
        if self._prefs_save_timer.isActive():
            self._prefs_save_timer.stop()
        self._flush_pending_prefs()

    def set_playback_rate(self, rate: float, *, persist_now: bool = True) -> None:
        self._rate = clamp_playback_rate(rate)
        self._player.setPlaybackRate(self._rate)
        self._standby_player.setPlaybackRate(self._rate)
        self._dirty_rate = self._rate
        if persist_now:
            self._flush_pending_prefs()
        else:
            self._prefs_save_timer.start()
        self.rate_changed.emit(self._rate)

    def step_rate(self, delta: float) -> None:
        self.set_playback_rate(self._rate + delta)

    def set_volume(self, volume: float, *, persist_now: bool = True) -> None:
        self._volume = clamp_volume(volume)
        if not self._xfade_timer.isActive():
            self._audio_out.setVolume(self._volume)
        self._dirty_volume = self._volume
        if persist_now:
            self._flush_pending_prefs()
        else:
            self._prefs_save_timer.start()
        self.volume_changed.emit(self._volume)
        if self._volume > 0.0 and self._muted:
            self.set_muted(False)

    def step_volume(self, delta: float) -> None:
        self.set_volume(self._volume + delta)

    @property
    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        flag = bool(muted)
        self._muted = flag
        self._audio_out.setMuted(flag)
        self._standby_audio_out.setMuted(flag)
        self.storage.set_setting("playback_muted", "1" if flag else "0")
        self.muted_changed.emit(flag)

    def toggle_mute(self) -> None:
        self.set_muted(not self._muted)

    def save_position_now(self) -> None:
        self._flush_pending_prefs()
        if not self._book_id:
            return
        pos = self.position_ms()
        self._last_known_pos_ms = pos
        if self._translation_id is None:
            self.storage.save_playback_position(
                self._book_id, self._current_chapter_idx, pos, touch_last_played=True
            )
        else:
            self.storage.save_translation_playback_position(
                self._book_id,
                self._translation_id,
                self._current_chapter_idx,
                pos,
                touch_last_played=True,
            )

    def clear_book(self) -> None:
        self.save_position_now()
        self._cancel_crossfade_and_standby()
        self._sync_timer.stop()
        self._save_timer.stop()
        self._book_id = None
        self._translation_id = None
        self._target_language = ""
        self._set_chapters([])
        self._set_segments([])
        self._active_segment_idx = -1
        self._last_emitted_pos_dur = None
        self._chapter_offset_ms = 0
        self._is_shared_container = False
        self._current_audio_path = None
        self._current_duration_ms = 0
        self._last_known_pos_ms = 0
        self._pending_source_url = None
        self._pending_seek_ms = None
        self._pending_autoplay = False
        self._release_media_players()

    def _find_adjacent_ready_chapter(self, direction: int) -> int | None:
        ordered = self._ready_chapter_indices
        if not ordered:
            return None
        if direction > 0:
            pos = bisect_right(ordered, self._current_chapter_idx)
            return ordered[pos] if pos < len(ordered) else None
        pos = bisect_left(ordered, self._current_chapter_idx) - 1
        return ordered[pos] if pos >= 0 else None

    def _update_active_segment(self, pos_ms: int) -> None:
        seg_idx = find_segment_index_at_ms(
            self._segments, pos_ms, starts=self._seg_start_ms
        )
        resolved = -1 if seg_idx is None else seg_idx
        if resolved != self._active_segment_idx:
            self._active_segment_idx = resolved
            self.active_segment_changed.emit(resolved)

    def _advance_virtual_chapter_or_finish(self, raw_pos: int) -> None:
        if self._sleep_end_of_chapter:
            self._sleep_end_of_chapter = False
            self._last_sleep_label = ""
            self.sleep_timer_changed.emit("")
            self._player.pause()
            self._last_known_pos_ms = self._current_duration_ms
            self.save_position_now()
            self.position_updated.emit(self._last_known_pos_ms, self._current_duration_ms)
            return

        next_idx = self._find_adjacent_ready_chapter(+1)
        if next_idx is None:
            self._player.pause()
            self._last_known_pos_ms = self._current_duration_ms
            self.save_position_now()
            self.position_updated.emit(self._last_known_pos_ms, self._current_duration_ms)
            return

        next_ch = self._chapter_by_idx[next_idx]
        next_audio_str = str(next_ch.get("audio_path") or "").strip()
        next_offset = max(0, int(next_ch.get("audio_start_ms") or 0))
        next_dur = max(0, int(next_ch.get("duration_ms") or 0))
        same_file = (
            bool(next_audio_str)
            and self._current_audio_path is not None
            and Path(next_audio_str).resolve() == self._current_audio_path
        )
        if same_file and -60 <= (raw_pos - next_offset) <= 300:
            self._current_chapter_idx = next_idx
            self._chapter_offset_ms = next_offset
            self._current_duration_ms = next_dur
            self._set_segments(self._segments_for_loaded_chapter(int(next_ch["id"])))
            self._active_segment_idx = -1
            self._last_emitted_pos_dur = (max(0, raw_pos - next_offset), next_dur)
            rel = max(0, raw_pos - next_offset)
            self._last_known_pos_ms = rel
            self.chapter_changed.emit(next_idx)
            self.position_updated.emit(rel, next_dur)
            self._update_active_segment(rel)
            return

        self.load_chapter(next_idx, start_ms=0, autoplay=True)

    def _cancel_crossfade_and_standby(self) -> None:
        if self._xfade_timer.isActive():
            self._xfade_timer.stop()
        self._audio_out.setVolume(self._volume)
        self._standby_player.stop()
        self._standby_player.setSource(QUrl())
        self._standby_audio_out.setVolume(0.0)
        self._preloaded_ch_idx = None
        self._preloaded_ch_data = None
        self._preloaded_audio_path = None

    def _preload_next_chapter(self, next_idx: int) -> None:
        if not self._book_id:
            return
        ch = self._chapter_by_idx.get(next_idx)
        if ch is None or ch.get("status") != "ready" or not ch.get("audio_path"):
            return
        try:
            audio_dir = self._audio_root_for_current()
            resolved_audio = Path(str(ch["audio_path"])).resolve()
            resolved_audio.relative_to(audio_dir.resolve())
        except PathSafetyError, ValueError:
            return
        if not resolved_audio.is_file():
            return
        self._preloaded_ch_idx = next_idx
        self._preloaded_ch_data = ch
        self._preloaded_audio_path = resolved_audio
        self._standby_audio_out.setVolume(0.0)
        self._standby_audio_out.setMuted(self._muted)
        self._standby_player.setPlaybackRate(self._rate)
        self._standby_player.stop()
        self._standby_player.setSource(QUrl.fromLocalFile(str(resolved_audio)))

    def _start_chapter_crossfade(self) -> None:
        if (
            self._preloaded_ch_idx is None
            or self._preloaded_ch_data is None
            or self._preloaded_audio_path is None
        ):
            return
        ch = self._preloaded_ch_data
        next_idx = self._preloaded_ch_idx
        next_path = self._preloaded_audio_path

        # Swap active and standby player pairs so the incoming chapter drives UI sync
        self._player, self._standby_player = self._standby_player, self._player
        self._audio_out, self._standby_audio_out = (
            self._standby_audio_out,
            self._audio_out,
        )
        self._preloaded_ch_idx = None
        self._preloaded_ch_data = None
        self._preloaded_audio_path = None

        self._current_chapter_idx = next_idx
        self._set_segments(self._segments_for_loaded_chapter(int(ch["id"])))
        self._active_segment_idx = -1
        self._last_emitted_pos_dur = None
        self._chapter_offset_ms = max(0, int(ch.get("audio_start_ms") or 0))
        self._current_duration_ms = max(0, int(ch.get("duration_ms") or 0))
        self._current_audio_path = next_path
        self._last_known_pos_ms = 0
        self._pending_source_url = None
        self._pending_seek_ms = None
        self._pending_autoplay = False

        self._audio_out.setVolume(0.0)
        self._audio_out.setMuted(self._muted)
        self._player.setPlaybackRate(self._rate)
        self._player.play()

        self._xfade_step = 0
        self._xfade_timer.start()

        self.chapter_changed.emit(self._current_chapter_idx)
        self.position_updated.emit(0, self._current_duration_ms)
        self._update_active_segment(0)

    def _on_xfade_tick(self) -> None:
        self._xfade_step += 1
        frac = min(1.0, self._xfade_step / max(1, self._xfade_steps_total))
        angle = frac * (math.pi * 0.5)
        self._audio_out.setVolume(self._volume * math.sin(angle))
        self._standby_audio_out.setVolume(self._volume * math.cos(angle))
        if frac >= 1.0:
            self._xfade_timer.stop()
            self._audio_out.setVolume(self._volume)
            self._standby_player.stop()
            self._standby_player.setSource(QUrl())
            self._standby_audio_out.setVolume(0.0)

    def _on_sync_tick(self) -> None:
        if (
            self._is_shared_container
            and self._current_duration_ms > 0
            and self.is_playing()
        ):
            raw_pos = int(self._player.position())
            rel_pos = raw_pos - self._chapter_offset_ms
            has_next = self._find_adjacent_ready_chapter(+1) is not None
            threshold = (
                self._current_duration_ms - 40
                if (has_next or self._sleep_end_of_chapter)
                else self._current_duration_ms + 50
            )
            if rel_pos >= threshold:
                self._advance_virtual_chapter_or_finish(raw_pos)
                return
        pos = self.position_ms()
        self._last_known_pos_ms = pos
        dur = self.duration_ms()

        if (
            not self._is_shared_container
            and not self._sleep_end_of_chapter
            and not self._xfade_timer.isActive()
            and self.is_playing()
            and dur > 1200
        ):
            next_idx = self._find_adjacent_ready_chapter(+1)
            if next_idx is not None:
                rem = dur - pos
                if rem <= PRELOAD_LEAD_MS and self._preloaded_ch_idx != next_idx:
                    self._preload_next_chapter(next_idx)
                elif (
                    rem <= CROSSFADE_MS
                    and self._preloaded_ch_idx == next_idx
                    and self._standby_player.mediaStatus()
                    in (
                        QMediaPlayer.MediaStatus.LoadedMedia,
                        QMediaPlayer.MediaStatus.BufferedMedia,
                    )
                ):
                    self._start_chapter_crossfade()
                    return

        pos_dur = (pos, dur)
        if pos_dur != self._last_emitted_pos_dur:
            self._last_emitted_pos_dur = pos_dur
            self.position_updated.emit(pos, dur)
        self._update_active_segment(pos)

    def _on_qt_state_changed(
        self, state: QMediaPlayer.PlaybackState, src: QMediaPlayer | None = None
    ) -> None:
        if src is not None and src is not self._player:
            return
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if playing:
            self._sync_timer.start()
            self._save_timer.start()
        else:
            self._sync_timer.stop()
            self._save_timer.stop()
        self.playback_state_changed.emit(playing)

    def _on_qt_media_status(
        self, status: QMediaPlayer.MediaStatus, src: QMediaPlayer | None = None
    ) -> None:
        if src is not None and src is not self._player:
            return
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            # Ignore stale LoadedMedia/BufferedMedia from the prior source while
            # switching books/chapters so _pending_autoplay is never consumed early.
            if (
                (src is None or src is self._player)
                and self._pending_source_url is not None
                and self._player.source() != self._pending_source_url
            ):
                return
            self._pending_source_url = None
            if self._pending_seek_ms is not None:
                target_ms = self._chapter_offset_ms + self._pending_seek_ms
                if target_ms > 0:
                    self._player.setPosition(target_ms)
                self._pending_seek_ms = None
            if self._pending_autoplay:
                self._pending_autoplay = False
                self._ensure_audio_output_ready()
                self._player.setPlaybackRate(self._rate)
                self._player.play()
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._sleep_end_of_chapter:
                self._sleep_end_of_chapter = False
                self._last_sleep_label = ""
                self.sleep_timer_changed.emit("")
                self.save_position_now()
                self.playback_state_changed.emit(False)
                return
            next_idx = self._find_adjacent_ready_chapter(+1)
            if next_idx is not None:
                if (
                    self._preloaded_ch_idx == next_idx
                    and self._standby_player.mediaStatus()
                    in (
                        QMediaPlayer.MediaStatus.LoadedMedia,
                        QMediaPlayer.MediaStatus.BufferedMedia,
                    )
                ):
                    self._start_chapter_crossfade()
                else:
                    self.load_chapter(next_idx, start_ms=0, autoplay=True)
            else:
                self._last_known_pos_ms = self._current_duration_ms
                self.save_position_now()
                self.playback_state_changed.emit(False)

    def _on_qt_duration(self, dur_ms: int, src: QMediaPlayer | None = None) -> None:
        if src is not None and src is not self._player:
            return
        if dur_ms > 0:
            if self._is_shared_container and self._current_duration_ms > 0:
                return
            if self._chapter_offset_ms > 0:
                self._current_duration_ms = max(0, int(dur_ms) - self._chapter_offset_ms)
            else:
                self._current_duration_ms = int(dur_ms)
            pos_now = self.position_ms()
            self._last_emitted_pos_dur = (pos_now, self._current_duration_ms)
            self.position_updated.emit(pos_now, self._current_duration_ms)

    def _on_qt_error(self, _err, err_str: str, src: QMediaPlayer | None = None) -> None:
        if src is not None and src is not self._player:
            return
        self.storage.logger.error("QMediaPlayer error: %s", err_str)
        self.error_occurred.emit("Could not play this chapter audio.")

    def sleep_timer_label(self) -> str:
        """Return compact label for active sleep timer or empty string."""
        if self._sleep_end_of_chapter:
            return "End of ch."
        if self._sleep_remaining_sec > 0:
            mins = max(1, (self._sleep_remaining_sec + 59) // 60)
            return f"{mins}m"
        return ""

    def _emit_sleep_label_if_changed(self) -> None:
        lbl = self.sleep_timer_label()
        if lbl != self._last_sleep_label:
            self._last_sleep_label = lbl
            self.sleep_timer_changed.emit(lbl)

    def set_sleep_timer_minutes(self, minutes: int) -> None:
        """Pause playback automatically after the given number of minutes."""
        self._sleep_end_of_chapter = False
        if minutes <= 0:
            self.cancel_sleep_timer()
            return
        self._sleep_remaining_sec = int(minutes) * 60
        self._sleep_timer.start()
        self._emit_sleep_label_if_changed()

    def set_sleep_end_of_chapter(self, enabled: bool = True) -> None:
        """Pause playback when the current chapter finishes."""
        self._sleep_timer.stop()
        self._sleep_remaining_sec = 0
        self._sleep_end_of_chapter = bool(enabled)
        self._emit_sleep_label_if_changed()

    def cancel_sleep_timer(self) -> None:
        """Disable any active sleep timer."""
        self._sleep_timer.stop()
        self._sleep_remaining_sec = 0
        self._sleep_end_of_chapter = False
        self._emit_sleep_label_if_changed()

    def _on_sleep_tick(self) -> None:
        if self._sleep_remaining_sec <= 1:
            self.cancel_sleep_timer()
            self.pause()
            return
        self._sleep_remaining_sec -= 1
        self._emit_sleep_label_if_changed()
