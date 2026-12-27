"""Pronunciation dictionary dialog with live Test Hear, editing, and multi-script support."""

from __future__ import annotations

import weakref
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.languages import DEFAULT_LANGUAGE, normalize_language
from app.core.pronunciation import (
    PronunciationRule,
    PronunciationRuleError,
    apply_pronunciation_rules,
    infer_language_for_text,
    merge_rule_sets,
    validate_rule,
)
from app.core.storage import BookStorage, normalize_engine_id
from app.core.tts_engine import DEFAULT_ENGINE, default_voice_for_engine
from app.ui.theme import (
    ICON_MD,
    ICON_SM,
    ICON_TEXT_GAP,
    ThemeTokens,
    check_icon_qss_url,
    chevron_icon_qss_url,
    fit_dialog_to_screen,
    load_svg_icon,
    set_button_icon,
    warning_dialog,
)
from app.ui.voice_preview import PreviewThread, is_media_player_busy

_STAGED_SCOPE = "__staged__"
_MATCH_LABELS = {
    "word": "Whole word",
    "literal": "Exact phrase",
    "regex": "Regex",
}


def _row_to_rule(row: dict[str, Any]) -> PronunciationRule:
    return PronunciationRule(
        pattern=str(row["pattern"]),
        replacement=str(row["replacement"]),
        match_type=str(row.get("match_type") or "word"),
        case_sensitive=bool(row.get("case_sensitive")),
        enabled=bool(row.get("enabled", True)),
        notes=str(row.get("notes") or ""),
    )


