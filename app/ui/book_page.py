"""Book detail screen showing cover, metadata, actions, and chapter list."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.chapters import (
    compute_chapter_timings,
    estimate_listening_seconds,
    format_bookmark_location,
    format_cover_duration,
    format_timecode,
)
from app.core.eta_estimator import round_eta_seconds
from app.core.generator import GenerationEvent
from app.core.languages import get_language_option
from app.core.storage import BOOKMARK_NOTE_MAX_CHARS, BookStorage
from app.core.translation_job import TranslationEvent
from app.ui import strings
from app.ui.chapter_row import (
    ChapterCardRow,
    ChapterRowFrame,
    count_ready_audio_sources,
)
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.theme import (
    BADGE_ICON_GAP,
    ICON_MD,
    ICON_SM,
    ICON_TEXT_GAP,
    ThemeTokens,
    WrappingJumpButton,
    confirm_dialog,
    load_svg_icon,
    prompt_text_dialog,
    set_action_icon,
    set_button_icon,
    ui_font,
)

BOOK_COVER_W = 220
BOOK_COVER_H = 220
ETA_UPDATE_INTERVAL_SEC = 2.5


def format_eta(seconds: int | float) -> str:
    """Format remaining seconds into calm, magnitude-rounded human copy."""
    if seconds < 0:
        return "estimating time left..."
    rounded = round_eta_seconds(int(round(seconds)))
    if rounded < 60:
        if rounded < 10:
            return "less than 10 seconds left"
        return f"about {rounded} seconds left"
    mins = int(round(rounded / 60))
    if mins < 60:
        unit = "minute" if mins == 1 else "minutes"
        return f"about {mins} {unit} left"
    hrs, rem = divmod(mins, 60)
    return f"about {hrs} hr {rem} min left" if rem else f"about {hrs} hr left"


def _format_compact_duration(
    total_dur_ms: int,
    total_words: int,
    chapters: list[dict[str, Any]],
    *,
    exact: bool,
) -> str:
    """Format total book duration into compact copy like '6h 28m' or '~6h 28m'."""
    if exact and total_dur_ms > 0:
        return format_cover_duration(total_dur_ms) or "0m"
    timings = compute_chapter_timings(chapters)
    est_ms = (
        sum(eff_dur_ms for _, eff_dur_ms, _, _ in timings)
        if timings
        else estimate_listening_seconds(total_words) * 1000
    )
    compact = format_cover_duration(est_ms)
    if not compact:
        return "0m"
    if compact.startswith("<"):
        return compact
    return f"~{compact}"


class BookPage(QWidget):
    """Single-book overview with actions and chapter breakdown."""

    back_requested = Signal()
    play_requested = Signal(str, int)
    play_variant_requested = Signal(str, int, object)
    chapter_force_play_requested = Signal(str, int, object)
    bookmark_play_requested = Signal(str, int, int)
    bookmark_play_variant_requested = Signal(str, int, int, object)
    bookmark_read_requested = Signal(str, object)
    bookmarks_changed = Signal(str)
    reading_mode_requested = Signal(str)
    reading_mode_variant_requested = Signal(str, object)
    generate_requested = Signal(str)
    generate_translation_requested = Signal(str, int)
    regenerate_translation_requested = Signal(str, int)
    translate_requested = Signal(str)
    before_translation_deleted = Signal(str, int)
    translation_deleted = Signal(str, int)
    regenerate_requested = Signal(str)
    export_requested = Signal(str, int)  # book_id, chapter_idx (-1 = all)
    export_variant_requested = Signal(str, int, object)  # book_id, ch_idx, translation_id
    pause_resume_requested = Signal()
    cancel_generation_requested = Signal()
    edit_requested = Signal(str)
    change_cover_requested = Signal(str)
    before_book_removed = Signal(str)
    book_removed = Signal(str)

    def __init__(
        self, storage: BookStorage, tokens: ThemeTokens, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self._book_id: str | None = None
        self._selected_translation_id: int | None = None
        self._active_chapter_idx: int | None = None
        self._active_chapter_pct: int = 0
        self._playing_chapter_idx: int | None = None
        self._chapter_status_labels: dict[int, QLabel] = {}
        self._chapter_rows: dict[int, ChapterCardRow] = {}
        self._chapter_title_labels: dict[int, QLabel] = {}
        self._chapter_play_buttons: dict[int, QPushButton] = {}
        self._chapter_titles: dict[int, str] = {}
        self._has_ready = False
        self._all_ready = False
        self._has_saved_progress = False
        self._loaded_book_id: str | None = None
        self._loaded_translation_id: int | None = None
        self._is_playing = False
        self._chapters_cache: list[dict[str, Any]] = []
        self._cached_total_dur_ms: int = 0
        self._cached_chapter_offsets: dict[int, int] = {}
        self._cached_reading_saved: tuple[int, int] | None = None
        self._last_progress_icon_mode: str = ""
        self._last_progress_sig: tuple[object, ...] | None = None
        self._last_highlighted_ch: int | None = None
        self._last_synced_btn_state: tuple[int | None, bool] | None = None
        self._theme_dirty = False
        self._gen_eta_text = ""
        self._gen_eta_ts = 0.0
        self._gen_eta_chapter: int | None = None
        self._gen_eta_valid = False
        self._trans_eta_text = ""
        self._trans_eta_ts = 0.0
        self._trans_eta_chapter: int | None = None
        self._trans_eta_valid = False
        self._last_pause_btn_paused: bool | None = None
        self._last_trans_pause_btn_paused: bool | None = None
        self._last_gen_badge_sig: tuple[int, int, int] | None = None
        # Live job snapshots survive local refreshes (dropdown switch, theme change, etc.)
        self._live_is_generating = False
        self._live_is_translating = False
        self._live_is_audio_queued = False
        self._live_is_paused = False
        self._live_gen_tid: int | None = None
        self._live_gen_lang = ""
        self._live_trans_tid: int | None = None
        self._live_trans_lang = ""
        self._live_trans_loading = False
        self._orig_lang_label = ""
        self._last_gen_status_text = ""
        self._last_trans_status_text = ""
        self._last_gen_progress: tuple[int, int] = (0, 100)
        self._last_trans_progress: tuple[int, int] = (0, 0)

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 0)
        root.setSpacing(20)

        # Back link row
        top_nav = QHBoxLayout()
        self.back_btn = QPushButton("Library", self)
        self.back_btn.setToolTip("Back to Library")
        self.back_btn.setAccessibleName("Back to Library")
        self.back_btn.clicked.connect(self.back_requested.emit)
        top_nav.addWidget(self.back_btn)
        top_nav.addStretch(1)
        root.addLayout(top_nav)

        # Hero header
        hero = QHBoxLayout()
        hero.setSpacing(24)

        self.cover_label = QLabel(self)
        self.cover_label.setFixedSize(BOOK_COVER_W, BOOK_COVER_H)
        hero.addWidget(self.cover_label, 0, Qt.AlignmentFlag.AlignTop)

        meta_col = QVBoxLayout()
        meta_col.setSpacing(6)
        meta_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.title_lbl = QLabel("", self)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.title_lbl.setObjectName("PageTitle")
        self.title_lbl.setWordWrap(True)
        meta_col.addWidget(self.title_lbl)

        self.author_lbl = QLabel("", self)
        self.author_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.author_lbl.setObjectName("BookAuthor")
        meta_col.addWidget(self.author_lbl)

        meta_col.addSpacing(4)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        self.format_badge_lbl = QLabel("", self)
        self.format_badge_lbl.setObjectName("BookMetaBadge")
        meta_row.addWidget(self.format_badge_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.stats_lbl = QLabel("", self)
        self.stats_lbl.setObjectName("BookMetaText")
        meta_row.addWidget(self.stats_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.full_ready_box = QFrame(self)
        self.full_ready_box.setObjectName("FullReadyBadge")
        fr_l = QHBoxLayout(self.full_ready_box)
        fr_l.setContentsMargins(8, 3, 10, 3)
        fr_l.setSpacing(BADGE_ICON_GAP)
        self.full_ready_icon = QLabel(self.full_ready_box)
        fr_l.addWidget(self.full_ready_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.full_ready_lbl = QLabel("No audio", self.full_ready_box)
        self.full_ready_lbl.setFont(ui_font(11, semibold=True))
        fr_l.addWidget(self.full_ready_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addWidget(self.full_ready_box, 0, Qt.AlignmentFlag.AlignVCenter)
        meta_row.addStretch(1)
        meta_col.addLayout(meta_row)

        # Reading / Listening progress (emerald brand track, hidden at 0%)
        self.progress_box = QWidget(self)
        self.progress_box.setMaximumWidth(360)
        pb_l = QVBoxLayout(self.progress_box)
        pb_l.setContentsMargins(0, 6, 0, 0)
        pb_l.setSpacing(5)

        read_hdr = QHBoxLayout()
        read_hdr.setSpacing(6)
        self.read_progress_icon = QLabel(self.progress_box)
        read_hdr.addWidget(self.read_progress_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.read_progress_lbl = QLabel("", self.progress_box)
        self.read_progress_lbl.setObjectName("Caption")
        read_hdr.addWidget(self.read_progress_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        read_hdr.addStretch(1)
        self.read_pct_lbl = QLabel("", self.progress_box)
        self.read_pct_lbl.setObjectName("Caption")
        read_hdr.addWidget(self.read_pct_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        pb_l.addLayout(read_hdr)

        self.progress = QProgressBar(self.progress_box)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        pb_l.addWidget(self.progress)
        self.progress_box.hide()
        meta_col.addWidget(self.progress_box)

        # Saved translation text progress (distinct amber track)
        self.trans_hero_box = QWidget(self)
        th_l = QVBoxLayout(self.trans_hero_box)
        th_l.setContentsMargins(0, 2, 0, 0)
        th_l.setSpacing(4)
        th_hdr = QHBoxLayout()
        th_hdr.setSpacing(BADGE_ICON_GAP)
        self.trans_hero_icon = QLabel(self.trans_hero_box)
        th_hdr.addWidget(self.trans_hero_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.trans_hero_lbl = QLabel("", self.trans_hero_box)
        self.trans_hero_lbl.setObjectName("Caption")
        th_hdr.addWidget(self.trans_hero_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        th_hdr.addStretch(1)
        th_l.addLayout(th_hdr)
        self.trans_hero_bar = QProgressBar(self.trans_hero_box)
        self.trans_hero_bar.setObjectName("TranslationProgressBar")
        self.trans_hero_bar.setTextVisible(False)
        self.trans_hero_bar.setFixedHeight(6)
        self.trans_hero_bar.setMaximumWidth(360)
        th_l.addWidget(self.trans_hero_bar)
        self.trans_hero_box.hide()
        meta_col.addWidget(self.trans_hero_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.play_btn = QPushButton(strings.ACTION_PLAY, self)
        self.play_btn.setObjectName("PrimaryButton")
        self.play_btn.clicked.connect(self._on_play)
        btn_row.addWidget(self.play_btn)

        self.gen_btn = QPushButton(strings.ACTION_GENERATE_AUDIO, self)
        self.gen_btn.clicked.connect(self._on_generate)
        btn_row.addWidget(self.gen_btn)

        self.read_btn = QPushButton(strings.ACTION_READING_MODE, self)
        self.read_btn.setToolTip("Open in Reading Mode (R)")
        self.read_btn.clicked.connect(self._on_read)
        btn_row.addWidget(self.read_btn)

        self.more_btn = QPushButton(self)
        self.more_btn.setObjectName("IconButton")
        self.more_btn.setToolTip("More options")
        self.more_btn.setAccessibleName("More options")
        self.more_btn.clicked.connect(self._open_overflow)
        btn_row.addWidget(self.more_btn)
        btn_row.addStretch(1)

        meta_col.addSpacing(8)
        meta_col.addLayout(btn_row)
        hero.addLayout(meta_col, 1)
        root.addLayout(hero)

        # Live audio generation status panel (visible when generating audio)
        self.gen_panel = QFrame(self)
        self.gen_panel.setObjectName("Card")
        gp_l = QHBoxLayout(self.gen_panel)
        gp_l.setContentsMargins(16, 12, 16, 12)
        gp_l.setSpacing(12)

        gp_text_col = QVBoxLayout()
        gp_text_col.setSpacing(6)
        gp_hdr = QHBoxLayout()
        gp_hdr.setSpacing(BADGE_ICON_GAP)
        self.gen_panel_icon = QLabel(self.gen_panel)
        gp_hdr.addWidget(self.gen_panel_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.gen_status_lbl = QLabel("", self.gen_panel)
        gp_hdr.addWidget(self.gen_status_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        gp_hdr.addStretch(1)
        gp_text_col.addLayout(gp_hdr)
        self.gen_progress = QProgressBar(self.gen_panel)
        self.gen_progress.setTextVisible(False)
        self.gen_progress.setFixedHeight(6)
        gp_text_col.addWidget(self.gen_progress)
        self.gen_variant_hint_lbl = QLabel("", self.gen_panel)
        self.gen_variant_hint_lbl.setObjectName("Caption")
        self.gen_variant_hint_lbl.setWordWrap(True)
        self.gen_variant_hint_lbl.hide()
        gp_text_col.addWidget(self.gen_variant_hint_lbl)
        gp_l.addLayout(gp_text_col, 1)

        self.pause_btn = QPushButton("Pause", self.gen_panel)
        self.pause_btn.setToolTip("Pause audio generation")
        self.pause_btn.setAccessibleName("Pause audio generation")
        self.pause_btn.clicked.connect(self.pause_resume_requested.emit)
        gp_l.addWidget(self.pause_btn)

        self.cancel_gen_btn = QPushButton(strings.BTN_CANCEL, self.gen_panel)
        self.cancel_gen_btn.setToolTip("Cancel audio generation")
        self.cancel_gen_btn.setAccessibleName("Cancel audio generation")
        self.cancel_gen_btn.clicked.connect(self.cancel_generation_requested.emit)
        gp_l.addWidget(self.cancel_gen_btn)

        self.gen_panel.hide()
        root.addWidget(self.gen_panel)

        # Live translation progress panel (distinct amber track, separate from audio gen)
        self.trans_panel = QFrame(self)
        self.trans_panel.setObjectName("Card")
        tp_l = QHBoxLayout(self.trans_panel)
        tp_l.setContentsMargins(16, 12, 16, 12)
        tp_l.setSpacing(12)

        tp_text_col = QVBoxLayout()
        tp_text_col.setSpacing(6)
        tp_hdr = QHBoxLayout()
        tp_hdr.setSpacing(BADGE_ICON_GAP)
        self.trans_panel_icon = QLabel(self.trans_panel)
        tp_hdr.addWidget(self.trans_panel_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.trans_status_lbl = QLabel("", self.trans_panel)
        tp_hdr.addWidget(self.trans_status_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        tp_hdr.addStretch(1)
        tp_text_col.addLayout(tp_hdr)
        self.trans_live_progress = QProgressBar(self.trans_panel)
        self.trans_live_progress.setObjectName("TranslationProgressBar")
        self.trans_live_progress.setTextVisible(False)
        self.trans_live_progress.setFixedHeight(6)
        tp_text_col.addWidget(self.trans_live_progress)
        self.trans_variant_hint_lbl = QLabel("", self.trans_panel)
        self.trans_variant_hint_lbl.setObjectName("Caption")
        self.trans_variant_hint_lbl.setWordWrap(True)
        self.trans_variant_hint_lbl.hide()
        tp_text_col.addWidget(self.trans_variant_hint_lbl)
        tp_l.addLayout(tp_text_col, 1)

        self.trans_pause_btn = QPushButton("Pause", self.trans_panel)
        self.trans_pause_btn.setToolTip("Pause translation")
        self.trans_pause_btn.setAccessibleName("Pause translation")
        self.trans_pause_btn.clicked.connect(self.pause_resume_requested.emit)
        tp_l.addWidget(self.trans_pause_btn)

        self.trans_cancel_btn = QPushButton(strings.BTN_CANCEL, self.trans_panel)
        self.trans_cancel_btn.setToolTip("Cancel translation")
        self.trans_cancel_btn.setAccessibleName("Cancel translation")
        self.trans_cancel_btn.clicked.connect(self.cancel_generation_requested.emit)
        tp_l.addWidget(self.trans_cancel_btn)

        self.trans_panel.hide()
        root.addWidget(self.trans_panel)

        # Tabbed section switcher + saved translation variant selector
        tabs_row = QHBoxLayout()
        tabs_row.setContentsMargins(0, 4, 0, 2)
        tabs_row.setSpacing(24)

        self.ch_tab_btn = QPushButton("Chapters", self)
        self.ch_tab_btn.setObjectName("SectionTabButton")
        self.ch_tab_btn.setCheckable(True)
        self.ch_tab_btn.setChecked(True)
        self.ch_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ch_tab_btn.clicked.connect(lambda: self._select_section("chapters"))
        tabs_row.addWidget(self.ch_tab_btn)

        self.bm_tab_btn = QPushButton("Bookmarks", self)
        self.bm_tab_btn.setObjectName("SectionTabButton")
        self.bm_tab_btn.setCheckable(True)
        self.bm_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bm_tab_btn.clicked.connect(lambda: self._select_section("bookmarks"))
        self.bm_tab_btn.hide()
        tabs_row.addWidget(self.bm_tab_btn)
        tabs_row.addStretch(1)

        self.variant_combo = QComboBox(self)
        self.variant_combo.setAccessibleName("Language version")
        self.variant_combo.setMinimumWidth(220)
        self.variant_combo.currentIndexChanged.connect(self._on_variant_changed)
        tabs_row.addWidget(self.variant_combo)

        self.delete_trans_btn = QPushButton(self)
        self.delete_trans_btn.setObjectName("IconButton")
        self.delete_trans_btn.setToolTip("Delete this saved translation")
        self.delete_trans_btn.setAccessibleName("Delete saved translation")
        self.delete_trans_btn.clicked.connect(self._confirm_delete_translation)
        self.delete_trans_btn.hide()
        tabs_row.addWidget(self.delete_trans_btn)

        root.addLayout(tabs_row)

        self.section_stack = QStackedWidget(self)

        self.ch_scroll = QScrollArea(self.section_stack)
        self.ch_scroll.setWidgetResizable(True)
        self.ch_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_host = QWidget(self.ch_scroll)
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 4, 6, 24)
        self.list_layout.setSpacing(8)
        self.list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.ch_scroll.setWidget(self.list_host)
        self.section_stack.addWidget(self.ch_scroll)

        self.bm_scroll = QScrollArea(self.section_stack)
        self.bm_scroll.setWidgetResizable(True)
        self.bm_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bm_host = QWidget(self.bm_scroll)
        self.bm_layout = QVBoxLayout(self.bm_host)
        self.bm_layout.setContentsMargins(0, 4, 6, 24)
        self.bm_layout.setSpacing(8)
        self.bm_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.bm_scroll.setWidget(self.bm_host)
        self.section_stack.addWidget(self.bm_scroll)

        root.addWidget(self.section_stack, 1)

        self.apply_theme(tokens)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        set_button_icon(
            self.back_btn, "chevron-left", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self._refresh_play_button()
        self._sync_primary_cta(self._has_ready)
        self.delete_trans_btn.setIcon(
            load_svg_icon("trash-2", tokens.text_secondary, ICON_MD)
        )
        self.delete_trans_btn.setIconSize(QSize(ICON_MD, ICON_MD))
        set_button_icon(
            self.pause_btn, "pause", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.cancel_gen_btn, "x", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.trans_pause_btn, "pause", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.trans_cancel_btn, "x", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.gen_panel_icon.setPixmap(
            load_svg_icon("headphones", tokens.brand_text, ICON_MD).pixmap(ICON_MD, ICON_MD)
        )
        self.trans_panel_icon.setPixmap(
            load_svg_icon("globe", tokens.warning, ICON_MD).pixmap(ICON_MD, ICON_MD)
        )
        self.trans_hero_icon.setPixmap(
            load_svg_icon("globe", tokens.warning, ICON_SM).pixmap(ICON_SM, ICON_SM)
        )
        self.trans_hero_lbl.setStyleSheet(f"color: {tokens.warning};")
        self.more_btn.setIcon(load_svg_icon("more-horizontal", tokens.text, 18))
        self.more_btn.setIconSize(QSize(18, 18))
        set_button_icon(
            self.read_btn, "book-open", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.full_ready_icon.setPixmap(
            load_svg_icon("check", tokens.brand_text, ICON_SM).pixmap(ICON_SM, ICON_SM)
        )
        self.full_ready_box.setStyleSheet(
            f"QFrame#FullReadyBadge {{"
            f" background-color: {tokens.surface};"
            f" border: 1px solid {tokens.divider};"
            f" border-radius: 6px;"
            f"}}"
        )
        self.full_ready_lbl.setStyleSheet(
            f"color: {tokens.brand_text}; background: transparent;"
        )
        if self._book_id:
            if self.isVisible():
                self._theme_dirty = False
                self._reload_current_book()
            else:
                self._theme_dirty = True

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._theme_dirty and self._book_id:
            self._theme_dirty = False
            self._reload_current_book()

    def _reload_current_book(self) -> None:
        """Reload current book metadata/chapters while keeping active live job banners intact."""
        if not self._book_id:
            return
        self.load_book(
            self._book_id,
            is_generating=self._live_is_generating,
            is_translating=self._live_is_translating,
            is_audio_queued=self._live_is_audio_queued,
            is_paused=self._live_is_paused,
        )

    def _sync_pause_button(self, btn: QPushButton, is_paused: bool, job_noun: str) -> None:
        action = "Resume" if is_paused else "Pause"
        btn.setText(action)
        btn.setToolTip(f"{action} {job_noun}")
        btn.setAccessibleName(f"{action} {job_noun}")
        set_button_icon(
            btn,
            "play" if is_paused else "pause",
            self.tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )

    def _update_job_hints(self) -> None:
        if (
            self._live_is_translating
            and self._live_trans_tid is not None
            and self._live_trans_tid != self._selected_translation_id
        ):
            lang = self._live_trans_lang or "the translated language"
            self.trans_variant_hint_lbl.setText(
                f"When finished, select {lang} from the language dropdown to read it."
            )
            self.trans_variant_hint_lbl.show()
        else:
            self.trans_variant_hint_lbl.clear()
            self.trans_variant_hint_lbl.hide()

        if self._live_is_generating and self._live_gen_tid != self._selected_translation_id:
            if self._live_gen_tid is None:
                label = (
                    f"Original ({self._orig_lang_label})"
                    if self._orig_lang_label
                    else "Original"
                )
            else:
                label = self._live_gen_lang or "the translated language"
            self.gen_variant_hint_lbl.setText(
                f"When finished, select {label} from the language dropdown to listen."
            )
            self.gen_variant_hint_lbl.show()
        else:
            self.gen_variant_hint_lbl.clear()
            self.gen_variant_hint_lbl.hide()

    def _select_section(self, tab: str) -> None:
        show_bm = tab == "bookmarks" and not self.bm_tab_btn.isHidden()
        self.ch_tab_btn.setChecked(not show_bm)
        self.bm_tab_btn.setChecked(show_bm)
        self.section_stack.setCurrentWidget(self.bm_scroll if show_bm else self.ch_scroll)

    def selected_translation_id(self) -> int | None:
        return self._selected_translation_id

    def select_translation(self, translation_id: int | None) -> None:
        self._selected_translation_id = translation_id
        if self._book_id:
            self._reload_current_book()

    def _populate_variant_combo(
        self, book: dict[str, Any], translations: list[dict[str, Any]], is_imported: bool
    ) -> None:
        show_variants = (not is_imported) and bool(book.get("has_text"))
        self.variant_combo.setVisible(show_variants)
        if not show_variants:
            self._selected_translation_id = None
            self.delete_trans_btn.hide()
            return

        orig_opt = get_language_option(str(book.get("language") or "en_us"))
        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        self.variant_combo.addItem(
            f"Original ({orig_opt.country} · {orig_opt.label})", None
        )
        valid_ids: set[int] = set()
        for tr in translations:
            tid = int(tr["id"])
            valid_ids.add(tid)
            t_opt = get_language_option(str(tr["target_language"]))
            t_done = int(tr.get("translated_chapters") or 0)
            t_tot = int(tr.get("total_chapters") or 0)
            a_ready = int(tr.get("ready_audio_chapters") or 0)
            if t_done < t_tot:
                tag = f"Text {t_done}/{t_tot}"
            elif a_ready == t_tot and t_tot > 0:
                tag = "Audio ready"
            elif a_ready > 0:
                tag = f"Audio {a_ready}/{t_tot}"
            else:
                tag = "Text saved"
            self.variant_combo.addItem(f"{t_opt.country} · {t_opt.label} ({tag})", tid)

        if self._selected_translation_id not in valid_ids:
            self._selected_translation_id = None
        idx = self.variant_combo.findData(self._selected_translation_id)
        self.variant_combo.setCurrentIndex(max(0, idx))
        self.variant_combo.blockSignals(False)
        self.delete_trans_btn.setVisible(self._selected_translation_id is not None)

    def _on_variant_changed(self) -> None:
        data = self.variant_combo.currentData()
        self._selected_translation_id = int(data) if data is not None else None
        if self._book_id:
            self._reload_current_book()

    def _confirm_delete_translation(self) -> None:
        if not self._book_id or self._selected_translation_id is None:
            return
        trans = self.storage.get_translation(self._selected_translation_id)
        if trans is None:
            return
        t_opt = get_language_option(str(trans["target_language"]))
        if confirm_dialog(
            self,
            "Delete saved translation",
            f"Delete the {t_opt.label} translation and its saved audio?",
            tokens=self.tokens,
            confirm_label="Delete",
        ):
            tid = self._selected_translation_id
            bid = self._book_id
            self._selected_translation_id = None
            self.before_translation_deleted.emit(bid, tid)
            self.storage.delete_book_translation(tid)
            self.translation_deleted.emit(bid, tid)
            self._reload_current_book()

    def load_book(
        self,
        book_id: str,
        is_generating: bool = False,
        is_paused: bool = False,
        playing_chapter_idx: int | None = None,
        *,
        is_translating: bool = False,
        is_audio_queued: bool = False,
        is_playing: bool | None = None,
        loaded_book_id: str | None = None,
        loaded_translation_id: int | None = None,
    ) -> None:
        prev_book = self._book_id
        self._book_id = book_id
        self._theme_dirty = False
        if prev_book != book_id:
            self._select_section("chapters")
            self._selected_translation_id = None
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            self.gen_status_lbl.setText("")
            self.gen_progress.setValue(0)
            self.gen_panel.hide()
            self.trans_status_lbl.setText("")
            self.trans_live_progress.setValue(0)
            self.trans_panel.hide()
            self._gen_eta_text = ""
            self._gen_eta_ts = 0.0
            self._gen_eta_chapter = None
            self._gen_eta_valid = False
            self._trans_eta_text = ""
            self._trans_eta_ts = 0.0
            self._trans_eta_chapter = None
            self._trans_eta_valid = False
            self._last_pause_btn_paused = None
            self._last_trans_pause_btn_paused = None
            self._live_is_generating = False
            self._live_is_translating = False
            self._live_is_audio_queued = False
            self._live_is_paused = False
            self._live_gen_tid = None
            self._live_gen_lang = ""
            self._live_trans_tid = None
            self._live_trans_lang = ""
            self._live_trans_loading = False
            self._last_gen_status_text = ""
            self._last_trans_status_text = ""
            self._last_gen_progress = (0, 100)
            self._last_trans_progress = (0, 0)
            self.gen_variant_hint_lbl.hide()
            self.trans_variant_hint_lbl.hide()
            self.trans_hero_box.hide()
        self._live_is_generating = bool(is_generating)
        self._live_is_translating = bool(is_translating)
        self._live_is_audio_queued = bool(is_audio_queued)
        self._live_is_paused = bool(is_paused)
        self._playing_chapter_idx = playing_chapter_idx
        if is_playing is not None:
            self._loaded_book_id = loaded_book_id
            self._loaded_translation_id = loaded_translation_id
            self._is_playing = bool(is_playing)
        book = self.storage.get_book(book_id)
        if book is None:
            self._book_id = None
            self._chapters_cache = []
            self._cached_total_dur_ms = 0
            self._cached_chapter_offsets = {}
            self._cached_reading_saved = None
            self._selected_translation_id = None
            self.title_lbl.setText("")
            self.author_lbl.setText("")
            self.stats_lbl.setText("")
            self.cover_label.clear()
            self._render_chapters([])
            return

        is_imported = str(book.get("source_type") or "pdf_tts") == "imported_audio"
        self._orig_lang_label = get_language_option(
            str(book.get("language") or "en_us")
        ).label
        translations = [] if is_imported else self.storage.list_book_translations(book_id)
        self._populate_variant_combo(book, translations, is_imported)

        active_trans = (
            self.storage.get_translation(self._selected_translation_id)
            if self._selected_translation_id is not None
            else None
        )
        if active_trans is not None:
            raw_chapters = self.storage.get_translation_chapters(
                int(active_trans["id"]), include_text=False
            )
            chapters = []
            for row in raw_chapters:
                item = dict(row)
                item["status"] = (
                    str(row.get("audio_status") or "waiting")
                    if row.get("text_status") == "ready"
                    else str(row.get("text_status") or "waiting")
                )
                chapters.append(item)
        else:
            chapters = self.storage.get_chapters(book_id, include_text=False)

        pix = SHARED_COVER_CACHE.get(
            book_id,
            self.storage.cover_path(book_id),
            BOOK_COVER_W,
            BOOK_COVER_H,
            self.tokens.radius_md,
            self.tokens,
        )
        self.cover_label.setPixmap(pix)
        self.title_lbl.setText(str(book["title"]))
        self.author_lbl.setText(str(book.get("author") or "Unknown author"))

        if active_trans is not None:
            total_words = int(active_trans.get("total_words") or 0)
            total_dur_ms = int(active_trans.get("total_duration_ms") or 0)
            ready = int(active_trans.get("ready_audio_chapters") or 0)
            total_ch = int(active_trans.get("total_chapters") or 0)
            text_done = int(active_trans.get("translated_chapters") or 0)
            lang_opt = get_language_option(str(active_trans["target_language"]))
        else:
            total_words = int(book.get("total_words") or 0)
            total_dur_ms = int(book.get("total_duration_ms") or 0)
            ready = int(book.get("ready_chapters") or 0)
            total_ch = int(book.get("total_chapters") or 0)
            text_done = total_ch
            lang_opt = get_language_option(str(book.get("language") or "en_us"))

        all_ready = is_imported or (total_ch > 0 and ready == total_ch)
        self._all_ready = all_ready
        self._cached_total_dur_ms = sum(
            max(0, int(c.get("duration_ms") or 0)) for c in chapters
        )
        running_ms = 0
        offsets: dict[int, int] = {}
        for ch in chapters:
            c_idx = int(ch["idx"])
            offsets[c_idx] = running_ms
            running_ms += max(0, int(ch.get("duration_ms") or 0))
        self._cached_chapter_offsets = offsets
        self._cached_reading_saved = self.storage.get_reading_progress(
            book_id, translation_id=self._selected_translation_id
        )
        self._last_progress_icon_mode = ""
        self._last_progress_sig = None
        self._last_highlighted_ch = None
        self._last_synced_btn_state = None
        dur_str = _format_compact_duration(
            total_dur_ms, total_words, chapters, exact=all_ready
        )

        fmt_raw = str(book.get("source_format") or "").strip().upper()
        if not fmt_raw:
            stype = str(book.get("source_type") or "pdf_tts")
            if stype == "epub_tts":
                fmt_raw = "EPUB"
            elif stype == "imported_audio":
                fmt_raw = "AUDIO"
            else:
                fmt_raw = "PDF"
        self.format_badge_lbl.setText(fmt_raw)

        ch_noun = "chapter" if total_ch == 1 else "chapters"
        self.stats_lbl.setText(f"{total_ch} {ch_noun} · {dur_str}")

        self._update_audio_status_badge(
            ready=ready,
            total_ch=total_ch,
            is_generating=is_generating,
            gen_pct=int((ready / total_ch) * 100) if is_generating and total_ch > 0 else 0,
        )

        if active_trans is None:
            pos = int(book.get("position_ms") or 0)
            saved_ch = int(book.get("current_chapter") or 0)
        else:
            saved_tp = self.storage.get_translation_playback_position(
                book_id, int(active_trans["id"])
            )
            saved_ch, pos = saved_tp if saved_tp is not None else (0, 0)
        self._chapters_cache = chapters
        self._update_progress_bar(chapters, pos, total_dur_ms, saved_ch)

        has_ready = ready > 0
        self._has_ready = has_ready
        self._has_saved_progress = pos > 0 or saved_ch > 0
        self.play_btn.setVisible(has_ready)
        self.play_btn.setEnabled(has_ready)
        self._refresh_play_button()
        book_job_active = is_generating or is_translating or is_audio_queued
        can_gen_variant = (
            (not is_imported)
            and not book_job_active
            and (
                (active_trans is None and ready < total_ch)
                or (active_trans is not None and text_done == total_ch and ready < total_ch)
            )
        )
        if 0 < ready < total_ch:
            self.gen_btn.setText(f"Finish audio ({total_ch - ready})")
            self.gen_btn.setToolTip("Generate audio for remaining chapters")
        else:
            self.gen_btn.setText(strings.ACTION_GENERATE_AUDIO)
            self.gen_btn.setToolTip(strings.ACTION_GENERATE_AUDIO)
        self._sync_primary_cta(has_ready)
        self.gen_btn.setVisible(can_gen_variant)

        can_read = (not is_imported) and bool(book.get("has_text"))
        self.read_btn.setVisible(can_read)
        self.read_btn.setEnabled(can_read and (active_trans is None or text_done > 0))

        if (
            active_trans is not None
            and not is_translating
            and total_ch > 0
            and 0 < text_done < total_ch
        ):
            t_pct = max(0, min(100, int(round((text_done / total_ch) * 100))))
            self.trans_hero_bar.setRange(0, 100)
            self.trans_hero_bar.setValue(t_pct)
            self.trans_hero_lbl.setText(
                f"Translation progress ({lang_opt.label}) · {text_done}/{total_ch} chapters ({t_pct}%)"
            )
            self.trans_hero_box.show()
        else:
            self.trans_hero_box.hide()

        if is_generating:
            self.gen_panel.show()
            self.pause_btn.setEnabled(True)
            self.cancel_gen_btn.setEnabled(True)
            self._last_pause_btn_paused = is_paused
            self._sync_pause_button(self.pause_btn, is_paused, "audio generation")
            if self._last_gen_progress[1] == 0:
                self.gen_progress.setRange(0, 0)
            else:
                self.gen_progress.setRange(0, max(1, total_ch * 100))
                self.gen_progress.setValue(
                    ready * 100
                    + (
                        self._active_chapter_pct
                        if self._active_chapter_idx is not None
                        else 0
                    )
                )
            if is_paused:
                self.gen_status_lbl.setText("Generation paused.")
            elif self._last_gen_status_text:
                self.gen_status_lbl.setText(self._last_gen_status_text)
            elif not self.gen_status_lbl.text():
                self.gen_status_lbl.setText(
                    f"Generating chapter {min(total_ch, ready + 1)} of {total_ch}..."
                )
        else:
            self._live_gen_tid = None
            self._live_gen_lang = ""
            self._last_pause_btn_paused = None
            self._last_gen_status_text = ""
            self._last_gen_progress = (0, 100)
            self.gen_status_lbl.setText("")
            self.gen_progress.setRange(0, 100)
            self.gen_progress.setValue(0)
            self.gen_variant_hint_lbl.hide()
            self.gen_panel.hide()

        if is_translating:
            self.trans_panel.show()
            self.trans_pause_btn.setEnabled(True)
            self.trans_cancel_btn.setEnabled(True)
            self._last_trans_pause_btn_paused = is_paused
            self._sync_pause_button(self.trans_pause_btn, is_paused, "translation")
            p_val, p_max = self._last_trans_progress
            if p_max == 0 or self._live_trans_loading:
                self.trans_live_progress.setRange(0, 0)
            else:
                self.trans_live_progress.setRange(0, p_max)
                self.trans_live_progress.setValue(p_val)
            if is_paused:
                self.trans_status_lbl.setText("Translation paused.")
            elif self._last_trans_status_text:
                self.trans_status_lbl.setText(self._last_trans_status_text)
            elif not self.trans_status_lbl.text():
                lang_suffix = (
                    f" to {self._live_trans_lang}" if self._live_trans_lang else ""
                )
                self.trans_status_lbl.setText(f"Preparing translation{lang_suffix}...")
        else:
            self._live_trans_tid = None
            self._live_trans_lang = ""
            self._live_trans_loading = False
            self._last_trans_pause_btn_paused = None
            self._last_trans_status_text = ""
            self._last_trans_progress = (0, 0)
            self.trans_status_lbl.setText("")
            self.trans_live_progress.setRange(0, 100)
            self.trans_live_progress.setValue(0)
            self.trans_variant_hint_lbl.hide()
            self.trans_panel.hide()
            self._trans_eta_text = ""
            self._trans_eta_ts = 0.0
            self._trans_eta_chapter = None
            self._trans_eta_valid = False

        self._update_job_hints()

        if not is_generating and not is_translating:
            self._active_chapter_idx = None
            self._active_chapter_pct = 0

        self._render_chapters(chapters)
        self._render_bookmarks(
            book=book,
            orig_chapters=chapters if active_trans is None else None,
            translations=translations,
        )

    def _update_audio_status_badge(
        self, *, ready: int, total_ch: int, is_generating: bool, gen_pct: int = 0
    ) -> None:
        if is_generating:
            icon_name = "headphones"
            color = self.tokens.brand_text
            border_color = self.tokens.brand_500
            text = f"Generating {gen_pct}%" if gen_pct > 0 else strings.STATUS_GENERATING
        elif total_ch > 0 and ready == total_ch:
            icon_name = "check"
            color = self.tokens.brand_text
            border_color = self.tokens.divider
            text = "Audio ready"
        elif ready > 0:
            icon_name = "clock"
            color = self.tokens.warning
            border_color = self.tokens.divider
            text = f"{ready}/{total_ch} audio"
        else:
            icon_name = "volume-x"
            color = self.tokens.text_secondary
            border_color = self.tokens.divider
            text = "No audio"
        self.full_ready_icon.setPixmap(
            load_svg_icon(icon_name, color, ICON_SM).pixmap(ICON_SM, ICON_SM)
        )
        self.full_ready_lbl.setText(text)
        self.full_ready_lbl.setStyleSheet(f"color: {color}; background: transparent;")
        self.full_ready_box.setStyleSheet(
            f"QFrame#FullReadyBadge {{"
            f" background-color: {self.tokens.surface};"
            f" border: 1px solid {border_color};"
            f" border-radius: 6px;"
            f"}}"
        )
        self.full_ready_box.show()

    def _sync_primary_cta(self, has_ready: bool) -> None:
        want_gen_primary = not has_ready
        target_name = "PrimaryButton" if want_gen_primary else ""
        if self.gen_btn.objectName() != target_name:
            self.gen_btn.setObjectName(target_name)
            self.gen_btn.style().unpolish(self.gen_btn)
            self.gen_btn.style().polish(self.gen_btn)
        icon_color = self.tokens.on_brand if want_gen_primary else self.tokens.text
        set_button_icon(
            self.gen_btn, "headphones", icon_color, size=ICON_MD, gap=ICON_TEXT_GAP
        )

    def set_cancelling_translation(self, active: bool = True) -> None:
        """Show immediate non-blocking feedback while a translation worker stops."""
        if not active or not self._live_is_translating:
            return
        self.trans_hero_box.hide()
        self.trans_panel.show()
        self.trans_pause_btn.setEnabled(False)
        self.trans_cancel_btn.setEnabled(False)
        self.trans_live_progress.setRange(0, 0)
        self._last_trans_status_text = "Cancelling translation..."
        self.trans_status_lbl.setText("Cancelling translation...")

    def set_cancelling_generation(self, active: bool = True) -> None:
        """Show immediate non-blocking feedback while audio generation stops."""
        if not active or not self._live_is_generating:
            return
        self.gen_panel.show()
        self.pause_btn.setEnabled(False)
        self.cancel_gen_btn.setEnabled(False)
        self.gen_progress.setRange(0, 0)
        self._last_gen_status_text = "Cancelling audio generation..."
        self.gen_status_lbl.setText("Cancelling audio generation...")

    def update_translation_event(
        self, ev: TranslationEvent, is_paused: bool = False
    ) -> None:
        if ev.book_id != self._book_id:
            return
        t_opt = get_language_option(ev.target_language)
        if ev.kind == "loading_model":
            self._live_is_translating = True
            self._live_is_paused = bool(is_paused)
            self._live_trans_tid = ev.translation_id
            self._live_trans_lang = t_opt.label
            self._live_trans_loading = True
            self._last_trans_progress = (0, 0)
            self.gen_btn.hide()
            self.trans_hero_box.hide()
            self.trans_panel.show()
            self.trans_pause_btn.setEnabled(True)
            self.trans_cancel_btn.setEnabled(True)
            if self._last_trans_pause_btn_paused != is_paused:
                self._last_trans_pause_btn_paused = is_paused
                self._sync_pause_button(self.trans_pause_btn, is_paused, "translation")
            self.trans_live_progress.setRange(0, 0)
            if is_paused:
                status_text = "Translation paused."
            else:
                msg = ev.message or "Loading offline translation model..."
                status_text = f"Translating to {t_opt.label}: {msg}"
            self._last_trans_status_text = status_text
            self.trans_status_lbl.setText(status_text)
            self._update_job_hints()
        elif ev.kind in ("chapter_started", "progress"):
            self._live_is_translating = True
            self._live_is_paused = bool(is_paused)
            self._live_trans_tid = ev.translation_id
            self._live_trans_lang = t_opt.label
            self._live_trans_loading = False
            self._active_chapter_idx = ev.chapter_idx
            self._active_chapter_pct = ev.chapter_pct
            self.gen_btn.hide()
            self.trans_hero_box.hide()
            self.trans_panel.show()
            self.trans_pause_btn.setEnabled(True)
            self.trans_cancel_btn.setEnabled(True)
            if self._last_trans_pause_btn_paused != is_paused:
                self._last_trans_pause_btn_paused = is_paused
                self._sync_pause_button(self.trans_pause_btn, is_paused, "translation")
            p_max = max(1, ev.total_chapters * 100)
            p_val = ev.done_chapters * 100 + ev.chapter_pct
            self._last_trans_progress = (p_val, p_max)
            self.trans_live_progress.setRange(0, p_max)
            self.trans_live_progress.setValue(p_val)
            overall_pct = max(0, min(100, int(round((p_val / p_max) * 100))))
            if is_paused:
                status_text = "Translation paused."
                self._trans_eta_ts = 0.0
            else:
                now = time.monotonic()
                has_eta = ev.eta_seconds >= 0
                should_refresh = (
                    not self._trans_eta_text
                    or self._trans_eta_chapter != ev.chapter_idx
                    or has_eta != self._trans_eta_valid
                    or (now - self._trans_eta_ts) >= ETA_UPDATE_INTERVAL_SEC
                )
                if should_refresh:
                    self._trans_eta_text = format_eta(ev.eta_seconds)
                    self._trans_eta_ts = now
                    self._trans_eta_chapter = ev.chapter_idx
                    self._trans_eta_valid = has_eta
                status_text = (
                    f"Translating to {t_opt.label}: Chapter {ev.chapter_idx + 1} "
                    f"of {ev.total_chapters} ({overall_pct}%), {self._trans_eta_text}"
                )
            self._last_trans_status_text = status_text
            self.trans_status_lbl.setText(status_text)
            self._update_job_hints()
        elif ev.kind == "chapter_done":
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            still_translating = ev.done_chapters < ev.total_chapters
            if not still_translating:
                self.trans_panel.hide()
            else:
                self._live_trans_tid = ev.translation_id
                self._live_trans_lang = t_opt.label
                self._last_trans_progress = (
                    ev.done_chapters * 100,
                    max(1, ev.total_chapters * 100),
                )
            self.load_book(
                self._book_id,
                is_generating=self._live_is_generating,
                is_translating=still_translating,
                is_audio_queued=self._live_is_audio_queued,
                is_paused=is_paused,
            )
        elif ev.kind in ("translation_done", "cancelled", "error"):
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            self._trans_eta_text = ""
            self._trans_eta_ts = 0.0
            self._trans_eta_chapter = None
            self._trans_eta_valid = False
            self._live_is_translating = False
            self._live_trans_tid = None
            self._live_trans_lang = ""
            self._live_trans_loading = False
            self._last_trans_status_text = ""
            self._last_trans_progress = (0, 0)
            self.trans_panel.hide()
            self.trans_variant_hint_lbl.hide()
            # Keep the user's current dropdown selection; the finished language is now
            # selectable in variant_combo without yanking them off the language they're reading.
            # Clear queued flag only on cancel/error; on translation_done the coordinator
            # transitions directly to audio generation (or emits idle state if none queued).
            if ev.kind != "translation_done":
                self._live_is_audio_queued = False
            self.load_book(
                self._book_id,
                is_generating=self._live_is_generating,
                is_translating=False,
                is_audio_queued=self._live_is_audio_queued,
                is_paused=self._live_is_paused if self._live_is_generating else False,
            )

    def update_generation_event(self, ev: GenerationEvent, is_paused: bool = False) -> None:
        if ev.book_id != self._book_id:
            return
        if ev.kind in ("chapter_started", "progress"):
            self._live_is_generating = True
            self._live_is_paused = bool(is_paused)
            self._live_gen_tid = ev.translation_id
            self._live_gen_lang = (
                get_language_option(ev.target_language).label if ev.target_language else ""
            )
            self._active_chapter_idx = ev.chapter_idx
            self._active_chapter_pct = ev.chapter_pct
            self.gen_btn.hide()
            self.gen_panel.show()
            self.pause_btn.setEnabled(True)
            self.cancel_gen_btn.setEnabled(True)
            if self._last_pause_btn_paused != is_paused:
                self._last_pause_btn_paused = is_paused
                self._sync_pause_button(self.pause_btn, is_paused, "audio generation")
            total_steps = max(1, ev.total_chapters * 100)
            cur_step = ev.ready_chapters * 100 + ev.chapter_pct
            self._last_gen_progress = (cur_step, total_steps)
            self.gen_progress.setRange(0, total_steps)
            self.gen_progress.setValue(cur_step)
            overall_pct = int((cur_step / total_steps) * 100)
            badge_sig = (ev.ready_chapters, ev.total_chapters, overall_pct)
            if badge_sig != self._last_gen_badge_sig:
                self._last_gen_badge_sig = badge_sig
                self._update_audio_status_badge(
                    ready=ev.ready_chapters,
                    total_ch=ev.total_chapters,
                    is_generating=True,
                    gen_pct=overall_pct,
                )
            if is_paused:
                status_text = "Generation paused."
                self._gen_eta_ts = 0.0
            else:
                now = time.monotonic()
                has_eta = ev.eta_seconds >= 0
                should_refresh = (
                    not self._gen_eta_text
                    or self._gen_eta_chapter != ev.chapter_idx
                    or has_eta != self._gen_eta_valid
                    or (now - self._gen_eta_ts) >= ETA_UPDATE_INTERVAL_SEC
                )
                if should_refresh:
                    self._gen_eta_text = format_eta(ev.eta_seconds)
                    self._gen_eta_ts = now
                    self._gen_eta_chapter = ev.chapter_idx
                    self._gen_eta_valid = has_eta
                prefix = ""
                if ev.target_language:
                    prefix = f"{get_language_option(ev.target_language).label}: "
                status_text = f"{prefix}Chapter {ev.chapter_idx + 1} of {ev.total_chapters}, {self._gen_eta_text}"
            self._last_gen_status_text = status_text
            self.gen_status_lbl.setText(status_text)
            self._update_job_hints()
            lbl = self._chapter_status_labels.get(ev.chapter_idx)
            if (
                lbl is not None
                and ev.kind == "progress"
                and ev.translation_id == self._selected_translation_id
            ):
                lbl.setText(f"{strings.STATUS_GENERATING} {ev.chapter_pct}%")
                lbl.setStyleSheet(f"color: {self.tokens.brand_text};")
            elif (
                ev.kind == "chapter_started"
                and ev.translation_id == self._selected_translation_id
            ):
                row = self._chapter_rows.get(ev.chapter_idx)
                if row is not None and not row.has_audio:
                    row.set_generating_status(ev.chapter_pct)
                    if row.status_label is not None:
                        self._chapter_status_labels[ev.chapter_idx] = row.status_label
                else:
                    if ev.translation_id is not None:
                        rows = self.storage.get_translation_chapters(
                            ev.translation_id, include_text=False
                        )
                        norm = [
                            {**r, "status": str(r.get("audio_status") or "waiting")}
                            for r in rows
                        ]
                        self._render_chapters(norm)
                    else:
                        self._render_chapters(
                            self.storage.get_chapters(self._book_id, include_text=False)
                        )
            elif ev.translation_id == self._selected_translation_id:
                if ev.kind == "chapter_started" or ev.chapter_idx not in self._chapter_rows:
                    if ev.translation_id is not None:
                        rows = self.storage.get_translation_chapters(
                            ev.translation_id, include_text=False
                        )
                        norm = [
                            {**r, "status": str(r.get("audio_status") or "waiting")}
                            for r in rows
                        ]
                        self._render_chapters(norm)
                    else:
                        self._render_chapters(
                            self.storage.get_chapters(self._book_id, include_text=False)
                        )
        elif ev.kind == "chapter_done":
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            still_gen = ev.ready_chapters < ev.total_chapters
            if still_gen:
                self._live_gen_tid = ev.translation_id
                self._last_gen_progress = (
                    ev.ready_chapters * 100,
                    max(1, ev.total_chapters * 100),
                )
            self.load_book(
                self._book_id,
                is_generating=still_gen,
                is_translating=self._live_is_translating,
                is_audio_queued=self._live_is_audio_queued,
                is_paused=is_paused,
            )
        elif ev.kind in ("book_done", "cancelled", "error"):
            self._active_chapter_idx = None
            self._active_chapter_pct = 0
            self._gen_eta_text = ""
            self._gen_eta_ts = 0.0
            self._gen_eta_chapter = None
            self._gen_eta_valid = False
            self._live_is_generating = False
            self._live_is_audio_queued = False
            self._live_gen_tid = None
            self._live_gen_lang = ""
            self._last_gen_status_text = ""
            self._last_gen_progress = (0, 100)
            self.gen_variant_hint_lbl.hide()
            self.load_book(
                self._book_id,
                is_generating=False,
                is_translating=self._live_is_translating,
                is_audio_queued=False,
                is_paused=self._live_is_paused if self._live_is_translating else False,
            )

    def _is_loaded_here(self) -> bool:
        return bool(
            self._book_id
            and self._loaded_book_id == self._book_id
            and self._loaded_translation_id == self._selected_translation_id
        )

    def _refresh_play_button(self) -> None:
        if not self._has_ready:
            self.play_btn.hide()
            return
        self.play_btn.show()
        self.play_btn.setEnabled(True)
        loaded_here = self._is_loaded_here()
        if loaded_here and self._is_playing:
            self.play_btn.setText("Pause")
            set_button_icon(
                self.play_btn,
                "pause",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
            self.play_btn.setToolTip("Pause playback")
        elif loaded_here or self._has_saved_progress:
            self.play_btn.setText(strings.ACTION_RESUME)
            set_button_icon(
                self.play_btn, "play", self.tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
            )
            self.play_btn.setToolTip("Resume playback")
        else:
            self.play_btn.setText(strings.ACTION_PLAY)
            set_button_icon(
                self.play_btn, "play", self.tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
            )
            self.play_btn.setToolTip("Play audiobook")

    def _update_progress_bar(
        self,
        chapters: list[dict[str, Any]],
        pos_ms: int,
        total_dur_ms: int,
        chapter_idx: int,
    ) -> None:
        audio_pct = 0
        elapsed = 0
        if total_dur_ms > 0:
            prior_ms = self._cached_chapter_offsets.get(chapter_idx)
            if prior_ms is None:
                prior_ms = sum(
                    max(0, int(ch.get("duration_ms") or 0))
                    for ch in chapters
                    if int(ch["idx"]) < chapter_idx
                )
            elapsed = prior_ms + max(0, pos_ms)
            audio_pct = (
                max(1, min(100, int(round((elapsed / total_dur_ms) * 100))))
                if elapsed > 0
                else 0
            )

        reading_saved = self._cached_reading_saved
        total_ch = max(1, len(chapters))
        if audio_pct > 0 or pos_ms > 0 or chapter_idx > 0:
            rem_text = ""
            if self._all_ready and total_dur_ms > 0:
                rem_ms = max(0, total_dur_ms - elapsed)
                rem_str = format_cover_duration(rem_ms)
                if rem_ms > 0 and rem_str:
                    rem_text = f" · {rem_str} left"
            sig: tuple[object, ...] = (
                "audio",
                audio_pct,
                min(total_ch, chapter_idx + 1),
                total_ch,
                rem_text,
            )
            if sig == self._last_progress_sig:
                return
            self._last_progress_sig = sig
            self.progress.setRange(0, 100)
            self.progress.setValue(audio_pct)
            if self._last_progress_icon_mode != "audio":
                self._last_progress_icon_mode = "audio"
                self.read_progress_icon.setPixmap(
                    load_svg_icon("headphones", self.tokens.brand_text, 13).pixmap(13, 13)
                )
            self.read_progress_lbl.setText(
                f"Ch {min(total_ch, chapter_idx + 1)} of {total_ch}"
            )
            self.read_pct_lbl.setText(f"{audio_pct}%{rem_text}")
            self.progress_box.show()
        elif reading_saved is not None and (reading_saved[0] > 0 or reading_saved[1] > 0):
            r_ch, r_pct = reading_saved
            sig = ("reading", r_pct, min(total_ch, r_ch + 1), total_ch)
            if sig == self._last_progress_sig:
                return
            self._last_progress_sig = sig
            self.progress.setRange(0, 100)
            self.progress.setValue(r_pct)
            if self._last_progress_icon_mode != "reading":
                self._last_progress_icon_mode = "reading"
                self.read_progress_icon.setPixmap(
                    load_svg_icon("book-open", self.tokens.brand_text, 13).pixmap(13, 13)
                )
            self.read_progress_lbl.setText(f"Ch {min(total_ch, r_ch + 1)} of {total_ch}")
            self.read_pct_lbl.setText(f"{r_pct}%")
            self.progress_box.show()
        else:
            sig = ("empty",)
            if sig == self._last_progress_sig:
                return
            self._last_progress_sig = sig
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.read_progress_lbl.setText("")
            self.read_pct_lbl.setText("")
            self.progress_box.hide()

    def sync_playback_state(
        self,
        loaded_book_id: str | None,
        loaded_translation_id: int | None,
        playing_chapter_idx: int | None,
        is_playing: bool,
        position_ms: int | None = None,
    ) -> None:
        """Keep BookPage Play/Resume/Pause button and chapter highlight synced with PlayerController."""
        self._loaded_book_id = loaded_book_id
        self._loaded_translation_id = loaded_translation_id
        self._is_playing = bool(is_playing)
        prev_has_progress = self._has_saved_progress
        if self._is_loaded_here():
            self._playing_chapter_idx = playing_chapter_idx
            if position_ms is not None and (
                position_ms > 0 or (playing_chapter_idx or 0) > 0
            ):
                self._has_saved_progress = True
            if (
                position_ms is not None
                and self._chapters_cache
                and playing_chapter_idx is not None
            ):
                total_dur = self._cached_total_dur_ms or sum(
                    max(0, int(c.get("duration_ms") or 0)) for c in self._chapters_cache
                )
                self._update_progress_bar(
                    self._chapters_cache, position_ms, total_dur, playing_chapter_idx
                )
        else:
            self._playing_chapter_idx = None

        new_ch = self._playing_chapter_idx
        new_btn_state = (new_ch, self._is_playing)
        if new_ch != self._last_highlighted_ch:
            old_lbl = (
                self._chapter_title_labels.get(self._last_highlighted_ch)
                if self._last_highlighted_ch is not None
                else None
            )
            if old_lbl is not None:
                old_lbl.setStyleSheet("")
            new_lbl = self._chapter_title_labels.get(new_ch) if new_ch is not None else None
            if new_lbl is not None:
                new_lbl.setStyleSheet(f"color: {self.tokens.brand_text};")
            self._last_highlighted_ch = new_ch

        if (
            new_btn_state != self._last_synced_btn_state
            or prev_has_progress != self._has_saved_progress
        ):
            prev_ch = (
                self._last_synced_btn_state[0]
                if self._last_synced_btn_state is not None
                else None
            )
            if prev_ch is not None and prev_ch != new_ch:
                self._apply_chapter_button_state(prev_ch)
            if new_ch is not None:
                self._apply_chapter_button_state(new_ch)
            self._last_synced_btn_state = new_btn_state
            self._refresh_play_button()

    def _apply_chapter_button_state(self, ch_idx: int) -> None:
        btn = self._chapter_play_buttons.get(ch_idx)
        if btn is None:
            return
        title = self._chapter_titles.get(ch_idx, f"Chapter {ch_idx + 1}")
        playing_here = bool(
            self._is_playing
            and self._playing_chapter_idx is not None
            and self._playing_chapter_idx == ch_idx
        )
        icon_name = "pause" if playing_here else "play"
        icon_color = self.tokens.brand_text if playing_here else self.tokens.text
        action_lbl = "Pause" if playing_here else strings.ACTION_PLAY
        btn.setIcon(load_svg_icon(icon_name, icon_color, ICON_MD))
        btn.setIconSize(QSize(ICON_MD, ICON_MD))
        btn.setToolTip(action_lbl)
        btn.setAccessibleName(f"{action_lbl} {title}")

    def _render_chapters(self, chapters: list[dict[str, Any]]) -> None:
        self._chapter_status_labels.clear()
        self._chapter_rows.clear()
        self._chapter_title_labels.clear()
        self._chapter_play_buttons.clear()
        self._chapter_titles.clear()
        self._last_highlighted_ch = None
        self._last_synced_btn_state = None
        self.list_host.setUpdatesEnabled(False)
        try:
            self._render_chapters_inner(chapters)
        finally:
            self.list_host.setUpdatesEnabled(True)

    def _render_chapters_inner(self, chapters: list[dict[str, Any]]) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        timings = compute_chapter_timings(chapters)
        ready_src_counts = count_ready_audio_sources(chapters)

        for ch, (start_ms, eff_dur_ms, s_est, d_est) in zip(
            chapters, timings, strict=False
        ):
            ch_idx = int(ch["idx"])
            status = str(ch.get("status") or "waiting")
            if status == "waiting" and self._active_chapter_idx == ch_idx:
                status = "generating"
            ch_ready = status == "ready"
            raw_audio = str(ch.get("audio_path") or "").strip()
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
            is_cur = (
                self._playing_chapter_idx is not None
                and ch_idx == self._playing_chapter_idx
            )
            active_pct = (
                self._active_chapter_pct if self._active_chapter_idx == ch_idx else 0
            )

            row = ChapterCardRow(
                ch_idx,
                str(ch["title"]),
                start_ms=start_ms,
                dur_ms=eff_dur_ms,
                start_estimated=s_est,
                dur_estimated=d_est,
                has_audio=has_audio,
                can_download=can_download,
                status=status,
                active_pct=active_pct,
                is_current_chapter=is_cur,
                is_playing=self._is_playing,
                tokens=self.tokens,
                parent=self.list_host,
            )
            self._chapter_rows[ch_idx] = row
            self._chapter_title_labels[ch_idx] = row.title_label
            if row.status_label is not None:
                self._chapter_status_labels[ch_idx] = row.status_label
            self._chapter_play_buttons[ch_idx] = row.play_btn
            self._chapter_titles[ch_idx] = str(ch["title"])
            row.play_clicked.connect(self._on_play_chapter)
            row.export_clicked.connect(self._on_export_chapter)

            if has_audio:
                row.double_clicked.connect(
                    lambda ci=ch_idx: self._on_force_play_chapter(ci)
                )
                row.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                row.customContextMenuRequested.connect(
                    lambda pos, r=row, ci=ch_idx, dl=can_download: self._chapter_context(
                        r.mapToGlobal(pos), ci, True, dl
                    )
                )

            self.list_layout.addWidget(row)

    def _chapter_context(
        self, global_pos, ch_idx: int, ready: bool, can_download: bool = True
    ) -> None:
        if not self._book_id or not ready:
            return
        menu = QMenu(self)
        act_play = QAction(strings.ACTION_PLAY, menu)
        set_action_icon(
            act_play, "play", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_play.triggered.connect(lambda: self._on_play_chapter(ch_idx))
        menu.addAction(act_play)
        if can_download:
            act_exp = QAction("Export chapter audio", menu)
            set_action_icon(
                act_exp, "download", self.tokens.text, self.tokens.on_brand, size=ICON_MD
            )
            act_exp.triggered.connect(lambda: self._on_export_chapter(ch_idx))
            menu.addAction(act_exp)
        menu.exec(global_pos)

    def _render_bookmarks(
        self,
        *,
        book: dict[str, Any] | None = None,
        orig_chapters: list[dict[str, Any]] | None = None,
        translations: list[dict[str, Any]] | None = None,
    ) -> None:
        self.bm_host.setUpdatesEnabled(False)
        try:
            self._render_bookmarks_inner(
                book=book, orig_chapters=orig_chapters, translations=translations
            )
        finally:
            self.bm_host.setUpdatesEnabled(True)

    def _render_bookmarks_inner(
        self,
        *,
        book: dict[str, Any] | None = None,
        orig_chapters: list[dict[str, Any]] | None = None,
        translations: list[dict[str, Any]] | None = None,
    ) -> None:
        while self.bm_layout.count():
            item = self.bm_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not self._book_id:
            self.bm_tab_btn.hide()
            self._select_section("chapters")
            return

        bookmarks = self.storage.list_bookmarks(self._book_id)
        if not bookmarks:
            self.bm_tab_btn.hide()
            self._select_section("chapters")
            return

        if book is None:
            book = self.storage.get_book(self._book_id)
        book_has_text = bool(book and book.get("has_text"))
        book_has_audio = bool(book and int(book.get("ready_chapters") or 0) > 0)
        src_chapters = (
            orig_chapters
            if orig_chapters is not None
            else self.storage.get_chapters(self._book_id, include_text=False)
        )
        ch_titles: dict[tuple[int | None, int], str] = {
            (None, int(c["idx"])): str(c.get("title") or "").strip() for c in src_chapters
        }
        trans_list = (
            translations
            if translations is not None
            else self.storage.list_book_translations(self._book_id)
        )
        trans_has_audio: dict[int, bool] = {}
        trans_labels: dict[int, str] = {}
        needed_tids = {
            int(b["translation_id"])
            for b in bookmarks
            if b.get("translation_id") is not None
        }
        tr_ch_batch = (
            self.storage.get_translation_chapters_batch(needed_tids) if needed_tids else {}
        )
        for tr in trans_list:
            tid = int(tr["id"])
            trans_has_audio[tid] = int(tr.get("ready_audio_chapters") or 0) > 0
            trans_labels[tid] = get_language_option(str(tr["target_language"])).label
            if tid in needed_tids:
                for tc in tr_ch_batch.get(tid, ()):
                    ch_titles[(tid, int(tc["idx"]))] = str(tc.get("title") or "").strip()

        bm_pixmap = load_svg_icon("bookmark", self.tokens.brand_500, 16).pixmap(16, 16)
        play_icon = load_svg_icon("play", self.tokens.text, ICON_MD)
        read_icon = load_svg_icon("book-open", self.tokens.text_secondary, ICON_MD)
        edit_icon = load_svg_icon("edit-2", self.tokens.text_secondary, ICON_MD)

        self.bm_tab_btn.setText(f"Bookmarks ({len(bookmarks)})")
        self.bm_tab_btn.show()
        for bm in bookmarks:
            ch_idx = int(bm["chapter_idx"])
            pos_ms = int(bm["position_ms"])
            char_off = int(
                bm.get("char_offset") if bm.get("char_offset") is not None else -1
            )
            bm_tid_raw = bm.get("translation_id")
            bm_tid = int(bm_tid_raw) if bm_tid_raw is not None else None
            note = str(bm.get("note") or "").strip()
            ch_title = ch_titles.get((bm_tid, ch_idx)) or ch_titles.get((None, ch_idx), "")
            lang_lbl = trans_labels.get(bm_tid, "") if bm_tid is not None else ""
            loc_text = format_bookmark_location(
                ch_idx,
                chapter_title=ch_title,
                position_ms=pos_ms,
                char_offset=char_off,
                language_label=lang_lbl,
            )
            can_play_bm = (
                book_has_audio if bm_tid is None else trans_has_audio.get(bm_tid, False)
            )
            prefer_read = char_off >= 0 and book_has_text and not can_play_bm

            row = ChapterRowFrame(self.bm_host)
            row.setObjectName("BookmarkCard")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setMinimumHeight(56)
            if prefer_read:
                row.clicked.connect(
                    lambda _gpos, data=dict(bm): self.bookmark_read_requested.emit(
                        self._book_id or "", data
                    )
                )
            else:
                row.clicked.connect(
                    lambda _gpos, ci=ch_idx, pm=pos_ms, tid=bm_tid: self._emit_play_bookmark(
                        ci, pm, tid
                    )
                )

            hl = QHBoxLayout(row)
            hl.setContentsMargins(14, 10, 12, 10)
            hl.setSpacing(10)

            bm_icon = QLabel(row)
            bm_icon.setFixedSize(28, 28)
            bm_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            bm_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            bm_icon.setPixmap(bm_pixmap)
            hl.addWidget(
                bm_icon,
                0,
                Qt.AlignmentFlag.AlignTop if note else Qt.AlignmentFlag.AlignVCenter,
            )

            text_vl = QVBoxLayout()
            text_vl.setContentsMargins(0, 0, 0, 0)
            text_vl.setSpacing(4)

            if note:
                jump_btn = WrappingJumpButton(note, row, align_top=True)
                jump_btn.setObjectName("BookmarkJumpButton")
                jump_btn.setFont(ui_font(14, semibold=True))
                jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                jump_btn.setToolTip(f"{note} - {loc_text}")
                text_vl.addWidget(jump_btn)

                loc_lbl = QLabel(loc_text, row)
                loc_lbl.setObjectName("Caption")
                loc_lbl.setWordWrap(True)
                loc_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                text_vl.addWidget(loc_lbl)
            else:
                title_str = (
                    f"Ch. {ch_idx + 1} · {ch_title}"
                    if ch_title
                    else f"Chapter {ch_idx + 1}"
                )
                inline_meta_parts: list[str] = []
                if lang_lbl:
                    inline_meta_parts.append(lang_lbl)
                if pos_ms > 0 or char_off < 0:
                    inline_meta_parts.append(format_timecode(max(0, pos_ms)))

                title_row = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(10)

                jump_btn = WrappingJumpButton(title_str, row)
                jump_btn.setObjectName("BookmarkJumpButton")
                jump_btn.setFont(ui_font(14, semibold=True))
                jump_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                sp = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
                sp.setHeightForWidth(True)
                jump_btn.setSizePolicy(sp)
                jump_btn.setToolTip(loc_text)
                title_row.addWidget(jump_btn, 0, Qt.AlignmentFlag.AlignVCenter)

                if inline_meta_parts:
                    meta_lbl = QLabel(" · ".join(inline_meta_parts), row)
                    meta_lbl.setObjectName("Caption")
                    meta_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    title_row.addWidget(meta_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
                title_row.addStretch(1)
                text_vl.addLayout(title_row)

            if prefer_read:
                jump_btn.clicked.connect(
                    lambda _=False, data=dict(bm): self.bookmark_read_requested.emit(
                        self._book_id or "", data
                    )
                )
            else:
                jump_btn.clicked.connect(
                    lambda _=False, ci=ch_idx, pm=pos_ms, tid=bm_tid: self._emit_play_bookmark(
                        ci, pm, tid
                    )
                )
            hl.addLayout(text_vl, 1)

            play_bm_btn = QPushButton(row)
            play_bm_btn.setObjectName("IconButton")
            play_bm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            play_bm_btn.setToolTip("Play from bookmark")
            play_bm_btn.setAccessibleName("Play from bookmark")
            play_bm_btn.setIcon(play_icon)
            play_bm_btn.setIconSize(QSize(ICON_MD, ICON_MD))
            play_bm_btn.setVisible(can_play_bm)
            play_bm_btn.setEnabled(can_play_bm)
            play_bm_btn.clicked.connect(
                lambda _=False, ci=ch_idx, pm=pos_ms, tid=bm_tid: self._emit_play_bookmark(
                    ci, pm, tid
                )
            )
            hl.addWidget(play_bm_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            if book_has_text:
                read_bm_btn = QPushButton(row)
                read_bm_btn.setObjectName("IconButton")
                read_bm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                read_bm_btn.setToolTip("Open in Reading Mode")
                read_bm_btn.setAccessibleName("Open in Reading Mode")
                read_bm_btn.setIcon(read_icon)
                read_bm_btn.setIconSize(QSize(ICON_MD, ICON_MD))
                read_bm_btn.clicked.connect(
                    lambda _=False, data=dict(bm): self.bookmark_read_requested.emit(
                        self._book_id or "", data
                    )
                )
                hl.addWidget(read_bm_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            bm_id = int(bm["id"])
            edit_bm_btn = QPushButton(row)
            edit_bm_btn.setObjectName("IconButton")
            edit_bm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_bm_btn.setToolTip("Edit bookmark")
            edit_bm_btn.setAccessibleName("Edit bookmark")
            edit_bm_btn.setIcon(edit_icon)
            edit_bm_btn.setIconSize(QSize(ICON_MD, ICON_MD))
            edit_bm_btn.clicked.connect(
                lambda _=False, bid=bm_id, cur_note=note: self.edit_bookmark(
                    bid, current_note=cur_note
                )
            )
            hl.addWidget(edit_bm_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            del_btn = QPushButton(row)
            del_btn.setObjectName("IconButton")
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Delete bookmark")
            del_btn.setAccessibleName("Delete bookmark")
            del_btn.setIcon(load_svg_icon("trash-2", self.tokens.text_secondary, ICON_MD))
            del_btn.setIconSize(QSize(ICON_MD, ICON_MD))
            del_btn.clicked.connect(lambda _=False, bid=bm_id: self._delete_bookmark(bid))
            hl.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self.bm_layout.addWidget(row)

    def edit_bookmark(
        self,
        bookmark_id: int,
        *,
        current_note: str = "",
        new_note: str | None = None,
    ) -> bool:
        """Update an existing bookmark's note and refresh the BookPage list."""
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
        self._render_bookmarks()
        if self._book_id:
            self.bookmarks_changed.emit(self._book_id)
        return True

    def _delete_bookmark(self, bookmark_id: int) -> None:
        self.storage.delete_bookmark(bookmark_id)
        self._render_bookmarks()
        if self._book_id:
            self.bookmarks_changed.emit(self._book_id)

    def _emit_play_bookmark(
        self, chapter_idx: int, position_ms: int, translation_id: int | None
    ) -> None:
        if not self._book_id:
            return
        self.bookmark_play_variant_requested.emit(
            self._book_id, chapter_idx, position_ms, translation_id
        )
        self.bookmark_play_requested.emit(self._book_id, chapter_idx, position_ms)

    def _on_play(self) -> None:
        if self._book_id:
            self.play_variant_requested.emit(
                self._book_id, -1, self._selected_translation_id
            )

    def _on_play_chapter(self, chapter_idx: int) -> None:
        if self._book_id:
            self.play_variant_requested.emit(
                self._book_id, chapter_idx, self._selected_translation_id
            )

    def _on_force_play_chapter(self, chapter_idx: int) -> None:
        if self._book_id:
            self.chapter_force_play_requested.emit(
                self._book_id, chapter_idx, self._selected_translation_id
            )

    def _on_read(self) -> None:
        if self._book_id:
            if self._selected_translation_id is None:
                self.reading_mode_requested.emit(self._book_id)
            self.reading_mode_variant_requested.emit(
                self._book_id, self._selected_translation_id
            )

    def _on_generate(self) -> None:
        if self._book_id:
            if self._selected_translation_id is not None:
                self.generate_translation_requested.emit(
                    self._book_id, self._selected_translation_id
                )
            else:
                self.generate_requested.emit(self._book_id)

    def _on_export_full(self) -> None:
        if self._book_id:
            self.export_variant_requested.emit(
                self._book_id, -1, self._selected_translation_id
            )
            self.export_requested.emit(self._book_id, -1)

    def _on_export_chapter(self, chapter_idx: int) -> None:
        if self._book_id:
            self.export_variant_requested.emit(
                self._book_id, chapter_idx, self._selected_translation_id
            )
            self.export_requested.emit(self._book_id, chapter_idx)

    def _build_overflow_menu(self) -> QMenu:
        menu = QMenu(self)
        if not self._book_id:
            return menu
        book = self.storage.get_book(self._book_id)
        is_imported = bool(
            book and str(book.get("source_type") or "pdf_tts") == "imported_audio"
        )
        has_text = bool(book and book.get("has_text"))
        fmt = str((book or {}).get("source_format") or "").lower()
        export_label = (
            "Export audiobook (M4B)"
            if is_imported and fmt == "m4b"
            else "Export full audio"
        )

        act_edit = QAction(strings.ACTION_EDIT_METADATA, menu)
        set_action_icon(
            act_edit, "edit-2", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_edit.triggered.connect(lambda: self.edit_requested.emit(self._book_id or ""))

        menu.addAction(act_edit)

        if (not is_imported) and has_text:
            act_translate = QAction(strings.ACTION_TRANSLATE, menu)
            set_action_icon(
                act_translate, "globe", self.tokens.text, self.tokens.on_brand, size=ICON_MD
            )
            act_translate.triggered.connect(
                lambda: self.translate_requested.emit(self._book_id or "")
            )
            menu.addAction(act_translate)

        if self._has_ready:
            act_export = QAction(export_label, menu)
            set_action_icon(
                act_export, "download", self.tokens.text, self.tokens.on_brand, size=ICON_MD
            )
            act_export.triggered.connect(self._on_export_full)
            menu.addAction(act_export)

        book_job_active = (
            self._live_is_generating
            or self._live_is_translating
            or self._live_is_audio_queued
        )
        if not is_imported and not self._all_ready and not book_job_active:
            gen_label = "Finish audio" if self._has_ready else strings.ACTION_GENERATE_AUDIO
            act_gen = QAction(gen_label, menu)
            set_action_icon(
                act_gen, "headphones", self.tokens.text, self.tokens.on_brand, size=ICON_MD
            )
            act_gen.triggered.connect(self._on_generate)
            menu.addAction(act_gen)
        elif (
            not is_imported
            and not book_job_active
            and self._all_ready
            and self._selected_translation_id is not None
        ):
            tr = self.storage.get_translation(self._selected_translation_id)
            if tr is not None:
                t_opt = get_language_option(str(tr["target_language"]))
                act_regen_tr = QAction(f"Regenerate {t_opt.label} audio", menu)
                set_action_icon(
                    act_regen_tr,
                    "rotate-ccw",
                    self.tokens.text,
                    self.tokens.on_brand,
                    size=ICON_MD,
                )
                act_regen_tr.triggered.connect(
                    lambda _=False, bid=self._book_id, tid=self._selected_translation_id: self.regenerate_translation_requested.emit(
                        bid, tid
                    )
                )
                menu.addAction(act_regen_tr)

        menu.addSeparator()
        act_remove = QAction(strings.ACTION_REMOVE, menu)
        set_action_icon(
            act_remove, "trash-2", self.tokens.text, self.tokens.on_brand, size=ICON_MD
        )
        act_remove.triggered.connect(self._confirm_remove)
        menu.addAction(act_remove)
        return menu

    def _open_overflow(self) -> None:
        if not self._book_id:
            return
        menu = self._build_overflow_menu()
        menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    def _confirm_remove(self) -> None:
        if not self._book_id:
            return
        book = self.storage.get_book(self._book_id)
        if book is None:
            return
        if confirm_dialog(
            self,
            strings.CONFIRM_REMOVE_TITLE,
            strings.CONFIRM_REMOVE_BODY.format(title=book["title"]),
            tokens=self.tokens,
            confirm_label="Remove",
        ):
            removed_id = self._book_id
            self.before_book_removed.emit(removed_id)
            SHARED_COVER_CACHE.invalidate(removed_id)
            self.storage.delete_book(removed_id)
            self._book_id = None
            self._chapters_cache.clear()
            self.book_removed.emit(removed_id)
            self.back_requested.emit()
