"""Voice selection widget with fast <5s preview, ZONOS3 controls, and generation coordinator."""

from __future__ import annotations

import atexit
import logging
import tempfile
import threading
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.generator import GenerationEvent, GenerationJob
from app.core.languages import (
    DEFAULT_LANGUAGE,
    country_for_language,
    detect_book_language,
    flores_code_for_language,
    format_language_with_script,
    get_language_option,
    normalize_language,
)
from app.core.pronunciation import PronunciationRule, apply_pronunciation_rules
from app.core.segmenter import segment_chapter_text
from app.core.storage import (
    DEFAULT_PREVIEW_FALLBACK,
    VALID_GEN_SPEED_MAX,
    VALID_GEN_SPEED_MIN,
    BookStorage,
    normalize_engine_id,
)
from app.core.translation_job import TranslationEvent, TranslationJob
from app.core.tts_engine import (
    DEFAULT_ENGINE,
    ENGINE_ZONOS3,
    SAMPLE_RATE,
    create_tts_engine,
    default_voice_for_engine,
    list_voices_for_engine,
    verify_engine_models,
)
from app.core.zonos3_engine import (
    ACCENT_OPTIONS,
    EMOTION_PRESETS,
    Zonos3Engine,
    default_worker_path,
)
from app.ui import strings
from app.ui.theme import (
    ICON_MD,
    ICON_SM,
    ICON_TEXT_GAP,
    ThemeTokens,
    attach_slider_reset,
    dialog_editor_stylesheet,
    set_button_icon,
    ui_font,
)


def _preview_snippet(text: str, max_len: int = 58) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3].rstrip() + "..."


def split_preview_chunks(text: str, language: str = DEFAULT_LANGUAGE) -> list[str]:
    """Split preview text so chunk 1 starts fast (<5s) while speaking the excerpt."""
    resolved = normalize_language(language)
    sample = (text or "").strip() or DEFAULT_PREVIEW_FALLBACK
    segs = segment_chapter_text(sample, max_chars=75, language=resolved)
    if not segs:
        return [sample]
    max_join = 90 if get_language_option(resolved).is_unspaced else 150
    chunks: list[str] = [segs[0].text]
    current = ""
    for seg in segs[1:]:
        piece = seg.text.strip()
        if not piece:
            continue
        candidate = f"{current} {piece}".strip() if current else piece
        if len(candidate) <= max_join:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


def is_media_player_busy(player: QMediaPlayer) -> bool:
    """Return True while QMediaPlayer is playing or asynchronously loading/buffering."""
    if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
        return True
    if player.source().isEmpty():
        return False
    return player.mediaStatus() in (
        QMediaPlayer.MediaStatus.LoadingMedia,
        QMediaPlayer.MediaStatus.LoadedMedia,
        QMediaPlayer.MediaStatus.BufferingMedia,
        QMediaPlayer.MediaStatus.BufferedMedia,
    )


class ModelVerifyThread(QThread):
    """Startup background SHA-256 verification for bundled TTS models & runtime."""

    verified = Signal(bool, str)

    def run(self) -> None:
        try:
            verify_engine_models(ENGINE_ZONOS3)
            if not default_worker_path().is_file():
                raise FileNotFoundError("Missing bundled ZONOS3 runtime binary.")
            self.verified.emit(True, "")
        except Exception:
            self.verified.emit(
                False,
                "Bundled voice model files failed verification. Reinstall Audioworm.",
            )


_WARM_IDLE_SEC = 45.0
_WARM_LOCK = threading.Lock()
_WARM_ENGINE: Zonos3Engine | None = None
_WARM_KEY: tuple[str, str] | None = None
_WARM_TIMER: threading.Timer | None = None


def _cancel_warm_timer_locked() -> None:
    global _WARM_TIMER
    if _WARM_TIMER is not None:
        _WARM_TIMER.cancel()
        _WARM_TIMER = None


def release_warm_engine() -> None:
    """Close any parked warm preview engine immediately to free RAM/VRAM."""
    global _WARM_ENGINE, _WARM_KEY
    with _WARM_LOCK:
        _cancel_warm_timer_locked()
        eng = _WARM_ENGINE
        _WARM_ENGINE = None
        _WARM_KEY = None
    if eng is not None:
        try:
            eng.close()
        except Exception:
            pass


def park_warm_engine(key: tuple[str, str], engine: Zonos3Engine) -> None:
    """Park a live Zonos3Engine for reuse by the next dialog or GenerationJob."""
    global _WARM_ENGINE, _WARM_KEY, _WARM_TIMER
    old: Zonos3Engine | None = None
    with _WARM_LOCK:
        _cancel_warm_timer_locked()
        if _WARM_ENGINE is not None and _WARM_ENGINE is not engine:
            old = _WARM_ENGINE
        _WARM_ENGINE = engine
        _WARM_KEY = key
        timer = threading.Timer(_WARM_IDLE_SEC, release_warm_engine)
        timer.daemon = True
        _WARM_TIMER = timer
        timer.start()
    if old is not None:
        try:
            old.close()
        except Exception:
            pass


def take_warm_engine(key: tuple[str, str] | None = None) -> Zonos3Engine | None:
    """Atomically claim a parked warm engine if its (engine, device_mode) matches."""
    global _WARM_ENGINE, _WARM_KEY
    evict: Zonos3Engine | None = None
    with _WARM_LOCK:
        _cancel_warm_timer_locked()
        if _WARM_ENGINE is None:
            return None
        if key is None or _WARM_KEY == key:
            eng = _WARM_ENGINE
            _WARM_ENGINE = None
            _WARM_KEY = None
            return eng
        evict = _WARM_ENGINE
        _WARM_ENGINE = None
        _WARM_KEY = None
    if evict is not None:
        try:
            evict.close()
        except Exception:
            pass
    return None


atexit.register(release_warm_engine)

_logger = logging.getLogger(__name__)
_ABANDONED_PREVIEW_THREADS: set[PreviewThread] = set()
_ABANDONED_LOCK = threading.Lock()


def _cleanup_temp_dir(tmp_dir: Path) -> None:
    if not tmp_dir.exists():
        return
    for p in tmp_dir.iterdir():
        if p.is_file() and p.suffix.lower() in (".wav", ".tmp", ".f32"):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
    try:
        tmp_dir.rmdir()
    except OSError:
        pass


@dataclass(frozen=True)
class PreviewRequest:
    """Immutable synthesis request snapshot passed safely into PreviewThread.run()."""

    req_id: int
    engine: str
    device_mode: str
    language: str
    text: str
    voice: str
    speed: float
    accent: str
    accent_strength: float
    emotion: str
    emotion_strength: float
    pitch: float
    expressiveness: float
    pronunciation_rules: tuple[PronunciationRule, ...]


