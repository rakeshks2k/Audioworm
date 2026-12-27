"""Background multiprocessing book translator with pause, cancel, and resume."""

from __future__ import annotations

import multiprocessing
import queue as queue_mod
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.chapters import count_words
from app.core.eta_estimator import (
    CalibrationProfile,
    EtaEstimator,
    UnitObservation,
    calibration_lookup_keys,
    round_eta_seconds,
)
from app.core.languages import normalize_language
from app.core.paths import default_models_dir
from app.core.security import ChecksumError, install_no_network_guard
from app.core.storage import BookStorage
from app.core.translator import (
    TRANSLATION_ENGINE_VERSION,
    NllbTranslator,
    TranslationBatchMetrics,
    TranslationModelMissingError,
    beam_size_for_quality,
    get_verified_nllb_fingerprint,
)


@dataclass(frozen=True)
class TranslationEvent:
    """Progress or status message emitted by the background NLLB translation worker."""

    kind: str  # loading_model, chapter_started, progress, chapter_done, translation_done, cancelled, error
    book_id: str
    translation_id: int
    target_language: str
    chapter_idx: int = 0
    chapter_pct: int = 0
    total_chapters: int = 0
    done_chapters: int = 0
    eta_seconds: int = -1
    message: str = ""


def _translation_worker(
    data_root_str: str,
    book_id: str,
    translation_id: int,
    models_dir_str: str,
    event_queue: multiprocessing.Queue[dict[str, Any]],
    pause_event: Any,
    cancel_event: Any,
    expected_fingerprint: dict[str, tuple[int, int]] | None = None,
) -> None:
    """Spawned worker process translating pending chapters sequentially."""
    install_no_network_guard()
    storage = BookStorage(Path(data_root_str), skip_maintenance=True)
    trans = storage.get_translation(translation_id)
    if trans is None:
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": "",
                "message": "Translation job not found.",
            }
        )
        return

    src_lang = normalize_language(str(trans.get("source_language") or "en_us"))
    tgt_lang = normalize_language(str(trans.get("target_language") or "en_us"))
    device_mode = str(trans.get("device_mode") or storage.get_device_mode() or "auto")
    quality_mode = (
        storage.get_translation_quality()
        if hasattr(storage, "get_translation_quality")
        else str(storage.get_setting("translation_quality", "balanced") or "balanced")
    )
    beam_size = beam_size_for_quality(quality_mode)
    total_chapters = int(trans.get("total_chapters") or 0)

    event_queue.put(
        {
            "kind": "loading_model",
            "book_id": book_id,
            "translation_id": translation_id,
            "target_language": tgt_lang,
            "total_chapters": total_chapters,
            "done_chapters": 0,
            "message": "Loading offline translation model...",
        }
    )

    try:
        translator = NllbTranslator(
            models_dir=Path(models_dir_str),
            device_mode=device_mode,
            target_language=tgt_lang,
            expected_fingerprint=expected_fingerprint,
        )
    except TranslationModelMissingError:
        storage.mark_translation_after_cancel(translation_id)
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": tgt_lang,
                "message": "Offline translation isn't installed. Reinstall Audioworm to enable it.",
            }
        )
        return
    except ChecksumError:
        storage.mark_translation_after_cancel(translation_id)
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": tgt_lang,
                "message": "Translation model is damaged. Reinstall Audioworm to fix it.",
            }
        )
        return
    except Exception:
        storage.logger.exception("Translation engine initialization failed")
        storage.mark_translation_after_cancel(translation_id)
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": tgt_lang,
                "message": "Could not start the offline translation engine.",
            }
        )
        return

    try:
        storage.logger.info(
            "Translation engine ready (device=%s, quality=%s, beam=%d, reason=%s)",
            translator.resolved_device,
            quality_mode,
            beam_size,
            getattr(translator, "device_reason", "ready"),
        )
        if cancel_event.is_set():
            storage.mark_translation_after_cancel(translation_id)
            event_queue.put(
                {
                    "kind": "cancelled",
                    "book_id": book_id,
                    "translation_id": translation_id,
                    "target_language": tgt_lang,
                }
            )
            return
        storage.set_translation_text_status(translation_id, "translating")
        pending = storage.get_pending_translation_text_chapters(translation_id)
        if not pending:
            storage.set_translation_text_status(translation_id, "ready")
            event_queue.put(
                {
                    "kind": "translation_done",
                    "book_id": book_id,
                    "translation_id": translation_id,
                    "target_language": tgt_lang,
                    "total_chapters": total_chapters,
                    "done_chapters": total_chapters,
                }
            )
            return

        done_count = total_chapters - len(pending)
        cal_store = storage.get_eta_calibration_store()

        def _load_trans_prior(dev: str) -> CalibrationProfile | None:
            keys = calibration_lookup_keys("translate", dev, src_lang, tgt_lang)
            for key in keys:
                raw_prof = cal_store.get(key)
                if not isinstance(raw_prof, dict):
                    continue
                if int(raw_prof.get("engine_ver", 1)) < TRANSLATION_ENGINE_VERSION:
                    continue
                prof = CalibrationProfile.from_dict(raw_prof)
                if prof is not None:
                    return prof
            return None

        def _save_trans_calibration(est: EtaEstimator) -> None:
            prof = est.export_profile()
            if prof is None:
                return
            payload = prof.to_dict()
            payload["engine_ver"] = TRANSLATION_ENGINE_VERSION
            keys = calibration_lookup_keys("translate", est.backend, src_lang, tgt_lang)
            if not keys:
                return
            batch: dict[str, dict[str, Any]] = {keys[0]: payload}
            cal_store[keys[0]] = payload
            # Update device-wide fallback if unset or outdated so new language pairs start warm
            existing_fallback = cal_store.get(keys[-1]) if len(keys) >= 2 else None
            if len(keys) >= 2 and (
                not isinstance(existing_fallback, dict)
                or int(existing_fallback.get("engine_ver", 1)) < TRANSLATION_ENGINE_VERSION
            ):
                batch[keys[-1]] = payload
                cal_store[keys[-1]] = payload
            if hasattr(storage, "save_eta_calibration_batch"):
                storage.save_eta_calibration_batch(batch)
            else:
                for k, v in batch.items():
                    storage.save_eta_calibration(k, v)

        # Lazy per-chapter tokenization: avoid blocking Chapter 1 on full-book SP encode.
        # Use a fast char-based work proxy for unvisited chapters and replace each chapter's
        # estimate with exact token-batch units right as that chapter starts.
        has_prepare = callable(getattr(translator, "prepare_chapter", None))
        if has_prepare:
            # Script-aware chars-per-token proxy for unvisited chapters (non-Latin ~2.2, Latin ~3.8)
            cpt = (
                3.8
                if src_lang
                in (
                    "en_us",
                    "en_gb",
                    "es",
                    "fr_fr",
                    "de",
                    "it",
                    "pt_br",
                    "nl",
                    "pl",
                    "ro",
                    "sv",
                    "da",
                    "no",
                    "fi",
                    "cs",
                    "sk",
                    "hu",
                    "tr",
                    "id",
                    "tl",
                )
                else 2.2
            )
            chapter_plans: list[list[float]] = [
                [max(1.0, float(len(str(ch.get("source_text") or "")) / cpt))]
                for ch in pending
            ]
        else:
            chapter_plans = [
                translator.estimate_batch_work_plan(
                    str(ch.get("source_text") or ""), src_lang
                )
                for ch in pending
            ]
        remaining_batches_total = sum(len(plan) for plan in chapter_plans)
        remaining_units_total = sum(sum(plan) for plan in chapter_plans)
        batches_done_overall = 0
        units_done_overall = 0.0

        estimator = EtaEstimator(
            backend=translator.resolved_device,
            prior=_load_trans_prior(translator.resolved_device),
            warmup_skip=1,
            min_samples=2,
            min_steady_sec=8.0,
            on_backend_change=_load_trans_prior,
        )

        # Batch-translate all pending chapter titles in one deduplicated pass when possible
        pre_titles: list[str] | None = None
        if (
            len(pending) > 1
            and callable(getattr(translator, "translate_titles", None))
            and not cancel_event.is_set()
        ):
            while pause_event.is_set() and not cancel_event.is_set():
                cancel_event.wait(0.1)
            if cancel_event.is_set():
                storage.mark_translation_after_cancel(translation_id)
                event_queue.put(
                    {
                        "kind": "cancelled",
                        "book_id": book_id,
                        "translation_id": translation_id,
                        "target_language": tgt_lang,
                    }
                )
                return
            event_queue.put(
                {
                    "kind": "loading_model",
                    "book_id": book_id,
                    "translation_id": translation_id,
                    "target_language": tgt_lang,
                    "total_chapters": total_chapters,
                    "done_chapters": done_count,
                    "message": "Preparing chapter titles...",
                }
            )
            pre_titles = translator.translate_titles(
                [str(ch.get("source_title") or "") for ch in pending],
                src_lang,
                tgt_lang,
                beam_size=beam_size,
            )

        for pos, ch in enumerate(pending):
            if cancel_event.is_set():
                _save_trans_calibration(estimator)
                storage.mark_translation_after_cancel(translation_id)
                event_queue.put(
                    {
                        "kind": "cancelled",
                        "book_id": book_id,
                        "translation_id": translation_id,
                        "target_language": tgt_lang,
                    }
                )
                return

            ct_id = int(ch["id"])
            ch_idx = int(ch["idx"])
            src_title = str(ch.get("source_title") or "")
            src_text = str(ch.get("source_text") or "")
            ch_plan = chapter_plans[pos]
            rem_chapters_here = 0 if pre_titles is not None else (len(pending) - pos)
            rem_units_now = max(0.0, remaining_units_total - units_done_overall)
            rem_batches_now = max(0, remaining_batches_total - batches_done_overall)
            cur_eta = round_eta_seconds(
                estimator.estimate_remaining_seconds(
                    remaining_normal_units=rem_units_now,
                    remaining_normal_count=rem_batches_now,
                    remaining_chapters=rem_chapters_here,
                    include_retries=False,
                )
            )

            while pause_event.is_set():
                if cancel_event.is_set():
                    _save_trans_calibration(estimator)
                    storage.mark_translation_after_cancel(translation_id)
                    event_queue.put(
                        {
                            "kind": "cancelled",
                            "book_id": book_id,
                            "translation_id": translation_id,
                            "target_language": tgt_lang,
                        }
                    )
                    return
                cancel_event.wait(0.1)

            storage.set_chapter_translation_text_status(ct_id, "translating")
            event_queue.put(
                {
                    "kind": "chapter_started",
                    "book_id": book_id,
                    "translation_id": translation_id,
                    "target_language": tgt_lang,
                    "chapter_idx": ch_idx,
                    "chapter_pct": 0,
                    "total_chapters": total_chapters,
                    "done_chapters": done_count,
                    "eta_seconds": cur_eta,
                }
            )

            # Time title translation separately so batch-of-1 overhead never skews body rate
            if pre_titles is not None and pos < len(pre_titles):
                translated_title = pre_titles[pos]
            else:
                t_title0 = time.perf_counter()
                if has_prepare:
                    translated_title = translator.translate_title(
                        src_title, src_lang, tgt_lang, beam_size=beam_size
                    )
                else:
                    translated_title = translator.translate_title(
                        src_title, src_lang, tgt_lang
                    )
                estimator.record_chapter_title(max(0.0, time.perf_counter() - t_title0))

            prepared_chapter = None
            if has_prepare:
                prepared_chapter = translator.prepare_chapter(src_text, src_lang)
                exact_plan = prepared_chapter.work_plan
                old_plan = chapter_plans[pos]
                remaining_batches_total += len(exact_plan) - len(old_plan)
                remaining_units_total += sum(exact_plan) - sum(old_plan)
                chapter_plans[pos] = exact_plan
                ch_plan = exact_plan

            ch_batches_done = 0
            ch_units_total = max(1.0, sum(ch_plan))
            ch_units_done = 0.0
            last_emit_pct = -1
            last_emit_ts = 0.0

            def _on_batch(
                metrics: TranslationBatchMetrics,
                *,
                _idx: int = ch_idx,
                _done_cnt: int = done_count,
                _rem_ch: int = (
                    0 if pre_titles is not None else max(0, len(pending) - pos - 1)
                ),
            ) -> None:
                nonlocal batches_done_overall, units_done_overall, ch_batches_done, ch_units_done
                nonlocal last_emit_pct, last_emit_ts
                # Record clean batch timing BEFORE checking pause so pauses never poison ETA
                estimator.record(
                    UnitObservation(
                        work_units=metrics.work_units,
                        elapsed_sec=metrics.elapsed_sec,
                        backend=metrics.resolved_device,
                    )
                )
                step_u = max(0.0, float(metrics.work_units))
                ch_batches_done += 1
                batches_done_overall += 1
                ch_units_done += step_u
                units_done_overall += step_u

                while pause_event.is_set() and not cancel_event.is_set():
                    cancel_event.wait(0.1)
                if cancel_event.is_set():
                    return

                pct = min(99, int((ch_units_done / ch_units_total) * 100))
                now_mono = time.monotonic()
                if pct == last_emit_pct or (now_mono - last_emit_ts < 0.2 and pct < 99):
                    return
                last_emit_pct = pct
                last_emit_ts = now_mono
                rem_u = max(0.0, remaining_units_total - units_done_overall)
                rem_b = max(0, remaining_batches_total - batches_done_overall)
                eta = round_eta_seconds(
                    estimator.estimate_remaining_seconds(
                        remaining_normal_units=rem_u,
                        remaining_normal_count=rem_b,
                        remaining_chapters=_rem_ch,
                        include_retries=False,
                    )
                )
                event_queue.put(
                    {
                        "kind": "progress",
                        "book_id": book_id,
                        "translation_id": translation_id,
                        "target_language": tgt_lang,
                        "chapter_idx": _idx,
                        "chapter_pct": pct,
                        "total_chapters": total_chapters,
                        "done_chapters": _done_cnt,
                        "eta_seconds": eta,
                    }
                )

            if prepared_chapter is not None:
                translated_text = translator.translate_text(
                    src_text,
                    src_lang,
                    tgt_lang,
                    beam_size=beam_size,
                    batch_cb=_on_batch,
                    should_cancel=cancel_event.is_set,
                    _prepared=prepared_chapter,
                )
            else:
                translated_text = translator.translate_text(
                    src_text,
                    src_lang,
                    tgt_lang,
                    batch_cb=_on_batch,
                    should_cancel=cancel_event.is_set,
                )
            if cancel_event.is_set():
                _save_trans_calibration(estimator)
                storage.set_chapter_translation_text_status(ct_id, "waiting")
                storage.mark_translation_after_cancel(translation_id)
                event_queue.put(
                    {
                        "kind": "cancelled",
                        "book_id": book_id,
                        "translation_id": translation_id,
                        "target_language": tgt_lang,
                    }
                )
                return

            # Reconcile any uncounted units in this chapter (e.g. empty/same-lang edge case)
            if ch_batches_done < len(ch_plan):
                batches_done_overall += len(ch_plan) - ch_batches_done
            ch_rem_u = max(0.0, ch_units_total - ch_units_done)
            if ch_rem_u > 0.0:
                units_done_overall += ch_rem_u

            wc = count_words(translated_text)
            all_done = storage.save_chapter_translation_text(
                translation_id, ct_id, translated_title, translated_text, wc
            )
            done_count += 1
            cal_saved_for_all_done = False
            if all_done or done_count % 5 == 0:
                _save_trans_calibration(estimator)
                cal_saved_for_all_done = all_done
            done_eta = (
                0
                if all_done
                else round_eta_seconds(
                    estimator.estimate_remaining_seconds(
                        remaining_normal_units=max(
                            0.0, remaining_units_total - units_done_overall
                        ),
                        remaining_normal_count=max(
                            0, remaining_batches_total - batches_done_overall
                        ),
                        remaining_chapters=(
                            0 if pre_titles is not None else max(0, len(pending) - pos - 1)
                        ),
                        include_retries=False,
                    )
                )
            )
            storage.logger.info(
                "Translation ch %d ready for %s (device=%s, eta_sec=%d)",
                ch_idx,
                book_id,
                estimator.backend,
                done_eta,
            )
            event_queue.put(
                {
                    "kind": "chapter_done",
                    "book_id": book_id,
                    "translation_id": translation_id,
                    "target_language": tgt_lang,
                    "chapter_idx": ch_idx,
                    "chapter_pct": 100,
                    "total_chapters": total_chapters,
                    "done_chapters": done_count,
                    "eta_seconds": done_eta,
                }
            )
            if all_done:
                break

        if not locals().get("cal_saved_for_all_done", False):
            _save_trans_calibration(estimator)
        event_queue.put(
            {
                "kind": "translation_done",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": tgt_lang,
                "total_chapters": total_chapters,
                "done_chapters": done_count,
            }
        )
    except Exception:
        storage.logger.exception("Translation failed for translation_id=%s", translation_id)
        storage.mark_translation_after_cancel(translation_id)
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "target_language": tgt_lang,
                "message": "Couldn't finish translating this book. Please try again.",
            }
        )
    finally:
        translator.close()
        storage.close()


