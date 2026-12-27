"""Offline ZONOS3-Mini GGUF synthesizer backed by a persistent local stdio worker."""

from __future__ import annotations

import atexit
import ctypes
import json
import math
import os
import queue as queue_mod
import subprocess
import tempfile
import threading
import time
import weakref
from collections import deque
from collections.abc import Iterable
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from app.core.languages import (
    DEFAULT_LANGUAGE,
    get_language_option,
    normalize_language,
)
from app.core.paths import default_bin_dir
from app.core.pronunciation import (
    PronunciationRule,
    apply_pronunciation_rules,
    normalize_text_for_tts,
)
from app.core.security import (
    ChecksumError,
    fingerprint_files,
    safe_join,
    verify_checksums,
    verify_fingerprint,
)

ZONOS3_SAMPLE_RATE = 44100
ZONOS3_SUBDIR = "zonos3"
ZONOS3_BACKBONE_FILE = "backbone-ptq.gguf"
ZONOS3_ZAC_FILE = "zac-keep2.gguf"
ZONOS3_STEER_FILE = "steer.gguf"
WORKER_EXE_NAME = "zonos3-worker.exe"
WORKER_STARTUP_TIMEOUT_SEC = 60.0
WORKER_REQUEST_TIMEOUT_SEC = 180.0

DEVICE_MODES: tuple[str, ...] = ("auto", "gpu", "cpu")
DEVICE_MODE_LABELS: dict[str, str] = {
    "auto": "Auto (GPU with CPU fallback)",
    "gpu": "GPU (Vulkan)",
    "cpu": "CPU only",
}


@dataclass(frozen=True)
class Zonos3VoiceOption:
    """Curated English ZONOS3-Mini preset speaker metadata."""

    voice_id: str
    label: str
    gender: str
    accent: str
    style: str
    embedding_relpath: str


ZONOS3_VOICES: tuple[Zonos3VoiceOption, ...] = (
    Zonos3VoiceOption(
        "zonos_savannah",
        "Savannah (Female)",
        "female",
        "american",
        "warm",
        "voices/English/Savannah_en-American_F_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_wyatt",
        "Wyatt (Male)",
        "male",
        "american",
        "calm",
        "voices/English/Wyatt_en-American_M_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_imogen",
        "Imogen (Female)",
        "female",
        "british",
        "calm",
        "voices/English/Imogen_en-British_F_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_rupert",
        "Rupert (Male)",
        "male",
        "british",
        "warm",
        "voices/English/Rupert_en-British_M_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_cillian",
        "Cillian (Male)",
        "male",
        "irish",
        "warm",
        "voices/English/Cillian_en-Irish_M_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_thaddeus",
        "Thaddeus (Male)",
        "male",
        "american",
        "deep",
        "voices/English/Thaddeus_en-announcervoice_M_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_jett",
        "Jett (Male)",
        "male",
        "american",
        "energetic",
        "voices/English/Jett_en-energetic_M_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_willow",
        "Willow (Female)",
        "female",
        "american",
        "soft",
        "voices/English/Willow_en-asrm_F_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_morgana",
        "Morgana (Female)",
        "female",
        "american",
        "dramatic",
        "voices/English/Morgana_en-witch_F_1.embedding.npy",
    ),
    Zonos3VoiceOption(
        "zonos_sakura",
        "Sakura (Female)",
        "female",
        "american",
        "bright",
        "voices/English/Sakura_en-anime_F_1.embedding.npy",
    ),
)

DEFAULT_ZONOS3_VOICE = "zonos_savannah"
ZONOS3_VOICE_BY_ID: dict[str, Zonos3VoiceOption] = {v.voice_id: v for v in ZONOS3_VOICES}
ZONOS3_VOICE_IDS = set(ZONOS3_VOICE_BY_ID.keys())


@dataclass(frozen=True)
class AccentOption:
    """Accent option mapped to steer.gguf direction keys."""

    accent_id: str
    label: str
    direction_id: str | None


