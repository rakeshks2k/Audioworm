"""Background multiprocessing audiobook generator with pause, cancel, and resume."""

from __future__ import annotations

import multiprocessing
import queue as queue_mod
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.audio_store import StreamingChapterAudioWriter, preferred_audio_ext
from app.core.casting import character_seed, segment_chapter_with_cast
from app.core.eta_estimator import (
    CalibrationProfile,
    EtaEstimator,
    UnitObservation,
    calibration_lookup_keys,
    script_group_for_language,
    select_calibration_profile,
    speed_bucket,
    tts_work_units,
)
from app.core.languages import normalize_language
from app.core.pronunciation import (
    apply_compiled_pronunciation_rules,
    compile_pronunciation_rules,
    normalize_text_for_tts,
)
from app.core.security import ChecksumError, install_no_network_guard
from app.core.storage import BookStorage
from app.core.tts_engine import (
    DEFAULT_MODEL_NAME,
    ENGINE_ZONOS3,
    SAMPLE_RATE,
    create_tts_engine,
    default_voice_for_engine,
    get_verified_model_fingerprint,
)


@dataclass(frozen=True)
class GenerationEvent:
    """Progress or status message emitted by the background TTS worker."""

    kind: (
        str  # chapter_started, progress, chapter_done, book_done, paused, cancelled, error
    )
    book_id: str
    chapter_idx: int = 0
    chapter_pct: int = 0
    total_chapters: int = 0
    ready_chapters: int = 0
    eta_seconds: int = -1
    message: str = ""
    translation_id: int | None = None
    target_language: str = ""


