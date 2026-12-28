"""Four-step Add Book dialog: Choose PDF/EPUB, Review chapters & cover, Options, Voice & generate."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent, QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.casting import (
    CastAnalysis,
    CastMember,
    analyze_book_cast,
    merge_cast_with_saved,
)
from app.core.chapters import (
    EditableChapter,
    delete_chapter,
    detect_chapters,
    estimate_listening_seconds,
    merge_with_next,
    rename_chapter,
)
from app.core.epub_import import (
    EpubImportError,
    ExtractedEpub,
    extract_epub_isolated,
)
from app.core.languages import (
    DEFAULT_LANGUAGE,
    ZONOS3_LANGUAGES,
    country_for_language,
    detect_book_language,
    flores_code_for_language,
    format_language_with_script,
    get_language_option,
    language_from_bcp47,
    list_countries,
    list_languages_for_country,
    normalize_language,
)
from app.core.pdf_import import (
    CoverImageError,
    ExtractedPdf,
    PdfImportError,
    extract_pdf_isolated,
    generate_fallback_cover,
    sanitize_cover_bytes,
    sanitize_cover_file,
)
from app.core.storage import DEFAULT_PREVIEW_FALLBACK, BookStorage, extract_preview_excerpt
from app.core.translator import is_translation_model_available
from app.core.tts_engine import default_voice_for_engine
from app.ui import strings
from app.ui.cast_view import VoiceCastPanel
from app.ui.library_view import rounded_cover_pixmap
from app.ui.theme import (
    ICON_MD,
    ICON_TEXT_GAP,
    ThemeTokens,
    WizardStepper,
    dialog_editor_stylesheet,
    ensure_meta_scroll_width,
    fit_dialog_to_screen,
    load_svg_icon,
    set_button_icon,
    ui_font,
    warning_dialog,
)
from app.ui.voice_preview import VoiceSelectorWidget, _ToggleCardFrame

PDF_ERROR_MESSAGES = {
    "not_a_pdf": strings.ERR_NOT_A_PDF,
    "invalid_magic": strings.ERR_PDF_INVALID_MAGIC,
    "too_large": strings.ERR_PDF_TOO_LARGE,
    "too_many_pages": strings.ERR_PDF_TOO_MANY_PAGES,
    "encrypted": strings.ERR_PDF_ENCRYPTED,
    "scanned": strings.ERR_PDF_SCANNED,
    "timeout": strings.ERR_PDF_TIMEOUT,
    "text_limit": strings.ERR_PDF_TEXT_LIMIT,
    "corrupt": strings.ERR_PDF_CORRUPT,
}

EPUB_ERROR_MESSAGES = {
    "not_an_epub": strings.ERR_NOT_AN_EPUB,
    "invalid_magic": strings.ERR_EPUB_INVALID_MAGIC,
    "too_large": strings.ERR_EPUB_TOO_LARGE,
    "encrypted": strings.ERR_EPUB_ENCRYPTED,
    "no_text": strings.ERR_EPUB_NO_TEXT,
    "timeout": strings.ERR_EPUB_TIMEOUT,
    "text_limit": strings.ERR_EPUB_TEXT_LIMIT,
    "corrupt": strings.ERR_EPUB_CORRUPT,
}

IMAGE_ERROR_MESSAGES = {
    "too_large": strings.ERR_IMAGE_TOO_LARGE,
    "corrupt": strings.ERR_IMAGE_CORRUPT,
}


class PdfExtractThread(QThread):
    """Background Qt thread supervising the isolated PDF extraction worker."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, pdf_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pdf_path = pdf_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            result = extract_pdf_isolated(self.pdf_path, cancel_event=self._cancel_event)
            if not self._cancel_event.is_set():
                self.succeeded.emit(result)
        except PdfImportError as exc:
            if exc.code != "cancelled" and not self._cancel_event.is_set():
                self.failed.emit(PDF_ERROR_MESSAGES.get(exc.code, strings.ERR_PDF_CORRUPT))
        except Exception:
            if not self._cancel_event.is_set():
                self.failed.emit(strings.ERR_PDF_CORRUPT)


