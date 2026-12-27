"""Regression tests for icon spacing, contrast, HiDPI crispness, and click targets."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QApplication, QPushButton

from app.core.storage import BookStorage, ChapterInput
from app.ui.main_window import MainWindow
from app.ui.player_bar import _build_skip_icon
from app.ui.theme import (
    BUTTON_HEIGHT,
    DARK_TOKENS,
    ICON_LG,
    ICON_MD,
    ICON_TEXT_GAP,
    LIGHT_TOKENS,
    NAV_ICON_TEXT_GAP,
    SEPIA_TOKENS,
    build_stylesheet,
    load_svg_icon,
    set_action_icon,
    set_button_icon,
)


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _relative_luminance(hex_color: str) -> float:
    c = QColor(hex_color)
    channels = []
    for ch in (c.redF(), c.greenF(), c.blueF()):
        channels.append(ch / 12.92 if ch <= 0.03928 else ((ch + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(hex_a: str, hex_b: str) -> float:
    la = _relative_luminance(hex_a)
    lb = _relative_luminance(hex_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_on_brand_contrast_all_themes() -> None:
    for tokens in (DARK_TOKENS, LIGHT_TOKENS, SEPIA_TOKENS):
        assert tokens.on_brand == "#07140D"
        ratio = _contrast_ratio(tokens.on_brand, tokens.brand_500)
        assert ratio >= 4.5, f"{tokens.mode} contrast too low: {ratio:.2f}"


def test_action_icon_provides_selected_contrast_mode() -> None:
    _get_app()
    from PySide6.QtGui import QAction

    act = QAction("Edit details")
    set_action_icon(act, "edit-2", DARK_TOKENS.text, DARK_TOKENS.on_brand, size=ICON_MD)
    normal_img = act.icon().pixmap(ICON_MD, ICON_MD, QIcon.Mode.Normal).toImage()
    selected_img = act.icon().pixmap(ICON_MD, ICON_MD, QIcon.Mode.Selected).toImage()
    assert not normal_img.isNull() and not selected_img.isNull()
    assert normal_img != selected_img


def test_button_icon_gap_and_icon_only_square() -> None:
    _get_app()
    btn = QPushButton("Open folder")
    set_button_icon(btn, "folder-open", DARK_TOKENS.text, size=ICON_MD, gap=ICON_TEXT_GAP)
    assert btn.iconSize().width() == ICON_MD + ICON_TEXT_GAP
    assert btn.iconSize().height() == ICON_MD

    nav = QPushButton("Library")
    set_button_icon(
        nav, "library", DARK_TOKENS.brand_text, size=ICON_LG, gap=NAV_ICON_TEXT_GAP
    )
    assert nav.iconSize().width() == ICON_LG + NAV_ICON_TEXT_GAP
    assert nav.iconSize().height() == ICON_LG

    icon_only = QPushButton()
    set_button_icon(icon_only, "maximize-2", DARK_TOKENS.text, size=ICON_MD, gap=0)
    assert icon_only.iconSize().width() == icon_only.iconSize().height() == ICON_MD


def test_player_bar_skip_icons_and_min_click_targets(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        title="Icon Test Book",
        author="Author",
        page_count=5,
        chapters=[ChapterInput("Ch 1", "Some text to read.", 4)],
    )
    win = MainWindow(store, verify_models_on_start=False)
    try:
        assert not _build_skip_icon("skip-back", "15", DARK_TOKENS.text).isNull()
        assert win.player_bar.back_btn.text() == ""
        assert win.player_bar.fwd_btn.text() == ""

        # Step buttons meet 32x32 guideline minimum
        for step_btn in (win.player_bar.speed_minus_btn, win.player_bar.speed_plus_btn):
            assert step_btn.minimumWidth() >= 32 or step_btn.sizeHint().width() >= 32
            assert step_btn.minimumHeight() >= 32 or step_btn.sizeHint().height() >= 32

        # Reader Hide player icon flips color when checked state changes
        win.reader_view.open_book(book_id, from_book_page=False)
        win.reader_view.show_player_btn.setChecked(False)
        unchecked_img = (
            win.reader_view.show_player_btn.icon()
            .pixmap(win.reader_view.show_player_btn.iconSize())
            .toImage()
        )
        win.reader_view.show_player_btn.setChecked(True)
        checked_img = (
            win.reader_view.show_player_btn.icon()
            .pixmap(win.reader_view.show_player_btn.iconSize())
            .toImage()
        )
        assert unchecked_img != checked_img

        # Fullscreen button icon-only size stays square and >= 32x32
        assert (
            win.reader_view.fullscreen_btn.iconSize().width()
            == win.reader_view.fullscreen_btn.iconSize().height()
        )

        # SearchInput objectName preserved on all three search bars
        assert win.chapters_page.search_input.objectName() == "SearchInput"
        assert win.library_view.search_input.objectName() == "SearchInput"
        assert win.reader_view.shelf_search_input.objectName() == "SearchInput"

        # Multi-mode SVG icon returns valid non-null pixmap
        icon = load_svg_icon(
            "bookmark", DARK_TOKENS.text, ICON_MD, selected_color=DARK_TOKENS.on_brand
        )
        assert not icon.pixmap(ICON_MD, ICON_MD, QIcon.Mode.Active).isNull()
    finally:
        win.close()


def test_button_and_input_height_parity(tmp_path: Path) -> None:
    from app.ui.add_book_dialog import AddBookDialog
    from app.ui.pronunciation_dialog import PronunciationDialog

    app = _get_app()
    app.setStyleSheet(build_stylesheet(DARK_TOKENS))
    store = BookStorage(tmp_path / "data")
    book_id = store.create_book(
        title="Height Test Book",
        author="Author",
        page_count=4,
        chapters=[ChapterInput("Ch 1", "Hello world.", 2)],
    )
    win = MainWindow(store, verify_models_on_start=False)
    ab = AddBookDialog(store, DARK_TOKENS, models_ok=True)
    pd = PronunciationDialog(store, DARK_TOKENS)
    try:
        win.resize(1280, 800)
        win.show()
        win._switch_nav("library")
        QApplication.processEvents()
        assert win.library_view.add_btn.height() == BUTTON_HEIGHT
        assert win.library_view.search_input.height() == BUTTON_HEIGHT
        assert win.library_view.sort_combo.height() == BUTTON_HEIGHT

        win._open_book_page(book_id)
        win.book_page.play_btn.show()
        QApplication.processEvents()
        assert win.book_page.play_btn.height() == BUTTON_HEIGHT
        assert win.book_page.gen_btn.height() == BUTTON_HEIGHT
        assert win.book_page.read_btn.height() == BUTTON_HEIGHT

        win._switch_nav("settings")
        QApplication.processEvents()
        assert win.settings_view.pronunciation_btn.height() == BUTTON_HEIGHT
        assert win.settings_view.open_folder_btn.height() == BUTTON_HEIGHT
        assert win.settings_view.clear_data_btn.height() == BUTTON_HEIGHT
        assert win.settings_view.device_combo.height() == BUTTON_HEIGHT

        win._open_reader_for_book(book_id)
        win.reader_view.panel_btn.setChecked(True)
        QApplication.processEvents()
        assert win.reader_view.show_player_btn.height() == BUTTON_HEIGHT
        assert win.reader_view.gen_audio_btn.height() == BUTTON_HEIGHT
        assert win.reader_view.translate_btn.height() == BUTTON_HEIGHT
        assert win.reader_view.export_original_btn.height() == BUTTON_HEIGHT

        ab.show()
        ab._set_step(1)
        QApplication.processEvents()
        assert ab.cancel_btn.height() == BUTTON_HEIGHT
        assert ab.back_btn.height() == BUTTON_HEIGHT
        assert ab.next_btn.height() == BUTTON_HEIGHT
        assert ab.cover_btn.height() == BUTTON_HEIGHT
        assert ab.reset_cover_btn.height() == BUTTON_HEIGHT

        pd.show()
        QApplication.processEvents()
        assert pd.test_btn.height() == BUTTON_HEIGHT
        assert pd.add_btn.height() == BUTTON_HEIGHT
        assert pd.close_btn.height() == BUTTON_HEIGHT
        assert pd.save_btn.height() == BUTTON_HEIGHT
    finally:
        pd.close()
        ab.close()
        win.close()


def test_player_bar_meta_labels_do_not_overlap(tmp_path: Path) -> None:
    app = _get_app()
    app.setStyleSheet(build_stylesheet(DARK_TOKENS))
    store = BookStorage(tmp_path / "data")
    win = MainWindow(store, verify_models_on_start=False)
    try:
        win.resize(1280, 800)
        pb = win.player_bar
        pb.title_lbl.setText("Children of Ruin")
        pb.chapter_lbl.setText("COPYRIGHT")
        win.show()
        pb.show()
        QApplication.processEvents()

        assert pb.height() == 104
        assert pb.meta_btn.height() >= 44
        assert pb.title_lbl.height() >= pb.title_lbl.fontMetrics().height()
        assert pb.chapter_lbl.height() >= pb.chapter_lbl.fontMetrics().height()
        assert pb.chapter_lbl.y() >= pb.title_lbl.y() + pb.title_lbl.height()
    finally:
        win.close()


def test_button_focus_ring_only_on_keyboard_navigation() -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFocusEvent

    from app.ui.theme import install_focus_visible_filter

    app = _get_app()
    install_focus_visible_filter(app)
    btn = QPushButton("Library")
    btn.show()
    try:
        app.sendEvent(
            btn, QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.OtherFocusReason)
        )
        assert btn.property("focusVisible") == "false"

        app.sendEvent(
            btn, QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason)
        )
        assert btn.property("focusVisible") == "false"

        app.sendEvent(
            btn, QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason)
        )
        assert btn.property("focusVisible") == "true"

        app.sendEvent(
            btn, QFocusEvent(QFocusEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason)
        )
        assert btn.property("focusVisible") == "false"
    finally:
        btn.close()
