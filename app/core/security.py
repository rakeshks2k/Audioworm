"""Security guards, path sanitization, and input limits for Audioworm."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import threading
from collections.abc import Iterable
from pathlib import Path

MAX_PDF_BYTES = 100 * 1024 * 1024
MAX_PDF_PAGES = 2000
MAX_PDF_CHARS = 5_000_000
PDF_TIMEOUT_SEC = 120

MAX_EPUB_BYTES = 100 * 1024 * 1024
MAX_EPUB_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
MAX_EPUB_ENTRY_BYTES = 20 * 1024 * 1024
MAX_EPUB_ENTRIES = 5000
MAX_EPUB_CHARS = MAX_PDF_CHARS
EPUB_TIMEOUT_SEC = PDF_TIMEOUT_SEC

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000

_GUARD_INSTALLED = False
_GUARD_LOCK = threading.Lock()
_WIN_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class NetworkBlockedError(RuntimeError):
    """Raised whenever outbound or socket network access is attempted."""


class PathSafetyError(ValueError):
    """Raised when a path attempts to escape its allowed root directory."""


class ChecksumError(RuntimeError):
    """Raised when a bundled model or asset fails SHA-256 verification."""


def install_no_network_guard() -> None:
    """Disable socket networking in the current process as defense in depth."""
    global _GUARD_INSTALLED
    with _GUARD_LOCK:
        if _GUARD_INSTALLED:
            return

        def _blocked(*args, **kwargs):
            raise NetworkBlockedError(
                "Outbound and socket networking are disabled in Audioworm."
            )

        socket.socket.connect = _blocked  # type: ignore[method-assign]
        socket.socket.connect_ex = _blocked  # type: ignore[method-assign]
        socket.socket.sendto = _blocked  # type: ignore[method-assign]
        socket.create_connection = _blocked  # type: ignore[assignment]
        socket.getaddrinfo = _blocked  # type: ignore[assignment]
        _GUARD_INSTALLED = True


def safe_join(root: Path, *parts: str | os.PathLike[str]) -> Path:
    """Resolve parts under root and reject any traversal or escape outside root."""
    base = Path(root).resolve()
    candidate = base
    for part in parts:
        raw = os.fspath(part)
        if "\x00" in raw:
            raise PathSafetyError("Null byte in path component rejected")
        p = Path(raw)
        if p.is_absolute() or p.drive or p.anchor:
            raise PathSafetyError(f"Absolute path component rejected: {part}")
        if ".." in p.parts:
            raise PathSafetyError(f"Parent traversal rejected: {part}")
        for seg in p.parts:
            if ":" in seg:
                raise PathSafetyError(f"Alternate data stream rejected: {part}")
            stem = seg.split(".", 1)[0].rstrip(" ").upper()
            if stem in _WIN_RESERVED_NAMES:
                raise PathSafetyError(f"Reserved Windows device name rejected: {part}")
        candidate = candidate / p

    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise PathSafetyError(f"Path escapes root directory: {resolved}") from exc
    return resolved


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Return lowercase hex SHA-256 digest for a local file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def verify_checksums(models_dir: Path, filenames: Iterable[str] | None = None) -> None:
    """Verify SHA-256 digests recorded in models/checksums.json."""
    checksums_path = safe_join(models_dir, "checksums.json")
    if not checksums_path.is_file():
        raise ChecksumError("Missing models/checksums.json")

    try:
        data = json.loads(checksums_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ChecksumError("Invalid models/checksums.json") from exc
    if not isinstance(data, dict):
        raise ChecksumError("Invalid models/checksums.json schema")
    targets = list(filenames) if filenames is not None else list(data.keys())
    for name in targets:
        entry = data.get(name)
        if not isinstance(entry, dict) or "sha256" not in entry:
            raise ChecksumError(f"Missing checksum entry for {name}")
        target_path = safe_join(models_dir, name)
        if not target_path.is_file():
            raise ChecksumError(f"Missing model file: {name}")
        expected = str(entry["sha256"]).lower()
        actual = sha256_file(target_path)
        if not hmac.compare_digest(actual, expected):
            raise ChecksumError(f"Checksum mismatch for {name}")


def fingerprint_files(
    models_dir: Path, filenames: Iterable[str]
) -> dict[str, tuple[int, int]]:
    """Capture fast (st_size, st_mtime_ns) fingerprints for verified model assets."""
    fp: dict[str, tuple[int, int]] = {}
    for name in filenames:
        target_path = safe_join(models_dir, name)
        st = target_path.stat()
        fp[name] = (int(st.st_size), int(st.st_mtime_ns))
    return fp


def verify_fingerprint(
    models_dir: Path,
    filenames: Iterable[str],
    expected: dict[str, tuple[int, int]] | None,
) -> bool:
    """Return True in <1ms if every target file matches its in-session verified fingerprint."""
    if not expected:
        return False
    try:
        for name in filenames:
            rec = expected.get(name)
            if rec is None:
                return False
            target_path = safe_join(models_dir, name)
            if not target_path.is_file():
                return False
            st = target_path.stat()
            if (int(st.st_size), int(st.st_mtime_ns)) != rec:
                return False
        return True
    except Exception:
        return False