class PreviewThread(QThread):
    """Background preview synthesizer keeping the active engine warm across previews."""

    chunk_ready = Signal(str, int)
    failed = Signal(str, int)
    finished_all = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._engine: Zonos3Engine | None = None
        self._loaded_key: tuple[str, str] | None = None
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pending_preview: PreviewRequest | None = None
        self._initial_request: PreviewRequest | None = None
        self._warmup_key: tuple[str, str] = (DEFAULT_ENGINE, "auto")
        self._mode = "warmup"  # warmup | synthesize
        self._tmp_dir = Path(tempfile.mkdtemp(prefix="audioworm_prev_"))
        self._tmp_finalizer = weakref.finalize(self, _cleanup_temp_dir, self._tmp_dir)
        self._req_id = 0
        self._cancel = False
        self._closing = False
        self._abandoned = False
        self._park_on_exit = False
        self.finished.connect(self._on_thread_finished)

    def _on_thread_finished(self) -> None:
        with _ABANDONED_LOCK:
            _ABANDONED_PREVIEW_THREADS.discard(self)

    def _is_cancelled(self, req_id: int) -> bool:
        with self._state_lock:
            return self._cancel or self._closing or req_id != self._req_id

    def request_warmup(
        self, engine: str = DEFAULT_ENGINE, device_mode: str = "auto"
    ) -> None:
        with self._state_lock:
            if self.isRunning() or self._closing:
                return
            self._cancel = False
            self._warmup_key = (normalize_engine_id(engine), device_mode)
            self._initial_request = None
            self._mode = "warmup"
            self.start()

    def request_preview(
        self,
        text: str,
        voice: str,
        speed: float,
        *,
        engine: str | None = None,
        device_mode: str = "auto",
        language: str = DEFAULT_LANGUAGE,
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
        pronunciation_rules: Iterable[PronunciationRule] | None = None,
    ) -> int:
        with self._state_lock:
            if self._closing:
                return self._req_id
            self._req_id += 1
            req_id = self._req_id
            req = PreviewRequest(
                req_id=req_id,
                engine=normalize_engine_id(engine, voice),
                device_mode=str(device_mode),
                language=normalize_language(language),
                text=str(text),
                voice=str(voice),
                speed=float(speed),
                accent=str(accent),
                accent_strength=float(accent_strength),
                emotion=str(emotion),
                emotion_strength=float(emotion_strength),
                pitch=float(pitch),
                expressiveness=float(expressiveness),
                pronunciation_rules=tuple(pronunciation_rules or ()),
            )
            self._cancel = True
            if self.isRunning():
                # Hand off seamlessly after warmup or current synthesis without blocking GUI
                self._pending_preview = req
                return req_id
            self._pending_preview = None
            self._initial_request = req
            self._cancel = False
            self._mode = "synthesize"
            self.start()
            return req_id

    def stop_preview(self) -> None:
        with self._state_lock:
            self._pending_preview = None
            self._cancel = True

    def park_idle_engine(self) -> None:
        """Park any warm engine held by this thread back into the pool without blocking."""
        if self.isRunning():
            self.stop_preview()
            return
        self._dispose_engine(park_engine=True)

    def _ensure_engine(self, engine_id: str, device_mode: str) -> Zonos3Engine:
        key = (engine_id, device_mode)
        with self._lock:
            if self._engine is not None and self._loaded_key != key:
                try:
                    self._engine.close()
                except Exception:
                    pass
                self._engine = None
                self._loaded_key = None
            if self._engine is None:
                warm = take_warm_engine(key)
                if warm is not None:
                    self._engine = warm
                else:
                    self._engine = create_tts_engine(
                        engine_id=engine_id, device_mode=device_mode
                    )
                self._loaded_key = key
            return self._engine

    def _dispose_engine(self, *, park_engine: bool) -> None:
        with self._lock:
            if self._engine is not None:
                if (
                    park_engine
                    and self._loaded_key is not None
                    and isinstance(self._engine, Zonos3Engine)
                ):
                    park_warm_engine(self._loaded_key, self._engine)
                else:
                    try:
                        self._engine.close()
                    except Exception:
                        pass
                self._engine = None
                self._loaded_key = None

    def _pop_pending(self) -> PreviewRequest | None:
        with self._state_lock:
            if self._closing:
                self._pending_preview = None
                return None
            nxt = self._pending_preview
            if nxt is None:
                return None
            self._pending_preview = None
            self._cancel = False
            self._mode = "synthesize"
            return nxt

    def run(self) -> None:
        active_req_id = 0
        try:
            with self._state_lock:
                mode = self._mode
                warmup_key = self._warmup_key
                current_req = self._initial_request
                self._initial_request = None

            if mode == "warmup":
                self._ensure_engine(warmup_key[0], warmup_key[1])
                if self._closing:
                    return
                current_req = self._pop_pending()
                if current_req is None:
                    return
            elif current_req is None:
                current_req = self._pop_pending()
                if current_req is None:
                    return

            while current_req is not None:
                with self._state_lock:
                    if self._closing:
                        return
                active_req_id = current_req.req_id
                engine = self._ensure_engine(current_req.engine, current_req.device_mode)
                if self._is_cancelled(active_req_id):
                    current_req = self._pop_pending()
                    continue

                spoken_text = apply_pronunciation_rules(
                    current_req.text, current_req.pronunciation_rules
                )
                chunks = split_preview_chunks(spoken_text, language=current_req.language)
                sr = int(getattr(engine, "sample_rate", SAMPLE_RATE))
                aborted = False
                for idx, chunk in enumerate(chunks):
                    if self._is_cancelled(active_req_id):
                        aborted = True
                        break
                    audio = engine.synthesize(
                        chunk,
                        voice=current_req.voice,
                        speed=current_req.speed,
                        language=current_req.language,
                        accent=current_req.accent,
                        accent_strength=current_req.accent_strength,
                        emotion=current_req.emotion,
                        emotion_strength=current_req.emotion_strength,
                        pitch=current_req.pitch,
                        expressiveness=current_req.expressiveness,
                        pronunciation_rules=None,
                    )
                    if self._is_cancelled(active_req_id):
                        aborted = True
                        break
                    pcm = np.asarray(audio, dtype=np.float32).reshape(-1)
                    head_n = int(round(sr * 0.06)) if idx == 0 else 0
                    tail_n = int(round(sr * 0.45)) if idx == len(chunks) - 1 else 0
                    if head_n or tail_n:
                        pcm = np.concatenate(
                            [
                                np.zeros(head_n, dtype=np.float32),
                                pcm,
                                np.zeros(tail_n, dtype=np.float32),
                            ]
                        )
                    if self._is_cancelled(active_req_id):
                        aborted = True
                        break
                    wav_path = self._tmp_dir / f"preview_{active_req_id}_{idx}.wav"
                    sf.write(str(wav_path), pcm, sr, format="WAV")
                    if self._is_cancelled(active_req_id):
                        try:
                            wav_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        aborted = True
                        break
                    self.chunk_ready.emit(str(wav_path), active_req_id)

                if not aborted and not self._is_cancelled(active_req_id):
                    self.finished_all.emit()

                current_req = self._pop_pending()
        except Exception:
            _logger.exception("Voice preview synthesis failed")
            with self._state_lock:
                self._pending_preview = None
                closing = self._closing
            if not closing:
                self.failed.emit(
                    "Could not play voice preview. Check bundled model files.",
                    active_req_id,
                )
        finally:
            with self._state_lock:
                abandoned = self._abandoned
                park = self._park_on_exit
            if abandoned:
                self._dispose_engine(park_engine=park)
                self._tmp_finalizer()

    def cleanup(self, *, park_engine: bool = False) -> None:
        with self._state_lock:
            self._closing = True
            self._cancel = True
            self._pending_preview = None
            self._park_on_exit = park_engine
        if self.isRunning():
            # Wait briefly so normal preview exits hand off the warm engine cleanly
            # without freezing the UI or destroying resources under an active synthesis call.
            finished = self.wait(3000)
            if not finished:
                with self._state_lock:
                    self._abandoned = True
                    self._park_on_exit = False
                with _ABANDONED_LOCK:
                    _ABANDONED_PREVIEW_THREADS.add(self)
                try:
                    self.setParent(None)
                except Exception:
                    pass
                return
        self._dispose_engine(park_engine=park_engine)
        self._tmp_finalizer()


