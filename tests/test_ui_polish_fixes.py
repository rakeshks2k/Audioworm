"""Regression tests for logo, reader fullscreen exit, dialog scrollbar overlap, and toast width."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from app.core.audio_import import AudiobookChapterDraft, ExtractedAudiobook
from app.core.storage import BookStorage, ChapterInput
from app.ui.add_book_dialog import AddBookDialog
from app.ui.edit_book_dialog import EditBookDialog
from app.ui.import_audio_dialog import ImportAudiobookDialog
from app.ui.main_window import MainWindow
from app.ui.theme import assets_dir, load_logo_pixmap, resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


def _make_readable_book(store: BookStorage) -> str:
    return store.create_book(
        "Test Reading Book",
        "Tester",
        2,
        [
            ChapterInput("Chapter One", "First paragraph of reading text. " * 20, 40),
            ChapterInput("Chapter Two", "Second paragraph of reading text. " * 20, 40),
        ],
    )


def test_about_logo_uses_latest_app_icon_asset(tmp_path: Path) -> None:
    _get_app()
    assert (assets_dir() / "logo.png").is_file()
    assert (assets_dir() / "logo.ico").is_file()
    assert not (assets_dir() / "logo.svg").exists()

    pix = load_logo_pixmap(36)
    assert not pix.isNull()
    img = pix.toImage()
    # Center pixel comes from the green/black/white mascot artwork, NOT the old solid white "B" on #2BB673
    src = QImage(str(assets_dir() / "logo.png")).scaled(
        img.size(),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    old_bg = QColor("#2BB673")
    # Check top-left inner corner matches new warm yellow backdrop instead of old green square
    sample_x = max(1, img.width() // 4)
    sample_y = max(1, img.height() // 6)
    rendered_px = img.pixelColor(sample_x, sample_y)
    src_px = src.pixelColor(sample_x, sample_y)
    assert abs(rendered_px.red() - src_px.red()) <= 8
    assert abs(rendered_px.green() - src_px.green()) <= 8
    assert abs(rendered_px.blue() - src_px.blue()) <= 8
    assert (
        abs(rendered_px.red() - old_bg.red())
        + abs(rendered_px.green() - old_bg.green())
        + abs(rendered_px.blue() - old_bg.blue())
    ) > 40

    store = BookStorage(tmp_path)
    win = MainWindow(store, verify_models_on_start=False)
    try:
        logos = [
            lbl
            for lbl in win.settings_view.findChildren(QLabel)
            if not lbl.pixmap().isNull() and lbl.width() == 36 and lbl.height() == 36
        ]
        assert logos
    finally:
        win.close()


def test_reader_fullscreen_escape_f11_and_exit_button(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    book_id = _make_readable_book(store)
    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1000, 640)
    win.show()
    QApplication.processEvents()
    try:
        win._open_reader_for_book_variant(book_id, None)
        win.reader_view._line_width = 820  # Wide mode on 1000 px window
        QApplication.processEvents()

        rv = win.reader_view
        assert not rv.exit_fullscreen_btn.isVisible()

        # Focus inside ReaderTextEdit (read-only QTextEdit) — previously broke Esc & F11!
        rv.text_edit.setFocus()
        QApplication.processEvents()

        # F11 toggles fullscreen ON even while text_edit has focus
        QTest.keyClick(rv.text_edit, Qt.Key.Key_F11)
        QApplication.processEvents()
        assert win._reader_fullscreen is True
        assert rv.exit_fullscreen_btn.isVisible()
        assert rv.top_bar_widget.isHidden()
        assert win.sidebar.isHidden()

        # Exit button is icon-only, circular 36x36 matching ReaderIconButton
        assert rv.exit_fullscreen_btn.objectName() == "ReaderIconButton"
        assert rv.exit_fullscreen_btn.text() == ""
        assert rv.exit_fullscreen_btn.width() == 36
        assert rv.exit_fullscreen_btn.height() == 36
        assert not rv.exit_fullscreen_btn.icon().isNull()

        # Exit button stays inside canvas bounds and clears the vertical scrollbar
        btn_geo = rv.exit_fullscreen_btn.geometry()
        assert btn_geo.right() <= rv.canvas.width() - 14
        assert btn_geo.top() >= 8

        # Pill must never overlap the text column: either it sits entirely in the
        # right empty gutter or top margin pushes the text cleanly below the pill.
        margins = rv.text_edit.viewportMargins()
        text_right_edge = rv.text_edit.width() - margins.right()
        pill_left_in_edit = rv.exit_fullscreen_btn.mapTo(
            rv.text_edit, rv.exit_fullscreen_btn.rect().topLeft()
        ).x()
        assert pill_left_in_edit > text_right_edge or margins.top() >= btn_geo.bottom() + 4

        # Reader themes restyle exit button cleanly
        for rtheme in ("light", "sepia", "dark"):
            rv._reader_theme = rtheme
            rv._apply_reader_surface()
            QApplication.processEvents()
            assert rv.exit_fullscreen_btn.isVisible()
            assert not rv.exit_fullscreen_btn.icon().isNull()

        # Ctrl+Esc must NOT intercept OS shortcut
        QTest.keyClick(rv.text_edit, Qt.Key.Key_Escape, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        assert win._reader_fullscreen is True

        # Plain Esc exits fullscreen even while ReaderTextEdit has focus!
        QTest.keyClick(rv.text_edit, Qt.Key.Key_Escape)
        QApplication.processEvents()
        assert win._reader_fullscreen is False
        assert not rv.exit_fullscreen_btn.isVisible()
        assert not rv.top_bar_widget.isHidden()
        assert not win.sidebar.isHidden()
        assert not rv.fullscreen_btn.isChecked()

        # Enter via top-bar button, exit via clickable floating Exit full screen button
        rv.fullscreen_btn.click()
        QApplication.processEvents()
        assert win._reader_fullscreen is True
        assert rv.exit_fullscreen_btn.isVisible()
        rv.exit_fullscreen_btn.click()
        QApplication.processEvents()
        assert win._reader_fullscreen is False
        assert not rv.exit_fullscreen_btn.isVisible()
        assert not rv.fullscreen_btn.isChecked()
    finally:
        win.close()


def test_dialog_metadata_column_clears_scrollbar(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    book_id = _make_readable_book(store)

    # ImportAudiobookDialog with 141 chapters (matching bug report screenshot)
    aud_dlg = ImportAudiobookDialog(store, tokens)
    extracted = ExtractedAudiobook(
        title="Children of Strife",
        author="Adrian Tchaikovsky",
        source_format="m4b",
        total_duration_ms=72_660_000,
        total_size_bytes=589 * 1024 * 1024,
        cover_bytes=None,
        chapters=[
            AudiobookChapterDraft(
                idx=i,
                title=f"Chapter {i + 1}",
                source_file=tmp_path / f"ch{i}.m4b",
                start_ms=i * 1000,
                duration_ms=1000,
            )
            for i in range(141)
        ],
    )
    aud_dlg._on_probe_succeeded(extracted)
    aud_dlg.show()
    QApplication.processEvents()
    try:
        for height in (590, 460):
            aud_dlg.resize(840 if height == 590 else 720, height)
            QApplication.processEvents()
            vp_w = aud_dlg.meta_scroll.viewport().width()
            # Every left-column control must stay strictly inside viewport width (no scrollbar overlap)
            for w in (
                aud_dlg.reset_cover_btn,
                aud_dlg.title_edit,
                aud_dlg.author_edit,
                aud_dlg.summary_lbl,
            ):
                right = w.mapTo(aud_dlg.meta_scroll.viewport(), w.rect().topRight()).x()
                assert right < vp_w, f"{w} right={right} >= viewport={vp_w} at h={height}"
            assert (
                aud_dlg.change_cover_btn.width()
                >= aud_dlg.change_cover_btn.sizeHint().width()
            )
            assert (
                aud_dlg.reset_cover_btn.width()
                >= aud_dlg.reset_cover_btn.sizeHint().width()
            )
    finally:
        aud_dlg.close()

    # Sibling AddBookDialog & EditBookDialog share the same safe width invariant
    add_dlg = AddBookDialog(store, tokens)
    add_dlg._set_step(1)
    add_dlg.resize(720, 460)
    add_dlg.show()
    QApplication.processEvents()
    try:
        vp_w = add_dlg.meta_scroll.viewport().width()
        for w in (add_dlg.reset_cover_btn, add_dlg.title_input, add_dlg.author_input):
            right = w.mapTo(add_dlg.meta_scroll.viewport(), w.rect().topRight()).x()
            assert right < vp_w
    finally:
        add_dlg.close()

    edit_dlg = EditBookDialog(store, book_id, tokens)
    edit_dlg.resize(720, 460)
    edit_dlg.show()
    QApplication.processEvents()
    try:
        vp_w = edit_dlg.meta_scroll.viewport().width()
        for w in (edit_dlg.reset_cover_btn, edit_dlg.title_edit, edit_dlg.author_edit):
            right = w.mapTo(edit_dlg.meta_scroll.viewport(), w.rect().topRight()).x()
            assert right < vp_w
    finally:
        edit_dlg.close()


def test_toast_width_expands_after_shorter_toast(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1200, 760)
    win.show()
    QApplication.processEvents()
    try:
        win.show_toast("Exporting audio...")
        QApplication.processEvents()
        short_w = win.toast.width()

        long_name = 'Exported "Children of Strife.m4b".'
        win.show_toast(long_name)
        QApplication.processEvents()
        fm = win.toast.fontMetrics()
        single_line_w = fm.horizontalAdvance(long_name)
        assert win.toast.width() >= single_line_w + win.toast.contentsMargins().left()
        assert win.toast.width() > short_w
        # Must fit comfortably on a single line (height < 2x line spacing + margins)
        cm = win.toast.contentsMargins()
        assert win.toast.height() < fm.lineSpacing() * 2 + cm.top() + cm.bottom()

        # Very long message clamps to max width (520 px) and wraps
        huge = "This is a very long error message " * 8
        win.show_toast(huge)
        QApplication.processEvents()
        assert win.toast.width() <= 520
        assert win.toast.height() > fm.lineSpacing() * 2
    finally:
        win.close()
