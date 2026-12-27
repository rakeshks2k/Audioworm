"""Single-page Settings view: Theme, Storage usage, and About / Licenses."""

from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.core.languages import DEFAULT_LANGUAGE
from app.core.paths import licenses_file_path
from app.core.storage import (
    VALID_GEN_SPEED_MAX,
    VALID_GEN_SPEED_MIN,
    BookStorage,
)
from app.core.tts_engine import (
    DEFAULT_ENGINE,
    default_voice_for_engine,
    list_voices_for_engine,
)
from app.core.zonos3_engine import DEVICE_MODE_LABELS, DEVICE_MODES
from app.ui import strings
from app.ui.theme import (
    ICON_MD,
    ICON_TEXT_GAP,
    ThemeTokens,
    attach_slider_reset,
    load_logo_pixmap,
    set_button_icon,
    ui_font,
)


def _licenses_text() -> str:
    path = licenses_file_path()
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return "Third-party license notices are packaged in THIRD_PARTY_LICENSES.txt."


def format_bytes(num_bytes: int) -> str:
    """Format byte count into human-readable KB/MB/GB text."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


class _DiskUsageSignals(QObject):
    # Use object for byte count so libraries > 2 GiB never overflow 32-bit Signal(int)
    computed = Signal(int, object)  # generation_token, bytes_used


class _DiskUsageWorker(QRunnable):
    """Calculates total library folder size off the GUI thread."""

    def __init__(self, storage: BookStorage, gen: int, signals: _DiskUsageSignals) -> None:
        super().__init__()
        self._storage = storage
        self._gen = gen
        self._signals = signals

    def run(self) -> None:
        try:
            used = self._storage.library_disk_usage_bytes()
        except OSError:
            used = 0
        try:
            self._signals.computed.emit(self._gen, used)
        except RuntimeError:
            pass


class SettingsView(QWidget):
    """Settings page with Theme selector, Storage stats, and About info."""

    theme_changed = Signal(str)
    clear_data_requested = Signal()

    def __init__(
        self, storage: BookStorage, tokens: ThemeTokens, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self._speed_save_timer = QTimer(self)
        self._speed_save_timer.setSingleShot(True)
        self._speed_save_timer.setInterval(200)
        self._speed_save_timer.timeout.connect(self._flush_default_speed)
        self._pending_gen_speed: float | None = None
        self._storage_dirty = True
        self._disk_scan_gen = 0
        self._disk_signals = _DiskUsageSignals(self)
        self._disk_signals.computed.connect(self._on_disk_usage_computed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        host = QWidget(scroll)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(32, 24, 32, 32)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title = QLabel(strings.SETTINGS_TITLE, host)
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        def _make_card(heading_text: str) -> tuple[QFrame, QVBoxLayout]:
            card = QFrame(host)
            card.setObjectName("Card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(24, 20, 24, 20)
            cl.setSpacing(14)
            hdr = QLabel(heading_text, card)
            hdr.setObjectName("SectionTitle")
            cl.addWidget(hdr)
            return card, cl

        def _add_divider(parent_card: QFrame, cl: QVBoxLayout) -> None:
            div = QFrame(parent_card)
            div.setObjectName("SettingDivider")
            div.setFixedHeight(1)
            cl.addWidget(div)

        def _make_setting_row(
            parent_card: QFrame, heading: str, subtext: str
        ) -> QHBoxLayout:
            row = QHBoxLayout()
            row.setContentsMargins(0, 2, 0, 2)
            row.setSpacing(20)
            text_col = QVBoxLayout()
            text_col.setSpacing(3)
            lbl = QLabel(heading, parent_card)
            lbl.setFont(ui_font(14, semibold=True))
            text_col.addWidget(lbl)
            sub = QLabel(subtext, parent_card)
            sub.setObjectName("Caption")
            sub.setWordWrap(True)
            text_col.addWidget(sub)
            row.addLayout(text_col, 1)
            return row

        # Appearance card
        app_card, app_l = _make_card(strings.SETTINGS_APPEARANCE)

        theme_row = _make_setting_row(
            app_card,
            strings.SETTINGS_THEME_LABEL,
            "Choose Dark, Light, or Sepia mode, or follow your Windows setting.",
        )
        self.theme_combo = QComboBox(app_card)
        self.theme_combo.setAccessibleName(strings.SETTINGS_THEME_LABEL)
        self.theme_combo.setMinimumWidth(240)
        self.theme_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.theme_combo.addItem(strings.SETTINGS_THEME_SYSTEM, "system")
        self.theme_combo.addItem(strings.SETTINGS_THEME_DARK, "dark")
        self.theme_combo.addItem(strings.SETTINGS_THEME_LIGHT, "light")
        self.theme_combo.addItem(strings.SETTINGS_THEME_SEPIA, "sepia")
        saved_theme = self.storage.get_setting("theme", "system")
        idx = self.theme_combo.findData(saved_theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_selected)
        theme_row.addWidget(self.theme_combo)
        app_l.addLayout(theme_row)
        layout.addWidget(app_card)

        # Default narration card
        voice_card, voice_l = _make_card(strings.SETTINGS_PLAYBACK)

        saved_engine = self.storage.get_default_engine()

        dev_row = _make_setting_row(
            voice_card,
            strings.SETTINGS_DEVICE_LABEL,
            "Auto uses your GPU when available for faster ZONOS3-Mini speech synthesis.",
        )
        self.device_combo = QComboBox(voice_card)
        self.device_combo.setAccessibleName(strings.SETTINGS_DEVICE_LABEL)
        self.device_combo.setMinimumWidth(280)
        self.device_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for mode in DEVICE_MODES:
            self.device_combo.addItem(DEVICE_MODE_LABELS[mode], mode)
        saved_device = self.storage.get_device_mode()
        d_idx = self.device_combo.findData(saved_device)
        if d_idx >= 0:
            self.device_combo.setCurrentIndex(d_idx)
        self.device_combo.currentIndexChanged.connect(self._on_device_mode_changed)
        dev_row.addWidget(self.device_combo)
        voice_l.addLayout(dev_row)
        _add_divider(voice_card, voice_l)

        v_row = _make_setting_row(
            voice_card,
            strings.SETTINGS_VOICE_LABEL,
            "Default narrator voice pre-selected when adding new books.",
        )
        self.voice_combo = QComboBox(voice_card)
        self.voice_combo.setAccessibleName(strings.SETTINGS_VOICE_LABEL)
        self.voice_combo.setMinimumWidth(280)
        self.voice_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        saved_voice = self.storage.get_setting(
            "default_voice", default_voice_for_engine(saved_engine)
        )
        self._populate_default_voices(saved_engine, saved_voice)
        self.voice_combo.currentIndexChanged.connect(self._on_default_voice_changed)
        v_row.addWidget(self.voice_combo)
        voice_l.addLayout(v_row)
        _add_divider(voice_card, voice_l)

        s_row = _make_setting_row(
            voice_card,
            strings.SETTINGS_SPEED_LABEL,
            "Default narration speaking pace used when generating new audiobooks.",
        )
        self.gen_speed_lbl = QLabel("", voice_card)
        self.gen_speed_lbl.setObjectName("Caption")
        self.gen_speed_lbl.setMinimumWidth(44)
        self.gen_speed_lbl.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        s_row.addWidget(self.gen_speed_lbl)
        self.gen_speed_slider = QSlider(Qt.Orientation.Horizontal, voice_card)
        self.gen_speed_slider.setAccessibleName(strings.SETTINGS_SPEED_LABEL)
        min_v = int(round(VALID_GEN_SPEED_MIN * 100))
        max_v = int(round(VALID_GEN_SPEED_MAX * 100))
        self.gen_speed_slider.setRange(min_v, max_v)
        self.gen_speed_slider.setSingleStep(5)
        self.gen_speed_slider.setFixedWidth(220)
        try:
            saved_speed = float(self.storage.get_setting("default_gen_speed", "1.0"))
        except ValueError:
            saved_speed = 1.0
        self.gen_speed_slider.setValue(
            max(min_v, min(max_v, int(round(saved_speed * 100))))
        )
        self.gen_speed_lbl.setText(f"{self.gen_speed_slider.value() / 100.0:.2f}x")
        self.gen_speed_slider.valueChanged.connect(self._on_default_speed_changed)
        self.gen_speed_slider.sliderReleased.connect(self._flush_default_speed)
        attach_slider_reset(
            self.gen_speed_slider,
            100,
            tooltip="Double-click handle to reset (1.00x)",
        )
        s_row.addWidget(self.gen_speed_slider)
        voice_l.addLayout(s_row)
        _add_divider(voice_card, voice_l)

        pron_row = _make_setting_row(
            voice_card,
            "Custom pronunciations",
            "Teach custom word, character name, and acronym respellings across books.",
        )
        self.pronunciation_btn = QPushButton(strings.BTN_PRONUNCIATION, voice_card)
        self.pronunciation_btn.setMinimumWidth(200)
        self.pronunciation_btn.clicked.connect(self._open_pronunciation_dialog)
        pron_row.addWidget(self.pronunciation_btn)
        voice_l.addLayout(pron_row)
        layout.addWidget(voice_card)

        # Offline translation card
        trans_card, trans_l = _make_card(strings.SETTINGS_TRANSLATION)
        tq_row = _make_setting_row(
            trans_card,
            strings.SETTINGS_TRANSLATION_QUALITY_LABEL,
            "Choose higher accuracy or quicker offline translation for long books.",
        )
        self.translation_quality_combo = QComboBox(trans_card)
        self.translation_quality_combo.setAccessibleName(
            strings.SETTINGS_TRANSLATION_QUALITY_LABEL
        )
        self.translation_quality_combo.setMinimumWidth(280)
        self.translation_quality_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.translation_quality_combo.addItem(
            strings.SETTINGS_TRANSLATION_QUALITY_BALANCED, "balanced"
        )
        self.translation_quality_combo.addItem(
            strings.SETTINGS_TRANSLATION_QUALITY_FAST, "fast"
        )
        saved_tq = self.storage.get_translation_quality()
        tq_idx = self.translation_quality_combo.findData(saved_tq)
        if tq_idx >= 0:
            self.translation_quality_combo.setCurrentIndex(tq_idx)
        self.translation_quality_combo.currentIndexChanged.connect(
            self._on_translation_quality_changed
        )
        tq_row.addWidget(self.translation_quality_combo)
        trans_l.addLayout(tq_row)
        layout.addWidget(trans_card)

        # Storage card
        stor_card, stor_l = _make_card(strings.SETTINGS_STORAGE)

        space_row = QHBoxLayout()
        space_row.setContentsMargins(0, 2, 0, 2)
        space_row.setSpacing(20)
        stor_info = QVBoxLayout()
        stor_info.setSpacing(4)
        self.space_lbl = QLabel("", stor_card)
        self.space_lbl.setFont(ui_font(14, semibold=True))
        stor_info.addWidget(self.space_lbl)
        folder_lbl = QLabel(
            f"{strings.SETTINGS_FOLDER_LABEL}: {self.storage.library_dir}", stor_card
        )
        folder_lbl.setObjectName("Caption")
        folder_lbl.setWordWrap(True)
        stor_info.addWidget(folder_lbl)
        space_row.addLayout(stor_info, 1)

        self.open_folder_btn = QPushButton(strings.SETTINGS_OPEN_FOLDER, stor_card)
        self.open_folder_btn.clicked.connect(self._open_library_folder)
        space_row.addWidget(self.open_folder_btn)

        self.clear_data_btn = QPushButton("Clear all data", stor_card)
        self.clear_data_btn.clicked.connect(self._confirm_clear_data)
        space_row.addWidget(self.clear_data_btn)
        stor_l.addLayout(space_row)
        layout.addWidget(stor_card)

        # About card
        about_card, about_l = _make_card(strings.SETTINGS_ABOUT)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(12)
        about_logo = QLabel(about_card)
        about_logo.setFixedSize(36, 36)
        about_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        about_logo.setPixmap(load_logo_pixmap(36))
        brand_row.addWidget(about_logo, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_title = QLabel(strings.APP_NAME, about_card)
        brand_row.addWidget(brand_title, 0, Qt.AlignmentFlag.AlignVCenter)
        brand_row.addStretch(1)
        about_l.addLayout(brand_row)
        note = QLabel(strings.SETTINGS_COPYRIGHT_NOTE, about_card)
        note.setObjectName("Caption")
        note.setWordWrap(True)
        about_l.addWidget(note)

        self.licenses_box = QPlainTextEdit(about_card)
        self.licenses_box.setReadOnly(True)
        self.licenses_box.setMinimumHeight(180)
        self._licenses_loaded = False
        about_l.addWidget(self.licenses_box)
        layout.addWidget(about_card)

        self._cards = (app_card, trans_card, voice_card, stor_card, about_card)

        scroll.setWidget(host)
        outer.addWidget(scroll)

        self.apply_theme(tokens)

    def apply_theme(self, tokens: ThemeTokens) -> None:
        self.tokens = tokens
        set_button_icon(
            self.open_folder_btn,
            "folder-open",
            tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        set_button_icon(
            self.pronunciation_btn, "edit-2", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        set_button_icon(
            self.clear_data_btn, "trash-2", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )

    def mark_storage_dirty(self) -> None:
        """Flag library disk usage as stale; rescans asynchronously when visible."""
        self._storage_dirty = True
        if self.isVisible():
            self._start_disk_usage_scan()

    def _start_disk_usage_scan(self) -> None:
        self._storage_dirty = False
        self._disk_scan_gen += 1
        gen = self._disk_scan_gen
        self.space_lbl.setText(f"{strings.SETTINGS_SPACE_LABEL}: Calculating...")
        worker = _DiskUsageWorker(self.storage, gen, self._disk_signals)
        QThreadPool.globalInstance().start(worker)

    def _on_disk_usage_computed(self, gen: int, used: int) -> None:
        if gen != self._disk_scan_gen:
            return
        self.space_lbl.setText(f"{strings.SETTINGS_SPACE_LABEL}: {format_bytes(used)}")

    def refresh(self) -> None:
        if not self._licenses_loaded:
            self.licenses_box.setPlainText(_licenses_text())
            self._licenses_loaded = True
        if not self.isVisible():
            self._storage_dirty = True
            return
        self._start_disk_usage_scan()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._licenses_loaded:
            self.licenses_box.setPlainText(_licenses_text())
            self._licenses_loaded = True
        if self._storage_dirty:
            self._start_disk_usage_scan()

    def _on_theme_selected(self) -> None:
        pref = str(self.theme_combo.currentData() or "system")
        self.storage.set_setting("theme", pref)
        self.theme_changed.emit(pref)

    def _populate_default_voices(self, engine_id: str, preferred_voice: str | None) -> None:
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        for v in list_voices_for_engine(engine_id):
            self.voice_combo.addItem(v.label, v.voice_id)
        target = preferred_voice or default_voice_for_engine(engine_id)
        v_idx = self.voice_combo.findData(target)
        if v_idx < 0:
            v_idx = self.voice_combo.findData(default_voice_for_engine(engine_id))
        if v_idx >= 0:
            self.voice_combo.setCurrentIndex(v_idx)
        self.voice_combo.blockSignals(False)

    def _on_device_mode_changed(self) -> None:
        mode = str(self.device_combo.currentData() or "auto")
        self.storage.set_device_mode(mode)

    def _on_translation_quality_changed(self) -> None:
        mode = str(self.translation_quality_combo.currentData() or "balanced")
        self.storage.set_translation_quality(mode)

    def _on_default_voice_changed(self) -> None:
        fallback = default_voice_for_engine(DEFAULT_ENGINE)
        self.storage.set_setting(
            "default_voice", str(self.voice_combo.currentData() or fallback)
        )

    def _open_pronunciation_dialog(self) -> None:
        from app.ui.pronunciation_dialog import PronunciationDialog

        device_mode = str(self.device_combo.currentData() or "auto")
        voice = str(
            self.voice_combo.currentData() or default_voice_for_engine(DEFAULT_ENGINE)
        )
        speed = round(self.gen_speed_slider.value() / 100.0, 2)
        dlg = PronunciationDialog(
            self.storage,
            self.tokens,
            engine=DEFAULT_ENGINE,
            voice=voice,
            speed=speed,
            device_mode=device_mode,
            language=DEFAULT_LANGUAGE,
            parent=self,
        )
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _flush_default_speed(self) -> None:
        if self._pending_gen_speed is not None:
            self.storage.set_setting("default_gen_speed", f"{self._pending_gen_speed:.2f}")
            self._pending_gen_speed = None

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if self._speed_save_timer.isActive():
            self._speed_save_timer.stop()
        self._flush_default_speed()
        super().hideEvent(event)

    def _on_default_speed_changed(self, value: int) -> None:
        speed = round(value / 100.0, 2)
        self.gen_speed_lbl.setText(f"{speed:.2f}x")
        self._pending_gen_speed = speed
        if self.gen_speed_slider.isSliderDown():
            self._speed_save_timer.start()
        else:
            self._speed_save_timer.stop()
            self._flush_default_speed()

    def _open_library_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.storage.library_dir)))

    def _confirm_clear_data(self) -> None:
        from app.ui.theme import confirm_dialog

        if confirm_dialog(
            self,
            "Clear all data",
            "Delete every book, generated audiobook, cover, and bookmark from this PC?",
            tokens=self.tokens,
            confirm_label="Clear data",
        ):
            self.clear_data_requested.emit()
