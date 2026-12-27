"""Shared bounded LRU HiDPI cover pixmap cache."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImageReader, QPainter, QPainterPath, QPixmap

from app.ui.theme import ThemeTokens, _current_dpr


def rounded_cover_pixmap(
    cover_path: Path,
    width: int,
    height: int,
    radius: int,
    tokens: ThemeTokens,
    *,
    dpr: float | None = None,
) -> QPixmap:
    """Load local JPEG cover with center-fill crop, rounded corners, and HiDPI scaling."""
    scale = max(1.0, min(3.0, float(dpr if dpr is not None else _current_dpr())))
    px_w = max(1, int(round(width * scale)))
    px_h = max(1, int(round(height * scale)))
    px_r = max(0.0, float(radius) * scale)

    out = QPixmap(px_w, px_h)
    out.fill(Qt.GlobalColor.transparent)
    out.setDevicePixelRatio(scale)

    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, width, height, radius, radius)
    painter.setClipPath(clip)

    try:
        has_file = cover_path.is_file()
    except OSError:
        has_file = False

    if has_file:
        reader = QImageReader(str(cover_path))
        src_sz = reader.size()
        if src_sz.isValid() and src_sz.width() > 0 and src_sz.height() > 0:
            reader.setScaledSize(
                src_sz.scaled(
                    QSize(px_w, px_h), Qt.AspectRatioMode.KeepAspectRatioByExpanding
                )
            )
        img = reader.read()
        if not img.isNull():
            if img.width() != px_w or img.height() != px_h:
                img = img.scaled(
                    QSize(px_w, px_h),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                x = max(0, (img.width() - px_w) // 2)
                y = max(0, (img.height() - px_h) // 2)
                img = img.copy(x, y, px_w, px_h)
            img.setDevicePixelRatio(scale)
            painter.drawImage(0, 0, img)
            painter.end()
            return out

    _ = px_r
    painter.fillRect(0, 0, width, height, tokens.surface_elevated)
    painter.end()
    return out


class CoverCache:
    """Bounded OrderedDict LRU cache for rounded HiDPI cover pixmaps."""

    def __init__(self, max_entries: int = 192) -> None:
        self._max_entries = max(16, int(max_entries))
        self._entries: OrderedDict[tuple[str, int, int, int, int, int, str], QPixmap] = (
            OrderedDict()
        )

    def get(
        self,
        book_id: str,
        cover_path: Path,
        width: int,
        height: int,
        radius: int,
        tokens: ThemeTokens,
        *,
        dpr: float | None = None,
    ) -> QPixmap:
        scale = max(1.0, min(3.0, float(dpr if dpr is not None else _current_dpr())))
        dpr_bucket = int(round(scale * 100))
        try:
            mtime_ns = int(cover_path.stat().st_mtime_ns)
        except OSError:
            mtime_ns = 0
        key = (
            book_id,
            mtime_ns,
            int(width),
            int(height),
            int(radius),
            dpr_bucket,
            tokens.mode,
        )
        cached = self._entries.get(key)
        if cached is not None:
            self._entries.move_to_end(key)
            return cached
        pix = rounded_cover_pixmap(cover_path, width, height, radius, tokens, dpr=scale)
        self._entries[key] = pix
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
        return pix

    def invalidate(self, book_id: str) -> None:
        stale = [k for k in self._entries if k[0] == book_id]
        for k in stale:
            self._entries.pop(k, None)

    def clear(self) -> None:
        self._entries.clear()


SHARED_COVER_CACHE = CoverCache(max_entries=192)