def _generation_worker(
    data_root_str: str,
    book_id: str,
    models_dir_str: str,
    model_name: str,
    event_queue: Any,
    pause_event: Any,
    cancel_event: Any,
    translation_id: int | None = None,
    expected_fingerprint: dict[str, tuple[int, int]] | None = None,
    engine_override: Any | None = None,
) -> None:
    """Spawned worker process synthesizing pending chapters sequentially."""
    install_no_network_guard()
    storage = BookStorage(Path(data_root_str), skip_maintenance=True)
    book = storage.get_book(book_id)
    if book is None:
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "message": "Book not found.",
            }
        )
        return

    trans = storage.get_translation(translation_id) if translation_id is not None else None
    if translation_id is not None and trans is None:
        storage.close()
        event_queue.put(
            {
                "kind": "error",
                "book_id": book_id,
                "translation_id": translation_id,
                "message": "Translation not found.",
            }
        )
        return

    cfg = trans if trans is not None else book
    voice = str(cfg.get("voice") or default_voice_for_engine(ENGINE_ZONOS3))
    engine_id = ENGINE_ZONOS3
    device_mode = str(cfg.get("device_mode") or storage.get_device_mode() or "auto")
    language = normalize_language(
        str(
            trans["target_language"]
            if trans is not None
            else (book.get("language") or storage.get_default_language())
        )
    )
    accent = str(cfg.get("accent") or "auto")
    raw_acc_s = cfg.get("accent_strength")
    accent_strength = 1.0 if raw_acc_s is None else float(raw_acc_s)
    emotion = str(cfg.get("emotion") or "neutral")
    raw_emo_s = cfg.get("emotion_strength")
    emotion_strength = 1.0 if raw_emo_s is None else float(raw_emo_s)
    pitch = float(cfg.get("pitch") or 0.0)
    expressiveness = float(cfg.get("expressiveness") or 0.0)
    pronunciation_rules = storage.get_effective_pronunciation_rules(book_id)
    compiled_rules = compile_pronunciation_rules(pronunciation_rules)

    speed = float(cfg.get("speed") or 1.0)
    total_chapters = int(cfg.get("total_chapters") or 0)
    smart_voice = bool(book.get("smart_voice")) if trans is None else False
    cast_rows = storage.get_book_cast(book_id) if smart_voice else []
    cast_map = {str(r["character_name"]): str(r["voice"]) for r in cast_rows}
    cast_profiles = {str(r["character_name"]).lower(): r for r in cast_rows}
    ev_ctx = {
        "book_id": book_id,
        "translation_id": translation_id,
        "target_language": language if trans is not None else "",
    }

    try:
        if engine_override is not None:
            engine = engine_override
        else:
            engine = create_tts_engine(
                engine_id=engine_id,
                models_dir=Path(models_dir_str),
                model_name=model_name,
                device_mode=device_mode,
                expected_fingerprint=expected_fingerprint,
            )
    except ChecksumError:
        storage.logger.error("Model checksum check failed before generation")
        storage.close()
        event_queue.put(
            {
                **ev_ctx,
                "kind": "error",
                "message": "Model verification failed. Reinstall Audioworm.",
            }
        )
        return
    except Exception:
        storage.logger.exception("TTS engine initialization failed")
        storage.close()
        event_queue.put(
            {
                **ev_ctx,
                "kind": "error",
                "message": "Could not start the voice engine.",
            }
        )
        return

    sample_rate = int(getattr(engine, "sample_rate", SAMPLE_RATE))

    def _set_ch_status(ch_row_id: int, status: str) -> None:
        if translation_id is not None:
            storage.set_chapter_translation_audio_status(ch_row_id, status)
        else:
            storage.set_chapter_status(ch_row_id, status)

    def _mark_cancelled() -> None:
        if translation_id is not None:
            storage.mark_translation_after_cancel(translation_id)
        else:
            storage.mark_book_after_cancel(book_id)

    try:
        pending = (
            storage.get_pending_translation_audio_chapters(translation_id)
            if translation_id is not None
            else storage.get_pending_chapters(book_id)
        )
        if not pending:
            if translation_id is None:
                storage.update_book_meta(book_id, status="ready")
            event_queue.put(
                {
                    **ev_ctx,
                    "kind": "book_done",
                    "total_chapters": total_chapters,
                    "ready_chapters": total_chapters,
                }
            )
            return

        ready_count = total_chapters - len(pending)
        ext = preferred_audio_ext()
        script_group = script_group_for_language(language)
        sp_bucket = speed_bucket(speed)
        init_backend = str(getattr(engine, "resolved_backend", "") or "unknown")
        cal_store = storage.get_eta_calibration_store()

        def _load_tts_prior(backend_name: str) -> CalibrationProfile | None:
            keys = calibration_lookup_keys("tts", backend_name, script_group, sp_bucket)
            return select_calibration_profile(cal_store, keys)

        def _save_tts_calibration(est: EtaEstimator) -> None:
            prof = est.export_profile()
            if prof is None:
                return
            payload = prof.to_dict()
            keys = calibration_lookup_keys("tts", est.backend, script_group, sp_bucket)
            if not keys:
                return
            batch: dict[str, dict[str, Any]] = {keys[0]: payload}
            cal_store[keys[0]] = payload
            # Populate backend-wide wildcard if unset so future books start calibrated
            if len(keys) >= 2 and keys[-1] not in cal_store:
                batch[keys[-1]] = payload
                cal_store[keys[-1]] = payload
            storage.save_eta_calibration_batch(batch)

        # Lazy per-chapter segmentation + 1-chapter lookahead prefetch so Chapter 1 starts
        # synthesizing immediately without blocking on full-book segmentation/normalization.
        def _prepare_chapter(
            ch_text: str,
        ) -> tuple[
            list[tuple[Any, str, str | None, str, float, bool]], float, int, float, int
        ]:
            raw_segs = segment_chapter_with_cast(
                ch_text,
                narrator_voice=voice,
                cast_map=cast_map,
                smart_voice=smart_voice,
                language=language,
            )
            planned: list[tuple[Any, str, str | None, str, float, bool]] = []
            n_units = 0.0
            n_cnt = 0
            s_units = 0.0
            s_cnt = 0
            for seg, seg_voice, spk_key in raw_segs:
                spoken = normalize_text_for_tts(
                    apply_compiled_pronunciation_rules(seg.text, compiled_rules)
                )
                if not spoken or not any(c.isalnum() for c in spoken):
                    planned.append((seg, seg_voice, spk_key, "", 0.0, False))
                    continue
                units, is_short = tts_work_units(spoken, speed=speed)
                planned.append((seg, seg_voice, spk_key, spoken, units, is_short))
                if is_short:
                    s_units += units
                    s_cnt += 1
                else:
                    n_units += units
                    n_cnt += 1
            return planned, n_units, n_cnt, s_units, s_cnt

        # Fast script-aware proxy for unvisited chapters; replaced with exact counts on start.
        slow_factor = max(1.0, 1.0 / max(0.25, speed))
        proxy_per_ch: list[tuple[float, int]] = []
        for ch in pending:
            raw_txt = str(ch["text"] or "")
            raw_len = len(raw_txt)
            if raw_len > 0:
                eff_len = max(raw_len, int(round(len(raw_txt.encode("utf-8")) * 0.75)))
                p_units = float(eff_len) * slow_factor
                p_cnt = max(1, int(round(raw_len / 140.0)))
            else:
                p_units = 0.0
                p_cnt = 0
            proxy_per_ch.append((p_units, p_cnt))
        rem_normal_units = sum(u for u, _c in proxy_per_ch)
        rem_normal_count = sum(c for _u, c in proxy_per_ch)
        rem_short_units = 0.0
        rem_short_count = 0

        estimator = EtaEstimator(
            backend=init_backend,
            prior=_load_tts_prior(init_backend),
            warmup_skip=2,
            min_samples=3,
            min_steady_sec=10.0,
            on_backend_change=_load_tts_prior,
        )
        synth_wall_sec = 0.0
        synth_audio_sec = 0.0

        # Bounded background DSP+encode queue (maxsize=2) overlaps CPU leveling/fades/MP3
        # encoding of segment k with GPU synthesis of segment k+1 while keeping RAM O(1).
        def _run_encode_loop(
            writer: StreamingChapterAudioWriter,
            enc_q: queue_mod.Queue[Any],
            err_box: list[BaseException],
        ) -> None:
            while True:
                item = enc_q.get()
                if item is None:
                    return
                if err_box:
                    continue
                seg_obj, seg_samples, seg_v, seg_last = item
                try:
                    writer.add_segment(
                        seg_obj,
                        seg_samples,
                        voice=seg_v,
                        is_last=seg_last,
                    )
                except BaseException as exc:
                    err_box.append(exc)

        with ThreadPoolExecutor(max_workers=1) as prep_pool:
            next_future: Future[Any] | None = None
            for pos, ch in enumerate(pending):
                if cancel_event.is_set():
                    _save_tts_calibration(estimator)
                    _mark_cancelled()
                    event_queue.put({**ev_ctx, "kind": "cancelled"})
                    return

                ch_id = int(ch["id"])
                ch_idx = int(ch["idx"])
                if next_future is not None:
                    segmented_plan, ch_n_u, ch_n_c, ch_s_u, ch_s_c = next_future.result()
                    next_future = None
                else:
                    segmented_plan, ch_n_u, ch_n_c, ch_s_u, ch_s_c = _prepare_chapter(
                        str(ch["text"] or "")
                    )

                # Kick off lookahead prep for the next chapter while GPU synthesizes this one
                if pos + 1 < len(pending):
                    next_future = prep_pool.submit(
                        _prepare_chapter, str(pending[pos + 1]["text"] or "")
                    )

                # Replace this chapter's proxy totals with exact pre-segmented unit totals
                p_u, p_c = proxy_per_ch[pos]
                rem_normal_units = max(0.0, rem_normal_units - p_u + ch_n_u)
                rem_normal_count = max(0, rem_normal_count - p_c + ch_n_c)
                rem_short_units = max(0.0, rem_short_units + ch_s_u)
                rem_short_count = max(0, rem_short_count + ch_s_c)

                _set_ch_status(ch_id, "generating")
                start_eta = estimator.estimate_remaining_seconds(
                    remaining_normal_units=rem_normal_units,
                    remaining_normal_count=rem_normal_count,
                    remaining_short_units=rem_short_units,
                    remaining_short_count=rem_short_count,
                    remaining_chapters=len(pending) - pos,
                )
                event_queue.put(
                    {
                        **ev_ctx,
                        "kind": "chapter_started",
                        "chapter_idx": ch_idx,
                        "chapter_pct": 0,
                        "total_chapters": total_chapters,
                        "ready_chapters": ready_count,
                        "eta_seconds": start_eta,
                    }
                )

                dest = (
                    storage.translation_chapter_audio_path(
                        book_id, language, ch_idx, ext=ext
                    )
                    if translation_id is not None
                    else storage.chapter_audio_path(book_id, ch_idx, ext=ext)
                )
                writer = StreamingChapterAudioWriter(
                    dest_path=dest, sample_rate=sample_rate
                )
                enc_q: queue_mod.Queue[Any] = queue_mod.Queue(maxsize=2)
                enc_errors: list[BaseException] = []
                enc_thread = threading.Thread(
                    target=_run_encode_loop,
                    args=(writer, enc_q, enc_errors),
                    daemon=True,
                    name=f"audioworm-enc-{ch_idx}",
                )
                enc_thread.start()

                enc_thread_active = True

                def _stop_enc_thread() -> None:
                    nonlocal enc_thread_active
                    if enc_thread_active:
                        enc_thread_active = False
                        enc_q.put(None)
                        enc_thread.join()

                ch_finalized = False
                try:
                    ch_total_units = max(
                        1.0, sum(u for _s, _v, _sp, _tx, u, _sh in segmented_plan)
                    )
                    ch_done_units = 0.0
                    last_emit_pct = -1
                    last_emit_ts = 0.0

                    for i, (
                        seg,
                        seg_voice,
                        spk_key,
                        spoken_text,
                        seg_units,
                        seg_is_short,
                    ) in enumerate(segmented_plan):
                        while pause_event.is_set():
                            if cancel_event.is_set():
                                _stop_enc_thread()
                                writer.abort()
                                _save_tts_calibration(estimator)
                                _set_ch_status(ch_id, "waiting")
                                _mark_cancelled()
                                event_queue.put({**ev_ctx, "kind": "cancelled"})
                                return
                            cancel_event.wait(0.1)

                        if cancel_event.is_set():
                            _stop_enc_thread()
                            writer.abort()
                            _save_tts_calibration(estimator)
                            _set_ch_status(ch_id, "waiting")
                            _mark_cancelled()
                            event_queue.put({**ev_ctx, "kind": "cancelled"})
                            return

                        if enc_errors:
                            _stop_enc_thread()
                            writer.abort()
                            _set_ch_status(ch_id, "failed")
                            storage.logger.error(
                                "Failed writing chapter %d for %s: %s",
                                ch_idx,
                                book_id,
                                enc_errors[0],
                            )
                            event_queue.put(
                                {
                                    **ev_ctx,
                                    "kind": "error",
                                    "chapter_idx": ch_idx,
                                    "message": "Could not save chapter audio to disk.",
                                }
                            )
                            return

                        prof = cast_profiles.get(spk_key) if spk_key else None
                        seg_accent = str(prof.get("accent") or accent) if prof else accent
                        seg_emotion = (
                            str(prof.get("emotion") or emotion) if prof else emotion
                        )
                        seg_pitch = (
                            float(prof["pitch"])
                            if prof and prof.get("pitch") is not None
                            else pitch
                        )

                        t0 = time.perf_counter()
                        try:
                            samples = engine.synthesize(
                                spoken_text,
                                voice=seg_voice,
                                speed=speed,
                                language=language,
                                accent=seg_accent,
                                accent_strength=accent_strength,
                                emotion=seg_emotion,
                                emotion_strength=emotion_strength,
                                pitch=seg_pitch,
                                expressiveness=expressiveness,
                                pronunciation_rules=None,
                                seed=character_seed(seg_voice, spk_key),
                                already_normalized=True,
                                apply_fade=False,
                            )
                        except Exception:
                            if cancel_event.is_set():
                                _stop_enc_thread()
                                writer.abort()
                                _save_tts_calibration(estimator)
                                _set_ch_status(ch_id, "waiting")
                                _mark_cancelled()
                                event_queue.put({**ev_ctx, "kind": "cancelled"})
                                return
                            raise
                        dt = max(0.001, time.perf_counter() - t0)
                        aud_sec = len(samples) / sample_rate
                        synth_wall_sec += dt
                        synth_audio_sec += aud_sec

                        stats = getattr(engine, "last_synth_stats", None)
                        if seg_units > 0.0:
                            estimator.record(
                                UnitObservation(
                                    work_units=(
                                        stats.effective_units
                                        if stats and stats.effective_units > 0.0
                                        else seg_units
                                    ),
                                    elapsed_sec=stats.elapsed_sec if stats else dt,
                                    is_short=stats.is_short if stats else seg_is_short,
                                    attempts=stats.attempts if stats else 1,
                                    restarted=stats.restarted if stats else False,
                                    backend=(
                                        stats.backend
                                        if stats and stats.backend
                                        else str(
                                            getattr(engine, "resolved_backend", "")
                                            or init_backend
                                        )
                                    ),
                                    audio_sec=stats.audio_sec if stats else aud_sec,
                                )
                            )
                            if seg_is_short:
                                rem_short_units = max(0.0, rem_short_units - seg_units)
                                rem_short_count = max(0, rem_short_count - 1)
                            else:
                                rem_normal_units = max(0.0, rem_normal_units - seg_units)
                                rem_normal_count = max(0, rem_normal_count - 1)

                        enc_q.put((seg, samples, seg_voice, i == len(segmented_plan) - 1))

                        ch_done_units += seg_units
                        pct = min(99, int((ch_done_units / ch_total_units) * 100))
                        now_mono = time.monotonic()
                        if pct != last_emit_pct and (
                            now_mono - last_emit_ts >= 0.2 or pct >= 99
                        ):
                            last_emit_pct = pct
                            last_emit_ts = now_mono
                            eta = estimator.estimate_remaining_seconds(
                                remaining_normal_units=rem_normal_units,
                                remaining_normal_count=rem_normal_count,
                                remaining_short_units=rem_short_units,
                                remaining_short_count=rem_short_count,
                                remaining_chapters=max(0, len(pending) - pos - 1),
                            )
                            event_queue.put(
                                {
                                    **ev_ctx,
                                    "kind": "progress",
                                    "chapter_idx": ch_idx,
                                    "chapter_pct": pct,
                                    "total_chapters": total_chapters,
                                    "ready_chapters": ready_count,
                                    "eta_seconds": eta,
                                }
                            )

                    _stop_enc_thread()
                    if enc_errors:
                        writer.abort()
                        _set_ch_status(ch_id, "failed")
                        storage.logger.error(
                            "Failed writing chapter %d for %s: %s",
                            ch_idx,
                            book_id,
                            enc_errors[0],
                        )
                        event_queue.put(
                            {
                                **ev_ctx,
                                "kind": "error",
                                "chapter_idx": ch_idx,
                                "message": "Could not save chapter audio to disk.",
                            }
                        )
                        return

                    try:
                        final_path, duration_ms, timings = writer.finalize()
                        ch_finalized = True
                        estimator.record_chapter_encode(
                            writer.encode_sec,
                            duration_ms / 1000.0,
                        )
                        if translation_id is not None:
                            all_done = storage.save_translation_chapter_audio(
                                book_id,
                                translation_id,
                                ch_id,
                                language,
                                final_path,
                                duration_ms,
                                timings,
                            )
                        else:
                            all_done = storage.save_chapter_audio(
                                book_id, ch_id, final_path, duration_ms, timings
                            )
                    except Exception:
                        writer.abort()
                        _set_ch_status(ch_id, "failed")
                        storage.logger.exception(
                            "Failed saving chapter %d for %s", ch_idx, book_id
                        )
                        event_queue.put(
                            {
                                **ev_ctx,
                                "kind": "error",
                                "chapter_idx": ch_idx,
                                "message": "Could not save chapter audio to disk.",
                            }
                        )
                        return
                finally:
                    _stop_enc_thread()
                    if not ch_finalized:
                        writer.abort()

                ready_count += 1
                if all_done or ready_count % 3 == 0:
                    _save_tts_calibration(estimator)
                done_eta = (
                    0
                    if all_done
                    else estimator.estimate_remaining_seconds(
                        remaining_normal_units=rem_normal_units,
                        remaining_normal_count=rem_normal_count,
                        remaining_short_units=rem_short_units,
                        remaining_short_count=rem_short_count,
                        remaining_chapters=max(0, len(pending) - pos - 1),
                    )
                )
                storage.logger.info(
                    "Chapter %d ready for %s (dur_ms=%d, rtf=%.2fx, backend=%s, eta_sec=%d)",
                    ch_idx,
                    book_id,
                    duration_ms,
                    (synth_audio_sec / synth_wall_sec) if synth_wall_sec > 0 else 0.0,
                    estimator.backend,
                    done_eta,
                )
                event_queue.put(
                    {
                        **ev_ctx,
                        "kind": "chapter_done",
                        "chapter_idx": ch_idx,
                        "chapter_pct": 100,
                        "total_chapters": total_chapters,
                        "ready_chapters": ready_count,
                        "eta_seconds": done_eta,
                    }
                )
                if all_done:
                    break

        event_queue.put(
            {
                **ev_ctx,
                "kind": "book_done",
                "total_chapters": total_chapters,
                "ready_chapters": ready_count,
            }
        )
    finally:
        engine.close()
        storage.close()


