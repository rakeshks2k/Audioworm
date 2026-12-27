"""Shared design tokens, theme resolution, and local SVG icon rendering."""

from __future__ import annotations

import os
import re
import tempfile
import winreg
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QCoreApplication,
    QEvent,
    QObject,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFocusEvent,
    QFont,
    QIcon,
    QMouseEvent,
    QPainter,
    QPalette,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProxyStyle,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

# Icon & spacing tokens aligned to the 4 px grid
ICON_SM = 14
ICON_MD = 16
ICON_LG = 20
ICON_TEXT_GAP = 8
NAV_ICON_TEXT_GAP = 12
BADGE_ICON_GAP = 6
SEARCH_ICON_LEFT_INSET = 12
SEARCH_ICON_TEXT_GAP = 10
SEARCH_TEXT_PADDING_LEFT = SEARCH_ICON_LEFT_INSET + ICON_MD + SEARCH_ICON_TEXT_GAP
BUTTON_HEIGHT = 40
BUTTON_PADDING_X = 16


def assets_dir() -> Path:
    """Return local assets directory for source or frozen PyInstaller runs."""
    from app.core.paths import default_assets_dir

    return default_assets_dir()


@dataclass(frozen=True)
class ThemeTokens:
    """Color, typography, and spacing tokens for the Audioworm UI."""

    mode: str
    brand_500: str
    brand_600: str
    brand_700: str
    brand_100: str
    brand_text: str
    on_brand: str
    bg: str
    surface: str
    surface_elevated: str
    divider: str
    text: str
    text_secondary: str
    success: str
    warning: str
    error: str
    highlight_bg: str
    sepia_bg: str
    sepia_text: str
    font_ui: str
    font_reader: str
    radius_sm: int
    radius_md: int
    sidebar_width: int
    player_height: int


DARK_TOKENS = ThemeTokens(
    mode="dark",
    brand_500="#2BB673",
    brand_600="#239A62",
    brand_700="#21915B",
    brand_100="#E6F7EE",
    brand_text="#2BB673",
    on_brand="#07140D",
    bg="#121413",
    surface="#1B1F1D",
    surface_elevated="#242A27",
    divider="#2C3330",
    text="#F1F5F3",
    text_secondary="#9AA7A1",
    success="#2BB673",
    warning="#E5A400",
    error="#F06A6E",
    highlight_bg="rgba(43, 182, 115, 46)",
    sepia_bg="#F4ECD8",
    sepia_text="#3B2F1E",
    font_ui="Segoe UI Variable",
    font_reader="Georgia",
    radius_sm=8,
    radius_md=12,
    sidebar_width=220,
    player_height=104,
)

LIGHT_TOKENS = ThemeTokens(
    mode="light",
    brand_500="#2BB673",
    brand_600="#239A62",
    brand_700="#21915B",
    brand_100="#E6F7EE",
    brand_text="#15803D",
    on_brand="#07140D",
    bg="#F6F8F7",
    surface="#FFFFFF",
    surface_elevated="#FFFFFF",
    divider="#E1E7E4",
    text="#14201A",
    text_secondary="#5B6B63",
    success="#2BB673",
    warning="#9A6700",
    error="#C92A2A",
    highlight_bg="rgba(43, 182, 115, 46)",
    sepia_bg="#F4ECD8",
    sepia_text="#3B2F1E",
    font_ui="Segoe UI Variable",
    font_reader="Georgia",
    radius_sm=8,
    radius_md=12,
    sidebar_width=220,
    player_height=104,
)

SEPIA_TOKENS = ThemeTokens(
    mode="sepia",
    brand_500="#2BB673",
    brand_600="#239A62",
    brand_700="#21915B",
    brand_100="#E4F0DF",
    brand_text="#186A3B",
    on_brand="#07140D",
    bg="#F4ECD8",
    surface="#FBF6EA",
    surface_elevated="#EFE3C6",
    divider="#DDD0B4",
    text="#3B2F1E",
    text_secondary="#6E5D45",
    success="#239A62",
    warning="#8A5A00",
    error="#B0252A",
    highlight_bg="rgba(43, 182, 115, 46)",
    sepia_bg="#F4ECD8",
    sepia_text="#3B2F1E",
    font_ui="Segoe UI Variable",
    font_reader="Georgia",
    radius_sm=8,
    radius_md=12,
    sidebar_width=220,
    player_height=104,
)


def detect_windows_dark_mode() -> bool:
    """Read Windows Personalize registry key; default to dark if unavailable."""
    try:
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(val) == 0
    except OSError:
        return True


def resolve_tokens(preference: str = "system") -> ThemeTokens:
    """Resolve user theme preference ('system', 'dark', 'light', 'sepia') to tokens."""
    pref = preference.strip().lower()
    if pref == "light":
        return LIGHT_TOKENS
    if pref == "sepia":
        return SEPIA_TOKENS
    if pref == "dark":
        return DARK_TOKENS
    return DARK_TOKENS if detect_windows_dark_mode() else LIGHT_TOKENS


def ui_font(size_px: int = 14, semibold: bool = False) -> QFont:
    """Return Segoe UI Variable (falling back to Segoe UI) at pixel size."""
    font = QFont("Segoe UI Variable")
    font.setFamilies(["Segoe UI Variable", "Segoe UI", "sans-serif"])
    font.setPixelSize(size_px)
    font.setWeight(QFont.Weight.DemiBold if semibold else QFont.Weight.Normal)
    return font


def _current_dpr() -> float:
    """Return a clean device pixel ratio for crisp SVG rasterization."""
    app = QApplication.instance()
    if isinstance(app, QApplication):
        screen = app.primaryScreen()
        if screen is not None:
            raw = float(screen.devicePixelRatio() or 1.0)
            return max(1.0, min(3.0, round(raw * 4.0) / 4.0))
    return 2.0


@lru_cache(maxsize=256)
def _render_svg_pixmap(
    name: str,
    color_hex: str,
    size: int,
    trailing_gap: int = 0,
    dpr: float = 2.0,
    rtl: bool = False,
) -> QPixmap:
    """Rasterize a local Lucide SVG at HiDPI resolution with optional edge padding."""
    svg_path = assets_dir() / "icons" / f"{name}.svg"
    if not svg_path.is_file():
        return QPixmap()
    norm_hex = color_hex.strip().lower()
    raw = svg_path.read_text(encoding="utf-8")
    tinted = raw.replace("currentColor", norm_hex)
    renderer = QSvgRenderer(QByteArray(tinted.encode("utf-8")))
    gap = max(0, int(trailing_gap))
    logical_w = size + gap
    logical_h = size
    px_w = max(1, int(round(logical_w * dpr)))
    px_h = max(1, int(round(logical_h * dpr)))
    pixmap = QPixmap(px_w, px_h)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(dpr)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    offset_x = float(gap) if rtl else 0.0
    renderer.render(painter, QRectF(offset_x, 0.0, float(size), float(size)))
    painter.end()
    return pixmap


