"""Shared, outlier-resistant ETA estimator for offline translation and TTS jobs."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.languages import get_language_option


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def script_group_for_language(language: str) -> str:
    """Group languages by FLORES-200 script tag for cross-language prior sharing."""
    opt = get_language_option(language)
    parts = opt.flores_code.split("_")
    script = parts[1].lower() if len(parts) > 1 else "other"
    if script in ("deva", "beng", "gujr", "guru", "knda", "mlym", "orya", "taml", "telu"):
        return "indic"
    if script in ("hans", "hant", "jpan"):
        return "cjk"
    if script in ("latn", "cyrl", "arab", "thai", "hang", "hebr", "grek", "geor"):
        return script
    return "other"


def speed_bucket(speed: float) -> str:
    """Quantize narration speed into 0.25x buckets for calibration lookup."""
    safe = max(0.25, min(3.0, float(speed)))
    return f"{round(safe * 4.0) / 4.0:.2f}"


def tts_work_units(spoken_text: str, speed: float = 1.0) -> tuple[float, bool]:
    """Compute ZONOS3-aligned cost units and short-phrase flag for normalized text."""
    utf8_len = len(spoken_text.encode("utf-8"))
    eff_len = max(len(spoken_text), int(round(utf8_len * 0.75)))
    slow_factor = max(1.0, 1.0 / max(0.25, float(speed)))
    is_short = len(spoken_text) < 25 and utf8_len < 36
    return max(1.0, eff_len * slow_factor), is_short


def calibration_lookup_keys(kind: str, backend: str, *parts: str) -> list[str]:
    """Build hierarchical lookup keys from most-specific to most-general."""
    clean_kind = kind.strip().lower()
    clean_backend = (backend or "unknown").strip().lower()
    norm_parts = [(p or "*").strip().lower() for p in parts]
    if clean_kind == "tts" and len(norm_parts) == 2:
        script, sb = norm_parts
        return [
            f"tts:{clean_backend}:{script}:{sb}",
            f"tts:{clean_backend}:{script}:*",
            f"tts:{clean_backend}:*:{sb}",
            f"tts:{clean_backend}:*:*",
        ]
    if clean_kind == "translate" and len(norm_parts) == 2:
        src, tgt = norm_parts
        return [
            f"translate:{clean_backend}:{src}:{tgt}",
            f"translate:{clean_backend}:*:{tgt}",
            f"translate:{clean_backend}:*:*",
        ]
    joined = ":".join(norm_parts) if norm_parts else "*"
    return [f"{clean_kind}:{clean_backend}:{joined}"]


def round_eta_seconds(seconds: int) -> int:
    """Round ETA to human-appropriate granularity to avoid false precision."""
    if seconds < 0:
        return -1
    if seconds == 0:
        return 0
    if seconds < 60:
        if seconds < 10:
            return seconds
        return int(round(seconds / 10.0) * 10)
    if seconds < 600:  # < 10 min -> nearest 1 min
        return int(round(seconds / 60.0) * 60)
    if seconds < 1200:  # 10..20 min -> nearest 2 min
        return int(round(seconds / 120.0) * 120)
    if seconds < 3600:  # 20..60 min -> nearest 5 min
        return int(round(seconds / 300.0) * 300)
    if seconds < 14400:  # 1..4 hr -> nearest 10 min
        return int(round(seconds / 600.0) * 600)
    return int(round(seconds / 900.0) * 900)  # >= 4 hr -> nearest 15 min


@dataclass(frozen=True)
class UnitObservation:
    """Measured wall-clock timing for one completed TTS segment or translation batch."""

    work_units: float
    elapsed_sec: float
    is_short: bool = False
    attempts: int = 1
    restarted: bool = False
    backend: str = ""
    audio_sec: float = 0.0
    is_outlier: bool = False


@dataclass
class CalibrationProfile:
    """Compact persisted throughput calibration for one hardware/language bucket."""

    intercept_sec: float = 0.0
    slope_sec_per_unit: float = 0.0
    rate_sec_per_unit: float = 0.0
    retry_prob_short: float = 0.08
    retry_prob_normal: float = 0.01
    retry_extra_mult: float = 1.0
    short_mult: float = 1.25
    aux_sec_per_audio_sec: float = 0.0
    aux_fixed_per_chapter_sec: float = 0.0
    sample_count: int = 0
    updated_at: str = ""

    def is_usable(self) -> bool:
        return self.sample_count >= 3 and (
            self.rate_sec_per_unit > 0.0 or self.slope_sec_per_unit > 0.0
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "intercept_sec": round(self.intercept_sec, 6),
            "slope_sec_per_unit": round(self.slope_sec_per_unit, 8),
            "rate_sec_per_unit": round(self.rate_sec_per_unit, 8),
            "retry_prob_short": round(self.retry_prob_short, 4),
            "retry_prob_normal": round(self.retry_prob_normal, 4),
            "retry_extra_mult": round(self.retry_extra_mult, 4),
            "short_mult": round(self.short_mult, 4),
            "aux_sec_per_audio_sec": round(self.aux_sec_per_audio_sec, 6),
            "aux_fixed_per_chapter_sec": round(self.aux_fixed_per_chapter_sec, 4),
            "sample_count": int(self.sample_count),
            "updated_at": self.updated_at or _utc_iso(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> CalibrationProfile | None:
        if not isinstance(data, dict):
            return None
        try:
            prof = cls(
                intercept_sec=max(0.0, float(data.get("intercept_sec", 0.0))),
                slope_sec_per_unit=max(0.0, float(data.get("slope_sec_per_unit", 0.0))),
                rate_sec_per_unit=max(0.0, float(data.get("rate_sec_per_unit", 0.0))),
                retry_prob_short=max(
                    0.0, min(0.8, float(data.get("retry_prob_short", 0.08)))
                ),
                retry_prob_normal=max(
                    0.0, min(0.5, float(data.get("retry_prob_normal", 0.01)))
                ),
                retry_extra_mult=max(
                    0.2, min(4.0, float(data.get("retry_extra_mult", 1.0)))
                ),
                short_mult=max(0.5, min(4.0, float(data.get("short_mult", 1.25)))),
                aux_sec_per_audio_sec=max(
                    0.0, min(2.0, float(data.get("aux_sec_per_audio_sec", 0.0)))
                ),
                aux_fixed_per_chapter_sec=max(
                    0.0, min(30.0, float(data.get("aux_fixed_per_chapter_sec", 0.0)))
                ),
                sample_count=max(0, int(data.get("sample_count", 0))),
                updated_at=str(data.get("updated_at") or ""),
            )
            return prof if prof.is_usable() else None
        except TypeError, ValueError:
            return None


def select_calibration_profile(
    store: dict[str, dict[str, Any]], keys: list[str]
) -> CalibrationProfile | None:
    """Return the most-specific usable CalibrationProfile matching ``keys``."""
    for key in keys:
        prof = CalibrationProfile.from_dict(store.get(key))
        if prof is not None:
            return prof
    return None


class EtaEstimator:
    """Outlier-resistant two-term (fixed + marginal) ETA estimator with regime detection."""

    def __init__(
        self,
        *,
        backend: str = "",
        prior: CalibrationProfile | None = None,
        prior_weight: float = 6.0,
        warmup_skip: int = 2,
        min_samples: int = 3,
        min_steady_sec: float = 10.0,
        window_size: int = 80,
        recency_decay: float = 0.96,
        outlier_ratio: float = 4.0,
        outlier_floor_sec: float = 15.0,
        regime_streak_threshold: int = 5,
        regime_high_ratio: float = 1.5,
        regime_low_ratio: float = 0.65,
        smoothing_alpha: float = 0.25,
        max_step_ratio: float = 0.12,
        on_backend_change: Callable[[str], CalibrationProfile | None] | None = None,
    ) -> None:
        self.backend = (backend or "").strip().lower()
        self._prior: CalibrationProfile | None = (
            prior if (prior and prior.is_usable()) else None
        )
        self.prior_weight = max(0.0, float(prior_weight))
        self.warmup_skip = max(0, int(warmup_skip))
        self.min_samples = max(1, int(min_samples))
        self.min_steady_sec = max(0.0, float(min_steady_sec))
        self.window_size = max(8, int(window_size))
        self.recency_decay = max(0.8, min(1.0, float(recency_decay)))
        self.outlier_ratio = max(1.5, float(outlier_ratio))
        self.outlier_floor_sec = max(1.0, float(outlier_floor_sec))
        self.regime_streak_threshold = max(2, int(regime_streak_threshold))
        self.regime_high_ratio = max(1.15, float(regime_high_ratio))
        self.regime_low_ratio = max(0.2, min(0.9, float(regime_low_ratio)))
        self.smoothing_alpha = max(0.05, min(1.0, float(smoothing_alpha)))
        self.max_step_ratio = max(0.02, min(1.0, float(max_step_ratio)))
        self._on_backend_change = on_backend_change

        # Clean steady-state (work_units, elapsed_sec) observations
        self._samples: deque[tuple[float, float]] = deque(maxlen=self.window_size)
        self._short_samples: deque[tuple[float, float]] = deque(maxlen=40)
        self._recent_pending: deque[tuple[float, float]] = deque(
            maxlen=self.regime_streak_threshold
        )

        self._warmup_seen = 0
        self._clean_count = 0
        self._steady_elapsed_sec = 0.0
        self._total_audio_sec = 0.0
        self._total_units_for_audio = 0.0
        self._slow_streak = 0
        self._fast_streak = 0

        # Separate overhead estimators (never poison base regression)
        p = self._prior
        self._retry_prob_short = p.retry_prob_short if p else 0.08
        self._retry_prob_normal = p.retry_prob_normal if p else 0.01
        self._retry_extra_mult = p.retry_extra_mult if p else 1.0
        self._short_mult = p.short_mult if p else 1.25
        self._aux_sec_per_audio_sec = p.aux_sec_per_audio_sec if p else 0.0
        self._aux_fixed_per_chapter_sec = p.aux_fixed_per_chapter_sec if p else 0.0

        # Display smoothing state
        self._smoothed_eta: float | None = None
        self._snap_next = True

        # Track audio duration ratio for TTS encode overhead estimation
        self._total_audio_sec = 0.0
        self._total_units_for_audio = 0.0
        self._model_cache: tuple[float, float, float] | None = None

    @property
    def clean_sample_count(self) -> int:
        return self._clean_count

    @property
    def has_prior(self) -> bool:
        return self._prior is not None and self._prior.is_usable()

    def is_ready(self) -> bool:
        if self.has_prior:
            return True
        return (
            self._clean_count >= self.min_samples
            and self._steady_elapsed_sec >= self.min_steady_sec
        )

    def reset_for_backend(
        self, new_backend: str, *, prior: CalibrationProfile | None = None
    ) -> None:
        """Reset rate history immediately after a GPU<->CPU backend transition."""
        self.backend = (new_backend or "").strip().lower()
        self._prior = prior if (prior and prior.is_usable()) else None
        self._samples.clear()
        self._short_samples.clear()
        self._recent_pending.clear()
        self._model_cache = None
        self._warmup_seen = 0
        self._clean_count = 0
        self._steady_elapsed_sec = 0.0
        self._total_audio_sec = 0.0
        self._total_units_for_audio = 0.0
        self._slow_streak = 0
        self._fast_streak = 0
        self._smoothed_eta = None
        self._snap_next = True
        if self._prior is not None:
            self._retry_prob_short = self._prior.retry_prob_short
            self._retry_prob_normal = self._prior.retry_prob_normal
            self._retry_extra_mult = self._prior.retry_extra_mult
            self._short_mult = self._prior.short_mult
            self._aux_sec_per_audio_sec = self._prior.aux_sec_per_audio_sec
            self._aux_fixed_per_chapter_sec = self._prior.aux_fixed_per_chapter_sec

    def _update_retry_stats(self, obs: UnitObservation) -> None:
        had_retry = 1.0 if obs.attempts > 1 else 0.0
        alpha = 0.08
        if obs.is_short:
            self._retry_prob_short = (
                1.0 - alpha
            ) * self._retry_prob_short + alpha * had_retry
        else:
            self._retry_prob_normal = (
                1.0 - alpha
            ) * self._retry_prob_normal + alpha * had_retry
        if obs.attempts > 1:
            base = self._predict_base(obs.work_units, is_short=obs.is_short)
            if base > 0.05:
                extra = max(0.2, (obs.elapsed_sec - base) / base)
                extra_per_retry = min(3.0, extra / max(1, obs.attempts - 1))
                self._retry_extra_mult = (
                    0.8 * self._retry_extra_mult + 0.2 * extra_per_retry
                )

    def _fit_model(self) -> tuple[float, float, float]:
        """Return clamped (intercept_a, slope_b, single_rate_r), cached until data changes."""
        if self._model_cache is not None:
            return self._model_cache
        res = self._fit_model_uncached()
        self._model_cache = res
        return res

    def _fit_model_uncached(self) -> tuple[float, float, float]:
        """Compute clamped (intercept_a, slope_b, single_rate_r)."""
        pairs: list[tuple[float, float, float]] = []  # (u, t, weight)
        n = len(self._samples)
        for i, (u, t) in enumerate(self._samples):
            age = n - 1 - i
            w = self.recency_decay**age
            pairs.append((u, t, w))

        # Fall back to short samples if job consists solely of short phrases
        if not pairs and self._short_samples:
            ns = len(self._short_samples)
            for i, (u, t) in enumerate(self._short_samples):
                age = ns - 1 - i
                pairs.append((u, t, self.recency_decay**age))

        # Blend prior if still active
        sum_w_live = sum(w for _, _, w in pairs)
        prior_w = self.prior_weight if self._prior is not None else 0.0
        prior_r = 0.0
        prior_a = 0.0
        prior_b = 0.0
        if self._prior is not None:
            prior_r = (
                self._prior.rate_sec_per_unit
                if self._prior.rate_sec_per_unit > 0.0
                else self._prior.slope_sec_per_unit
            )
            prior_a = self._prior.intercept_sec
            prior_b = (
                self._prior.slope_sec_per_unit
                if self._prior.slope_sec_per_unit > 0.0
                else prior_r
            )

        if not pairs:
            return (prior_a, prior_b, prior_r)

        # Single-parameter ratio (robust baseline)
        sum_wt = sum(w * t for _, t, w in pairs)
        sum_wu = sum(w * u for u, _, w in pairs)
        live_r = sum_wt / max(1e-6, sum_wu)
        if self._prior is not None and prior_r > 0.0:
            blended_r = (prior_w * prior_r + sum_w_live * live_r) / max(
                1e-6, prior_w + sum_w_live
            )
        else:
            blended_r = live_r

        # Check whether we have enough length diversity for two-term WLS
        if len(pairs) < 5:
            if self._prior is not None and prior_b > 0.0 and prior_w > 0.0:
                mix = sum_w_live / (prior_w + sum_w_live)
                a = (1.0 - mix) * prior_a
                b = (1.0 - mix) * prior_b + mix * live_r
                return (max(0.0, a), max(1e-8, b), max(1e-8, blended_r))
            return (0.0, max(1e-8, blended_r), max(1e-8, blended_r))

        mean_u = sum_wu / max(1e-6, sum_w_live)
        mean_t = sum_wt / max(1e-6, sum_w_live)
        var_u = sum(w * (u - mean_u) ** 2 for u, _, w in pairs) / max(1e-6, sum_w_live)
        std_u = math.sqrt(max(0.0, var_u))
        cv_u = std_u / max(1e-6, mean_u)

        if cv_u < 0.15 or var_u <= 1e-6:
            return (0.0, max(1e-8, blended_r), max(1e-8, blended_r))

        cov_ut = sum(w * (u - mean_u) * (t - mean_t) for u, t, w in pairs) / max(
            1e-6, sum_w_live
        )
        slope = cov_ut / var_u
        intercept = mean_t - slope * mean_u

        # Clamp non-physical regressions safely back toward origin-through ratio
        if intercept < 0.0:
            sum_wu2 = sum(w * u * u for u, _, w in pairs)
            sum_wut = sum(w * u * t for u, t, w in pairs)
            intercept = 0.0
            slope = sum_wut / max(1e-6, sum_wu2)
        if slope <= 0.0 or slope < 0.2 * live_r:
            intercept = 0.0
            slope = live_r

        # Shrink softly with prior when active
        if self._prior is not None and prior_b > 0.0 and prior_w > 0.0:
            mix = sum_w_live / (prior_w + sum_w_live)
            intercept = (1.0 - mix) * prior_a + mix * intercept
            slope = (1.0 - mix) * prior_b + mix * slope

        return (max(0.0, intercept), max(1e-8, slope), max(1e-8, blended_r))

    def _predict_base(self, work_units: float, *, is_short: bool = False) -> float:
        a, b, r = self._fit_model()
        if a == 0.0 and b == 0.0 and r == 0.0:
            return 0.0
        base = a + b * max(0.0, work_units)
        if is_short and self._samples:
            base *= self._short_mult
        return max(0.0, base)

    def _transition_regime(self) -> None:
        """Drop stale history and prior when sustained speed change is confirmed."""
        self._prior = None
        self._samples.clear()
        self._samples.extend(self._recent_pending)
        self._recent_pending.clear()
        self._slow_streak = 0
        self._fast_streak = 0
        self._clean_count = len(self._samples)
        self._steady_elapsed_sec = sum(t for _, t in self._samples)
        self._model_cache = None
        self._snap_next = True

    def record(self, obs: UnitObservation) -> bool:
        """Ingest one measured unit. Returns True if a regime reset occurred."""
        regime_reset = False
        obs_backend = (obs.backend or "").strip().lower()
        if obs_backend and self.backend and obs_backend != self.backend:
            fallback_prior = (
                self._on_backend_change(obs_backend) if self._on_backend_change else None
            )
            self.reset_for_backend(obs_backend, prior=fallback_prior)
            regime_reset = True
        elif obs_backend and not self.backend:
            self.backend = obs_backend

        u = max(1.0, float(obs.work_units))
        t = max(0.001, float(obs.elapsed_sec))

        if obs.audio_sec > 0.0 and not obs.restarted and not obs.is_outlier:
            self._total_audio_sec += obs.audio_sec
            self._total_units_for_audio += u

        # Always track retry likelihood separately, even on retry/restart observations
        if not obs.restarted and not obs.is_outlier:
            self._update_retry_stats(obs)

        # Never contaminate base throughput with worker restarts or explicit stalls
        if obs.restarted or obs.is_outlier:
            return regime_reset

        # Do not let multi-attempt retry spikes poison clean base regression
        if obs.attempts > 1:
            return regime_reset

        # Skip cold-start warmup calls from regression (still tracked in caller's done work)
        if self._warmup_seen < self.warmup_skip:
            self._warmup_seen += 1
            return regime_reset

        # Track short-phrase multiplier against main model instead of distorting prose rate
        if obs.is_short and self._samples:
            pred_plain = self._predict_base(u, is_short=False)
            if pred_plain > 0.05 and t < max(
                self.outlier_floor_sec, self.outlier_ratio * pred_plain
            ):
                ratio = max(0.6, min(3.5, t / pred_plain))
                self._short_mult = 0.85 * self._short_mult + 0.15 * ratio
            self._short_samples.append((u, t))
            return regime_reset

        # Outlier and regime-change detection against current prediction (normal prose only)
        if not obs.is_short:
            pred = self._predict_base(u, is_short=False)
            if pred > 0.0 and (self._clean_count >= 3 or self.has_prior):
                limit_high = max(self.outlier_floor_sec, self.outlier_ratio * pred)
                if t > limit_high:
                    # Reject extreme isolated spikes (sleep/AV/thermal stall) without poisoning regime
                    return regime_reset

                if t > self.regime_high_ratio * pred:
                    self._slow_streak += 1
                    self._fast_streak = 0
                    self._recent_pending.append((u, t))
                    if self._slow_streak >= self.regime_streak_threshold:
                        self._transition_regime()
                        return True
                    # Hold suspect samples out of the baseline so they don't move the goalpost
                    return regime_reset
                elif t < self.regime_low_ratio * pred:
                    self._fast_streak += 1
                    self._slow_streak = 0
                    self._recent_pending.append((u, t))
                    if self._fast_streak >= self.regime_streak_threshold:
                        self._transition_regime()
                        return True
                    return regime_reset
                else:
                    self._slow_streak = 0
                    self._fast_streak = 0
                    self._recent_pending.clear()

        if obs.is_short:
            self._short_samples.append((u, t))
        else:
            self._samples.append((u, t))
        self._model_cache = None
        self._clean_count += 1
        self._steady_elapsed_sec += t
        return regime_reset

    def record_chapter_encode(self, encode_sec: float, audio_sec: float) -> None:
        """Track MP3/FLAC encoding cost per second of chapter audio."""
        if encode_sec <= 0.0 or audio_sec < 1.0:
            return
        ratio = encode_sec / audio_sec
        if ratio > 2.0:
            return
        if self._aux_sec_per_audio_sec <= 0.0:
            self._aux_sec_per_audio_sec = ratio
        else:
            self._aux_sec_per_audio_sec = 0.75 * self._aux_sec_per_audio_sec + 0.25 * ratio

    def record_chapter_title(self, title_sec: float) -> None:
        """Track fixed per-chapter title translation cost."""
        if title_sec <= 0.0 or title_sec > 30.0:
            return
        if self._aux_fixed_per_chapter_sec <= 0.0:
            self._aux_fixed_per_chapter_sec = title_sec
        else:
            self._aux_fixed_per_chapter_sec = (
                0.75 * self._aux_fixed_per_chapter_sec + 0.25 * title_sec
            )

    def estimate_audio_sec_for_units(self, total_units: float) -> float:
        """Estimate expected output audio duration from observed units/audio ratio."""
        if self._total_units_for_audio <= 0.0 or self._total_audio_sec <= 0.0:
            return 0.0
        return max(0.0, total_units * (self._total_audio_sec / self._total_units_for_audio))

    def estimate_remaining_seconds(
        self,
        *,
        remaining_normal_units: float,
        remaining_normal_count: int,
        remaining_short_units: float = 0.0,
        remaining_short_count: int = 0,
        remaining_chapters: int = 0,
        expected_remaining_audio_sec: float = 0.0,
        include_retries: bool = True,
    ) -> int:
        """Return smoothed remaining seconds, or -1 if not yet calibrated."""
        total_items = max(0, int(remaining_normal_count)) + max(
            0, int(remaining_short_count)
        )
        total_units = max(0.0, float(remaining_normal_units)) + max(
            0.0, float(remaining_short_units)
        )
        if total_items == 0 and total_units <= 0.0:
            self._smoothed_eta = 0.0
            return 0

        if not self.is_ready():
            return -1

        a, b, r = self._fit_model()
        if a == 0.0 and b == 0.0 and r == 0.0:
            return -1

        # Normal items: a * count + b * units
        normal_base = (
            max(0, int(remaining_normal_count)) * a
            + max(0.0, float(remaining_normal_units)) * b
        )
        # Short items: scale slope term by short_mult without double-scaling fixed intercept
        short_cnt = max(0, int(remaining_short_count))
        short_slope_term = max(0.0, float(remaining_short_units)) * b
        if self._samples:
            short_slope_term *= self._short_mult
        short_base = short_cnt * a + short_slope_term

        raw = normal_base + short_base
        if include_retries:
            raw += normal_base * (self._retry_prob_normal * self._retry_extra_mult)
            raw += short_base * (self._retry_prob_short * self._retry_extra_mult)

        if self._aux_fixed_per_chapter_sec > 0.0 and remaining_chapters > 0:
            raw += remaining_chapters * self._aux_fixed_per_chapter_sec
        if self._aux_sec_per_audio_sec > 0.0:
            aud_sec = (
                expected_remaining_audio_sec
                if expected_remaining_audio_sec > 0.0
                else self.estimate_audio_sec_for_units(total_units)
            )
            raw += aud_sec * self._aux_sec_per_audio_sec

        raw = max(0.0, raw)
        if self._smoothed_eta is None or self._snap_next or self._smoothed_eta <= 0.0:
            self._smoothed_eta = raw
            self._snap_next = False
        else:
            prev = self._smoothed_eta
            candidate = self.smoothing_alpha * raw + (1.0 - self.smoothing_alpha) * prev
            # Allow responsive countdown near the end while damping multi-hour jitter
            if prev > 120.0:
                max_delta = prev * self.max_step_ratio
                candidate = max(prev - max_delta, min(prev + max_delta, candidate))
            self._smoothed_eta = max(0.0, candidate)

        return int(round(self._smoothed_eta))

    def export_profile(self) -> CalibrationProfile | None:
        """Export current calibration for persistence if enough clean data exists."""
        if self._clean_count < self.min_samples:
            return None
        a, b, r = self._fit_model()
        if r <= 0.0 and b <= 0.0:
            return None
        return CalibrationProfile(
            intercept_sec=a,
            slope_sec_per_unit=b,
            rate_sec_per_unit=r,
            retry_prob_short=self._retry_prob_short,
            retry_prob_normal=self._retry_prob_normal,
            retry_extra_mult=self._retry_extra_mult,
            short_mult=self._short_mult,
            aux_sec_per_audio_sec=self._aux_sec_per_audio_sec,
            aux_fixed_per_chapter_sec=self._aux_fixed_per_chapter_sec,
            sample_count=min(
                500, self._clean_count + (self._prior.sample_count if self._prior else 0)
            ),
            updated_at=_utc_iso(),
        )