class EpubExtractThread(QThread):
    """Background Qt thread supervising the isolated EPUB extraction worker."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, epub_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.epub_path = epub_path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            result = extract_epub_isolated(self.epub_path, cancel_event=self._cancel_event)
            if not self._cancel_event.is_set():
                self.succeeded.emit(result)
        except EpubImportError as exc:
            if exc.code != "cancelled" and not self._cancel_event.is_set():
                self.failed.emit(
                    EPUB_ERROR_MESSAGES.get(exc.code, strings.ERR_EPUB_CORRUPT)
                )
        except Exception:
            if not self._cancel_event.is_set():
                self.failed.emit(strings.ERR_EPUB_CORRUPT)


class DropZoneFrame(QFrame):
    """Drag-and-drop PDF receiver frame."""

    file_dropped = Signal(Path)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)

    def _set_dragging(self, active: bool) -> None:
        self.setProperty("dragging", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self._set_dragging(True)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_dragging(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_dragging(False)
        urls = event.mimeData().urls()
        if urls:
            local = urls[0].toLocalFile()
            if local:
                self.file_dropped.emit(Path(local))
                event.acceptProposedAction()
                return
        event.ignore()


def format_duration_short(seconds: int) -> str:
    """Format seconds into a readable short label like '12 min' or '1 hr 15 min'."""
    mins = max(1, int(round(seconds / 60)))
    if mins < 60:
        return f"~{mins} min"
    hrs, rem = divmod(mins, 60)
    return f"~{hrs} hr {rem} min" if rem else f"~{hrs} hr"


MODE_READ_ONLY = "read_only"
MODE_TRANSLATE_READ = "translate_read"
MODE_READ_LISTEN = "read_listen"
MODE_TRANSLATE_LISTEN = "translate_listen"


class _ClickableOptionCard(QFrame):
    """Clickable, keyboard-accessible card base handling hover, click, and Enter/Space."""

    clicked = Signal()

    def __init__(self, object_name: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self._pressed = False
        self._enabled_card = True

    def click(self) -> None:
        """Trigger selection programmatically when enabled."""
        if self._enabled_card:
            self.clicked.emit()

    def _apply_visual_state(self) -> None:
        """Subclasses override to refresh icons/styles when enabled or selected."""

    def set_enabled_card(self, enabled: bool, tooltip: str = "") -> None:
        """Enable or disable selection with calm muted visuals and explanatory tooltip."""
        self._enabled_card = enabled
        self.setProperty("disabled_card", "false" if enabled else "true")
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus if enabled else Qt.FocusPolicy.NoFocus
        )
        self.setToolTip(tooltip)
        self._apply_visual_state()
        self._repolish()

    def _repolish(self) -> None:
        self.style().unpolish(self)
        self.style().polish(self)

    def _set_hovered(self, hovered: bool) -> None:
        self.setProperty("hovered", "true" if (hovered and self._enabled_card) else "false")
        self._repolish()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._set_hovered(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._enabled_card:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            if self._enabled_card and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if self._enabled_card and event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        ):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _SourceOptionCard(_ClickableOptionCard):
    """Selectable, keyboard-accessible option card matching _ModeOptionCard aesthetics."""

    double_clicked = Signal()

    def __init__(
        self,
        *,
        icon_name: str,
        title: str,
        description: str,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("SourceOptionCard", title, parent)
        self._tokens = tokens
        self._icon_name = icon_name
        self._selected = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(170)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        self.icon_badge = QLabel(self)
        self.icon_badge.setFixedSize(44, 44)
        self.icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_badge.setStyleSheet(
            f"background-color: {tokens.surface_elevated};"
            f" border: 1px solid {tokens.divider};"
            f" border-radius: 10px;"
        )
        self.icon_badge.setPixmap(
            load_svg_icon(icon_name, tokens.brand_500, 22).pixmap(22, 22)
        )
        self.icon_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.icon_badge, 0, Qt.AlignmentFlag.AlignLeft)

        title_lbl = QLabel(title, self)
        title_lbl.setFont(ui_font(16, semibold=True))
        title_lbl.setWordWrap(True)
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(title_lbl)

        desc_lbl = QLabel(description, self)
        desc_lbl.setObjectName("Caption")
        desc_lbl.setWordWrap(True)
        desc_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(desc_lbl)
        layout.addStretch(1)

        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.setProperty("selected", "true" if self._selected else "false")
        self._repolish()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ModeOptionCard(_ClickableOptionCard):
    """Compact selectable intent card for AddBookDialog Step 3."""

    def __init__(
        self,
        *,
        mode_id: str,
        icon_name: str,
        title: str,
        description: str,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("ModeOptionCard", title, parent)
        self.mode_id = mode_id
        self._tokens = tokens
        self._icon_name = icon_name
        self._selected = False
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumHeight(80)

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 14, 14, 14)
        row.setSpacing(12)

        self.icon_badge = QLabel(self)
        self.icon_badge.setFixedSize(34, 34)
        self.icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.icon_badge, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        self.title_lbl = QLabel(title, self)
        self.title_lbl.setFont(ui_font(13, semibold=True))
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text_col.addWidget(self.title_lbl)

        self.desc_lbl = QLabel(description, self)
        self.desc_lbl.setObjectName("Caption")
        self.desc_lbl.setWordWrap(True)
        self.desc_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text_col.addWidget(self.desc_lbl)
        row.addLayout(text_col, 1)

        self.check_badge = QLabel(self)
        self.check_badge.setFixedSize(18, 18)
        self.check_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.check_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(self.check_badge, 0, Qt.AlignmentFlag.AlignTop)

        self._apply_visual_state()

    def set_selected(self, selected: bool) -> None:
        """Update selected state, border highlight, and check indicator."""
        self._selected = selected
        self.setProperty("selected", "true" if selected else "false")
        self._apply_visual_state()
        self._repolish()

    def _apply_visual_state(self) -> None:
        t = self._tokens
        if not self._enabled_card:
            self.icon_badge.setStyleSheet(
                f"background-color: {t.surface_elevated};"
                f" border: 1px solid {t.divider}; border-radius: 9px;"
            )
            self.icon_badge.setPixmap(
                load_svg_icon(self._icon_name, t.text_secondary, 17).pixmap(17, 17)
            )
            self.title_lbl.setStyleSheet(f"color: {t.text_secondary};")
            self.check_badge.setPixmap(QPixmap())
            self.check_badge.setStyleSheet(
                f"background: transparent; border: 1.5px solid {t.divider}; border-radius: 9px;"
            )
            return

        if self._selected:
            self.icon_badge.setStyleSheet(
                f"background-color: {t.brand_500}; border: none; border-radius: 9px;"
            )
            self.icon_badge.setPixmap(
                load_svg_icon(self._icon_name, t.on_brand, 17).pixmap(17, 17)
            )
            self.title_lbl.setStyleSheet(f"color: {t.text};")
            self.check_badge.setPixmap(
                load_svg_icon("check", t.on_brand, 11).pixmap(11, 11)
            )
            self.check_badge.setStyleSheet(
                f"background-color: {t.brand_500}; border: none; border-radius: 9px;"
            )
        else:
            self.icon_badge.setStyleSheet(
                f"background-color: {t.surface_elevated};"
                f" border: 1px solid {t.divider}; border-radius: 9px;"
            )
            self.icon_badge.setPixmap(
                load_svg_icon(self._icon_name, t.brand_500, 17).pixmap(17, 17)
            )
            self.title_lbl.setStyleSheet(f"color: {t.text};")
            self.check_badge.setPixmap(QPixmap())
            self.check_badge.setStyleSheet(
                f"background: transparent; border: 1.5px solid {t.divider}; border-radius: 9px;"
            )


class AddSourceDialog(QDialog):
    """Unified entry chooser shown when clicking Add book: PDF vs M4B/MP3 audiobook."""

    def __init__(self, tokens: ThemeTokens, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self.selected_kind: str | None = None
        self.setObjectName("AddSourceDialog")
        self.setWindowTitle(strings.ADD_SOURCE_TITLE)
        self.setModal(True)
        self.resize(600, 340)
        self.setMinimumSize(520, 310)
        fit_dialog_to_screen(self)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "AddSourceDialog"))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(16)

        heading = QLabel(strings.ADD_SOURCE_PROMPT, self)
        heading.setObjectName("SectionTitle")
        root.addWidget(heading)

        cards = QHBoxLayout()
        cards.setSpacing(16)

        self.pdf_btn = _SourceOptionCard(
            icon_name="file-text",
            title=strings.ADD_SOURCE_PDF_TITLE,
            description=strings.ADD_SOURCE_PDF_DESC,
            tokens=tokens,
            parent=self,
        )
        self.pdf_btn.clicked.connect(lambda: self._select("pdf"))
        self.pdf_btn.double_clicked.connect(lambda: self._confirm_kind("pdf"))
        cards.addWidget(self.pdf_btn, 1)

        self.audio_btn = _SourceOptionCard(
            icon_name="headphones",
            title=strings.ADD_SOURCE_AUDIO_TITLE,
            description=strings.ADD_SOURCE_AUDIO_DESC,
            tokens=tokens,
            parent=self,
        )
        self.audio_btn.clicked.connect(lambda: self._select("audio"))
        self.audio_btn.double_clicked.connect(lambda: self._confirm_kind("audio"))
        cards.addWidget(self.audio_btn, 1)

        root.addLayout(cards, 1)

        divider = QFrame(self)
        divider.setObjectName("SettingDivider")
        divider.setFixedHeight(1)
        root.addWidget(divider)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.cancel_btn = QPushButton(strings.BTN_CANCEL, self)
        self.cancel_btn.setObjectName("DialogSecondaryButton")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.cancel_btn, "x", tokens.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)
        footer.addStretch(1)

        self.next_btn = QPushButton(strings.BTN_NEXT, self)
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.next_btn, "chevron-right", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.next_btn.setDefault(True)
        self.next_btn.clicked.connect(self._on_next)
        footer.addWidget(self.next_btn)
        root.addLayout(footer)

        self._select("pdf")
        self.next_btn.setFocus(Qt.FocusReason.OtherFocusReason)

    def _select(self, kind: str) -> None:
        self.selected_kind = kind
        self.pdf_btn.set_selected(kind == "pdf")
        self.audio_btn.set_selected(kind == "audio")
        self.next_btn.setEnabled(kind in ("pdf", "audio"))

    def _confirm_kind(self, kind: str) -> None:
        self._select(kind)
        self.accept()

    def _on_next(self) -> None:
        if self.selected_kind in ("pdf", "audio"):
            self.accept()


class AddBookDialog(QDialog):
    """Modal wizard for importing a PDF, reviewing chapters/cover, and saving."""

    book_saved = Signal(str, bool, str, float)

    def __init__(
        self,
        storage: BookStorage,
        tokens: ThemeTokens,
        models_ok: bool = True,
        parent: QWidget | None = None,
        *,
        active_task: tuple[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self._models_ok = models_ok
        self._active_task = active_task  # ("generating" | "translating", book_title)
        self.setObjectName("AddBookDialog")
        self.setWindowTitle(strings.ADD_DIALOG_TITLE)
        self.setModal(True)
        self.resize(840, 590)
        self.setMinimumSize(720, 460)
        fit_dialog_to_screen(self)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "AddBookDialog"))

        self._extract_thread: PdfExtractThread | EpubExtractThread | None = None
        self._extracted: ExtractedPdf | ExtractedEpub | None = None
        self._source_file_path: Path | None = None
        self._chapters: list[EditableChapter] = []
        self._chapters_version: int = 0
        self._cast_analysis: CastAnalysis | None = None
        self._cast_cache_key: tuple[int, str, str] | None = None
        self._custom_cast: list[CastMember] | None = None
        self._cast_reviewed: bool = False
        self._translation_model_ok: bool = is_translation_model_available()
        self._pending_translation: tuple[str, str, dict[str, object], bool] | None = None
        self._want_audio_opt: bool = models_ok
        self._import_mode: str = MODE_READ_LISTEN if models_ok else MODE_READ_ONLY
        self._source_lang: str = DEFAULT_LANGUAGE
        self._original_voice_lang: str = DEFAULT_LANGUAGE
        self._syncing_lang = False
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="audioworm_cover_")
        self._staged_cover = Path(self._tmp_dir.name) / "cover.jpg"
        self._cleaned_up = False

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        # Stepper header
        self.stepper = WizardStepper(
            [
                strings.STEP_1_LABEL,
                strings.STEP_2_LABEL,
                strings.STEP_3_LABEL,
                strings.STEP_4_LABEL,
            ],
            tokens,
            self,
        )
        self.step_labels = self.stepper.step_labels
        root.addWidget(self.stepper)

        top_div = QFrame(self)
        top_div.setObjectName("SettingDivider")
        top_div.setFixedHeight(1)
        root.addWidget(top_div)

        # Content stack
        self.stack = QStackedWidget(self)
        self.stack.setObjectName("WizardStack")
        root.addWidget(self.stack, 1)

        self._build_step1()
        self._build_step2()
        self._build_step3()
        self._build_step4()
        self._build_step5()

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

        # Footer buttons
        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.cancel_btn = QPushButton(strings.BTN_CANCEL, self)
        self.cancel_btn.setObjectName("DialogSecondaryButton")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.cancel_btn, "x", tokens.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)
        footer.addStretch(1)

        self.single_narrator_btn = QPushButton("Use single narrator", self)
        self.single_narrator_btn.setObjectName("DialogSecondaryButton")
        self.single_narrator_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.single_narrator_btn,
            "volume-2",
            tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.single_narrator_btn.clicked.connect(self._choose_single_narrator)
        self.single_narrator_btn.hide()
        footer.addWidget(self.single_narrator_btn)

        self.back_btn = QPushButton(strings.BTN_BACK, self)
        self.back_btn.setObjectName("DialogSecondaryButton")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.back_btn, "chevron-left", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.back_btn.clicked.connect(self._go_back)
        footer.addWidget(self.back_btn)

        self.next_btn = QPushButton(strings.BTN_NEXT, self)
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.next_btn, "chevron-right", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.next_btn.clicked.connect(self._go_next)
        footer.addWidget(self.next_btn)

        root.addLayout(footer)
        self._set_step(0)

    def _build_step1(self) -> None:
        page = QWidget(self)
        page.setObjectName("WizardPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)

        self.drop_zone = DropZoneFrame(page)
        self.drop_zone.setObjectName("DropZoneCard")
        self.drop_zone.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.drop_zone.setMinimumHeight(260)
        self.drop_zone.file_dropped.connect(self._start_import)
        dz_layout = QVBoxLayout(self.drop_zone)
        dz_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_layout.setContentsMargins(24, 24, 24, 24)
        dz_layout.setSpacing(12)

        icon_lbl = QLabel(self.drop_zone)
        icon_lbl.setFixedSize(64, 64)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setStyleSheet(
            f"background-color: {self.tokens.surface_elevated};"
            f" border: 1px solid {self.tokens.divider};"
            f" border-radius: 16px;"
        )
        icon_lbl.setPixmap(
            load_svg_icon("file-text", self.tokens.brand_500, 32).pixmap(32, 32)
        )
        dz_layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignCenter)

        title_lbl = QLabel(strings.DROP_HINT_TITLE, self.drop_zone)
        title_lbl.setObjectName("SectionTitle")
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_layout.addWidget(title_lbl)

        sub_lbl = QLabel(strings.DROP_HINT_SUBTITLE, self.drop_zone)
        sub_lbl.setObjectName("Caption")
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setWordWrap(True)
        dz_layout.addWidget(sub_lbl)

        dz_layout.addSpacing(4)
        self.browse_btn = QPushButton(strings.BTN_BROWSE, self.drop_zone)
        self.browse_btn.setObjectName("PrimaryButton")
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.browse_btn,
            "folder-open",
            self.tokens.on_brand,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.browse_btn.clicked.connect(self._choose_pdf_file)
        dz_layout.addWidget(self.browse_btn, 0, Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self.drop_zone, 1)

        self.step1_status = QLabel("", page)
        self.step1_status.setObjectName("Caption")
        self.step1_status.hide()
        layout.addWidget(self.step1_status)

        self.step1_progress = QProgressBar(page)
        self.step1_progress.setRange(0, 0)
        self.step1_progress.hide()
        layout.addWidget(self.step1_progress)

        self.step1_error = QLabel("", page)
        self.step1_error.setObjectName("ErrorText")
        self.step1_error.setWordWrap(True)
        self.step1_error.hide()
        layout.addWidget(self.step1_error)

        self.stack.addWidget(page)

    def _build_step2(self) -> None:
        page = QWidget(self)
        page.setObjectName("WizardPage")
        outer = QHBoxLayout(page)
        outer.setContentsMargins(0, 8, 0, 8)
        outer.setSpacing(20)

        # Left column inside frameless scroll area matching EditBookDialog
        meta_scroll = QScrollArea(page)
        meta_scroll.setObjectName("WizardScroll")
        meta_scroll.setWidgetResizable(True)
        meta_scroll.setFrameShape(QFrame.Shape.NoFrame)
        meta_scroll.viewport().setAutoFillBackground(False)
        meta_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.meta_scroll = meta_scroll

        left_host = QWidget(meta_scroll)
        left_host.setObjectName("WizardPage")
        left = QVBoxLayout(left_host)
        left.setContentsMargins(0, 0, 14, 8)
        left.setSpacing(10)

        self.cover_preview = QLabel(left_host)
        self.cover_preview.setFixedSize(144, 144)
        self.cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self.cover_preview, 0, Qt.AlignmentFlag.AlignHCenter)

        cover_actions = QHBoxLayout()
        cover_actions.setSpacing(8)
        self.cover_btn = QPushButton(strings.ACTION_CHANGE_COVER, left_host)
        self.cover_btn.setObjectName("DialogSecondaryButton")
        self.cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover_btn.setToolTip("Upload a new PNG or JPG cover image")
        set_button_icon(
            self.cover_btn, "upload", self.tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cover_btn.clicked.connect(self._choose_cover_file)
        cover_actions.addWidget(self.cover_btn, 1)

        self.reset_cover_btn = QPushButton(strings.EDIT_RESET_COVER, left_host)
        self.reset_cover_btn.setObjectName("DialogGhostButton")
        self.reset_cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_cover_btn.setToolTip("Restore default cover")
        set_button_icon(
            self.reset_cover_btn,
            "rotate-ccw",
            self.tokens.text_secondary,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.reset_cover_btn.clicked.connect(self._reset_cover)
        cover_actions.addWidget(self.reset_cover_btn, 1)
        left.addLayout(cover_actions)

        title_sec = QVBoxLayout()
        title_sec.setSpacing(5)
        title_lbl = QLabel("Title", left_host)
        title_lbl.setObjectName("Caption")
        title_sec.addWidget(title_lbl)
        self.title_input = QLineEdit(left_host)
        self.title_input.setProperty("metaInput", "true")
        self.title_input.setAccessibleName("Book title")
        title_sec.addWidget(self.title_input)
        left.addLayout(title_sec)

        author_sec = QVBoxLayout()
        author_sec.setSpacing(5)
        author_lbl = QLabel("Author", left_host)
        author_lbl.setObjectName("Caption")
        author_sec.addWidget(author_lbl)
        self.author_input = QLineEdit(left_host)
        self.author_input.setProperty("metaInput", "true")
        self.author_input.setPlaceholderText("Author (optional)")
        self.author_input.setAccessibleName("Author")
        author_sec.addWidget(self.author_input)
        left.addLayout(author_sec)
        left.addStretch(1)

        meta_scroll.setWidget(left_host)
        ensure_meta_scroll_width(
            meta_scroll,
            (self.cover_btn, self.reset_cover_btn),
            button_spacing=8,
            right_margin=14,
        )
        outer.addWidget(meta_scroll, 0)

        # Right: Chapters list
        right = QVBoxLayout()
        right.setSpacing(10)
        ch_hdr_row = QHBoxLayout()
        ch_hdr_row.setSpacing(12)
        ch_hdr = QLabel("Chapters", page)
        ch_hdr.setObjectName("SectionTitle")
        ch_hdr_row.addWidget(ch_hdr)
        ch_hdr_row.addStretch(1)

        self.chapters_summary = QLabel("", page)
        self.chapters_summary.setObjectName("Caption")
        ch_hdr_row.addWidget(self.chapters_summary, 0, Qt.AlignmentFlag.AlignVCenter)
        right.addLayout(ch_hdr_row)

        scroll = QScrollArea(page)
        scroll.setObjectName("WizardScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        self.chapters_host = QWidget(scroll)
        self.chapters_host.setObjectName("WizardPage")
        self.chapters_layout = QVBoxLayout(self.chapters_host)
        self.chapters_layout.setContentsMargins(0, 4, 8, 8)
        self.chapters_layout.setSpacing(10)
        self.chapters_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.chapters_host)
        right.addWidget(scroll, 1)
        outer.addLayout(right, 1)

        self.stack.addWidget(page)

    def _build_step3(self) -> None:
        page = QWidget(self)
        page.setObjectName("WizardPage")
        outer_l = QVBoxLayout(page)
        outer_l.setContentsMargins(0, 4, 0, 4)

        step3_scroll = QScrollArea(page)
        step3_scroll.setObjectName("WizardScroll")
        step3_scroll.setWidgetResizable(True)
        step3_scroll.setFrameShape(QFrame.Shape.NoFrame)
        step3_scroll.viewport().setAutoFillBackground(False)
        step3_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget(step3_scroll)
        host.setObjectName("WizardPage")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 4, 8, 8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(12)

        heading = QLabel(strings.STEP3_HEADING, host)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)

        self.step3_summary = QLabel("", host)
        self.step3_summary.setObjectName("Caption")
        self.step3_summary.setWordWrap(True)
        layout.addWidget(self.step3_summary)

        # State C: Calm neutral info card matching Read only / Translate card styling
        self.busy_banner_card = QFrame(host)
        self.busy_banner_card.setObjectName("BusyBannerCard")
        self.busy_banner_card.setStyleSheet(
            f"QFrame#BusyBannerCard {{"
            f" background-color: {self.tokens.surface};"
            f" border: 1px solid {self.tokens.divider};"
            f" border-radius: {self.tokens.radius_md}px;"
            f"}}"
            f"QFrame#BusyBannerCard QLabel {{"
            f" background: transparent; border: none;"
            f"}}"
            f"QLabel#BusyBannerIconBox {{"
            f" background-color: {self.tokens.bg};"
            f" border: 1px solid {self.tokens.divider};"
            f" border-radius: 8px;"
            f"}}"
        )
        bb_l = QHBoxLayout(self.busy_banner_card)
        bb_l.setContentsMargins(14, 12, 14, 12)
        bb_l.setSpacing(12)
        bb_icon = QLabel(self.busy_banner_card)
        bb_icon.setObjectName("BusyBannerIconBox")
        bb_icon.setFixedSize(32, 32)
        bb_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bb_icon.setPixmap(
            load_svg_icon("clock", self.tokens.text_secondary, 15).pixmap(15, 15)
        )
        bb_l.addWidget(bb_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        bb_text = QVBoxLayout()
        bb_text.setContentsMargins(0, 0, 0, 0)
        bb_text.setSpacing(2)
        self.busy_banner_title = QLabel("", self.busy_banner_card)
        self.busy_banner_title.setStyleSheet(
            f"color: {self.tokens.text}; font-size: 13px; font-weight: 600;"
        )
        self.busy_banner_title.setWordWrap(True)
        bb_text.addWidget(self.busy_banner_title)
        self.busy_banner_body = QLabel(strings.BUSY_TASK_BODY, self.busy_banner_card)
        self.busy_banner_body.setObjectName("Caption")
        self.busy_banner_body.setWordWrap(True)
        bb_text.addWidget(self.busy_banner_body)
        bb_l.addLayout(bb_text, 1)
        self.busy_banner_card.hide()
        layout.addWidget(self.busy_banner_card)

        # Primary 2-card format selector (Read only vs With audio)
        mode_grid = QGridLayout()
        mode_grid.setContentsMargins(0, 2, 0, 2)
        mode_grid.setHorizontalSpacing(12)
        mode_specs = [
            (
                MODE_READ_ONLY,
                "book-open",
                strings.MODE_READ_ONLY_TITLE,
                strings.MODE_READ_ONLY_DESC,
                True,
                "",
                0,
                0,
            ),
            (
                MODE_READ_LISTEN,
                "headphones",
                strings.MODE_READ_LISTEN_TITLE,
                strings.MODE_READ_LISTEN_DESC,
                self._models_ok,
                "Voice model verification failed. Audio generation is disabled.",
                0,
                1,
            ),
        ]
        self.mode_cards: dict[str, _ModeOptionCard] = {}
        for (
            mode_id,
            icon_name,
            title,
            desc,
            enabled,
            disabled_tip,
            row_i,
            col_i,
        ) in mode_specs:
            card = _ModeOptionCard(
                mode_id=mode_id,
                icon_name=icon_name,
                title=title,
                description=desc,
                tokens=self.tokens,
                parent=host,
            )
            if not enabled:
                card.set_enabled_card(False, disabled_tip)
            want_audio_for_card = mode_id == MODE_READ_LISTEN
            card.clicked.connect(lambda a=want_audio_for_card: self._set_audio_option(a))
            self.mode_cards[mode_id] = card
            mode_grid.addWidget(card, row_i, col_i)
        mode_grid.setColumnStretch(0, 1)
        mode_grid.setColumnStretch(1, 1)
        layout.addLayout(mode_grid)

        # Independent translation toggle (available for both Read only and With audio)
        trans_ok = self._translation_model_ok
        self.translate_card = _ClickableOptionCard(
            "Card", strings.TRANSLATE_TOGGLE_TITLE, host
        )
        t_row = QHBoxLayout(self.translate_card)
        t_row.setContentsMargins(14, 12, 14, 12)
        t_row.setSpacing(12)

        t_icon = QLabel(self.translate_card)
        t_icon.setFixedSize(34, 34)
        t_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t_icon.setStyleSheet(
            f"background-color: {self.tokens.surface_elevated};"
            f" border: 1px solid {self.tokens.divider}; border-radius: 9px;"
        )
        t_icon.setPixmap(load_svg_icon("globe", self.tokens.brand_500, 17).pixmap(17, 17))
        t_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        t_row.addWidget(t_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        t_col = QVBoxLayout()
        t_col.setContentsMargins(0, 0, 0, 0)
        t_col.setSpacing(2)
        self.translate_title_lbl = QLabel(
            strings.TRANSLATE_TOGGLE_TITLE, self.translate_card
        )
        self.translate_title_lbl.setFont(ui_font(13, semibold=True))
        self.translate_title_lbl.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        t_col.addWidget(self.translate_title_lbl)

        self.translate_card_desc = QLabel(
            (
                strings.TRANSLATE_TOGGLE_DESC
                if trans_ok
                else "Offline translation model (models/nllb200) is not installed."
            ),
            self.translate_card,
        )
        self.translate_card_desc.setObjectName("Caption")
        self.translate_card_desc.setWordWrap(True)
        self.translate_card_desc.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        t_col.addWidget(self.translate_card_desc)
        t_row.addLayout(t_col, 1)

        self.translate_chk = QCheckBox("", self.translate_card)
        self.translate_chk.setAccessibleName(strings.TRANSLATE_TOGGLE_TITLE)
        self.translate_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate_chk.setEnabled(trans_ok)
        self.translate_chk.setChecked(False)
        t_row.addWidget(self.translate_chk, 0, Qt.AlignmentFlag.AlignVCenter)

        if not trans_ok:
            self.translate_card.set_enabled_card(
                False, "Offline translation model (models/nllb200) is not installed."
            )
        self.translate_card.clicked.connect(self.translate_chk.toggle)
        self.translate_chk.toggled.connect(self._on_translate_toggled)
        layout.addWidget(self.translate_card)

        # Panel B: Translation language selector (revealed when Translate toggle is enabled)
        self.lang_config_card = QFrame(host)
        self.lang_config_card.setObjectName("Card")
        lang_l = QVBoxLayout(self.lang_config_card)
        lang_l.setContentsMargins(14, 12, 14, 12)
        lang_l.setSpacing(10)

        lang_title = QLabel("Translation languages", self.lang_config_card)
        lang_title.setFont(ui_font(14, semibold=True))
        lang_l.addWidget(lang_title)

        lang_grid = QGridLayout()
        lang_grid.setContentsMargins(0, 0, 0, 0)
        lang_grid.setHorizontalSpacing(10)
        lang_grid.setVerticalSpacing(6)

        src_lbl = QLabel("Book language", self.lang_config_card)
        src_lbl.setObjectName("Caption")
        lang_grid.addWidget(src_lbl, 0, 0)

        self.src_detected_hint = QLabel("", self.lang_config_card)
        self.src_detected_hint.setObjectName("Caption")
        self.src_detected_hint.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        lang_grid.addWidget(self.src_detected_hint, 0, 1)

        self.src_lang_combo = QComboBox(self.lang_config_card)
        self.src_lang_combo.setAccessibleName("Source book language")
        for opt in ZONOS3_LANGUAGES:
            self.src_lang_combo.addItem(format_language_with_script(opt.code), opt.code)
        self.src_lang_combo.currentIndexChanged.connect(self._on_src_lang_changed)
        lang_grid.addWidget(self.src_lang_combo, 1, 0, 1, 2)

        tgt_lbl = QLabel("Translate to", self.lang_config_card)
        tgt_lbl.setObjectName("Caption")
        lang_grid.addWidget(tgt_lbl, 2, 0, 1, 2)

        self.tgt_country_combo = QComboBox(self.lang_config_card)
        self.tgt_country_combo.setAccessibleName("Target translation country")
        self.tgt_lang_combo = QComboBox(self.lang_config_card)
        self.tgt_lang_combo.setAccessibleName("Target translation language")
        for c in list_countries():
            self.tgt_country_combo.addItem(c, c)
        lang_grid.addWidget(self.tgt_country_combo, 3, 0)
        lang_grid.addWidget(self.tgt_lang_combo, 3, 1)

        lang_grid.setColumnStretch(0, 1)
        lang_grid.setColumnStretch(1, 1)
        lang_l.addLayout(lang_grid)

        self.translate_err_lbl = QLabel("", self.lang_config_card)
        self.translate_err_lbl.setObjectName("ErrorText")
        self.translate_err_lbl.setWordWrap(True)
        self.translate_err_lbl.hide()
        lang_l.addWidget(self.translate_err_lbl)

        self.translate_audio_divider = QFrame(self.lang_config_card)
        self.translate_audio_divider.setObjectName("SettingDivider")
        self.translate_audio_divider.setFixedHeight(1)
        lang_l.addWidget(self.translate_audio_divider)

        ta_row = QHBoxLayout()
        ta_row.setContentsMargins(0, 2, 0, 0)
        ta_row.setSpacing(12)

        ta_col = QVBoxLayout()
        ta_col.setContentsMargins(0, 0, 0, 0)
        ta_col.setSpacing(2)
        self.translate_audio_title_lbl = QLabel(
            "Generate audiobook in translated language", self.lang_config_card
        )
        self.translate_audio_title_lbl.setFont(ui_font(13, semibold=True))
        ta_col.addWidget(self.translate_audio_title_lbl)

        self.translate_audio_hint = QLabel("", self.lang_config_card)
        self.translate_audio_hint.setObjectName("Caption")
        self.translate_audio_hint.setWordWrap(True)
        ta_col.addWidget(self.translate_audio_hint)
        ta_row.addLayout(ta_col, 1)

        self.translate_audio_chk = QCheckBox("", self.lang_config_card)
        self.translate_audio_chk.setAccessibleName(
            "Generate audiobook in translated language"
        )
        self.translate_audio_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate_audio_chk.setChecked(False)
        self.translate_audio_chk.toggled.connect(self._on_translate_audio_toggled)
        ta_row.addWidget(self.translate_audio_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        lang_l.addLayout(ta_row)

        self.tgt_country_combo.currentIndexChanged.connect(self._on_tgt_country_changed)
        self.tgt_lang_combo.currentIndexChanged.connect(self._on_tgt_lang_changed)
        layout.addWidget(self.lang_config_card)

        # Subtle hairline separator cleanly divides interactive choices (above) from quiet note (below)
        self.info_section_divider = QFrame(host)
        self.info_section_divider.setObjectName("SettingDivider")
        self.info_section_divider.setFixedHeight(1)
        layout.addWidget(self.info_section_divider)

        # State B: Standard Card matching sibling Step 3 cards in Dark, Light, and Sepia
        self.chained_order_card = QFrame(host)
        self.chained_order_card.setObjectName("Card")
        co_outer = QVBoxLayout(self.chained_order_card)
        co_outer.setContentsMargins(14, 12, 14, 12)
        co_outer.setSpacing(10)

        co_hdr = QHBoxLayout()
        co_hdr.setContentsMargins(0, 0, 0, 0)
        co_hdr.setSpacing(8)
        co_icon = QLabel(self.chained_order_card)
        co_icon.setFixedSize(16, 16)
        co_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        co_icon.setPixmap(
            load_svg_icon("clock", self.tokens.text_secondary, 15).pixmap(15, 15)
        )
        co_hdr.addWidget(co_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self.chained_order_title = QLabel(
            strings.CHAINED_TASK_TITLE, self.chained_order_card
        )
        self.chained_order_title.setFont(ui_font(14, semibold=True))
        co_hdr.addWidget(self.chained_order_title, 0, Qt.AlignmentFlag.AlignVCenter)
        co_hdr.addStretch(1)
        co_outer.addLayout(co_hdr)

        def _make_step_item() -> QLabel:
            text_lbl = QLabel("", self.chained_order_card)
            text_lbl.setStyleSheet(
                f"color: {self.tokens.text}; font-size: 13px; font-weight: 500;"
                f" background: transparent; border: none;"
            )
            return text_lbl

        pill_row = QHBoxLayout()
        pill_row.setContentsMargins(0, 2, 0, 2)
        pill_row.setSpacing(10)
        self.chained_step1_pill = _make_step_item()
        pill_row.addWidget(self.chained_step1_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        step_arrow = QLabel(self.chained_order_card)
        step_arrow.setFixedSize(14, 14)
        step_arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        step_arrow.setPixmap(
            load_svg_icon("chevron-right", self.tokens.text_secondary, 14).pixmap(14, 14)
        )
        pill_row.addWidget(step_arrow, 0, Qt.AlignmentFlag.AlignVCenter)

        self.chained_step2_pill = _make_step_item()
        pill_row.addWidget(self.chained_step2_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        pill_row.addStretch(1)
        co_outer.addLayout(pill_row)

        self.chained_order_body = QLabel(strings.CHAINED_TASK_BODY, self.chained_order_card)
        self.chained_order_body.setObjectName("Caption")
        self.chained_order_body.setWordWrap(True)
        co_outer.addWidget(self.chained_order_body)
        self.chained_order_card.hide()
        layout.addWidget(self.chained_order_card)

        # State A: Purely transparent, quiet, friendly note (never looks like a clickable card)
        self.task_order_note = QFrame(host)
        self.task_order_note.setObjectName("Step3InfoNote")
        self.task_order_note.setStyleSheet(
            "QFrame#Step3InfoNote { background: transparent; border: none; }"
            "QFrame#Step3InfoNote QLabel { background: transparent; border: none; }"
        )
        ton_l = QHBoxLayout(self.task_order_note)
        ton_l.setContentsMargins(2, 4, 2, 0)
        ton_l.setSpacing(8)
        ton_icon = QLabel(self.task_order_note)
        ton_icon.setFixedSize(16, 16)
        ton_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ton_icon.setPixmap(
            load_svg_icon("clock", self.tokens.text_secondary, 14).pixmap(14, 14)
        )
        ton_l.addWidget(ton_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.task_order_lbl = QLabel(strings.SINGLE_TASK_NOTE, self.task_order_note)
        self.task_order_lbl.setObjectName("Caption")
        self.task_order_lbl.setWordWrap(True)
        ton_l.addWidget(self.task_order_lbl, 1)
        self.task_order_note.setAccessibleName(strings.SINGLE_TASK_NOTE)
        layout.addWidget(self.task_order_note)

        if not self._models_ok:
            warn = QLabel(
                "Voice engine isn't available right now. You can still save books "
                "for Reading Mode.",
                host,
            )
            warn.setObjectName("ErrorText")
            warn.setWordWrap(True)
            layout.addWidget(warn)

        layout.addStretch(1)
        step3_scroll.setWidget(host)
        outer_l.addWidget(step3_scroll)
        self.stack.addWidget(page)

    def _build_step4(self) -> None:
        page = QWidget(self)
        page.setObjectName("WizardPage")
        outer_l = QVBoxLayout(page)
        outer_l.setContentsMargins(0, 0, 0, 0)

        step4_scroll = QScrollArea(page)
        step4_scroll.setObjectName("WizardScroll")
        step4_scroll.setWidgetResizable(True)
        step4_scroll.setFrameShape(QFrame.Shape.NoFrame)
        step4_scroll.viewport().setAutoFillBackground(False)
        step4_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        host = QWidget(step4_scroll)
        host.setObjectName("WizardPage")
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 8, 8)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setSpacing(8)

        self.voice_config_panel = QWidget(host)
        self.voice_config_panel.setObjectName("VoiceConfigPanel")
        vc_l = QVBoxLayout(self.voice_config_panel)
        vc_l.setContentsMargins(0, 0, 0, 0)
        vc_l.setSpacing(8)

        header_col = QVBoxLayout()
        header_col.setContentsMargins(0, 0, 0, 2)
        header_col.setSpacing(3)

        self.voice_section_title = QLabel(
            strings.STEP4_VOICE_HEADING, self.voice_config_panel
        )
        self.voice_section_title.setObjectName("SectionTitle")
        header_col.addWidget(self.voice_section_title)

        self.step4_subtitle = QLabel("", self.voice_config_panel)
        self.step4_subtitle.setObjectName("Caption")
        self.step4_subtitle.setWordWrap(True)
        header_col.addWidget(self.step4_subtitle)

        self.gen_time_note = QLabel(strings.GEN_TIME_NOTE, self.voice_config_panel)
        self.gen_time_note.setObjectName("Caption")
        self.gen_time_note.setWordWrap(True)
        header_col.addWidget(self.gen_time_note)

        vc_l.addLayout(header_col)

        default_engine = self.storage.get_default_engine()
        default_device = self.storage.get_device_mode()
        default_voice = self.storage.get_setting(
            "default_voice", default_voice_for_engine(default_engine)
        )
        try:
            default_speed = float(self.storage.get_setting("default_gen_speed", "1.0"))
        except ValueError:
            default_speed = 1.0

        self.voice_selector = VoiceSelectorWidget(
            self.tokens,
            preview_text=DEFAULT_PREVIEW_FALLBACK,
            default_voice=default_voice,
            default_speed=default_speed,
            parent=self.voice_config_panel,
            default_engine=default_engine,
            default_device_mode=default_device,
            default_language=DEFAULT_LANGUAGE,
            storage=self.storage,
            show_language_badge=False,
        )
        vc_l.addWidget(self.voice_selector)

        self.smart_voice_card = _ToggleCardFrame(self.voice_selector)
        self.smart_voice_card.setObjectName("Card")
        sv_l = QHBoxLayout(self.smart_voice_card)
        sv_l.setContentsMargins(14, 10, 14, 10)
        sv_l.setSpacing(12)

        sv_text = QVBoxLayout()
        sv_text.setContentsMargins(0, 0, 0, 0)
        sv_text.setSpacing(3)
        sv_title_row = QHBoxLayout()
        sv_title_row.setContentsMargins(0, 0, 0, 0)
        sv_title_row.setSpacing(8)
        self.smart_voice_title_lbl = QLabel("Character Voices", self.smart_voice_card)
        self.smart_voice_title_lbl.setFont(ui_font(13, semibold=True))
        self.smart_voice_title_lbl.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        sv_title_row.addWidget(self.smart_voice_title_lbl)
        self.smart_voice_badge = QLabel("", self.smart_voice_card)
        self.smart_voice_badge.setObjectName("LanguagePillBadge")
        self.smart_voice_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.smart_voice_badge.setStyleSheet(
            f"background-color: {self.tokens.bg};"
            f" color: {self.tokens.text_secondary};"
            f" border: 1px solid {self.tokens.divider};"
            f" border-radius: 9px; padding: 1px 7px; font-size: 11px; font-weight: 500;"
        )
        self.smart_voice_badge.hide()
        sv_title_row.addWidget(self.smart_voice_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        sv_title_row.addStretch(1)
        sv_text.addLayout(sv_title_row)

        self.smart_voice_hint = QLabel("", self.smart_voice_card)
        self.smart_voice_hint.setObjectName("Caption")
        self.smart_voice_hint.setWordWrap(True)
        self.smart_voice_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        sv_text.addWidget(self.smart_voice_hint)
        sv_l.addLayout(sv_text, 1)

        self.smart_voice_chk = QCheckBox("", self.smart_voice_card)
        self.smart_voice_chk.setAccessibleName("Character Voices")
        self.smart_voice_chk.setFixedSize(24, 24)
        self.smart_voice_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.smart_voice_chk.setStyleSheet("spacing: 0px;")
        self.smart_voice_card.bind_checkbox(self.smart_voice_chk)
        self.smart_voice_chk.toggled.connect(self._on_smart_voice_toggled)
        sv_l.addWidget(self.smart_voice_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        self.voice_selector.set_character_voices_widget(self.smart_voice_card, visible=True)

        layout.addWidget(self.voice_config_panel)
        layout.addStretch(1)
        step4_scroll.setWidget(host)
        outer_l.addWidget(step4_scroll)
        self.stack.addWidget(page)
        self._apply_mode_selection_visuals()

    def _build_step5(self) -> None:
        self.cast_panel = VoiceCastPanel(
            self.tokens,
            self,
            storage=self.storage,
            heading_text=strings.STEP5_CAST_HEADING,
            show_heading=True,
        )
        self.stack.addWidget(self.cast_panel)

    def _wants_cast_step(self) -> bool:
        translating_audio = (
            self._want_audio_opt
            and self.translate_chk.isChecked()
            and self.translate_chk.isEnabled()
            and self.translate_audio_chk.isChecked()
        )
        return (
            self._want_audio_opt
            and not translating_audio
            and self.smart_voice_chk.isEnabled()
            and self.smart_voice_chk.isChecked()
        )

    def _sync_stepper_steps(self, active_idx: int) -> None:
        # Keep the stepper fixed at 4 steps; Character Voices is part of step 4 ("Voice").
        self.stepper.set_step(min(active_idx, 3))

    def _set_step(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self._sync_stepper_steps(idx)

        self.back_btn.setVisible(0 < idx < 4)
        self.single_narrator_btn.setVisible(idx == 4)
        self.gen_time_note.setVisible(idx == 3 and self._want_audio_opt)
        if idx == 3 and self._want_audio_opt and self._models_ok:
            self.voice_selector.warmup()
        if idx == 0:
            has_extracted = self._extracted is not None
            self.next_btn.setText(strings.BTN_NEXT)
            set_button_icon(
                self.next_btn,
                "chevron-right",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
            self.next_btn.setEnabled(has_extracted)
            self.next_btn.setVisible(has_extracted)
        elif idx == 1:
            self.next_btn.setVisible(True)
            self.next_btn.setText(strings.BTN_NEXT)
            set_button_icon(
                self.next_btn,
                "chevron-right",
                self.tokens.on_brand,
                size=ICON_MD,
                gap=ICON_TEXT_GAP,
            )
            self.next_btn.setEnabled(len(self._chapters) > 0)
        elif idx in (2, 3, 4):
            self.next_btn.setVisible(True)
            self._sync_mode_state()

    def _choose_pdf_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a PDF or EPUB book",
            "",
            "Books (*.pdf *.epub);;PDF files (*.pdf);;EPUB files (*.epub)",
        )
        if file_path:
            self._start_import(Path(file_path))

    def _start_import(self, file_path: Path) -> None:
        if self._extract_thread and self._extract_thread.isRunning():
            return
        suffix = file_path.suffix.lower()
        if suffix not in (".pdf", ".epub"):
            self.step1_progress.hide()
            self.step1_status.setText("")
            self.step1_error.setText(strings.ERR_NOT_A_BOOK)
            self.step1_error.show()
            return

        self._source_file_path = file_path
        self.step1_error.hide()
        self.step1_status.setText(f"Reading {file_path.name}...")
        self.step1_status.show()
        self.step1_progress.show()
        self.browse_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.next_btn.setVisible(False)

        if suffix == ".epub":
            thread: PdfExtractThread | EpubExtractThread = EpubExtractThread(
                file_path, self
            )
            thread.succeeded.connect(self._on_epub_extract_ok)
        else:
            thread = PdfExtractThread(file_path, self)
            thread.succeeded.connect(self._on_extract_ok)
        thread.failed.connect(self._on_extract_err)
        thread.finished.connect(lambda t=thread: self._on_extract_thread_finished(t))
        thread.finished.connect(thread.deleteLater)
        self._extract_thread = thread
        self._extract_thread.start()

    def _on_extract_thread_finished(self, thread: object) -> None:
        if self._extract_thread is thread:
            self._extract_thread = None

    def _apply_extracted_book(
        self,
        title: str,
        author: str,
        status_text: str,
        chapters: list[EditableChapter],
        cover_bytes: bytes | None,
    ) -> None:
        self.step1_progress.hide()
        self.browse_btn.setEnabled(True)
        self.step1_status.setText(status_text)
        self.step1_status.setVisible(bool(status_text))
        self._chapters = chapters
        self._chapters_version += 1
        self._cast_cache_key = None
        self._custom_cast = None
        self._cast_reviewed = False

        if cover_bytes:
            try:
                sanitize_cover_bytes(cover_bytes, self._staged_cover)
            except CoverImageError:
                generate_fallback_cover(title, self._staged_cover)
        else:
            generate_fallback_cover(title, self._staged_cover)

        self.title_input.setText(title)
        self.author_input.setText(author)
        self._refresh_cover_preview()
        self._render_chapters()
        self._set_step(1)

    def _on_extract_ok(self, extracted: ExtractedPdf) -> None:
        self._extracted = extracted
        chapters = detect_chapters(extracted.pages_clean, extracted.outline)
        self._apply_extracted_book(
            title=extracted.title,
            author=extracted.author,
            status_text=f"{extracted.title} ({extracted.page_count} pages)",
            chapters=chapters,
            cover_bytes=extracted.cover_png_bytes,
        )

    def _on_epub_extract_ok(self, extracted: ExtractedEpub) -> None:
        self._extracted = extracted
        chapters = list(extracted.chapters)
        self._apply_extracted_book(
            title=extracted.title,
            author=extracted.author,
            status_text=f"{extracted.title} ({len(chapters)} chapters)",
            chapters=chapters,
            cover_bytes=extracted.cover_bytes,
        )

    def _on_extract_err(self, message: str) -> None:
        self.step1_progress.hide()
        self.browse_btn.setEnabled(True)
        self.step1_status.setText("")
        self.step1_status.hide()
        self.step1_error.setText(message)
        self.step1_error.show()
        self._extracted = None
        self.next_btn.setEnabled(False)
        self.next_btn.setVisible(False)

    def _refresh_cover_preview(self) -> None:
        pix = rounded_cover_pixmap(
            self._staged_cover, 144, 144, self.tokens.radius_md, self.tokens
        )
        self.cover_preview.setPixmap(pix)

    def _choose_cover_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Choose cover image", "", "Images (*.png *.jpg *.jpeg *.webp)"
        )
        if not file_path:
            return
        try:
            sanitize_cover_file(Path(file_path), self._staged_cover)
            self._refresh_cover_preview()
        except CoverImageError as exc:
            warning_dialog(
                self,
                strings.ACTION_CHANGE_COVER,
                IMAGE_ERROR_MESSAGES.get(exc.code, strings.ERR_IMAGE_CORRUPT),
                tokens=self.tokens,
            )

    def _reset_cover(self) -> None:
        fallback_title = self.title_input.text().strip() or (
            self._extracted.title if self._extracted else "Untitled Book"
        )
        generate_fallback_cover(fallback_title, self._staged_cover)
        self._refresh_cover_preview()

    def _render_chapters(self) -> None:
        while self.chapters_layout.count():
            item = self.chapters_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        total_words = sum(ch.word_count for ch in self._chapters)
        est = format_duration_short(estimate_listening_seconds(total_words))
        self.chapters_summary.setText(
            f"{len(self._chapters)} chapters, {total_words:,} words ({est})"
        )

        merge_icon = load_svg_icon("git-merge", self.tokens.text, ICON_MD)
        del_icon = load_svg_icon("trash-2", self.tokens.text, ICON_MD)
        self.chapters_host.setUpdatesEnabled(False)
        try:
            for idx, ch in enumerate(self._chapters):
                row_frame = QFrame(self.chapters_host)
                row_frame.setObjectName("ChapterRow")
                row_layout = QHBoxLayout(row_frame)
                row_layout.setContentsMargins(12, 6, 10, 6)
                row_layout.setSpacing(10)

                num_lbl = QLabel(f"{idx + 1}.", row_frame)
                num_lbl.setObjectName("Caption")
                num_lbl.setFixedWidth(24)
                row_layout.addWidget(num_lbl)

                title_edit = QLineEdit(ch.title, row_frame)
                title_edit.setAccessibleName(f"Chapter {idx + 1} title")
                title_edit.setToolTip(ch.title)
                title_edit.setMaxLength(120)
                title_edit.setCursorPosition(0)
                title_edit.textChanged.connect(lambda text, i=idx: self._rename_at(i, text))
                row_layout.addWidget(title_edit, 1)

                merge_btn = QPushButton(row_frame)
                merge_btn.setObjectName("IconButton")
                merge_btn.setToolTip(strings.BTN_MERGE_NEXT)
                merge_btn.setAccessibleName(f"{strings.BTN_MERGE_NEXT} {ch.title}")
                merge_btn.setIcon(merge_icon)
                merge_btn.setIconSize(QSize(ICON_MD, ICON_MD))
                merge_btn.setEnabled(idx < len(self._chapters) - 1)
                merge_btn.clicked.connect(lambda _=False, i=idx: self._merge_at(i))
                row_layout.addWidget(merge_btn)

                del_btn = QPushButton(row_frame)
                del_btn.setObjectName("IconButton")
                del_btn.setToolTip(strings.BTN_DELETE_CHAPTER)
                del_btn.setAccessibleName(f"{strings.BTN_DELETE_CHAPTER} {ch.title}")
                del_btn.setIcon(del_icon)
                del_btn.setIconSize(QSize(ICON_MD, ICON_MD))
                del_btn.setEnabled(len(self._chapters) > 1)
                del_btn.clicked.connect(lambda _=False, i=idx: self._delete_at(i))
                row_layout.addWidget(del_btn)

                self.chapters_layout.addWidget(row_frame)
        finally:
            self.chapters_host.setUpdatesEnabled(True)

    def _rename_at(self, idx: int, text: str) -> None:
        self._chapters = rename_chapter(self._chapters, idx, text)

    def _merge_at(self, idx: int) -> None:
        self._chapters = merge_with_next(self._chapters, idx)
        self._chapters_version += 1
        self._cast_cache_key = None
        self._render_chapters()

    def _delete_at(self, idx: int) -> None:
        self._chapters = delete_chapter(self._chapters, idx)
        self._chapters_version += 1
        self._cast_cache_key = None
        self._render_chapters()

    def _go_back(self) -> None:
        cur = self.stack.currentIndex()
        if cur == 4:
            chosen = self.cast_panel.resulting_cast()
            if chosen:
                self._custom_cast = list(chosen)
                self._cast_reviewed = True
            self.cast_panel.stop_preview()
            self._set_step(3)
            self._sync_smart_voice_card_ui()
        elif cur > 0:
            self._set_step(cur - 1)

    def _choose_single_narrator(self) -> None:
        self.cast_panel.stop_preview()
        self._custom_cast = []
        self._cast_reviewed = False
        self.smart_voice_chk.setChecked(False)
        self._sync_smart_voice_card_ui()
        self._set_step(3)

    def pending_translation(
        self,
    ) -> tuple[str, str, dict[str, object], bool] | None:
        """Return (src_lang, tgt_lang, style_with_voice_speed, start_audio) if translating."""
        return self._pending_translation

    def _populate_combo_languages(
        self,
        combo: QComboBox,
        country: str,
        preferred_code: str | None = None,
    ) -> None:
        combo.blockSignals(True)
        combo.clear()
        for opt in list_languages_for_country(country):
            combo.addItem(opt.label, opt.code)
        if preferred_code:
            idx = combo.findData(normalize_language(preferred_code))
            if idx >= 0:
                combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    def _on_src_lang_changed(self) -> None:
        if self._syncing_lang:
            return
        code = self.src_lang_combo.currentData()
        if not code:
            return
        self._source_lang = normalize_language(str(code))
        self._original_voice_lang = self._source_lang
        self.src_detected_hint.setText("Selected manually")
        self._sync_voice_language_for_selection()
        self._refresh_cast_preview_state()

    def _set_combo_language(
        self,
        country_combo: QComboBox,
        lang_combo: QComboBox,
        code: str,
    ) -> None:
        resolved = normalize_language(code)
        country = country_for_language(resolved)
        country_combo.blockSignals(True)
        c_idx = country_combo.findData(country)
        if c_idx >= 0:
            country_combo.setCurrentIndex(c_idx)
        country_combo.blockSignals(False)
        self._populate_combo_languages(lang_combo, country, preferred_code=resolved)

    def _set_target_language(self, code: str) -> None:
        self._set_combo_language(self.tgt_country_combo, self.tgt_lang_combo, code)
        self._sync_voice_to_target()

    def _on_tgt_country_changed(self) -> None:
        country = str(self.tgt_country_combo.currentData() or "United States")
        self._populate_combo_languages(self.tgt_lang_combo, country)
        self._on_tgt_lang_changed()

    def _sync_voice_to_target(self) -> None:
        if self._syncing_lang:
            return
        tgt_code = normalize_language(str(self.tgt_lang_combo.currentData() or "es"))
        self._syncing_lang = True
        try:
            self.voice_selector.set_language(tgt_code, auto_detected=False)
        finally:
            self._syncing_lang = False

    def _derived_import_mode(self) -> str:
        translating = self.translate_chk.isChecked() and self.translate_chk.isEnabled()
        if self._want_audio_opt:
            if translating and self.translate_audio_chk.isChecked():
                return MODE_TRANSLATE_LISTEN
            return MODE_READ_LISTEN
        if translating:
            return MODE_TRANSLATE_READ
        return MODE_READ_ONLY

    def _set_audio_option(self, want_audio: bool) -> None:
        if want_audio and not self._models_ok:
            return
        self._want_audio_opt = want_audio
        self._import_mode = self._derived_import_mode()
        self._sync_voice_language_for_selection()
        self._refresh_cast_preview_state()

    def _on_translate_toggled(self, _checked: bool) -> None:
        self._import_mode = self._derived_import_mode()
        self._sync_voice_language_for_selection()
        self._refresh_cast_preview_state()

    def _on_translate_audio_toggled(self, _checked: bool) -> None:
        self._import_mode = self._derived_import_mode()
        self._sync_voice_language_for_selection()
        self._refresh_cast_preview_state()

    def _sync_voice_language_for_selection(self) -> None:
        if self._import_mode == MODE_TRANSLATE_LISTEN:
            self._sync_voice_to_target()
        elif self._want_audio_opt:
            self._syncing_lang = True
            try:
                self.voice_selector.set_language(
                    self._original_voice_lang, auto_detected=False
                )
            finally:
                self._syncing_lang = False

    def _on_tgt_lang_changed(self) -> None:
        if self._import_mode == MODE_TRANSLATE_LISTEN:
            self._sync_voice_to_target()
            self._refresh_cast_preview_state()
        else:
            self._sync_mode_state()

    def selected_import_mode(self) -> str:
        """Return currently active Step 3 import mode."""
        return self._derived_import_mode()

    def select_import_mode(self, mode_id: str) -> None:
        """Apply one of the import mode presets across the Step 3 controls."""
        if mode_id in (MODE_READ_LISTEN, MODE_TRANSLATE_LISTEN) and not self._models_ok:
            return
        if (
            mode_id in (MODE_TRANSLATE_READ, MODE_TRANSLATE_LISTEN)
            and not self._translation_model_ok
        ):
            return
        self._want_audio_opt = mode_id in (MODE_READ_LISTEN, MODE_TRANSLATE_LISTEN)
        want_trans = mode_id in (MODE_TRANSLATE_READ, MODE_TRANSLATE_LISTEN)
        want_trans_audio = mode_id == MODE_TRANSLATE_LISTEN
        self.translate_chk.blockSignals(True)
        self.translate_audio_chk.blockSignals(True)
        try:
            self.translate_chk.setChecked(want_trans)
            self.translate_audio_chk.setChecked(want_trans_audio)
        finally:
            self.translate_chk.blockSignals(False)
            self.translate_audio_chk.blockSignals(False)
        self._import_mode = mode_id
        self._sync_voice_language_for_selection()
        self._refresh_cast_preview_state()

    def _apply_mode_selection_visuals(self) -> None:
        selected_card_id = MODE_READ_LISTEN if self._want_audio_opt else MODE_READ_ONLY
        for mid, card in self.mode_cards.items():
            card.set_selected(mid == selected_card_id)

        translating = self.translate_chk.isChecked() and self.translate_chk.isEnabled()
        translating_audio = (
            self._want_audio_opt and translating and self.translate_audio_chk.isChecked()
        )
        self._import_mode = self._derived_import_mode()

        self.lang_config_card.setVisible(translating)
        show_ta = translating and self._want_audio_opt
        self.translate_audio_divider.setVisible(show_ta)
        self.translate_audio_title_lbl.setVisible(show_ta)
        self.translate_audio_chk.setVisible(show_ta)
        self.translate_audio_hint.setVisible(show_ta)

        self.voice_selector.set_character_voices_widget(
            self.smart_voice_card,
            visible=self._want_audio_opt and not translating_audio,
        )
        self.voice_selector.set_language_badge_visible(False, auto_detected=False)

        src_opt = get_language_option(self._source_lang)
        tgt_opt = get_language_option(str(self.tgt_lang_combo.currentData() or "es"))
        ta_title = f"Generate audiobook in {tgt_opt.label}"
        self.translate_audio_title_lbl.setText(ta_title)
        self.translate_audio_chk.setAccessibleName(ta_title)
        self.translate_audio_hint.setText(
            f"You'll pick the {tgt_opt.label} voice on the next screen. "
            "Leave unchecked to narrate the original."
        )
        if translating_audio:
            self.voice_section_title.setText(f"Narrator voice for {tgt_opt.label}")
            self.step4_subtitle.setText(
                f"1. Translate to {tgt_opt.label}  \u2192  "
                f"2. Generate {tgt_opt.label} audio (Reading Mode included)"
            )
            self.step4_subtitle.show()
        elif self._want_audio_opt and translating:
            self.voice_section_title.setText(f"Narrator voice for {src_opt.label}")
            self.step4_subtitle.setText(
                f"1. Translate to {tgt_opt.label}  \u2192  "
                f"2. Generate {src_opt.label} audio"
            )
            self.step4_subtitle.show()
        else:
            self.voice_section_title.setText(strings.STEP4_VOICE_HEADING)
            self.step4_subtitle.hide()

        # Update Step 3 single-task / sequential / busy notices (at most one primary callout)
        is_busy = self._active_task is not None
        if is_busy and self._active_task is not None:
            task_kind, task_title = self._active_task
            tmpl = (
                strings.BUSY_TASK_TITLE_TRANS
                if task_kind == "translating"
                else strings.BUSY_TASK_TITLE_GEN
            )
            busy_heading = tmpl.format(title=task_title or "Another book")
            self.busy_banner_title.setText(busy_heading)
            self.busy_banner_card.setAccessibleName(
                f"{busy_heading}. {strings.BUSY_TASK_BODY}"
            )
            self.busy_banner_card.show()
            self.info_section_divider.hide()
            self.chained_order_card.hide()
            self.task_order_note.hide()
        elif self._want_audio_opt and translating:
            self.busy_banner_card.hide()
            self.info_section_divider.hide()
            audio_label = tgt_opt.label if translating_audio else src_opt.label
            step1_text = f"Translate to {tgt_opt.label}"
            step2_text = f"Generate {audio_label} audio"
            self.chained_step1_pill.setText(step1_text)
            self.chained_step2_pill.setText(step2_text)
            self.chained_order_card.setAccessibleName(
                f"{strings.CHAINED_TASK_TITLE}. {step1_text}, then {step2_text}. "
                f"{strings.CHAINED_TASK_BODY}"
            )
            self.chained_order_card.show()
            self.task_order_note.hide()
        else:
            self.busy_banner_card.hide()
            self.info_section_divider.show()
            self.chained_order_card.hide()
            self.task_order_note.show()

    def _sync_mode_state(self) -> None:
        self._apply_mode_selection_visuals()
        translating = self.translate_chk.isChecked() and self.translate_chk.isEnabled()
        want_audio = self._want_audio_opt
        translating_audio = (
            want_audio and translating and self.translate_audio_chk.isChecked()
        )

        src_code = self._source_lang
        if self.src_lang_combo.currentData() != src_code:
            idx = self.src_lang_combo.findData(src_code)
            if idx >= 0:
                self.src_lang_combo.blockSignals(True)
                self.src_lang_combo.setCurrentIndex(idx)
                self.src_lang_combo.blockSignals(False)

        cur_idx = self.stack.currentIndex()
        self.gen_time_note.setVisible(cur_idx == 3 and want_audio)
        self._sync_stepper_steps(cur_idx)
        if cur_idx not in (2, 3, 4):
            return

        if translating:
            tgt_code = normalize_language(str(self.tgt_lang_combo.currentData() or "es"))
            same_lang = flores_code_for_language(src_code) == flores_code_for_language(
                tgt_code
            )
        else:
            same_lang = False

        is_busy = self._active_task is not None
        if cur_idx == 2:
            if want_audio:
                cta_text, cta_icon = strings.BTN_NEXT, "chevron-right"
            elif translating:
                cta_text = (
                    strings.BTN_SAVE_FOR_LATER if is_busy else strings.BTN_TRANSLATE_SAVE
                )
                cta_icon = "bookmark" if is_busy else "globe"
            else:
                cta_text, cta_icon = strings.BTN_SAVE_BOOK, "book-open"
        elif cur_idx == 3 and self._wants_cast_step():
            cta_text, cta_icon = strings.BTN_NEXT, "chevron-right"
        else:
            if is_busy:
                cta_text, cta_icon = strings.BTN_SAVE_FOR_LATER, "bookmark"
            elif translating_audio:
                cta_text, cta_icon = strings.ACTION_TRANSLATE_AND_GENERATE, "headphones"
            else:
                cta_text, cta_icon = strings.BTN_GENERATE, "headphones"

        self.next_btn.setText(cta_text)
        set_button_icon(
            self.next_btn, cta_icon, self.tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )

        if translating and same_lang:
            self.translate_err_lbl.setText("Pick a different language to translate into.")
            self.translate_err_lbl.show()
            self.next_btn.setEnabled(False)
            return

        self.translate_err_lbl.hide()
        ready = len(self._chapters) > 0
        if translating:
            ready = ready and self._translation_model_ok
        if want_audio:
            ready = ready and self._models_ok
        self.next_btn.setEnabled(ready)

    def _sync_smart_voice_card_ui(self) -> None:
        chosen_lang = self.voice_selector.selected_language()
        supports_cast = get_language_option(chosen_lang).supports_english_accents
        analysis = self._cast_analysis
        has_cast = analysis is not None and len(analysis.cast) > 0
        kind_lbl = (
            "Fiction" if analysis and analysis.book_type == "fiction" else "Non-fiction"
        )
        if not supports_cast:
            self.smart_voice_chk.setEnabled(False)
            self.smart_voice_chk.setChecked(False)
            self.smart_voice_card.setCursor(Qt.CursorShape.ArrowCursor)
            self.smart_voice_title_lbl.setStyleSheet(
                f"color: {self.tokens.text_secondary};"
            )
            self.smart_voice_card.setStyleSheet(
                f"QFrame#Card {{ background-color: {self.tokens.bg};"
                f" border: 1px solid {self.tokens.divider};"
                f" border-radius: {self.tokens.radius_md}px; }}"
            )
            self.smart_voice_badge.setText("Unavailable")
            self.smart_voice_badge.show()
            self.smart_voice_hint.setText("Available for English books only.")
            return
        if not has_cast:
            self.smart_voice_chk.setEnabled(False)
            self.smart_voice_chk.setChecked(False)
            self.smart_voice_card.setCursor(Qt.CursorShape.ArrowCursor)
            self.smart_voice_title_lbl.setStyleSheet(
                f"color: {self.tokens.text_secondary};"
            )
            self.smart_voice_card.setStyleSheet(
                f"QFrame#Card {{ background-color: {self.tokens.bg};"
                f" border: 1px solid {self.tokens.divider};"
                f" border-radius: {self.tokens.radius_md}px; }}"
            )
            self.smart_voice_badge.setText(f"{kind_lbl} · 0 detected")
            self.smart_voice_badge.show()
            self.smart_voice_hint.setText(
                'No dialogue detected. Works with quoted, Name: "...", or NAME: script format.'
            )
            return
        self.smart_voice_chk.setEnabled(True)
        self.smart_voice_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.smart_voice_title_lbl.setStyleSheet(f"color: {self.tokens.text};")
        self.smart_voice_card.setStyleSheet("")
        count = len(analysis.cast)
        noun = "character" if count == 1 else "characters"
        checked = self.smart_voice_chk.isChecked()
        if checked and self._cast_reviewed:
            self.smart_voice_badge.setText(f"{count} {noun} · Configured")
            self.smart_voice_hint.setText(
                f"{count} {noun} ready · Click Next to review or change voices."
            )
        elif checked:
            self.smart_voice_badge.setText(f"{kind_lbl} · {count} detected")
            self.smart_voice_hint.setText(
                f"{count} {noun} detected · Click Next to assign character voices."
            )
        else:
            self.smart_voice_badge.setText(f"{kind_lbl} · {count} detected")
            self.smart_voice_hint.setText(
                "Uses distinct voices for dialogue · May take longer to generate"
            )
        self.smart_voice_badge.show()

    def _on_smart_voice_toggled(self, _checked: bool = False) -> None:
        self._sync_smart_voice_card_ui()
        self._sync_mode_state()

    def _current_cast_candidates(self) -> list[CastMember]:
        voice = self.voice_selector.selected_voice()
        engine = self.voice_selector.selected_engine()
        language = self.voice_selector.selected_language()
        if (
            self._cast_analysis is None
            or self._cast_analysis.suggested_narrator != voice
            or self._cast_cache_key != (self._chapters_version, engine, language)
        ):
            self._cast_analysis = analyze_book_cast(
                [c.text for c in self._chapters],
                narrator_voice=voice,
                engine=engine,
                language=language,
            )
            self._cast_cache_key = (self._chapters_version, engine, language)
        base = list(self._cast_analysis.cast)
        if not base:
            return []
        if self._custom_cast:
            return merge_cast_with_saved(base, self._custom_cast, engine=engine)
        return base

    def _enter_cast_step(self) -> bool:
        candidates = self._current_cast_candidates()
        if not candidates:
            self._sync_smart_voice_card_ui()
            return False
        voice = self.voice_selector.selected_voice()
        speed = self.voice_selector.selected_speed()
        style = self.voice_selector.style_kwargs()
        self.voice_selector.stop_and_park_preview()
        self.cast_panel.set_cast(
            candidates,
            voice,
            speed,
            engine=str(style["engine"]),
            device_mode=str(style["device_mode"]),
            language=str(style["language"]),
            chapter_texts=[c.text for c in self._chapters],
            preserve_styles=self._cast_reviewed,
        )
        self._set_step(4)
        return True

    def _refresh_cast_preview_state(self) -> None:
        if not self._chapters:
            self._sync_mode_state()
            return
        translating_audio = (
            self._want_audio_opt
            and self.translate_chk.isChecked()
            and self.translate_chk.isEnabled()
            and self.translate_audio_chk.isChecked()
        )
        if self._want_audio_opt and not translating_audio:
            chosen_engine = self.voice_selector.selected_engine()
            chosen_lang = self.voice_selector.selected_language()
            cache_key = (self._chapters_version, chosen_engine, chosen_lang)
            if cache_key == self._cast_cache_key and self._cast_analysis is not None:
                analysis = self._cast_analysis
            else:
                analysis = analyze_book_cast(
                    [c.text for c in self._chapters],
                    engine=chosen_engine,
                    language=chosen_lang,
                )
                self._cast_analysis = analysis
                self._cast_cache_key = cache_key
            self._sync_smart_voice_card_ui()
        self._sync_mode_state()

    def _go_next(self) -> None:
        cur = self.stack.currentIndex()
        if cur == 1:
            total_words = sum(c.word_count for c in self._chapters)
            sample_excerpt = extract_preview_excerpt([c.text for c in self._chapters])
            self.voice_selector.set_preview_text(sample_excerpt)
            self.voice_selector.set_book_context(
                None, self.title_input.text().strip() or self._extracted.title
            )
            meta_lang = (
                self._extracted.language
                if isinstance(self._extracted, ExtractedEpub)
                else None
            )
            sample_parts: list[str] = []
            sample_len = 0
            for ch in self._chapters:
                chunk = ch.text[: max(0, 16000 - sample_len)]
                if chunk:
                    sample_parts.append(chunk)
                    sample_len += len(chunk)
                if sample_len >= 16000:
                    break
            source_guess, _script = detect_book_language(
                "\n\n".join(sample_parts),
                metadata_language=meta_lang,
            )
            self._source_lang = source_guess
            self._original_voice_lang = source_guess
            formatted_src = format_language_with_script(source_guess)
            ch_count = len(self._chapters)
            ch_word = "chapter" if ch_count == 1 else "chapters"
            self.step3_summary.setText(
                f'"{self.title_input.text().strip() or "Untitled Book"}" · '
                f"{ch_count} {ch_word} ({total_words:,} words, "
                f"{format_duration_short(estimate_listening_seconds(total_words))}) · "
                f"Detected language: {formatted_src}"
            )
            self.src_detected_hint.setText(
                "Auto-detected from metadata"
                if language_from_bcp47(meta_lang) is not None
                else "Auto-detected from book text"
            )
            default_target = DEFAULT_LANGUAGE if source_guess != DEFAULT_LANGUAGE else "es"
            self._syncing_lang = True
            self.translate_chk.blockSignals(True)
            self.translate_audio_chk.blockSignals(True)
            try:
                self._set_combo_language(
                    self.tgt_country_combo, self.tgt_lang_combo, default_target
                )
                self.voice_selector.set_language(source_guess, auto_detected=False)
                self.translate_chk.setChecked(False)
                self.translate_audio_chk.setChecked(False)
            finally:
                self._syncing_lang = False
                self.translate_chk.blockSignals(False)
                self.translate_audio_chk.blockSignals(False)

            self._want_audio_opt = self._models_ok
            self._import_mode = self._derived_import_mode()
            self._refresh_cast_preview_state()
            if self._cast_analysis is not None and not self.storage.get_setting(
                "default_voice", ""
            ):
                self.voice_selector.set_voice(self._cast_analysis.suggested_narrator)
            self._set_step(2)
        elif cur == 2:
            if self._want_audio_opt:
                self._sync_voice_language_for_selection()
                self._refresh_cast_preview_state()
                self._set_step(3)
            else:
                self._save_book()
        elif cur == 3:
            if self._wants_cast_step():
                self._enter_cast_step()
            else:
                self._save_book()
        elif cur == 4:
            chosen = self.cast_panel.resulting_cast()
            if chosen:
                self._custom_cast = list(chosen)
                self._cast_reviewed = True
            self._save_book()

    def _save_book(self, start_generation: bool | None = None) -> None:
        if not self._extracted or not self._chapters:
            return
        translating = self.translate_chk.isChecked() and self.translate_chk.isEnabled()
        want_audio = (
            start_generation if start_generation is not None else self._want_audio_opt
        )
        translating_audio = (
            want_audio and translating and self.translate_audio_chk.isChecked()
        )
        want_orig_audio = want_audio and not translating_audio
        if translating_audio:
            self._sync_voice_to_target()

        voice = self.voice_selector.selected_voice()
        speed = self.voice_selector.selected_speed()
        style = self.voice_selector.style_kwargs()

        book_type = self._cast_analysis.book_type if self._cast_analysis else "non_fiction"
        smart_enabled = False
        cast_entries: list[object] = []

        if want_orig_audio and self.smart_voice_chk.isChecked():
            if self.stack.currentIndex() == 4:
                chosen = self.cast_panel.resulting_cast()
                if chosen:
                    smart_enabled = True
                    cast_entries = list(chosen)
                    self._custom_cast = list(chosen)
                    self._cast_reviewed = True
            elif self._cast_reviewed and self._custom_cast:
                candidates = self._current_cast_candidates()
                smart_enabled = bool(candidates)
                cast_entries = list(candidates)
            else:
                candidates = self._current_cast_candidates()
                if candidates:
                    smart_enabled = True
                    cast_entries = list(candidates)

        src_lang = self._source_lang
        tgt_lang = normalize_language(
            str(self.tgt_lang_combo.currentData() or style["language"])
        )
        book_language = src_lang if not want_orig_audio else str(style["language"])

        is_epub = isinstance(self._extracted, ExtractedEpub)
        page_count = 0 if is_epub else self._extracted.page_count
        book_id = self.storage.create_book(
            title=self.title_input.text().strip() or self._extracted.title,
            author=self.author_input.text().strip(),
            page_count=page_count,
            chapters=[ch.to_input() for ch in self._chapters],
            voice=voice,
            speed=speed,
            engine=str(style["engine"]),
            device_mode=str(style["device_mode"]),
            language=book_language,
            accent=str(style["accent"]),
            accent_strength=float(style["accent_strength"]),  # type: ignore[arg-type]
            emotion=str(style["emotion"]),
            emotion_strength=float(style["emotion_strength"]),  # type: ignore[arg-type]
            pitch=float(style["pitch"]),  # type: ignore[arg-type]
            expressiveness=float(style["expressiveness"]),  # type: ignore[arg-type]
            source_type="epub_tts" if is_epub else "pdf_tts",
            source_format="epub" if is_epub else "pdf",
        )
        if translating:
            trans_style = dict(style)
            trans_style["language"] = tgt_lang
            trans_style["voice"] = voice
            trans_style["speed"] = speed
            self._pending_translation = (
                src_lang,
                tgt_lang,
                trans_style,
                translating_audio,
            )
        else:
            self._pending_translation = None
        try:
            for rule in self.voice_selector.staged_book_rules():
                self.storage.add_pronunciation_rule(rule, book_id=book_id)
            self.storage.save_book_cast(book_id, book_type, smart_enabled, cast_entries)
            dest_cover = self.storage.cover_path(book_id)
            if self._staged_cover.is_file():
                dest_cover.parent.mkdir(parents=True, exist_ok=True)
                tmp_cover = dest_cover.with_name(f".{dest_cover.name}.tmp")
                try:
                    shutil.copy2(self._staged_cover, tmp_cover)
                    os.replace(tmp_cover, dest_cover)
                finally:
                    if tmp_cover.exists():
                        tmp_cover.unlink(missing_ok=True)
            if self._source_file_path is not None and self._source_file_path.is_file():
                self.storage.save_source_file(book_id, self._source_file_path)
        except Exception:
            try:
                self.storage.delete_book(book_id)
            except Exception:
                pass
            raise
        park_for_gen = want_orig_audio and self.pending_translation() is None
        self.cast_panel.cleanup(park_engine=park_for_gen)
        self.voice_selector.cleanup(park_engine=park_for_gen)
        self.book_saved.emit(
            book_id,
            want_orig_audio,
            voice,
            speed,
        )
        self.accept()

    def _cleanup_once(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        cast_panel = getattr(self, "cast_panel", None)
        if cast_panel is not None:
            cast_panel.cleanup()
        voice_selector = getattr(self, "voice_selector", None)
        if voice_selector is not None:
            voice_selector.cleanup()
        thread = self._extract_thread
        self._extract_thread = None
        if thread is not None:
            try:
                thread.succeeded.disconnect()
                thread.failed.disconnect()
            except Exception:
                pass
            try:
                if thread.isRunning():
                    thread.cancel()
                    thread.wait(3000)
            except RuntimeError:
                # Underlying C++ QThread already deleted via deleteLater
                pass
        self._tmp_dir.cleanup()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cleanup_once()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cleanup_once()
        super().reject()

    def accept(self) -> None:
        self._cleanup_once()
        super().accept()
