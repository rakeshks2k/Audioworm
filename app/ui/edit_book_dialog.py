"""Modal dialog for editing a book's metadata (title, author, cover, chapters)."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.core.pdf_import import (
    CoverImageError,
    generate_fallback_cover,
    sanitize_cover_file,
)
from app.core.storage import BookStorage
from app.ui import strings
from app.ui.library_view import rounded_cover_pixmap
from app.ui.theme import (
    ICON_MD,
    ICON_TEXT_GAP,
    ThemeTokens,
    dialog_editor_stylesheet,
    ensure_meta_scroll_width,
    fit_dialog_to_screen,
    set_button_icon,
    warning_dialog,
)


class EditBookDialog(QDialog):
    """Edit title, author, square cover art, and chapter titles for an existing book."""

    metadata_saved = Signal(str)

    def __init__(
        self,
        storage: BookStorage,
        book_id: str,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        self.book_id = book_id
        self.tokens = tokens
        self.setObjectName("EditBookDialog")
        self.setWindowTitle(strings.EDIT_METADATA_TITLE)
        self.setModal(True)
        self.resize(840, 620)
        self.setMinimumSize(720, 460)
        fit_dialog_to_screen(self)

        book = self.storage.get_book(book_id)
        if book is None:
            raise ValueError(f"Book not found: {book_id}")
        self._book = book
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="audioworm_edit_cover_")
        self._staged_cover = Path(self._tmp_dir.name) / "cover.jpg"
        self._cover_changed = False
        self._chapters = self.storage.get_chapters(book_id, include_text=False)
        self._chapter_edits: list[tuple[int, QLineEdit]] = []

        existing_cover = self.storage.cover_path(book_id)
        if existing_cover.is_file():
            shutil.copy2(existing_cover, self._staged_cover)
        else:
            generate_fallback_cover(str(book["title"]), self._staged_cover)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(16)

        body = QHBoxLayout()
        body.setSpacing(20)

        # Left column inside a frameless scroll area so controls never overlap on resize/DPI scaling
        self.meta_scroll = QScrollArea(self)
        self.meta_scroll.setObjectName("EditDialogScroll")
        self.meta_scroll.setWidgetResizable(True)
        self.meta_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.meta_scroll.viewport().setAutoFillBackground(False)
        self.meta_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        left_host = QWidget(self.meta_scroll)
        left_host.setObjectName("EditDialogHost")
        left = QVBoxLayout(left_host)
        left.setContentsMargins(0, 0, 14, 8)
        left.setSpacing(10)

        self.cover_preview = QLabel(left_host)
        self.cover_preview.setFixedSize(168, 168)
        self.cover_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self.cover_preview, 0, Qt.AlignmentFlag.AlignHCenter)

        cover_actions = QHBoxLayout()
        cover_actions.setSpacing(8)
        self.cover_btn = QPushButton(strings.ACTION_CHANGE_COVER, left_host)
        self.cover_btn.setObjectName("DialogSecondaryButton")
        self.cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cover_btn.setToolTip("Upload a new PNG or JPG cover image")
        set_button_icon(
            self.cover_btn, "upload", tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cover_btn.clicked.connect(self._choose_cover)
        cover_actions.addWidget(self.cover_btn, 1)

        self.reset_cover_btn = QPushButton(strings.EDIT_RESET_COVER, left_host)
        self.reset_cover_btn.setObjectName("DialogGhostButton")
        self.reset_cover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_cover_btn.setToolTip("Restore default cover")
        set_button_icon(
            self.reset_cover_btn,
            "rotate-ccw",
            tokens.text_secondary,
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
        self.title_edit = QLineEdit(str(book["title"]), left_host)
        self.title_edit.setProperty("metaInput", "true")
        self.title_edit.setAccessibleName("Book title")
        title_sec.addWidget(self.title_edit)
        left.addLayout(title_sec)

        author_sec = QVBoxLayout()
        author_sec.setSpacing(5)
        author_lbl = QLabel("Author", left_host)
        author_lbl.setObjectName("Caption")
        author_sec.addWidget(author_lbl)
        self.author_edit = QLineEdit(str(book.get("author") or ""), left_host)
        self.author_edit.setProperty("metaInput", "true")
        self.author_edit.setPlaceholderText("Author (optional)")
        self.author_edit.setAccessibleName("Author")
        author_sec.addWidget(self.author_edit)
        left.addLayout(author_sec)

        source_type = str(book.get("source_type") or "pdf_tts")
        if source_type == "imported_audio":
            fmt = str(book.get("source_format") or "audio").upper()
            src_desc = f"Source: Imported {fmt} audiobook"
        elif source_type == "epub_tts":
            src_desc = "Source: EPUB eBook"
        else:
            src_desc = "Source: Text PDF book"
        src_lbl = QLabel(src_desc, left_host)
        src_lbl.setObjectName("Caption")
        left.addWidget(src_lbl)
        left.addStretch(1)

        self.meta_scroll.setWidget(left_host)
        body.addWidget(self.meta_scroll, 0)

        right = QVBoxLayout()
        right.setSpacing(10)
        ch_hdr = QLabel("Chapter titles", self)
        ch_hdr.setObjectName("SectionTitle")
        right.addWidget(ch_hdr)

        scroll = QScrollArea(self)
        scroll.setObjectName("EditDialogScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setAutoFillBackground(False)
        host = QWidget(scroll)
        host.setObjectName("EditDialogHost")
        ch_layout = QVBoxLayout(host)
        ch_layout.setContentsMargins(0, 4, 8, 8)
        ch_layout.setSpacing(10)

        for ch in self._chapters:
            idx = int(ch["idx"])
            row = QFrame(host)
            row.setObjectName("ChapterRow")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 6, 10, 6)
            rl.setSpacing(10)
            num_lbl = QLabel(f"{idx + 1}.", row)
            num_lbl.setObjectName("Caption")
            num_lbl.setMinimumWidth(28)
            rl.addWidget(num_lbl)
            edit = QLineEdit(str(ch["title"]), row)
            edit.setAccessibleName(f"Chapter {idx + 1} title")
            self._chapter_edits.append((idx, edit))
            rl.addWidget(edit, 1)
            ch_layout.addWidget(row)
        ch_layout.addStretch(1)
        scroll.setWidget(host)
        right.addWidget(scroll, 1)
        body.addLayout(right, 1)

        root.addLayout(body, 1)

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addStretch(1)
        self.cancel_btn = QPushButton(strings.BTN_CANCEL, self)
        self.cancel_btn.setObjectName("DialogSecondaryButton")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            self.cancel_btn, "x", tokens.text_secondary, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)

        self.save_btn = QPushButton(strings.BTN_SAVE_CHANGES, self)
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setDefault(True)
        set_button_icon(
            self.save_btn, "check", tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        self.save_btn.clicked.connect(self.save_and_close)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        self._apply_dialog_styles()
        ensure_meta_scroll_width(
            self.meta_scroll,
            (self.cover_btn, self.reset_cover_btn),
            button_spacing=8,
            right_margin=14,
        )
        self._refresh_cover()
        self.title_edit.setFocus()
        self.title_edit.deselect()

    def _apply_dialog_styles(self) -> None:
        self.setStyleSheet(dialog_editor_stylesheet(self.tokens, "EditBookDialog"))

    def _refresh_cover(self) -> None:
        pix = rounded_cover_pixmap(
            self._staged_cover, 168, 168, self.tokens.radius_md, self.tokens
        )
        self.cover_preview.setPixmap(pix)

    def _choose_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose cover image",
            "",
            "Images (*.png *.jpg *.jpeg *.webp)",
        )
        if not path:
            return
        try:
            sanitize_cover_file(Path(path), self._staged_cover)
            self._cover_changed = True
            self._refresh_cover()
        except CoverImageError as exc:
            msg = (
                strings.ERR_IMAGE_TOO_LARGE
                if exc.code == "too_large"
                else strings.ERR_IMAGE_CORRUPT
            )
            warning_dialog(self, strings.ACTION_CHANGE_COVER, msg, tokens=self.tokens)

    def _reset_cover(self) -> None:
        title = self.title_edit.text().strip() or str(self._book["title"])
        generate_fallback_cover(title, self._staged_cover)
        self._cover_changed = True
        self._refresh_cover()

    def save_and_close(self) -> None:
        title = self.title_edit.text().strip() or str(self._book["title"])
        author = self.author_edit.text().strip()
        self.storage.update_book_meta(self.book_id, title=title, author=author)
        self.storage.rename_chapters(
            self.book_id,
            [(idx, edit.text()) for idx, edit in self._chapter_edits],
        )
        if self._cover_changed and self._staged_cover.is_file():
            dest = self.storage.cover_path(self.book_id)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_cover = dest.with_name(f".{dest.name}.tmp")
            try:
                shutil.copy2(self._staged_cover, tmp_cover)
                os.replace(tmp_cover, dest)
            finally:
                if tmp_cover.exists():
                    tmp_cover.unlink(missing_ok=True)
        self.metadata_saved.emit(self.book_id)
        self._tmp_dir.cleanup()
        self.accept()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._tmp_dir.cleanup()
        super().closeEvent(event)

    def reject(self) -> None:
        self._tmp_dir.cleanup()
        super().reject()
