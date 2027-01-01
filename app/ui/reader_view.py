"""Synced plain-text Reading Mode view with sentence highlight and click-to-seek."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QContextMenuEvent,
    QFont,
    QMouseEvent,
    QPainter,
    QTextBlockFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.chapters import format_bookmark_location
from app.core.languages import get_language_option
from app.core.player_controller import (
    PlayerController,
    find_segment_at_char,
    find_segment_index_at_ms,
)
from app.core.storage import BOOKMARK_NOTE_MAX_CHARS, BookStorage
from app.ui import strings
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.library_view import (
    CARD_COVER_H,
    CARD_COVER_W,
    CARD_GAP,
    BookCard,
)
from app.ui.theme import (
    DARK_TOKENS,
    ICON_MD,
    ICON_SM,
    ICON_TEXT_GAP,
    LIGHT_TOKENS,
    SEPIA_TOKENS,
    ThemeTokens,
    apply_search_icon,
    chevron_icon_qss_url,
    load_svg_icon,
    prompt_text_dialog,
    set_action_icon,
    set_button_icon,
)

READER_FONT_MIN = 12
READER_FONT_MAX = 40
READER_FONT_DEFAULT = 18
READER_WIDTH_OPTIONS = (("Narrow", 560), ("Medium", 680), ("Wide", 820))
READER_WIDTH_MIN = READER_WIDTH_OPTIONS[0][1]
READER_WIDTH_DEFAULT = READER_WIDTH_OPTIONS[1][1]
READER_WIDTH_MAX = READER_WIDTH_OPTIONS[-1][1]
READER_VIEW_FULL = "full"
READER_VIEW_CHAPTERS = "chapters"


def _compute_reader_column_width(avail_w: int, preset: int) -> int:
    """Compute a responsive reading column width for Narrow/Medium/Wide presets."""
    avail = max(320, int(avail_w))
    max_fit = max(300, avail - 48)
    if preset <= READER_WIDTH_MIN:
        target = max(READER_WIDTH_MIN, min(760, round(avail * 0.55)))
    elif preset >= READER_WIDTH_MAX:
        side_pad = 48 if avail < 900 else 96
        target = min(1600, max(300, avail - side_pad))
    else:
        target = max(720, min(1080, round(avail * 0.74)))
    return min(target, max_fit)


@dataclass(frozen=True)
class _ChapterSpan:
    """Character-offset mapping for a chapter inside the full-book document."""

    chapter_idx: int
    chapter_id: int
    title: str
    block_start: int
    text_start: int
    text_end: int


class _HoverIconButton(QPushButton):
    """Icon button that swaps icon tint on hover for crisp edit/delete affordances."""

    def __init__(
        self,
        icon_name: str,
        idle_color: str,
        hover_color: str,
        size: int = 13,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._idle_icon = load_svg_icon(icon_name, idle_color, size)
        self._hover_icon = load_svg_icon(icon_name, hover_color, size)
        self.setIcon(self._idle_icon)
        self.setIconSize(QSize(size, size))

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self.setIcon(self._hover_icon)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self.setIcon(self._idle_icon)
        super().leaveEvent(event)


class _ElidingLabel(QLabel):
    """Single-line label that elides overflow cleanly with '...' and never clips vertically."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full_text = str(text or "")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # type: ignore[override]
        self._full_text = str(text or "")
        super().setText(self._full_text)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # type: ignore[override]
        fm = self.fontMetrics()
        m = self.contentsMargins()
        h = fm.height() + m.top() + m.bottom() + 2
        w = min(260, fm.horizontalAdvance(self._full_text) + m.left() + m.right() + 2)
        return QSize(max(40, w), max(16, h))

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        fm = self.fontMetrics()
        m = self.contentsMargins()
        return QSize(40, max(16, fm.height() + m.top() + m.bottom() + 2))

    def paintEvent(self, event) -> None:  # type: ignore[override]
        del event
        painter = QPainter(self)
        cr = self.contentsRect()
        fm = self.fontMetrics()
        elided = fm.elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(1, cr.width())
        )
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(
            cr,
            int(
                self.alignment()
                or (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            ),
            elided,
        )


class _ClickableBookmarkCard(QFrame):
    """Clickable bookmark card whose whole surface navigates except child action buttons."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._press_pos: QPoint | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            pos = event.position().toPoint()
            delta = (pos - self._press_pos).manhattanLength()
            self._press_pos = None
            if delta < 12 and self.rect().contains(pos):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ReaderTextEdit(QTextEdit):
    """Read-only plain-text viewer for distraction-free reading and bookmarking."""

    bookmark_requested_at = Signal(int, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
        self._bookmark_icon_color = "#10B981"

    def set_bookmark_icon_color(self, color: str) -> None:
        self._bookmark_icon_color = color

    def build_context_menu(self, pos: QPoint) -> QMenu:
        """Build the text context menu including an Add to bookmark action."""
        menu = self.createStandardContextMenu(pos)
        cursor = self.textCursor()
        if cursor.hasSelection():
            doc_pos = cursor.selectionStart()
            selected = cursor.selectedText().replace("\u2029", "\n")
        else:
            doc_pos = self.cursorForPosition(pos).position()
            selected = ""

        menu.addSeparator()
        act_bm = QAction("Add bookmark", menu)
        set_action_icon(
            act_bm,
            "bookmark",
            self._bookmark_icon_color,
            DARK_TOKENS.on_brand,
            size=ICON_MD,
        )
        act_bm.triggered.connect(
            lambda _=False, p=doc_pos, s=selected: self.bookmark_requested_at.emit(p, s)
        )
        menu.addAction(act_bm)
        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = self.build_context_menu(event.pos())
        menu.exec(event.globalPos())


class ReaderView(QWidget):
    """Reading Mode shelf for readable books plus synced distraction-free plain-text reader."""

    show_player_toggled = Signal(bool)
    fullscreen_toggled = Signal(bool)
    back_requested = Signal()
    translate_requested = Signal(str)
    generate_translation_requested = Signal(str, int)
    export_doc_requested = Signal(str, str, object)
    bookmark_saved = Signal(str)
    bookmarks_changed = Signal(str)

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

        self._book_id: str | None = None
        self._translation_id: int | None = None
        self._chapters: list[dict[str, Any]] = []
        self._current_chapter_idx: int = 0
        self._segments: list[dict[str, Any]] = []
        self._chapter_spans: list[_ChapterSpan] = []
        self._chapter_span_starts: list[int] = []
        self._chapter_segments_cache: dict[int, list[dict[str, Any]]] = {}
        self._active_seg_idx: int = -1
        self._bm_highlight_span: tuple[int, int] | None = None
        self._bm_highlight_timer = QTimer(self)
        self._bm_highlight_timer.setSingleShot(True)
        self._bm_highlight_timer.setInterval(2500)
        self._bm_highlight_timer.timeout.connect(self._clear_bookmark_highlight)
        self._doc_epoch: int = 0
        self._pending_reading_progress: tuple[str, int | None, int, int] | None = None
        self._progress_save_timer = QTimer(self)
        self._progress_save_timer.setSingleShot(True)
        self._progress_save_timer.setInterval(750)
        self._progress_save_timer.timeout.connect(self._flush_reading_progress)
        self._deferred_scroll_pos: int | None = None
        self._deferred_scroll_timer = QTimer(self)
        self._deferred_scroll_timer.setSingleShot(True)
        self._deferred_scroll_timer.setInterval(0)
        self._deferred_scroll_timer.timeout.connect(self._run_deferred_scroll)
        self._surface_palette: tuple[str, str, str] = ("", "", "")
        self._auto_scroll_paused = False
        self._programmatic_scroll = False
        self._shelf_books: list[dict[str, Any]] = []
        self._last_shelf_cols = 0
        self._surface_styled = False
        self._surface_dirty = False
        self._shelf_dirty = False
        self._last_saved_reading_pos: tuple[str, int | None, int, int] | None = None
        self._return_to_book_page = False
        self._book_job_active = False

        # Restore validated reader preferences
        self._font_size = self._load_int_setting(
            "reader_font_size", READER_FONT_DEFAULT, READER_FONT_MIN, READER_FONT_MAX
        )
        self._line_width = self._load_int_setting(
            "reader_width", READER_WIDTH_DEFAULT, READER_WIDTH_MIN, READER_WIDTH_MAX
        )
        saved_rtheme = self.storage.get_setting("reader_theme", "")
        self._reader_theme = (
            saved_rtheme if saved_rtheme in ("light", "sepia", "dark") else tokens.mode
        )
        saved_vmode = self.storage.get_setting("reader_view_mode", READER_VIEW_FULL)
        self._view_mode = (
            saved_vmode
            if saved_vmode in (READER_VIEW_FULL, READER_VIEW_CHAPTERS)
            else READER_VIEW_FULL
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        # Page 0: PDF Bookshelf (Library-style grid filtered to books with PDF/text)
        self.shelf_page = QWidget(self)
        sp_layout = QVBoxLayout(self.shelf_page)
        sp_layout.setContentsMargins(32, 24, 32, 24)
        sp_layout.setSpacing(20)

        shelf_hdr = QHBoxLayout()
        shelf_hdr.setSpacing(12)
        shelf_title = QLabel(strings.NAV_READING_MODE, self.shelf_page)
        shelf_title.setObjectName("PageTitle")
        shelf_hdr.addWidget(shelf_title)
        shelf_hdr.addStretch(1)

        self.shelf_search_input = QLineEdit(self.shelf_page)
        self.shelf_search_input.setPlaceholderText("Search books")
        self.shelf_search_input.setAccessibleName("Search books")
        self.shelf_search_input.setMinimumWidth(240)
        self.shelf_search_input.setMaximumWidth(320)
        self.shelf_search_input.setClearButtonEnabled(True)
        self._shelf_search_timer = QTimer(self)
        self._shelf_search_timer.setSingleShot(True)
        self._shelf_search_timer.setInterval(150)
        self._shelf_search_timer.timeout.connect(self.refresh_shelf)
        self.shelf_search_input.textChanged.connect(self._on_shelf_search_changed)
        shelf_hdr.addWidget(self.shelf_search_input)
        sp_layout.addLayout(shelf_hdr)

        self.shelf_stack = QStackedWidget(self.shelf_page)
        sp_layout.addWidget(self.shelf_stack, 1)

        self.shelf_scroll = QScrollArea(self.shelf_page)
        self.shelf_scroll.setWidgetResizable(True)
        self.shelf_grid_host = QWidget(self.shelf_scroll)
        self.shelf_grid = QGridLayout(self.shelf_grid_host)
        self.shelf_grid.setContentsMargins(0, 4, 0, 24)
        self.shelf_grid.setHorizontalSpacing(CARD_GAP)
        self.shelf_grid.setVerticalSpacing(CARD_GAP)
        self.shelf_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.shelf_scroll.setWidget(self.shelf_grid_host)
        self.shelf_scroll.viewport().installEventFilter(self)
        self.shelf_stack.addWidget(self.shelf_scroll)

        # Empty shelf state (inside shelf_stack so header/search stay consistent)
        self.empty_widget = QWidget(self.shelf_page)
        el = QVBoxLayout(self.empty_widget)
        el.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.setSpacing(10)
        self.empty_icon = QLabel(self.empty_widget)
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.empty_icon)
        self.empty_title = QLabel(strings.READER_EMPTY_TITLE, self.empty_widget)
        self.empty_title.setObjectName("SectionTitle")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.empty_title)
        self.empty_body = QLabel(strings.READER_EMPTY_BODY, self.empty_widget)
        self.empty_body.setObjectName("Caption")
        self.empty_body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_body.setWordWrap(True)
        el.addWidget(self.empty_body)
        self.shelf_stack.addWidget(self.empty_widget)

        self.stack.addWidget(self.shelf_page)

        # Page 1: Reader canvas
        self.canvas = QWidget(self)
        self.canvas.setObjectName("ReaderCanvas")
        cl = QVBoxLayout(self.canvas)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        # Top reading controls bar (Back, Chapters, Bookmarks, and Options)
        self.top_bar_widget = QWidget(self.canvas)
        self.top_bar_widget.setObjectName("ReaderTopBar")
        ctrl_bar = QHBoxLayout(self.top_bar_widget)
        ctrl_bar.setContentsMargins(24, 12, 24, 10)
        ctrl_bar.setSpacing(10)

        self.shelf_btn = QPushButton("Back", self.top_bar_widget)
        self.shelf_btn.setObjectName("ReaderGhostButton")
        self.shelf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shelf_btn.setToolTip("Back to Reading Mode")
        self.shelf_btn.setAccessibleName("Back to Reading Mode")
        self.shelf_btn.clicked.connect(self._on_back_clicked)
        ctrl_bar.addWidget(self.shelf_btn)

        self.chapter_combo = QComboBox(self.top_bar_widget)
        self.chapter_combo.setObjectName("ReaderTopCombo")
        self.chapter_combo.setAccessibleName("Chapter")
        self.chapter_combo.setMinimumWidth(160)
        self.chapter_combo.setMaximumWidth(280)
        self.chapter_combo.currentIndexChanged.connect(self._on_chapter_combo_changed)
        ctrl_bar.addWidget(self.chapter_combo)

        self.trans_progress_box = QWidget(self.top_bar_widget)
        self.trans_progress_box.setObjectName("ReaderBarBadge")
        tp_box_l = QHBoxLayout(self.trans_progress_box)
        tp_box_l.setContentsMargins(8, 3, 10, 3)
        tp_box_l.setSpacing(6)
        self.trans_progress_icon = QLabel(self.trans_progress_box)
        tp_box_l.addWidget(self.trans_progress_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.trans_progress_lbl = QLabel("", self.trans_progress_box)
        self.trans_progress_lbl.setObjectName("ReaderPanelCaption")
        tp_box_l.addWidget(self.trans_progress_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self.trans_progress_box.hide()
        ctrl_bar.addWidget(self.trans_progress_box)

        ctrl_bar.addStretch(1)

        self.bookmarks_btn = QPushButton("Bookmarks", self.top_bar_widget)
        self.bookmarks_btn.setObjectName("ReaderGhostButton")
        self.bookmarks_btn.setCheckable(True)
        self.bookmarks_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bookmarks_btn.setToolTip("View and revisit saved bookmarks")
        self.bookmarks_btn.setAccessibleName("Saved bookmarks")
        self.bookmarks_btn.toggled.connect(self._on_bookmarks_panel_toggled)
        ctrl_bar.addWidget(self.bookmarks_btn)

        self.panel_btn = QPushButton("Options", self.top_bar_widget)
        self.panel_btn.setObjectName("ReaderGhostButton")
        self.panel_btn.setCheckable(True)
        self.panel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.panel_btn.setToolTip("Reading options")
        self.panel_btn.setAccessibleName("Reader options")
        self.panel_btn.toggled.connect(self._on_panel_toggled)
        ctrl_bar.addWidget(self.panel_btn)

        self.fullscreen_btn = QPushButton(self.top_bar_widget)
        self.fullscreen_btn.setObjectName("ReaderIconButton")
        self.fullscreen_btn.setCheckable(True)
        self.fullscreen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fullscreen_btn.setToolTip("Full screen (F11)")
        self.fullscreen_btn.setAccessibleName("Full screen")
        self.fullscreen_btn.toggled.connect(self._on_fullscreen_toggled)
        ctrl_bar.addWidget(self.fullscreen_btn)
        cl.addWidget(self.top_bar_widget)

        # Edge-to-edge reading area + collapsible right-side settings panel
        self.body_row = QHBoxLayout()
        self.body_row.setContentsMargins(0, 0, 0, 0)
        self.body_row.setSpacing(0)

        reader_col = QWidget(self.canvas)
        reader_col.setObjectName("ReaderColumn")
        reader_col.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col_layout = QVBoxLayout(reader_col)
        col_layout.setContentsMargins(0, 0, 0, 0)
        col_layout.setSpacing(0)

        self.chapter_heading_lbl = QLabel("", reader_col)
        self.chapter_heading_lbl.setObjectName("SectionTitle")
        self.chapter_heading_lbl.setWordWrap(True)
        col_layout.addWidget(self.chapter_heading_lbl)

        self.text_edit = ReaderTextEdit(reader_col)
        self.text_edit.bookmark_requested_at.connect(self.add_bookmark_at_offset)
        self.text_edit.verticalScrollBar().valueChanged.connect(self._on_user_scroll)
        col_layout.addWidget(self.text_edit, 1)

        self.body_row.addWidget(reader_col, 1)

        self.settings_panel = QFrame(self.canvas)
        self.settings_panel.setObjectName("ReaderSidePanel")
        self.settings_panel.setFixedWidth(316)
        self.settings_panel.hide()
        panel_outer = QVBoxLayout(self.settings_panel)
        # Keep scrollbar near the drawer's outer edge while leaving generous inner gap.
        panel_outer.setContentsMargins(20, 18, 8, 20)
        panel_outer.setSpacing(12)

        panel_hdr = QLabel("Options", self.settings_panel)
        panel_hdr.setObjectName("ReaderPanelTitle")
        panel_hdr.setContentsMargins(0, 0, 12, 0)
        panel_outer.addWidget(panel_hdr)

        self.options_scroll = QScrollArea(self.settings_panel)
        self.options_scroll.setWidgetResizable(True)
        self.options_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.options_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.options_host = QWidget(self.options_scroll)
        self.options_host.setObjectName("ReaderSideScrollHost")
        panel_layout = QVBoxLayout(self.options_host)
        panel_layout.setContentsMargins(0, 0, 14, 4)
        panel_layout.setSpacing(14)

        def _panel_label(text: str) -> QLabel:
            lbl = QLabel(text, self.options_host)
            lbl.setObjectName("ReaderPanelCaption")
            return lbl

        # Section 1: Reading layout, text size, width, theme, and player
        layout_sec = QVBoxLayout()
        layout_sec.setSpacing(6)
        layout_sec.addWidget(_panel_label("Reading layout"))
        self.view_mode_combo = QComboBox(self.options_host)
        self.view_mode_combo.setObjectName("ReaderPanelCombo")
        self.view_mode_combo.setAccessibleName("Reading layout")
        self.view_mode_combo.setToolTip("Scroll full book or view one chapter at a time")
        self.view_mode_combo.addItem("Full book", READER_VIEW_FULL)
        self.view_mode_combo.addItem("Chapters", READER_VIEW_CHAPTERS)
        vm_idx = self.view_mode_combo.findData(self._view_mode)
        if vm_idx >= 0:
            self.view_mode_combo.setCurrentIndex(vm_idx)
        self.view_mode_combo.currentIndexChanged.connect(self._on_view_mode_changed)
        layout_sec.addWidget(self.view_mode_combo)
        panel_layout.addLayout(layout_sec)

        font_sec = QVBoxLayout()
        font_sec.setSpacing(6)
        font_sec.addWidget(_panel_label("Text size"))
        font_row = QHBoxLayout()
        font_row.setSpacing(8)
        self.font_minus_btn = QPushButton("A-", self.options_host)
        self.font_minus_btn.setObjectName("ReaderPanelButton")
        self.font_minus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.font_minus_btn.setToolTip("Smaller text")
        self.font_minus_btn.setAccessibleName("Decrease font size")
        self.font_minus_btn.clicked.connect(lambda: self._step_font(-2))
        font_row.addWidget(self.font_minus_btn)

        self.font_size_lbl = QLabel(f"{self._font_size} px", self.options_host)
        self.font_size_lbl.setObjectName("ReaderPanelCaption")
        self.font_size_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font_row.addWidget(self.font_size_lbl, 1)

        self.font_plus_btn = QPushButton("A+", self.options_host)
        self.font_plus_btn.setObjectName("ReaderPanelButton")
        self.font_plus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.font_plus_btn.setToolTip("Larger text")
        self.font_plus_btn.setAccessibleName("Increase font size")
        self.font_plus_btn.clicked.connect(lambda: self._step_font(+2))
        font_row.addWidget(self.font_plus_btn)
        font_sec.addLayout(font_row)
        panel_layout.addLayout(font_sec)

        width_sec = QVBoxLayout()
        width_sec.setSpacing(6)
        width_sec.addWidget(_panel_label("Page width"))
        self.width_combo = QComboBox(self.options_host)
        self.width_combo.setObjectName("ReaderPanelCombo")
        self.width_combo.setAccessibleName("Page width")
        for label, w in READER_WIDTH_OPTIONS:
            self.width_combo.addItem(label, w)
        w_idx = self.width_combo.findData(self._line_width)
        if w_idx >= 0:
            self.width_combo.setCurrentIndex(w_idx)
        self.width_combo.currentIndexChanged.connect(self._on_width_changed)
        width_sec.addWidget(self.width_combo)
        panel_layout.addLayout(width_sec)

        theme_sec = QVBoxLayout()
        theme_sec.setSpacing(6)
        theme_sec.addWidget(_panel_label("Theme"))
        self.theme_combo = QComboBox(self.options_host)
        self.theme_combo.setObjectName("ReaderPanelCombo")
        self.theme_combo.setAccessibleName("Reading theme")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Sepia", "sepia")
        self.theme_combo.addItem("Dark", "dark")
        t_idx = self.theme_combo.findData(self._reader_theme)
        if t_idx >= 0:
            self.theme_combo.setCurrentIndex(t_idx)
        self.theme_combo.currentIndexChanged.connect(self._on_reader_theme_changed)
        theme_sec.addWidget(self.theme_combo)
        panel_layout.addLayout(theme_sec)

        audio_sec = QVBoxLayout()
        audio_sec.setSpacing(6)
        audio_hdr = QHBoxLayout()
        audio_hdr.setSpacing(8)
        audio_hdr.addWidget(_panel_label("Audio"))
        audio_hdr.addStretch(1)
        self.audio_status_lbl = QLabel("No audio", self.options_host)
        self.audio_status_lbl.setObjectName("ReaderPanelCaption")
        self.audio_status_lbl.setAccessibleName("Audio status")
        audio_hdr.addWidget(self.audio_status_lbl)
        audio_sec.addLayout(audio_hdr)

        self.show_player_btn = QPushButton("Show player", self.options_host)
        self.show_player_btn.setObjectName("ReaderPanelButton")
        self.show_player_btn.setCheckable(True)
        self.show_player_btn.setChecked(False)
        self.show_player_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_player_btn.setToolTip("Show or hide the bottom audio player")
        self.show_player_btn.setAccessibleName("Show audio player")
        self.show_player_btn.toggled.connect(self._on_show_player_toggled)
        self.show_player_btn.hide()
        audio_sec.addWidget(self.show_player_btn)

        self.gen_audio_btn = QPushButton("Generate audio", self.options_host)
        self.gen_audio_btn.setObjectName("ReaderPanelPrimaryButton")
        self.gen_audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gen_audio_btn.setToolTip("Generate audio for this translation")
        self.gen_audio_btn.setAccessibleName("Generate audio for translation")
        self.gen_audio_btn.clicked.connect(self._on_gen_audio_clicked)
        self.gen_audio_btn.hide()
        audio_sec.addWidget(self.gen_audio_btn)
        panel_layout.addLayout(audio_sec)

        lang_div = QFrame(self.options_host)
        lang_div.setObjectName("ReaderPanelDivider")
        lang_div.setFixedHeight(1)
        panel_layout.addWidget(lang_div)

        # Section 2: Language & translation
        lang_sec = QVBoxLayout()
        lang_sec.setSpacing(6)
        lang_sec.addWidget(_panel_label("Language"))
        self.variant_combo = QComboBox(self.options_host)
        self.variant_combo.setObjectName("ReaderPanelCombo")
        self.variant_combo.setAccessibleName("Reading language version")
        self.variant_combo.setToolTip("Switch language version")
        self.variant_combo.currentIndexChanged.connect(self._on_variant_combo_changed)
        lang_sec.addWidget(self.variant_combo)

        self.translate_btn = QPushButton(strings.ACTION_TRANSLATE, self.options_host)
        self.translate_btn.setObjectName("ReaderPanelButton")
        self.translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate_btn.setToolTip("Translate this book into another language")
        self.translate_btn.setAccessibleName("Translate this book")
        self.translate_btn.clicked.connect(self._on_translate_clicked)
        lang_sec.addWidget(self.translate_btn)
        panel_layout.addLayout(lang_sec)

        export_div = QFrame(self.options_host)
        export_div.setObjectName("ReaderPanelDivider")
        export_div.setFixedHeight(1)
        panel_layout.addWidget(export_div)

        # Section 3: Context-sensitive document export
        export_sec = QVBoxLayout()
        export_sec.setSpacing(8)
        export_sec.addWidget(_panel_label("Export"))

        self.export_original_btn = QPushButton("Export original file", self.options_host)
        self.export_original_btn.setObjectName("ReaderPanelButton")
        self.export_original_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_original_btn.setToolTip("Export the original imported book file")
        self.export_original_btn.setAccessibleName("Export original imported file")
        self.export_original_btn.clicked.connect(lambda: self._emit_export_doc("original"))
        export_sec.addWidget(self.export_original_btn)

        self.export_trans_lbl = QLabel(
            "Select a translation above to export as PDF or EPUB.",
            self.options_host,
        )
        self.export_trans_lbl.setObjectName("ReaderPanelCaption")
        self.export_trans_lbl.setWordWrap(True)
        export_sec.addWidget(self.export_trans_lbl)

        self.export_pdf_btn = QPushButton("Export PDF", self.options_host)
        self.export_pdf_btn.setObjectName("ReaderPanelButton")
        self.export_pdf_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_pdf_btn.setToolTip("Export translated document as PDF")
        self.export_pdf_btn.setAccessibleName("Export translated PDF")
        self.export_pdf_btn.clicked.connect(lambda: self._emit_export_doc("trans_pdf"))
        self.export_pdf_btn.hide()
        export_sec.addWidget(self.export_pdf_btn)

        self.export_epub_btn = QPushButton("Export EPUB", self.options_host)
        self.export_epub_btn.setObjectName("ReaderPanelButton")
        self.export_epub_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_epub_btn.setToolTip("Export translated document as EPUB")
        self.export_epub_btn.setAccessibleName("Export translated EPUB")
        self.export_epub_btn.clicked.connect(lambda: self._emit_export_doc("trans_epub"))
        self.export_epub_btn.hide()
        export_sec.addWidget(self.export_epub_btn)
        panel_layout.addLayout(export_sec)

        panel_layout.addStretch(1)
        self.options_scroll.setWidget(self.options_host)
        panel_outer.addWidget(self.options_scroll, 1)

        self.body_row.addWidget(self.settings_panel)

        self.bookmarks_panel = QFrame(self.canvas)
        self.bookmarks_panel.setObjectName("ReaderSidePanel")
        self.bookmarks_panel.setFixedWidth(316)
        self.bookmarks_panel.hide()
        bm_panel_l = QVBoxLayout(self.bookmarks_panel)
        bm_panel_l.setContentsMargins(16, 16, 8, 16)
        bm_panel_l.setSpacing(12)

        bm_hdr_row = QHBoxLayout()
        bm_hdr_row.setContentsMargins(0, 0, 8, 0)
        bm_hdr_row.setSpacing(8)
        bm_hdr = QLabel("Bookmarks", self.bookmarks_panel)
        bm_hdr.setObjectName("ReaderPanelTitle")
        bm_hdr_row.addWidget(bm_hdr)
        self.bm_count_lbl = QLabel("", self.bookmarks_panel)
        self.bm_count_lbl.setObjectName("ReaderBookmarkCount")
        self.bm_count_lbl.hide()
        bm_hdr_row.addWidget(self.bm_count_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        bm_hdr_row.addStretch(1)
        bm_panel_l.addLayout(bm_hdr_row)

        self.bm_content_stack = QStackedWidget(self.bookmarks_panel)
        self.bm_empty_page = QWidget(self.bm_content_stack)
        self.bm_empty_page.setObjectName("ReaderSideScrollHost")
        bm_empty_l = QVBoxLayout(self.bm_empty_page)
        bm_empty_l.setContentsMargins(0, 4, 12, 0)
        bm_empty_l.setSpacing(6)
        bm_empty_l.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.bm_empty_title = QLabel("No bookmarks yet", self.bm_empty_page)
        self.bm_empty_title.setObjectName("ReaderPanelSubheading")
        self.bm_empty_title.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        bm_empty_l.addWidget(self.bm_empty_title)

        self.bm_empty_lbl = QLabel(
            'Select text, right-click, and choose "Add bookmark".',
            self.bm_empty_page,
        )
        self.bm_empty_lbl.setObjectName("ReaderPanelCaption")
        self.bm_empty_lbl.setWordWrap(True)
        self.bm_empty_lbl.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        bm_empty_l.addWidget(self.bm_empty_lbl)
        bm_empty_l.addStretch(1)
        self.bm_content_stack.addWidget(self.bm_empty_page)

        self.bm_scroll = QScrollArea(self.bm_content_stack)
        self.bm_scroll.setWidgetResizable(True)
        self.bm_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.bm_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bm_list_host = QWidget(self.bm_scroll)
        self.bm_list_host.setObjectName("ReaderSideScrollHost")
        self.bm_list_layout = QVBoxLayout(self.bm_list_host)
        self.bm_list_layout.setContentsMargins(0, 0, 12, 4)
        self.bm_list_layout.setSpacing(10)
        self.bm_list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.bm_scroll.setWidget(self.bm_list_host)
        self.bm_content_stack.addWidget(self.bm_scroll)
        bm_panel_l.addWidget(self.bm_content_stack, 1)

        self.body_row.addWidget(self.bookmarks_panel)
        cl.addLayout(self.body_row, 1)

        # Floating "Jump to current" pill button
        self.jump_btn = QPushButton("Jump to current", self.canvas)
        self.jump_btn.setObjectName("PrimaryButton")
        self.jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.jump_btn.clicked.connect(self._resume_auto_scroll)
        self.jump_btn.hide()

        # Icon-only floating exit control matching ReaderIconButton across the app
        self.exit_fullscreen_btn = QPushButton(self.canvas)
        self.exit_fullscreen_btn.setObjectName("ReaderIconButton")
        self.exit_fullscreen_btn.setFixedSize(36, 36)
        self.exit_fullscreen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.exit_fullscreen_btn.setToolTip("Exit full screen (Esc or F11)")
        self.exit_fullscreen_btn.setAccessibleName("Exit full screen")
        self.exit_fullscreen_btn.clicked.connect(
            lambda: self.fullscreen_btn.setChecked(False)
        )
        self.exit_fullscreen_btn.hide()

        self.stack.addWidget(self.canvas)

        self.controller.book_changed.connect(self._on_controller_book_changed)
        self.controller.chapter_changed.connect(self._on_controller_chapter_changed)
        self.controller.playback_state_changed.connect(self._on_controller_state_changed)
        self.controller.active_segment_changed.connect(self._on_active_segment_changed)

        self._apply_reader_font()
        self.apply_theme(tokens, rerender=False)
        self._sync_font_buttons()

    def _load_int_setting(self, key: str, default: int, lo: int, hi: int) -> int:
        try:
            val = int(self.storage.get_setting(key, str(default)))
        except ValueError:
            val = default
        return max(lo, min(hi, val))

    def _reader_theme_palette(self) -> tuple[str, str, str, str, str]:
        if self._reader_theme == "sepia":
            return (
                self.tokens.sepia_bg,
                self.tokens.sepia_text,
                "#EFE3C6",
                "#DDD0B4",
                "#6E5D45",
            )
        if self._reader_theme == "light":
            return (
                LIGHT_TOKENS.bg,
                LIGHT_TOKENS.text,
                "#FFFFFF",
                "#DCE4E0",
                "#5B6B63",
            )
        return (
            DARK_TOKENS.bg,
            DARK_TOKENS.text,
            "#1B1F1D",
            "#2C3330",
            "#9AA7A1",
        )

    def _reader_brand_on(self) -> str:
        if self._reader_theme == "sepia":
            return SEPIA_TOKENS.on_brand
        if self._reader_theme == "light":
            return LIGHT_TOKENS.on_brand
        return DARK_TOKENS.on_brand

    def _reader_colors(self) -> tuple[str, str]:
        bg, fg, _surf, _div, _sec = self._reader_theme_palette()
        return (bg, fg)

    def apply_theme(self, tokens: ThemeTokens, rerender: bool = True) -> None:
        self.tokens = tokens
        if not self.storage.get_setting("reader_theme", ""):
            self._reader_theme = (
                tokens.mode if tokens.mode in ("light", "sepia", "dark") else "dark"
            )
            idx = self.theme_combo.findData(self._reader_theme)
            if idx >= 0:
                self.theme_combo.blockSignals(True)
                self.theme_combo.setCurrentIndex(idx)
                self.theme_combo.blockSignals(False)
        self.empty_icon.setPixmap(
            load_svg_icon("book-open", tokens.brand_500, 48).pixmap(48, 48)
        )
        apply_search_icon(self.shelf_search_input, tokens)
        if rerender or self._book_id is not None:
            if self.isVisible():
                self._apply_reader_surface()
            else:
                self._surface_dirty = True
        if rerender and self.stack.currentWidget() is self.shelf_page:
            if self.isVisible():
                self.refresh_shelf()
            else:
                self._shelf_dirty = True

    def _apply_reader_font(self) -> None:
        font = QFont(self.tokens.font_reader)
        font.setFamilies(
            [
                self.tokens.font_reader,
                "Cambria",
                "Nirmala UI",
                "Microsoft YaHei",
                "Yu Gothic UI",
                "Malgun Gothic",
                "Segoe UI",
                "serif",
            ]
        )
        font.setPixelSize(self._font_size)
        self.text_edit.setFont(font)
        self.text_edit.document().setDefaultFont(font)

    def _apply_reader_surface(self) -> None:
        self._surface_styled = True
        self._surface_dirty = False
        bg, fg, surf, div, sec = self._reader_theme_palette()
        brand = self.tokens.brand_500
        brand_accent = (
            LIGHT_TOKENS.brand_text
            if self._reader_theme == "light"
            else (
                SEPIA_TOKENS.brand_text
                if self._reader_theme == "sepia"
                else DARK_TOKENS.brand_text
            )
        )
        brand_on = self._reader_brand_on()
        chevron_url = chevron_icon_qss_url(sec)
        self.canvas.setStyleSheet(
            f"QWidget#ReaderCanvas, QWidget#ReaderColumn, QWidget#ReaderTopBar {{"
            f"  background-color: {bg}; color: {fg}; border: none;"
            f"}}"
            f"QWidget#ReaderBarBadge {{ background-color: transparent; }}"
            f"QLabel#SectionTitle {{ background-color: transparent; color: {fg}; }}"
            f"QWidget#ReaderSideScrollHost {{ background-color: {surf}; color: {fg}; }}"
            f"QFrame#ReaderSidePanel QScrollArea {{ background: transparent; border: none; }}"
            f"QFrame#ReaderSidePanel QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px 0px; }}"
            f"QFrame#ReaderSidePanel QScrollBar::handle:vertical {{ background: {div}; border-radius: 3px; min-height: 24px; }}"
            f"QFrame#ReaderSidePanel QScrollBar::add-line:vertical, QFrame#ReaderSidePanel QScrollBar::sub-line:vertical {{ height: 0px; }}"
            f"QPushButton#ReaderGhostButton {{"
            f"  background-color: transparent; color: {fg}; border: none;"
            f"  border-radius: 8px; padding: 0px 12px; min-height: 36px; max-height: 36px; font-weight: 500;"
            f"}}"
            f"QPushButton#ReaderGhostButton:hover {{ background-color: {surf}; }}"
            f"QPushButton#ReaderGhostButton:checked {{ color: {brand_accent}; background-color: {surf}; }}"
            f"QPushButton#ReaderIconButton {{"
            f"  background-color: transparent; color: {fg}; border: none;"
            f"  border-radius: 18px; padding: 0px; min-width: 36px; max-width: 36px; min-height: 36px; max-height: 36px;"
            f"}}"
            f"QPushButton#ReaderIconButton:hover {{ background-color: {surf}; }}"
            f"QPushButton#ReaderIconButton:checked {{ color: {brand_accent}; background-color: {surf}; }}"
            f'QPushButton#ReaderIconButton:focus[focusVisible="true"] {{'
            f"  border: 2px solid {brand};"
            f"}}"
            f"QComboBox#ReaderTopCombo {{"
            f"  background-color: transparent; color: {fg}; border: none;"
            f"  border-radius: 8px; padding: 0px 40px 0px 14px; min-height: 36px; max-height: 36px; font-weight: 500;"
            f"}}"
            f"QComboBox#ReaderTopCombo:hover {{ background-color: {surf}; }}"
            f"QComboBox#ReaderTopCombo:focus {{ border: none; background-color: {surf}; }}"
            f"QFrame#ReaderSidePanel {{ background-color: {surf}; color: {fg}; border: none; border-left: 1px solid {div}; }}"
            f"QLabel#ReaderPanelTitle {{ color: {fg}; font-size: 16px; font-weight: 600; background: transparent; }}"
            f"QLabel#ReaderPanelSubheading {{ color: {fg}; font-size: 13px; font-weight: 600; background: transparent; }}"
            f"QLabel#ReaderPanelCaption {{ color: {sec}; font-size: 12px; font-weight: 500; background: transparent; }}"
            f"QFrame#ReaderSidePanel QStackedWidget {{ background: transparent; border: none; }}"
            f"QFrame#ReaderPanelDivider {{ background-color: {div}; border: none; }}"
            f"QPushButton#ReaderPanelButton {{"
            f"  background-color: {bg}; color: {fg}; border: 1px solid {div};"
            f"  border-radius: 8px; padding: 0px 16px; min-height: 38px; max-height: 38px; font-weight: 500;"
            f"}}"
            f"QPushButton#ReaderPanelButton:hover {{ border-color: {brand}; }}"
            f"QPushButton#ReaderPanelButton:checked {{"
            f"  background-color: {brand}; color: {brand_on}; border-color: {brand}; font-weight: 600;"
            f"}}"
            f"QPushButton#ReaderPanelButton:disabled {{ color: {sec}; }}"
            f"QPushButton#ReaderPanelPrimaryButton {{"
            f"  background-color: {brand}; color: {brand_on}; border: none;"
            f"  border-radius: 8px; padding: 0px 16px; min-height: 40px; max-height: 40px; font-weight: 600;"
            f"}}"
            f"QPushButton#ReaderPanelPrimaryButton:hover {{ background-color: {self.tokens.brand_600}; }}"
            f"QLabel#ReaderBookmarkCount {{ background-color: {div}; color: {sec}; font-size: 11px; font-weight: 600; border-radius: 9px; padding: 2px 7px; }}"
            f"QFrame#ReaderBookmarkCard {{ background-color: {bg}; border: 1px solid {div}; border-radius: 10px; }}"
            f"QFrame#ReaderBookmarkCard:hover {{ border-color: {brand}; }}"
            f"QLabel#ReaderBookmarkTitle {{ color: {fg}; font-size: 13px; font-weight: 600; background: transparent; border: none; padding: 0px; }}"
            f"QLabel#ReaderBookmarkExcerpt {{ color: {sec}; font-size: 12px; font-style: italic; background: transparent; border: none; border-left: 2px solid {brand}; padding: 1px 0px 1px 7px; }}"
            f"QPushButton#ReaderBookmarkJump {{ background: transparent; color: {fg}; border: none; text-align: left; padding: 0px; min-height: 0px; max-height: 16777215px; font-size: 13px; font-weight: 600; }}"
            f"QPushButton#ReaderBookmarkJump:hover {{ color: {brand_accent}; }}"
            f"QPushButton#ReaderBookmarkEdit, QPushButton#ReaderBookmarkDel {{ background: transparent; border: none; padding: 0px; min-width: 32px; max-width: 32px; min-height: 32px; max-height: 32px; border-radius: 8px; }}"
            f"QPushButton#ReaderBookmarkEdit:hover {{ background-color: {div}; }}"
            f"QPushButton#ReaderBookmarkDel:hover {{ background-color: rgba(229, 72, 77, 0.14); }}"
            f"QComboBox#ReaderPanelCombo {{"
            f"  background-color: {bg}; color: {fg}; border: 1px solid {div};"
            f"  border-radius: 8px; padding: 0px 42px 0px 14px; min-height: 38px; max-height: 38px;"
            f"}}"
            f"QComboBox#ReaderPanelCombo:hover, QComboBox#ReaderPanelCombo:focus {{ border-color: {brand}; }}"
            f"QComboBox#ReaderTopCombo::drop-down, QComboBox#ReaderPanelCombo::drop-down {{"
            f"  subcontrol-origin: border; subcontrol-position: center right;"
            f"  right: 12px; width: 20px; height: 20px; border: none; background: transparent;"
            f"}}"
            f"QComboBox#ReaderTopCombo::down-arrow, QComboBox#ReaderPanelCombo::down-arrow {{"
            f'  image: url("{chevron_url}"); width: 14px; height: 14px;'
            f"}}"
            f"QComboBox#ReaderTopCombo QAbstractItemView, QComboBox#ReaderPanelCombo QAbstractItemView {{"
            f"  background-color: {surf}; color: {fg}; border: 1px solid {div};"
            f"  border-radius: 8px; padding: 4px;"
            f"  selection-background-color: {brand}; selection-color: {brand_on}; outline: 0;"
            f"}}"
            f"QComboBox#ReaderTopCombo QAbstractItemView::item, QComboBox#ReaderPanelCombo QAbstractItemView::item {{"
            f"  min-height: 28px; padding: 6px 14px; border: none; border-radius: 4px;"
            f"  background-color: transparent; color: {fg};"
            f"}}"
            f"QComboBox#ReaderTopCombo QAbstractItemView::item:hover, "
            f"QComboBox#ReaderTopCombo QAbstractItemView::item:selected, "
            f"QComboBox#ReaderPanelCombo QAbstractItemView::item:hover, "
            f"QComboBox#ReaderPanelCombo QAbstractItemView::item:selected {{"
            f"  background-color: {brand}; color: {brand_on};"
            f"}}"
            f"QMenu {{ background-color: {surf}; color: {fg}; border: 1px solid {div}; border-radius: 8px; padding: 6px; icon-size: 16px; }}"
            f"QMenu::item {{ padding: 8px 18px 8px 12px; border-radius: 6px; min-height: 22px; background-color: transparent; }}"
            f"QMenu::icon {{ padding-left: 10px; padding-right: 4px; }}"
            f"QMenu::indicator {{ width: 16px; height: 16px; margin-left: 8px; }}"
            f"QMenu::item:selected {{ background-color: {brand}; color: {brand_on}; }}"
            f"QMenu::item:disabled {{ color: {sec}; background: transparent; }}"
            f"QMenu::separator {{ height: 1px; background: {div}; margin: 4px 10px; }}"
        )
        set_button_icon(self.shelf_btn, "chevron-left", fg, size=ICON_MD, gap=ICON_TEXT_GAP)
        set_button_icon(self.translate_btn, "globe", fg, size=ICON_MD, gap=ICON_TEXT_GAP)
        set_button_icon(
            self.bookmarks_btn,
            "bookmark",
            brand if self.bookmarks_btn.isChecked() else fg,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        set_button_icon(
            self.panel_btn,
            "settings",
            brand if self.panel_btn.isChecked() else fg,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        set_button_icon(
            self.gen_audio_btn, "headphones", brand_on, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.trans_progress_icon.setPixmap(
            load_svg_icon("globe", self.tokens.warning, ICON_SM).pixmap(ICON_SM, ICON_SM)
        )
        self.trans_progress_lbl.setStyleSheet(
            f"color: {self.tokens.warning}; font-weight: 600; background: transparent;"
        )
        self._refresh_show_player_icon()
        set_button_icon(
            self.fullscreen_btn,
            "minimize-2" if self.fullscreen_btn.isChecked() else "maximize-2",
            brand if self.fullscreen_btn.isChecked() else fg,
            size=ICON_MD,
            gap=0,
        )
        set_button_icon(
            self.exit_fullscreen_btn,
            "minimize-2",
            fg,
            size=ICON_MD,
            gap=0,
        )
        set_button_icon(
            self.export_pdf_btn, "file-text", fg, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.export_epub_btn, "book-open", fg, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.export_original_btn, "download", fg, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.text_edit.set_bookmark_icon_color(fg)
        self.chapter_heading_lbl.setStyleSheet(
            f"color: {fg}; background-color: transparent; border: none;"
        )

        self._surface_palette = (bg, fg, div)
        self._apply_reader_font()
        self._apply_text_edit_stylesheet()
        self._update_text_margins()
        if self.exit_fullscreen_btn.isVisible():
            self._position_exit_fullscreen_btn()
        self._sync_font_buttons()
        if self._book_id is not None:
            self._refresh_audio_controls()
            self._refresh_bookmarks()
            self._apply_block_formatting()
            self._apply_highlight()

    def _apply_text_edit_stylesheet(self) -> None:
        bg, fg, div = self._surface_palette
        if not bg:
            return
        self.text_edit.setStyleSheet(
            f"QTextEdit {{ background-color: {bg}; color: {fg}; border: none; padding: 0px; "
            f'font-family: "{self.tokens.font_reader}", "Cambria", "Nirmala UI", "Microsoft YaHei", "Yu Gothic UI", "Malgun Gothic", "Segoe UI", serif; '
            f"font-size: {self._font_size}px; }}"
            f"QTextEdit QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px; }}"
            f"QTextEdit QScrollBar::handle:vertical {{ background: {div}; border-radius: 5px; min-height: 36px; }}"
            f"QTextEdit QScrollBar::add-line:vertical, QTextEdit QScrollBar::sub-line:vertical {{ height: 0px; }}"
        )

    def _run_deferred_scroll(self) -> None:
        pos = self._deferred_scroll_pos
        self._deferred_scroll_pos = None
        if pos is not None:
            self._scroll_to_doc_pos(pos)

    def _doc_char_len(self) -> int:
        return max(0, self.text_edit.document().characterCount() - 1)

    def _update_text_margins(self) -> None:
        sb_w = 12
        avail_w = max(320, self.text_edit.width() - sb_w)
        col_w = _compute_reader_column_width(avail_w, self._line_width)
        pad_x = max(24, (avail_w - col_w) // 2)
        pad_top = 12
        if self.exit_fullscreen_btn.isVisible():
            # Keep text clear of the top-right 36 px exit button on ultra-narrow widths
            if pad_x < self.exit_fullscreen_btn.width() + 32:
                pad_top = 54
        prev_guard = self._programmatic_scroll
        self._programmatic_scroll = True
        try:
            self.text_edit.setViewportMargins(pad_x, pad_top, pad_x, 28)
        finally:
            self._programmatic_scroll = prev_guard
        self.chapter_heading_lbl.setContentsMargins(pad_x, 10, pad_x, 4)

    def _sync_font_buttons(self) -> None:
        self.font_minus_btn.setEnabled(self._font_size > READER_FONT_MIN)
        self.font_plus_btn.setEnabled(self._font_size < READER_FONT_MAX)
        self.font_size_lbl.setText(f"{self._font_size} px")
        self.font_minus_btn.setToolTip(f"Smaller text ({self._font_size} px)")
        self.font_plus_btn.setToolTip(f"Larger text ({self._font_size} px)")

    def _on_fullscreen_toggled(self, checked: bool) -> None:
        _, fg, _, _, _ = self._reader_theme_palette()
        self.fullscreen_btn.setToolTip(
            "Exit full screen (F11 or Esc)" if checked else "Full screen reading mode (F11)"
        )
        set_button_icon(
            self.fullscreen_btn,
            "minimize-2" if checked else "maximize-2",
            self.tokens.brand_500 if checked else fg,
            size=ICON_MD,
            gap=0,
        )
        self.fullscreen_toggled.emit(checked)

    def set_fullscreen_state(self, active: bool) -> None:
        """Apply pure-text fullscreen state inside ReaderView without UI chrome."""
        if self.fullscreen_btn.isChecked() != active:
            self.fullscreen_btn.blockSignals(True)
            self.fullscreen_btn.setChecked(active)
            self.fullscreen_btn.blockSignals(False)
        _, fg, _, _, _ = self._reader_theme_palette()
        self.fullscreen_btn.setToolTip(
            "Exit full screen (F11 or Esc)" if active else "Full screen reading mode (F11)"
        )
        set_button_icon(
            self.fullscreen_btn,
            "minimize-2" if active else "maximize-2",
            self.tokens.brand_500 if active else fg,
            size=ICON_MD,
            gap=0,
        )
        self.top_bar_widget.setVisible(not active)
        self.chapter_heading_lbl.setVisible(not active)
        if active:
            self.panel_btn.setChecked(False)
            self.settings_panel.hide()
            self.bookmarks_btn.setChecked(False)
            self.bookmarks_panel.hide()
            self._position_exit_fullscreen_btn()
            self.exit_fullscreen_btn.show()
            self.exit_fullscreen_btn.raise_()
        else:
            self.exit_fullscreen_btn.hide()
        self._update_text_margins()
        QTimer.singleShot(0, self, self._update_text_margins)
        if active:
            QTimer.singleShot(0, self, self._position_exit_fullscreen_btn)

    def _apply_block_formatting(self) -> None:
        cursor = QTextCursor(self.text_edit.document())
        cursor.select(QTextCursor.SelectionType.Document)
        fmt = QTextBlockFormat()
        fmt.setLineHeight(170, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        fmt.setBottomMargin(12)
        cursor.mergeBlockFormat(fmt)

    def _sync_back_button(self) -> None:
        if self._return_to_book_page:
            self.shelf_btn.setText("Back")
            self.shelf_btn.setToolTip("Back to book details")
            self.shelf_btn.setAccessibleName("Back to book details")
        else:
            self.shelf_btn.setText("Back")
            self.shelf_btn.setToolTip("Back to Reading Mode books")
            self.shelf_btn.setAccessibleName("Back to Reading Mode books")

    def _on_back_clicked(self) -> None:
        if self.fullscreen_btn.isChecked():
            self.fullscreen_btn.setChecked(False)
        if self._return_to_book_page:
            self.back_requested.emit()
            return
        self.show_shelf()
        self.back_requested.emit()

    def _open_book_from_shelf(self, book_id: str) -> None:
        self.open_book(book_id, from_book_page=False)

    def show_shelf(self) -> None:
        """Display the Library-like shelf of readable books."""
        if self.stack.currentWidget() is self.canvas:
            self._update_reading_progress_indicator(persist=True)
            self._flush_reading_progress()
        self._clear_bookmark_highlight(repaint=False)
        self._doc_epoch += 1
        self._chapter_segments_cache.clear()
        self._chapter_spans = []
        self._chapter_span_starts = []
        self.text_edit.clear()
        self._return_to_book_page = False
        self._sync_back_button()
        if self.fullscreen_btn.isChecked():
            self.fullscreen_btn.setChecked(False)
        self.panel_btn.setChecked(False)
        self.bookmarks_btn.setChecked(False)
        self.stack.setCurrentWidget(self.shelf_page)
        self.refresh_shelf()
        QTimer.singleShot(0, self._reflow_shelf_if_needed)

    def _shelf_columns(self) -> int:
        vp_w = self.shelf_scroll.viewport().width()
        if vp_w <= 200 and self.width() > 200:
            vp_w = max(320, self.width() - 64)
        avail = max(320, vp_w)
        return max(1, (avail + CARD_GAP) // (CARD_COVER_W + CARD_GAP))

    def _reflow_shelf_if_needed(self) -> None:
        if self.stack.currentWidget() is not self.shelf_page or not self._shelf_books:
            return
        cols = self._shelf_columns()
        if cols == self._last_shelf_cols:
            return
        cards: list[QWidget] = []
        while self.shelf_grid.count():
            item = self.shelf_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                cards.append(w)
        self._last_shelf_cols = cols
        for i, card in enumerate(cards):
            self.shelf_grid.addWidget(card, i // cols, i % cols)

    def _on_shelf_search_changed(self, text: str) -> None:
        if not text or not self.shelf_search_input.hasFocus():
            self._shelf_search_timer.stop()
            self.refresh_shelf()
        else:
            self._shelf_search_timer.start()

    def refresh_shelf(self) -> None:
        query = self.shelf_search_input.text().strip()
        all_books = self.storage.list_books(search=query, sort_by="title")
        self._shelf_books = [b for b in all_books if bool(b.get("has_text"))]

        self.shelf_grid_host.setUpdatesEnabled(False)
        try:
            self._refresh_shelf_cards(query)
        finally:
            self.shelf_grid_host.setUpdatesEnabled(True)

    def _refresh_shelf_cards(self, query: str) -> None:
        while self.shelf_grid.count():
            item = self.shelf_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self._shelf_books:
            self.empty_title.setText(strings.READER_EMPTY_TITLE)
            self.empty_body.setText(
                strings.READER_NO_MATCHES if query else strings.READER_EMPTY_BODY
            )
            self.shelf_stack.setCurrentWidget(self.empty_widget)
            return

        self.shelf_stack.setCurrentWidget(self.shelf_scroll)
        cols = self._shelf_columns()
        self._last_shelf_cols = cols

        all_progress = self.storage.get_all_reading_progress()
        for i, book in enumerate(self._shelf_books):
            bid = str(book["id"])
            cover_file = self.storage.cover_path(bid)
            pix = SHARED_COVER_CACHE.get(
                bid,
                cover_file,
                CARD_COVER_W,
                CARD_COVER_H,
                self.tokens.radius_md,
                self.tokens,
            )
            saved_read = all_progress.get(bid)
            reading_pct = saved_read[1] if saved_read is not None else 0
            card = BookCard(
                book,
                pix,
                self.tokens,
                self.shelf_grid_host,
                show_play_overlay=False,
                show_needs_audio_badge=False,
                reading_mode_card=True,
                reading_progress_pct=reading_pct,
                reading_pill_text="",
            )
            card.open_requested.connect(self._open_book_from_shelf)
            card.translate_requested.connect(self.translate_requested.emit)
            self.shelf_grid.addWidget(card, i // cols, i % cols)

    def _is_controller_on_current_variant(self) -> bool:
        return bool(
            self._book_id
            and self.controller.book_id == self._book_id
            and self.controller.translation_id == self._translation_id
        )

    def _on_translate_clicked(self) -> None:
        if self._book_id:
            self.translate_requested.emit(self._book_id)

    def _emit_export_doc(self, kind: str) -> None:
        if not self._book_id:
            return
        tid = None if kind == "original" else self._translation_id
        self.export_doc_requested.emit(self._book_id, kind, tid)

    def _refresh_export_controls(self) -> None:
        book = self.storage.get_book(self._book_id) if self._book_id else None
        if book is None or not book.get("has_text"):
            self.export_pdf_btn.hide()
            self.export_epub_btn.hide()
            self.export_original_btn.show()
            self.export_original_btn.setEnabled(False)
            self.export_original_btn.setText("Export original file")
            self.export_trans_lbl.setText(
                "If this book is translated, select that language above to export it as PDF or EPUB."
            )
            return

        orig_ext = (
            "epub"
            if (
                str(book.get("source_format") or "").lower() == "epub"
                or str(book.get("source_type") or "") == "epub_tts"
            )
            else "pdf"
        )

        if self._translation_id is not None:
            tr = self.storage.get_translation(self._translation_id)
            lang_label = (
                get_language_option(str(tr["target_language"])).label
                if tr is not None
                else "Translation"
            )
            has_trans_text = any(str(ch.get("text") or "").strip() for ch in self._chapters)
            self.export_original_btn.hide()
            self.export_pdf_btn.show()
            self.export_epub_btn.show()
            self.export_pdf_btn.setEnabled(has_trans_text)
            self.export_epub_btn.setEnabled(has_trans_text)
            self.export_trans_lbl.setText(
                f"Translated document ({lang_label})"
                if has_trans_text
                else f"Translation pending ({lang_label})"
            )
        else:
            self.export_pdf_btn.hide()
            self.export_epub_btn.hide()
            self.export_original_btn.setText(f"Export original (.{orig_ext})")
            self.export_original_btn.setEnabled(True)
            self.export_original_btn.show()
            self.export_trans_lbl.setText(
                "If this book is translated, select that language above to export it as PDF or EPUB."
            )

    def _on_gen_audio_clicked(self) -> None:
        if self._book_id and self._translation_id is not None:
            self.generate_translation_requested.emit(self._book_id, self._translation_id)

    def _on_variant_combo_changed(self) -> None:
        if not self._book_id:
            return
        data = self.variant_combo.currentData()
        tid = int(data) if data is not None else None
        if tid == self._translation_id:
            return
        self.open_book(
            self._book_id,
            chapter_idx=self._current_chapter_idx,
            translation_id=tid,
        )

    def _populate_variant_combo(self, book: dict[str, Any]) -> None:
        orig_opt = get_language_option(str(book.get("language") or "en_us"))
        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        self.variant_combo.addItem(f"Original ({orig_opt.label})", None)
        for t in self.storage.list_book_translations(str(book["id"])):
            t_opt = get_language_option(str(t["target_language"]))
            status = str(t.get("text_status") or "pending")
            label = t_opt.label if status == "ready" else f"{t_opt.label} ({status}...)"
            self.variant_combo.addItem(label, int(t["id"]))
        sel_idx = 0
        if self._translation_id is not None:
            found = self.variant_combo.findData(self._translation_id)
            if found >= 0:
                sel_idx = found
        self.variant_combo.setCurrentIndex(sel_idx)
        self.variant_combo.blockSignals(False)

    def refresh_translation_variants(
        self, book_id: str, *, select_translation_id: int | None = None
    ) -> None:
        """Refresh saved translation dropdown and open text if displaying this book."""
        if self._book_id != book_id:
            return
        book = self.storage.get_book(book_id)
        if book is None:
            return
        target_tid = (
            select_translation_id
            if select_translation_id is not None
            else self._translation_id
        )
        if target_tid is not None and self.storage.get_translation(target_tid) is None:
            target_tid = None
        if target_tid != self._translation_id:
            self.open_book(book_id, self._current_chapter_idx, translation_id=target_tid)
            return
        can_translate = (
            bool(book.get("has_text"))
            and str(book.get("source_type") or "pdf_tts") != "imported_audio"
        )
        self.translate_btn.setVisible(can_translate)
        self._populate_variant_combo(book)
        if self._translation_id is not None:
            self._chapters = self.storage.get_translation_chapters(
                self._translation_id, include_text=True
            )
            self._chapter_segments_cache.clear()
            self._load_reader_document(self._current_chapter_idx)
        self._refresh_audio_controls()
        self._refresh_export_controls()
        self._refresh_bookmarks()

    def update_translation_progress(
        self, book_id: str, translation_id: int, message: str, *, active: bool
    ) -> None:
        """Show or clear an inline amber translation progress badge on the Reader top bar."""
        if self._book_id != book_id:
            return
        if active and message:
            self.trans_progress_lbl.setText(message)
            self.trans_progress_box.show()
        else:
            self.trans_progress_lbl.clear()
            self.trans_progress_box.hide()

    def _on_panel_toggled(self, checked: bool) -> None:
        if checked and self.bookmarks_btn.isChecked():
            self.bookmarks_btn.setChecked(False)
        self.settings_panel.setVisible(checked)
        _, fg, _, _, _ = self._reader_theme_palette()
        color = self.tokens.brand_500 if checked else fg
        set_button_icon(self.panel_btn, "settings", color, size=ICON_MD, gap=ICON_TEXT_GAP)
        QTimer.singleShot(0, self._update_text_margins)

    def _on_bookmarks_panel_toggled(self, checked: bool) -> None:
        if checked and self.panel_btn.isChecked():
            self.panel_btn.setChecked(False)
        self.bookmarks_panel.setVisible(checked)
        if checked:
            self._refresh_bookmarks()
        _, fg, _, _, _ = self._reader_theme_palette()
        color = self.tokens.brand_500 if checked else fg
        set_button_icon(
            self.bookmarks_btn, "bookmark", color, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        QTimer.singleShot(0, self._update_text_margins)

    @staticmethod
    def _format_bookmark_excerpt(raw: str) -> str:
        snippet = " ".join(raw.split())
        if len(snippet) > 72:
            cut = snippet.rfind(" ", 0, 72)
            return snippet[: cut if cut > 24 else 72].strip() + "..."
        return snippet

    def _resolve_spot_at_doc_pos(
        self, doc_pos: int, selected_text: str = ""
    ) -> tuple[int, int, int, str]:
        """Return (chapter_idx, char_offset, position_ms, excerpt) for a document position."""
        doc_len = self._doc_char_len()
        clamped_pos = max(0, min(doc_pos, doc_len))

        if self._view_mode == READER_VIEW_FULL and self._chapter_spans:
            span = self._span_at_doc_pos(clamped_pos)
            if span is not None:
                ch_idx = span.chapter_idx
                ch_id = span.chapter_id
                ch_len = max(0, span.text_end - span.text_start)
                char_offset = max(0, min(clamped_pos - span.text_start, ch_len))
            else:
                ch_idx = self._current_chapter_idx
                ch_id = 0
                char_offset = 0
        else:
            ch_idx = self._current_chapter_idx
            ch_row = next((c for c in self._chapters if int(c["idx"]) == ch_idx), None)
            ch_id = int(ch_row["id"]) if ch_row is not None else 0
            char_offset = clamped_pos

        if selected_text.strip():
            raw_excerpt = selected_text
        else:
            excerpt_cur = QTextCursor(self.text_edit.document())
            excerpt_cur.setPosition(clamped_pos)
            excerpt_cur.setPosition(
                min(doc_len, clamped_pos + 160), QTextCursor.MoveMode.KeepAnchor
            )
            raw_excerpt = excerpt_cur.selectedText().replace("\u2029", "\n")
        excerpt = self._format_bookmark_excerpt(raw_excerpt)

        segs = self._segments_for_chapter(ch_idx, ch_id) if ch_id else []
        seg = find_segment_at_char(segs, char_offset) if segs else None
        pos_ms = int(seg["start_ms"]) if seg is not None else 0
        return (ch_idx, char_offset, pos_ms, excerpt)

    def _current_reading_spot(self) -> tuple[int, int, int, str]:
        """Return (chapter_idx, char_offset, position_ms, excerpt) at top of viewport."""
        doc_pos = self.text_edit.cursorForPosition(QPoint(16, 28)).position()
        return self._resolve_spot_at_doc_pos(doc_pos)

    def _save_bookmark_spot(
        self,
        spot: tuple[int, int, int, str],
        *,
        prompt_note: bool = True,
        note: str | None = None,
    ) -> int | None:
        if not self._book_id or not self._chapters:
            return None
        ch_idx, char_offset, pos_ms, excerpt = spot
        if prompt_note and note is None:
            entered, ok = prompt_text_dialog(
                self,
                "Add bookmark",
                "Note (optional)",
                tokens=self.tokens,
                confirm_label="Save bookmark",
                max_length=BOOKMARK_NOTE_MAX_CHARS,
            )
            if not ok:
                return None
            chosen_note = entered
        else:
            chosen_note = note or ""

        bm_id = self.storage.add_bookmark(
            self._book_id,
            ch_idx,
            pos_ms,
            chosen_note,
            char_offset=char_offset,
            translation_id=self._translation_id,
            excerpt=excerpt,
        )
        self._refresh_bookmarks()
        self.bookmark_saved.emit(self._book_id)
        self.bookmarks_changed.emit(self._book_id)
        return bm_id

    def add_bookmark_at_offset(
        self,
        doc_pos: int,
        selected_text: str = "",
        *,
        prompt_note: bool = True,
        note: str | None = None,
    ) -> int | None:
        """Save a bookmark anchored to a specific text offset or selection."""
        if not self._book_id or not self._chapters:
            return None
        spot = self._resolve_spot_at_doc_pos(doc_pos, selected_text)
        return self._save_bookmark_spot(spot, prompt_note=prompt_note, note=note)

    def add_bookmark_at_current_position(
        self, *, prompt_note: bool = True, note: str | None = None
    ) -> int | None:
        """Save a bookmark at the user's current Reading Mode scroll position."""
        if not self._book_id or not self._chapters:
            return None
        return self._save_bookmark_spot(
            self._current_reading_spot(), prompt_note=prompt_note, note=note
        )

    def edit_bookmark(
        self,
        bookmark_id: int,
        *,
        current_note: str = "",
        new_note: str | None = None,
    ) -> bool:
        """Update a saved bookmark's note and refresh the drawer."""
        if not self._book_id:
            return False
        if new_note is None:
            entered, ok = prompt_text_dialog(
                self,
                "Edit bookmark",
                "Note (optional)",
                tokens=self.tokens,
                text=current_note,
                confirm_label="Save",
                max_length=BOOKMARK_NOTE_MAX_CHARS,
            )
            if not ok:
                return False
            chosen_note = entered
        else:
            chosen_note = new_note
        self.storage.update_bookmark(bookmark_id, chosen_note)
        self._refresh_bookmarks()
        self.bookmarks_changed.emit(self._book_id)
        return True

    def _delete_bookmark(self, bookmark_id: int) -> None:
        if not self._book_id:
            return
        self.storage.delete_bookmark(bookmark_id)
        self._refresh_bookmarks()
        self.bookmarks_changed.emit(self._book_id)

    def _refresh_bookmarks(self) -> None:
        self.bm_list_host.setUpdatesEnabled(False)
        try:
            self._refresh_bookmarks_inner()
        finally:
            self.bm_list_host.setUpdatesEnabled(True)

    def _refresh_bookmarks_inner(self) -> None:
        # Prevent Qt from shifting focus to the Library sidebar button when a focused
        # card action button (e.g. Delete) is hidden and destroyed.
        focus_w = QApplication.focusWidget()
        if focus_w is not None and (
            focus_w is self.bm_list_host or self.bm_list_host.isAncestorOf(focus_w)
        ):
            self.text_edit.setFocus(Qt.FocusReason.OtherFocusReason)

        while self.bm_list_layout.count():
            item = self.bm_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not self._book_id:
            self.bookmarks_btn.setText("Bookmarks")
            self.bm_count_lbl.hide()
            self.bm_empty_title.show()
            self.bm_empty_lbl.show()
            self.bm_content_stack.setCurrentWidget(self.bm_empty_page)
            return

        bookmarks = self.storage.list_bookmarks(self._book_id)
        self.bookmarks_btn.setText(
            f"Bookmarks ({len(bookmarks)})" if bookmarks else "Bookmarks"
        )
        if bookmarks:
            self.bm_count_lbl.setText(str(len(bookmarks)))
            self.bm_count_lbl.show()
        else:
            self.bm_count_lbl.hide()
        if not bookmarks:
            self.bm_empty_title.show()
            self.bm_empty_lbl.show()
            self.bm_content_stack.setCurrentWidget(self.bm_empty_page)
            return

        self.bm_empty_title.hide()
        self.bm_empty_lbl.hide()
        self.bm_content_stack.setCurrentWidget(self.bm_scroll)
        _, fg, _, _, sec = self._reader_theme_palette()
        ch_titles = {
            int(c["idx"]): str(c.get("title") or "").strip() for c in self._chapters
        }
        trans_labels: dict[int, str] = {}
        for tr in self.storage.list_book_translations(self._book_id):
            trans_labels[int(tr["id"])] = get_language_option(
                str(tr["target_language"])
            ).label

        bm_pixmap = load_svg_icon("bookmark", self.tokens.brand_500, ICON_SM).pixmap(
            ICON_SM, ICON_SM
        )
        for bm in bookmarks:
            bm_id = int(bm["id"])
            ch_idx = int(bm["chapter_idx"])
            pos_ms = int(bm.get("position_ms") or 0)
            char_off = int(
                bm.get("char_offset") if bm.get("char_offset") is not None else -1
            )
            bm_tid_raw = bm.get("translation_id")
            bm_tid = int(bm_tid_raw) if bm_tid_raw is not None else None
            note = str(bm.get("note") or "").strip()
            excerpt = str(bm.get("excerpt") or "").strip()

            card = _ClickableBookmarkCard(self.bm_list_host)
            card.setObjectName("ReaderBookmarkCard")
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setToolTip("Go to bookmark")
            card.clicked.connect(lambda data=dict(bm): self.jump_to_bookmark(data))
            cl = QVBoxLayout(card)
            cl.setContentsMargins(12, 10, 10, 8)
            cl.setSpacing(6)

            ch_title = ch_titles.get(ch_idx, "") if bm_tid == self._translation_id else ""
            lang_lbl = trans_labels.get(bm_tid, "") if bm_tid is not None else ""
            ch_label = format_bookmark_location(
                ch_idx,
                chapter_title=ch_title,
                position_ms=pos_ms,
                char_offset=char_off,
                language_label=lang_lbl,
            )

            # Row 1: bookmark icon + single-line elided bookmark text (note, or selected text)
            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 2, 0)
            top_row.setSpacing(8)

            bm_icon = QLabel(card)
            bm_icon.setFixedSize(16, 18)
            bm_icon.setAlignment(
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            )
            bm_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            bm_icon.setPixmap(bm_pixmap)
            top_row.addWidget(bm_icon, 0, Qt.AlignmentFlag.AlignVCenter)

            if note:
                title_text = note
                show_excerpt = bool(excerpt)
            elif excerpt:
                title_text = f"\u201c{excerpt}\u201d"
                show_excerpt = False
            else:
                title_text = (
                    f"Ch. {ch_idx + 1} · {ch_title}"
                    if ch_title
                    else f"Chapter {ch_idx + 1}"
                )
                show_excerpt = False

            title_lbl = _ElidingLabel(title_text, card)
            title_lbl.setObjectName("ReaderBookmarkTitle")
            title_lbl.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            title_lbl.setToolTip(
                f"{title_text}\n{excerpt}\n{ch_label}"
                if (note and excerpt)
                else f"{title_text}\n{ch_label}"
            )
            top_row.addWidget(title_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
            cl.addLayout(top_row)

            # Row 2: selected text excerpt (when a separate bookmark note is present)
            if show_excerpt:
                excerpt_lbl = _ElidingLabel(f"\u201c{excerpt}\u201d", card)
                excerpt_lbl.setObjectName("ReaderBookmarkExcerpt")
                excerpt_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
                excerpt_lbl.setToolTip(excerpt)
                cl.addWidget(excerpt_lbl)

            # Row 3: single-line elided chapter name + anchored edit/delete actions
            footer_row = QHBoxLayout()
            footer_row.setContentsMargins(0, 0, 0, 0)
            footer_row.setSpacing(6)

            loc_lbl = _ElidingLabel(ch_label, card)
            loc_lbl.setObjectName("ReaderPanelCaption")
            loc_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            loc_lbl.setToolTip(ch_label)
            footer_row.addWidget(loc_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

            actions_row = QHBoxLayout()
            actions_row.setContentsMargins(0, 0, 0, 0)
            actions_row.setSpacing(4)

            edit_btn = _HoverIconButton("edit-2", sec, fg, 14, card)
            edit_btn.setObjectName("ReaderBookmarkEdit")
            edit_btn.setFixedSize(32, 32)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.setToolTip("Edit bookmark")
            edit_btn.setAccessibleName("Edit bookmark")
            edit_btn.clicked.connect(
                lambda _=False, bid=bm_id, cur_note=note: self.edit_bookmark(
                    bid, current_note=cur_note
                )
            )
            actions_row.addWidget(edit_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            del_btn = _HoverIconButton("trash-2", sec, self.tokens.error, 14, card)
            del_btn.setObjectName("ReaderBookmarkDel")
            del_btn.setFixedSize(32, 32)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Delete bookmark")
            del_btn.setAccessibleName("Delete bookmark")
            del_btn.clicked.connect(lambda _=False, bid=bm_id: self._delete_bookmark(bid))
            actions_row.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            footer_row.addLayout(actions_row, 0)
            cl.addLayout(footer_row)

            self.bm_list_layout.addWidget(card)

    def _scroll_to_doc_pos(self, doc_pos: int) -> None:
        doc_len = self._doc_char_len()
        clamped = max(0, min(doc_pos, doc_len))
        cursor = QTextCursor(self.text_edit.document())
        cursor.setPosition(clamped)
        rect = self.text_edit.cursorRect(cursor)
        bar = self.text_edit.verticalScrollBar()
        new_val = bar.value() + rect.top() - 48
        self._programmatic_scroll = True
        try:
            bar.setValue(max(bar.minimum(), min(bar.maximum(), new_val)))
        finally:
            self._programmatic_scroll = False

    def jump_to_bookmark(self, bookmark: dict[str, Any]) -> None:
        """Navigate to and scroll directly to a saved bookmark's reading position."""
        bm_book_id = str(bookmark.get("book_id") or self._book_id or "")
        if not bm_book_id:
            return
        raw_tid = bookmark.get("translation_id")
        target_tid = int(raw_tid) if raw_tid is not None else None
        if target_tid is not None and self.storage.get_translation(target_tid) is None:
            target_tid = None
        target_ch = max(0, int(bookmark.get("chapter_idx") or 0))

        switched_doc = False
        if (
            self._book_id != bm_book_id
            or self._translation_id != target_tid
            or self.stack.currentWidget() is not self.canvas
        ):
            self.open_book(bm_book_id, target_ch, translation_id=target_tid)
            switched_doc = True
        if not self._chapters:
            return

        ch = next((c for c in self._chapters if int(c["idx"]) == target_ch), None)
        if ch is None:
            ch = self._chapters[0]
            target_ch = int(ch["idx"])

        raw_char = bookmark.get("char_offset")
        target_char = int(raw_char) if raw_char is not None else -1
        if target_char < 0:
            segs = self._segments_for_chapter(target_ch, int(ch["id"]))
            pos_ms = int(bookmark.get("position_ms") or 0)
            seg_idx = find_segment_index_at_ms(segs, pos_ms) if segs else None
            target_char = int(segs[seg_idx]["char_start"]) if seg_idx is not None else 0

        if self._view_mode == READER_VIEW_FULL and self._chapter_spans:
            span = self._span_for_chapter(target_ch)
            if span is not None:
                doc_pos = max(
                    span.text_start,
                    min(span.text_start + target_char, span.text_end),
                )
                self._set_chapter_header(target_ch, span.title)
                self._segments = self._segments_for_chapter(target_ch, span.chapter_id)
            else:
                doc_pos = 0
        else:
            if self._current_chapter_idx != target_ch:
                self._load_reader_document(target_ch)
                switched_doc = True
            doc_pos = max(0, min(target_char, self._doc_char_len()))

        self._scroll_to_doc_pos(doc_pos)
        if switched_doc:
            self._deferred_scroll_pos = doc_pos
            self._deferred_scroll_timer.start()

        # Highlight the exact bookmarked text span temporarily so it stands out immediately
        raw_excerpt = str(bookmark.get("excerpt") or "").strip()
        needle = raw_excerpt[:-3].strip() if raw_excerpt.endswith("...") else raw_excerpt
        doc_len = self._doc_char_len()
        h_start = max(0, min(doc_pos, doc_len))
        h_end = h_start
        if needle:
            doc_text = self.text_edit.document().toPlainText()
            win_lo = max(0, h_start - 160)
            win_hi = min(len(doc_text), h_start + len(needle) + 160)
            found = doc_text.find(needle, win_lo, win_hi)
            if found >= 0:
                h_start = found
                h_end = min(doc_len, found + len(needle))
            else:
                h_end = min(doc_len, h_start + len(needle))
        if h_end > h_start:
            self._bm_highlight_span = (h_start, h_end)
            self._bm_highlight_timer.start()
        else:
            self._clear_bookmark_highlight(repaint=False)
        self._apply_highlight()

        self._update_reading_progress_indicator(persist=True)
        if self._active_seg_idx >= 0:
            self._auto_scroll_paused = True
            self._position_jump_pill()
            self.jump_btn.show()
            self.jump_btn.raise_()

    def _refresh_show_player_icon(self) -> None:
        _, fg, _, _, _ = self._reader_theme_palette()
        brand_on = self._reader_brand_on()
        color = brand_on if self.show_player_btn.isChecked() else fg
        set_button_icon(
            self.show_player_btn, "volume-2", color, size=ICON_MD, gap=ICON_TEXT_GAP
        )

    def _on_show_player_toggled(self, checked: bool) -> None:
        if self.show_player_btn.isEnabled():
            self.show_player_btn.setText("Hide player" if checked else "Show player")
        self._refresh_show_player_icon()
        self.show_player_toggled.emit(checked)

    def reset_show_player(self) -> None:
        """Reset Show player toggle to off and notify listeners if it was active."""
        if self.show_player_btn.isChecked():
            self.show_player_btn.setChecked(False)
        if self.show_player_btn.isEnabled():
            self.show_player_btn.setText("Show player")
        self._refresh_show_player_icon()

    def set_book_job_active(self, book_id: str, active: bool) -> None:
        """Track whether a translation, queued audio job, or audio generation is active."""
        if self._book_id != book_id:
            return
        active_flag = bool(active)
        if active_flag != self._book_job_active:
            self._book_job_active = active_flag
            self._refresh_audio_controls()

    def _refresh_audio_controls(self) -> None:
        if not self._book_id:
            self._has_ready_audio = False
            self.gen_audio_btn.hide()
            self.audio_status_lbl.setText("No audio")
            self.audio_status_lbl.show()
            if self.show_player_btn.isChecked():
                self.show_player_btn.setChecked(False)
            self.show_player_btn.hide()
            return

        ready = 0
        total = 0
        is_generating = False
        if self._translation_id is not None:
            trans = self.storage.get_translation(self._translation_id)
            ready = int((trans or {}).get("ready_audio_chapters") or 0)
            total = int((trans or {}).get("total_chapters") or 0)
            has_ready = ready > 0
            is_generating = bool(trans and str(trans.get("audio_status")) == "generating")
            can_gen = bool(
                trans
                and (total <= 0 or ready < total)
                and not is_generating
                and not self._book_job_active
                and str(trans.get("text_status")) == "ready"
            )
            self.gen_audio_btn.setText("Resume audio" if has_ready else "Generate audio")
            self.gen_audio_btn.setVisible(can_gen)
        else:
            book = self.storage.get_book(self._book_id)
            ready = int((book or {}).get("ready_chapters") or 0)
            total = int((book or {}).get("total_chapters") or 0)
            has_ready = ready > 0
            is_generating = bool(book and str(book.get("status")) == "generating")
            self.gen_audio_btn.hide()

        self._has_ready_audio = has_ready
        can_toggle_player = has_ready or self.controller.book_id is not None
        if has_ready:
            if self._is_controller_on_current_variant():
                if self.controller.is_playing():
                    status_text = (
                        f"Playing ({ready}/{total} ch)"
                        if total > 0 and ready < total
                        else "Playing"
                    )
                else:
                    status_text = (
                        f"Paused ({ready}/{total} ch)"
                        if total > 0 and ready < total
                        else "Paused"
                    )
            elif total > 0 and ready < total:
                status_text = f"Partial audio ({ready}/{total} ch)"
            else:
                status_text = "Audio ready"
        else:
            status_text = "Generating audio..." if is_generating else "No audio"
        self.audio_status_lbl.setText(status_text)
        self.audio_status_lbl.show()
        if can_toggle_player:
            self.show_player_btn.setEnabled(True)
            self.show_player_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.show_player_btn.setText(
                "Hide player" if self.show_player_btn.isChecked() else "Show player"
            )
            self.show_player_btn.setToolTip("Show or hide the bottom audio player")
            self.show_player_btn.show()
        else:
            if self.show_player_btn.isChecked():
                self.show_player_btn.setChecked(False)
            self.show_player_btn.hide()

    def _on_controller_state_changed(self, _playing: bool) -> None:
        self._refresh_audio_controls()

    def open_book(
        self,
        book_id: str,
        chapter_idx: int | None = None,
        *,
        translation_id: int | None = None,
        from_book_page: bool | None = None,
    ) -> None:
        """Open a PDF or EPUB book (original or saved translation) in Reading Mode."""
        if from_book_page is not None:
            self._return_to_book_page = bool(from_book_page)
        self._sync_back_button()
        book = self.storage.get_book(book_id)
        if book is None or not book.get("has_text"):
            self.show_shelf()
            return

        self._book_id = book_id
        self._book_job_active = False
        self.trans_progress_lbl.clear()
        self.trans_progress_box.hide()
        if self._surface_dirty:
            self._apply_reader_surface()
        trans = (
            self.storage.get_translation(translation_id)
            if translation_id is not None
            else None
        )
        if trans is not None and str(trans["book_id"]) == book_id:
            self._translation_id = int(trans["id"])
            display_lang = str(trans["target_language"])
            self._chapters = self.storage.get_translation_chapters(
                self._translation_id, include_text=True
            )
        else:
            self._translation_id = None
            display_lang = str(book.get("language") or "en_us")
            self._chapters = self.storage.get_chapters(book_id, include_text=True)

        can_translate = (
            bool(book.get("has_text"))
            and str(book.get("source_type") or "pdf_tts") != "imported_audio"
        )
        self.translate_btn.setVisible(can_translate)
        self._populate_variant_combo(book)
        lang_opt = get_language_option(display_lang)
        text_dir = (
            Qt.LayoutDirection.RightToLeft
            if lang_opt.is_rtl
            else Qt.LayoutDirection.LeftToRight
        )
        self.text_edit.setLayoutDirection(text_dir)
        opt = self.text_edit.document().defaultTextOption()
        opt.setTextDirection(text_dir)
        self.text_edit.document().setDefaultTextOption(opt)
        self._chapter_segments_cache.clear()
        self._chapter_spans = []
        if not self._chapters:
            self.show_shelf()
            return

        self.chapter_combo.blockSignals(True)
        self.chapter_combo.clear()
        for ch in self._chapters:
            self.chapter_combo.addItem(
                f"{int(ch['idx']) + 1}. {ch['title']}", int(ch["idx"])
            )
        self.chapter_combo.blockSignals(False)

        if chapter_idx is not None:
            target = chapter_idx
        elif self._is_controller_on_current_variant():
            target = self.controller.current_chapter_idx
        elif self._translation_id is None:
            target = int(book.get("current_chapter") or 0)
        else:
            target = int(self._chapters[0]["idx"])

        self._load_reader_document(target)
        if not self._surface_styled:
            self._apply_reader_surface()
        self._refresh_audio_controls()
        if self._has_ready_audio or self.controller.book_id is not None:
            if not self.show_player_btn.isChecked():
                self.show_player_btn.setChecked(True)
            else:
                self.show_player_btn.setText("Hide player")
                self.show_player_toggled.emit(True)
        else:
            self.reset_show_player()
        self._refresh_export_controls()
        self._refresh_bookmarks()
        self.stack.setCurrentWidget(self.canvas)
        self._update_text_margins()

    def _segments_for_chapter(
        self, chapter_idx: int, chapter_id: int | None = None
    ) -> list[dict[str, Any]]:
        cached = self._chapter_segments_cache.get(chapter_idx)
        if cached:
            return cached
        cid = chapter_id
        if cid is None:
            ch = next((c for c in self._chapters if int(c["idx"]) == chapter_idx), None)
            if ch is None:
                return []
            cid = int(ch["id"])
        segs = (
            self.storage.get_translation_segments(cid)
            if self._translation_id is not None
            else self.storage.get_chapter_segments(cid)
        )
        if segs:
            self._chapter_segments_cache[chapter_idx] = segs
        return segs

    def _span_for_chapter(self, chapter_idx: int) -> _ChapterSpan | None:
        return next((s for s in self._chapter_spans if s.chapter_idx == chapter_idx), None)

    def _span_at_doc_pos(self, doc_pos: int) -> _ChapterSpan | None:
        if not self._chapter_spans:
            return None
        if len(self._chapter_span_starts) != len(self._chapter_spans):
            self._chapter_span_starts = [s.block_start for s in self._chapter_spans]
        idx = bisect_right(self._chapter_span_starts, doc_pos) - 1
        return self._chapter_spans[max(0, idx)]

    def _set_chapter_header(self, chapter_idx: int, title: str) -> None:
        self._current_chapter_idx = chapter_idx
        combo_i = self.chapter_combo.findData(chapter_idx)
        if combo_i >= 0 and self.chapter_combo.currentIndex() != combo_i:
            self.chapter_combo.blockSignals(True)
            self.chapter_combo.setCurrentIndex(combo_i)
            self.chapter_combo.blockSignals(False)
        self.chapter_heading_lbl.setText(title)
        self._update_reading_progress_indicator(persist=False)

    def _flush_reading_progress(self) -> None:
        pending = self._pending_reading_progress
        if pending is None:
            return
        self._pending_reading_progress = None
        bid, tid, ch_idx, pct = pending
        self.storage.save_reading_progress(bid, ch_idx, pct, translation_id=tid)

    def _update_reading_progress_indicator(
        self, *, persist: bool = True, immediate: bool = False
    ) -> None:
        if not self._book_id or not self._chapters:
            return
        total_ch = max(1, len(self._chapters))
        bar = self.text_edit.verticalScrollBar()
        max_val = max(0, bar.maximum())
        if self._view_mode == READER_VIEW_FULL:
            if max_val > 0:
                pct = max(0, min(100, int(round((bar.value() / max_val) * 100))))
            else:
                pct = (
                    int(round(((self._current_chapter_idx + 1) / total_ch) * 100))
                    if total_ch > 1
                    else 0
                )
        else:
            ch_frac = (bar.value() / max_val) if max_val > 0 else 0.0
            pct = max(
                0,
                min(
                    100,
                    int(round(((self._current_chapter_idx + ch_frac) / total_ch) * 100)),
                ),
            )
        if persist:
            key = (self._book_id, self._translation_id, self._current_chapter_idx, pct)
            if max_val == 0 and pct == 0:
                if self._last_saved_reading_pos is not None and (
                    self._last_saved_reading_pos[0] == self._book_id
                    and self._last_saved_reading_pos[1] == self._translation_id
                    and self._last_saved_reading_pos[3] > 0
                ):
                    return
                if key == self._last_saved_reading_pos:
                    return
                existing = self.storage.get_reading_progress(
                    self._book_id, translation_id=self._translation_id
                )
                if existing is not None and existing[1] > 0:
                    self._last_saved_reading_pos = (
                        self._book_id,
                        self._translation_id,
                        existing[0],
                        existing[1],
                    )
                    return
            if key != self._last_saved_reading_pos:
                self._last_saved_reading_pos = key
                self._pending_reading_progress = key
                if immediate:
                    self._progress_save_timer.stop()
                    self._flush_reading_progress()
                else:
                    self._progress_save_timer.start()

    def _build_full_book_text(self) -> tuple[str, list[_ChapterSpan]]:
        parts: list[str] = []
        spans: list[_ChapterSpan] = []
        cursor_len = 0
        for i, ch in enumerate(self._chapters):
            if i > 0:
                sep = "\n\n\n"
                parts.append(sep)
                cursor_len += len(sep)
            ch_idx = int(ch["idx"])
            ch_id = int(ch["id"])
            title = str(ch.get("title") or f"Chapter {ch_idx + 1}").strip()
            raw_text = str(ch.get("text") or "")
            if self._translation_id is not None and not raw_text.strip():
                raw_text = "[Translation pending...]"
            block_start = cursor_len
            if title and not raw_text.lstrip().lower().startswith(title.lower()):
                heading = f"{title}\n\n"
                parts.append(heading)
                cursor_len += len(heading)
            text_start = cursor_len
            parts.append(raw_text)
            cursor_len += len(raw_text)
            spans.append(
                _ChapterSpan(
                    chapter_idx=ch_idx,
                    chapter_id=ch_id,
                    title=title,
                    block_start=block_start,
                    text_start=text_start,
                    text_end=cursor_len,
                )
            )
        return "".join(parts), spans

    def _load_reader_document(self, target_chapter_idx: int) -> None:
        if not self._chapters:
            return
        ch = next((c for c in self._chapters if int(c["idx"]) == target_chapter_idx), None)
        if ch is None:
            ch = self._chapters[0]
        target_idx = int(ch["idx"])

        self._auto_scroll_paused = False
        self.jump_btn.hide()

        self._clear_bookmark_highlight(repaint=False)
        self._doc_epoch += 1
        if self._view_mode == READER_VIEW_FULL:
            full_text, spans = self._build_full_book_text()
            self._chapter_spans = spans
            self._chapter_span_starts = [s.block_start for s in spans]
            self._set_chapter_header(target_idx, str(ch["title"]))
            self._segments = self._segments_for_chapter(target_idx, int(ch["id"]))
            self._programmatic_scroll = True
            try:
                self.text_edit.setPlainText(full_text)
                self._apply_block_formatting()
                self.text_edit.verticalScrollBar().setValue(0)
            finally:
                self._programmatic_scroll = False
        else:
            self._chapter_spans = []
            self._chapter_span_starts = []
            self._set_chapter_header(target_idx, str(ch["title"]))
            self._segments = self._segments_for_chapter(target_idx, int(ch["id"]))
            self._programmatic_scroll = True
            try:
                ch_text = str(ch.get("text") or "")
                if self._translation_id is not None and not ch_text.strip():
                    ch_text = "[Translation pending...]"
                self.text_edit.setPlainText(ch_text)
                self._apply_block_formatting()
                self.text_edit.verticalScrollBar().setValue(0)
            finally:
                self._programmatic_scroll = False

        if self._is_controller_on_current_variant() and (
            self._view_mode == READER_VIEW_FULL
            or self.controller.current_chapter_idx == self._current_chapter_idx
        ):
            self._active_seg_idx = self.controller.active_segment_idx
        else:
            self._active_seg_idx = -1

        self._apply_highlight()
        if (
            self._active_seg_idx >= 0
            and self._is_controller_on_current_variant()
            and self.controller.current_chapter_idx == target_idx
        ):
            self._scroll_to_active_sentence()
        elif self._view_mode == READER_VIEW_FULL and target_idx > 0:
            self._scroll_to_chapter_start(target_idx)
        self._update_reading_progress_indicator(persist=False)

    def _scroll_to_chapter_start(self, chapter_idx: int) -> None:
        span = self._span_for_chapter(chapter_idx)
        if span is None:
            return
        doc_len = self._doc_char_len()
        pos = max(0, min(span.block_start, doc_len))
        cursor = QTextCursor(self.text_edit.document())
        cursor.setPosition(pos)
        rect = self.text_edit.cursorRect(cursor)
        bar = self.text_edit.verticalScrollBar()
        new_val = bar.value() + rect.top() - 8
        self._programmatic_scroll = True
        try:
            bar.setValue(max(bar.minimum(), min(bar.maximum(), new_val)))
        finally:
            self._programmatic_scroll = False

    def show_chapter(self, chapter_idx: int) -> None:
        """Load or scroll to the requested chapter according to the active reading layout."""
        ch = next((c for c in self._chapters if int(c["idx"]) == chapter_idx), None)
        if ch is None and self._chapters:
            ch = self._chapters[0]
        if ch is None:
            return
        target_idx = int(ch["idx"])

        if self._view_mode == READER_VIEW_CHAPTERS or not self._chapter_spans:
            self._load_reader_document(target_idx)
            return

        self._set_chapter_header(target_idx, str(ch["title"]))
        self._segments = self._segments_for_chapter(target_idx, int(ch["id"]))
        self._auto_scroll_paused = False
        self.jump_btn.hide()

        if self._is_controller_on_current_variant():
            self._active_seg_idx = self.controller.active_segment_idx
        else:
            self._active_seg_idx = -1

        self._apply_highlight()
        if (
            self._active_seg_idx >= 0
            and self._is_controller_on_current_variant()
            and self.controller.current_chapter_idx == target_idx
        ):
            self._scroll_to_active_sentence()
        else:
            self._scroll_to_chapter_start(target_idx)

    def _on_controller_book_changed(self, book_id: str) -> None:
        if self.stack.currentWidget() is self.canvas and (
            self._book_id != book_id
            or self._translation_id != self.controller.translation_id
        ):
            self.open_book(book_id, translation_id=self.controller.translation_id)
        elif self._book_id == book_id:
            self._refresh_audio_controls()

    def _on_controller_chapter_changed(self, chapter_idx: int) -> None:
        if self.stack.currentWidget() is not self.canvas:
            return
        if self._is_controller_on_current_variant():
            if not self._chapters:
                if self._book_id is None:
                    return
                self._chapters = (
                    self.storage.get_translation_chapters(
                        self._translation_id, include_text=True
                    )
                    if self._translation_id is not None
                    else self.storage.get_chapters(self._book_id, include_text=True)
                )
            self._chapter_segments_cache.pop(chapter_idx, None)
            self.show_chapter(chapter_idx)

    def _on_active_segment_changed(self, seg_idx: int) -> None:
        if self.stack.currentWidget() is not self.canvas:
            return
        if not self._is_controller_on_current_variant():
            return
        if (
            self._view_mode == READER_VIEW_CHAPTERS
            and self._current_chapter_idx != self.controller.current_chapter_idx
        ):
            return
        self._active_seg_idx = seg_idx
        self._apply_highlight()
        if seg_idx >= 0 and not self._auto_scroll_paused:
            self._scroll_to_active_sentence()

    def _active_audio_chapter_and_offset(self) -> tuple[list[dict[str, Any]], int]:
        if self._view_mode == READER_VIEW_FULL and self._is_controller_on_current_variant():
            playing_ch = self.controller.current_chapter_idx
            span = self._span_for_chapter(playing_ch)
            if span is not None:
                return (
                    self._segments_for_chapter(playing_ch, span.chapter_id),
                    span.text_start,
                )
        span = self._span_for_chapter(self._current_chapter_idx)
        offset = span.text_start if (self._view_mode == READER_VIEW_FULL and span) else 0
        return (self._segments, offset)

    def _clear_bookmark_highlight(self, *, repaint: bool = True) -> None:
        self._bm_highlight_timer.stop()
        if self._bm_highlight_span is None:
            return
        self._bm_highlight_span = None
        if repaint:
            self._apply_highlight()

    def _apply_highlight(self) -> None:
        selections: list[QTextEdit.ExtraSelection] = []
        segs, doc_offset = self._active_audio_chapter_and_offset()
        doc_len = self._doc_char_len()
        if 0 <= self._active_seg_idx < len(segs) and doc_len > 0:
            seg = segs[self._active_seg_idx]
            start = max(0, min(doc_offset + int(seg["char_start"]), doc_len))
            end = max(start, min(doc_offset + int(seg["char_end"]), doc_len))
            cursor = QTextCursor(self.text_edit.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            sel = QTextEdit.ExtraSelection()
            color = QColor(self.tokens.brand_500)
            color.setAlpha(46)  # ~18% opacity per UI guidelines
            sel.format.setBackground(color)
            sel.cursor = cursor
            selections.append(sel)

        if self._bm_highlight_span is not None and doc_len > 0:
            b_start = max(0, min(self._bm_highlight_span[0], doc_len))
            b_end = max(b_start, min(self._bm_highlight_span[1], doc_len))
            if b_end > b_start:
                b_cur = QTextCursor(self.text_edit.document())
                b_cur.setPosition(b_start)
                b_cur.setPosition(b_end, QTextCursor.MoveMode.KeepAnchor)
                b_sel = QTextEdit.ExtraSelection()
                b_color = QColor(self.tokens.brand_500)
                b_color.setAlpha(92)
                b_sel.format.setBackground(b_color)
                b_sel.cursor = b_cur
                selections.append(b_sel)

        self.text_edit.setExtraSelections(selections)

    def _scroll_to_active_sentence(self) -> None:
        segs, doc_offset = self._active_audio_chapter_and_offset()
        if self._active_seg_idx < 0 or self._active_seg_idx >= len(segs):
            return
        seg = segs[self._active_seg_idx]
        doc_len = self._doc_char_len()
        pos = max(0, min(doc_offset + int(seg["char_start"]), doc_len))
        cursor = QTextCursor(self.text_edit.document())
        cursor.setPosition(pos)
        rect = self.text_edit.cursorRect(cursor)
        vp_h = max(1, self.text_edit.viewport().height())
        target_y = int(vp_h * 0.35)
        bar = self.text_edit.verticalScrollBar()
        new_val = bar.value() + (rect.top() - target_y)

        self._programmatic_scroll = True
        try:
            bar.setValue(max(bar.minimum(), min(bar.maximum(), new_val)))
        finally:
            self._programmatic_scroll = False

    def _on_user_scroll(self, _value: int) -> None:
        if self._programmatic_scroll:
            return
        if self._view_mode == READER_VIEW_FULL and self._chapter_spans:
            top_cursor = self.text_edit.cursorForPosition(QPoint(16, 28))
            span = self._span_at_doc_pos(top_cursor.position())
            if span is not None and span.chapter_idx != self._current_chapter_idx:
                self._set_chapter_header(span.chapter_idx, span.title)
                self._segments = self._segments_for_chapter(
                    span.chapter_idx, span.chapter_id
                )
        self._update_reading_progress_indicator(persist=True)
        if self._active_seg_idx >= 0:
            self._auto_scroll_paused = True
            self._position_jump_pill()
            self.jump_btn.show()
            self.jump_btn.raise_()

    def _resume_auto_scroll(self) -> None:
        self._auto_scroll_paused = False
        self.jump_btn.hide()
        if self._view_mode == READER_VIEW_FULL and self._is_controller_on_current_variant():
            playing_ch = self.controller.current_chapter_idx
            span = self._span_for_chapter(playing_ch)
            if span is not None:
                self._segments = self._segments_for_chapter(playing_ch, span.chapter_id)
                self._set_chapter_header(playing_ch, span.title)
        self._scroll_to_active_sentence()

    def _on_chapter_combo_changed(self) -> None:
        ch_idx = self.chapter_combo.currentData()
        if ch_idx is None or not self._book_id:
            return
        idx = int(ch_idx)
        if self._is_controller_on_current_variant():
            ch = next((c for c in self._chapters if int(c["idx"]) == idx), None)
            status_key = "audio_status" if self._translation_id is not None else "status"
            if ch and ch.get(status_key) == "ready":
                self.controller.load_chapter(
                    idx, start_ms=0, autoplay=self.controller.is_playing()
                )
                return
        self.show_chapter(idx)

    def _on_view_mode_changed(self) -> None:
        mode = str(self.view_mode_combo.currentData() or READER_VIEW_FULL)
        if mode not in (READER_VIEW_FULL, READER_VIEW_CHAPTERS):
            mode = READER_VIEW_FULL
        if mode == self._view_mode:
            return
        self._view_mode = mode
        self.storage.set_setting("reader_view_mode", mode)
        if self._book_id and self._chapters:
            self._load_reader_document(self._current_chapter_idx)

    def _step_font(self, delta: int) -> None:
        new_size = max(READER_FONT_MIN, min(READER_FONT_MAX, self._font_size + delta))
        if new_size == self._font_size:
            return
        self._font_size = new_size
        self.storage.set_setting("reader_font_size", str(self._font_size))
        self._apply_reader_font()
        self._apply_text_edit_stylesheet()
        self._update_text_margins()
        if self.exit_fullscreen_btn.isVisible():
            self._position_exit_fullscreen_btn()
        self._sync_font_buttons()
        if self._book_id is not None:
            self._apply_highlight()

    def _on_width_changed(self) -> None:
        w = int(self.width_combo.currentData() or READER_WIDTH_DEFAULT)
        self._line_width = max(READER_WIDTH_MIN, min(READER_WIDTH_MAX, w))
        self.storage.set_setting("reader_width", str(self._line_width))
        self._update_text_margins()
        self._apply_highlight()

    def _on_reader_theme_changed(self) -> None:
        theme = str(self.theme_combo.currentData() or "dark")
        if theme in ("light", "sepia", "dark"):
            self._reader_theme = theme
            self.storage.set_setting("reader_theme", theme)
            self._apply_reader_surface()

    def _position_jump_pill(self) -> None:
        self.jump_btn.adjustSize()
        x = max(16, (self.canvas.width() - self.jump_btn.width()) // 2)
        y = max(56, self.canvas.height() - self.jump_btn.height() - 18)
        self.jump_btn.move(x, y)

    def _position_exit_fullscreen_btn(self) -> None:
        # Match top_bar_widget's 24 px right / 12 px top edge rhythm (clears scrollbar)
        x = max(16, self.canvas.width() - self.exit_fullscreen_btn.width() - 24)
        self.exit_fullscreen_btn.move(x, 12)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self.shelf_scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._reflow_shelf_if_needed()
        return super().eventFilter(watched, event)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if self._progress_save_timer.isActive():
            self._progress_save_timer.stop()
        self._flush_reading_progress()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._surface_dirty:
            self._apply_reader_surface()
        if self._shelf_dirty and self.stack.currentWidget() is self.shelf_page:
            self._shelf_dirty = False
            self.refresh_shelf()
        self._reflow_shelf_if_needed()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self.stack.currentWidget() is self.canvas:
            self._update_text_margins()
        if self.exit_fullscreen_btn.isVisible():
            self._position_exit_fullscreen_btn()
        if self.jump_btn.isVisible():
            self._position_jump_pill()
        self._reflow_shelf_if_needed()
