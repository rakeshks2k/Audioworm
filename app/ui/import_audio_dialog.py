"""Two-step Import Audiobook dialog for M4B and MP3 files or folders."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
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

from app.core.audio_import import (
    AudiobookChapterDraft,
    AudioImportError,
    ExtractedAudiobook,
    copy_audiobook_files,
    probe_audiobook_sources_isolated,
)
from app.core.pdf_import import (
    CoverImageError,
    generate_fallback_cover,
    sanitize_cover_bytes,
    sanitize_cover_file,
)
from app.core.storage import BookStorage, ImportedAudioChapterInput
from app.ui import strings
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
    warning_dialog,
)


def _format_duration_clock(duration_ms: int) -> str:
    """Format milliseconds into MM:SS or H:MM:SS."""
    total_sec = max(0, int(round(duration_ms / 1000)))
    hrs, rem = divmod(total_sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_bytes_human(num_bytes: int) -> str:
    """Format byte size cleanly for user summary."""
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    if mb >= 1:
        return f"{mb:.0f} MB"
    kb = max(1, int(round(num_bytes / 1024)))
    return f"{kb} KB"


class AudioProbeThread(QThread):
    """Background worker that probes M4B or MP3 metadata without blocking UI."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, sources: list[Path], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sources = list(sources)

    def run(self) -> None:
        try:
            extracted = probe_audiobook_sources_isolated(self.sources)
            self.succeeded.emit(extracted)
        except AudioImportError as exc:
            self.failed.emit(str(exc))
        except Exception:
            self.failed.emit("Audioworm could not read the selected audiobook files.")


class AudioCopyThread(QThread):
    """Background worker that stream-copies audio files and saves SQLite rows."""

    # Use object for byte counts so audiobooks > 2 GiB never overflow 32-bit Signal(int)
    progress_changed = Signal(object, object)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        storage: BookStorage,
        title: str,
        author: str,
        source_format: str,
        chapters: list[AudiobookChapterDraft],
        staged_cover: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.title = title
        self.author = author
        self.source_format = source_format
        self.chapters = list(chapters)
        self.staged_cover = staged_cover

    def run(self) -> None:
        book_id = str(uuid.uuid4())
        try:
            self.storage.ensure_book_dirs(book_id)
            copied_rows = copy_audiobook_files(
                self.chapters,
                self.storage.audio_dir(book_id),
                progress_cb=lambda done, total: self.progress_changed.emit(done, total),
            )
            ch_inputs = [
                ImportedAudioChapterInput(
                    title=ch_title,
                    audio_path=dest_path,
                    audio_start_ms=start_ms,
                    duration_ms=dur_ms,
                )
                for ch_title, dest_path, start_ms, dur_ms in copied_rows
            ]

            cover_dest = self.storage.cover_path(book_id)
            if self.staged_cover.is_file():
                shutil.copy2(self.staged_cover, cover_dest)
            else:
                generate_fallback_cover(self.title, cover_dest)

            self.storage.create_imported_audiobook(
                title=self.title,
                author=self.author,
                source_format=self.source_format,
                chapters=ch_inputs,
                book_id=book_id,
            )
            self.succeeded.emit(book_id)
        except AudioImportError as exc:
            shutil.rmtree(self.storage.book_dir(book_id), ignore_errors=True)
            self.failed.emit(str(exc))
        except Exception:
            shutil.rmtree(self.storage.book_dir(book_id), ignore_errors=True)
            self.failed.emit("Could not copy audiobook into the local library.")
        finally:
            self.storage.close_thread_connection()


class AudioDropZoneFrame(QFrame):
    """Drag-and-drop M4B, MP3, or folder receiver frame."""

    sources_dropped = Signal(list)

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
        dropped: list[Path] = []
        for url in urls:
            local = url.toLocalFile()
            if local:
                dropped.append(Path(local))
        if dropped:
            self.sources_dropped.emit(dropped)
            event.acceptProposedAction()
            return
        event.ignore()