class TranslationJob:
    """Handle to a background multiprocessing book translation job."""

    def __init__(
        self,
        storage: BookStorage,
        book_id: str,
        translation_id: int,
        models_dir: Path | None = None,
    ) -> None:
        self.storage = storage
        self.book_id = book_id
        self.translation_id = int(translation_id)
        self.models_dir = models_dir
        self._ctx = multiprocessing.get_context("spawn")
        self._queue: multiprocessing.Queue[dict[str, Any]] = self._ctx.Queue()
        self._pause_event = self._ctx.Event()
        self._cancel_event = self._ctx.Event()
        self._proc: multiprocessing.Process | None = None

    def start(self) -> None:
        if self._proc is not None and self._proc.is_alive():
            return
        mdir = (self.models_dir or default_models_dir()).resolve()
        self._cancel_event.clear()
        self._pause_event.clear()
        self._proc = self._ctx.Process(
            target=_translation_worker,
            args=(
                str(self.storage.root_dir),
                self.book_id,
                self.translation_id,
                str(mdir),
                self._queue,
                self._pause_event,
                self._cancel_event,
                get_verified_nllb_fingerprint(mdir),
            ),
            daemon=True,
        )
        self._proc.start()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def pause(self) -> None:
        self._pause_event.set()

    def resume(self) -> None:
        self._pause_event.clear()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._pause_event.clear()

    def terminate_if_alive(self) -> bool:
        """Force-stop a worker stuck inside a native C++ call; returns True if terminated."""
        proc = self._proc
        if proc is None or not proc.is_alive():
            return False
        proc.terminate()
        proc.join(timeout=0.5)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=0.5)
        return True

    def kill_for_test(self) -> None:
        """Force-kill the worker process (used by crash-resume tests)."""
        if self._proc is not None and self._proc.is_alive():
            self._proc.kill()
            self._proc.join(timeout=5)

    def stop_for_exit(self) -> None:
        """Stop worker process on app close while leaving DB state resumable."""
        proc = self._proc
        if proc is not None and proc.is_alive():
            self._cancel_event.set()
            self._pause_event.clear()
            proc.join(timeout=1.0)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=1.5)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)
        self.close()

    def close(self) -> None:
        """Release IPC queue and process handles cleanly."""
        proc = self._proc
        if proc is not None and not proc.is_alive():
            try:
                proc.close()
            except ValueError, OSError:
                pass
            self._proc = None
        q = self._queue
        if q is not None:
            try:
                q.cancel_join_thread()
                q.close()
            except ValueError, OSError:
                pass
            self._queue = None  # type: ignore[assignment]

    def join(self, timeout: float | None = None) -> None:
        if self._proc is not None:
            self._proc.join(timeout=timeout)

    def poll_events(self) -> list[TranslationEvent]:
        events: list[TranslationEvent] = []
        while True:
            try:
                raw = self._queue.get_nowait()
            except queue_mod.Empty:
                break
            events.append(
                TranslationEvent(
                    kind=str(raw.get("kind", "")),
                    book_id=str(raw.get("book_id", self.book_id)),
                    translation_id=int(raw.get("translation_id", self.translation_id)),
                    target_language=str(raw.get("target_language", "")),
                    chapter_idx=int(raw.get("chapter_idx", 0)),
                    chapter_pct=int(raw.get("chapter_pct", 0)),
                    total_chapters=int(raw.get("total_chapters", 0)),
                    done_chapters=int(raw.get("done_chapters", 0)),
                    eta_seconds=int(raw.get("eta_seconds", -1)),
                    message=str(raw.get("message", "")),
                )
            )
        return events
