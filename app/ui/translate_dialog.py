"""Clean two-screen modal dialog to translate a book between the 43 ZONOS3-Mini languages."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.languages import (
    DEFAULT_LANGUAGE,
    ZONOS3_LANGUAGES,
    country_for_language,
    flores_code_for_language,
    format_language_with_script,
    get_language_option,
    list_countries,
    list_languages_for_country,
    normalize_language,
)
from app.core.storage import BookStorage
from app.core.translator import is_translation_model_available
from app.core.tts_engine import default_voice_for_engine
from app.ui import strings
from app.ui.theme import (
    ICON_MD,
    ICON_TEXT_GAP,
    ThemeTokens,
    dialog_editor_stylesheet,
    fit_dialog_to_screen,
    set_button_icon,
    ui_font,
)
from app.ui.voice_preview import VoiceSelectorWidget

_STEP_LANGUAGE = 0
_STEP_VOICE = 1

_STEP0_SIZE = (540, 420)
_STEP1_SIZE = (620, 526)


class _ToggleCard(QFrame):
    """Clickable option card matching VoicePickerDialog's Character Voices row."""

    def __init__(self, checkbox: QCheckBox, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checkbox = checkbox
        self.setObjectName("Card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if child is not self._checkbox:
                self._checkbox.toggle()
                event.accept()
                return
        super().mouseReleaseEvent(event)


class TranslateDialog(QDialog):
    """Translate language picker with optional second screen for voice customization."""

    def __init__(
        self,
        storage: BookStorage,
        tokens: ThemeTokens,
        book_title: str,
        *,
        source_language: str = DEFAULT_LANGUAGE,
        default_target_language: str = "kn",
        preview_text: str = "",
        default_generate_audio: bool = False,
        models_ok: bool = True,
        models_error: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self._models_ok = bool(models_ok)
        self._models_error = str(models_error or "")
        self._source_language = normalize_language(source_language)
        self._cleaned_up = False
        self._centered_once = False

        self.setObjectName("TranslateDialog")
        self.setWindowTitle(f"{strings.ACTION_TRANSLATE}: {book_title}")
        self.setModal(True)
        self.setMinimumSize(500, 380)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "TranslateDialog"))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        # Shared clean header (no stepper, no stretched pill box)
        header_col = QVBoxLayout()
        header_col.setContentsMargins(0, 0, 0, 0)
        header_col.setSpacing(3)

        heading = QLabel(book_title, self)
        heading.setObjectName("SectionTitle")
        heading.setWordWrap(True)
        header_col.addWidget(heading)

        self.subtitle_lbl = QLabel("", self)
        self.subtitle_lbl.setWordWrap(True)
        self.subtitle_lbl.setStyleSheet(f"color: {tokens.text_secondary}; font-size: 13px;")
        header_col.addWidget(self.subtitle_lbl)

        self.gen_time_note = QLabel(strings.GEN_TIME_NOTE, self)
        self.gen_time_note.setObjectName("Caption")
        self.gen_time_note.setWordWrap(True)
        self.gen_time_note.hide()
        header_col.addWidget(self.gen_time_note)

        root.addLayout(header_col)

        # Two-screen stacked body
        self.stack = QStackedWidget(self)
        self.stack.setObjectName("WizardStack")
        root.addWidget(self.stack, 1)

        # --- Screen 1: Language & optional audio toggle ---
        self.step_lang = QWidget(self.stack)
        self.step_lang.setObjectName("WizardPage")
        lang_page_layout = QVBoxLayout(self.step_lang)
        lang_page_layout.setContentsMargins(0, 6, 0, 4)
        lang_page_layout.setSpacing(14)

        lang_card = QFrame(self.step_lang)
        lang_card.setObjectName("Card")
        grid = QGridLayout(lang_card)
        grid.setContentsMargins(16, 14, 16, 16)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        from_lbl = QLabel("Book language (auto-detected)", lang_card)
        from_lbl.setObjectName("Caption")
        grid.addWidget(from_lbl, 0, 0, 1, 2)

        self.src_lang_combo = QComboBox(lang_card)
        self.src_lang_combo.setAccessibleName("Source book language")
        for opt in ZONOS3_LANGUAGES:
            self.src_lang_combo.addItem(format_language_with_script(opt.code), opt.code)
        src_idx = self.src_lang_combo.findData(self._source_language)
        if src_idx >= 0:
            self.src_lang_combo.setCurrentIndex(src_idx)
        self.src_lang_combo.currentIndexChanged.connect(self._on_src_lang_changed)
        grid.addWidget(self.src_lang_combo, 1, 0, 1, 2)

        country_lbl = QLabel("Country", lang_card)
        country_lbl.setObjectName("Caption")
        lang_lbl = QLabel("Language", lang_card)
        lang_lbl.setObjectName("Caption")
        grid.addWidget(country_lbl, 2, 0)
        grid.addWidget(lang_lbl, 2, 1)

        self.tgt_country_combo = QComboBox(lang_card)
        self.tgt_country_combo.setAccessibleName("Target country")
        self.tgt_lang_combo = QComboBox(lang_card)
        self.tgt_lang_combo.setAccessibleName("Target language")
        for c in list_countries():
            self.tgt_country_combo.addItem(c, c)
        grid.addWidget(self.tgt_country_combo, 3, 0)
        grid.addWidget(self.tgt_lang_combo, 3, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lang_page_layout.addWidget(lang_card)

        # Optional audiobook card matching VoicePickerDialog's Character Voices row
        self.generate_audio_chk = QCheckBox("", self.step_lang)
        self.generate_audio_chk.setAccessibleName(strings.TRANSLATE_GEN_AUDIO_TITLE)
        self.generate_audio_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_audio_chk.setStyleSheet("spacing: 0px;")
        self.generate_audio_chk.setChecked(bool(default_generate_audio))

        audio_card = _ToggleCard(self.generate_audio_chk, self.step_lang)
        ac_l = QHBoxLayout(audio_card)
        ac_l.setContentsMargins(16, 12, 16, 12)
        ac_l.setSpacing(12)

        ac_text = QVBoxLayout()
        ac_text.setContentsMargins(0, 0, 0, 0)
        ac_text.setSpacing(2)
        audio_title = QLabel(strings.TRANSLATE_GEN_AUDIO_TITLE, audio_card)
        audio_title.setFont(ui_font(13, semibold=True))
        ac_text.addWidget(audio_title)
        audio_desc = QLabel(strings.TRANSLATE_GEN_AUDIO_DESC, audio_card)
        audio_desc.setObjectName("Caption")
        audio_desc.setWordWrap(True)
        ac_text.addWidget(audio_desc)
        ac_l.addLayout(ac_text, 1)
        ac_l.addWidget(self.generate_audio_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        lang_page_layout.addWidget(audio_card)

        self.status_lbl = QLabel("", self.step_lang)
        self.status_lbl.setObjectName("ErrorText")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.hide()
        lang_page_layout.addWidget(self.status_lbl)

        lang_page_layout.addStretch(1)
        self.stack.addWidget(self.step_lang)

        # --- Screen 2: Voice & delivery (matches VoicePickerDialog) ---
        default_engine = self.storage.get_default_engine()
        default_device = self.storage.get_device_mode()
        default_voice = self.storage.get_setting(
            "default_voice", default_voice_for_engine(default_engine)
        )
        try:
            default_speed = float(self.storage.get_setting("default_gen_speed", "1.0"))
        except ValueError:
            default_speed = 1.0

        tgt_norm = normalize_language(default_target_language)
        if normalize_language(source_language) == tgt_norm:
            tgt_norm = "kn" if normalize_language(source_language) != "kn" else "en_us"

        self.voice_scroll = QScrollArea(self.stack)
        self.voice_scroll.setObjectName("WizardScroll")
        self.voice_scroll.setWidgetResizable(True)
        self.voice_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.voice_scroll.viewport().setAutoFillBackground(False)
        self.voice_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        voice_host = QWidget(self.voice_scroll)
        voice_host.setObjectName("WizardPage")
        voice_host_layout = QVBoxLayout(voice_host)
        voice_host_layout.setContentsMargins(0, 2, 6, 0)
        voice_host_layout.setSpacing(8)
        voice_host_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.voice_selector = VoiceSelectorWidget(
            self.tokens,
            preview_text=preview_text or get_language_option(tgt_norm).sample_text,
            default_voice=default_voice,
            default_speed=default_speed,
            parent=voice_host,
            default_engine=default_engine,
            default_device_mode=default_device,
            default_language=tgt_norm,
            storage=self.storage,
            show_language_badge=False,
        )
        voice_host_layout.addWidget(self.voice_selector)
        self.voice_scroll.setWidget(voice_host)
        self.stack.addWidget(self.voice_scroll)

        # Shared pinned footer (exact match with VoicePickerDialog)
        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(10)

        self.left_btn = QPushButton(strings.BTN_CANCEL, self)
        self.left_btn.setObjectName("DialogSecondaryButton")
        self.left_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.left_btn.clicked.connect(self._on_left_clicked)
        footer.addWidget(self.left_btn)
        footer.addStretch(1)

        self.start_btn = QPushButton(strings.ACTION_TRANSLATE, self)
        self.start_btn.setObjectName("PrimaryButton")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self._on_primary_clicked)
        footer.addWidget(self.start_btn)
        root.addLayout(footer)

        self.generate_audio_chk.toggled.connect(self._on_gen_toggled)
        self.tgt_country_combo.currentIndexChanged.connect(self._on_tgt_country_changed)
        self.tgt_lang_combo.currentIndexChanged.connect(self._on_tgt_lang_changed)

        self._set_combo_pair(self.tgt_country_combo, self.tgt_lang_combo, tgt_norm)
        self._set_step(_STEP_LANGUAGE)
        self._validate_pair()

    def _populate_lang_combo(
        self, combo: QComboBox, country: str, preferred: str | None = None
    ) -> None:
        combo.blockSignals(True)
        combo.clear()
        for opt in list_languages_for_country(country):
            combo.addItem(opt.label, opt.code)
        if preferred:
            idx = combo.findData(normalize_language(preferred))
            if idx >= 0:
                combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _set_combo_pair(
        self, country_combo: QComboBox, lang_combo: QComboBox, code: str
    ) -> None:
        country = country_for_language(code)
        country_combo.blockSignals(True)
        c_idx = country_combo.findData(country)
        if c_idx >= 0:
            country_combo.setCurrentIndex(c_idx)
        country_combo.blockSignals(False)
        self._populate_lang_combo(lang_combo, country, preferred=code)

    def _language_pair_label(self) -> str:
        src_opt = get_language_option(self._source_language)
        tgt_opt = get_language_option(self.target_language())
        return f"{src_opt.label} \u2192 {tgt_opt.label}"

    def _on_src_lang_changed(self) -> None:
        code = self.src_lang_combo.currentData()
        if code:
            self._source_language = normalize_language(str(code))
            self._sync_chrome()
            self._validate_pair()

    def _on_tgt_country_changed(self) -> None:
        country = str(self.tgt_country_combo.currentData() or "India")
        self._populate_lang_combo(self.tgt_lang_combo, country)
        self._on_tgt_lang_changed()

    def _on_tgt_lang_changed(self) -> None:
        tgt = self.target_language()
        self.voice_selector.set_language(tgt, auto_detected=False)
        self.voice_selector.set_preview_text(get_language_option(tgt).sample_text)
        if self.stack.currentIndex() == _STEP_VOICE:
            self._sync_chrome()
        self._validate_pair()

    def _sync_chrome(self) -> None:
        step = self.stack.currentIndex()
        want_audio = self.generate_audio_chk.isChecked()
        if step == _STEP_LANGUAGE:
            self.gen_time_note.hide()
            self.subtitle_lbl.setText("Translate this book offline for Reading Mode.")
            self.left_btn.setText(strings.BTN_CANCEL)
            set_button_icon(
                self.left_btn,
                "x",
                self.tokens.text_secondary,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
            if want_audio:
                self.start_btn.setText(strings.BTN_NEXT_CHOOSE_VOICE)
                set_button_icon(
                    self.start_btn,
                    "chevron-right",
                    self.tokens.on_brand,
                    size=ICON_MD,
                    gap=ICON_TEXT_GAP,
                )
            else:
                self.start_btn.setText(strings.ACTION_TRANSLATE)
                set_button_icon(
                    self.start_btn,
                    "globe",
                    self.tokens.on_brand,
                    size=ICON_MD,
                    gap=ICON_TEXT_GAP,
                )
        else:
            self.gen_time_note.show()
            self.subtitle_lbl.setText(
                f"{self._language_pair_label()} \u00b7 Choose narrator voice and delivery."
            )
            self.left_btn.setText(strings.BTN_BACK)
            set_button_icon(
                self.left_btn,
                "chevron-left",
                self.tokens.text_secondary,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
            self.start_btn.setText(strings.BTN_TRANSLATE_GENERATE)
            set_button_icon(
                self.start_btn,
                "headphones",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )

    def _center_on_parent(self) -> None:
        """Center this dialog over the parent application window within screen bounds."""
        parent = self.parentWidget()
        screen = (
            parent.window().screen()
            if parent is not None
            else (self.screen() or QApplication.primaryScreen())
        )
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        if not avail.isValid():
            return

        fg = self.frameGeometry()
        g = self.geometry()
        frame_w = max(0, fg.width() - g.width()) if fg.isValid() and g.isValid() else 0
        frame_h = max(0, fg.height() - g.height()) if fg.isValid() and g.isValid() else 0
        total_w = self.width() + frame_w
        total_h = self.height() + frame_h

        if parent is not None and parent.window().isVisible():
            center = parent.window().frameGeometry().center()
        else:
            center = avail.center()

        x = center.x() - total_w // 2
        y = center.y() - total_h // 2
        margin = 16
        min_x = avail.left() + margin
        max_x = max(min_x, avail.right() - total_w - margin + 1)
        min_y = avail.top() + margin
        max_y = max(min_y, avail.bottom() - total_h - margin + 1)
        self.move(max(min_x, min(x, max_x)), max(min_y, min(y, max_y)))

    def _set_step(self, step: int) -> None:
        clamped = _STEP_VOICE if step == _STEP_VOICE else _STEP_LANGUAGE
        self.stack.setCurrentIndex(clamped)
        self._sync_chrome()
        w, h = _STEP1_SIZE if clamped == _STEP_VOICE else _STEP0_SIZE
        self.resize(w, h)
        fit_dialog_to_screen(self)
        self._center_on_parent()
        self._validate_pair()
        # Keep focus off the first combobox so it doesn't flash a green outline on open
        self.start_btn.setFocus(Qt.FocusReason.OtherFocusReason)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            self._center_on_parent()

    def _on_gen_toggled(self, _checked: bool) -> None:
        self._sync_chrome()
        self._validate_pair()

    def _on_left_clicked(self) -> None:
        if self.stack.currentIndex() == _STEP_VOICE:
            self.voice_selector.stop_preview()
            self._set_step(_STEP_LANGUAGE)
        else:
            self.reject()

    def _on_primary_clicked(self) -> None:
        if (
            self.stack.currentIndex() == _STEP_LANGUAGE
            and self.generate_audio_chk.isChecked()
        ):
            self._set_step(_STEP_VOICE)
            return
        self.accept()

    def _validate_pair(self) -> None:
        if not is_translation_model_available():
            self.status_lbl.setText(
                "Offline translation isn't installed. Reinstall Audioworm to enable it."
            )
            self.status_lbl.show()
            self.start_btn.setEnabled(False)
            return

        src_f = flores_code_for_language(self.source_language())
        tgt_f = flores_code_for_language(self.target_language())
        if src_f == tgt_f:
            self.status_lbl.setText("Pick a different language to translate into.")
            self.status_lbl.show()
            self.start_btn.setEnabled(False)
            return

        if self.generate_audio_chk.isChecked() and not self._models_ok:
            self.status_lbl.setText(
                self._models_error
                or "Voice model verification failed. Turn off audio to translate text only."
            )
            self.status_lbl.show()
            self.start_btn.setEnabled(False)
            return

        self.status_lbl.hide()
        self.start_btn.setEnabled(True)

    def current_step(self) -> int:
        return self.stack.currentIndex()

    def source_language(self) -> str:
        return self._source_language

    def target_language(self) -> str:
        return normalize_language(str(self.tgt_lang_combo.currentData() or "kn"))

    def generate_audio(self) -> bool:
        return self.generate_audio_chk.isChecked()

    def _cleanup_once(self) -> None:
        if not self._cleaned_up:
            self._cleaned_up = True
            self.voice_selector.cleanup()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cleanup_once()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cleanup_once()
        super().reject()

    def accept(self) -> None:
        self._cleanup_once()
        super().accept()