def load_svg_icon(
    name: str,
    color_hex: str,
    size: int = 20,
    *,
    trailing_gap: int = 0,
    active_color: str | None = None,
    selected_color: str | None = None,
    disabled_color: str | None = None,
    rtl: bool = False,
) -> QIcon:
    """Render a HiDPI multi-state local Lucide SVG icon without remote assets."""
    dpr = _current_dpr()
    normal_pix = _render_svg_pixmap(name, color_hex, size, trailing_gap, dpr, rtl)
    if normal_pix.isNull():
        return QIcon()
    icon = QIcon()
    icon.addPixmap(normal_pix, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(normal_pix, QIcon.Mode.Normal, QIcon.State.On)
    if active_color is not None or selected_color is not None:
        act_hex = active_color or selected_color or color_hex
        act_pix = _render_svg_pixmap(name, act_hex, size, trailing_gap, dpr, rtl)
        icon.addPixmap(act_pix, QIcon.Mode.Active, QIcon.State.Off)
        icon.addPixmap(act_pix, QIcon.Mode.Active, QIcon.State.On)
    if selected_color is not None:
        sel_pix = _render_svg_pixmap(name, selected_color, size, trailing_gap, dpr, rtl)
        icon.addPixmap(sel_pix, QIcon.Mode.Selected, QIcon.State.Off)
        icon.addPixmap(sel_pix, QIcon.Mode.Selected, QIcon.State.On)
    if disabled_color is not None:
        dis_pix = _render_svg_pixmap(name, disabled_color, size, trailing_gap, dpr, rtl)
        icon.addPixmap(dis_pix, QIcon.Mode.Disabled, QIcon.State.Off)
        icon.addPixmap(dis_pix, QIcon.Mode.Disabled, QIcon.State.On)
    return icon


def set_button_icon(
    btn: QPushButton,
    icon_name: str,
    color_hex: str,
    *,
    size: int = ICON_MD,
    gap: int = ICON_TEXT_GAP,
    active_color: str | None = None,
    selected_color: str | None = None,
    disabled_color: str | None = None,
) -> None:
    """Attach a crisp HiDPI SVG icon to a QPushButton with explicit icon-to-text gap."""
    effective_gap = max(0, int(gap))
    rtl = btn.layoutDirection() == Qt.LayoutDirection.RightToLeft
    btn.setIcon(
        load_svg_icon(
            icon_name,
            color_hex,
            size,
            trailing_gap=effective_gap,
            active_color=active_color,
            selected_color=selected_color,
            disabled_color=disabled_color,
            rtl=rtl,
        )
    )
    btn.setIconSize(QSize(size + effective_gap, size))


def set_action_icon(
    action: QAction,
    icon_name: str,
    normal_color: str,
    selected_color: str,
    *,
    size: int = ICON_MD,
    disabled_color: str | None = None,
) -> None:
    """Attach a multi-mode QIcon so QMenu hover/selected states keep high contrast."""
    action.setIcon(
        load_svg_icon(
            icon_name,
            normal_color,
            size,
            active_color=selected_color,
            selected_color=selected_color,
            disabled_color=disabled_color,
        )
    )


class AudiowormStyle(QProxyStyle):
    """Subtle style metric tuning for crisp menu and icon alignment on Windows Qt6."""

    def pixelMetric(self, metric, option=None, widget=None) -> int:  # type: ignore[override]
        if metric == QStyle.PixelMetric.PM_SmallIconSize:
            return ICON_MD
        if metric == QStyle.PixelMetric.PM_MenuHMargin:
            return 2
        if metric == QStyle.PixelMetric.PM_MenuVMargin:
            return 4
        if metric == QStyle.PixelMetric.PM_SubMenuOverlap:
            return -2
        if metric == QStyle.PixelMetric.PM_MenuButtonIndicator:
            return 12
        return super().pixelMetric(metric, option, widget)


def install_app_style(app: QApplication) -> AudiowormStyle:
    """Install the shared AudiowormStyle proxy once on the QApplication."""
    existing = getattr(app, "_audioworm_style", None)
    if isinstance(existing, AudiowormStyle):
        return existing
    style = AudiowormStyle(app.style())
    app.setStyle(style)
    app._audioworm_style = style  # type: ignore[attr-defined]
    return style


@lru_cache(maxsize=16)
def _load_logo_pixmap_cached(size: int, dpr: float) -> QPixmap:
    """Render bundled logo.png (matches app icon), logo.ico, or logo.svg fallback."""
    px = max(1, int(round(size * dpr)))
    png_path = assets_dir() / "logo.png"
    if png_path.is_file():
        pix = QPixmap(str(png_path))
        if not pix.isNull():
            scaled = pix.scaled(
                QSize(px, px),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            return scaled
    ico_path = assets_dir() / "logo.ico"
    if ico_path.is_file():
        pix = QIcon(str(ico_path)).pixmap(QSize(size, size), dpr)
        if not pix.isNull():
            return pix
    svg_path = assets_dir() / "logo.svg"
    if svg_path.is_file():
        renderer = QSvgRenderer(str(svg_path))
        pixmap = QPixmap(px, px)
        pixmap.fill(Qt.GlobalColor.transparent)
        pixmap.setDevicePixelRatio(dpr)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
        painter.end()
        return pixmap
    return QPixmap()


def load_logo_pixmap(size: int = 32) -> QPixmap:
    """Render bundled logo smoothly at the active HiDPI scale."""
    return _load_logo_pixmap_cached(int(size), _current_dpr())


@lru_cache(maxsize=1)
def load_app_icon() -> QIcon:
    """Return bundled multi-size logo.ico or fallback to logo.png/SVG."""
    ico_path = assets_dir() / "logo.ico"
    if ico_path.is_file():
        return QIcon(str(ico_path))
    return QIcon(load_logo_pixmap(256))


_SAFE_ICON_NAME_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
_SAFE_COLOR_HEX_RE = re.compile(r"^#[0-9a-f]{6}$")
_SAFE_STROKE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")


def _icon_cache_dir() -> Path:
    from app.core.paths import default_data_dir

    cache_dir = default_data_dir() / "cache" / "icons"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _tinted_icon_qss_url(
    icon_name: str, color_hex: str, *, stroke_width: str | None = None
) -> str:
    """Write a cached tinted SVG icon to app-private cache and return a QSS-safe path."""
    from app.core.security import safe_join

    clean_name = str(icon_name or "").strip().lower()
    if not _SAFE_ICON_NAME_RE.match(clean_name):
        return ""
    norm_hex = str(color_hex or "").strip().lower()
    if not _SAFE_COLOR_HEX_RE.match(norm_hex):
        norm_hex = "#ffffff"
    clean_hex = norm_hex.lstrip("#")
    suffix = ""
    safe_stroke: str | None = None
    if stroke_width is not None:
        sw = str(stroke_width).strip()
        if _SAFE_STROKE_RE.match(sw):
            safe_stroke = sw
            suffix = f"_{sw}"

    svg_path = safe_join(assets_dir(), "icons", f"{clean_name}.svg")
    if not svg_path.is_file():
        return ""
    tinted = svg_path.read_text(encoding="utf-8").replace("currentColor", norm_hex)
    if safe_stroke:
        tinted = tinted.replace('stroke-width="1.75"', f'stroke-width="{safe_stroke}"')

    cache_dir = _icon_cache_dir()
    out_path = safe_join(cache_dir, f"audioworm_{clean_name}_{clean_hex}{suffix}.svg")
    try:
        if out_path.is_file() and out_path.read_text(encoding="utf-8") == tinted:
            return out_path.as_posix()
    except OSError:
        pass
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_dir,
            prefix=".icon_",
            suffix=".svg.tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(tinted)
        os.replace(tmp_path, out_path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return out_path.as_posix()


def chevron_icon_qss_url(color_hex: str) -> str:
    """Write a cached tinted chevron-down SVG to temp and return a QSS-safe file path."""
    return _tinted_icon_qss_url("chevron-down", color_hex)


def check_icon_qss_url(color_hex: str) -> str:
    """Write a cached tinted checkmark SVG for checkbox indicators."""
    return _tinted_icon_qss_url("check", color_hex, stroke_width="2.5")


class _SearchIconPositioner(QObject):
    """Keep a child QLabel search icon optically centered inside a QLineEdit."""

    def __init__(
        self,
        line_edit: QLineEdit,
        icon_label: QLabel,
        *,
        left_inset: int = SEARCH_ICON_LEFT_INSET,
        icon_size: int = ICON_MD,
    ) -> None:
        super().__init__(line_edit)
        self._line_edit = line_edit
        self._icon_label = icon_label
        self._left_inset = int(left_inset)
        self._icon_size = int(icon_size)
        self.reposition()

    def reposition(self) -> None:
        h = self._line_edit.height()
        y = max(0, (h - self._icon_size) // 2)
        if self._line_edit.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            x = max(0, self._line_edit.width() - self._left_inset - self._icon_size)
        else:
            x = self._left_inset
        self._icon_label.setGeometry(x, y, self._icon_size, self._icon_size)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self._line_edit and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.LayoutDirectionChange,
        ):
            self.reposition()
        return False


def apply_search_icon(line_edit: QLineEdit, tokens: ThemeTokens) -> QAction:
    """Attach or re-tint a crisp, optically centered leading search icon inside QLineEdit."""
    line_edit.setObjectName("SearchInput")
    line_edit.setProperty("searchInput", "true")
    icon = load_svg_icon("search", tokens.text_secondary, ICON_MD)

    # Keep _leading_search_action discoverable for accessibility/tests without letting
    # QLineEdit's internal QToolButton squeeze the icon against the left border.
    existing = line_edit.findChild(QAction, "_leading_search_action")
    if existing is None:
        existing = QAction(icon, "Search", line_edit)
        existing.setObjectName("_leading_search_action")
        existing.triggered.connect(line_edit.setFocus)
    else:
        existing.setIcon(icon)
        line_edit.removeAction(existing)

    icon_label = line_edit.findChild(QLabel, "_leading_search_icon_label")
    if icon_label is None:
        icon_label = QLabel(line_edit)
        icon_label.setObjectName("_leading_search_icon_label")
        icon_label.setStyleSheet("background: transparent; border: none; padding: 0px;")
        icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        positioner = _SearchIconPositioner(
            line_edit,
            icon_label,
            left_inset=SEARCH_ICON_LEFT_INSET,
            icon_size=ICON_MD,
        )
        positioner.setObjectName("_leading_search_icon_positioner")
        line_edit.installEventFilter(positioner)
    icon_label.setPixmap(icon.pixmap(ICON_MD, ICON_MD))
    icon_label.raise_()
    positioner = line_edit.findChild(
        _SearchIconPositioner, "_leading_search_icon_positioner"
    )
    if positioner is not None:
        positioner.reposition()
    return existing


def build_stylesheet(t: ThemeTokens) -> str:
    """Generate global QSS from theme tokens with zero hard-coded colors."""
    chevron_url = chevron_icon_qss_url(t.text_secondary)
    check_url = check_icon_qss_url(t.on_brand)
    return f"""
    QWidget {{
        background-color: {t.bg};
        color: {t.text};
        font-family: "{t.font_ui}", "Segoe UI", sans-serif;
        font-size: 14px;
    }}
    QWidget:focus {{
        outline: none;
    }}
    QFrame#Sidebar {{
        background-color: {t.surface};
        border-right: 1px solid {t.divider};
    }}
    QFrame#PlayerBar {{
        background-color: {t.surface};
        border-top: 1px solid {t.divider};
    }}
    QFrame#Card, QFrame#SurfacePanel, QFrame#BookmarkCard {{
        background-color: {t.surface};
        border-radius: {t.radius_md}px;
        border: 1px solid {t.divider};
    }}
    QFrame#Card[clickable="true"]:hover {{
        border-color: {t.brand_500};
    }}
    QFrame#BookmarkCard:hover {{
        border-color: {t.brand_500};
    }}
    QPushButton#BookmarkJumpButton {{
        background-color: transparent;
        color: {t.text};
        border: none;
        text-align: left;
        padding: 0px;
        min-height: 0px;
        max-height: 16777215px;
        font-weight: 600;
    }}
    QPushButton#BookmarkJumpButton:hover {{
        color: {t.brand_text};
    }}
    QFrame#SettingDivider {{
        background-color: {t.divider};
        border: none;
        min-height: 1px;
        max-height: 1px;
    }}
    QFrame#ElevatedPanel, QDialog {{
        background-color: {t.surface_elevated};
        border-radius: {t.radius_md}px;
        border: 1px solid {t.divider};
    }}
    QLabel {{
        background-color: transparent;
    }}
    QLabel#PageTitle {{
        font-size: 28px;
        font-weight: 600;
        color: {t.text};
    }}
    QLabel#SectionTitle {{
        font-size: 20px;
        font-weight: 600;
        color: {t.text};
    }}
    QLabel#BookAuthor {{
        font-size: 15px;
        font-weight: 500;
        color: {t.text_secondary};
    }}
    QLabel#BookMetaText {{
        font-size: 13px;
        color: {t.text_secondary};
    }}
    QLabel#BookMetaBadge {{
        background-color: {t.surface};
        color: {t.text_secondary};
        border: 1px solid {t.divider};
        border-radius: 6px;
        padding: 2px 7px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#Caption {{
        font-size: 12px;
        color: {t.text_secondary};
    }}
    QLabel#ErrorText {{
        font-size: 13px;
        color: {t.error};
    }}
    QPushButton {{
        min-height: {BUTTON_HEIGHT - 2}px;
        max-height: {BUTTON_HEIGHT - 2}px;
        padding: 0px {BUTTON_PADDING_X}px;
        border-radius: {t.radius_sm}px;
        border: 1px solid {t.divider};
        background-color: transparent;
        color: {t.text};
    }}
    QPushButton:hover {{
        background-color: {t.surface_elevated};
    }}
    QPushButton:focus[focusVisible="true"] {{
        border: 2px solid {t.brand_500};
        min-height: {BUTTON_HEIGHT - 4}px;
        max-height: {BUTTON_HEIGHT - 4}px;
        padding: 0px {BUTTON_PADDING_X - 1}px;
    }}
    QPushButton:disabled {{
        color: {t.text_secondary};
    }}
    QPushButton#SectionTabButton {{
        min-height: 36px;
        max-height: 44px;
        padding: 6px 4px 8px 4px;
        border: none;
        border-bottom: 2px solid transparent;
        border-radius: 0px;
        background-color: transparent;
        color: {t.text_secondary};
        font-size: 18px;
        font-weight: 600;
    }}
    QPushButton#SectionTabButton:hover {{
        background-color: transparent;
        color: {t.text};
    }}
    QPushButton#SectionTabButton:checked {{
        background-color: transparent;
        color: {t.text};
        border-bottom: 2px solid {t.brand_500};
    }}
    QPushButton#SectionTabButton:focus {{
        border-top: none;
        border-left: none;
        border-right: none;
    }}
    QPushButton#PrimaryButton {{
        min-height: {BUTTON_HEIGHT}px;
        max-height: {BUTTON_HEIGHT}px;
        padding: 0px {BUTTON_PADDING_X}px;
        border: none;
        border-radius: {t.radius_sm}px;
        background-color: {t.brand_500};
        color: {t.on_brand};
        font-weight: 600;
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: {t.brand_600};
    }}
    QPushButton#PrimaryButton:pressed {{
        background-color: {t.brand_700};
    }}
    QPushButton#PrimaryButton:focus[focusVisible="true"] {{
        border: 2px solid {t.text};
        min-height: {BUTTON_HEIGHT - 4}px;
        max-height: {BUTTON_HEIGHT - 4}px;
        padding: 0px {BUTTON_PADDING_X - 2}px;
    }}
    QPushButton#PrimaryButton:disabled {{
        background-color: {t.divider};
        color: {t.text_secondary};
    }}
    QPushButton#NavButton {{
        text-align: left;
        min-height: {BUTTON_HEIGHT}px;
        max-height: {BUTTON_HEIGHT}px;
        padding: 0px 14px;
        border: none;
        border-radius: {t.radius_sm}px;
        background-color: transparent;
        color: {t.text_secondary};
        font-weight: 500;
    }}
    QPushButton#NavButton:hover {{
        background-color: {t.surface_elevated};
        color: {t.text};
    }}
    QPushButton#NavButton:focus[focusVisible="true"] {{
        border: 2px solid {t.brand_500};
        min-height: {BUTTON_HEIGHT - 4}px;
        max-height: {BUTTON_HEIGHT - 4}px;
        padding: 0px 12px;
    }}
    QPushButton#NavButton[active="true"] {{
        background-color: {t.surface_elevated};
        color: {t.brand_text};
        font-weight: 600;
    }}
    QPushButton#IconButton, QPushButton#ChapterExportButton {{
        min-width: 36px;
        max-width: 36px;
        min-height: 36px;
        max-height: 36px;
        padding: 0px;
        border: none;
        border-radius: 18px;
        background-color: transparent;
    }}
    QPushButton#IconButton:hover, QPushButton#ChapterExportButton:hover {{
        background-color: {t.surface_elevated};
    }}
    QPushButton#IconButton:focus[focusVisible="true"], QPushButton#ChapterExportButton:focus[focusVisible="true"] {{
        border: 2px solid {t.brand_500};
    }}
    QPushButton#IconButton:disabled, QPushButton#ChapterExportButton:disabled {{
        background-color: transparent;
    }}
    QLineEdit, QSpinBox {{
        min-height: 38px;
        padding: 6px 12px;
        border-radius: {t.radius_sm}px;
        border: 1px solid {t.divider};
        background-color: {t.surface};
        color: {t.text};
    }}
    QLineEdit#SearchInput {{
        min-height: 38px;
        max-height: 38px;
        padding: 0px 12px 0px {SEARCH_TEXT_PADDING_LEFT}px;
        border-radius: {t.radius_sm}px;
        border: 1px solid {t.divider};
        background-color: {t.surface};
        color: {t.text};
    }}
    QLineEdit#SearchInput:focus {{
        border: 2px solid {t.brand_500};
        min-height: 36px;
        max-height: 36px;
        padding: 0px 11px 0px {SEARCH_TEXT_PADDING_LEFT - 1}px;
    }}
    QLineEdit#SearchInput QToolButton {{
        border: none;
        background: transparent;
        padding: 0px 4px;
        margin: 0px 2px 0px 0px;
    }}
    QComboBox {{
        min-height: 38px;
        max-height: 38px;
        padding: 0px 42px 0px 14px;
        border-radius: {t.radius_sm}px;
        border: 1px solid {t.divider};
        background-color: {t.surface};
        color: {t.text};
    }}
    QComboBox:focus {{
        border: 2px solid {t.brand_500};
        min-height: 36px;
        max-height: 36px;
        padding: 0px 41px 0px 13px;
    }}
    QComboBox:on {{
        background-color: {t.surface};
        color: {t.text};
    }}
    QComboBox::drop-down {{
        subcontrol-origin: border;
        subcontrol-position: center right;
        right: 12px;
        width: 20px;
        height: 20px;
        border: none;
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{chevron_url}");
        width: 14px;
        height: 14px;
    }}
    QLineEdit:focus, QSpinBox:focus {{
        border: 2px solid {t.brand_500};
    }}
    QComboBox QAbstractItemView {{
        background-color: {t.surface_elevated};
        color: {t.text};
        border: 1px solid {t.divider};
        border-radius: {t.radius_sm}px;
        padding: 4px;
        selection-background-color: {t.brand_500};
        selection-color: {t.on_brand};
        outline: 0;
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 28px;
        padding: 6px 14px;
        border: none;
        border-radius: 4px;
        background-color: transparent;
        color: {t.text};
    }}
    QComboBox QAbstractItemView::item:hover,
    QComboBox QAbstractItemView::item:selected {{
        background-color: {t.brand_500};
        color: {t.on_brand};
    }}
    QProgressBar {{
        border: none;
        border-radius: 2px;
        background-color: {t.divider};
        height: 4px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background-color: {t.brand_500};
        border-radius: 2px;
    }}
    QProgressBar#TranslationProgressBar::chunk {{
        background-color: {t.warning};
        border-radius: 2px;
    }}
    QScrollArea {{
        border: none;
        background-color: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t.divider};
        border-radius: 5px;
        min-height: 28px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
        border: none;
    }}
    QMenu {{
        background-color: {t.surface_elevated};
        color: {t.text};
        border: 1px solid {t.divider};
        border-radius: {t.radius_sm}px;
        padding: 6px;
        icon-size: 16px;
    }}
    QMenu::item {{
        padding: 8px 18px 8px 12px;
        border-radius: 6px;
        min-height: 22px;
        background-color: transparent;
    }}
    QMenu::icon {{
        padding-left: 10px;
        padding-right: 4px;
    }}
    QMenu::indicator {{
        width: 16px;
        height: 16px;
        margin-left: 8px;
    }}
    QMenu::item:selected {{
        background-color: {t.brand_500};
        color: {t.on_brand};
    }}
    QMenu::item:disabled {{
        color: {t.text_secondary};
        background-color: transparent;
    }}
    QMenu::separator {{
        height: 1px;
        background-color: {t.divider};
        margin: 4px 10px;
    }}
    QFrame#CoverBox {{
        background-color: {t.surface_elevated};
        border-radius: {t.radius_md}px;
    }}
    QFrame#CoverBox[hovered="true"] {{
        border: 2px solid {t.brand_500};
    }}
    QLabel#StatusBadge {{
        background-color: {t.surface_elevated};
        color: {t.text};
        border: 1px solid {t.divider};
        border-radius: 6px;
        padding: 3px 7px;
    }}
    QLabel#StatusBadge[generating="true"] {{
        color: {t.brand_text};
        border: 1px solid {t.brand_500};
    }}
    QLabel#CoverDurationBadge {{
        background-color: rgba(14, 18, 16, 205);
        color: #FFFFFF;
        border: none;
        border-radius: 6px;
        padding: 2px 7px;
    }}
    QPushButton#CoverPlayButton {{
        min-width: 48px;
        max-width: 48px;
        min-height: 48px;
        max-height: 48px;
        padding: 0px;
        background-color: {t.brand_500};
        border: none;
        border-radius: 24px;
    }}
    QPushButton#CoverPlayButton:hover {{
        background-color: {t.brand_600};
    }}
    QPushButton#CoverPlayButton:pressed {{
        background-color: {t.brand_700};
    }}
    QPushButton#PlayerPlayButton {{
        min-width: 50px;
        max-width: 50px;
        min-height: 50px;
        max-height: 50px;
        padding: 0px;
        background-color: {t.brand_500};
        border: none;
        border-radius: 25px;
    }}
    QPushButton#PlayerPlayButton:hover {{
        background-color: {t.brand_600};
    }}
    QPushButton#PlayerPlayButton:pressed {{
        background-color: {t.brand_700};
    }}
    QPushButton#PlayerPlayButton:focus {{
        border: none;
        background-color: {t.brand_600};
    }}
    QPushButton#PlayerSkipButton {{
        min-width: 42px;
        max-width: 42px;
        min-height: 42px;
        max-height: 42px;
        padding: 0px;
        border: none;
        border-radius: 21px;
        background-color: transparent;
        color: {t.text};
    }}
    QPushButton#PlayerSkipButton:hover {{
        background-color: {t.surface_elevated};
    }}
    QPushButton#PlayerSkipButton:focus {{
        border: none;
    }}
    QPushButton#PlayerIconButton {{
        min-width: 38px;
        max-width: 38px;
        min-height: 38px;
        max-height: 38px;
        padding: 0px;
        border: none;
        border-radius: 19px;
        background-color: transparent;
        color: {t.text};
    }}
    QPushButton#PlayerIconButton:hover {{
        background-color: {t.surface_elevated};
    }}
    QPushButton#PlayerIconButton[active="true"] {{
        background-color: {t.highlight_bg};
    }}
    QPushButton#PlayerIconButton[active="true"]:hover {{
        background-color: {t.highlight_bg};
    }}
    QPushButton#PlayerIconButton:focus {{
        border: none;
    }}
    QPushButton#PlayerStepButton {{
        min-width: 32px;
        max-width: 32px;
        min-height: 32px;
        max-height: 32px;
        padding: 0px;
        border: none;
        border-radius: 16px;
        background-color: transparent;
        color: {t.text_secondary};
    }}
    QPushButton#PlayerStepButton:hover {{
        background-color: {t.surface_elevated};
        color: {t.text};
    }}
    QPushButton#PlayerStepButton:focus[focusVisible="true"] {{
        border: 2px solid {t.brand_500};
    }}
    QPushButton#SpeedPillButton {{
        min-width: 48px;
        max-width: 58px;
        min-height: 28px;
        max-height: 28px;
        padding: 2px 10px;
        border: none;
        border-radius: 6px;
        background-color: {t.text};
        color: {t.surface};
        font-size: 12px;
        font-weight: 700;
    }}
    QPushButton#SpeedPillButton:hover {{
        background-color: {t.brand_500};
        color: {t.on_brand};
    }}
    QPushButton#SpeedPillButton:focus {{
        border: none;
    }}
    QPushButton#PlayerMetaButton {{
        border: none;
        background-color: transparent;
        text-align: left;
        min-height: 44px;
        max-height: 48px;
        padding: 0px 8px;
        border-radius: {t.radius_sm}px;
    }}
    QPushButton#PlayerMetaButton:hover {{
        background-color: {t.surface_elevated};
    }}
    QPushButton#PlayerMetaButton:focus {{
        border: none;
    }}
    QPushButton#PlayerCoverButton {{
        min-width: 64px;
        max-width: 64px;
        min-height: 64px;
        max-height: 64px;
        padding: 0px;
        border: 1px solid {t.divider};
        border-radius: 10px;
        background-color: transparent;
    }}
    QPushButton#PlayerCoverButton:hover {{
        border-color: {t.brand_500};
        background-color: {t.surface_elevated};
    }}
    QPushButton#PlayerCoverButton:focus[focusVisible="true"] {{
        border: 2px solid {t.brand_500};
    }}
    QSlider {{
        background-color: transparent;
        border: none;
        min-height: 22px;
    }}
    QSlider::groove:horizontal {{
        height: 4px;
        background: {t.divider};
        border: none;
        border-radius: 2px;
    }}
    QSlider::sub-page:horizontal {{
        background: {t.brand_500};
        border: none;
        border-radius: 2px;
    }}
    QSlider::sub-page:horizontal:disabled {{
        background: {t.divider};
    }}
    QSlider::handle:horizontal {{
        width: 10px;
        height: 10px;
        margin: -5px 0;
        border-radius: 7px;
        background: {t.text};
        border: 2px solid {t.brand_500};
    }}
    QSlider::handle:horizontal:disabled {{
        background: {t.text_secondary};
        border: 2px solid transparent;
    }}
    QSlider#SeekSlider {{
        background-color: transparent;
        border: none;
    }}
    QSlider#VolumeSlider {{
        background-color: transparent;
        border: none;
        min-height: 20px;
    }}
    QSlider#VolumeSlider::groove:horizontal {{
        height: 3px;
        background: {t.divider};
        border: none;
        border-radius: 1px;
    }}
    QSlider#VolumeSlider::sub-page:horizontal {{
        background: {t.brand_500};
        border: none;
        border-radius: 1px;
    }}
    QSlider#VolumeSlider::handle:horizontal {{
        width: 11px;
        height: 11px;
        margin: -4px 0;
        border-radius: 5px;
        background: {t.text};
        border: none;
    }}
    QCheckBox {{
        background-color: transparent;
        spacing: 8px;
        color: {t.text};
    }}
    QCheckBox::indicator {{
        width: 18px;
        height: 18px;
        border-radius: 5px;
        border: 1.5px solid {t.text_secondary};
        background-color: {t.surface};
    }}
    QCheckBox::indicator:hover {{
        border-color: {t.brand_500};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t.brand_500};
        border-color: {t.brand_500};
        image: url("{check_url}");
    }}
    QCheckBox::indicator:checked:hover {{
        background-color: {t.brand_600};
        border-color: {t.brand_600};
    }}
    QCheckBox:disabled {{
        color: {t.text_secondary};
    }}
    QCheckBox::indicator:disabled {{
        border-color: {t.divider};
        background-color: {t.bg};
    }}
    QCheckBox::indicator:checked:disabled {{
        background-color: {t.divider};
        border-color: {t.divider};
    }}
    QTableWidget {{
        background-color: {t.surface};
        color: {t.text};
        border: 1px solid {t.divider};
        border-radius: {t.radius_sm}px;
        gridline-color: {t.divider};
    }}
    QHeaderView::section {{
        background-color: {t.surface_elevated};
        color: {t.text_secondary};
        border: none;
        border-bottom: 1px solid {t.divider};
        padding: 8px;
        font-weight: 600;
    }}
    QDialogButtonBox QPushButton:default,
    QMessageBox QPushButton:default,
    QInputDialog QPushButton:default {{
        min-height: 36px;
        padding: 6px 16px;
        border: none;
        border-radius: {t.radius_sm}px;
        background-color: {t.brand_500};
        color: {t.on_brand};
        font-weight: 600;
    }}
    """


def apply_app_palette(app: QApplication, t: ThemeTokens) -> None:
    """Align Qt's QPalette (including Windows 11 combo popup highlight) with ThemeTokens."""
    pal = app.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t.bg))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Base, QColor(t.surface))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t.surface_elevated))
    pal.setColor(QPalette.ColorRole.Text, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Button, QColor(t.surface))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t.brand_500))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t.on_brand))
    app.setPalette(pal)