class VoiceSelectorWidget(QWidget):
    """Reusable engine, voice, expressive style, pace, and pronunciation selector."""

    def __init__(
        self,
        tokens: ThemeTokens,
        preview_text: str = DEFAULT_PREVIEW_FALLBACK,
        default_voice: str | None = None,
        default_speed: float = 1.0,
        parent: QWidget | None = None,
        *,
        default_engine: str | None = None,
        default_device_mode: str = "auto",
        default_language: str | None = None,
        default_accent: str = "auto",
        default_accent_strength: float = 1.0,
        default_emotion: str = "neutral",
        default_emotion_strength: float = 1.0,
        default_pitch: float = 0.0,
        default_expressiveness: float = 0.0,
        storage: BookStorage | None = None,
        book_id: str | None = None,
        book_title: str = "",
        staged_rules: list[PronunciationRule] | None = None,
        show_language_badge: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("VoiceSelectorWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.tokens = tokens
        self._preview_text = preview_text.strip() or DEFAULT_PREVIEW_FALLBACK
        self._storage = storage
        self._book_id = book_id
        self._book_title = book_title
        self._staged_rules: list[PronunciationRule] = list(staged_rules or [])
        self._device_mode = default_device_mode
        self._show_language_badge = show_language_badge

        chosen_engine = normalize_engine_id(default_engine, default_voice)
        chosen_voice = default_voice or default_voice_for_engine(chosen_engine)
        if default_language is not None:
            chosen_language = normalize_language(default_language)
        else:
            chosen_language = (
                detect_book_language(self._preview_text)[0] or DEFAULT_LANGUAGE
            )
        self._language = chosen_language

        self._preview_thread = PreviewThread(self)
        self._pending_paths: list[str] = []
        self._active_req_id = 0
        self._is_playing = False
        self._synthesis_done = False
        self._warmed = False
        self._cleaned_up = False

        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(0.9)
        self._player.setAudioOutput(self._audio_out)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)

        self._preview_thread.chunk_ready.connect(self._on_chunk_ready)
        self._preview_thread.finished_all.connect(self._on_synthesis_finished)
        self._preview_thread.failed.connect(self._on_preview_failed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.language_hint_lbl = QLabel("", self)
        self.language_hint_lbl.setObjectName("LanguagePillBadge")
        self.language_hint_lbl.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.language_hint_lbl.hide()
        layout.addWidget(self.language_hint_lbl, 0, Qt.AlignmentFlag.AlignLeft)

        # Card 1: Narrator voice, preview, and speaking pace
        self.voice_card = QFrame(self)
        self.voice_card.setObjectName("Card")
        vc_l = QVBoxLayout(self.voice_card)
        vc_l.setContentsMargins(14, 8, 14, 8)
        vc_l.setSpacing(6)

        voice_hdr = QHBoxLayout()
        voice_hdr.setSpacing(8)
        voice_lbl = QLabel(strings.SETTINGS_VOICE_LABEL, self.voice_card)
        voice_lbl.setFont(ui_font(13, semibold=True))
        voice_hdr.addWidget(voice_lbl)
        voice_hdr.addStretch(1)
        self.preview_status = QLabel("", self.voice_card)
        self.preview_status.setObjectName("Caption")
        voice_hdr.addWidget(self.preview_status)
        vc_l.addLayout(voice_hdr)

        voice_row = QHBoxLayout()
        voice_row.setSpacing(10)
        self.voice_combo = QComboBox(self.voice_card)
        self.voice_combo.setAccessibleName(strings.SETTINGS_VOICE_LABEL)
        self._populate_voices(chosen_engine, chosen_voice)
        voice_row.addWidget(self.voice_combo, 1)

        self.preview_btn = QPushButton(strings.BTN_PREVIEW, self.voice_card)
        self.preview_btn.setObjectName("DialogSecondaryButton")
        self.preview_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn.setMinimumWidth(98)
        set_button_icon(
            self.preview_btn, "play", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.preview_btn.clicked.connect(self._toggle_preview)
        voice_row.addWidget(self.preview_btn)
        vc_l.addLayout(voice_row)

        pace_div = QFrame(self.voice_card)
        pace_div.setObjectName("SettingDivider")
        pace_div.setFixedHeight(1)
        vc_l.addWidget(pace_div)

        speed_row = QHBoxLayout()
        speed_row.setSpacing(12)
        speed_lbl = QLabel(strings.SETTINGS_SPEED_LABEL, self.voice_card)
        speed_lbl.setFont(ui_font(13, semibold=True))
        speed_row.addWidget(speed_lbl)

        self.speed_slider = QSlider(Qt.Orientation.Horizontal, self.voice_card)
        self.speed_slider.setAccessibleName(strings.SETTINGS_SPEED_LABEL)
        min_v = int(round(VALID_GEN_SPEED_MIN * 100))
        max_v = int(round(VALID_GEN_SPEED_MAX * 100))
        self.speed_slider.setRange(min_v, max_v)
        self.speed_slider.setSingleStep(5)
        self.speed_slider.setPageStep(5)
        self.speed_slider.setValue(max(min_v, min(max_v, int(round(default_speed * 100)))))
        self.speed_slider.valueChanged.connect(self._update_speed_label)
        attach_slider_reset(
            self.speed_slider,
            100,
            tooltip="Double-click handle to reset (1.00x)",
        )
        speed_row.addWidget(self.speed_slider, 1)

        self.speed_value_lbl = QLabel("", self.voice_card)
        self.speed_value_lbl.setObjectName("Caption")
        self.speed_value_lbl.setFixedWidth(44)
        self.speed_value_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        speed_row.addWidget(self.speed_value_lbl)
        self._update_speed_label(self.speed_slider.value())
        vc_l.addLayout(speed_row)
        layout.addWidget(self.voice_card)

        # Card 2: Tone & Expression (balanced 2-column grid + collapsible fine-tuning)
        self.style_panel = QFrame(self)
        self.style_panel.setObjectName("Card")
        tone_l = QVBoxLayout(self.style_panel)
        tone_l.setContentsMargins(14, 8, 14, 6)
        tone_l.setSpacing(5)

        primary_grid = QGridLayout()
        primary_grid.setContentsMargins(0, 0, 0, 0)
        primary_grid.setHorizontalSpacing(18)
        primary_grid.setVerticalSpacing(4)
        primary_grid.setColumnStretch(0, 1)
        primary_grid.setColumnStretch(1, 1)

        # Left column: Accent + Strength underneath
        acc_hdr = QHBoxLayout()
        acc_lbl = QLabel(strings.SETTINGS_ACCENT_LABEL, self.style_panel)
        acc_lbl.setFont(ui_font(13, semibold=True))
        acc_hdr.addWidget(acc_lbl)
        acc_hdr.addStretch(1)
        self.accent_strength_lbl = QLabel("", self.style_panel)
        self.accent_strength_lbl.setObjectName("Caption")
        self.accent_strength_lbl.setFixedWidth(40)
        self.accent_strength_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        acc_hdr.addWidget(self.accent_strength_lbl)
        primary_grid.addLayout(acc_hdr, 0, 0)

        self.accent_combo = QComboBox(self.style_panel)
        self.accent_combo.setAccessibleName(strings.SETTINGS_ACCENT_LABEL)
        for acc in ACCENT_OPTIONS:
            self.accent_combo.addItem(acc.label, acc.accent_id)
        acc_idx = self.accent_combo.findData(default_accent)
        if acc_idx >= 0:
            self.accent_combo.setCurrentIndex(acc_idx)
        self.accent_combo.currentIndexChanged.connect(self._sync_accent_slider_state)
        primary_grid.addWidget(self.accent_combo, 1, 0)

        self.accent_strength_slider = QSlider(Qt.Orientation.Horizontal, self.style_panel)
        self.accent_strength_slider.setAccessibleName(
            strings.SETTINGS_ACCENT_STRENGTH_LABEL
        )
        self.accent_strength_slider.setRange(0, 180)
        self.accent_strength_slider.setSingleStep(10)
        self.accent_strength_slider.setValue(
            max(0, min(180, int(round(default_accent_strength * 100))))
        )
        self.accent_strength_slider.valueChanged.connect(
            lambda v: self.accent_strength_lbl.setText(f"{v}%")
        )
        attach_slider_reset(
            self.accent_strength_slider,
            100,
            tooltip="Double-click handle to reset (100%)",
        )
        self.accent_strength_lbl.setText(f"{self.accent_strength_slider.value()}%")
        primary_grid.addWidget(self.accent_strength_slider, 2, 0)

        # Right column: Emotion & Mood Intensity underneath
        emo_hdr = QHBoxLayout()
        emo_lbl = QLabel(strings.SETTINGS_EMOTION_LABEL, self.style_panel)
        emo_lbl.setFont(ui_font(13, semibold=True))
        emo_hdr.addWidget(emo_lbl)
        emo_hdr.addStretch(1)
        self.emotion_strength_lbl = QLabel("", self.style_panel)
        self.emotion_strength_lbl.setObjectName("Caption")
        self.emotion_strength_lbl.setFixedWidth(40)
        self.emotion_strength_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        emo_hdr.addWidget(self.emotion_strength_lbl)
        primary_grid.addLayout(emo_hdr, 0, 1)

        self.emotion_combo = QComboBox(self.style_panel)
        self.emotion_combo.setAccessibleName(strings.SETTINGS_EMOTION_LABEL)
        for emo in EMOTION_PRESETS:
            self.emotion_combo.addItem(emo.label, emo.emotion_id)
        emo_idx = self.emotion_combo.findData(default_emotion)
        if emo_idx >= 0:
            self.emotion_combo.setCurrentIndex(emo_idx)
        self.emotion_combo.currentIndexChanged.connect(self._sync_emotion_slider_state)
        primary_grid.addWidget(self.emotion_combo, 1, 1)

        self.emotion_strength_slider = QSlider(Qt.Orientation.Horizontal, self.style_panel)
        self.emotion_strength_slider.setAccessibleName(
            strings.SETTINGS_EMOTION_STRENGTH_LABEL
        )
        self.emotion_strength_slider.setRange(0, 150)
        self.emotion_strength_slider.setSingleStep(10)
        self.emotion_strength_slider.setValue(
            max(0, min(150, int(round(default_emotion_strength * 100))))
        )
        self.emotion_strength_slider.valueChanged.connect(
            lambda v: self.emotion_strength_lbl.setText(f"{v}%")
        )
        attach_slider_reset(
            self.emotion_strength_slider,
            100,
            tooltip="Double-click handle to reset (100%)",
        )
        self.emotion_strength_lbl.setText(f"{self.emotion_strength_slider.value()}%")
        primary_grid.addWidget(self.emotion_strength_slider, 2, 1)
        tone_l.addLayout(primary_grid)

        # Collapsible fine-tuning toggle for Pitch & Expressiveness
        self.tune_toggle_btn = QPushButton("Pitch and expressiveness", self.style_panel)
        self.tune_toggle_btn.setObjectName("FlatLinkButton")
        self.tune_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tune_toggle_btn.setCheckable(True)
        self.tune_toggle_btn.setChecked(False)
        set_button_icon(
            self.tune_toggle_btn,
            "chevron-right",
            tokens.text_secondary,
            size=ICON_SM,
            gap=6,
        )
        self.tune_toggle_btn.toggled.connect(self._toggle_advanced_tone)
        tone_l.addWidget(self.tune_toggle_btn, 0, Qt.AlignmentFlag.AlignLeft)

        self.advanced_tone_row = QWidget(self.style_panel)
        self.advanced_tone_row.setStyleSheet("background: transparent; border: none;")
        adv_grid = QGridLayout(self.advanced_tone_row)
        adv_grid.setContentsMargins(0, 2, 0, 2)
        adv_grid.setHorizontalSpacing(18)
        adv_grid.setVerticalSpacing(4)
        adv_grid.setColumnStretch(0, 1)
        adv_grid.setColumnStretch(1, 1)

        pitch_hdr = QHBoxLayout()
        pitch_lbl = QLabel(strings.SETTINGS_PITCH_LABEL, self.advanced_tone_row)
        pitch_lbl.setObjectName("Caption")
        pitch_hdr.addWidget(pitch_lbl)
        pitch_hdr.addStretch(1)
        self.pitch_lbl = QLabel("", self.advanced_tone_row)
        self.pitch_lbl.setObjectName("Caption")
        self.pitch_lbl.setFixedWidth(40)
        self.pitch_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        pitch_hdr.addWidget(self.pitch_lbl)
        adv_grid.addLayout(pitch_hdr, 0, 0)

        self.pitch_slider = QSlider(Qt.Orientation.Horizontal, self.advanced_tone_row)
        self.pitch_slider.setAccessibleName(strings.SETTINGS_PITCH_LABEL)
        self.pitch_slider.setRange(-20, 20)
        self.pitch_slider.setSingleStep(2)
        self.pitch_slider.setValue(max(-20, min(20, int(round(default_pitch * 10)))))
        self.pitch_slider.valueChanged.connect(
            lambda v: self.pitch_lbl.setText(f"{v / 10.0:+.1f}")
        )
        attach_slider_reset(
            self.pitch_slider,
            0,
            tooltip="Double-click handle to reset (+0.0)",
        )
        self.pitch_lbl.setText(f"{self.pitch_slider.value() / 10.0:+.1f}")
        adv_grid.addWidget(self.pitch_slider, 1, 0)

        expr_hdr = QHBoxLayout()
        expr_lbl = QLabel(strings.SETTINGS_EXPR_LABEL, self.advanced_tone_row)
        expr_lbl.setObjectName("Caption")
        expr_hdr.addWidget(expr_lbl)
        expr_hdr.addStretch(1)
        self.expr_lbl = QLabel("", self.advanced_tone_row)
        self.expr_lbl.setObjectName("Caption")
        self.expr_lbl.setFixedWidth(40)
        self.expr_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        expr_hdr.addWidget(self.expr_lbl)
        adv_grid.addLayout(expr_hdr, 0, 1)

        self.expr_slider = QSlider(Qt.Orientation.Horizontal, self.advanced_tone_row)
        self.expr_slider.setAccessibleName(strings.SETTINGS_EXPR_LABEL)
        self.expr_slider.setRange(-15, 30)
        self.expr_slider.setSingleStep(5)
        self.expr_slider.setValue(
            max(-15, min(30, int(round(default_expressiveness * 10))))
        )
        self.expr_slider.valueChanged.connect(
            lambda v: self.expr_lbl.setText(f"{v / 10.0:+.1f}")
        )
        attach_slider_reset(
            self.expr_slider,
            0,
            tooltip="Double-click handle to reset (+0.0)",
        )
        self.expr_lbl.setText(f"{self.expr_slider.value() / 10.0:+.1f}")
        adv_grid.addWidget(self.expr_slider, 1, 1)

        self.advanced_tone_row.hide()
        tone_l.addWidget(self.advanced_tone_row)
        layout.addWidget(self.style_panel)

        # Slot between Tone card and Pronunciation dictionary for Character Voices card
        self._character_voices_box = QVBoxLayout()
        self._character_voices_box.setContentsMargins(0, 0, 0, 0)
        self._character_voices_box.setSpacing(0)
        self._character_voices_widget: QWidget | None = None
        layout.addLayout(self._character_voices_box)

        # Card 4: Pronunciation dictionary (clean standalone card matching Character Voices)
        self.utility_card = QFrame(self)
        self.utility_card.setObjectName("Card")
        util_l = QHBoxLayout(self.utility_card)
        util_l.setContentsMargins(14, 10, 14, 10)
        util_l.setSpacing(12)

        pron_text_col = QVBoxLayout()
        pron_text_col.setContentsMargins(0, 0, 0, 0)
        pron_text_col.setSpacing(3)
        pron_title = QLabel(strings.BTN_PRONUNCIATION, self.utility_card)
        pron_title.setFont(ui_font(13, semibold=True))
        pron_text_col.addWidget(pron_title)
        self._utility_placeholder_lbl = QLabel(
            "Customize how names, acronyms, and tricky words sound.",
            self.utility_card,
        )
        self._utility_placeholder_lbl.setObjectName("Caption")
        self._utility_placeholder_lbl.setWordWrap(True)
        pron_text_col.addWidget(self._utility_placeholder_lbl)
        util_l.addLayout(pron_text_col, 1)

        self.pronunciation_btn = QPushButton("Edit rules", self.utility_card)
        self.pronunciation_btn.setObjectName("DialogSecondaryButton")
        self.pronunciation_btn.setAccessibleName(strings.BTN_PRONUNCIATION)
        self.pronunciation_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.pronunciation_btn, "edit-2", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.pronunciation_btn.clicked.connect(self._open_pronunciation_dialog)
        self.pronunciation_btn.setVisible(self._storage is not None)
        util_l.addWidget(self.pronunciation_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.utility_card.setVisible(self._storage is not None)
        layout.addWidget(self.utility_card)

        self._sync_style_visibility()
        self.set_language(chosen_language, auto_detected=False)
        self._sync_accent_slider_state()
        self._sync_emotion_slider_state()
        self._refresh_sample_status()

    def _toggle_advanced_tone(self, expanded: bool) -> None:
        self.advanced_tone_row.setVisible(expanded)
        set_button_icon(
            self.tune_toggle_btn,
            "chevron-down" if expanded else "chevron-right",
            self.tokens.text_secondary,
            size=ICON_SM,
            gap=6,
        )

    def set_character_voices_widget(
        self, widget: QWidget | None, *, visible: bool = True
    ) -> None:
        """Mount a Character Voices card above the Pronunciation dictionary card."""
        if (
            self._character_voices_widget is not None
            and self._character_voices_widget is not widget
        ):
            self._character_voices_box.removeWidget(self._character_voices_widget)
        if widget is not None and self._character_voices_widget is not widget:
            widget.setParent(self)
            self._character_voices_box.addWidget(widget)
            self._character_voices_widget = widget
        if self._character_voices_widget is not None:
            self._character_voices_widget.setVisible(visible)

    def set_language(self, language_code: str, *, auto_detected: bool = False) -> None:
        """Set active read-only language used for synthesis and English accent gating."""
        resolved = normalize_language(language_code)
        self._language = resolved
        if auto_detected:
            self.language_hint_lbl.setText(
                f"Detected language: {format_language_with_script(resolved)}"
            )
            self.language_hint_lbl.show()
        elif self._show_language_badge:
            self.language_hint_lbl.setText(
                f"Language: {format_language_with_script(resolved)}"
            )
            self.language_hint_lbl.show()
        else:
            self.language_hint_lbl.hide()
        self._sync_accent_slider_state()

    def set_language_badge_visible(
        self, visible: bool, *, auto_detected: bool = False
    ) -> None:
        """Show or hide the read-only recognized language badge."""
        self._show_language_badge = visible
        self.set_language(self._language, auto_detected=auto_detected)

    def _populate_voices(self, engine_id: str, preferred_voice: str | None) -> None:
        self.voice_combo.clear()
        voices = list_voices_for_engine(engine_id)
        for v in voices:
            self.voice_combo.addItem(v.label, v.voice_id)
        target = preferred_voice or default_voice_for_engine(engine_id)
        idx = self.voice_combo.findData(target)
        if idx < 0:
            idx = self.voice_combo.findData(default_voice_for_engine(engine_id))
        if idx >= 0:
            self.voice_combo.setCurrentIndex(idx)

    def _refresh_sample_status(self) -> None:
        snippet = _preview_snippet(self._preview_text)
        self.preview_btn.setToolTip(f'Hear sample from book: "{snippet}"')
        if not self._is_playing:
            self.preview_status.setText(f'Sample: "{snippet}"')

    def _sync_style_visibility(self) -> None:
        self.style_panel.setVisible(True)

    def _sync_accent_slider_state(self) -> None:
        supports_en = get_language_option(self.selected_language()).supports_english_accents
        self.accent_combo.setEnabled(supports_en)
        self.accent_combo.setToolTip(
            ""
            if supports_en
            else "English accents apply only when US or UK English is selected"
        )
        has_accent = supports_en and self.selected_accent() != "auto"
        self.accent_strength_slider.setEnabled(has_accent)

    def _sync_emotion_slider_state(self) -> None:
        has_emotion = self.selected_emotion() != "neutral"
        self.emotion_strength_slider.setEnabled(has_emotion)

    def set_preview_text(self, text: str) -> None:
        self._preview_text = text.strip() or DEFAULT_PREVIEW_FALLBACK
        self._refresh_sample_status()

    def set_book_context(self, book_id: str | None = None, book_title: str = "") -> None:
        self._book_id = book_id
        self._book_title = book_title

    def warmup(self) -> None:
        self._warmed = True
        self._preview_thread.request_warmup(
            engine=self.selected_engine(), device_mode=self._device_mode
        )

    def set_voice(self, voice_id: str) -> None:
        idx = self.voice_combo.findData(voice_id)
        if idx >= 0:
            self.voice_combo.setCurrentIndex(idx)

    def selected_engine(self) -> str:
        return DEFAULT_ENGINE

    def selected_voice(self) -> str:
        fallback = default_voice_for_engine(self.selected_engine())
        return str(self.voice_combo.currentData() or fallback)

    def selected_country(self) -> str:
        return country_for_language(self._language)

    def selected_language(self) -> str:
        return self._language

    def selected_speed(self) -> float:
        return round(self.speed_slider.value() / 100.0, 2)

    def selected_accent(self) -> str:
        return str(self.accent_combo.currentData() or "auto")

    def selected_accent_strength(self) -> float:
        return round(self.accent_strength_slider.value() / 100.0, 2)

    def selected_emotion(self) -> str:
        return str(self.emotion_combo.currentData() or "neutral")

    def selected_emotion_strength(self) -> float:
        return round(self.emotion_strength_slider.value() / 100.0, 2)

    def selected_pitch(self) -> float:
        return round(self.pitch_slider.value() / 10.0, 1)

    def selected_expressiveness(self) -> float:
        return round(self.expr_slider.value() / 10.0, 1)

    def staged_book_rules(self) -> list[PronunciationRule]:
        return list(self._staged_rules)

    def style_kwargs(self) -> dict[str, object]:
        """Return keyword dictionary compatible with create_book / start_book."""
        lang = self.selected_language()
        supports_en = get_language_option(lang).supports_english_accents
        return {
            "engine": self.selected_engine(),
            "device_mode": self._device_mode,
            "language": lang,
            "accent": self.selected_accent() if supports_en else "auto",
            "accent_strength": self.selected_accent_strength(),
            "emotion": self.selected_emotion(),
            "emotion_strength": self.selected_emotion_strength(),
            "pitch": self.selected_pitch(),
            "expressiveness": self.selected_expressiveness(),
        }

    def _effective_pronunciation_rules(self) -> list[PronunciationRule]:
        if self._storage is None:
            return list(self._staged_rules)
        saved = self._storage.get_effective_pronunciation_rules(self._book_id)
        if self._staged_rules:
            from app.core.pronunciation import merge_rule_sets

            return merge_rule_sets(saved, self._staged_rules)
        return saved

    def _open_pronunciation_dialog(self) -> None:
        if self._storage is None:
            return
        from app.ui.pronunciation_dialog import PronunciationDialog

        dlg = PronunciationDialog(
            self._storage,
            self.tokens,
            book_id=self._book_id,
            book_title=self._book_title,
            staged_book_rules=None if self._book_id else self._staged_rules,
            engine=self.selected_engine(),
            voice=self.selected_voice(),
            speed=self.selected_speed(),
            device_mode=self._device_mode,
            language=self.selected_language(),
            accent=self.selected_accent(),
            accent_strength=self.selected_accent_strength(),
            emotion=self.selected_emotion(),
            emotion_strength=self.selected_emotion_strength(),
            pitch=self.selected_pitch(),
            expressiveness=self.selected_expressiveness(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and self._book_id is None:
            self._staged_rules = dlg.pending_book_rules()

    def _update_speed_label(self, val: int) -> None:
        self.speed_value_lbl.setText(f"{val / 100.0:.2f}x")

    def _toggle_preview(self) -> None:
        if self._is_playing:
            self.stop_preview()
            return
        self._pending_paths.clear()
        self._is_playing = True
        self._synthesis_done = False
        self.preview_btn.setText("Stop")
        set_button_icon(
            self.preview_btn, "pause", self.tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.preview_status.setText("Preparing preview...")
        self._active_req_id = self._preview_thread.request_preview(
            self._preview_text,
            self.selected_voice(),
            self.selected_speed(),
            engine=self.selected_engine(),
            device_mode=self._device_mode,
            language=self.selected_language(),
            accent=self.selected_accent(),
            accent_strength=self.selected_accent_strength(),
            emotion=self.selected_emotion(),
            emotion_strength=self.selected_emotion_strength(),
            pitch=self.selected_pitch(),
            expressiveness=self.selected_expressiveness(),
            pronunciation_rules=self._effective_pronunciation_rules(),
        )

    def stop_preview(self) -> None:
        self._active_req_id += 1
        self._preview_thread.stop_preview()
        self._pending_paths.clear()
        self._player.stop()
        self._player.setSource(QUrl())
        self._is_playing = False
        self._synthesis_done = False
        self.preview_btn.setText(strings.BTN_PREVIEW)
        set_button_icon(
            self.preview_btn, "play", self.tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self._refresh_sample_status()

    def stop_and_park_preview(self) -> None:
        """Stop narrator preview and release the warm engine for a child dialog."""
        self.stop_preview()
        self._preview_thread.park_idle_engine()

    def _on_chunk_ready(self, wav_path: str, req_id: int) -> None:
        if req_id != self._active_req_id or not self._is_playing:
            return
        if is_media_player_busy(self._player):
            self._pending_paths.append(wav_path)
            return
        self.preview_status.setText("Playing preview...")
        self._player.setSource(QUrl.fromLocalFile(wav_path))
        self._player.play()

    def _on_synthesis_finished(self) -> None:
        self._synthesis_done = True
        if (
            self._is_playing
            and not self._pending_paths
            and not is_media_player_busy(self._player)
        ):
            self.stop_preview()

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._pending_paths and self._is_playing:
                nxt = self._pending_paths.pop(0)
                self._player.setSource(QUrl.fromLocalFile(nxt))
                self._player.play()
            elif (
                self._is_playing
                and not self._synthesis_done
                and self._preview_thread.isRunning()
            ):
                self.preview_status.setText("Loading...")
            else:
                self.stop_preview()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia and self._is_playing:
            self._on_player_error(
                QMediaPlayer.Error.FormatError, "Could not play preview audio."
            )

    def _on_player_error(self, _error: QMediaPlayer.Error, msg: str) -> None:
        if not self._is_playing:
            return
        self.stop_preview()
        self.preview_status.setText(
            msg.strip() or "Audio output device could not play preview."
        )

    def _on_preview_failed(self, msg: str, req_id: int = 0) -> None:
        if req_id and req_id != self._active_req_id:
            return
        self.stop_preview()
        self.preview_status.setText(msg)

    def cleanup(self, *, park_engine: bool = False) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.stop_preview()
        self._preview_thread.cleanup(park_engine=park_engine)
        try:
            self._player.setAudioOutput(None)
            self._player.deleteLater()
            self._audio_out.deleteLater()
        except Exception:
            pass


class GenerationCoordinator(QObject):
    """Manages active background audiobook generation & offline translation jobs."""

    event_received = Signal(object)
    state_changed = Signal(str)
    translation_event_received = Signal(object)
    translation_state_changed = Signal(str)

    def __init__(self, storage: BookStorage, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.storage = storage
        self._job: GenerationJob | None = None
        self._active_book_id: str | None = None
        self._active_job_trans_id: int | None = None
        self._last_event: GenerationEvent | None = None

        self._trans_job: TranslationJob | None = None
        self._active_trans_book_id: str | None = None
        self._active_trans_id: int | None = None
        self._last_trans_event: TranslationEvent | None = None
        self._pending_audio_after_trans: dict[str, object] | None = None
        self._cancelling_gen = False
        self._cancelling_trans = False

        self._cancel_watchdog = QTimer(self)
        self._cancel_watchdog.setSingleShot(True)
        self._cancel_watchdog.setInterval(600)
        self._cancel_watchdog.timeout.connect(self._on_cancel_watchdog_timeout)

        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._poll)

    @property
    def active_book_id(self) -> str | None:
        return self._active_book_id

    @property
    def last_event(self) -> GenerationEvent | None:
        return self._last_event

    @property
    def active_translation_book_id(self) -> str | None:
        return self._active_trans_book_id

    @property
    def active_translation_id(self) -> int | None:
        return self._active_trans_id

    @property
    def last_translation_event(self) -> TranslationEvent | None:
        return self._last_trans_event

    def is_generating(self, book_id: str | None = None) -> bool:
        if self._job is None or not self._job.is_running():
            return False
        return True if book_id is None else self._active_book_id == book_id

    def is_translating(self, book_id: str | None = None) -> bool:
        if self._trans_job is None or not self._trans_job.is_running():
            return False
        return True if book_id is None else self._active_trans_book_id == book_id

    def has_queued_audio(self, book_id: str | None = None) -> bool:
        """Return True when audio generation is queued to start after the active translation."""
        pending = self._pending_audio_after_trans
        if pending is None:
            return False
        return True if book_id is None else str(pending.get("book_id") or "") == book_id

    def is_audio_busy_or_queued(self, book_id: str | None = None) -> bool:
        """Return True when a book is translating, generating audio, or has audio queued."""
        return (
            self.is_generating(book_id)
            or self.is_translating(book_id)
            or self.has_queued_audio(book_id)
        )

    def is_busy(self, book_id: str | None = None) -> bool:
        return self.is_generating(book_id) or self.is_translating(book_id)

    def is_cancelling_generation(self, book_id: str | None = None) -> bool:
        if not self._cancelling_gen or self._job is None:
            return False
        return True if book_id is None else self._active_book_id == book_id

    def is_cancelling_translation(self, book_id: str | None = None) -> bool:
        if not self._cancelling_trans or self._trans_job is None:
            return False
        return True if book_id is None else self._active_trans_book_id == book_id

    def is_paused(self) -> bool:
        if self._job is not None and self._job.is_running():
            return self._job.is_paused
        if self._trans_job is not None and self._trans_job.is_running():
            return self._trans_job.is_paused
        return False

    def start_book(
        self,
        book_id: str,
        voice: str,
        speed: float,
        regenerate: bool = False,
        *,
        engine: str | None = None,
        device_mode: str | None = None,
        language: str | None = None,
        accent: str | None = None,
        accent_strength: float | None = None,
        emotion: str | None = None,
        emotion_strength: float | None = None,
        pitch: float | None = None,
        expressiveness: float | None = None,
    ) -> bool:
        if self.is_busy():
            return False
        self.storage.prepare_generation(
            book_id,
            voice=voice,
            speed=speed,
            regenerate=regenerate,
            engine=engine,
            device_mode=device_mode,
            language=language,
            accent=accent,
            accent_strength=accent_strength,
            emotion=emotion,
            emotion_strength=emotion_strength,
            pitch=pitch,
            expressiveness=expressiveness,
        )
        self._active_book_id = book_id
        self._active_job_trans_id = None
        self._last_event = None
        target_eng = normalize_engine_id(engine, voice)
        target_dev = device_mode
        if target_dev is None:
            book_row = self.storage.get_book(book_id)
            target_dev = str(
                (book_row or {}).get("device_mode")
                or self.storage.get_device_mode()
                or "auto"
            )
        warm = take_warm_engine((target_eng, str(target_dev)))
        self._job = GenerationJob(self.storage, book_id, warm_engine=warm)
        self._job.start()
        self._timer.start()
        self.state_changed.emit(book_id)
        return True

    def start_translation(
        self,
        book_id: str,
        source_language: str,
        target_language: str,
        *,
        generate_audio: bool = False,
        generate_original_audio: bool = False,
        voice: str = "zonos_savannah",
        speed: float = 1.0,
        device_mode: str = "auto",
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
        regenerate_audio: bool = False,
    ) -> int | None:
        if self.is_busy():
            return None
        src_norm = normalize_language(source_language)
        tgt_norm = normalize_language(target_language)
        if flores_code_for_language(src_norm) == flores_code_for_language(tgt_norm):
            return None

        trans_id = self.storage.create_or_get_translation(
            book_id,
            src_norm,
            tgt_norm,
            voice=voice,
            speed=speed,
            device_mode=device_mode,
            accent=accent,
            accent_strength=accent_strength,
            emotion=emotion,
            emotion_strength=emotion_strength,
            pitch=pitch,
            expressiveness=expressiveness,
        )
        self._active_trans_book_id = book_id
        self._active_trans_id = trans_id
        self._last_trans_event = None
        self._pending_audio_after_trans = (
            {
                "book_id": book_id,
                "translation_id": trans_id,
                "regenerate": regenerate_audio,
                "voice": voice,
                "speed": speed,
                "device_mode": device_mode,
                "accent": accent,
                "accent_strength": accent_strength,
                "emotion": emotion,
                "emotion_strength": emotion_strength,
                "pitch": pitch,
                "expressiveness": expressiveness,
            }
            if generate_audio
            else (
                {"book_id": book_id, "translation_id": None}
                if generate_original_audio
                else None
            )
        )
        self._trans_job = TranslationJob(self.storage, book_id, trans_id)
        self._trans_job.start()
        self._timer.start()
        self.translation_state_changed.emit(book_id)
        return trans_id

    def start_translation_audio(
        self,
        book_id: str,
        translation_id: int,
        *,
        regenerate: bool = False,
        voice: str | None = None,
        speed: float | None = None,
        device_mode: str | None = None,
        accent: str | None = None,
        accent_strength: float | None = None,
        emotion: str | None = None,
        emotion_strength: float | None = None,
        pitch: float | None = None,
        expressiveness: float | None = None,
    ) -> bool:
        if self.is_busy():
            return False
        self.storage.prepare_translation_generation(
            translation_id,
            voice=voice,
            speed=speed,
            regenerate=regenerate,
            device_mode=device_mode,
            accent=accent,
            accent_strength=accent_strength,
            emotion=emotion,
            emotion_strength=emotion_strength,
            pitch=pitch,
            expressiveness=expressiveness,
        )
        self._active_book_id = book_id
        self._active_job_trans_id = translation_id
        self._last_event = None
        target_dev = device_mode
        if target_dev is None:
            tr_row = self.storage.get_translation(translation_id)
            target_dev = str(
                (tr_row or {}).get("device_mode")
                or self.storage.get_device_mode()
                or "auto"
            )
        warm = take_warm_engine((ENGINE_ZONOS3, str(target_dev)))
        self._job = GenerationJob(
            self.storage, book_id, translation_id=translation_id, warm_engine=warm
        )
        self._job.start()
        self._timer.start()
        self.state_changed.emit(book_id)
        return True

    def resume_book(self, book_id: str) -> bool:
        book = self.storage.get_book(book_id)
        if book is None:
            return False
        return self.start_book(
            book_id,
            voice=str(book.get("voice") or default_voice_for_engine(DEFAULT_ENGINE)),
            speed=float(book.get("speed") or 1.0),
            regenerate=False,
            engine=str(book.get("engine") or ""),
            device_mode=str(book.get("device_mode") or "auto"),
            language=str(book.get("language") or self.storage.get_default_language()),
            accent=str(book.get("accent") or "auto"),
            accent_strength=(
                1.0
                if book.get("accent_strength") is None
                else float(book["accent_strength"])
            ),
            emotion=str(book.get("emotion") or "neutral"),
            emotion_strength=(
                1.0
                if book.get("emotion_strength") is None
                else float(book["emotion_strength"])
            ),
            pitch=float(book.get("pitch") or 0.0),
            expressiveness=float(book.get("expressiveness") or 0.0),
        )

    def toggle_pause(self) -> None:
        if self._cancelling_gen or self._cancelling_trans:
            return
        if self._job is not None and self._job.is_running():
            if self._job.is_paused:
                self._job.resume()
            else:
                self._job.pause()
            if self._active_book_id:
                self.state_changed.emit(self._active_book_id)
        elif self._trans_job is not None and self._trans_job.is_running():
            if self._trans_job.is_paused:
                self._trans_job.resume()
            else:
                self._trans_job.pause()
            if self._active_trans_book_id:
                self.translation_state_changed.emit(self._active_trans_book_id)

    def cancel(self) -> None:
        self._pending_audio_after_trans = None
        started_any = False
        if self._job is not None:
            self._cancelling_gen = True
            self._job.cancel()
            started_any = True
            if self._active_book_id:
                self.state_changed.emit(self._active_book_id)
        if self._trans_job is not None:
            self._cancelling_trans = True
            self._trans_job.cancel()
            started_any = True
            if self._active_trans_book_id:
                self.translation_state_changed.emit(self._active_trans_book_id)
        if started_any:
            self._cancel_watchdog.start()

    def _on_cancel_watchdog_timeout(self) -> None:
        """Force-terminate workers still stuck in native C++ calls after cooperative grace."""
        if self._cancelling_trans and self._trans_job is not None:
            tjob = self._trans_job
            t_bid = self._active_trans_book_id or ""
            t_id = self._active_trans_id
            if tjob.is_running():
                tjob.terminate_if_alive()
                tjob.close()
                self._trans_job = None
                self._active_trans_book_id = None
                self._active_trans_id = None
                self._last_trans_event = None
                self._cancelling_trans = False
                if t_id is not None:
                    self.storage.mark_translation_after_cancel(t_id)
                    with self.storage._connect() as conn:
                        conn.execute(
                            "UPDATE chapter_translations SET text_status = 'waiting' "
                            "WHERE translation_id = ? AND text_status = 'translating'",
                            (int(t_id),),
                        )
                self.translation_event_received.emit(
                    TranslationEvent(
                        kind="cancelled",
                        book_id=t_bid,
                        translation_id=int(t_id or 0),
                        target_language="",
                    )
                )
                if t_bid:
                    self.translation_state_changed.emit(t_bid)

        if self._cancelling_gen and self._job is not None:
            job = self._job
            bid = self._active_book_id or ""
            tid = self._active_job_trans_id
            if job.is_running():
                job.terminate_if_alive()
                if getattr(job, "_thread_mode", False):
                    job.join(timeout=1.5)
                if not job.is_running():
                    job.close()
                    self._job = None
                    self._active_book_id = None
                    self._active_job_trans_id = None
                    self._last_event = None
                    self._cancelling_gen = False
                    if tid is not None:
                        self.storage.mark_translation_after_cancel(tid)
                    elif bid:
                        self.storage.mark_book_after_cancel(bid)
                    self.event_received.emit(
                        GenerationEvent(kind="cancelled", book_id=bid, translation_id=tid)
                    )
                    if bid:
                        self.state_changed.emit(bid)
                else:
                    self._cancel_watchdog.start(1000)

        if self._job is None and self._trans_job is None:
            self._timer.stop()

    def _stop_and_close_job(self, job: Any, *, wait_timeout: float) -> None:
        job.cancel()
        job.join(timeout=wait_timeout)
        if job.is_running():
            job.terminate_if_alive()
            job.join(timeout=1.0)
        job.close()

    def cancel_all(self, *, wait_timeout: float = 3.0) -> None:
        """Cancel and wait for all active generation and translation jobs."""
        self._pending_audio_after_trans = None
        if self._job is not None:
            job = self._job
            bid = self._active_book_id or ""
            tid = self._active_job_trans_id
            self._stop_and_close_job(job, wait_timeout=wait_timeout)
            self._job = None
            self._active_book_id = None
            self._active_job_trans_id = None
            self._last_event = None
            self._cancelling_gen = False
            if tid is not None:
                self.storage.mark_translation_after_cancel(tid)
            elif bid:
                self.storage.mark_book_after_cancel(bid)
            if bid:
                self.state_changed.emit(bid)
        if self._trans_job is not None:
            tjob = self._trans_job
            tbid = self._active_trans_book_id or ""
            ttid = self._active_trans_id
            self._stop_and_close_job(tjob, wait_timeout=wait_timeout)
            self._trans_job = None
            self._active_trans_book_id = None
            self._active_trans_id = None
            self._last_trans_event = None
            self._cancelling_trans = False
            if ttid is not None:
                self.storage.mark_translation_after_cancel(ttid)
            if tbid:
                self.translation_state_changed.emit(tbid)
        self._timer.stop()

    def cancel_book(self, book_id: str, *, wait_timeout: float = 2.0) -> None:
        """Cancel and briefly wait for any active generation/translation on ``book_id``."""
        if (
            self._pending_audio_after_trans
            and str(self._pending_audio_after_trans.get("book_id")) == book_id
        ):
            self._pending_audio_after_trans = None
        if self._job is not None and self._active_book_id == book_id:
            job = self._job
            self._stop_and_close_job(job, wait_timeout=wait_timeout)
            self._job = None
            self._active_book_id = None
            self._active_job_trans_id = None
            self._last_event = None
            self._cancelling_gen = False
            self.state_changed.emit(book_id)
        if self._trans_job is not None and self._active_trans_book_id == book_id:
            tjob = self._trans_job
            self._stop_and_close_job(tjob, wait_timeout=wait_timeout)
            self._trans_job = None
            self._active_trans_book_id = None
            self._active_trans_id = None
            self._last_trans_event = None
            self._cancelling_trans = False
            self.translation_state_changed.emit(book_id)

    def cancel_translation(
        self, book_id: str, translation_id: int, *, wait_timeout: float = 2.0
    ) -> None:
        """Cancel any active job targeting a specific translation variant."""
        if (
            self._pending_audio_after_trans
            and str(self._pending_audio_after_trans.get("book_id")) == book_id
            and self._pending_audio_after_trans.get("translation_id") == translation_id
        ):
            self._pending_audio_after_trans = None
        if (
            self._trans_job is not None
            and self._active_trans_book_id == book_id
            and self._active_trans_id == translation_id
        ):
            tjob = self._trans_job
            self._stop_and_close_job(tjob, wait_timeout=wait_timeout)
            self._trans_job = None
            self._active_trans_book_id = None
            self._active_trans_id = None
            self._last_trans_event = None
            self._cancelling_trans = False
            self.translation_state_changed.emit(book_id)
        if (
            self._job is not None
            and self._active_book_id == book_id
            and (
                self._active_job_trans_id == translation_id
                or (
                    self._last_event is not None
                    and self._last_event.translation_id == translation_id
                )
            )
        ):
            job = self._job
            self._stop_and_close_job(job, wait_timeout=wait_timeout)
            self._job = None
            self._active_book_id = None
            self._active_job_trans_id = None
            self._last_event = None
            self._cancelling_gen = False
            self.state_changed.emit(book_id)

    def shutdown(self) -> None:
        self._cancel_watchdog.stop()
        self._timer.stop()
        self._pending_audio_after_trans = None
        self._cancelling_gen = False
        self._cancelling_trans = False
        if self._job is not None and self._job.is_running():
            self._job.stop_for_exit()
        if self._trans_job is not None and self._trans_job.is_running():
            self._trans_job.stop_for_exit()

    def _poll(self) -> None:
        # 1. Poll active translation job
        if self._trans_job is not None:
            t_events = self._trans_job.poll_events()
            t_finished = False
            t_succeeded = False
            for tev in t_events:
                self._last_trans_event = tev
                self.translation_event_received.emit(tev)
                if tev.kind == "translation_done":
                    t_finished = True
                    t_succeeded = True
                elif tev.kind in ("cancelled", "error"):
                    t_finished = True
                    self._pending_audio_after_trans = None
            if not self._trans_job.is_running() and not t_events:
                t_finished = True

            if t_finished:
                t_bid = self._active_trans_book_id or ""
                self._trans_job.join(timeout=1.0)
                self._trans_job.close()
                self._trans_job = None
                self._active_trans_book_id = None
                self._active_trans_id = None
                self._last_trans_event = None
                self._cancelling_trans = False
                pending_audio = self._pending_audio_after_trans
                if t_succeeded and pending_audio is not None:
                    # Keep _pending_audio_after_trans populated until the audio job
                    # actually starts so observers never see a false idle frame where
                    # the Generate audio button flashes visible between jobs.
                    try:
                        if pending_audio.get("translation_id") is None:
                            self.resume_book(str(pending_audio["book_id"]))
                        else:
                            self.start_translation_audio(
                                str(pending_audio["book_id"]),
                                int(pending_audio["translation_id"]),  # type: ignore[arg-type]
                                regenerate=bool(pending_audio["regenerate"]),
                                voice=str(pending_audio["voice"]),
                                speed=float(pending_audio["speed"]),  # type: ignore[arg-type]
                                device_mode=str(pending_audio["device_mode"]),
                                accent=str(pending_audio["accent"]),
                                accent_strength=float(pending_audio["accent_strength"]),  # type: ignore[arg-type]
                                emotion=str(pending_audio["emotion"]),
                                emotion_strength=float(pending_audio["emotion_strength"]),  # type: ignore[arg-type]
                                pitch=float(pending_audio["pitch"]),  # type: ignore[arg-type]
                                expressiveness=float(pending_audio["expressiveness"]),  # type: ignore[arg-type]
                            )
                    finally:
                        self._pending_audio_after_trans = None
                else:
                    self._pending_audio_after_trans = None
                if t_bid:
                    self.translation_state_changed.emit(t_bid)

        # 2. Poll active TTS generation job
        if self._job is not None:
            events = self._job.poll_events()
            finished = False
            for ev in events:
                self._last_event = ev
                self.event_received.emit(ev)
                if ev.kind in ("book_done", "cancelled", "error"):
                    finished = True

            if not self._job.is_running() and not events:
                finished = True

            if finished:
                bid = self._active_book_id or ""
                self._job.join(timeout=1.0)
                self._job.close()
                self._job = None
                self._active_book_id = None
                self._active_job_trans_id = None
                self._last_event = None
                self._cancelling_gen = False
                if bid:
                    self.state_changed.emit(bid)

        if self._job is None and self._trans_job is None:
            self._timer.stop()


class _ToggleCardFrame(QFrame):
    """Card container that forwards empty/label clicks to its toggle checkbox."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checkbox: QCheckBox | None = None

    def bind_checkbox(self, checkbox: QCheckBox) -> None:
        self._checkbox = checkbox

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._checkbox is not None
            and self._checkbox.isEnabled()
            and self.rect().contains(event.position().toPoint())
        ):
            self._checkbox.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class VoicePickerDialog(QDialog):
    """Compact dialog for choosing engine, voice, expressive style, Character Voices, and pace."""

    def __init__(
        self,
        tokens: ThemeTokens,
        book_title: str,
        preview_text: str,
        default_voice: str,
        default_speed: float,
        default_smart_voice: bool = False,
        parent: QWidget | None = None,
        *,
        default_engine: str | None = None,
        default_device_mode: str = "auto",
        default_language: str | None = None,
        default_accent: str = "auto",
        default_accent_strength: float = 1.0,
        default_emotion: str = "neutral",
        default_emotion_strength: float = 1.0,
        default_pitch: float = 0.0,
        default_expressiveness: float = 0.0,
        storage: BookStorage | None = None,
        book_id: str | None = None,
        chapter_texts: Iterable[str] | None = None,
        saved_cast: Iterable[object] | None = None,
        allow_character_voices: bool = True,
    ) -> None:
        super().__init__(parent)
        from app.core.casting import CastAnalysis, CastMember, analyze_book_cast

        self.tokens = tokens
        self._storage = storage
        self._chapter_texts = [str(t or "") for t in (chapter_texts or ())]
        self._allow_character_voices = allow_character_voices
        self._cast_analysis: CastAnalysis | None = None
        self._custom_cast: list[CastMember] | None = None
        self._saved_cast_seed: list[object] = list(saved_cast or ())
        self._cast_reviewed = False
        self._had_saved_smart = bool(default_smart_voice and self._saved_cast_seed)

        self.setObjectName("VoicePickerDialog")
        self.setWindowTitle(strings.ACTION_GENERATE_AUDIO)
        self.setModal(True)
        self.resize(680, 580)
        self.setMinimumSize(560, 480)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "VoicePickerDialog"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        header_col = QVBoxLayout()
        header_col.setContentsMargins(0, 0, 0, 0)
        header_col.setSpacing(3)

        self.heading_lbl = QLabel(book_title, self)
        self.heading_lbl.setObjectName("SectionTitle")
        self.heading_lbl.setWordWrap(True)
        header_col.addWidget(self.heading_lbl)

        self.gen_time_note = QLabel(strings.GEN_TIME_NOTE, self)
        self.gen_time_note.setObjectName("Caption")
        self.gen_time_note.setWordWrap(True)
        header_col.addWidget(self.gen_time_note)

        layout.addLayout(header_col)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("WizardStack")
        layout.addWidget(self.stack, 1)

        scroll = QScrollArea(self.stack)
        scroll.setObjectName("WizardScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget(scroll)
        host.setObjectName("WizardPage")
        host_l = QVBoxLayout(host)
        host_l.setContentsMargins(0, 0, 6, 4)
        host_l.setSpacing(8)
        host_l.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.selector = VoiceSelectorWidget(
            tokens,
            preview_text,
            default_voice,
            default_speed,
            host,
            default_engine=default_engine,
            default_device_mode=default_device_mode,
            default_language=default_language,
            default_accent=default_accent,
            default_accent_strength=default_accent_strength,
            default_emotion=default_emotion,
            default_emotion_strength=default_emotion_strength,
            default_pitch=default_pitch,
            default_expressiveness=default_expressiveness,
            storage=storage,
            book_id=book_id,
            book_title=book_title,
            show_language_badge=False,
        )
        self.selector.warmup()

        char_card = _ToggleCardFrame(self.selector)
        char_card.setObjectName("Card")
        self.smart_voice_card = char_card
        cc_l = QHBoxLayout(char_card)
        cc_l.setContentsMargins(14, 10, 14, 10)
        cc_l.setSpacing(12)

        cc_text = QVBoxLayout()
        cc_text.setContentsMargins(0, 0, 0, 0)
        cc_text.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        self.smart_voice_title_lbl = QLabel("Character Voices", char_card)
        self.smart_voice_title_lbl.setFont(ui_font(13, semibold=True))
        self.smart_voice_title_lbl.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        title_row.addWidget(self.smart_voice_title_lbl)
        self.smart_voice_badge = QLabel("", char_card)
        self.smart_voice_badge.setObjectName("LanguagePillBadge")
        self.smart_voice_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.smart_voice_badge.setStyleSheet(
            f"background-color: {tokens.bg};"
            f" color: {tokens.text_secondary};"
            f" border: 1px solid {tokens.divider};"
            f" border-radius: 9px; padding: 1px 7px; font-size: 11px; font-weight: 500;"
        )
        self.smart_voice_badge.hide()
        title_row.addWidget(self.smart_voice_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        cc_text.addLayout(title_row)

        self.smart_voice_hint = QLabel(
            "Uses distinct voices for dialogue · May take longer to generate",
            char_card,
        )
        self.smart_voice_hint.setObjectName("Caption")
        self.smart_voice_hint.setWordWrap(True)
        self.smart_voice_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        cc_text.addWidget(self.smart_voice_hint)
        cc_l.addLayout(cc_text, 1)

        self.smart_voice_chk = QCheckBox("", char_card)
        self.smart_voice_chk.setAccessibleName("Character Voices")
        self.smart_voice_chk.setFixedSize(24, 24)
        self.smart_voice_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.smart_voice_chk.setStyleSheet("spacing: 0px;")
        self.smart_voice_chk.setChecked(default_smart_voice)
        char_card.bind_checkbox(self.smart_voice_chk)
        self.smart_voice_chk.toggled.connect(self._on_smart_voice_toggled)
        cc_l.addWidget(self.smart_voice_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        self.selector.set_character_voices_widget(char_card, visible=allow_character_voices)

        host_l.addWidget(self.selector)
        scroll.setWidget(host)
        self.stack.addWidget(scroll)

        from app.ui.cast_view import VoiceCastPanel

        self.cast_panel = VoiceCastPanel(
            tokens,
            self.stack,
            storage=storage,
            heading_text=strings.STEP5_CAST_HEADING,
            show_heading=True,
        )
        self.stack.addWidget(self.cast_panel)

        if self._allow_character_voices and self._chapter_texts:
            self._cast_analysis = analyze_book_cast(
                self._chapter_texts,
                narrator_voice=self.selector.selected_voice(),
                engine=self.selector.selected_engine(),
                language=self.selector.selected_language(),
            )
            if self._had_saved_smart:
                self._cast_reviewed = True

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        layout.addWidget(footer_div)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        cancel_btn = QPushButton(strings.BTN_CANCEL, self)
        cancel_btn.setObjectName("DialogSecondaryButton")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            cancel_btn, "x", tokens.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)
        footer.addStretch(1)

        self.single_narrator_btn = QPushButton("Use single narrator", self)
        self.single_narrator_btn.setObjectName("DialogSecondaryButton")
        self.single_narrator_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.single_narrator_btn,
            "volume-2",
            tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.single_narrator_btn.clicked.connect(self._choose_single_narrator)
        self.single_narrator_btn.hide()
        footer.addWidget(self.single_narrator_btn)

        self.back_btn = QPushButton(strings.BTN_BACK, self)
        self.back_btn.setObjectName("DialogSecondaryButton")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.back_btn, "chevron-left", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.back_btn.clicked.connect(self._go_back)
        self.back_btn.hide()
        footer.addWidget(self.back_btn)

        self.primary_btn = QPushButton(strings.BTN_GENERATE, self)
        self.primary_btn.setObjectName("PrimaryButton")
        self.primary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.primary_btn, "headphones", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.primary_btn.clicked.connect(self._on_primary_clicked)
        footer.addWidget(self.primary_btn)
        layout.addLayout(footer)

        self._sync_cast_card_ui()
        self._sync_footer_ui()

    def _current_cast_candidates(self) -> list[Any]:
        from app.core.casting import analyze_book_cast, merge_cast_with_saved

        if not self._chapter_texts:
            return []
        voice = self.selector.selected_voice()
        engine = self.selector.selected_engine()
        language = self.selector.selected_language()
        if self._cast_analysis is None or self._cast_analysis.suggested_narrator != voice:
            self._cast_analysis = analyze_book_cast(
                self._chapter_texts,
                narrator_voice=voice,
                engine=engine,
                language=language,
            )
        base = list(self._cast_analysis.cast)
        if not base:
            return []
        source_saved = (
            self._custom_cast if self._custom_cast is not None else self._saved_cast_seed
        )
        if source_saved:
            return merge_cast_with_saved(base, source_saved, engine=engine)
        return base

    def _wants_cast_step(self) -> bool:
        return (
            self._allow_character_voices
            and bool(self._chapter_texts)
            and self.smart_voice_chk.isEnabled()
            and self.smart_voice_chk.isChecked()
            and self._cast_analysis is not None
            and len(self._cast_analysis.cast) > 0
        )

    def _sync_footer_ui(self) -> None:
        on_cast = self.stack.currentIndex() == 1
        self.gen_time_note.setVisible(not on_cast)
        self.back_btn.hide()
        self.single_narrator_btn.setVisible(on_cast)
        if not on_cast and self._wants_cast_step():
            self.primary_btn.setText(strings.BTN_NEXT)
            set_button_icon(
                self.primary_btn,
                "chevron-right",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
        else:
            self.primary_btn.setText(strings.BTN_GENERATE)
            set_button_icon(
                self.primary_btn,
                "headphones",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )

    def _on_primary_clicked(self) -> None:
        if self.stack.currentIndex() == 0 and self._wants_cast_step():
            self.open_cast_step()
            return
        if self.stack.currentIndex() == 1:
            chosen = self.cast_panel.resulting_cast()
            if chosen:
                self._custom_cast = list(chosen)
                self._cast_reviewed = True
        self.accept()

    def _go_back(self) -> None:
        if self.stack.currentIndex() == 1:
            chosen = self.cast_panel.resulting_cast()
            if chosen:
                self._custom_cast = list(chosen)
                self._cast_reviewed = True
            self.cast_panel.stop_preview()
            self.stack.setCurrentIndex(0)
            self._sync_cast_card_ui()
            self._sync_footer_ui()

    def _choose_single_narrator(self) -> None:
        self.cast_panel.stop_preview()
        self._custom_cast = []
        self._cast_reviewed = False
        self.smart_voice_chk.setChecked(False)
        self.stack.setCurrentIndex(0)
        self._sync_cast_card_ui()
        self._sync_footer_ui()

    def _sync_cast_card_ui(self) -> None:
        if not self._allow_character_voices:
            self.smart_voice_chk.setEnabled(False)
            self.smart_voice_chk.setChecked(False)
            return
        supports_cast = get_language_option(
            self.selector.selected_language()
        ).supports_english_accents
        has_texts = bool(self._chapter_texts)
        detected = list(self._cast_analysis.cast) if self._cast_analysis is not None else []
        has_cast = len(detected) > 0
        kind_lbl = (
            "Fiction"
            if self._cast_analysis and self._cast_analysis.book_type == "fiction"
            else "Non-fiction"
        )
        if not supports_cast:
            self.smart_voice_chk.setEnabled(False)
            self.smart_voice_chk.setChecked(False)
            self.smart_voice_card.setCursor(Qt.CursorShape.ArrowCursor)
            self.smart_voice_title_lbl.setStyleSheet(
                f"color: {self.tokens.text_secondary};"
            )
            self.smart_voice_card.setStyleSheet(
                f"QFrame#Card {{ background-color: {self.tokens.bg};"
                f" border: 1px solid {self.tokens.divider};"
                f" border-radius: {self.tokens.radius_md}px; }}"
            )
            self.smart_voice_badge.setText("Unavailable")
            self.smart_voice_badge.show()
            self.smart_voice_hint.setText("Available for English books only.")
            return
        if has_texts and not has_cast:
            self.smart_voice_chk.setEnabled(False)
            self.smart_voice_chk.setChecked(False)
            self.smart_voice_card.setCursor(Qt.CursorShape.ArrowCursor)
            self.smart_voice_title_lbl.setStyleSheet(
                f"color: {self.tokens.text_secondary};"
            )
            self.smart_voice_card.setStyleSheet(
                f"QFrame#Card {{ background-color: {self.tokens.bg};"
                f" border: 1px solid {self.tokens.divider};"
                f" border-radius: {self.tokens.radius_md}px; }}"
            )
            self.smart_voice_badge.setText(f"{kind_lbl} · 0 detected")
            self.smart_voice_badge.show()
            self.smart_voice_hint.setText(
                'No dialogue detected. Works with quoted, Name: "...", or NAME: script format.'
            )
            return
        self.smart_voice_chk.setEnabled(True)
        self.smart_voice_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.smart_voice_title_lbl.setStyleSheet(f"color: {self.tokens.text};")
        self.smart_voice_card.setStyleSheet("")
        checked = self.smart_voice_chk.isChecked()
        if has_cast:
            count = len(detected)
            noun = "character" if count == 1 else "characters"
            if checked and self._cast_reviewed:
                self.smart_voice_badge.setText(f"{count} {noun} · Configured")
                self.smart_voice_hint.setText(
                    f"{count} {noun} ready · Click Next to review or change voices."
                )
            elif checked:
                self.smart_voice_badge.setText(f"{kind_lbl} · {count} detected")
                self.smart_voice_hint.setText(
                    f"{count} {noun} detected · Click Next to assign character voices."
                )
            else:
                self.smart_voice_badge.setText(f"{kind_lbl} · {count} detected")
                self.smart_voice_hint.setText(
                    "Uses distinct voices for dialogue · May take longer to generate"
                )
            self.smart_voice_badge.show()
        else:
            self.smart_voice_badge.hide()
            self.smart_voice_hint.setText(
                "Uses distinct voices for dialogue · May take longer to generate"
            )

    def _on_smart_voice_toggled(self, _checked: bool = False) -> None:
        self._sync_cast_card_ui()
        self._sync_footer_ui()

    def open_cast_step(self) -> bool:
        """Advance inline to the Character Voices assignment screen (no popup)."""
        candidates = self._current_cast_candidates()
        if not candidates:
            self._sync_cast_card_ui()
            self._sync_footer_ui()
            return False
        style = self.selector.style_kwargs()
        voice = self.selector.selected_voice()
        speed = self.selector.selected_speed()
        preserve = self._cast_reviewed or bool(self._saved_cast_seed)
        self.selector.stop_and_park_preview()
        self.cast_panel.set_cast(
            candidates,
            voice,
            speed,
            engine=str(style["engine"]),
            device_mode=str(style["device_mode"]),
            language=str(style["language"]),
            chapter_texts=self._chapter_texts,
            preserve_styles=preserve,
        )
        self.stack.setCurrentIndex(1)
        self._sync_footer_ui()
        return True

    def cast_analysis(self) -> Any:
        """Return latest CastAnalysis if chapter texts were provided."""
        return self._cast_analysis

    def cast_reviewed(self) -> bool:
        """Return True if the user already reviewed/saved character voice assignments."""
        return self._cast_reviewed

    def resulting_cast(self) -> list[Any]:
        """Return customized cast (or merged saved cast) when Character Voices is enabled."""
        if not self.smart_voice_chk.isChecked():
            return []
        if self.stack.currentIndex() == 1:
            return list(self.cast_panel.resulting_cast())
        if self._custom_cast is not None:
            return list(self._custom_cast)
        return self._current_cast_candidates()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.cast_panel.cleanup(park_engine=False)
        self.selector.cleanup(park_engine=False)
        super().closeEvent(event)

    def reject(self) -> None:
        self.cast_panel.cleanup(park_engine=False)
        self.selector.cleanup(park_engine=False)
        super().reject()

    def accept(self) -> None:
        self.cast_panel.cleanup(park_engine=True)
        self.selector.cleanup(park_engine=True)
        super().accept()
