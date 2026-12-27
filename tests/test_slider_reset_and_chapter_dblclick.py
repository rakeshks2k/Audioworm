"""Tests for pill-only slider double-click reset and chapter row double-click playback."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.casting import CastMember
from app.core.player_controller import PlayerController
from app.core.storage import BookStorage, ChapterInput
from app.ui.book_page import BookPage
from app.ui.cast_view import VoiceCastDialog
from app.ui.chapter_row import ChapterCardRow
from app.ui.chapters_page import ChaptersOverlayPage
from app.ui.player_bar import PlayerBar
from app.ui.settings_view import SettingsView
from app.ui.theme import build_stylesheet, resolve_tokens, slider_handle_rect
from app.ui.voice_preview import VoiceSelectorWidget


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_slider_pill_only_double_click_resets_settings_and_persists(
    tmp_path: Path,
) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    qss = build_stylesheet(tokens)
    assert "QSlider::handle:horizontal:hover" not in qss
    app.setStyleSheet(qss)
    store = BookStorage(tmp_path)
    view = SettingsView(store, tokens)
    view.resize(960, 720)
    view.show()
    QApplication.processEvents()

    slider = view.gen_speed_slider
    slider.setValue(180)
    QApplication.processEvents()
    assert store.get_setting("default_gen_speed") == "1.80"

    # Double-clicking far from the handle (on groove/track) must NOT reset to default.
    handle = slider_handle_rect(slider)
    groove_x = 8 if handle.center().x() > slider.width() // 2 else slider.width() - 8
    groove_pos = handle.center()
    groove_pos.setX(groove_x)
    QTest.mouseDClick(slider, Qt.MouseButton.LeftButton, pos=groove_pos)
    QApplication.processEvents()
    assert slider.value() != 100
    assert store.get_setting("default_gen_speed") != "1.00"

    # Recompute handle rect after native groove click and double-click directly on the pill.
    handle = slider_handle_rect(slider)
    QTest.mouseDClick(slider, Qt.MouseButton.LeftButton, pos=handle.center())
    QApplication.processEvents()
    assert slider.value() == 100
    assert view.gen_speed_lbl.text() == "1.00x"
    assert store.get_setting("default_gen_speed") == "1.00"

    view.close()


def test_voice_selector_cast_and_player_slider_pill_reset(tmp_path: Path) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    qss = build_stylesheet(tokens)
    assert "QSlider::handle:horizontal:hover" not in qss
    app.setStyleSheet(qss)
    store = BookStorage(tmp_path)

    # VoiceSelectorWidget sliders
    vs = VoiceSelectorWidget(tokens, storage=store)
    vs.resize(680, 560)
    vs.show()
    vs.tune_toggle_btn.setChecked(True)
    QApplication.processEvents()

    # Enable accent & emotion sliders (disabled when set to default/neutral)
    vs.accent_combo.setCurrentIndex(1)
    vs.emotion_combo.setCurrentIndex(1)
    QApplication.processEvents()

    for slider, changed, expected in (
        (vs.speed_slider, 165, 100),
        (vs.accent_strength_slider, 140, 100),
        (vs.emotion_strength_slider, 130, 100),
        (vs.pitch_slider, 12, 0),
        (vs.expr_slider, 20, 0),
    ):
        slider.setValue(changed)
        QApplication.processEvents()
        QTest.mouseDClick(
            slider, Qt.MouseButton.LeftButton, pos=slider_handle_rect(slider).center()
        )
        QApplication.processEvents()
        assert slider.value() == expected, slider.accessibleName()

    # Disabled slider handle must NOT reset.
    vs.accent_strength_slider.setValue(140)
    vs.accent_strength_slider.setEnabled(False)
    QApplication.processEvents()
    QTest.mouseDClick(
        vs.accent_strength_slider,
        Qt.MouseButton.LeftButton,
        pos=slider_handle_rect(vs.accent_strength_slider).center(),
    )
    QApplication.processEvents()
    assert vs.accent_strength_slider.value() == 140
    vs.close()

    # CastView pitch slider
    member = CastMember(
        character_name="Helena",
        gender="Female",
        voice="zonos_savannah",
        line_count=5,
        pitch=1.1,
    )
    cast_dlg = VoiceCastDialog(
        tokens,
        [member],
        narrator_voice="zonos_savannah",
        speed=1.0,
        engine="zonos3",
        storage=store,
        preview_text="Hello there.",
    )
    cast_dlg.resize(760, 560)
    cast_dlg.show()
    QApplication.processEvents()
    p_slider = cast_dlg._pitch_sliders[0]
    assert p_slider.value() == 11
    QTest.mouseDClick(
        p_slider, Qt.MouseButton.LeftButton, pos=slider_handle_rect(p_slider).center()
    )
    QApplication.processEvents()
    assert p_slider.value() == 0
    cast_dlg.close()

    # PlayerBar vol_slider resets to 85, while SeekSlider is excluded.
    ctrl = PlayerController(store)
    bar = PlayerBar(store, ctrl, tokens)
    bar.resize(1100, 104)
    bar.show()
    QApplication.processEvents()
    bar.vol_slider.setValue(42)
    QApplication.processEvents()
    QTest.mouseDClick(
        bar.vol_slider,
        Qt.MouseButton.LeftButton,
        pos=slider_handle_rect(bar.vol_slider).center(),
    )
    QApplication.processEvents()
    assert bar.vol_slider.value() == 85
    assert store.get_setting("playback_volume") == "0.85"

    bar.seek_slider.setRange(0, 1000)
    bar.seek_slider.setValue(500)
    QApplication.processEvents()
    QTest.mouseDClick(
        bar.seek_slider,
        Qt.MouseButton.LeftButton,
        pos=slider_handle_rect(bar.seek_slider).center(),
    )
    QApplication.processEvents()
    assert 480 <= bar.seek_slider.value() <= 520
    bar.close()


def test_chapter_row_double_click_plays_on_book_page_and_overlay(
    tmp_path: Path,
) -> None:
    app = _app()
    tokens = resolve_tokens("dark")
    qss = build_stylesheet(tokens)
    assert "QSlider::handle:horizontal:hover" not in qss
    app.setStyleSheet(qss)
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Double Click Test",
        author="Author",
        page_count=10,
        chapters=[
            ChapterInput(title="Chapter One", text="One two three.", word_count=3),
            ChapterInput(title="Chapter Two", text="Four five six.", word_count=3),
        ],
        voice="zonos_savannah",
        speed=1.0,
    )
    ch0 = store.get_chapters(book_id, include_text=False)[0]
    audio_path = store.chapter_audio_path(book_id, 0, "mp3")
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"ID3")
    store.save_chapter_audio(book_id, int(ch0["id"]), audio_path, 5000, [])

    # BookPage: ready row double-click emits force-play; unready row does nothing.
    bp = BookPage(store, tokens)
    bp.resize(900, 700)
    bp.load_book(book_id)
    bp.show()
    QApplication.processEvents()

    force_played: list[tuple[str, int, object]] = []
    bp.chapter_force_play_requested.connect(
        lambda bid, ci, tid: force_played.append((bid, ci, tid))
    )
    row0 = bp.list_layout.itemAt(0).widget()
    row1 = bp.list_layout.itemAt(1).widget()
    assert isinstance(row0, ChapterCardRow) and isinstance(row1, ChapterCardRow)

    QTest.mouseDClick(row0, Qt.MouseButton.LeftButton, pos=row0.rect().center())
    QTest.mouseDClick(row1, Qt.MouseButton.LeftButton, pos=row1.rect().center())
    QApplication.processEvents()
    assert force_played == [(book_id, 0, None)]

    # ChaptersOverlayPage: double-click emits chapter_selected; single-click does not.
    ctrl = PlayerController(store)
    ctrl._book_id = book_id
    ctrl._chapters = store.get_chapters(book_id, include_text=False)
    ctrl._chapter_idx = 0
    ov = ChaptersOverlayPage(store, ctrl, tokens)
    ov.resize(900, 700)
    ov.refresh()
    ov.show()
    QApplication.processEvents()

    selected: list[int] = []
    toggled: list[bool] = []
    ov.chapter_selected.connect(selected.append)
    ov.toggle_play_requested.connect(lambda: toggled.append(True))

    ov0 = ov.list_layout.itemAt(0).widget()
    assert isinstance(ov0, ChapterCardRow)
    QTest.mouseClick(ov0, Qt.MouseButton.LeftButton, pos=ov0.rect().center())
    QApplication.processEvents()
    assert selected == [] and toggled == []

    QTest.mouseDClick(ov0, Qt.MouseButton.LeftButton, pos=ov0.rect().center())
    QApplication.processEvents()
    assert selected == [0]

    # Single-clicking the Play icon button still toggles immediately.
    QTest.mouseClick(ov0.play_btn, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert toggled == [True]

    bp.close()
    ov.close()