class WrappingJumpButton(QPushButton):
    """Word-wrapping clickable button that extends vertically rather than widening cards."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        align_top: bool = False,
    ) -> None:
        super().__init__(text, parent)
        self.align_top = bool(align_top)
        v_align = (
            Qt.AlignmentFlag.AlignTop if self.align_top else Qt.AlignmentFlag.AlignVCenter
        )
        self._wrap_flags = (
            int(Qt.AlignmentFlag.AlignLeft)
            | int(v_align)
            | int(Qt.TextFlag.TextWordWrap)
            | int(Qt.TextFlag.TextWrapAnywhere)
        )
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:  # type: ignore[override]
        return True

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        w = max(40, width)
        txt = self.text() or " "
        rect = self.fontMetrics().boundingRect(0, 0, w, 10000, self._wrap_flags, txt)
        return max(self.fontMetrics().lineSpacing(), rect.height() + 2)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        base_w = self.width() if self.width() > 40 else 220
        txt = self.text() or " "
        text_w = self.fontMetrics().horizontalAdvance(txt) + 4
        return QSize(min(base_w, text_w), self.heightForWidth(base_w))

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(48, self.fontMetrics().lineSpacing() + 2)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        del event
        painter = QPainter(self)
        painter.setFont(self.font())
        self.style().drawItemText(
            painter,
            self.rect(),
            self._wrap_flags,
            self.palette(),
            self.isEnabled(),
            self.text(),
            self.foregroundRole(),
        )


def prompt_text_dialog(
    parent: QWidget | None,
    title: str,
    label: str,
    *,
    tokens: ThemeTokens,
    text: str = "",
    placeholder: str = "",
    confirm_label: str = "Save",
    max_length: int | None = None,
) -> tuple[str, bool]:
    """Modal single-line text popup with a filled PrimaryButton CTA."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(400)

    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(12)

    lbl = QLabel(label, dlg)
    lbl.setWordWrap(True)
    layout.addWidget(lbl)

    edit = QLineEdit(text, dlg)
    if max_length is not None and max_length > 0:
        edit.setMaxLength(int(max_length))
    if placeholder:
        edit.setPlaceholderText(placeholder)
    edit.setAccessibleName(label)
    edit.selectAll()
    layout.addWidget(edit)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    if max_length is not None and max_length > 0:
        counter_lbl = QLabel(f"{len(edit.text())} / {max_length}", dlg)
        counter_lbl.setObjectName("Caption")
        edit.textChanged.connect(
            lambda cur, cap=int(max_length), w=counter_lbl: w.setText(f"{len(cur)} / {cap}")
        )
        footer.addWidget(counter_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
    footer.addStretch(1)

    cancel_btn = QPushButton("Cancel", dlg)
    set_button_icon(cancel_btn, "x", tokens.text, size=ICON_MD)
    cancel_btn.clicked.connect(dlg.reject)
    footer.addWidget(cancel_btn)

    ok_btn = QPushButton(confirm_label, dlg)
    ok_btn.setObjectName("PrimaryButton")
    ok_btn.setDefault(True)
    set_button_icon(ok_btn, "check", tokens.on_brand, size=ICON_MD)
    ok_btn.clicked.connect(dlg.accept)
    footer.addWidget(ok_btn)
    layout.addLayout(footer)

    try:
        if dlg.exec() == int(QDialog.DialogCode.Accepted):
            return (edit.text(), True)
        return ("", False)
    finally:
        dlg.deleteLater()


def confirm_dialog(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    tokens: ThemeTokens,
    confirm_label: str = "Confirm",
    cancel_label: str = "Cancel",
) -> bool:
    """Modal confirmation popup with a filled PrimaryButton CTA."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(420)

    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(14)

    lbl = QLabel(message, dlg)
    lbl.setWordWrap(True)
    layout.addWidget(lbl)

    footer = QHBoxLayout()
    footer.setSpacing(10)
    footer.addStretch(1)

    cancel_btn = QPushButton(cancel_label, dlg)
    set_button_icon(cancel_btn, "x", tokens.text, size=ICON_MD)
    cancel_btn.clicked.connect(dlg.reject)
    footer.addWidget(cancel_btn)

    ok_btn = QPushButton(confirm_label, dlg)
    ok_btn.setObjectName("PrimaryButton")
    ok_btn.setDefault(True)
    set_button_icon(ok_btn, "check", tokens.on_brand, size=ICON_MD)
    ok_btn.clicked.connect(dlg.accept)
    footer.addWidget(ok_btn)
    layout.addLayout(footer)

    try:
        return dlg.exec() == int(QDialog.DialogCode.Accepted)
    finally:
        dlg.deleteLater()


def warning_dialog(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    tokens: ThemeTokens,
) -> None:
    """Modal notice/warning popup with a filled PrimaryButton OK CTA."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(380)

    layout = QVBoxLayout(dlg)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(14)

    lbl = QLabel(message, dlg)
    lbl.setWordWrap(True)
    layout.addWidget(lbl)

    footer = QHBoxLayout()
    footer.addStretch(1)
    ok_btn = QPushButton("OK", dlg)
    ok_btn.setObjectName("PrimaryButton")
    ok_btn.setDefault(True)
    set_button_icon(ok_btn, "check", tokens.on_brand, size=ICON_MD)
    ok_btn.clicked.connect(dlg.accept)
    footer.addWidget(ok_btn)
    layout.addLayout(footer)

    try:
        dlg.exec()
    finally:
        dlg.deleteLater()


def fit_dialog_to_screen(
    dialog: QDialog,
    *,
    margin: int = 16,
    center_on_screen: bool = False,
) -> None:
    """Clamp dialog size and position inside available screen geometry above the taskbar."""
    screen = dialog.screen() or QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    if not avail.isValid():
        return

    fg = dialog.frameGeometry()
    g = dialog.geometry()
    frame_w = max(16, fg.width() - g.width()) if fg.isValid() and g.isValid() else 16
    frame_h = max(40, fg.height() - g.height()) if fg.isValid() and g.isValid() else 40

    max_w = max(320, avail.width() - frame_w - margin * 2)
    max_h = max(280, avail.height() - frame_h - margin * 2)

    if dialog.minimumWidth() > max_w:
        dialog.setMinimumWidth(max_w)
    if dialog.minimumHeight() > max_h:
        dialog.setMinimumHeight(max_h)

    target_w = min(dialog.width(), max_w)
    target_h = min(dialog.height(), max_h)
    if target_w != dialog.width() or target_h != dialog.height():
        dialog.resize(target_w, target_h)

    # Re-clamp position so the full window frame stays inside availableGeometry()
    total_w = dialog.width() + frame_w
    total_h = dialog.height() + frame_h
    x = dialog.x()
    y = dialog.y()
    parent = dialog.parentWidget()
    if center_on_screen:
        center = avail.center()
        x = center.x() - total_w // 2
        y = center.y() - total_h // 2
    elif x == 0 and y == 0 and parent is not None:
        center = parent.window().frameGeometry().center()
        x = center.x() - total_w // 2
        y = center.y() - total_h // 2

    min_x = avail.left() + margin
    max_x = max(min_x, avail.right() - total_w - margin + 1)
    min_y = avail.top() + margin
    max_y = max(min_y, avail.bottom() - total_h - margin + 1)
    clamped_x = max(min_x, min(x, max_x))
    clamped_y = max(min_y, min(y, max_y))
    if clamped_x != dialog.x() or clamped_y != dialog.y():
        dialog.move(clamped_x, clamped_y)


def dialog_editor_stylesheet(t: ThemeTokens, dialog_object_name: str) -> str:
    """Shared stylesheet for editor & wizard dialogs (consistent with EditBookDialog)."""
    return (
        f"QDialog#{dialog_object_name} {{ background-color: {t.surface_elevated}; color: {t.text}; }}"
        f"QStackedWidget#WizardStack,"
        f"QScrollArea#EditDialogScroll, QWidget#EditDialogHost,"
        f"QScrollArea#EditDialogScroll > QWidget#qt_scrollarea_viewport,"
        f"QScrollArea#WizardScroll, QWidget#WizardPage,"
        f"QWidget#VoiceConfigPanel, QWidget#VoiceSelectorWidget,"
        f"QWidget#TransparentPanel,"
        f"QScrollArea#WizardScroll > QWidget#qt_scrollarea_viewport {{"
        f"  background: transparent; border: none;"
        f"}}"
        f'QLineEdit[metaInput="true"] {{'
        f"  min-height: 36px; max-height: 36px; padding: 0px 12px;"
        f"}}"
        f"QFrame#Card QComboBox {{"
        f"  background-color: {t.bg}; color: {t.text};"
        f"  border: 1px solid {t.divider}; border-radius: {t.radius_sm}px;"
        f"  min-height: 36px; max-height: 36px; padding: 0px 42px 0px 14px;"
        f"}}"
        f"QFrame#Card QComboBox:hover {{"
        f"  border-color: {t.text_secondary};"
        f"}}"
        f"QFrame#Card QComboBox:focus {{"
        f"  border: 2px solid {t.brand_500}; padding: 0px 41px 0px 13px;"
        f"}}"
        f"QLabel#LanguagePillBadge {{"
        f"  background-color: {t.surface}; color: {t.text_secondary};"
        f"  border: 1px solid {t.divider}; border-radius: 12px;"
        f"  padding: 4px 10px; font-size: 12px; font-weight: 500;"
        f"}}"
        f"QPushButton#FlatLinkButton {{"
        f"  background-color: transparent; color: {t.text_secondary};"
        f"  border: none; padding: 0px; min-height: 20px; max-height: 16777215px;"
        f"  font-size: 12px; font-weight: 600; text-align: left;"
        f"}}"
        f"QPushButton#FlatLinkButton:hover {{"
        f"  color: {t.brand_text}; background-color: transparent;"
        f"}}"
        f"QFrame#SourceOptionCard {{"
        f"  background-color: {t.surface}; border: 1.5px solid {t.divider};"
        f"  border-radius: {t.radius_md}px;"
        f"}}"
        f'QFrame#SourceOptionCard[hovered="true"], QFrame#SourceOptionCard:focus {{'
        f"  background-color: {t.bg}; border: 2px solid {t.brand_500};"
        f"}}"
        f'QFrame#SourceOptionCard[selected="true"] {{'
        f"  background-color: {t.bg}; border: 2px solid {t.brand_500};"
        f"}}"
        f"QFrame#ModeOptionCard {{"
        f"  background-color: {t.surface}; border: 1.5px solid {t.divider};"
        f"  border-radius: {t.radius_md}px;"
        f"}}"
        f'QFrame#ModeOptionCard[hovered="true"], QFrame#ModeOptionCard:focus {{'
        f"  background-color: {t.bg}; border: 1.5px solid {t.brand_500};"
        f"}}"
        f'QFrame#ModeOptionCard[selected="true"] {{'
        f"  background-color: {t.highlight_bg}; border: 2px solid {t.brand_500};"
        f"}}"
        f'QFrame#ModeOptionCard[disabled_card="true"] {{'
        f"  background-color: {t.surface}; border: 1px solid {t.divider};"
        f"}}"
        f"QFrame#DropZoneCard {{"
        f"  background-color: {t.surface}; border: 1.5px dashed {t.divider};"
        f"  border-radius: {t.radius_md}px;"
        f"}}"
        f'QFrame#DropZoneCard[dragging="true"] {{'
        f"  background-color: {t.bg}; border: 2px dashed {t.brand_500};"
        f"}}"
        f"QFrame#ChapterRow {{"
        f"  background-color: {t.surface}; border: 1px solid {t.divider};"
        f"  border-radius: {t.radius_sm}px;"
        f"}}"
        f"QFrame#ChapterRow QLineEdit {{"
        f"  background-color: transparent; border: 1px solid transparent;"
        f"  border-radius: 6px; padding: 4px 8px; min-height: 30px; color: {t.text};"
        f"}}"
        f"QFrame#ChapterRow QLineEdit:hover {{"
        f"  background-color: {t.bg}; border-color: {t.divider};"
        f"}}"
        f"QFrame#ChapterRow QLineEdit:focus {{"
        f"  background-color: {t.bg}; border: 2px solid {t.brand_500};"
        f"}}"
        f"QPushButton#DialogSecondaryButton {{"
        f"  background-color: {t.surface}; color: {t.text}; border: 1px solid {t.divider};"
        f"  border-radius: {t.radius_sm}px; padding: 0px {BUTTON_PADDING_X}px;"
        f"  min-height: {BUTTON_HEIGHT - 2}px; max-height: {BUTTON_HEIGHT - 2}px; font-weight: 500;"
        f"}}"
        f"QPushButton#DialogSecondaryButton:hover {{"
        f"  background-color: {t.bg}; border-color: {t.brand_500};"
        f"}}"
        f'QPushButton#DialogSecondaryButton:focus[focusVisible="true"] {{'
        f"  border: 2px solid {t.brand_500}; padding: 0px {BUTTON_PADDING_X - 1}px;"
        f"  min-height: {BUTTON_HEIGHT - 4}px; max-height: {BUTTON_HEIGHT - 4}px;"
        f"}}"
        f"QPushButton#DialogSecondaryButton:disabled {{"
        f"  color: {t.text_secondary}; border-color: {t.divider};"
        f"}}"
        f"QPushButton#DialogGhostButton {{"
        f"  background-color: transparent; color: {t.text_secondary}; border: 1px solid {t.divider};"
        f"  border-radius: {t.radius_sm}px; padding: 0px {BUTTON_PADDING_X}px;"
        f"  min-height: {BUTTON_HEIGHT - 2}px; max-height: {BUTTON_HEIGHT - 2}px; font-weight: 500;"
        f"}}"
        f"QPushButton#DialogGhostButton:hover {{"
        f"  background-color: {t.surface}; color: {t.text}; border-color: {t.text_secondary};"
        f"}}"
        f'QPushButton#DialogGhostButton:focus[focusVisible="true"] {{'
        f"  border: 2px solid {t.brand_500}; color: {t.text}; padding: 0px {BUTTON_PADDING_X - 1}px;"
        f"  min-height: {BUTTON_HEIGHT - 4}px; max-height: {BUTTON_HEIGHT - 4}px;"
        f"}}"
    )


def ensure_meta_scroll_width(
    scroll: QWidget,
    action_buttons: Sequence[QPushButton],
    *,
    button_spacing: int = 8,
    right_margin: int = 14,
    scrollbar_gutter: int = 16,
    min_width: int = 332,
) -> int:
    """Size a metadata QScrollArea so action buttons and inputs never overlap its scrollbar."""
    buttons_w = 0
    for idx, btn in enumerate(action_buttons):
        btn.ensurePolished()
        if idx > 0:
            buttons_w += button_spacing
        buttons_w += max(btn.sizeHint().width(), btn.minimumSizeHint().width())
    safe_w = max(min_width, buttons_w + right_margin + scrollbar_gutter)
    scroll.setFixedWidth(safe_w)
    return safe_w


class WizardStepper(QWidget):
    """Numbered horizontal stepper header with badges, labels, and connector tracks."""

    def __init__(
        self,
        steps: Sequence[str],
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self._badges: list[QLabel] = []
        self.step_labels: list[QLabel] = []
        self._connectors: list[QFrame] = []
        self._step_titles: list[str] = []

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 2, 0, 2)
        self._row.setSpacing(10)
        self.set_steps(steps, active_idx=0)

    def set_steps(self, steps: Sequence[str], active_idx: int = 0) -> None:
        """Rebuild stepper items only when the step list changes, then highlight active_idx."""
        cleaned = [re.sub(r"^\d+\.?\s*", "", s).strip() or s for s in steps]
        if cleaned == self._step_titles and len(self._badges) == len(cleaned):
            self.set_step(active_idx)
            return
        self._step_titles = cleaned
        while self._row.count():
            item = self._row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._badges.clear()
        self.step_labels.clear()
        self._connectors.clear()

        for idx, clean_title in enumerate(cleaned):
            badge = QLabel(str(idx + 1), self)
            badge.setFixedSize(24, 24)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFont(ui_font(12, semibold=True))
            self._badges.append(badge)
            self._row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

            lbl = QLabel(clean_title, self)
            lbl.setFont(ui_font(13, semibold=True))
            self.step_labels.append(lbl)
            self._row.addWidget(lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            if idx < len(cleaned) - 1:
                line = QFrame(self)
                line.setFixedHeight(2)
                line.setMinimumWidth(28)
                line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self._connectors.append(line)
                self._row.addWidget(line, 1, Qt.AlignmentFlag.AlignVCenter)

        self.set_step(active_idx)

    def set_step(self, active_idx: int) -> None:
        """Highlight active step, mark earlier steps complete, and dim upcoming steps."""
        t = self.tokens
        check_pix = load_svg_icon("check", t.on_brand, 13).pixmap(13, 13)
        for idx, (badge, lbl) in enumerate(
            zip(self._badges, self.step_labels, strict=True)
        ):
            if idx < active_idx:
                badge.setPixmap(check_pix)
                badge.setStyleSheet(
                    f"background-color: {t.brand_500}; color: {t.on_brand};"
                    f" border: none; border-radius: 12px;"
                )
                lbl.setStyleSheet(f"color: {t.text}; font-weight: 600;")
            elif idx == active_idx:
                badge.setPixmap(QPixmap())
                badge.setText(str(idx + 1))
                badge.setStyleSheet(
                    f"background-color: {t.brand_500}; color: {t.on_brand};"
                    f" border: none; border-radius: 12px;"
                )
                lbl.setStyleSheet(f"color: {t.brand_text}; font-weight: 600;")
            else:
                badge.setPixmap(QPixmap())
                badge.setText(str(idx + 1))
                badge.setStyleSheet(
                    f"background-color: {t.surface}; color: {t.text_secondary};"
                    f" border: 1.5px solid {t.divider}; border-radius: 12px;"
                )
                lbl.setStyleSheet(f"color: {t.text_secondary}; font-weight: 500;")

        for idx, line in enumerate(self._connectors):
            color = t.brand_500 if idx < active_idx else t.divider
            line.setStyleSheet(
                f"background-color: {color}; border: none; border-radius: 1px;"
            )


class NoClosedWheelFilter(QObject):
    """Block accidental wheel changes on closed QComboBox/QSlider/QSpinBox controls.

    Open dropdown popups keep full native wheel scrolling. When a control is closed,
    wheel events are forwarded to the nearest ancestor QAbstractScrollArea so scrolling
    pages and side drawers feels seamless.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._forwarding = False

    def _find_scroll_viewport(self, widget: QWidget) -> QWidget | None:
        cur = widget.parentWidget()
        while cur is not None:
            if isinstance(cur, QAbstractScrollArea) and not isinstance(
                cur, QAbstractItemView
            ):
                return cur.viewport()
            cur = cur.parentWidget()
        return None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._forwarding or event.type() != QEvent.Type.Wheel:
            return False
        if not isinstance(event, QWheelEvent) or not isinstance(watched, QWidget):
            return False

        if isinstance(watched, QComboBox):
            try:
                view = watched.view()
                if view is not None and view.isVisible():
                    return False
            except Exception:
                pass
        elif not isinstance(watched, (QSlider, QAbstractSpinBox)):
            return False

        viewport = self._find_scroll_viewport(watched)
        event.ignore()
        if viewport is not None:
            local_pos = QPointF(viewport.mapFromGlobal(event.globalPosition().toPoint()))
            forwarded = QWheelEvent(
                local_pos,
                event.globalPosition(),
                event.pixelDelta(),
                event.angleDelta(),
                event.buttons(),
                event.modifiers(),
                event.phase(),
                event.inverted(),
            )
            self._forwarding = True
            try:
                QCoreApplication.sendEvent(viewport, forwarded)
            finally:
                self._forwarding = False
        return True


def install_wheel_guard(app: QApplication) -> NoClosedWheelFilter:
    """Install a single global NoClosedWheelFilter on the QApplication instance."""
    existing = getattr(app, "_wheel_guard", None)
    if isinstance(existing, NoClosedWheelFilter):
        return existing
    flt = NoClosedWheelFilter(app)
    app.installEventFilter(flt)
    app._wheel_guard = flt  # type: ignore[attr-defined]
    return flt


def set_widget_state(widget: QWidget, prop: str, value: str) -> bool:
    """Update a dynamic QSS property and repolish only when the value changed."""
    if widget.property(prop) == value:
        return False
    widget.setProperty(prop, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    return True


class FocusVisibleFilter(QObject):
    """Show button focus rings only for keyboard navigation (:focus-visible semantics)."""

    _KEYBOARD_REASONS = (
        Qt.FocusReason.TabFocusReason,
        Qt.FocusReason.BacktabFocusReason,
        Qt.FocusReason.ShortcutFocusReason,
    )

    @staticmethod
    def _set_focus_visible(widget: QWidget, visible: bool) -> None:
        set_widget_state(widget, "focusVisible", "true" if visible else "false")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype not in (
            QEvent.Type.FocusIn,
            QEvent.Type.FocusOut,
            QEvent.Type.MouseButtonPress,
        ):
            return False
        if not isinstance(watched, (QAbstractButton, QSlider)):
            return False
        if etype == QEvent.Type.FocusIn and isinstance(event, QFocusEvent):
            self._set_focus_visible(watched, event.reason() in self._KEYBOARD_REASONS)
        else:
            self._set_focus_visible(watched, False)
        return False


def install_focus_visible_filter(app: QApplication) -> FocusVisibleFilter:
    """Install a single global FocusVisibleFilter on the QApplication instance."""
    existing = getattr(app, "_focus_visible_filter", None)
    if isinstance(existing, FocusVisibleFilter):
        return existing
    flt = FocusVisibleFilter(app)
    app.installEventFilter(flt)
    app._focus_visible_filter = flt  # type: ignore[attr-defined]
    return flt


def slider_handle_rect(slider: QSlider) -> QRect:
    """Return the widget-local bounding rect of a QSlider's draggable handle ("pill")."""
    opt = QStyleOptionSlider()
    slider.initStyleOption(opt)
    if slider.underMouse():
        opt.state |= QStyle.StateFlag.State_MouseOver
    return slider.style().subControlRect(
        QStyle.ComplexControl.CC_Slider,
        opt,
        QStyle.SubControl.SC_SliderHandle,
        slider,
    )


class _SliderHandleDoubleClickFilter(QObject):
    """Reset a QSlider to its default value only when double-clicking its handle."""

    def __init__(self, slider: QSlider, default_value: int) -> None:
        super().__init__(slider)
        self._slider = slider
        self._default_value = int(default_value)
        self._swallow_release = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        slider = getattr(self, "_slider", None)
        if slider is None or watched is not slider:
            return False
        etype = event.type()
        if etype == QEvent.Type.MouseButtonDblClick:
            if not isinstance(event, QMouseEvent):
                return False
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            if not self._slider.isEnabled():
                return False
            handle_rect = slider_handle_rect(self._slider)
            if not handle_rect.contains(event.position().toPoint()):
                return False
            self._swallow_release = True
            self._slider.setSliderDown(False)
            self._slider.setValue(self._default_value)
            event.accept()
            return True
        if etype == QEvent.Type.MouseButtonRelease and self._swallow_release:
            if (
                isinstance(event, QMouseEvent)
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._swallow_release = False
                self._slider.setSliderDown(False)
                event.accept()
                return True
        return False


def attach_slider_reset(
    slider: QSlider,
    default_value: int,
    *,
    tooltip: str | None = None,
) -> None:
    """Enable pill-only double-click reset to ``default_value`` on ``slider``."""
    target = max(slider.minimum(), min(slider.maximum(), int(default_value)))
    existing = getattr(slider, "_reset_filter", None)
    if isinstance(existing, _SliderHandleDoubleClickFilter):
        slider.removeEventFilter(existing)
        existing.deleteLater()
    flt = _SliderHandleDoubleClickFilter(slider, target)
    slider.installEventFilter(flt)
    slider._reset_filter = flt  # type: ignore[attr-defined]
    slider.setProperty("reset_default", target)
    if tooltip is not None:
        slider.setToolTip(tooltip)
