"""Lightweight shared filesystem path helpers with zero heavy runtime imports."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """Return True when running inside a frozen PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Return bundled app root directory (PyInstaller ``_MEIPASS`` or repository root)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def default_data_dir() -> Path:
    """Return per-user Audioworm data directory under LOCALAPPDATA."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    return base / "Audioworm"


def default_models_dir() -> Path:
    """Return bundled models directory for source or frozen PyInstaller runs."""
    return bundle_root() / "models"


def default_assets_dir() -> Path:
    """Return bundled assets directory for source or frozen PyInstaller runs."""
    return bundle_root() / "assets"


def default_bin_dir() -> Path:
    """Return bundled native helper binaries directory."""
    if is_frozen():
        primary = bundle_root() / "bin"
        if primary.is_dir():
            return primary
        fallback = Path(sys.executable).resolve().parent / "bin"
        if fallback.is_dir():
            return fallback
    return Path(__file__).resolve().parents[2] / "bin"


def licenses_file_path() -> Path:
    """Return path to bundled THIRD_PARTY_LICENSES.txt."""
    return bundle_root() / "THIRD_PARTY_LICENSES.txt"
