"""Persistent bottom player bar (104 px) with transport, track meta, seek, and utilities."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.core.player_controller import PlayerController
from app.core.storage import VALID_SPEED_MAX, VALID_SPEED_MIN, BookStorage
from app.ui import strings
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.theme import (
    ICON_LG,
    ICON_MD,
    ICON_SM,
    ThemeTokens,
    _current_dpr,
    assets_dir,
    attach_slider_reset,
    load_svg_icon,
    set_action_icon,
    ui_font,
)


@lru_cache(maxsize=24)
def _build_skip_icon_cached(
    icon_name: str, label: str, color_hex: str, size: int, dpr: float
) -> QIcon:
    """Render and cache a circular skip arrow SVG with its seconds numeral centered inside."""
    svg_path = assets_dir() / "icons" / f"{icon_name}.svg"
    if not svg_path.is_file():
        return QIcon()
    raw = svg_path.read_text(encoding="utf-8").replace("currentColor", color_hex)
    renderer = QSvgRenderer(QByteArray(raw.encode("utf-8")))
    px = max(1, int(round(size * dpr)))
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
    font = ui_font(9, semibold=True)
    font.setWeight(QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QColor(color_hex))
    painter.drawText(
        QRectF(0.0, 1.0, float(size), float(size)), Qt.AlignmentFlag.AlignCenter, label
    )
    painter.end()
    return QIcon(pixmap)


def _build_skip_icon(icon_name: str, label: str, color_hex: str, size: int = 30) -> QIcon:
    return _build_skip_icon_cached(
        icon_name, label, color_hex.lower(), size, _current_dpr()
    )


SPEED_PRESETS = (0.2, 0.5, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)
SPEED_CYCLE_PRESETS = (0.2, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


def _format_speed_text(rate: float) -> str:
    return f"{rate:.2f}".rstrip("0").rstrip(".") + "x"


def format_mmss(ms: int) -> str:
    """Format milliseconds into M:SS or H:MM:SS."""
    total_sec = max(0, int(ms // 1000))
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


class SeekSlider(QSlider):
    """Thin-line custom-painted scrubber with green completed progress and click-to-seek."""

    _PAD_X = 8

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.tokens = tokens
        self._hovered = False
        self._dragging = False
        self.setObjectName("SeekSlider")
        self.setFixedHeight(20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        self.update()

    def _value_for_x(self, x: float) -> int:
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()
        track_w = max(1.0, self.width() - self._PAD_X * 2)
        ratio = max(0.0, min(1.0, (x - self._PAD_X) / track_w))
        return int(round(self.minimum() + ratio * span))

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            self._dragging = True
            val = self._value_for_x(event.position().x())
            self.setValue(val)
            self.sliderPressed.emit()
            self.sliderMoved.emit(val)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._dragging:
            val = self._value_for_x(event.position().x())
            if val != self.value():
                self.setValue(val)
                self.sliderMoved.emit(val)
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            val = self._value_for_x(event.position().x())
            self.setValue(val)
            self.sliderReleased.emit()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # type: ignore[override]
        if self._dragging:
            self._dragging = False
            self.update()
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        prev_val = self.value()
        super().keyPressEvent(event)
        if self.value() != prev_val and not self._dragging:
            self.sliderMoved.emit(self.value())
            self.sliderReleased.emit()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        pad = float(self._PAD_X)
        track_w = max(4.0, self.width() - pad * 2.0)
        active = self._hovered or self._dragging
        track_h = 4.0 if active else 3.0
        cy = self.height() / 2.0
        track_y = cy - track_h / 2.0
        radius = track_h / 2.0

        # Background unplayed thin track
        painter.setBrush(QColor(self.tokens.divider))
        painter.drawRoundedRect(QRectF(pad, track_y, track_w, track_h), radius, radius)

        span = self.maximum() - self.minimum()
        ratio = (
            max(0.0, min(1.0, (self.value() - self.minimum()) / span)) if span > 0 else 0.0
        )

        # Completed segment before playhead in emerald green
        fill_w = track_w * ratio
        if fill_w > 0.5:
            painter.setBrush(QColor(self.tokens.brand_500))
            painter.drawRoundedRect(
                QRectF(pad, track_y, max(track_h, fill_w), track_h),
                radius,
                radius,
            )

        # Clean circular play point at active progress
        if span > 0:
            hx = pad + fill_w
            if active or self.hasFocus():
                halo = QColor(self.tokens.brand_500)
                halo.setAlpha(60)
                painter.setBrush(halo)
                painter.drawEllipse(QPoint(int(round(hx)), int(round(cy))), 9, 9)

            dot_r = 6.0 if active else 5.0
            painter.setBrush(QColor(self.tokens.text))
            painter.drawEllipse(QRectF(hx - dot_r, cy - dot_r, dot_r * 2.0, dot_r * 2.0))
        painter.end()


class PlayerBar(QFrame):
    """Persistent 104 px bottom player bar matching clean modern horizontal layout."""

    open_book_requested = Signal(str)
    reading_mode_toggled = Signal()
    chapters_toggled = Signal()
    bookmark_requested = Signal()

    def __init__(
        self,
        storage: BookStorage,
        controller: PlayerController,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.controller = controller
        self.tokens = tokens
        self._dragging_seek = False
        self._reader_active = False
        self._chapters_active = False
        self._has_book_text = False
        self._sleep_label = ""
        self._full_book_title = ""
        self._full_chapter_label = ""
        self._last_dur_ms = -1
        self._last_cur_sec = -1
        self._last_rem_sec = -1
        self._last_slider_px = -1
        self._cover_cache_key: tuple[str, int, str] | None = None
        self._cached_cover_icon = QIcon()

        self.setObjectName("PlayerBar")
        self.setFixedHeight(tokens.player_height)

        root = QHBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(22)

        # Zone 1 (Left): Thumbnail + Back / Play-Pause / Forward transport
        left_zone = QHBoxLayout()
        left_zone.setContentsMargins(0, 0, 0, 0)
        left_zone.setSpacing(14)
        left_zone.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.cover_btn = QPushButton(self)
        self.cover_btn.setObjectName("PlayerCoverButton")
        self.cover_btn.setFixedSize(66, 66)
        self.cover_btn.setIconSize(QSize(64, 64))
        self.cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover_btn.setToolTip("Open current book")
        self.cover_btn.setAccessibleName("Open current book")
        self.cover_btn.clicked.connect(self._on_meta_clicked)
        left_zone.addWidget(self.cover_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        transport = QHBoxLayout()
        transport.setContentsMargins(2, 0, 0, 0)
        transport.setSpacing(8)
        transport.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.back_btn = QPushButton(self)
        self.back_btn.setObjectName("PlayerSkipButton")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.setToolTip("Back 15s (Left)")
        self.back_btn.setAccessibleName("Skip back 15 seconds")
        self.back_btn.clicked.connect(lambda: self.controller.skip_back())
        transport.addWidget(self.back_btn)

        self.play_btn = QPushButton(self)
        self.play_btn.setObjectName("PlayerPlayButton")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setToolTip("Play or pause (Space)")
        self.play_btn.setAccessibleName("Play or pause")
        self.play_btn.clicked.connect(self.controller.toggle_play_pause)
        transport.addWidget(self.play_btn)

        self.fwd_btn = QPushButton(self)
        self.fwd_btn.setObjectName("PlayerSkipButton")
        self.fwd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fwd_btn.setToolTip("Forward 30s (Right)")
        self.fwd_btn.setAccessibleName("Skip forward 30 seconds")
        self.fwd_btn.clicked.connect(lambda: self.controller.skip_forward())
        transport.addWidget(self.fwd_btn)

        left_zone.addLayout(transport)
        root.addLayout(left_zone)

        # Zone 2 (Center): Centered Title + Subtitle above full-width seek slider
        center = QVBoxLayout()
        center.setContentsMargins(4, 2, 4, 2)
        center.setSpacing(4)
        center.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.meta_btn = QPushButton(self)
        self.meta_btn.setObjectName("PlayerMetaButton")
        self.meta_btn.setFixedHeight(48)
        self.meta_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.meta_btn.setToolTip("Open current book")
        self.meta_btn.setAccessibleName("Current book title and chapter")
        self.meta_btn.clicked.connect(self._on_meta_clicked)
        meta_layout = QVBoxLayout(self.meta_btn)
        meta_layout.setContentsMargins(8, 2, 8, 2)
        meta_layout.setSpacing(2)

        self.title_lbl = QLabel("", self.meta_btn)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.title_lbl.setFont(ui_font(14, semibold=True))
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        meta_layout.addWidget(self.title_lbl)

        self.chapter_lbl = QLabel("", self.meta_btn)
        self.chapter_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.chapter_lbl.setObjectName("Caption")
        self.chapter_lbl.setFont(ui_font(12))
        self.chapter_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.chapter_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        meta_layout.addWidget(self.chapter_lbl)

        center.addWidget(self.meta_btn)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(10)
        self.time_cur_lbl = QLabel("0:00", self)
        self.time_cur_lbl.setObjectName("Caption")
        self.time_cur_lbl.setMinimumWidth(48)
        self.time_cur_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        seek_row.addWidget(self.time_cur_lbl)

        self.seek_slider = SeekSlider(tokens, self)
        self.seek_slider.setAccessibleName("Seek position")
        self.seek_slider.setRange(0, 0)
        self.seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)
        self.seek_slider.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self.seek_slider, 1)

        self.time_rem_lbl = QLabel("-0:00", self)
        self.time_rem_lbl.setObjectName("Caption")
        self.time_rem_lbl.setMinimumWidth(54)
        seek_row.addWidget(self.time_rem_lbl)

        center.addLayout(seek_row)
        root.addLayout(center, 1)

        # Zone 3 (Right): Bookmark, Horizontal Speed (- pill +), Volume, Chapters, More (...)
        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(10)
        right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.bookmark_btn = QPushButton(self)
        self.bookmark_btn.setObjectName("PlayerIconButton")
        self.bookmark_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bookmark_btn.setToolTip("Add bookmark")
        self.bookmark_btn.setAccessibleName("Add bookmark")
        self.bookmark_btn.clicked.connect(self.bookmark_requested.emit)
        right.addWidget(self.bookmark_btn)

        # Horizontal speed stepper: - (left), preset pill (center), + (right)
        speed_row = QHBoxLayout()
        speed_row.setContentsMargins(0, 0, 0, 0)
        speed_row.setSpacing(4)
        speed_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.speed_minus_btn = QPushButton(self)
        self.speed_minus_btn.setObjectName("PlayerStepButton")
        self.speed_minus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speed_minus_btn.setToolTip("Slower (-0.1x)  [")
        self.speed_minus_btn.setAccessibleName("Decrease playback speed")
        self.speed_minus_btn.clicked.connect(lambda: self._step_speed(-1))
        speed_row.addWidget(self.speed_minus_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.speed_btn = QPushButton(_format_speed_text(self.controller.rate), self)
        self.speed_btn.setObjectName("SpeedPillButton")
        self.speed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speed_btn.setToolTip("Click to cycle speed · Right-click for presets")
        self.speed_btn.setAccessibleName("Playback speed")
        self.speed_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.speed_btn.customContextMenuRequested.connect(self._open_speed_menu)
        self.speed_btn.clicked.connect(self._cycle_speed_preset)
        speed_row.addWidget(self.speed_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.speed_plus_btn = QPushButton(self)
        self.speed_plus_btn.setObjectName("PlayerStepButton")
        self.speed_plus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speed_plus_btn.setToolTip("Faster (+0.1x)  ]")
        self.speed_plus_btn.setAccessibleName("Increase playback speed")
        self.speed_plus_btn.clicked.connect(lambda: self._step_speed(+1))
        speed_row.addWidget(self.speed_plus_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        right.addLayout(speed_row)

        vol_box = QHBoxLayout()
        vol_box.setContentsMargins(0, 0, 0, 0)
        vol_box.setSpacing(6)
        vol_box.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.mute_btn = QPushButton(self)
        self.mute_btn.setObjectName("PlayerIconButton")
        self.mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mute_btn.setToolTip("Mute (M)")
        self.mute_btn.setAccessibleName("Mute audio")
        self.mute_btn.clicked.connect(self.controller.toggle_mute)
        vol_box.addWidget(self.mute_btn)

        self.vol_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.vol_slider.setObjectName("VolumeSlider")
        self.vol_slider.setAccessibleName("Volume")
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setFixedWidth(84)
        self.vol_slider.setValue(int(round(self.controller.volume * 100)))
        self.vol_slider.valueChanged.connect(
            lambda v: self.controller.set_volume(
                v / 100.0, persist_now=not self.vol_slider.isSliderDown()
            )
        )
        self.vol_slider.sliderReleased.connect(self.controller.flush_pending_prefs)
        attach_slider_reset(
            self.vol_slider,
            85,
            tooltip="Volume · Double-click handle to reset (85%)",
        )
        vol_box.addWidget(self.vol_slider)
        right.addLayout(vol_box)

        self.chapters_btn = QPushButton(self)
        self.chapters_btn.setObjectName("PlayerIconButton")
        self.chapters_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chapters_btn.setToolTip("Chapters")
        self.chapters_btn.setAccessibleName("Chapters")
        self.chapters_btn.clicked.connect(self.chapters_toggled.emit)
        right.addWidget(self.chapters_btn)

        self.more_btn = QPushButton(self)
        self.more_btn.setObjectName("PlayerIconButton")
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setToolTip("More options")
        self.more_btn.setAccessibleName("More player options")
        self.more_btn.clicked.connect(self._open_more_menu)
        right.addWidget(self.more_btn)

        root.addLayout(right)

        self._wire_controller()
        self.apply_theme(tokens)
        self.hide()

    def _wire_controller(self) -> None:
        self.controller.book_changed.connect(self._on_book_changed)
        self.controller.chapter_changed.connect(self._on_chapter_changed)
        self.controller.playback_state_changed.connect(self._on_playback_state)
        self.controller.position_updated.connect(self._on_position_updated)
        self.controller.rate_changed.connect(self._on_rate_changed)
        self.controller.volume_changed.connect(self._on_volume_changed)
        self.controller.muted_changed.connect(self._on_muted_changed)
        self.controller.sleep_timer_changed.connect(self._on_sleep_timer_changed)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        self.setFixedHeight(tokens.player_height)
        self.seek_slider.set_tokens(tokens)
        self.back_btn.setIcon(_build_skip_icon("skip-back", "15", tokens.text, 30))
        self.back_btn.setIconSize(QSize(30, 30))
        self.fwd_btn.setIcon(_build_skip_icon("skip-forward", "30", tokens.text, 30))
        self.fwd_btn.setIconSize(QSize(30, 30))
        self.speed_minus_btn.setIcon(load_svg_icon("minus", tokens.text_secondary, ICON_SM))
        self.speed_minus_btn.setIconSize(QSize(ICON_SM, ICON_SM))
        self.speed_plus_btn.setIcon(load_svg_icon("plus", tokens.text_secondary, ICON_SM))
        self.speed_plus_btn.setIconSize(QSize(ICON_SM, ICON_SM))
        self.bookmark_btn.setIcon(load_svg_icon("bookmark", tokens.text, ICON_LG))
        self.bookmark_btn.setIconSize(QSize(ICON_LG, ICON_LG))
        self._on_sleep_timer_changed(self.controller.sleep_timer_label())
        self._refresh_volume_icon()
        self._refresh_play_icon(self.controller.is_playing())
        self._refresh_more_icon()
        self._refresh_chapters_icon()
        if self.controller.book_id:
            self._on_book_changed(self.controller.book_id)

    def set_reader_active(self, active: bool) -> None:
        self._reader_active = active
        self._refresh_more_icon()

    def set_chapters_active(self, active: bool) -> None:
        self._chapters_active = bool(active)
        self.chapters_btn.setProperty(
            "active", "true" if self._chapters_active else "false"
        )
        self.chapters_btn.style().unpolish(self.chapters_btn)
        self.chapters_btn.style().polish(self.chapters_btn)
        label = "Close chapters" if self._chapters_active else "Chapters"
        self.chapters_btn.setToolTip(label)
        self.chapters_btn.setAccessibleName(label)
        self._refresh_chapters_icon()

    def _refresh_chapters_icon(self) -> None:
        color = self.tokens.brand_500 if self._chapters_active else self.tokens.text
        self.chapters_btn.setIcon(load_svg_icon("list", color, 20))
        self.chapters_btn.setIconSize(QSize(20, 20))

    def _refresh_volume_icon(self) -> None:
        muted = self.controller.is_muted or self.controller.volume <= 0.0
        icon_name = "volume-x" if muted else "volume-2"
        color = (
            self.tokens.error if self.controller.is_muted else self.tokens.text_secondary
        )
        self.mute_btn.setIcon(load_svg_icon(icon_name, color, ICON_LG))
        self.mute_btn.setIconSize(QSize(ICON_LG, ICON_LG))
        self.mute_btn.setToolTip("Unmute (M)" if self.controller.is_muted else "Mute (M)")

    def _refresh_more_icon(self) -> None:
        active = bool(self._sleep_label) or self._reader_active
        color = self.tokens.brand_500 if active else self.tokens.text
        self.more_btn.setIcon(load_svg_icon("more-horizontal", color, 20))
        self.more_btn.setIconSize(QSize(20, 20))

    def _refresh_play_icon(self, playing: bool) -> None:
        icon_name = "pause" if playing else "play"
        self.play_btn.setIcon(load_svg_icon(icon_name, self.tokens.on_brand, 22))
        self.play_btn.setIconSize(QSize(22, 22))

    def _on_meta_clicked(self) -> None:
        if self.controller.book_id:
            self.open_book_requested.emit(self.controller.book_id)

    def _on_book_changed(self, book_id: str) -> None:
        book = self.storage.get_book(book_id)
        if book is None:
            self.hide()
            return
        cover_file = self.storage.cover_path(book_id)
        pix = SHARED_COVER_CACHE.get(book_id, cover_file, 64, 64, 9, self.tokens)
        cover_key = (book_id, pix.cacheKey(), self.tokens.mode)
        if cover_key != self._cover_cache_key:
            self._cached_cover_icon = QIcon(pix)
            self._cover_cache_key = cover_key
        self.cover_btn.setIcon(self._cached_cover_icon)
        self.cover_btn.setIconSize(QSize(64, 64))
        title = str(book["title"])
        if self.controller.translation_id is not None and self.controller.target_language:
            from app.core.languages import get_language_option

            lang_lbl = get_language_option(self.controller.target_language).label
            tip_title = f"{title} ({lang_lbl})"
        else:
            tip_title = title
        self._full_book_title = title
        self._has_book_text = bool(book.get("has_text"))
        self.title_lbl.setToolTip(tip_title)
        self._refresh_elided_labels()
        self.show()

    def _on_chapter_changed(self, _ch_idx: int) -> None:
        ch = self.controller.current_chapter()
        if ch is None:
            self._full_chapter_label = ""
            self.chapter_lbl.setText("")
            return
        title = str(ch["title"])
        if self.controller.translation_id is not None and self.controller.target_language:
            from app.core.languages import get_language_option

            lang_lbl = get_language_option(self.controller.target_language).label
            full_label = f"{title} · {lang_lbl}"
        else:
            full_label = title
        self._full_chapter_label = full_label
        self.chapter_lbl.setToolTip(full_label)
        self._refresh_elided_labels()

    def _refresh_elided_labels(self) -> None:
        max_w = max(140, self.meta_btn.width() - 16)
        if self.meta_btn.width() <= 40:
            max_w = max(180, self.width() // 2 - 60)
        if self._full_book_title:
            self.title_lbl.setText(
                self.title_lbl.fontMetrics().elidedText(
                    self._full_book_title, Qt.TextElideMode.ElideRight, max_w
                )
            )
        if self._full_chapter_label:
            self.chapter_lbl.setText(
                self.chapter_lbl.fontMetrics().elidedText(
                    self._full_chapter_label, Qt.TextElideMode.ElideRight, max_w
                )
            )

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._refresh_elided_labels()

    def _on_playback_state(self, playing: bool) -> None:
        self._refresh_play_icon(playing)

    def _on_position_updated(self, pos_ms: int, dur_ms: int) -> None:
        if self._dragging_seek:
            return
        safe_dur = max(0, dur_ms)
        clamped_pos = max(0, min(pos_ms, safe_dur)) if safe_dur > 0 else 0
        if safe_dur != self._last_dur_ms:
            self._last_dur_ms = safe_dur
            self._last_slider_px = -1
            self.seek_slider.setRange(0, safe_dur)
        if safe_dur > 0:
            track_w = max(1, self.seek_slider.width())
            px = int((clamped_pos * track_w) // safe_dur)
            if px != self._last_slider_px or clamped_pos in (0, safe_dur):
                self._last_slider_px = px
                self.seek_slider.setValue(clamped_pos)
        elif self.seek_slider.value() != 0:
            self.seek_slider.setValue(0)
        cur_sec = clamped_pos // 1000
        if cur_sec != self._last_cur_sec:
            self._last_cur_sec = cur_sec
            self.time_cur_lbl.setText(format_mmss(clamped_pos))
        rem = max(0, safe_dur - clamped_pos)
        rem_sec = rem // 1000
        if rem_sec != self._last_rem_sec:
            self._last_rem_sec = rem_sec
            self.time_rem_lbl.setText(f"-{format_mmss(rem)}")

    def _on_seek_pressed(self) -> None:
        self._dragging_seek = True

    def _on_seek_moved(self, pos_ms: int) -> None:
        dur = self.seek_slider.maximum()
        self.time_cur_lbl.setText(format_mmss(pos_ms))
        self.time_rem_lbl.setText(f"-{format_mmss(max(0, dur - pos_ms))}")

    def _on_seek_released(self) -> None:
        self._dragging_seek = False
        self.controller.seek_ms(self.seek_slider.value())

    def _on_rate_changed(self, rate: float) -> None:
        self.speed_btn.setText(_format_speed_text(rate))

    def _step_speed(self, direction: int) -> None:
        raw = round(self.controller.rate + direction * 0.1, 2)
        nxt = max(VALID_SPEED_MIN, min(VALID_SPEED_MAX, raw))
        self.controller.set_playback_rate(nxt)

    def _cycle_speed_preset(self) -> None:
        cur = self.controller.rate
        nxt = next(
            (p for p in SPEED_CYCLE_PRESETS if p > cur + 0.01), SPEED_CYCLE_PRESETS[0]
        )
        self.controller.set_playback_rate(nxt)

    def _on_volume_changed(self, vol: float) -> None:
        target = int(round(vol * 100))
        if self.vol_slider.value() != target:
            self.vol_slider.blockSignals(True)
            self.vol_slider.setValue(target)
            self.vol_slider.blockSignals(False)
        self._refresh_volume_icon()

    def _on_muted_changed(self, _muted: bool) -> None:
        self._refresh_volume_icon()

    def _popup_above(self, anchor_widget: QWidget, menu: QMenu) -> None:
        hint = menu.sizeHint()
        local_pos = QPoint(
            max(0, anchor_widget.width() - hint.width()),
            -hint.height() - 6,
        )
        menu.exec(anchor_widget.mapToGlobal(local_pos))

    def _open_speed_menu(self, pos=None) -> None:
        menu = QMenu(self)
        for val in SPEED_PRESETS:
            label = _format_speed_text(val)
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(abs(self.controller.rate - val) < 0.02)
            act.triggered.connect(
                lambda _=False, r=val: self.controller.set_playback_rate(r)
            )
            menu.addAction(act)
        if pos is not None:
            menu.exec(self.speed_btn.mapToGlobal(pos))
        else:
            self._popup_above(self.speed_btn, menu)

    def _on_sleep_timer_changed(self, label: str) -> None:
        self._sleep_label = label
        self._refresh_more_icon()
        if label:
            self.more_btn.setToolTip(f"Sleep timer: {label}")
        else:
            self.more_btn.setToolTip("More options")

    def _build_more_menu(self) -> QMenu:
        menu = QMenu(self)

        sleep_title = (
            f"Sleep timer ({self._sleep_label})" if self._sleep_label else "Sleep timer"
        )
        sleep_menu = menu.addMenu(
            load_svg_icon(
                "clock",
                self.tokens.text,
                ICON_MD,
                active_color=self.tokens.on_brand,
                selected_color=self.tokens.on_brand,
            ),
            sleep_title,
        )
        act_off = QAction("Off", sleep_menu)
        act_off.setCheckable(True)
        act_off.setChecked(not self._sleep_label)
        act_off.triggered.connect(self.controller.cancel_sleep_timer)
        sleep_menu.addAction(act_off)
        sleep_menu.addSeparator()

        for mins in (15, 30, 45, 60):
            act = QAction(f"{mins} minutes", sleep_menu)
            act.triggered.connect(
                lambda _=False, m=mins: self.controller.set_sleep_timer_minutes(m)
            )
            sleep_menu.addAction(act)

        act_eoc = QAction("End of chapter", sleep_menu)
        act_eoc.setCheckable(True)
        act_eoc.setChecked(self._sleep_label == "End of ch.")
        act_eoc.triggered.connect(lambda: self.controller.set_sleep_end_of_chapter(True))
        sleep_menu.addAction(act_eoc)

        act_reader = QAction(f"{strings.NAV_READING_MODE} (R)", menu)
        set_action_icon(
            act_reader, "book-open", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_reader.setCheckable(True)
        act_reader.setChecked(self._reader_active)
        act_reader.setEnabled(self._has_book_text)
        act_reader.setVisible(self._has_book_text)
        act_reader.triggered.connect(self.reading_mode_toggled.emit)
        menu.addAction(act_reader)

        menu.addSeparator()

        act_prev = QAction("Previous chapter (Ctrl+Left)", menu)
        set_action_icon(
            act_prev, "skip-previous", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_prev.triggered.connect(self.controller.previous_chapter)
        menu.addAction(act_prev)

        act_next = QAction("Next chapter (Ctrl+Right)", menu)
        set_action_icon(
            act_next, "skip-next", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_next.triggered.connect(self.controller.next_chapter)
        menu.addAction(act_next)

        return menu

    def _open_more_menu(self) -> None:
        menu = self._build_more_menu()
        self._popup_above(self.more_btn, menu)