ACCENT_OPTIONS: tuple[AccentOption, ...] = (
    AccentOption("auto", "Voice Default", None),
    AccentOption("american", "American", "accents_en.american"),
    AccentOption("british", "British", "accents_en.british"),
    AccentOption("indian", "Indian English", "accents_en.indian"),
    AccentOption("irish", "Irish", "accents_en.irish"),
    AccentOption("scottish", "Scottish", "accents_en.scottish"),
    AccentOption("australian", "Australian", "accents_en.australian"),
    AccentOption("welsh", "Welsh", "accents_en.welsh"),
)
ACCENT_BY_ID: dict[str, AccentOption] = {a.accent_id: a for a in ACCENT_OPTIONS}


@dataclass(frozen=True)
class EmotionPreset:
    """Emotion / delivery preset calibrated from steer.gguf safe ranges."""

    emotion_id: str
    label: str
    base_controls: dict[str, float]


EMOTION_PRESETS: tuple[EmotionPreset, ...] = (
    EmotionPreset("neutral", "Neutral (Natural)", {}),
    EmotionPreset(
        "calm",
        "Calm & Reflective",
        {"mood.arousal": -0.9, "mood.valence": 0.4, "delivery.conversational": -0.8},
    ),
    EmotionPreset(
        "warm",
        "Warm Storyteller",
        {"emotions.happy": 1.6, "mood.valence": 1.2, "expressive.expressive": 1.0},
    ),
    EmotionPreset(
        "happy",
        "Cheerful & Bright",
        {"emotions.happy": 2.8, "mood.valence": 1.8, "mood.arousal": 0.9},
    ),
    EmotionPreset(
        "dramatic",
        "Dramatic & Tense",
        {"expressive.expressive": 2.0, "mood.arousal": 1.0, "texture.authoritative": 1.4},
    ),
    EmotionPreset(
        "suspenseful",
        "Suspense & Whisper",
        {"emotions.scared": 2.8, "mood.arousal": 0.8, "delivery.whisper": 0.6},
    ),
    EmotionPreset(
        "sad",
        "Somber & Soft",
        {"emotions.sad": 2.8, "mood.valence": -1.2, "mood.arousal": -0.8},
    ),
    EmotionPreset(
        "angry",
        "Stern & Intense",
        {"emotions.angry": 2.6, "mood.arousal": 1.1, "mood.dominance": 1.6},
    ),
)
EMOTION_BY_ID: dict[str, EmotionPreset] = {e.emotion_id: e for e in EMOTION_PRESETS}


def default_worker_path() -> Path:
    """Locate bundled zonos3-worker.exe for source or frozen PyInstaller runs."""
    return default_bin_dir() / WORKER_EXE_NAME


def zonos3_model_targets() -> list[str]:
    """Return relative model asset paths covered by ZONOS3 integrity checks."""
    return [
        f"{ZONOS3_SUBDIR}/{ZONOS3_BACKBONE_FILE}",
        f"{ZONOS3_SUBDIR}/{ZONOS3_ZAC_FILE}",
        f"{ZONOS3_SUBDIR}/{ZONOS3_STEER_FILE}",
        *[f"{ZONOS3_SUBDIR}/{v.embedding_relpath}" for v in ZONOS3_VOICES],
    ]


_WORKER_FINGERPRINTS: dict[Path, dict[str, tuple[int, int]]] = {}
_WORKER_FP_LOCK = threading.Lock()
_WORKER_CACHE_MIN_AGE_NS = 2_000_000_000
_MAX_WORKER_LINE_CHARS = 1_048_576
_MAX_WORKER_QUEUE_ITEMS = 64
_MAX_OUT_F32_BYTES = 256 * 1024 * 1024


