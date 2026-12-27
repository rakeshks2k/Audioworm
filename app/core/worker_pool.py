"""Shared isolated worker process runner with guaranteed IPC/process handle cleanup."""

from __future__ import annotations

import multiprocessing
import queue as queue_mod
import threading
import time
from collections.abc import Callable
from typing import Any


class IsolatedWorkerError(RuntimeError):
    """Raised when an isolated worker process is cancelled, times out, or crashes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def run_isolated_worker(
    target: Callable[..., Any],
    args: tuple[Any, ...],
    *,
    timeout_sec: float,
    cancel_event: threading.Event | None = None,
) -> Any:
    """Spawn ``target(*args, result_queue)`` with timeout, cancel, and handle cleanup."""
    ctx = multiprocessing.get_context("spawn")
    result_queue: multiprocessing.Queue[Any] = ctx.Queue()
    proc = ctx.Process(target=target, args=(*args, result_queue), daemon=True)
    proc.start()

    deadline = time.monotonic() + max(0.1, float(timeout_sec))
    payload: Any = None
    got_payload = False
    cancelled = False
    try:
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            try:
                payload = result_queue.get(timeout=0.1)
                got_payload = True
                break
            except queue_mod.Empty:
                if not proc.is_alive():
                    try:
                        payload = result_queue.get_nowait()
                        got_payload = True
                    except queue_mod.Empty:
                        pass
                    break

        if cancelled:
            if proc.is_alive():
                proc.kill()
            proc.join(timeout=2)
            raise IsolatedWorkerError("cancelled")

        if not got_payload:
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=5)
                raise IsolatedWorkerError("timeout")
            proc.join(timeout=5)
            raise IsolatedWorkerError("corrupt")

        proc.join(timeout=5)
        return payload
    finally:
        if proc.is_alive():
            try:
                proc.kill()
                proc.join(timeout=2)
            except Exception:
                pass
        try:
            proc.close()
        except ValueError, OSError:
            pass
        try:
            result_queue.cancel_join_thread()
            result_queue.close()
        except ValueError, OSError:
            pass