class GenerationJob:
    """Handle to a background multiprocessing audiobook generation job."""

    def __init__(
        self,
        storage: BookStorage,
        book_id: str,
        models_dir: Path | None = None,
        model_name: str = DEFAULT_MODEL_NAME,
        translation_id: int | None = None,
        warm_engine: Any | None = None,
    ) -> None:
        self.storage = storage
        self.book_id = book_id
        self.models_dir = models_dir
        self.model_name = model_name
        self.translation_id = translation_id
        self._warm_engine = warm_engine
        self._thread_mode = warm_engine is not None
        if self._thread_mode:
            self._ctx: Any = None
            self._queue: Any = queue_mod.Queue()
            self._pause_event: Any = threading.Event()
            self._cancel_event: Any = threading.Event()
        else:
            self._ctx = multiprocessing.get_context("spawn")
            self._queue = self._ctx.Queue()
            self._pause_event = self._ctx.Event()
            self._cancel_event = self._ctx.Event()
        self._proc: multiprocessing.Process | None = None
        self._thread: threading.Thread | None = None
        self._active_engine: Any | None = None

    def start(self) -> None:
        if self.is_running():
            return
        from app.core.tts_engine import default_models_dir

        mdir = (self.models_dir or default_models_dir()).resolve()
        if self._thread_mode:
            engine = self._warm_engine
            clear_abort = getattr(engine, "clear_abort", None)
            if callable(clear_abort):
                clear_abort()
            self._active_engine = engine
            self._warm_engine = None
            self._thread = threading.Thread(
                target=_generation_worker,
                args=(
                    str(self.storage.root_dir),
                    self.book_id,
                    str(mdir),
                    self.model_name,
                    self._queue,
                    self._pause_event,
                    self._cancel_event,
                    self.translation_id,
                    get_verified_model_fingerprint(models_dir=mdir),
                    engine,
                ),
                daemon=True,
                name=f"audioworm-gen-{self.book_id[:8]}",
            )
            self._thread.start()
            return

        self._proc = self._ctx.Process(
            target=_generation_worker,
            args=(
                str(self.storage.root_dir),
                self.book_id,
                str(mdir),
                self.model_name,
                self._queue,
                self._pause_event,
                self._cancel_event,
                self.translation_id,
                get_verified_model_fingerprint(models_dir=mdir),
            ),
            daemon=True,
        )
        self._proc.start()

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    def is_running(self) -> bool:
        if self._thread is not None:
            return self._thread.is_alive()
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
        # Interrupt in-flight zonos3-worker.exe synthesis immediately without restart
        if self._thread_mode and self._active_engine is not None:
            abort = getattr(self._active_engine, "abort_for_cancel", None)
            if not callable(abort):
                abort = getattr(self._active_engine, "_terminate_proc", None)
            if callable(abort):
                try:
                    abort()
                except Exception:
                    pass

    def terminate_if_alive(self) -> bool:
        """Force-stop a worker stuck inside synthesis/loading; returns True if terminated."""
        if self._thread_mode:
            if self._active_engine is not None:
                abort = getattr(self._active_engine, "abort_for_cancel", None)
                if not callable(abort):
                    abort = getattr(self._active_engine, "_terminate_proc", None)
                if callable(abort):
                    try:
                        abort()
                    except Exception:
                        pass
            return self._thread is not None and self._thread.is_alive()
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
        """Stop worker process/thread on app close while leaving DB state resumable."""
        if self._thread is not None and self._thread.is_alive():
            self._cancel_event.set()
            self._pause_event.clear()
            self._thread.join(timeout=0.5)
            if self._thread.is_alive() and self._active_engine is not None:
                abort = getattr(self._active_engine, "abort_for_cancel", None)
                if not callable(abort):
                    abort = getattr(self._active_engine, "_terminate_proc", None)
                if callable(abort):
                    try:
                        abort()
                    except Exception:
                        pass
                self._thread.join(timeout=1.5)
            return
        if self._proc is not None and self._proc.is_alive():
            self._cancel_event.set()
            self._pause_event.clear()
            self._proc.join(timeout=1.0)
            if self._proc.is_alive():
                self._proc.terminate()
                self._proc.join(timeout=1.5)
            if self._proc.is_alive():
                self._proc.kill()
                self._proc.join(timeout=1.0)
        self.close()

    def close(self) -> None:
        """Release IPC queue and process handles cleanly."""
        if self._proc is not None and not self._proc.is_alive():
            try:
                self._proc.close()
            except ValueError, OSError:
                pass
            self._proc = None
        if not self._thread_mode and self._queue is not None:
            try:
                self._queue.cancel_join_thread()
                self._queue.close()
            except ValueError, OSError:
                pass
            self._queue = None

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            return
        if self._proc is not None:
            self._proc.join(timeout=timeout)

    def poll_events(self) -> list[GenerationEvent]:
        events: list[GenerationEvent] = []
        while True:
            try:
                raw = self._queue.get_nowait()
            except queue_mod.Empty:
                break
            events.append(
                GenerationEvent(
                    kind=str(raw.get("kind", "")),
                    book_id=str(raw.get("book_id", self.book_id)),
                    chapter_idx=int(raw.get("chapter_idx", 0)),
                    chapter_pct=int(raw.get("chapter_pct", 0)),
                    total_chapters=int(raw.get("total_chapters", 0)),
                    ready_chapters=int(raw.get("ready_chapters", 0)),
                    eta_seconds=int(raw.get("eta_seconds", -1)),
                    message=str(raw.get("message", "")),
                    translation_id=raw.get("translation_id"),
                    target_language=str(raw.get("target_language", "")),
                )
            )
        return events