def verify_zonos3_worker(worker_path: Path, *, require_manifest: bool = True) -> None:
    """Verify SHA-256 digest of zonos3-worker.exe against bin/checksums.json."""
    target = Path(worker_path).resolve()
    bin_dir = target.parent
    manifest = bin_dir / "checksums.json"
    if not manifest.is_file():
        if require_manifest:
            raise ChecksumError(f"Missing {manifest}")
        return
    with _WORKER_FP_LOCK:
        cached = _WORKER_FINGERPRINTS.get(target)
    if verify_fingerprint(bin_dir, [target.name], cached):
        return
    verify_checksums(bin_dir, [target.name])
    fp = fingerprint_files(bin_dir, [target.name])
    # Guard against NTFS/FS coarse timestamp granularity on rapid same-size rewrites
    try:
        st = target.stat()
        if time.time_ns() - st.st_mtime_ns >= _WORKER_CACHE_MIN_AGE_NS:
            with _WORKER_FP_LOCK:
                _WORKER_FINGERPRINTS[target] = fp
    except OSError:
        pass


class _WinJobObjectBasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _WinIoCounters(ctypes.Structure):
    _fields_ = [(f"c{i}", ctypes.c_uint64) for i in range(6)]


class _WinJobObjectExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _WinJobObjectBasicLimitInfo),
        ("IoInfo", _WinIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


def _create_kill_on_close_job() -> int | None:
    """Create a Windows Job Object configured to kill child processes on handle close."""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _WinJobObjectExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        return None


def _assign_process_to_job(job_handle: int | None, proc: subprocess.Popen[str]) -> None:
    """Attach a spawned child process to a Windows Job Object (best effort)."""
    if os.name != "nt" or not job_handle:
        return
    try:
        raw_handle = getattr(proc, "_handle", None)
        if not raw_handle:
            return
        kernel32 = ctypes.windll.kernel32
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject(
            wintypes.HANDLE(job_handle), wintypes.HANDLE(int(raw_handle))
        )
    except Exception:
        pass


def _close_win_handle(handle: int | None) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
    except Exception:
        pass


def verify_zonos3_models(models_dir: Path) -> dict[str, tuple[int, int]]:
    """Verify SHA-256 digests of ZONOS3-Mini GGUFs and all voice embeddings."""
    root = Path(models_dir).resolve()
    targets = zonos3_model_targets()
    verify_checksums(root, targets)
    return fingerprint_files(root, targets)


def build_steer_controls(
    *,
    speed: float = 1.0,
    language: str = DEFAULT_LANGUAGE,
    accent: str = "auto",
    accent_strength: float = 1.0,
    emotion: str = "neutral",
    emotion_strength: float = 1.0,
    pitch: float = 0.0,
    expressiveness: float = 0.0,
) -> tuple[dict[str, float], float]:
    """Map high-level Audioworm sliders onto safe steer.gguf doses and speaking rate."""
    safe_speed = max(0.25, min(3.0, float(speed)))
    controls: dict[str, float] = {}
    lang_opt = get_language_option(language)

    if abs(safe_speed - 1.0) > 0.03:
        # delivery.tempo is roughly log-rate: +1 ~ 1.28x faster, -1 ~ 0.69x slower.
        tempo = math.log(safe_speed) / math.log(1.38)
        controls["delivery.tempo"] = round(max(-2.2, min(2.2, tempo)), 3)

    acc = ACCENT_BY_ID.get(str(accent or "auto").strip().lower())
    safe_acc_strength = max(0.0, min(1.8, float(accent_strength)))
    if (
        lang_opt.supports_english_accents
        and acc
        and acc.direction_id
        and safe_acc_strength > 0.01
    ):
        controls[acc.direction_id] = round(safe_acc_strength, 3)

    emo = EMOTION_BY_ID.get(str(emotion or "neutral").strip().lower())
    safe_emo_strength = max(0.0, min(1.5, float(emotion_strength)))
    if emo and safe_emo_strength > 0.01:
        for key, base_val in emo.base_controls.items():
            controls[key] = controls.get(key, 0.0) + round(base_val * safe_emo_strength, 3)
        if "mood.arousal" in controls:
            controls["mood.arousal"] = round(
                max(-1.2, min(1.2, controls["mood.arousal"])), 3
            )

    safe_pitch = max(-2.0, min(2.0, float(pitch)))
    if abs(safe_pitch) > 0.05:
        controls["pitch.pitch"] = round(safe_pitch, 3)

    safe_expr = max(-1.5, min(3.0, float(expressiveness)))
    if abs(safe_expr) > 0.05:
        controls["expressive.expressive"] = round(
            controls.get("expressive.expressive", 0.0) + safe_expr, 3
        )

    speaking_rate = round(15.0 * safe_speed, 2)
    return controls, speaking_rate


def _read_stdout_lines(stream: Any, out_q: queue_mod.Queue[str | None]) -> None:
    try:
        while True:
            line = stream.readline(_MAX_WORKER_LINE_CHARS + 1)
            if not line:
                break
            if len(line) > _MAX_WORKER_LINE_CHARS:
                # Discard oversized malformed line until newline/EOF
                while line and not line.endswith("\n"):
                    line = stream.readline(_MAX_WORKER_LINE_CHARS + 1)
                continue
            out_q.put(line)
    except Exception:
        pass
    finally:
        try:
            out_q.put(None, timeout=1.0)
        except Exception:
            pass


def _drain_stream(stream: Any, tail: deque[str]) -> None:
    try:
        for line in stream:
            stripped = str(line).rstrip()
            if stripped:
                tail.append(stripped)
    except Exception:
        pass


def _tail_rms(arr: np.ndarray, tail_samples: int = 441) -> float:
    """Return trailing 10 ms RMS energy at 44.1 kHz to detect mid-word EOS cutoffs."""
    if len(arr) < tail_samples:
        return 0.0
    tail = arr[-tail_samples:]
    return float(np.sqrt(float(np.dot(tail, tail)) / tail_samples))


def _peak_abs(arr: np.ndarray) -> float:
    """Return max absolute sample value without allocating a full-size np.abs copy."""
    if len(arr) == 0:
        return 0.0
    return max(float(arr.max()), -float(arr.min()))


@lru_cache(maxsize=16)
def _fade_windows(sample_rate: int, fade_ms: int) -> tuple[np.ndarray, np.ndarray]:
    fade_n = max(0, int(round((fade_ms / 1000.0) * sample_rate)))
    if fade_n <= 1:
        empty = np.empty(0, dtype=np.float32)
        return empty, empty
    t = np.linspace(0.0, np.pi * 0.5, fade_n, dtype=np.float32)
    return (np.sin(t) ** 2).astype(np.float32), (np.cos(t) ** 2).astype(np.float32)


def _find_active_bounds(
    mono: np.ndarray, thresh: float, chunk_size: int = 4096
) -> tuple[int, int] | None:
    """Locate first and last sample index exceeding ``thresh`` via early-exit edge scans."""
    n = len(mono)
    first = -1
    for i in range(0, n, chunk_size):
        seg = mono[i : i + chunk_size]
        hits = np.flatnonzero(np.abs(seg) > thresh)
        if len(hits) > 0:
            first = i + int(hits[0])
            break
    if first < 0:
        return None
    last = first
    for j in range(n, first, -chunk_size):
        start_j = max(first, j - chunk_size)
        seg = mono[start_j:j]
        hits = np.flatnonzero(np.abs(seg) > thresh)
        if len(hits) > 0:
            last = start_j + int(hits[-1])
            break
    return first, last


def _trim_and_declick(
    arr: np.ndarray,
    sample_rate: int = ZONOS3_SAMPLE_RATE,
    thresh: float = 0.0025,
    pad_ms: int = 45,
    fade_ms: int = 10,
    *,
    apply_fade: bool = True,
) -> np.ndarray:
    """Trim dead digital silence edges while preserving natural tails and avoiding clicks."""
    mono = np.asarray(arr, dtype=np.float32).reshape(-1)
    if len(mono) == 0 or (len(mono) <= 4410 and float(np.std(mono)) < 1e-6):
        return mono
    bounds = _find_active_bounds(mono, thresh)
    if bounds is None:
        return mono
    first, last = bounds
    pad = int(round((pad_ms / 1000.0) * sample_rate))
    start = max(0, first - pad)
    end = min(len(mono), last + 1 + pad)
    trimmed = mono[start:end]
    if not apply_fade:
        return trimmed
    trimmed = trimmed.copy()
    fin_w, fout_w = _fade_windows(sample_rate, fade_ms)
    fade_n = min(len(fin_w), len(trimmed) // 4)
    if fade_n > 1:
        if fade_n == len(fin_w):
            trimmed[:fade_n] *= fin_w
            trimmed[-fade_n:] *= fout_w
        else:
            t = np.linspace(0.0, np.pi * 0.5, fade_n, dtype=np.float32)
            trimmed[:fade_n] *= np.sin(t) ** 2
            trimmed[-fade_n:] *= np.cos(t) ** 2
    return trimmed


@dataclass(frozen=True)
class SynthStats:
    """Per-segment synthesis telemetry used by EtaEstimator."""

    attempts: int = 1
    restarted: bool = False
    backend: str = ""
    elapsed_sec: float = 0.0
    audio_sec: float = 0.0
    effective_units: float = 1.0
    is_short: bool = False


def _win_ascii_safe_path(path: Path) -> str:
    """Return an ASCII-safe Windows 8.3 short path when available for C fopen() workers."""
    raw = str(path)
    if os.name != "nt" or raw.isascii():
        return raw
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        target = path if path.exists() else path.parent
        buf = ctypes.create_unicode_buffer(1024)
        n = k32.GetShortPathNameW(str(target), buf, len(buf))
        if n > 0:
            short = Path(buf.value)
            resolved = short if path.exists() else (short / path.name)
            return str(resolved)
    except Exception:
        pass
    return raw


class Zonos3Engine:
    """Persistent offline ZONOS3-Mini GGUF synthesizer over stdio JSON."""

    sample_rate = ZONOS3_SAMPLE_RATE
    engine_id = "zonos3"

    def __init__(
        self,
        models_dir: Path,
        device_mode: str = "auto",
        worker_path: Path | None = None,
        verify_hashes: bool = True,
        expected_fingerprint: dict[str, tuple[int, int]] | None = None,
    ) -> None:
        self.models_dir = Path(models_dir).resolve()
        self.device_mode = device_mode if device_mode in DEVICE_MODES else "auto"
        self.worker_path = (worker_path or default_worker_path()).resolve()
        self.resolved_backend: str = "unknown"

        if verify_hashes and not verify_fingerprint(
            self.models_dir, zonos3_model_targets(), expected_fingerprint
        ):
            verify_zonos3_models(self.models_dir)

        if not self.worker_path.is_file():
            raise ChecksumError(
                f"Bundled ZONOS3 runtime binary is missing: {self.worker_path.name}"
            )
        if verify_hashes:
            is_default_worker = self.worker_path == default_worker_path().resolve()
            verify_zonos3_worker(
                self.worker_path,
                require_manifest=(worker_path is None or is_default_worker),
            )

        self.zonos3_dir = safe_join(self.models_dir, ZONOS3_SUBDIR)
        self._backbone_path = safe_join(self.zonos3_dir, ZONOS3_BACKBONE_FILE)
        self._zac_path = safe_join(self.zonos3_dir, ZONOS3_ZAC_FILE)
        self._steer_path = safe_join(self.zonos3_dir, ZONOS3_STEER_FILE)

        self._lock = threading.Lock()
        self._abort_event = threading.Event()
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="audioworm_z3_")
        self._tmp_out_path = Path(self._tmp_dir.name) / "out.f32"
        self._proc: subprocess.Popen[str] | None = None
        self._job_handle: int | None = _create_kill_on_close_job()
        self._stderr_tail: deque[str] = deque(maxlen=50)
        self._stderr_thread: threading.Thread | None = None
        self._stdout_queue: queue_mod.Queue[str | None] = queue_mod.Queue(
            maxsize=_MAX_WORKER_QUEUE_ITEMS
        )
        self._stdout_thread: threading.Thread | None = None
        self._last_restart_flag = False
        self._last_worker_meta: dict[str, Any] = {}
        self.last_synth_stats: SynthStats | None = None
        weak_self = weakref.ref(self)

        def _atexit_close() -> None:
            inst = weak_self()
            if inst is not None:
                inst.close()

        self._atexit_cb = _atexit_close
        atexit.register(self._atexit_cb)
        self._start_worker()

    def _start_worker(self) -> None:
        cmd = [
            str(self.worker_path),
            _win_ascii_safe_path(self._backbone_path),
            "--zac",
            _win_ascii_safe_path(self._zac_path),
            "--steer",
            _win_ascii_safe_path(self._steer_path),
            f"--{self.device_mode}",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._stderr_tail.clear()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=creationflags,
        )
        _assign_process_to_job(self._job_handle, self._proc)
        assert self._proc.stderr is not None
        self._stderr_thread = threading.Thread(
            target=_drain_stream,
            args=(self._proc.stderr, self._stderr_tail),
            daemon=True,
        )
        self._stderr_thread.start()

        assert self._proc.stdout is not None
        self._stdout_queue = queue_mod.Queue(maxsize=_MAX_WORKER_QUEUE_ITEMS)
        self._stdout_thread = threading.Thread(
            target=_read_stdout_lines,
            args=(self._proc.stdout, self._stdout_queue),
            daemon=True,
        )
        self._stdout_thread.start()

        ready: dict[str, Any] | None = None
        deadline = time.monotonic() + WORKER_STARTUP_TIMEOUT_SEC
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                line = self._stdout_queue.get(timeout=rem)
            except queue_mod.Empty:
                break
            if line is None:
                break
            if line.startswith("ZONOS3_READY:"):
                try:
                    parsed = json.loads(line.split(":", 1)[1])
                except json.JSONDecodeError:
                    ready = {"ok": False, "error": "Malformed worker ready response."}
                    break
                if isinstance(parsed, dict):
                    ready = parsed
                else:
                    ready = {"ok": False, "error": "Invalid worker ready schema."}
                break
        if not ready or not ready.get("ok"):
            err = (
                ready.get("error")
                if ready
                else "Worker exited or timed out before ready signal."
            )
            tail = "\n".join(self._stderr_tail)
            self.close()
            raise RuntimeError(f"ZONOS3-Mini startup failed: {err}\n{tail}".strip())

        self.resolved_backend = str(ready.get("backend") or "cpu")

    def _ensure_running(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            self._start_worker()

    def _resolve_embedding_path(self, voice: str) -> Path:
        opt = ZONOS3_VOICE_BY_ID.get(voice) or ZONOS3_VOICE_BY_ID[DEFAULT_ZONOS3_VOICE]
        rel = Path(opt.embedding_relpath)
        return safe_join(self.zonos3_dir, *rel.parts)

    def synthesize(
        self,
        text: str,
        voice: str = DEFAULT_ZONOS3_VOICE,
        speed: float = 1.0,
        *,
        language: str = DEFAULT_LANGUAGE,
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
        pronunciation_rules: Iterable[PronunciationRule] | None = None,
        seed: int = 42,
        already_normalized: bool = False,
        apply_fade: bool = True,
    ) -> np.ndarray:
        """Synthesize text into 44.1 kHz mono float32 samples with ZONOS3-Mini."""
        if already_normalized:
            spoken_text = text
        else:
            spoken_text = normalize_text_for_tts(
                apply_pronunciation_rules(text, pronunciation_rules)
            )
        if not spoken_text or not any(ch.isalnum() for ch in spoken_text):
            self.last_synth_stats = SynthStats(
                attempts=0,
                restarted=False,
                backend=self.resolved_backend,
                elapsed_sec=0.0,
                audio_sec=0.1,
                effective_units=0.0,
                is_short=False,
            )
            return np.zeros(int(ZONOS3_SAMPLE_RATE * 0.1), dtype=np.float32)

        resolved_language = normalize_language(language)
        emb_path = self._resolve_embedding_path(voice)
        controls, speaking_rate = build_steer_controls(
            speed=speed,
            language=resolved_language,
            accent=accent,
            accent_strength=accent_strength,
            emotion=emotion,
            emotion_strength=emotion_strength,
            pitch=pitch,
            expressiveness=expressiveness,
        )
        # Prevent Zonos3 from emitting EOS before speaking very short 1-2 word phrases
        utf8_len = len(spoken_text.encode("utf-8"))
        is_short_phrase = len(spoken_text) < 25 and utf8_len < 36
        if is_short_phrase:
            speaking_rate = min(speaking_rate, round(8.0 * max(0.8, min(1.25, speed)), 2))

        # Scale frame ceiling using UTF-8 byte density so multi-byte scripts never truncate mid-word
        slow_factor = max(1.0, 1.0 / max(0.25, float(speed)))
        effective_len = max(len(spoken_text), int(round(utf8_len * 0.75)))
        effective_units = max(1.0, float(effective_len * slow_factor))
        max_frames = max(240, min(2400, int(effective_len * 2.8 * slow_factor) + 200))

        t_synth0 = time.perf_counter()
        attempts = 0
        self._last_restart_flag = False
        with self._lock:
            self._last_worker_meta = {}
            attempts += 1
            arr = self._run_synth_request(
                spoken_text,
                emb_path,
                controls,
                speaking_rate,
                seed,
                max_frames,
                language=resolved_language,
            )
            meta = self._last_worker_meta
            has_meta_frames = "frames" in meta and "eos_frame" in meta
            hit_frame_cap = (
                (
                    meta.get("eos_frame") is None
                    and int(meta.get("frames") or 0) >= max_frames
                )
                if has_meta_frames
                else (len(arr) >= max_frames * 2400)
            )
            arr_peak = _peak_abs(arr)
            arr_tail = _tail_rms(arr)
            if len(arr) == 0 or arr_peak < 0.015:
                # Recover silent drops on ultra-short words with gentler rate & ellipsis lead
                retry_rate = min(speaking_rate, 7.5)
                retry_text = f"... {spoken_text}" if len(spoken_text) < 20 else spoken_text
                attempts += 1
                self._last_worker_meta = {}
                arr2 = self._run_synth_request(
                    retry_text,
                    emb_path,
                    controls,
                    retry_rate,
                    (int(seed) + 1) & 0x7FFFFFFF,
                    max_frames,
                    language=resolved_language,
                )
                if len(arr2) > 0 and _peak_abs(arr2) > arr_peak:
                    arr = arr2
            elif hit_frame_cap and arr_tail > 0.05:
                attempts += 1
                self._last_worker_meta = {}
                arr3 = self._run_synth_request(
                    spoken_text,
                    emb_path,
                    controls,
                    speaking_rate,
                    seed,
                    min(2800, int(max_frames * 1.6)),
                    language=resolved_language,
                )
                if len(arr3) > len(arr):
                    arr = arr3
            elif len(spoken_text) < 30 and arr_tail > 0.02:
                # Retry short words when premature EOS cuts off mid-syllable.
                best_arr = arr
                best_tail = arr_tail
                for offset in (3, 57):
                    attempts += 1
                    self._last_worker_meta = {}
                    cand = self._run_synth_request(
                        spoken_text,
                        emb_path,
                        controls,
                        min(speaking_rate, 7.5),
                        (int(seed) + offset) & 0x7FFFFFFF,
                        max_frames,
                        language=resolved_language,
                    )
                    if len(cand) > 0 and _peak_abs(cand) >= 0.015:
                        cand_tail = _tail_rms(cand)
                        if cand_tail < best_tail:
                            best_arr = cand
                            best_tail = cand_tail
                        if cand_tail <= 0.01:
                            break
                arr = best_arr

            if len(arr) == 0:
                out_arr = np.zeros(int(ZONOS3_SAMPLE_RATE * 0.1), dtype=np.float32)
            else:
                out_arr = _trim_and_declick(
                    arr, sample_rate=self.sample_rate, apply_fade=apply_fade
                )

        self.last_synth_stats = SynthStats(
            attempts=max(1, attempts),
            restarted=self._last_restart_flag,
            backend=self.resolved_backend,
            elapsed_sec=max(0.001, time.perf_counter() - t_synth0),
            audio_sec=len(out_arr) / float(self.sample_rate),
            effective_units=effective_units,
            is_short=is_short_phrase,
        )
        return out_arr

    def _run_synth_request(
        self,
        spoken_text: str,
        emb_path: Path,
        controls: dict[str, float],
        speaking_rate: float,
        seed: int,
        max_frames: int,
        *,
        language: str = DEFAULT_LANGUAGE,
    ) -> np.ndarray:
        out_path = self._tmp_out_path
        req = {
            "text": spoken_text,
            "language": language,
            "normalize": True,
            "speaker_embedding_path": _win_ascii_safe_path(emb_path),
            "controls": controls,
            "speaking_rate": speaking_rate,
            "seed": int(seed) & 0x7FFFFFFF,
            "max_frames": max_frames,
            "out_f32": _win_ascii_safe_path(out_path),
        }
        try:
            resp = self._send_request_with_retry(req)
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error") or "Synthesis failed."))
            self._last_worker_meta = resp
            self.resolved_backend = str(resp.get("backend") or self.resolved_backend)
            if not out_path.is_file():
                return np.zeros(0, dtype=np.float32)
            out_size = out_path.stat().st_size
            if out_size == 0:
                return np.zeros(0, dtype=np.float32)
            if out_size > _MAX_OUT_F32_BYTES:
                raise RuntimeError("ZONOS3-Mini output exceeded safety size limit.")
            expected = int(resp.get("samples") or 0)
            arr = np.fromfile(out_path, dtype=np.float32).reshape(-1)
            if expected > 0 and len(arr) > expected:
                arr = arr[:expected]
            return arr
        finally:
            out_path.unlink(missing_ok=True)

    def _send_request_with_retry(self, req: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps(req, ensure_ascii=False) + "\n"
        for attempt in range(2):
            if self._abort_event.is_set():
                raise RuntimeError("Synthesis cancelled.")
            self._ensure_running()
            assert self._proc is not None
            assert self._proc.stdin is not None
            assert self._proc.stdout is not None
            try:
                self._proc.stdin.write(payload)
                self._proc.stdin.flush()
                deadline = time.monotonic() + WORKER_REQUEST_TIMEOUT_SEC
                while True:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    try:
                        line = self._stdout_queue.get(timeout=rem)
                    except queue_mod.Empty:
                        break
                    if line is None:
                        break
                    if line.startswith("ZONOS3_RES:"):
                        try:
                            parsed = json.loads(line.split(":", 1)[1])
                        except json.JSONDecodeError as exc:
                            raise RuntimeError(
                                "ZONOS3-Mini returned malformed JSON response."
                            ) from exc
                        if not isinstance(parsed, dict):
                            raise RuntimeError(
                                "ZONOS3-Mini returned invalid response schema."
                            )
                        return parsed
            except BrokenPipeError, OSError:
                pass
            if self._abort_event.is_set():
                self._terminate_proc()
                raise RuntimeError("Synthesis cancelled.")
            # Worker exited cleanly or crashed mid-request; restart once.
            self._last_restart_flag = True
            self._terminate_proc()
            if attempt == 1:
                tail = "\n".join(self._stderr_tail)
                raise RuntimeError(
                    f"ZONOS3-Mini worker stopped unexpectedly.\n{tail}".strip()
                )
        raise RuntimeError("ZONOS3-Mini worker failed to return a response.")

    def abort_for_cancel(self) -> None:
        """Stop the active worker immediately without allowing automatic restart."""
        self._abort_event.set()
        self._terminate_proc()

    def clear_abort(self) -> None:
        """Clear a prior cancel flag before reusing a healthy engine instance."""
        self._abort_event.clear()

    def _terminate_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin and proc.poll() is None:
                proc.stdin.write('{"cmd":"quit"}\n')
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def close(self) -> None:
        """Stop the persistent worker and release temporary storage."""
        cb = getattr(self, "_atexit_cb", None)
        if cb is not None:
            self._atexit_cb = None
            try:
                atexit.unregister(cb)
            except Exception:
                pass
        self._abort_event.set()
        with self._lock:
            self._terminate_proc()
            job = getattr(self, "_job_handle", None)
            self._job_handle = None
            _close_win_handle(job)
            try:
                self._tmp_dir.cleanup()
            except Exception:
                pass

    def __enter__(self) -> Zonos3Engine:
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()
