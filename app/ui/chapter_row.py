"""Reusable BookPage-style chapter card row shared across BookPage and ChaptersOverlayPage."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from app.core.chapters import format_chapter_meta
from app.ui import strings
from app.ui.theme import BADGE_ICON_GAP, ICON_MD, ThemeTokens, load_svg_icon, ui_font


class ChapterRowFrame(QFrame):
    """Clickable chapter card that emits clicked on left release and double_clicked on left double-click."""

    clicked = Signal(object)
    double_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._suppress_next_release = False

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._suppress_next_release = True
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            if self._suppress_next_release:
                self._suppress_next_release = False
                event.accept()
                return
            self.clicked.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ElidedTitleLabel(QLabel):
    """Single-line title that hugs its width when space allows and elides when tight."""

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        hint = super().sizeHint()
        return QSize(min(72, hint.width()), hint.height())

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        elided = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, max(0, self.width())
        )
        self.style().drawItemText(
            painter,
            self.rect(),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )


def chapter_status_badge_info(
    status: str, tokens: ThemeTokens, *, active_pct: int = 0
) -> tuple[str, str, str]:
    """Return (label, icon_name, color) for a chapter generation status."""
    if status == "ready":
        return (strings.STATUS_READY, "check", tokens.brand_text)
    if status == "generating":
        label = (
            f"{strings.STATUS_GENERATING} {active_pct}%"
            if active_pct > 0
            else strings.STATUS_GENERATING
        )
        return (label, "clock", tokens.brand_text)
    if status == "failed":
        return (strings.STATUS_FAILED, "alert-circle", tokens.error)
    return (strings.STATUS_WAITING, "clock", tokens.text_secondary)


def count_ready_audio_sources(chapters: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Count how many ready chapters share each audio file path (e.g., multi-chapter M4B)."""
    counts: dict[str, int] = {}
    for item in chapters:
        if str(item.get("status") or "") == "ready":
            raw = str(item.get("audio_path") or "").strip()
            if raw:
                key = str(Path(raw))
                counts[key] = counts.get(key, 0) + 1
    return counts


