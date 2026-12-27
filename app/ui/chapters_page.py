"""Full-page Chapters overlay shown above the PlayerBar when clicking the Chapters icon."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.chapters import compute_chapter_timings
from app.core.generator import GenerationEvent
from app.core.languages import get_language_option
from app.core.player_controller import PlayerController
from app.core.storage import BookStorage
from app.ui import strings
from app.ui.chapter_row import ChapterCardRow, count_ready_audio_sources
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.theme import (
    SEARCH_TEXT_PADDING_LEFT,
    ThemeTokens,
    apply_search_icon,
    ui_font,
)


class ChaptersOverlayPage(QWidget):
    """Full-page chapters browser toggled from the PlayerBar chapters icon."""

    chapter_selected = Signal(int)  # chapter_idx
    toggle_play_requested = Signal()
    export_chapter_requested = Signal(str, int, object)  # book_id, ch_idx, translation_id

    def __init__(
        self,
        storage: BookStorage,
        player: PlayerController,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.player = player
        self.tokens = tokens
        self._book: dict[str, Any] | None = None
        self._translation_id: int | None = None
        self._chapters: list[dict[str, Any]] = []
        self._rows_by_idx: dict[int, ChapterCardRow] = {}
        self._query = ""
        self._active_chapter_idx: int | None = None
        self._active_chapter_pct: int = 0

        self.setObjectName("ChaptersOverlayPage")
        root = QVBoxLayout(self)
        root.setContentsMargins(40, 28, 40, 0)
        root.setSpacing(14)

        # Compact book context header (cover + title + author + optional language pill)
        self.header = QFrame(self)
        self.header.setObjectName("ChaptersOverlayHeader")
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(0, 0, 0, 4)
        header_layout.setSpacing(16)

        self.cover_label = QLabel(self.header)
        self.cover_label.setFixedSize(56, 56)
        self.cover_label.setObjectName("ChaptersOverlayCover")
        header_layout.addWidget(self.cover_label, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        self.title_label = QLabel("Chapters", self.header)
        self.title_label.setObjectName("ChaptersOverlayTitle")
        self.title_label.setFont(ui_font(20, semibold=True))
        title_row.addWidget(self.title_label)

        self.lang_badge = QLabel("", self.header)
        self.lang_badge.setObjectName("LanguagePillBadge")
        self.lang_badge.hide()
        title_row.addWidget(self.lang_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        title_col.addLayout(title_row)

        self.author_label = QLabel("", self.header)
        self.author_label.setObjectName("Caption")
        title_col.addWidget(self.author_label)
        header_layout.addLayout(title_col, 1)
        root.addWidget(self.header)

        # Section tab bar matching BookPage ("Chapters" with green underline + search)
        section_bar = QFrame(self)
        section_bar.setObjectName("ChaptersOverlaySectionBar")
        sec_layout = QHBoxLayout(section_bar)
        # Match list_layout's 6px right gutter so the search box aligns flush with card edges.
        sec_layout.setContentsMargins(0, 2, 6, 0)
        sec_layout.setSpacing(16)

        self.tab_chapters = QPushButton("Chapters", section_bar)
        self.tab_chapters.setObjectName("SectionTabButton")
        self.tab_chapters.setCheckable(True)
        self.tab_chapters.setChecked(True)
        self.tab_chapters.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tab_chapters.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        sec_layout.addWidget(self.tab_chapters, 0, Qt.AlignmentFlag.AlignBottom)

        sec_layout.addStretch(1)

        self.search_input = QLineEdit(section_bar)
        self.search_input.setObjectName("ChaptersOverlaySearch")
        self.search_input.setPlaceholderText("Search chapters")
        self.search_input.setAccessibleName("Search chapters")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedWidth(280)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._flush_search)
        self.search_input.textChanged.connect(self._on_search)
        sec_layout.addWidget(self.search_input, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(section_bar)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setObjectName("ChaptersOverlayScroll")
        self.list_host = QWidget(self.scroll)
        self.list_host.setObjectName("ChaptersOverlayListHost")
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 4, 6, 24)
        self.list_layout.setSpacing(8)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.list_host)
        root.addWidget(self.scroll, 1)

        self.apply_theme(tokens)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        self.setStyleSheet(f"""
            QWidget#ChaptersOverlayPage {{ background: {tokens.bg}; }}
            QFrame#ChaptersOverlayHeader {{ background: transparent; border: none; }}
            QFrame#ChaptersOverlaySectionBar {{ background: transparent; border: none; }}
            QLineEdit#SearchInput {{
                min-height: 38px;
                max-height: 38px;
                padding: 0px 12px 0px {SEARCH_TEXT_PADDING_LEFT}px;
                border-radius: {tokens.radius_sm}px;
                border: 1px solid {tokens.divider};
                background-color: {tokens.surface};
                color: {tokens.text};
            }}
            QLineEdit#SearchInput:focus {{
                border: 2px solid {tokens.brand_500};
                padding: 0px 11px 0px {SEARCH_TEXT_PADDING_LEFT - 1}px;
            }}
            QLineEdit#SearchInput QToolButton {{
                border: none;
                background: transparent;
                padding: 0px 4px;
                margin: 0px 2px 0px 0px;
            }}
            QLabel#ChaptersOverlayTitle {{ color: {tokens.text}; }}
            QLabel#LanguagePillBadge {{
                background-color: {tokens.surface};
                color: {tokens.text_secondary};
                border: 1px solid {tokens.divider};
                border-radius: 10px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 500;
            }}
            QScrollArea#ChaptersOverlayScroll {{ background: transparent; border: none; }}
            QWidget#ChaptersOverlayListHost {{ background: transparent; }}
            """)
        self.title_label.setFont(ui_font(20, semibold=True))
        apply_search_icon(self.search_input, tokens)
        if self._book:
            self._update_cover()
        self._render_rows()

    def _update_cover(self) -> None:
        if not self._book:
            self.cover_label.clear()
            return
        cover = str(self._book.get("cover_path") or "")
        cover_path = (
            Path(cover)
            if cover
            else self.storage.cover_path(str(self._book.get("id") or ""))
        )
        bid = str(self._book.get("id") or "")
        pix = SHARED_COVER_CACHE.get(bid, cover_path, 56, 56, 10, self.tokens)
        self.cover_label.setPixmap(pix)

    def refresh(self, *, scroll_to_active: bool = False) -> None:
        book_id = self.player.book_id
        self._translation_id = self.player.translation_id
        if not book_id:
            self._book = None
            self._chapters = []
            self.title_label.setText("Chapters")
            self.author_label.setText("")
            self.lang_badge.hide()
            self.cover_label.clear()
            self.tab_chapters.setText("Chapters")
            self._render_rows()
            return

        self._book = self.storage.get_book(book_id)
        if self._translation_id is not None:
            trans = self.storage.get_translation(self._translation_id)
            raw_rows = self.storage.get_translation_chapters(
                self._translation_id, include_text=False
            )
            self._chapters = [
                {**r, "status": str(r.get("audio_status") or "waiting")} for r in raw_rows
            ]
            if trans is not None:
                opt = get_language_option(str(trans.get("target_language") or "en_us"))
                self.lang_badge.setText(opt.label)
                self.lang_badge.show()
            else:
                self.lang_badge.hide()
        else:
            self._chapters = self.storage.get_chapters(book_id, include_text=False)
            self.lang_badge.hide()

        if self._book:
            self.title_label.setText(str(self._book.get("title") or "Chapters"))
            author = str(self._book.get("author") or "")
            self.author_label.setText(author)
            self.author_label.setVisible(bool(author))
            self._update_cover()
        count = len(self._chapters)
        self.tab_chapters.setText(f"Chapters ({count})" if count else "Chapters")
        self._render_rows()
        if scroll_to_active:
            active_row = self._rows_by_idx.get(int(self.player.current_chapter_idx))
            if active_row is not None:
                self.scroll.ensureWidgetVisible(active_row, 0, 48)

    def sync_playback_state(
        self, playing_chapter_idx: int | None, is_playing: bool
    ) -> None:
        """Update active highlight and play/pause icons in place without rebuilding rows."""
        prev_idx = getattr(self, "_last_synced_ch_idx", None)
        self._last_synced_ch_idx = playing_chapter_idx
        targets = (
            self._rows_by_idx.keys()
            if prev_idx is None
            else {prev_idx, playing_chapter_idx}
        )
        for ch_idx in targets:
            if ch_idx is None:
                continue
            row = self._rows_by_idx.get(ch_idx)
            if row is None:
                continue
            is_cur = playing_chapter_idx is not None and ch_idx == playing_chapter_idx
            row.set_playback_state(is_cur, bool(is_playing))

    def update_generation_event(self, ev: GenerationEvent) -> None:
        """Reflect background generation progress and completion while overlay is open."""
        if not self.player.book_id or ev.book_id != self.player.book_id:
            return
        if ev.translation_id != self._translation_id:
            return
        if ev.kind in ("chapter_started", "progress"):
            self._active_chapter_idx = ev.chapter_idx
            self._active_chapter_pct = ev.chapter_pct
            row = self._rows_by_idx.get(ev.chapter_idx)
            if row is not None and row.status_label is not None and ev.kind == "progress":
                pct_lbl = (
                    f"{strings.STATUS_GENERATING} {ev.chapter_pct}%"
                    if ev.chapter_pct > 0
                    else strings.STATUS_GENERATING
                )
                row.set_status_progress(pct_lbl, self.tokens.brand_text)
            elif ev.kind == "chapter_started" or ev.chapter_idx not in self._rows_by_idx:
                self.refresh()
        elif ev.kind in ("chapter_done", "book_done", "cancelled", "error"):
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            self.refresh()

    def _flush_search(self) -> None:
        self._query = self.search_input.text().strip().casefold()
        self._render_rows()

    def _on_search(self, text: str) -> None:
        self._query = text.strip().casefold()
        if not text or not self.search_input.hasFocus():
            self._search_timer.stop()
            self._render_rows()
        else:
            self._search_timer.start()

    def _on_row_play_clicked(self, ch_idx: int) -> None:
        if ch_idx == int(self.player.current_chapter_idx):
            self.toggle_play_requested.emit()
        else:
            self.chapter_selected.emit(ch_idx)

    def _on_row_double_clicked(self, ch_idx: int) -> None:
        self.chapter_selected.emit(ch_idx)

    def _on_row_export_clicked(self, ch_idx: int) -> None:
        if self._book:
            self.export_chapter_requested.emit(
                str(self._book["id"]), ch_idx, self._translation_id
            )

    def _render_rows(self) -> None:
        self.list_host.setUpdatesEnabled(False)
        try:
            self._render_rows_inner()
        finally:
            self.list_host.setUpdatesEnabled(True)

    def _render_rows_inner(self) -> None:
        self._rows_by_idx.clear()
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        if not self._book:
            empty = QLabel("No audiobook playing.", self.list_host)
            empty.setObjectName("Caption")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(0, 32, 0, 32)
            self.list_layout.addWidget(empty)
            return

        current_idx = int(self.player.current_chapter_idx)
        is_playing = self.player.is_playing()
        chapters = self._chapters
        q = self._query
        if q:
            chapters = [c for c in chapters if q in str(c.get("title") or "").casefold()]

        if not chapters:
            empty = QLabel("No chapters match your search.", self.list_host)
            empty.setObjectName("Caption")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(0, 32, 0, 32)
            self.list_layout.addWidget(empty)
            return

        timings = compute_chapter_timings([dict(c) for c in self._chapters])
        timing_by_idx = {
            int(ch.get("idx", ch.get("chapter_idx", 0))): t
            for ch, t in zip(self._chapters, timings, strict=False)
        }
        ready_src_counts = count_ready_audio_sources(self._chapters)

        for chapter in chapters:
            idx = int(chapter.get("idx", chapter.get("chapter_idx", 0)))
            status = str(chapter.get("status") or "waiting")
            if status == "waiting" and self._active_chapter_idx == idx:
                status = "generating"
            ch_ready = status == "ready"
            raw_audio = str(chapter.get("audio_path") or "").strip()
            audio_file = Path(raw_audio) if raw_audio else None
            has_audio = bool(ch_ready and audio_file is not None and audio_file.is_file())
            shared_count = (
                ready_src_counts.get(str(audio_file), 0) if audio_file is not None else 0
            )
            can_download = bool(
                has_audio
                and audio_file is not None
                and not (shared_count > 1 and audio_file.suffix.lower() == ".m4b")
            )
            timing = timing_by_idx.get(idx)
            if timing is None:
                start_ms, dur_ms, start_est, dur_est = 0, 0, False, False
            else:
                start_ms, dur_ms, start_est, dur_est = timing
            active_pct = self._active_chapter_pct if self._active_chapter_idx == idx else 0

            row = ChapterCardRow(
                idx,
                str(chapter.get("title") or f"Chapter {idx + 1}"),
                start_ms=start_ms,
                dur_ms=dur_ms,
                start_estimated=start_est,
                dur_estimated=dur_est,
                has_audio=has_audio,
                can_download=can_download,
                status=status,
                active_pct=active_pct,
                is_current_chapter=(idx == current_idx),
                is_playing=is_playing,
                tokens=self.tokens,
                parent=self.list_host,
            )
            if has_audio:
                row.double_clicked.connect(lambda ci=idx: self._on_row_double_clicked(ci))
            row.play_clicked.connect(self._on_row_play_clicked)
            row.export_clicked.connect(self._on_row_export_clicked)
            self._rows_by_idx[idx] = row
            self.list_layout.addWidget(row)
