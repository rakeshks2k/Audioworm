"""Library grid screen with lazy cover cache, search, sort, and empty state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QPainter,
    QPainterPath,
    QPixmap,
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.chapters import format_cover_duration
from app.core.storage import BookStorage
from app.ui import strings
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.cover_cache import rounded_cover_pixmap as _hi_dpi_cover
from app.ui.theme import (
    ICON_MD,
    ICON_TEXT_GAP,
    ThemeTokens,
    apply_search_icon,
    confirm_dialog,
    load_svg_icon,
    set_action_icon,
    set_button_icon,
    ui_font,
)

CARD_COVER_W = 180
CARD_COVER_H = 180
CARD_GAP = 24
CARD_PLAY_BTN_SIZE = 48


class _CoverProgressOverlay(QWidget):
    """Rounded bottom-edge progress strip drawn directly over the bottom of cover art."""

    def __init__(
        self, tokens: ThemeTokens, radius: int, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._radius = radius
        self._pct = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_progress(self, pct: int, tokens: ThemeTokens | None = None) -> None:
        if tokens is not None:
            self._tokens = tokens
        clamped = max(0, min(100, int(pct)))
        if clamped != self._pct:
            self._pct = clamped
            self.update()
        self.setVisible(self._pct > 0)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        if self._pct <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, self.width(), self.height(), self._radius, self._radius)
        painter.setClipPath(clip)

        bar_h = 5
        y = max(0, self.height() - bar_h)
        painter.fillRect(0, y, self.width(), bar_h, QColor(10, 14, 12, 215))
        fill_w = max(2, int(round(self.width() * (self._pct / 100.0))))
        painter.fillRect(0, y, fill_w, bar_h, QColor(self._tokens.brand_500))
        painter.end()


def rounded_cover_pixmap(
    cover_path: Path, width: int, height: int, radius: int, tokens: ThemeTokens
) -> QPixmap:
    """Load local JPEG cover with center-fill crop, rounded corners, and HiDPI scaling."""
    return _hi_dpi_cover(cover_path, width, height, radius, tokens)


class BookCard(QFrame):
    """Single 1:1 square cover card with hover play overlay and context menu."""

    open_requested = Signal(str)
    play_requested = Signal(str)
    translate_requested = Signal(str)
    regenerate_requested = Signal(str)
    edit_requested = Signal(str)
    change_cover_requested = Signal(str)
    remove_requested = Signal(str)

    def __init__(
        self,
        book: dict[str, Any],
        cover_pixmap: QPixmap,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
        *,
        show_play_overlay: bool = True,
        show_needs_audio_badge: bool = True,
        reading_mode_card: bool = False,
        reading_progress_pct: int = 0,
        reading_pill_text: str = "",
        is_playing: bool = False,
    ) -> None:
        super().__init__(parent)
        self.book = book
        self.book_id = str(book["id"])
        self._tokens = tokens
        self._show_play_overlay = show_play_overlay
        self._show_needs_audio_badge = show_needs_audio_badge
        self._reading_mode_card = reading_mode_card
        self._reading_progress_pct = max(0, min(100, int(reading_progress_pct)))
        self._reading_pill_text = str(reading_pill_text or "").strip()
        self._is_playing = bool(is_playing)
        self._left_pressed = False
        self.setFixedWidth(CARD_COVER_W)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(str(book["title"]))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Cover container with overlay duration pill, bottom progress bar, and centered Play/Pause
        self.cover_box = QFrame(self)
        self.cover_box.setObjectName("CoverBox")
        self.cover_box.setFixedSize(CARD_COVER_W, CARD_COVER_H)

        self.cover_label = QLabel(self.cover_box)
        self.cover_label.setGeometry(0, 0, CARD_COVER_W, CARD_COVER_H)
        self.cover_label.setPixmap(cover_pixmap)
        self.cover_label.setScaledContents(False)

        self.badge_label = QLabel(self.cover_box)
        self.badge_label.setObjectName("StatusBadge")
        self.badge_label.setFont(ui_font(11, semibold=True))
        self.badge_label.hide()

        self._progress_pct = (
            self._reading_progress_pct
            if self._reading_mode_card
            else self._compute_progress_pct(book)
        )
        self.progress_overlay = _CoverProgressOverlay(
            tokens, tokens.radius_md, self.cover_box
        )
        self.progress_overlay.setGeometry(0, 0, CARD_COVER_W, CARD_COVER_H)
        self.progress_overlay.set_progress(self._progress_pct, tokens)

        self.duration_label = QLabel(self.cover_box)
        self.duration_label.setObjectName("CoverDurationBadge")
        self.duration_label.setFont(ui_font(11, semibold=True))
        self.duration_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._setup_cover_overlays(book)

        self.play_btn: QPushButton | None = None
        if self._is_playing and self._has_playable_audio():
            self._ensure_play_btn()
            if self.play_btn is not None:
                self.play_btn.show()

        layout.addWidget(self.cover_box)

        title_lbl = QLabel(self)
        title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        title_lbl.setFont(ui_font(14, semibold=True))
        fm = title_lbl.fontMetrics()
        elided_title = fm.elidedText(
            str(book["title"]), Qt.TextElideMode.ElideRight, CARD_COVER_W
        )
        title_lbl.setText(elided_title)
        title_lbl.setToolTip(str(book["title"]))
        layout.addWidget(title_lbl)

        author_text = str(book.get("author") or "").strip()
        author_lbl = QLabel(self)
        author_lbl.setTextFormat(Qt.TextFormat.PlainText)
        author_lbl.setObjectName("Caption")
        author_lbl.setFont(ui_font(12))
        elided_author = author_lbl.fontMetrics().elidedText(
            author_text or "Unknown author", Qt.TextElideMode.ElideRight, CARD_COVER_W
        )
        author_lbl.setText(elided_author)
        layout.addWidget(author_lbl)

    @staticmethod
    def _compute_progress_pct(book: dict[str, Any]) -> int:
        total = int(book.get("total_chapters") or 0)
        ready = int(book.get("ready_chapters") or 0)
        if total <= 0 or ready <= 0:
            return 0
        total_dur = int(book.get("total_duration_ms") or 0)
        if total_dur <= 0:
            return 0
        completed = int(book.get("completed_duration_ms") or 0)
        pos = int(book.get("position_ms") or 0)
        elapsed = completed + pos
        if elapsed <= 0:
            return 0
        pct = int(round((elapsed / total_dur) * 100))
        return max(1, min(100, pct))

    def _has_playable_audio(self) -> bool:
        return bool(
            self._show_play_overlay
            and (
                self.book.get("status") == "ready"
                or int(self.book.get("ready_chapters") or 0) > 0
            )
        )

    def _setup_cover_overlays(self, book: dict[str, Any]) -> None:
        self.badge_label.hide()
        if self._reading_mode_card:
            self.progress_overlay.set_progress(self._reading_progress_pct, self._tokens)
            if self._reading_pill_text:
                self.duration_label.setText(self._reading_pill_text)
                self.duration_label.adjustSize()
                bottom_gap = 11 if self._reading_progress_pct > 0 else 8
                self.duration_label.move(
                    CARD_COVER_W - self.duration_label.width() - 8,
                    CARD_COVER_H - self.duration_label.height() - bottom_gap,
                )
                self.duration_label.show()
            else:
                self.duration_label.hide()
            return
        total_dur = int(book.get("total_duration_ms") or 0)
        ready = int(book.get("ready_chapters") or 0)
        dur_text = format_cover_duration(total_dur) if (ready > 0 and total_dur > 0) else ""
        if dur_text:
            self.duration_label.setText(dur_text)
            self.duration_label.adjustSize()
            bottom_gap = 11 if self._progress_pct > 0 else 8
            self.duration_label.move(
                CARD_COVER_W - self.duration_label.width() - 8,
                CARD_COVER_H - self.duration_label.height() - bottom_gap,
            )
            self.duration_label.show()
        else:
            self.duration_label.hide()

    def _ensure_play_btn(self) -> None:
        if self.play_btn is None:
            self.play_btn = QPushButton(self.cover_box)
            self.play_btn.setObjectName("CoverPlayButton")
            self.play_btn.setFixedSize(CARD_PLAY_BTN_SIZE, CARD_PLAY_BTN_SIZE)
            self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.play_btn.setIconSize(QSize(20, 20))
            cx = (CARD_COVER_W - CARD_PLAY_BTN_SIZE) // 2
            cy = (CARD_COVER_H - CARD_PLAY_BTN_SIZE) // 2
            self.play_btn.move(cx, cy)
            self.play_btn.clicked.connect(lambda: self.play_requested.emit(self.book_id))
        self.play_btn.raise_()
        self._sync_play_button_icon()

    def _sync_play_button_icon(self) -> None:
        if self.play_btn is None:
            return
        if self._is_playing:
            self.play_btn.setIcon(load_svg_icon("pause", self._tokens.on_brand, 20))
            self.play_btn.setToolTip("Pause")
            self.play_btn.setAccessibleName(f"Pause {self.book['title']}")
        else:
            self.play_btn.setIcon(load_svg_icon("play", self._tokens.on_brand, 20))
            self.play_btn.setToolTip(strings.ACTION_PLAY)
            self.play_btn.setAccessibleName(f"{strings.ACTION_PLAY} {self.book['title']}")

    def set_playing(self, playing: bool) -> None:
        self._is_playing = bool(playing)
        if not self._has_playable_audio():
            if self.play_btn is not None:
                self.play_btn.hide()
            return
        if self._is_playing:
            self._ensure_play_btn()
            if self.play_btn is not None:
                self.play_btn.show()
        else:
            self._sync_play_button_icon()
            if self.play_btn is not None and not self.underMouse():
                self.play_btn.hide()

    def update_live_progress(self, pct: int) -> None:
        if self._reading_mode_card:
            return
        clamped = max(0, min(100, int(pct)))
        if clamped != self._progress_pct:
            self._progress_pct = clamped
            self.progress_overlay.set_progress(clamped, self._tokens)
            self._setup_cover_overlays(self.book)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self.cover_box.setProperty("hovered", "true")
        self.cover_box.style().unpolish(self.cover_box)
        self.cover_box.style().polish(self.cover_box)
        if self._has_playable_audio():
            self._ensure_play_btn()
            if self.play_btn is not None:
                self.play_btn.show()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self.cover_box.setProperty("hovered", "false")
        self.cover_box.style().unpolish(self.cover_box)
        self.cover_box.style().polish(self.cover_box)
        if self.play_btn is not None and not self._is_playing:
            self.play_btn.hide()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._left_pressed = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        was_pressed = self._left_pressed
        self._left_pressed = False
        if (
            was_pressed
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.open_requested.emit(self.book_id)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.open_requested.emit(self.book_id)
            return
        super().keyPressEvent(event)

    def _build_context_menu(self) -> QMenu:
        menu = QMenu(self)
        act_open = QAction(strings.ACTION_OPEN, menu)
        set_action_icon(
            act_open, "book-open", self._tokens.text, self._tokens.on_brand, size=ICON_MD
        )
        act_open.triggered.connect(lambda: self.open_requested.emit(self.book_id))
        menu.addAction(act_open)

        has_text = bool(self.book.get("has_text"))
        is_imported = str(self.book.get("source_type") or "pdf_tts") == "imported_audio"
        if self._reading_mode_card:
            if (not is_imported) and has_text:
                act_trans = QAction(strings.ACTION_TRANSLATE, menu)
                set_action_icon(
                    act_trans,
                    "globe",
                    self._tokens.text,
                    self._tokens.on_brand,
                    size=ICON_MD,
                )
                act_trans.triggered.connect(
                    lambda: self.translate_requested.emit(self.book_id)
                )
                menu.addAction(act_trans)
            return menu

        has_audio = int(self.book.get("ready_chapters") or 0) > 0
        if has_audio:
            act_play = QAction(strings.ACTION_PLAY, menu)
            set_action_icon(
                act_play, "play", self._tokens.text, self._tokens.on_brand, size=ICON_MD
            )
            act_play.triggered.connect(lambda: self.play_requested.emit(self.book_id))
            menu.addAction(act_play)

        if (not is_imported) and has_text:
            act_trans = QAction(strings.ACTION_TRANSLATE, menu)
            set_action_icon(
                act_trans, "globe", self._tokens.text, self._tokens.on_brand, size=ICON_MD
            )
            act_trans.triggered.connect(lambda: self.translate_requested.emit(self.book_id))
            menu.addAction(act_trans)

        menu.addSeparator()
        act_edit = QAction(strings.ACTION_EDIT_METADATA, menu)
        set_action_icon(
            act_edit, "edit-2", self._tokens.text, self._tokens.on_brand, size=ICON_MD
        )
        act_regen = QAction(strings.ACTION_REGENERATE_AUDIO, menu)
        set_action_icon(
            act_regen, "rotate-ccw", self._tokens.text, self._tokens.on_brand, size=ICON_MD
        )
        act_remove = QAction(strings.ACTION_REMOVE, menu)
        set_action_icon(
            act_remove, "trash-2", self._tokens.text, self._tokens.on_brand, size=ICON_MD
        )

        act_edit.triggered.connect(lambda: self.edit_requested.emit(self.book_id))
        act_regen.triggered.connect(lambda: self.regenerate_requested.emit(self.book_id))
        act_remove.triggered.connect(lambda: self.remove_requested.emit(self.book_id))

        menu.addAction(act_edit)
        if not is_imported:
            menu.addAction(act_regen)
        menu.addSeparator()
        menu.addAction(act_remove)
        return menu

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        self._build_context_menu().exec(event.globalPos())


class LibraryView(QWidget):
    """Home screen displaying the responsive grid of book covers."""

    add_book_requested = Signal()
    open_book_requested = Signal(str)
    play_book_requested = Signal(str)
    translate_book_requested = Signal(str)
    regenerate_book_requested = Signal(str)
    edit_book_requested = Signal(str)
    change_cover_requested = Signal(str)
    before_book_removed = Signal(str)
    book_removed = Signal(str)

    def __init__(
        self, storage: BookStorage, tokens: ThemeTokens, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self._books: list[dict[str, Any]] = []
        self._cards_by_id: dict[str, BookCard] = {}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self.refresh)
        self._last_cols = 0
        self._playing_book_id: str | None = None
        self._is_playing = False
        self._grid_dirty = False

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 0)
        root.setSpacing(20)

        # Top bar
        header = QHBoxLayout()
        header.setSpacing(12)

        title = QLabel(strings.LIBRARY_TITLE, self)
        title.setObjectName("PageTitle")
        header.addWidget(title)
        header.addStretch(1)

        self.search_input = QLineEdit(self)
        self.search_input.setPlaceholderText(strings.LIBRARY_SEARCH_PLACEHOLDER)
        self.search_input.setAccessibleName(strings.LIBRARY_SEARCH_PLACEHOLDER)
        self.search_input.setMinimumWidth(240)
        self.search_input.setMaximumWidth(320)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        header.addWidget(self.search_input)

        self.sort_combo = QComboBox(self)
        self.sort_combo.setAccessibleName("Sort library")
        self.sort_combo.addItem(strings.LIBRARY_SORT_RECENT, "recent")
        self.sort_combo.addItem(strings.LIBRARY_SORT_TITLE, "title")
        self.sort_combo.currentIndexChanged.connect(self.refresh)
        header.addWidget(self.sort_combo)

        self.add_btn = QPushButton(strings.LIBRARY_ADD_BOOK, self)
        self.add_btn.setObjectName("PrimaryButton")
        self.add_btn.setAccessibleName(strings.LIBRARY_ADD_BOOK)
        self.add_btn.clicked.connect(self.add_book_requested.emit)
        header.addWidget(self.add_btn)

        root.addLayout(header)

        # Stacked empty / grid / no-matches
        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.grid_host = QWidget(self.scroll)
        self.grid_layout = QGridLayout(self.grid_host)
        self.grid_layout.setContentsMargins(0, 4, 0, 24)
        self.grid_layout.setHorizontalSpacing(CARD_GAP)
        self.grid_layout.setVerticalSpacing(CARD_GAP)
        self.grid_layout.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        self.scroll.setWidget(self.grid_host)
        self.stack.addWidget(self.scroll)

        # Empty state
        self.empty_widget = QWidget(self)
        empty_layout = QVBoxLayout(self.empty_widget)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.setSpacing(12)

        self.empty_icon = QLabel(self.empty_widget)
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_icon)

        empty_title = QLabel(strings.LIBRARY_EMPTY_TITLE, self.empty_widget)
        empty_title.setObjectName("SectionTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)

        self.empty_sub = QLabel(strings.LIBRARY_EMPTY_BODY, self.empty_widget)
        self.empty_sub.setObjectName("Caption")
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(self.empty_sub)

        self.empty_add_btn = QPushButton(strings.LIBRARY_ADD_BOOK, self.empty_widget)
        self.empty_add_btn.setObjectName("PrimaryButton")
        self.empty_add_btn.clicked.connect(self.add_book_requested.emit)
        empty_layout.addWidget(self.empty_add_btn, 0, Qt.AlignmentFlag.AlignCenter)

        self.stack.addWidget(self.empty_widget)

        self.apply_theme(tokens, rerender=False)

    def apply_theme(self, tokens: ThemeTokens, rerender: bool = True) -> None:
        self.tokens = tokens
        apply_search_icon(self.search_input, tokens)
        set_button_icon(
            self.add_btn, "plus", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.empty_add_btn, "plus", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.empty_icon.setPixmap(
            load_svg_icon("leaf", tokens.brand_500, 56).pixmap(56, 56)
        )
        if rerender:
            if self.isVisible():
                self._grid_dirty = False
                self._render_grid()
            else:
                self._grid_dirty = True

    def _on_search_changed(self, text: str) -> None:
        if not text or not self.search_input.hasFocus():
            self._search_timer.stop()
            self.refresh()
        else:
            self._search_timer.start()

    def _get_cached_cover(self, book_id: str) -> QPixmap:
        cover_file = self.storage.cover_path(book_id)
        return SHARED_COVER_CACHE.get(
            book_id,
            cover_file,
            CARD_COVER_W,
            CARD_COVER_H,
            self.tokens.radius_md,
            self.tokens,
        )

    def refresh(self) -> None:
        search = self.search_input.text().strip()
        sort_by = str(self.sort_combo.currentData() or "recent")
        self._books = self.storage.list_books(search=search, sort_by=sort_by)
        self._render_grid()

    def sync_playback_state(
        self,
        book_id: str | None,
        is_playing: bool,
        *,
        progress_pct: int | None = None,
    ) -> None:
        prev_book_id = self._playing_book_id
        self._playing_book_id = book_id
        self._is_playing = bool(is_playing)
        if prev_book_id and prev_book_id != book_id:
            prev_card = self._cards_by_id.get(prev_book_id)
            if prev_card is not None:
                prev_card.set_playing(False)
        if book_id:
            cur_card = self._cards_by_id.get(book_id)
            if cur_card is not None:
                cur_card.set_playing(self._is_playing)
                if progress_pct is not None:
                    cur_card.update_live_progress(progress_pct)

    def _column_count(self) -> int:
        avail = max(320, self.scroll.viewport().width())
        return max(1, (avail + CARD_GAP) // (CARD_COVER_W + CARD_GAP))

    def _reflow_grid_if_needed(self) -> None:
        cols = self._column_count()
        if cols == self._last_cols:
            return
        cards: list[QWidget] = []
        self.grid_host.setUpdatesEnabled(False)
        try:
            while self.grid_layout.count():
                item = self.grid_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    cards.append(w)
            self._last_cols = cols
            for i, card in enumerate(cards):
                self.grid_layout.addWidget(card, i // cols, i % cols)
        finally:
            self.grid_host.setUpdatesEnabled(True)

    def _render_grid(self) -> None:
        self._grid_dirty = False
        focus_w = QApplication.focusWidget()
        if focus_w is not None and (
            focus_w is self.grid_host or self.grid_host.isAncestorOf(focus_w)
        ):
            self.scroll.setFocus(Qt.FocusReason.OtherFocusReason)
        self._cards_by_id.clear()
        self.grid_host.setUpdatesEnabled(False)
        try:
            while self.grid_layout.count():
                item = self.grid_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()

            if not self._books:
                searching = bool(self.search_input.text().strip())
                self.empty_sub.setText(
                    strings.LIBRARY_NO_MATCHES if searching else strings.LIBRARY_EMPTY_BODY
                )
                self.empty_add_btn.setVisible(not searching)
                self.stack.setCurrentWidget(self.empty_widget)
                return

            self.stack.setCurrentWidget(self.scroll)
            cols = self._column_count()
            self._last_cols = cols

            for i, book in enumerate(self._books):
                row = i // cols
                col = i % cols
                bid = str(book["id"])
                pix = self._get_cached_cover(bid)
                card = BookCard(
                    book,
                    pix,
                    self.tokens,
                    self.grid_host,
                    is_playing=(self._is_playing and self._playing_book_id == bid),
                )
                card.open_requested.connect(self.open_book_requested.emit)
                card.play_requested.connect(self.play_book_requested.emit)
                card.translate_requested.connect(self.translate_book_requested.emit)
                card.regenerate_requested.connect(self.regenerate_book_requested.emit)
                card.edit_requested.connect(self.edit_book_requested.emit)
                card.change_cover_requested.connect(self.change_cover_requested.emit)
                card.remove_requested.connect(self._confirm_remove)
                self._cards_by_id[bid] = card
                self.grid_layout.addWidget(card, row, col)
        finally:
            self.grid_host.setUpdatesEnabled(True)

    def _confirm_remove(self, book_id: str) -> None:
        book = self.storage.get_book(book_id)
        if book is None:
            return
        if confirm_dialog(
            self,
            strings.CONFIRM_REMOVE_TITLE,
            strings.CONFIRM_REMOVE_BODY.format(title=book["title"]),
            tokens=self.tokens,
            confirm_label="Remove",
        ):
            self.before_book_removed.emit(book_id)
            SHARED_COVER_CACHE.invalidate(book_id)
            self.storage.delete_book(book_id)
            self.book_removed.emit(book_id)
            self.refresh()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._grid_dirty:
            self._render_grid()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._books and self._column_count() != self._last_cols:
            self._reflow_grid_if_needed()