class ChapterCardRow(ChapterRowFrame):
    """Unified 56 px card row matching BookPage's Chapters design language."""

    play_clicked = Signal(int)
    export_clicked = Signal(int)

    def __init__(
        self,
        chapter_idx: int,
        title: str,
        *,
        start_ms: int,
        dur_ms: int,
        start_estimated: bool,
        dur_estimated: bool,
        has_audio: bool,
        can_download: bool,
        status: str,
        active_pct: int,
        is_current_chapter: bool,
        is_playing: bool,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.chapter_idx = chapter_idx
        self.chapter_title = title
        self.has_audio = has_audio
        self.can_download = can_download
        self.tokens = tokens
        self._is_current = is_current_chapter
        self._is_playing = is_playing
        self._status = status

        self.setObjectName("Card")
        self.setProperty("clickable", "true" if has_audio else "false")
        self.setFixedHeight(56)
        if has_audio:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        hl = QHBoxLayout(self)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(10)

        self.index_label = QLabel(f"{chapter_idx + 1}.", self)
        self.index_label.setObjectName("Caption")
        self.index_label.setMinimumWidth(36)
        self.index_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        hl.addWidget(self.index_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title_label = ElidedTitleLabel(title, self)
        self.title_label.setFont(ui_font(14, semibold=True))
        hl.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.duration_label = QLabel(
            format_chapter_meta(
                start_ms,
                dur_ms,
                start_estimated=start_estimated,
                dur_estimated=dur_estimated,
            ),
            self,
        )
        self.duration_label.setObjectName("Caption")
        self.duration_label.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred
        )
        hl.addWidget(self.duration_label, 0, Qt.AlignmentFlag.AlignVCenter)
        hl.addStretch(1)

        self.status_label: QLabel | None = None
        self.status_icon: QLabel | None = None
        if not has_audio:
            badge_status = "waiting" if status == "ready" else status
            status_text, icon_name, color = chapter_status_badge_info(
                badge_status, tokens, active_pct=active_pct
            )
            if badge_status in ("generating", "failed"):
                status_grp = QHBoxLayout()
                status_grp.setContentsMargins(0, 0, 0, 0)
                status_grp.setSpacing(BADGE_ICON_GAP)
                self.status_label = QLabel(status_text, self)
                self.status_label.setObjectName("Caption")
                self.status_label.setStyleSheet(f"color: {color};")
                status_grp.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)

                self.status_icon = QLabel(self)
                self.status_icon.setFixedSize(24, 24)
                self.status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.status_icon.setPixmap(
                    load_svg_icon(icon_name, color, ICON_MD).pixmap(ICON_MD, ICON_MD)
                )
                self.status_icon.setToolTip(status_text)
                self.status_icon.setAccessibleName(status_text)
                status_grp.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignVCenter)
                hl.addLayout(status_grp)
            else:
                self.status_icon = QLabel(self)
                self.status_icon.setFixedSize(36, 36)
                self.status_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.status_icon.setPixmap(
                    load_svg_icon(icon_name, color, ICON_MD).pixmap(ICON_MD, ICON_MD)
                )
                self.status_icon.setToolTip(status_text)
                self.status_icon.setAccessibleName(status_text)
                hl.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.play_btn = QPushButton(self)
        self.play_btn.setObjectName("IconButton")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setVisible(has_audio)
        self.play_btn.setEnabled(has_audio)
        self.play_btn.clicked.connect(
            lambda _=False: self.play_clicked.emit(self.chapter_idx)
        )
        hl.addWidget(self.play_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.export_btn = QPushButton(self)
        self.export_btn.setObjectName("ChapterExportButton")
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.setToolTip("Export chapter audio")
        self.export_btn.setAccessibleName(f"Export audio {title}")
        self.export_btn.setIcon(load_svg_icon("download", tokens.text, ICON_MD))
        self.export_btn.setIconSize(QSize(ICON_MD, ICON_MD))
        self.export_btn.setVisible(can_download)
        self.export_btn.setEnabled(can_download)
        self.export_btn.clicked.connect(
            lambda _=False: self.export_clicked.emit(self.chapter_idx)
        )
        hl.addWidget(self.export_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.set_playback_state(is_current_chapter, is_playing)

    def set_playback_state(self, is_current_chapter: bool, is_playing: bool) -> None:
        """Update title highlight and play/pause icon in place without rebuilding the row."""
        self._is_current = bool(is_current_chapter)
        self._is_playing = bool(is_playing)
        if self._is_current:
            self.title_label.setStyleSheet(f"color: {self.tokens.brand_text};")
        else:
            self.title_label.setStyleSheet("")

        playing_here = self._is_current and self._is_playing
        icon_name = "pause" if playing_here else "play"
        icon_color = self.tokens.brand_text if playing_here else self.tokens.text
        action_lbl = "Pause" if playing_here else strings.ACTION_PLAY
        self.play_btn.setIcon(load_svg_icon(icon_name, icon_color, ICON_MD))
        self.play_btn.setIconSize(QSize(ICON_MD, ICON_MD))
        self.play_btn.setToolTip(action_lbl)
        self.play_btn.setAccessibleName(f"{action_lbl} {self.chapter_title}")

    def set_status_progress(self, status_text: str, color: str | None = None) -> None:
        """Update live generation percentage text in place."""
        if self.status_label is not None:
            self.status_label.setText(status_text)
            if color:
                self.status_label.setStyleSheet(f"color: {color};")
        if self.status_icon is not None:
            self.status_icon.setToolTip(status_text)
            self.status_icon.setAccessibleName(status_text)

    def set_generating_status(self, active_pct: int = 0) -> None:
        """Transition a waiting row into generating state in place without rebuilding."""
        self._status = "generating"
        status_text, icon_name, color = chapter_status_badge_info(
            "generating", self.tokens, active_pct=active_pct
        )
        if self.status_label is None and not self.has_audio:
            hl = self.layout()
            if isinstance(hl, QHBoxLayout):
                lbl = QLabel(status_text, self)
                lbl.setObjectName("Caption")
                lbl.setStyleSheet(f"color: {color};")
                insert_idx = max(0, hl.count() - 3)
                hl.insertWidget(insert_idx, lbl, 0, Qt.AlignmentFlag.AlignVCenter)
                self.status_label = lbl
        elif self.status_label is not None:
            self.status_label.setText(status_text)
            self.status_label.setStyleSheet(f"color: {color};")
        if self.status_icon is not None:
            self.status_icon.setPixmap(
                load_svg_icon(icon_name, color, ICON_MD).pixmap(ICON_MD, ICON_MD)
            )
            self.status_icon.setToolTip(status_text)
            self.status_icon.setAccessibleName(status_text)
