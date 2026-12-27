"""TTS engine facade, curated voice catalog, and model checksum verification."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from app.core.paths import default_models_dir
from app.core.zonos3_engine import (
    DEFAULT_ZONOS3_VOICE,
    ZONOS3_SAMPLE_RATE,
    ZONOS3_VOICES,
    Zonos3Engine,
    verify_zonos3_models,
)

SAMPLE_RATE = ZONOS3_SAMPLE_RATE
DEFAULT_MODEL_NAME = "zonos3/backbone-ptq.gguf"

ENGINE_ZONOS3 = "zonos3"
DEFAULT_ENGINE = ENGINE_ZONOS3
VALID_ENGINES: tuple[str, ...] = (ENGINE_ZONOS3,)
ENGINE_LABELS: dict[str, str] = {
    ENGINE_ZONOS3: "ZONOS3-Mini (Expressive + GPU)",
}


@dataclass(frozen=True)
class VoiceOption:
    """Curated TTS voice metadata."""

    voice_id: str
    label: str
    gender: str
    accent: str
    style: str


_CURATED_VOICES: tuple[VoiceOption, ...] = tuple(
    VoiceOption(v.voice_id, v.label, v.gender, v.accent, v.style) for v in ZONOS3_VOICES
)


def list_voices_for_engine(engine_id: str = DEFAULT_ENGINE) -> tuple[VoiceOption, ...]:
    """Return curated ZONOS3-Mini voice options."""
    del engine_id
    return _CURATED_VOICES


def default_voice_for_engine(engine_id: str = DEFAULT_ENGINE) -> str:
    """Return default narrator voice ID."""
    del engine_id
    return DEFAULT_ZONOS3_VOICE


def sample_rate_for_engine(engine_id: str = DEFAULT_ENGINE) -> int:
    """Return native output sample rate (Hz)."""
    del engine_id
    return ZONOS3_SAMPLE_RATE


_SESSION_MODEL_FINGERPRINTS: dict[Path, dict[str, tuple[int, int]]] = {}
_FINGERPRINT_LOCK = threading.Lock()


def set_verified_model_fingerprint(
    fingerprint: dict[str, tuple[int, int]] | None,
    models_dir: Path | None = None,
) -> None:
    """Cache in-session verified model (size, mtime_ns) fingerprints keyed by models_dir."""
    key = (models_dir or default_models_dir()).resolve()
    with _FINGERPRINT_LOCK:
        if fingerprint:
            _SESSION_MODEL_FINGERPRINTS[key] = dict(fingerprint)
        else:
            _SESSION_MODEL_FINGERPRINTS.pop(key, None)


def get_verified_model_fingerprint(
    models_dir: Path | None = None,
) -> dict[str, tuple[int, int]] | None:
    """Return cached in-session verified model fingerprint for models_dir, if any."""
    key = (models_dir or default_models_dir()).resolve()
    with _FINGERPRINT_LOCK:
        fp = _SESSION_MODEL_FINGERPRINTS.get(key)
        return dict(fp) if fp else None


def verify_engine_models(
    engine_id: str = DEFAULT_ENGINE,
    models_dir: Path | None = None,
    model_name: str = DEFAULT_MODEL_NAME,
) -> dict[str, tuple[int, int]]:
    """Verify bundled checksums for the ZONOS3-Mini model assets and cache fingerprint."""
    del engine_id, model_name
    target_dir = (models_dir or default_models_dir()).resolve()
    fp = verify_zonos3_models(target_dir)
    set_verified_model_fingerprint(fp, models_dir=target_dir)
    return fp


def create_tts_engine(
    engine_id: str = DEFAULT_ENGINE,
    models_dir: Path | None = None,
    model_name: str = DEFAULT_MODEL_NAME,
    device_mode: str = "auto",
    expected_fingerprint: dict[str, tuple[int, int]] | None = None,
) -> Zonos3Engine:
    """Instantiate Zonos3Engine with verified local model files."""
    del engine_id, model_name
    target_dir = (models_dir or default_models_dir()).resolve()
    if expected_fingerprint is not None:
        fp = expected_fingerprint
    else:
        fp = get_verified_model_fingerprint(models_dir=target_dir)
    return Zonos3Engine(
        models_dir=target_dir,
        device_mode=device_mode,
        expected_fingerprint=fp,
    )
