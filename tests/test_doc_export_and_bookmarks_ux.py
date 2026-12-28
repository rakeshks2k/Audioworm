"""Tests for full-card bookmark clicking, top-aligned empty state, and Reading Mode doc exports."""

from __future__ import annotations

import zipfile
from pathlib import Path

from PIL import Image
from pypdf import PdfReader
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from app.core.epub_import import extract_epub_isolated
from app.core.storage import BookStorage, ChapterInput
from app.ui import reader_view as rv_mod
from app.ui.main_window import MainWindow


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def test_bookmark_empty_alignment_and_full_card_click_without_edit_delete(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    long_text = (
        "\n\n".join(
            f"Paragraph {i} contains enough prose to make the document scrollable."
            for i in range(40)
        )
        + "\n\nFinal target anchor line for bookmark jump testing."
    )
    book_id = store.create_book(
        "Bookmark UX Book",
        "Tester",
        4,
        [ChapterInput("Chapter 1", long_text, 400)],
    )
    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1000, 640)
    win.show()
    try:
        win._open_book_page(book_id)
        win.book_page.read_btn.click()
        QApplication.processEvents()

        # Empty bookmarks panel aligns header + "No bookmarks yet" + subtext cleanly at top
        win.reader_view.bookmarks_btn.click()
        QApplication.processEvents()
        panel = win.reader_view.bookmarks_panel
        empty_title = win.reader_view.bm_empty_title
        empty_sub = win.reader_view.bm_empty_lbl
        assert empty_title.text() == "No bookmarks yet"
        assert "right-click" in empty_sub.text().lower()
        assert not empty_title.isHidden()
        assert not empty_sub.isHidden()
        title_y = empty_title.mapTo(panel, QPoint(0, 0)).y()
        sub_y = empty_sub.mapTo(panel, QPoint(0, 0)).y()
        assert 0 < title_y < 100
        assert sub_y > title_y
        assert sub_y - (title_y + empty_title.height()) < 24

        # Create a scrolled bookmark with an excerpt so sub_lbl renders below the title
        doc = win.reader_view.text_edit.toPlainText()
        target_pos = doc.index("Final target anchor line")
        bm_id = win.reader_view.add_bookmark_at_offset(
            target_pos,
            "Final target anchor line",
            prompt_note=False,
            note="Lower Target",
        )
        assert bm_id is not None
        QApplication.processEvents()

        bar = win.reader_view.text_edit.verticalScrollBar()
        bar.setValue(0)
        assert bar.value() == 0

        cards = win.reader_view.bm_list_host.findChildren(
            rv_mod._ClickableBookmarkCard, "ReaderBookmarkCard"
        )
        assert len(cards) == 1
        card = cards[0]

        # Clicking the lower card area (excerpt / padding outside jump_btn) jumps to bookmark
        click_pt = QPoint(card.width() // 2, card.height() - 10)
        QTest.mouseClick(
            card,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            click_pt,
        )
        QApplication.processEvents()
        assert bar.value() > 0

        # Clicking Edit or Delete buttons triggers edit/delete WITHOUT triggering jump_to_bookmark
        jump_calls = 0
        orig_jump = win.reader_view.jump_to_bookmark

        def _spy_jump(bm_data):
            nonlocal jump_calls
            jump_calls += 1
            return orig_jump(bm_data)

        monkeypatch.setattr(win.reader_view, "jump_to_bookmark", _spy_jump)
        monkeypatch.setattr(
            rv_mod,
            "prompt_text_dialog",
            lambda *args, **kwargs: ("Renamed Card Note", True),
        )
        edit_btn = card.findChild(QPushButton, "ReaderBookmarkEdit")
        assert edit_btn is not None
        QTest.mouseClick(edit_btn, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert jump_calls == 0
        assert store.list_bookmarks(book_id)[0]["note"] == "Renamed Card Note"

        cards_after_edit = win.reader_view.bm_list_host.findChildren(
            rv_mod._ClickableBookmarkCard, "ReaderBookmarkCard"
        )
        del_btn = cards_after_edit[0].findChild(QPushButton, "ReaderBookmarkDel")
        assert del_btn is not None
        QTest.mouseClick(del_btn, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert jump_calls == 0
        assert store.list_bookmarks(book_id) == []
    finally:
        win.player.clear_book()
        win.close()


def test_source_archiving_and_translated_pdf_epub_and_original_exports(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _get_app()
    store = BookStorage(tmp_path / "lib")

    # Create a real dummy original .epub file outside the library and archive it via BookStorage
    orig_src = tmp_path / "original_upload.epub"
    raw_bytes = b"PK\x03\x04TEST_RAW_ORIGINAL_EPUB_CONTENT"
    orig_src.write_bytes(raw_bytes)

    book_id = store.create_book(
        "Exportable Tale",
        "A. Author",
        10,
        [
            ChapterInput(
                "Chapter 1", "English paragraph one.\n\nEnglish paragraph two.", 6
            ),
            ChapterInput("Chapter 2", "Second English chapter.", 3),
        ],
        language="en_us",
        source_type="epub_tts",
        source_format="epub",
    )
    Image.new("RGB", (120, 180), (20, 120, 80)).save(
        store.cover_path(book_id), format="JPEG"
    )
    archived = store.save_source_file(book_id, orig_src)
    assert archived.is_file()
    assert store.get_source_file(book_id) == archived

    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    es_chs = store.get_translation_chapters(es_id, include_text=False)
    store.save_chapter_translation_text(
        es_id,
        int(es_chs[0]["id"]),
        "Capítulo 1",
        "Primer párrafo en español.\n\nSegundo párrafo traducido.",
        8,
    )
    store.save_chapter_translation_text(
        es_id,
        int(es_chs[1]["id"]),
        "Capítulo 2",
        "Contenido del segundo capítulo.",
        4,
    )
    store.set_translation_text_status(es_id, "ready")

    # 1. Translated EPUB export: valid OCF mimetype + round-trips cleanly via extract_epub_isolated
    out_epub = tmp_path / "exports" / "tale_es.epub"
    store.export_book_document(book_id, out_epub, "epub", translation_id=es_id)
    assert out_epub.is_file()
    with zipfile.ZipFile(out_epub, "r") as zf:
        infos = zf.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
    parsed = extract_epub_isolated(out_epub)
    assert parsed.title == "Exportable Tale"
    assert len(parsed.chapters) == 2
    assert "Primer párrafo en español." in parsed.chapters[0].text
    assert "Contenido del segundo capítulo." in parsed.chapters[1].text

    # 2. Translated PDF export: valid PDF readable via pypdf
    out_pdf = tmp_path / "exports" / "tale_es.pdf"
    store.export_book_document(book_id, out_pdf, "pdf", translation_id=es_id)
    assert out_pdf.is_file()
    reader = PdfReader(str(out_pdf))
    assert len(reader.pages) >= 2
    pdf_text = " ".join((p.extract_text() or "") for p in reader.pages)
    normalized_pdf_text = " ".join(pdf_text.split())
    if QApplication.platformName() != "offscreen":
        assert "Exportable Tale" in normalized_pdf_text
        assert "Primer" in normalized_pdf_text

    # 3. Original file export preserves archived bytes; legacy fallback synthesizes cleanly when absent
    out_orig = tmp_path / "exports" / "exported_original.epub"
    store.export_original_file(book_id, out_orig)
    assert out_orig.read_bytes() == raw_bytes

    legacy_id = store.create_book(
        "Legacy Imported PDF",
        "Old Author",
        2,
        [ChapterInput("Part 1", "Legacy original text content.", 4)],
        source_type="pdf_tts",
        source_format="pdf",
    )
    assert store.get_source_file(legacy_id) is None
    out_legacy = tmp_path / "exports" / "legacy.pdf"
    store.export_original_file(legacy_id, out_legacy)
    assert out_legacy.is_file()
    if QApplication.platformName() != "offscreen":
        assert "Legacy original text content." in (
            PdfReader(str(out_legacy)).pages[0].extract_text() or ""
        )

    # 4. Reading Mode Options layout, fullscreen icon, 12-40 font bounds, and context-sensitive Export controls
    win = MainWindow(store, verify_models_on_start=False)
    win.resize(1000, 640)
    win.show()
    try:
        win._open_book_page(book_id)
        win.book_page.read_btn.click()
        QApplication.processEvents()

        rv = win.reader_view
        # Full screen is an icon-only button on the top bar outside Options
        assert rv.fullscreen_btn.parent() is rv.top_bar_widget
        assert rv.fullscreen_btn.text() == ""
        assert not rv.fullscreen_btn.icon().isNull()

        # Open Options and verify 3-section ordering: Layout (+ Audio/Show player) -> Language -> Export
        rv.panel_btn.click()
        QApplication.processEvents()
        assert rv.view_mode_combo.y() < rv.audio_status_lbl.y()
        assert rv.audio_status_lbl.y() < rv.variant_combo.y()
        assert rv.variant_combo.y() < rv.translate_btn.y()
        assert rv.translate_btn.y() < rv.export_original_btn.y()

        # Text size supports 12 px minimum and 40 px maximum
        while rv._font_size > 12:
            rv.font_minus_btn.click()
        assert rv._font_size == 12
        assert not rv.font_minus_btn.isEnabled()
        while rv._font_size < 40:
            rv.font_plus_btn.click()
        assert rv._font_size == 40
        assert not rv.font_plus_btn.isEnabled()

        # On Original: ONLY Export original visible + helper note; PDF & EPUB hidden
        assert rv._translation_id is None
        assert not rv.export_original_btn.isHidden()
        assert rv.export_original_btn.isEnabled()
        assert ".epub" in rv.export_original_btn.text()
        assert rv.export_pdf_btn.isHidden()
        assert rv.export_epub_btn.isHidden()
        assert "pdf or epub" in rv.export_trans_lbl.text().lower()

        # Switch Language in Options to Spanish -> Original hides; PDF on top & EPUB below
        es_idx = rv.variant_combo.findData(es_id)
        assert es_idx >= 0
        rv.variant_combo.setCurrentIndex(es_idx)
        QApplication.processEvents()
        assert rv.export_original_btn.isHidden()
        assert not rv.export_pdf_btn.isHidden()
        assert not rv.export_epub_btn.isHidden()
        assert rv.export_pdf_btn.isEnabled()
        assert rv.export_epub_btn.isEnabled()
        assert rv.export_pdf_btn.y() < rv.export_epub_btn.y()
        assert "Spanish" in rv.export_trans_lbl.text()

        ui_pdf = tmp_path / "ui_out.pdf"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *args, **kwargs: (str(ui_pdf), "PDF Document (*.pdf)"),
        )
        win.reader_view.export_pdf_btn.click()
        import time

        deadline = time.monotonic() + 10.0
        while win._doc_export_thread is not None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        QApplication.processEvents()
        assert ui_pdf.is_file()
        assert 'Exported "ui_out.pdf"' in win.toast.text()
    finally:
        win.player.clear_book()
        win.close()


def test_pdf_export_runs_on_main_gui_thread(tmp_path: Path, monkeypatch) -> None:
    """Verify QTextDocument/QPdfWriter never executes on a background QThread."""
    import time

    from PySide6.QtCore import QThread

    from app.core import doc_export
    from app.ui import main_window as mw_mod

    app = _get_app()
    main_thread = app.thread()

    # 1. Direct guard: worker QThread invocation must fail loudly instead of crashing Qt
    errors: list[Exception] = []

    class _BadPdfThread(QThread):
        def run(self) -> None:
            try:
                doc_export.export_book_to_pdf(
                    tmp_path / "bad.pdf",
                    title="Bad",
                    author="Tester",
                    chapters=[("Ch 1", "Off-thread content.")],
                )
            except Exception as exc:
                errors.append(exc)

    bad = _BadPdfThread()
    bad.start()
    assert bad.wait(5000)
    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert "main qt gui thread" in str(errors[0]).lower()
    assert not (tmp_path / "bad.pdf").exists()

    # 2. Both trans_pdf and legacy original PDF fallback render on the main GUI thread
    store = BookStorage(tmp_path / "lib")
    book_id = store.create_book(
        "Legacy GUI Thread PDF",
        "Tester",
        4,
        [ChapterInput("Chapter 1", "Original text exported safely.", 4)],
        language="en_us",
        source_type="pdf_tts",
        source_format="pdf",
    )
    es_id = store.create_or_get_translation(book_id, "en_us", "es")
    es_chs = store.get_translation_chapters(es_id, include_text=False)
    store.save_chapter_translation_text(
        es_id, int(es_chs[0]["id"]), "Capítulo 1", "Texto traducido seguro.", 3
    )
    store.set_translation_text_status(es_id, "ready")

    observed_threads: list[QThread] = []
    real_export_pdf = mw_mod.export_book_to_pdf

    def _spy_export_pdf(*args, **kwargs):
        observed_threads.append(QThread.currentThread())
        return real_export_pdf(*args, **kwargs)

    monkeypatch.setattr(mw_mod, "export_book_to_pdf", _spy_export_pdf)

    win = MainWindow(store, verify_models_on_start=False)
    win.show()
    try:
        for label, kind, tid in (
            ("trans_ui.pdf", "trans_pdf", es_id),
            ("legacy_ui.pdf", "original", None),
        ):
            dest = tmp_path / label
            monkeypatch.setattr(
                QFileDialog,
                "getSaveFileName",
                lambda *args, _d=str(dest), **kwargs: (_d, "PDF Document (*.pdf)"),
            )
            win._export_reader_document(book_id, kind, tid)
            deadline = time.monotonic() + 10.0
            while win._doc_export_thread is not None and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.02)
            QApplication.processEvents()
            assert dest.is_file()
            assert f'Exported "{label}"' in win.toast.text()
            assert PdfReader(str(dest)).pages

        assert observed_threads == [main_thread, main_thread]
    finally:
        win.player.clear_book()
        win.close()