class PronunciationDialog(QDialog):
    """Manage global and per-book pronunciation overrides with live audio preview."""

    def __init__(
        self,
        storage: BookStorage,
        tokens: ThemeTokens,
        *,
        book_id: str | None = None,
        book_title: str = "",
        staged_book_rules: list[PronunciationRule] | None = None,
        engine: str = DEFAULT_ENGINE,
        voice: str | None = None,
        speed: float = 1.0,
        device_mode: str = "auto",
        language: str = DEFAULT_LANGUAGE,
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self.book_id = book_id
        self.book_title = book_title
        self._staged_mode = staged_book_rules is not None
        self._staged_rules: list[PronunciationRule] = [
            validate_rule(r) for r in (staged_book_rules or [])
        ]
        self._initial_staged_rules: list[PronunciationRule] = list(self._staged_rules)
        self._engine = normalize_engine_id(engine)
        self._voice = voice or default_voice_for_engine(self._engine)
        self._speed = speed
        self._device_mode = device_mode
        self._language = normalize_language(language)
        self._accent = accent
        self._accent_strength = accent_strength
        self._emotion = emotion
        self._emotion_strength = emotion_strength
        self._pitch = pitch
        self._expressiveness = expressiveness

        self._book_titles: dict[str, str] = {}
        self._book_languages: dict[str, str] = {}
        self._row_entries: list[dict[str, Any]] = []
        self._editing_target: dict[str, Any] | None = None
        self._suppress_scope_refresh = False

        self._preview_thread = PreviewThread(self)
        self._preview_thread.chunk_ready.connect(self._on_chunk_ready)
        self._preview_thread.finished_all.connect(self._on_synthesis_finished)
        self._preview_thread.failed.connect(self._on_preview_failed)

        self._player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_output)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)

        self._pending_paths: list[str] = []
        self._active_req_id = 0
        self._is_testing = False
        self._synthesis_done = False
        self._centered_once = False
        self._columns_user_resized = False
        self._auto_sizing_columns = False
        self._cleaned_up = False

        self.setObjectName("PronunciationDialog")
        self.setWindowTitle("Pronunciation dictionary")
        self.setModal(True)
        self.setMinimumSize(760, 520)
        self.resize(860, 600)

        self._build_ui()
        self._apply_dialog_styles()
        self._populate_scope_combo()
        self._refresh_table()

    def _build_ui(self) -> None:
        t = self.tokens
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(12)

        # Header
        header_col = QVBoxLayout()
        header_col.setSpacing(4)
        title = QLabel("Pronunciation dictionary", self)
        title.setObjectName("SectionTitle")
        sub = QLabel(
            "Customize how words, names, and acronyms are pronounced.",
            self,
        )
        sub.setObjectName("Caption")
        sub.setWordWrap(True)
        header_col.addWidget(title)
        header_col.addWidget(sub)
        root.addLayout(header_col)

        # Composer Card
        self.composer_card = QFrame(self)
        self.composer_card.setObjectName("Card")
        composer_lay = QVBoxLayout(self.composer_card)
        composer_lay.setContentsMargins(16, 12, 16, 12)
        composer_lay.setSpacing(10)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self.composer_title = QLabel("Add pronunciation rule", self.composer_card)
        self.composer_title.setObjectName("CardTitle")
        top_bar.addWidget(self.composer_title)
        top_bar.addStretch(1)
        scope_hint = QLabel("Book rules override global rules", self.composer_card)
        scope_hint.setObjectName("Caption")
        top_bar.addWidget(scope_hint)
        composer_lay.addLayout(top_bar)

        # Row 1: Word / Pattern -> Speak as + Test Hear
        input_grid = QGridLayout()
        input_grid.setContentsMargins(0, 0, 0, 0)
        input_grid.setHorizontalSpacing(10)
        input_grid.setVerticalSpacing(6)

        pat_lbl = QLabel("Word or pattern", self.composer_card)
        pat_lbl.setObjectName("Caption")
        rep_lbl = QLabel("Speak as", self.composer_card)
        rep_lbl.setObjectName("Caption")

        self.pattern_input = QLineEdit(self.composer_card)
        self.pattern_input.setPlaceholderText("e.g. SQL, Dr., नमस्ते, 単語")

        arrow_lbl = QLabel("→", self.composer_card)
        arrow_lbl.setObjectName("ArrowLabel")
        arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        arrow_lbl.setFixedWidth(20)

        self.replacement_input = QLineEdit(self.composer_card)
        self.replacement_input.setPlaceholderText("e.g. sequel, Doctor, spoken phrase")

        self.test_btn = QPushButton("Preview", self.composer_card)
        self.test_btn.setObjectName("TestHearButton")
        self.test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_btn.setMinimumWidth(122)
        set_button_icon(
            self.test_btn, "volume-2", t.brand_text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.test_btn.setToolTip("Preview how this pronunciation sounds")
        self.test_btn.clicked.connect(self._on_test_hear)

        input_grid.addWidget(pat_lbl, 0, 0)
        input_grid.addWidget(rep_lbl, 0, 2)
        input_grid.addWidget(self.pattern_input, 1, 0)
        input_grid.addWidget(arrow_lbl, 1, 1, Qt.AlignmentFlag.AlignCenter)
        input_grid.addWidget(self.replacement_input, 1, 2)
        input_grid.addWidget(self.test_btn, 1, 3, Qt.AlignmentFlag.AlignVCenter)
        input_grid.setColumnStretch(0, 4)
        input_grid.setColumnStretch(1, 0)
        input_grid.setColumnStretch(2, 4)
        input_grid.setColumnStretch(3, 0)
        composer_lay.addLayout(input_grid)

        # Row 2: Expanded Match + Applies to + Case sensitive + Add/Save tonal action on one row
        opts_grid = QGridLayout()
        opts_grid.setContentsMargins(0, 0, 0, 0)
        opts_grid.setHorizontalSpacing(12)
        opts_grid.setVerticalSpacing(6)

        match_lbl = QLabel("Match", self.composer_card)
        match_lbl.setObjectName("Caption")
        self.match_combo = QComboBox(self.composer_card)
        self.match_combo.setMinimumWidth(162)
        self.match_combo.setMaximumWidth(185)
        self.match_combo.addItem("Whole word", "word")
        self.match_combo.addItem("Exact phrase", "literal")
        self.match_combo.addItem("Regex", "regex")

        scope_lbl = QLabel("Applies to", self.composer_card)
        scope_lbl.setObjectName("Caption")
        self.scope_combo = QComboBox(self.composer_card)
        self.scope_combo.setMinimumWidth(240)
        self.scope_combo.setMaximumWidth(340)

        self.case_chk = QCheckBox("Case sensitive", self.composer_card)

        self.cancel_edit_btn = QPushButton("Cancel", self.composer_card)
        self.cancel_edit_btn.setObjectName("DialogSecondaryButton")
        self.cancel_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.cancel_edit_btn, "x", t.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cancel_edit_btn.setVisible(False)
        self.cancel_edit_btn.clicked.connect(self._cancel_edit)

        self.add_btn = QPushButton("Add rule", self.composer_card)
        self.add_btn.setObjectName("ComposerActionButton")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setMinimumWidth(116)
        set_button_icon(self.add_btn, "plus", t.brand_text, size=ICON_MD, gap=ICON_TEXT_GAP)
        self.add_btn.clicked.connect(self._on_add_or_save_rule)

        opts_grid.addWidget(match_lbl, 0, 0)
        opts_grid.addWidget(scope_lbl, 0, 1)
        opts_grid.addWidget(self.match_combo, 1, 0)
        opts_grid.addWidget(self.scope_combo, 1, 1)
        opts_grid.addWidget(
            self.case_chk,
            1,
            2,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
        )
        opts_grid.addWidget(self.cancel_edit_btn, 1, 4, Qt.AlignmentFlag.AlignVCenter)
        opts_grid.addWidget(self.add_btn, 1, 5, Qt.AlignmentFlag.AlignVCenter)
        opts_grid.setColumnStretch(0, 1)
        opts_grid.setColumnStretch(1, 3)
        opts_grid.setColumnStretch(2, 0)
        opts_grid.setColumnStretch(3, 1)
        opts_grid.setColumnStretch(4, 0)
        opts_grid.setColumnStretch(5, 0)
        composer_lay.addLayout(opts_grid)
        root.addWidget(self.composer_card)

        # Saved Rules Table Card
        self.rules_card = QFrame(self)
        self.rules_card.setObjectName("Card")
        rules_lay = QVBoxLayout(self.rules_card)
        rules_lay.setContentsMargins(16, 12, 16, 12)
        rules_lay.setSpacing(8)

        rules_hdr = QHBoxLayout()
        rules_hdr.setSpacing(8)
        self.rules_heading = QLabel("Saved rules", self.rules_card)
        self.rules_heading.setObjectName("CardTitle")
        self.rules_count_label = QLabel("", self.rules_card)
        self.rules_count_label.setObjectName("CountPill")
        rules_hdr.addWidget(self.rules_heading)
        rules_hdr.addWidget(self.rules_count_label)
        rules_hdr.addStretch(1)
        drag_tip = QLabel(
            "Double-click a rule to edit.",
            self.rules_card,
        )
        drag_tip.setObjectName("Caption")
        rules_hdr.addWidget(drag_tip)
        rules_lay.addLayout(rules_hdr)

        self.table = QTableWidget(0, 5, self.rules_card)
        self.table.setObjectName("RulesTable")
        self.table.setMinimumHeight(180)
        self.table.setHorizontalHeaderLabels(
            ["Word or pattern", "Speak as", "Match", "Applies to", "Actions"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)

        hdr = self.table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setMinimumSectionSize(70)
        hdr.setStretchLastSection(False)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for col, width in enumerate((209, 209, 118, 156)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 88)
        hdr.sectionResized.connect(self._on_header_section_resized)

        self.empty_label = QLabel(
            "No rules yet. Add one above to customize how words sound.",
            self.rules_card,
        )
        self.empty_label.setObjectName("EmptyRulesLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumHeight(100)
        self.empty_label.setVisible(False)

        rules_lay.addWidget(self.table, stretch=1)
        rules_lay.addWidget(self.empty_label, stretch=1)
        root.addWidget(self.rules_card, stretch=1)

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

        # App-standard Footer: Close on left, status feedback middle, Save CTA on right
        footer = QHBoxLayout()
        footer.setSpacing(12)

        self.close_btn = QPushButton("Close", self)
        self.close_btn.setObjectName("DialogSecondaryButton")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setMinimumWidth(104)
        self.close_btn.setToolTip(
            "Discard staged edits and close"
            if self._staged_mode
            else "Close dialog (saved rule changes apply immediately)"
        )
        set_button_icon(
            self.close_btn, "x", t.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.close_btn.clicked.connect(self.reject)
        footer.addWidget(self.close_btn)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("Caption")
        self.status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        footer.addWidget(self.status_label, stretch=1)

        self.save_btn = QPushButton("Save changes", self)
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setMinimumWidth(112)
        self.save_btn.setDefault(True)
        set_button_icon(self.save_btn, "check", t.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP)
        self.save_btn.clicked.connect(self._on_save_dialog)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        # Reactive input / scope hooks
        self.pattern_input.textChanged.connect(self._on_inputs_changed)
        self.replacement_input.textChanged.connect(self._on_inputs_changed)
        self.match_combo.currentIndexChanged.connect(self._on_inputs_changed)
        self.case_chk.toggled.connect(self._on_inputs_changed)
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)

    def _apply_dialog_styles(self) -> None:
        t = self.tokens
        chev_url = chevron_icon_qss_url(t.text_secondary)
        check_url = check_icon_qss_url(t.on_brand)
        self.setStyleSheet(f"""
            QDialog#PronunciationDialog {{
                background-color: {t.surface_elevated};
                color: {t.text};
            }}
            QFrame#Card {{
                background-color: {t.surface};
                border: 1px solid {t.divider};
                border-radius: {t.radius_md}px;
            }}
            QFrame#SettingDivider {{
                background-color: {t.divider};
                border: none;
                min-height: 1px;
                max-height: 1px;
            }}
            QLabel {{
                background-color: transparent;
            }}
            QLabel#SectionTitle {{
                font-size: 20px;
                font-weight: 600;
                color: {t.text};
            }}
            QLabel#CardTitle {{
                font-size: 14px;
                font-weight: 600;
                color: {t.text};
            }}
            QLabel#Caption {{
                font-size: 12px;
                color: {t.text_secondary};
            }}
            QLabel#ArrowLabel {{
                font-size: 16px;
                font-weight: 600;
                color: {t.text_secondary};
            }}
            QLabel#CountPill {{
                font-size: 11px;
                font-weight: 600;
                color: {t.text_secondary};
                background-color: {t.surface_elevated};
                border: 1px solid {t.divider};
                border-radius: 10px;
                padding: 2px 8px;
            }}
            QLabel#EmptyRulesLabel {{
                font-size: 13px;
                color: {t.text_secondary};
                background-color: {t.bg};
                border: 1px dashed {t.divider};
                border-radius: {t.radius_sm}px;
                padding: 24px;
            }}
            QDialog#PronunciationDialog QLineEdit,
            QDialog#PronunciationDialog QComboBox {{
                min-height: 38px;
                background-color: {t.bg};
                color: {t.text};
                border: 1px solid {t.divider};
                border-radius: {t.radius_sm}px;
                font-size: 13px;
            }}
            QDialog#PronunciationDialog QLineEdit {{
                padding: 6px 12px;
            }}
            QDialog#PronunciationDialog QComboBox {{
                padding: 0px 42px 0px 14px;
                max-height: 38px;
            }}
            QDialog#PronunciationDialog QLineEdit:focus,
            QDialog#PronunciationDialog QComboBox:focus {{
                border: 2px solid {t.brand_500};
            }}
            QDialog#PronunciationDialog QComboBox:focus {{
                padding: 0px 41px 0px 13px;
            }}
            QDialog#PronunciationDialog QComboBox::drop-down {{
                subcontrol-origin: border;
                subcontrol-position: center right;
                right: 12px;
                width: 20px;
                height: 20px;
                border: none;
                background: transparent;
            }}
            QDialog#PronunciationDialog QComboBox::down-arrow {{
                image: url("{chev_url}");
                width: 14px;
                height: 14px;
            }}
            QDialog#PronunciationDialog QComboBox QAbstractItemView {{
                background-color: {t.surface_elevated};
                color: {t.text};
                border: 1px solid {t.divider};
                border-radius: {t.radius_sm}px;
                padding: 4px;
                selection-background-color: {t.brand_500};
                selection-color: {t.on_brand};
                outline: 0;
            }}
            QCheckBox {{
                spacing: 8px;
                font-size: 13px;
                color: {t.text};
                background-color: transparent;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 4px;
                border: 1px solid {t.text_secondary};
                background-color: {t.bg};
            }}
            QCheckBox::indicator:hover {{
                border-color: {t.brand_500};
            }}
            QCheckBox::indicator:checked {{
                background-color: {t.brand_500};
                border-color: {t.brand_500};
                image: url("{check_url}");
            }}
            QPushButton#PrimaryButton {{
                min-height: 40px;
                max-height: 40px;
                background-color: {t.brand_500};
                color: {t.on_brand};
                border: none;
                border-radius: {t.radius_sm}px;
                padding: 0px 16px;
                font-weight: 600;
                font-size: 13px;
            }}
            QPushButton#PrimaryButton:hover {{
                background-color: {t.brand_600};
            }}
            QPushButton#PrimaryButton:pressed {{
                background-color: {t.brand_700};
            }}
            QPushButton#PrimaryButton:focus[focusVisible="true"] {{
                border: 2px solid {t.text};
                min-height: 36px;
                max-height: 36px;
                padding: 0px 14px;
            }}
            QPushButton#ComposerActionButton {{
                min-height: 38px;
                max-height: 38px;
                background-color: {t.highlight_bg};
                color: {t.brand_text};
                border: 1px solid {t.brand_500};
                border-radius: {t.radius_sm}px;
                padding: 0px 16px;
                font-weight: 600;
                font-size: 13px;
            }}
            QPushButton#ComposerActionButton:hover {{
                background-color: rgba(43, 182, 115, 0.28);
            }}
            QPushButton#ComposerActionButton:focus[focusVisible="true"] {{
                border: 2px solid {t.brand_500};
                min-height: 36px;
                max-height: 36px;
                padding: 0px 15px;
            }}
            QPushButton#TestHearButton {{
                min-height: 38px;
                max-height: 38px;
                background-color: {t.surface_elevated};
                color: {t.text};
                border: 1px solid {t.divider};
                border-radius: {t.radius_sm}px;
                padding: 0px 16px;
                font-weight: 500;
                font-size: 13px;
            }}
            QPushButton#TestHearButton:hover {{
                background-color: {t.bg};
                border-color: {t.brand_500};
            }}
            QPushButton#TestHearButton:focus[focusVisible="true"] {{
                border: 2px solid {t.brand_500};
                min-height: 36px;
                max-height: 36px;
                padding: 0px 15px;
            }}
            QPushButton#DialogSecondaryButton {{
                min-height: 38px;
                max-height: 38px;
                background-color: {t.surface};
                color: {t.text};
                border: 1px solid {t.divider};
                border-radius: {t.radius_sm}px;
                padding: 0px 16px;
                font-weight: 500;
                font-size: 13px;
            }}
            QPushButton#DialogSecondaryButton:hover {{
                background-color: {t.bg};
                border-color: {t.brand_500};
            }}
            QPushButton#DialogSecondaryButton:focus[focusVisible="true"] {{
                border: 2px solid {t.brand_500};
                min-height: 36px;
                max-height: 36px;
                padding: 0px 15px;
            }}
            QTableWidget#RulesTable {{
                background-color: {t.bg};
                color: {t.text};
                border: 1px solid {t.divider};
                border-radius: {t.radius_sm}px;
                outline: 0;
            }}
            QTableWidget#RulesTable::item {{
                border-bottom: 1px solid {t.divider};
                padding: 4px 10px;
            }}
            QTableWidget#RulesTable::item:selected {{
                background-color: {t.highlight_bg};
                color: {t.text};
            }}
            QHeaderView::section {{
                background-color: {t.surface_elevated};
                color: {t.text_secondary};
                border: none;
                border-bottom: 1px solid {t.divider};
                border-right: 1px solid {t.divider};
                padding: 8px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#RowIconButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 6px;
                padding: 0px;
            }}
            QPushButton#RowIconButton:hover {{
                background-color: {t.surface_elevated};
                border-color: {t.divider};
            }}
            QPushButton#RowDeleteButton {{
                background-color: transparent;
                border: 1px solid transparent;
                border-radius: 6px;
                padding: 0px;
            }}
            QPushButton#RowDeleteButton:hover {{
                background-color: rgba(229, 72, 77, 0.14);
                border-color: {t.error};
            }}
            """)

    def _populate_scope_combo(self) -> None:
        t = self.tokens
        self._suppress_scope_refresh = True
        try:
            self.scope_combo.clear()
            self._book_titles.clear()
            self._book_languages.clear()

            self.scope_combo.setIconSize(QSize(ICON_SM + 6, ICON_SM))
            self.scope_combo.addItem(
                load_svg_icon(
                    "globe",
                    t.text_secondary,
                    ICON_SM,
                    trailing_gap=6,
                    active_color=t.on_brand,
                    selected_color=t.on_brand,
                ),
                "All books (global)",
                None,
            )

            book_icon = load_svg_icon(
                "book-open",
                t.text_secondary,
                ICON_SM,
                trailing_gap=6,
                active_color=t.on_brand,
                selected_color=t.on_brand,
            )
            if self._staged_mode:
                staged_label = (
                    f"This book ({self.book_title})" if self.book_title else "This book"
                )
                self.scope_combo.addItem(book_icon, staged_label, _STAGED_SCOPE)

            for book in self.storage.list_books(sort_by="title"):
                if str(book.get("source_type") or "pdf_tts") == "imported_audio":
                    continue
                bid = str(book.get("id") or "")
                if not bid:
                    continue
                if self._staged_mode and bid == self.book_id:
                    continue
                title = str(book.get("title") or "").strip() or "Untitled book"
                self._book_titles[bid] = title
                self._book_languages[bid] = normalize_language(book.get("language"))
                self.scope_combo.addItem(book_icon, title, bid)

            if (
                not self._staged_mode
                and self.book_id
                and self.book_id not in self._book_titles
            ):
                fallback = self.book_title or "This book"
                self._book_titles[self.book_id] = fallback
                self._book_languages[self.book_id] = self._language
                self.scope_combo.addItem(book_icon, fallback, self.book_id)

            default_scope: Any = _STAGED_SCOPE if self._staged_mode else self.book_id
            self._select_scope(default_scope)
        finally:
            self._suppress_scope_refresh = False

    def _select_scope(self, scope_value: Any) -> None:
        idx = self.scope_combo.findData(scope_value)
        if idx >= 0:
            self.scope_combo.setCurrentIndex(idx)

    def _active_scope_book_id(self) -> str | None:
        scope = self.scope_combo.currentData()
        if scope == _STAGED_SCOPE:
            return self.book_id
        return str(scope) if scope else None

    def _active_language(self) -> str:
        bid = self._active_scope_book_id()
        if bid and bid in self._book_languages:
            return self._book_languages[bid]
        return self._language

    def pending_book_rules(self) -> list[PronunciationRule]:
        """Return updated staged book-level rules when opened for a new import."""
        return list(self._staged_rules)

    def _effective_rules(
        self, exclude: dict[str, Any] | None = None
    ) -> list[PronunciationRule]:
        active_bid = self._active_scope_book_id()
        db_rows = self.storage.list_pronunciation_rules(
            book_id=active_bid, include_global=True, enabled_only=True
        )
        global_rules: list[PronunciationRule] = []
        book_rules: list[PronunciationRule] = []
        for row in db_rows:
            if (
                exclude is not None
                and exclude.get("source") == "db"
                and int(row["id"]) == int(exclude.get("rule_id") or -1)
            ):
                continue
            rule = _row_to_rule(row)
            if row.get("book_id") is None:
                global_rules.append(rule)
            else:
                book_rules.append(rule)
        if self._staged_mode:
            for idx, rule in enumerate(self._staged_rules):
                if (
                    exclude is not None
                    and exclude.get("source") == "staged"
                    and idx == exclude.get("staged_index")
                ):
                    continue
                if rule.enabled:
                    book_rules.append(rule)
        return merge_rule_sets(global_rules, book_rules)

    def _collect_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        if self._staged_mode:
            staged_label = self.book_title or "This book"
            for idx, rule in enumerate(self._staged_rules):
                entries.append(
                    {
                        "source": "staged",
                        "rule_id": None,
                        "staged_index": idx,
                        "book_id": None,
                        "scope_label": staged_label,
                        "rule": rule,
                    }
                )
        active_bid = self._active_scope_book_id()
        for row in self.storage.list_pronunciation_rules(
            book_id=active_bid, include_global=True
        ):
            bid = row.get("book_id")
            if bid is None:
                scope_label = "Global"
            else:
                scope_label = self._book_titles.get(str(bid), "This book")
            entries.append(
                {
                    "source": "db",
                    "rule_id": int(row["id"]),
                    "staged_index": None,
                    "book_id": str(bid) if bid is not None else None,
                    "scope_label": scope_label,
                    "rule": _row_to_rule(row),
                }
            )
        return entries

    def _refresh_table(self) -> None:
        t = self.tokens
        self._row_entries = self._collect_entries()
        self.table.setRowCount(len(self._row_entries))

        has_rows = bool(self._row_entries)
        self.table.setVisible(has_rows)
        self.empty_label.setVisible(not has_rows)
        count = len(self._row_entries)
        self.rules_count_label.setText("1 rule" if count == 1 else f"{count} rules")

        edit_icon = load_svg_icon("edit-2", t.text_secondary, ICON_SM)
        del_icon = load_svg_icon("trash-2", t.error, ICON_SM)
        self_ref = weakref.ref(self)
        self.table.setUpdatesEnabled(False)
        try:
            for row_idx, entry in enumerate(self._row_entries):
                rule: PronunciationRule = entry["rule"]
                match_label = _MATCH_LABELS.get(rule.match_type, rule.match_type)
                if rule.case_sensitive:
                    match_label = f"{match_label} (Aa)"

                cells = (
                    (rule.pattern, rule.pattern),
                    (rule.replacement, rule.replacement),
                    (match_label, match_label),
                    (entry["scope_label"], entry["scope_label"]),
                )
                for col_idx, (text, tip) in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setToolTip(tip)
                    self.table.setItem(row_idx, col_idx, item)

                # Actions column: Edit + Delete icon buttons
                actions = QWidget(self.table)
                act_lay = QHBoxLayout(actions)
                act_lay.setContentsMargins(6, 2, 6, 2)
                act_lay.setSpacing(6)
                act_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

                edit_btn = QPushButton(actions)
                edit_btn.setObjectName("RowIconButton")
                edit_btn.setFixedSize(32, 32)
                edit_btn.setIcon(edit_icon)
                edit_btn.setIconSize(QSize(ICON_SM, ICON_SM))
                edit_btn.setToolTip("Edit rule")
                edit_btn.clicked.connect(
                    lambda _=False, idx=row_idx, ref=self_ref: (
                        ref()._begin_edit_row(idx) if ref() is not None else None
                    )
                )

                del_btn = QPushButton(actions)
                del_btn.setObjectName("RowDeleteButton")
                del_btn.setFixedSize(32, 32)
                del_btn.setIcon(del_icon)
                del_btn.setIconSize(QSize(ICON_SM, ICON_SM))
                del_btn.setToolTip("Delete rule")
                del_btn.clicked.connect(
                    lambda _=False, idx=row_idx, ref=self_ref: (
                        ref()._on_delete_entry(idx) if ref() is not None else None
                    )
                )

                act_lay.addWidget(edit_btn)
                act_lay.addWidget(del_btn)
                self.table.setCellWidget(row_idx, 4, actions)
                self.table.setRowHeight(row_idx, 44)
        finally:
            self.table.setUpdatesEnabled(True)
        self._distribute_table_columns()
        QTimer.singleShot(0, self._distribute_table_columns)
        if self.isVisible():
            QTimer.singleShot(0, self._distribute_table_columns)

    def _on_scope_changed(self) -> None:
        if self._suppress_scope_refresh:
            return
        self._stop_if_testing()
        self._refresh_table()

    def _on_inputs_changed(self) -> None:
        self._stop_if_testing()

    def _read_draft_rule(self) -> PronunciationRule:
        return validate_rule(
            PronunciationRule(
                pattern=self.pattern_input.text(),
                replacement=self.replacement_input.text(),
                match_type=str(self.match_combo.currentData() or "word"),
                case_sensitive=self.case_chk.isChecked(),
            )
        )

    def _clear_composer(self) -> None:
        self.pattern_input.clear()
        self.replacement_input.clear()
        self.case_chk.setChecked(False)
        self.match_combo.setCurrentIndex(0)

    def _set_edit_mode(self, editing: bool) -> None:
        t = self.tokens
        if editing:
            self.composer_title.setText("Edit pronunciation rule")
            self.add_btn.setText("Update rule")
            set_button_icon(
                self.add_btn, "check", t.brand_text, size=ICON_MD, gap=ICON_TEXT_GAP
            )
            self.cancel_edit_btn.setVisible(True)
        else:
            self._editing_target = None
            self.composer_title.setText("Add pronunciation rule")
            self.add_btn.setText("Add rule")
            set_button_icon(
                self.add_btn, "plus", t.brand_text, size=ICON_MD, gap=ICON_TEXT_GAP
            )
            self.cancel_edit_btn.setVisible(False)

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        self._begin_edit_row(row)

    def _begin_edit_row(self, row_idx: int) -> None:
        if row_idx < 0 or row_idx >= len(self._row_entries):
            return
        self._stop_if_testing()
        entry = self._row_entries[row_idx]
        rule: PronunciationRule = entry["rule"]
        self._editing_target = {
            "source": entry["source"],
            "rule_id": entry["rule_id"],
            "staged_index": entry["staged_index"],
            "book_id": entry["book_id"],
        }
        self._suppress_scope_refresh = True
        try:
            self.pattern_input.setText(rule.pattern)
            self.replacement_input.setText(rule.replacement)
            m_idx = self.match_combo.findData(rule.match_type)
            if m_idx >= 0:
                self.match_combo.setCurrentIndex(m_idx)
            self.case_chk.setChecked(rule.case_sensitive)
            target_scope = (
                _STAGED_SCOPE if entry["source"] == "staged" else entry["book_id"]
            )
            self._select_scope(target_scope)
        finally:
            self._suppress_scope_refresh = False

        self._set_edit_mode(True)
        self._refresh_table()
        self.status_label.setText(
            f"Editing '{rule.pattern}' - update fields and click Update rule."
        )
        self.pattern_input.setFocus()
        self.pattern_input.selectAll()

    def _cancel_edit(self) -> None:
        self._set_edit_mode(False)
        self._clear_composer()
        self.status_label.setText("")

    def _on_add_or_save_rule(self) -> None:
        self._commit_composer_rule()

    def _commit_composer_rule(self) -> bool:
        try:
            rule = self._read_draft_rule()
        except PronunciationRuleError as exc:
            warning_dialog(self, "Invalid Pronunciation Rule", str(exc), tokens=self.tokens)
            return False

        target_scope = self.scope_combo.currentData()
        editing = self._editing_target

        if editing is not None:
            if editing["source"] == "staged":
                staged_idx = int(editing["staged_index"])
                if target_scope == _STAGED_SCOPE:
                    self._staged_rules[staged_idx] = rule
                else:
                    del self._staged_rules[staged_idx]
                    self.storage.add_pronunciation_rule(rule, book_id=target_scope)
            else:
                rule_id = int(editing["rule_id"])
                old_book_id = editing["book_id"]
                if target_scope == _STAGED_SCOPE:
                    self.storage.delete_pronunciation_rule(rule_id)
                    self._staged_rules.append(rule)
                elif target_scope == old_book_id:
                    self.storage.update_pronunciation_rule(rule_id, rule)
                else:
                    self.storage.delete_pronunciation_rule(rule_id)
                    self.storage.add_pronunciation_rule(rule, book_id=target_scope)
            self._set_edit_mode(False)
            self._clear_composer()
            self.status_label.setText(f"Saved '{rule.pattern}' → '{rule.replacement}'.")
            self._refresh_table()
            return True

        if target_scope == _STAGED_SCOPE:
            self._staged_rules.append(rule)
        else:
            self.storage.add_pronunciation_rule(rule, book_id=target_scope)

        self._clear_composer()
        self.status_label.setText(f"Added '{rule.pattern}' → '{rule.replacement}'.")
        self._refresh_table()
        return True

    def _on_save_dialog(self) -> None:
        if self.pattern_input.text().strip() or self.replacement_input.text().strip():
            if not self._commit_composer_rule():
                return
        self.accept()

    def _entries_match(self, a: dict[str, Any] | None, b: dict[str, Any]) -> bool:
        if a is None:
            return False
        return (
            a.get("source") == b.get("source")
            and a.get("rule_id") == b.get("rule_id")
            and a.get("staged_index") == b.get("staged_index")
        )

    def _on_delete_entry(self, row_idx: int) -> None:
        if row_idx < 0 or row_idx >= len(self._row_entries):
            return
        entry = self._row_entries[row_idx]
        if self._entries_match(self._editing_target, entry):
            self._cancel_edit()
        if entry["source"] == "staged":
            idx = int(entry["staged_index"])
            if 0 <= idx < len(self._staged_rules):
                del self._staged_rules[idx]
                if (
                    self._editing_target is not None
                    and self._editing_target.get("source") == "staged"
                ):
                    edit_idx = int(self._editing_target["staged_index"])
                    if edit_idx > idx:
                        self._editing_target["staged_index"] = edit_idx - 1
        else:
            self.storage.delete_pronunciation_rule(int(entry["rule_id"]))
        self.status_label.setText("")
        self._refresh_table()

    def _build_test_payload(
        self,
    ) -> tuple[str, list[PronunciationRule], str] | None:
        """Return (sample_text, pronunciation_rules, resolved_language) for Test Hear."""
        pat = self.pattern_input.text().strip()
        rep = self.replacement_input.text().strip()
        if not pat and not rep:
            warning_dialog(
                self,
                "Preview",
                "Enter a word or pronunciation to preview.",
                tokens=self.tokens,
            )
            return None

        saved_rules = self._effective_rules(exclude=self._editing_target)

        if pat and rep:
            try:
                draft = self._read_draft_rule()
            except PronunciationRuleError as exc:
                warning_dialog(
                    self, "Invalid Pronunciation Rule", str(exc), tokens=self.tokens
                )
                return None
            # Place draft rule first so uncommitted edits always take precedence.
            rules = [draft, *saved_rules]
            if draft.match_type != "regex":
                applied = apply_pronunciation_rules(draft.pattern, rules)
                if applied != draft.pattern or draft.pattern == draft.replacement:
                    sample_text = draft.pattern
                    spoken_text = applied
                else:
                    sample_text = draft.replacement
                    spoken_text = draft.replacement
                    rules = []
            else:
                sample_text = draft.replacement
                spoken_text = draft.replacement
                rules = []
        elif rep:
            sample_text = rep
            spoken_text = rep
            rules = []
        else:
            sample_text = pat
            rules = saved_rules
            spoken_text = apply_pronunciation_rules(sample_text, rules)

        lang = infer_language_for_text(spoken_text, fallback=self._active_language())
        return sample_text, rules, lang

    def _on_test_hear(self) -> None:
        if self._is_testing:
            self._stop_test_audio()
            return

        payload = self._build_test_payload()
        if payload is None:
            return
        sample_text, rules, lang = payload

        self._stop_test_audio(reset_thread=False)
        self._is_testing = True
        self._synthesis_done = False
        self.test_btn.setText("Stop")
        set_button_icon(
            self.test_btn, "pause", self.tokens.brand_text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        spoken_preview = apply_pronunciation_rules(sample_text, rules)
        self.status_label.setText(f"Preparing preview: “{spoken_preview}”")

        self._active_req_id = self._preview_thread.request_preview(
            sample_text,
            self._voice,
            self._speed,
            engine=self._engine,
            device_mode=self._device_mode,
            language=lang,
            accent=self._accent,
            accent_strength=self._accent_strength,
            emotion=self._emotion,
            emotion_strength=self._emotion_strength,
            pitch=self._pitch,
            expressiveness=self._expressiveness,
            pronunciation_rules=rules,
        )

    def _stop_if_testing(self) -> None:
        if self._is_testing:
            self._stop_test_audio()

    def _reset_test_ui(self) -> None:
        self._is_testing = False
        self._synthesis_done = False
        self._pending_paths.clear()
        self.test_btn.setText("Preview")
        set_button_icon(
            self.test_btn,
            "volume-2",
            self.tokens.brand_text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )

    def _stop_test_audio(self, *, reset_thread: bool = True) -> None:
        self._reset_test_ui()
        if reset_thread:
            self._active_req_id += 1
            self._preview_thread.stop_preview()
        self._player.stop()
        self._player.setSource(QUrl())

    def _play_next_chunk(self) -> None:
        if not self._pending_paths:
            return
        next_path = self._pending_paths.pop(0)
        self._player.setSource(QUrl.fromLocalFile(next_path))
        self._player.play()
        self.status_label.setText("Playing preview...")

    def _on_chunk_ready(self, path: str, req_id: int) -> None:
        if not self._is_testing or req_id != self._active_req_id:
            return
        if is_media_player_busy(self._player):
            self._pending_paths.append(path)
            return
        self._player.setSource(QUrl.fromLocalFile(path))
        self._player.play()
        self.status_label.setText("Playing preview...")

    def _on_synthesis_finished(self) -> None:
        if not self._is_testing:
            return
        self._synthesis_done = True
        media_status = self._player.mediaStatus()
        idle_statuses = (
            QMediaPlayer.MediaStatus.NoMedia,
            QMediaPlayer.MediaStatus.EndOfMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
        )
        if (
            not self._pending_paths
            and self._player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
            and media_status in idle_statuses
        ):
            self._stop_test_audio(reset_thread=False)
            self.status_label.setText("")

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if not self._is_testing:
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._pending_paths:
                self._play_next_chunk()
            elif self._synthesis_done:
                self._reset_test_ui()
                self.status_label.setText("")

    def _on_player_error(self, _error: QMediaPlayer.Error, msg: str) -> None:
        if not self._is_testing:
            return
        self._stop_test_audio()
        detail = msg.strip() or "Audio device could not play preview."
        self.status_label.setText(detail)
        warning_dialog(self, "Preview failed", detail, tokens=self.tokens)

    def _on_preview_failed(self, msg: str, req_id: int = 0) -> None:
        if req_id and req_id != self._active_req_id:
            return
        self._stop_test_audio(reset_thread=False)
        self.status_label.setText(msg)
        warning_dialog(self, "Preview failed", msg, tokens=self.tokens)

    def _cleanup_resources(self, *, park_engine: bool = False) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._stop_test_audio(reset_thread=True)
        if park_engine:
            self._preview_thread.cleanup(park_engine=True)
        else:
            self._preview_thread.cleanup()
        try:
            self._player.setAudioOutput(None)
            self._player.deleteLater()
            self._audio_output.deleteLater()
        except Exception:
            pass

    def accept(self) -> None:
        self._cleanup_resources(park_engine=True)
        super().accept()

    def reject(self) -> None:
        if self._staged_mode:
            self._staged_rules = list(self._initial_staged_rules)
        self._cleanup_resources()
        super().reject()

    def _on_header_section_resized(
        self, _index: int, _old_size: int, _new_size: int
    ) -> None:
        if not self._auto_sizing_columns and self.isVisible():
            self._columns_user_resized = True

    def _distribute_table_columns(self) -> None:
        if self._columns_user_resized:
            return
        avail_w = self.table.viewport().width()
        if avail_w <= 200:
            return
        actions_w = 88
        match_w = 118
        scope_w = 156 if avail_w >= 620 else max(110, avail_w // 4)
        flex_w = max(80, avail_w - actions_w - match_w - scope_w)
        pat_w = flex_w // 2
        rep_w = flex_w - pat_w
        self._auto_sizing_columns = True
        try:
            self.table.setColumnWidth(0, pat_w)
            self.table.setColumnWidth(1, rep_w)
            self.table.setColumnWidth(2, match_w)
            self.table.setColumnWidth(3, scope_w)
            self.table.setColumnWidth(4, actions_w)
        finally:
            self._auto_sizing_columns = False

    def _fit_to_screen(self, *, finalize_center: bool = False) -> None:
        if self.isVisible():
            fit_dialog_to_screen(self, center_on_screen=not self._centered_once)
            if finalize_center:
                self._centered_once = True
            self._distribute_table_columns()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._distribute_table_columns()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._fit_to_screen(finalize_center=False)
        QTimer.singleShot(0, lambda: self._fit_to_screen(finalize_center=True))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cleanup_resources()
        super().closeEvent(event)