class ImportAudiobookDialog(QDialog):
    """Two-step modal dialog for importing existing M4B or MP3 audiobooks."""

    audiobook_imported = Signal(str)

    def __init__(
        self,
        storage: BookStorage,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.tokens = tokens
        self.setObjectName("ImportAudiobookDialog")
        self.setWindowTitle(strings.AUDIO_IMPORT_TITLE)
        self.setModal(True)
        self.resize(840, 590)
        self.setMinimumSize(720, 460)
        fit_dialog_to_screen(self)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "ImportAudiobookDialog"))

        self._probe_thread: AudioProbeThread | None = None
        self._copy_thread: AudioCopyThread | None = None
        self._extracted: ExtractedAudiobook | None = None
        self._chapter_title_edits: list[QLineEdit] = []
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="audioworm_audio_cover_")
        self._staged_cover = Path(self._tmp_dir.name) / "cover.jpg"
        self._cleaned_up = False

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        self.stepper = WizardStepper(
            [strings.AUDIO_STEP_1_LABEL, strings.AUDIO_STEP_2_LABEL],
            tokens,
            self,
        )
        self.step_labels = self.stepper.step_labels
        root.addWidget(self.stepper)

        top_div = QFrame(self)
        top_div.setObjectName("SettingDivider")
        top_div.setFixedHeight(1)
        root.addWidget(top_div)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("WizardStack")
        root.addWidget(self.stack, 1)

        self._build_step1()
        self._build_step2()

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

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

        self.back_btn = QPushButton(strings.BTN_BACK, self)
        self.back_btn.setObjectName("DialogSecondaryButton")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.back_btn, "chevron-left", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.back_btn.clicked.connect(self._go_back)
        footer.addWidget(self.back_btn)

        self.save_btn = QPushButton(strings.AUDIO_IMPORT_SAVE, self)
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.save_btn, "plus", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.save_btn.clicked.connect(self._start_copy)
        footer.addWidget(self.save_btn)

        root.addLayout(footer)
        self._set_step(0)

    def _build_step1(self) -> None:
        page = QWidget(self)
        page.setObjectName("WizardPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)

        self.drop_zone = AudioDropZoneFrame(page)
        self.drop_zone.setObjectName("DropZoneCard")
        self.drop_zone.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.drop_zone.setMinimumHeight(260)
        self.drop_zone.sources_dropped.connect(self.start_probe)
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
            load_svg_icon("headphones", self.tokens.brand_500, 32).pixmap(32, 32)
        )
        dz_layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignCenter)

        title_lbl = QLabel(strings.AUDIO_IMPORT_DROP, self.drop_zone)
        title_lbl.setObjectName("SectionTitle")
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dz_layout.addWidget(title_lbl)

        sub_lbl = QLabel(strings.AUDIO_IMPORT_SUB, self.drop_zone)
        sub_lbl.setObjectName("Caption")
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setWordWrap(True)
        dz_layout.addWidget(sub_lbl)

        dz_layout.addSpacing(4)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.choose_files_btn = QPushButton(strings.AUDIO_CHOOSE_FILES, self.drop_zone)
        self.choose_files_btn.setObjectName("PrimaryButton")
        self.choose_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.choose_files_btn,
            "headphones",
            self.tokens.on_brand,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.choose_files_btn.clicked.connect(self._choose_audio_files)
        btn_row.addWidget(self.choose_files_btn)

        self.choose_folder_btn = QPushButton(strings.AUDIO_CHOOSE_FOLDER, self.drop_zone)
        self.choose_folder_btn.setObjectName("DialogSecondaryButton")
        self.choose_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.choose_folder_btn,
            "folder-open",
            self.tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.choose_folder_btn.clicked.connect(self._choose_audio_folder)
        btn_row.addWidget(self.choose_folder_btn)

        dz_layout.addLayout(btn_row)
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
        root_col = QVBoxLayout(page)
        root_col.setContentsMargins(0, 8, 0, 8)
        root_col.setSpacing(12)

        outer = QHBoxLayout()
        outer.setSpacing(20)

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
        self.change_cover_btn = QPushButton(strings.ACTION_CHANGE_COVER, left_host)
        self.change_cover_btn.setObjectName("DialogSecondaryButton")
        self.change_cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.change_cover_btn.setToolTip("Upload a new PNG or JPG cover image")
        set_button_icon(
            self.change_cover_btn,
            "upload",
            self.tokens.text,
            size=ICON_MD,
            gap=ICON_TEXT_GAP,
        )
        self.change_cover_btn.clicked.connect(self._choose_cover_image)
        cover_actions.addWidget(self.change_cover_btn, 1)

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
        self.title_edit = QLineEdit(left_host)
        self.title_edit.setProperty("metaInput", "true")
        self.title_edit.setAccessibleName("Book title")
        title_sec.addWidget(self.title_edit)
        left.addLayout(title_sec)

        author_sec = QVBoxLayout()
        author_sec.setSpacing(5)
        author_lbl = QLabel("Author", left_host)
        author_lbl.setObjectName("Caption")
        author_sec.addWidget(author_lbl)
        self.author_edit = QLineEdit(left_host)
        self.author_edit.setProperty("metaInput", "true")
        self.author_edit.setPlaceholderText("Author (optional)")
        self.author_edit.setAccessibleName("Author")
        author_sec.addWidget(self.author_edit)
        left.addLayout(author_sec)

        self.summary_lbl = QLabel("", left_host)
        self.summary_lbl.setObjectName("Caption")
        self.summary_lbl.setWordWrap(True)
        left.addWidget(self.summary_lbl)
        left.addStretch(1)

        meta_scroll.setWidget(left_host)
        ensure_meta_scroll_width(
            meta_scroll,
            (self.change_cover_btn, self.reset_cover_btn),
            button_spacing=8,
            right_margin=14,
        )
        outer.addWidget(meta_scroll, 0)

        right = QVBoxLayout()
        right.setSpacing(10)
        ch_header = QLabel("Chapters", page)
        ch_header.setObjectName("SectionTitle")
        right.addWidget(ch_header)

        self.ch_scroll = QScrollArea(page)
        self.ch_scroll.setObjectName("WizardScroll")
        self.ch_scroll.setWidgetResizable(True)
        self.ch_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.ch_scroll.viewport().setAutoFillBackground(False)
        self.ch_host = QWidget(self.ch_scroll)
        self.ch_host.setObjectName("WizardPage")
        self.ch_layout = QVBoxLayout(self.ch_host)
        self.ch_layout.setContentsMargins(0, 4, 8, 8)
        self.ch_layout.setSpacing(10)
        self.ch_scroll.setWidget(self.ch_host)
        right.addWidget(self.ch_scroll, 1)
        outer.addLayout(right, 1)

        root_col.addLayout(outer, 1)

        self.copy_status = QLabel("", page)
        self.copy_status.setObjectName("Caption")
        self.copy_status.hide()
        root_col.addWidget(self.copy_status)

        self.copy_progress = QProgressBar(page)
        self.copy_progress.setRange(0, 100)
        self.copy_progress.hide()
        root_col.addWidget(self.copy_progress)

        self.step2_error = QLabel("", page)
        self.step2_error.setObjectName("ErrorText")
        self.step2_error.setWordWrap(True)
        self.step2_error.hide()
        root_col.addWidget(self.step2_error)

        self.stack.addWidget(page)

    def _set_step(self, step_idx: int) -> None:
        self.stack.setCurrentIndex(step_idx)
        self.stepper.set_step(step_idx)
        self.back_btn.setVisible(step_idx == 1)
        self.save_btn.setVisible(step_idx == 1)
        self.save_btn.setEnabled(step_idx == 1 and self._extracted is not None)

    def _choose_audio_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            strings.AUDIO_CHOOSE_FILES,
            str(Path.home()),
            "Audiobooks (*.m4b *.mp3);;M4B Audiobooks (*.m4b);;MP3 Files (*.mp3)",
        )
        if paths:
            self.start_probe([Path(p) for p in paths])

    def _choose_audio_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, strings.AUDIO_CHOOSE_FOLDER, str(Path.home())
        )
        if folder:
            self.start_probe([Path(folder)])

    def start_probe(self, sources: list[Path]) -> None:
        probe = self._probe_thread
        if probe is not None and self._is_thread_running(probe):
            return
        self.step1_error.hide()
        self.step1_status.setText(strings.AUDIO_PROBING)
        self.step1_status.show()
        self.step1_progress.show()
        self.choose_files_btn.setEnabled(False)
        self.choose_folder_btn.setEnabled(False)

        probe = AudioProbeThread(sources, self)
        self._probe_thread = probe
        probe.succeeded.connect(self._on_probe_succeeded)
        probe.failed.connect(self._on_probe_failed)
        probe.finished.connect(lambda t=probe: self._on_probe_finished(t))
        probe.finished.connect(probe.deleteLater)
        probe.start()

    @staticmethod
    def _is_thread_running(thread: QThread | None) -> bool:
        if thread is None:
            return False
        try:
            return bool(thread.isRunning())
        except RuntimeError:
            return False

    def _on_probe_finished(self, thread: object) -> None:
        if self._probe_thread is thread:
            self._probe_thread = None

    def _on_copy_finished(self, thread: object) -> None:
        if self._copy_thread is thread:
            self._copy_thread = None

    def _on_probe_succeeded(self, extracted_obj: object) -> None:
        if not isinstance(extracted_obj, ExtractedAudiobook):
            self._on_probe_failed("Audioworm could not read the selected audiobook files.")
            return
        extracted = extracted_obj
        self._extracted = extracted
        self.step1_progress.hide()
        self.step1_status.setText("")
        self.step1_status.hide()
        self.choose_files_btn.setEnabled(True)
        self.choose_folder_btn.setEnabled(True)

        self.title_edit.setText(extracted.title)
        self.author_edit.setText(extracted.author)
        self.summary_lbl.setText(
            f"{extracted.source_format.upper()} · "
            f"{len(extracted.chapters)} chapters · "
            f"{_format_duration_clock(extracted.total_duration_ms)} · "
            f"{_format_bytes_human(extracted.total_size_bytes)}"
        )

        # Prepare cover preview from embedded/folder artwork or clean fallback
        cover_ready = False
        if extracted.cover_bytes:
            try:
                sanitize_cover_bytes(extracted.cover_bytes, self._staged_cover)
                cover_ready = True
            except CoverImageError:
                cover_ready = False
        if not cover_ready:
            generate_fallback_cover(extracted.title, self._staged_cover)
        self._refresh_cover_preview()

        self._render_chapter_rows()
        self.step2_error.hide()
        self._set_step(1)

    def _on_probe_failed(self, msg: str) -> None:
        self.step1_progress.hide()
        self.step1_status.setText("")
        self.step1_status.hide()
        self.choose_files_btn.setEnabled(True)
        self.choose_folder_btn.setEnabled(True)
        self.step1_error.setText(msg)
        self.step1_error.show()

    def _refresh_cover_preview(self) -> None:
        pix = rounded_cover_pixmap(
            self._staged_cover, 144, 144, self.tokens.radius_md, self.tokens
        )
        self.cover_preview.setPixmap(pix)

    def _choose_cover_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose cover image",
            str(Path.home()),
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if not path:
            return
        try:
            sanitize_cover_file(Path(path), self._staged_cover)
            self._refresh_cover_preview()
        except CoverImageError as exc:
            msg = (
                strings.ERR_IMAGE_TOO_LARGE
                if exc.code == "too_large"
                else strings.ERR_IMAGE_CORRUPT
            )
            warning_dialog(self, strings.ACTION_CHANGE_COVER, msg, tokens=self.tokens)

    def _reset_cover(self) -> None:
        fallback_title = self.title_edit.text().strip() or (
            self._extracted.title if self._extracted else "Untitled Audiobook"
        )
        generate_fallback_cover(fallback_title, self._staged_cover)
        self._refresh_cover_preview()

    def _render_chapter_rows(self) -> None:
        self._chapter_title_edits.clear()
        while self.ch_layout.count():
            item = self.ch_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if self._extracted is None:
            return
        self.ch_host.setUpdatesEnabled(False)
        try:
            for ch in self._extracted.chapters:
                row = QFrame(self.ch_host)
                row.setObjectName("ChapterRow")
                hl = QHBoxLayout(row)
                hl.setContentsMargins(12, 6, 10, 6)
                hl.setSpacing(10)

                num_lbl = QLabel(f"{ch.idx + 1}.", row)
                num_lbl.setObjectName("Caption")
                num_lbl.setMinimumWidth(28)
                hl.addWidget(num_lbl)

                edit = QLineEdit(ch.title, row)
                edit.setAccessibleName(f"Chapter {ch.idx + 1} title")
                self._chapter_title_edits.append(edit)
                hl.addWidget(edit, 1)

                dur_lbl = QLabel(_format_duration_clock(ch.duration_ms), row)
                dur_lbl.setObjectName("Caption")
                hl.addWidget(dur_lbl)
                self.ch_layout.addWidget(row)
            self.ch_layout.addStretch(1)
        finally:
            self.ch_host.setUpdatesEnabled(True)

    def _go_back(self) -> None:
        if self._is_thread_running(self._copy_thread):
            return
        self._set_step(0)

    def _start_copy(self) -> None:
        if self._extracted is None:
            return
        if self._is_thread_running(self._copy_thread):
            return

        updated_chapters: list[AudiobookChapterDraft] = []
        for ch, edit in zip(
            self._extracted.chapters, self._chapter_title_edits, strict=True
        ):
            clean_title = edit.text().strip() or ch.title
            updated_chapters.append(
                AudiobookChapterDraft(
                    idx=ch.idx,
                    title=clean_title,
                    source_file=ch.source_file,
                    start_ms=ch.start_ms,
                    duration_ms=ch.duration_ms,
                )
            )

        self.step2_error.hide()
        self.copy_status.setText(strings.AUDIO_COPYING)
        self.copy_status.show()
        self.copy_progress.setRange(0, 100)
        self.copy_progress.setValue(0)
        self.copy_progress.show()
        self.save_btn.setEnabled(False)
        self.back_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)

        title = self.title_edit.text().strip() or self._extracted.title
        author = self.author_edit.text().strip()
        copy_thread = AudioCopyThread(
            storage=self.storage,
            title=title,
            author=author,
            source_format=self._extracted.source_format,
            chapters=updated_chapters,
            staged_cover=self._staged_cover,
            parent=self,
        )
        self._copy_thread = copy_thread
        copy_thread.progress_changed.connect(self._on_copy_progress)
        copy_thread.succeeded.connect(self._on_copy_succeeded)
        copy_thread.failed.connect(self._on_copy_failed)
        copy_thread.finished.connect(lambda t=copy_thread: self._on_copy_finished(t))
        copy_thread.finished.connect(copy_thread.deleteLater)
        copy_thread.start()

    def _on_copy_progress(self, done_bytes: int, total_bytes: int) -> None:
        if total_bytes <= 0:
            return
        pct = max(0, min(100, int((done_bytes / total_bytes) * 100)))
        self.copy_progress.setValue(pct)

    def _on_copy_succeeded(self, book_id: str) -> None:
        self.copy_progress.setValue(100)
        self.audiobook_imported.emit(book_id)
        self.accept()

    def _on_copy_failed(self, msg: str) -> None:
        self.copy_progress.hide()
        self.copy_status.hide()
        self.save_btn.setEnabled(True)
        self.back_btn.setEnabled(True)
        self.cancel_btn.setEnabled(True)
        self.step2_error.setText(msg)
        self.step2_error.show()

    def _cleanup_once(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        probe = self._probe_thread
        self._probe_thread = None
        if probe is not None:
            try:
                probe.succeeded.disconnect()
                probe.failed.disconnect()
            except Exception:
                pass
            try:
                if probe.isRunning():
                    probe.wait(2000)
            except RuntimeError:
                pass
        self._tmp_dir.cleanup()

    def accept(self) -> None:
        self._cleanup_once()
        super().accept()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._is_thread_running(self._copy_thread):
            self.copy_status.setText(
                "Import in progress. Please wait until copying finishes."
            )
            self.copy_status.show()
            event.ignore()
            return
        self._cleanup_once()
        super().closeEvent(event)

    def reject(self) -> None:
        if self._is_thread_running(self._copy_thread):
            self.copy_status.setText(
                "Import in progress. Please wait until copying finishes."
            )
            self.copy_status.show()
            return
        self._cleanup_once()
        super().reject()
