"""Reusable Voice Cast panel and modal wrapper for character voice and style overrides."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.core.casting import (
    CastMember,
    default_style_for_voice,
    default_voice_for_gender,
    extract_character_preview_lines,
    voice_gender,
)
from app.core.languages import DEFAULT_LANGUAGE, get_language_option, normalize_language
from app.core.storage import BookStorage, extract_preview_excerpt, normalize_engine_id
from app.core.tts_engine import ENGINE_ZONOS3, list_voices_for_engine
from app.core.zonos3_engine import ACCENT_OPTIONS, EMOTION_PRESETS
from app.ui import strings
from app.ui.theme import (
    ICON_MD,
    ICON_SM,
    ICON_TEXT_GAP,
    ThemeTokens,
    attach_slider_reset,
    dialog_editor_stylesheet,
    set_button_icon,
    ui_font,
)
from app.ui.voice_preview import PreviewThread, _preview_snippet, is_media_player_busy


class VoiceCastPanel(QWidget):
    """Reusable inline panel for previewing and customizing character voices & styles."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QWidget | None = None,
        *,
        storage: BookStorage | None = None,
        heading_text: str = strings.STEP5_CAST_HEADING,
        show_heading: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("WizardPage")
        self.tokens = tokens
        self._storage = storage
        self._cast: list[CastMember] = []
        self._narrator_voice = "zonos_savannah"
        self._speed = 1.0
        self._engine = ENGINE_ZONOS3
        self._device_mode = "auto"
        self._language = DEFAULT_LANGUAGE
        self._cleaned_up = False
        self._fallback_preview_text = ""
        self._row_samples: dict[str, str] = {}
        self.use_single_narrator = False

        self._preview_thread = PreviewThread(self)
        self._pending_paths: list[str] = []
        self._active_req_id = 0
        self._active_preview_row: int | None = None
        self._last_styled_preview_row: int | None = None
        self._synthesis_done = False

        self._player = QMediaPlayer(self)
        self._audio_out = QAudioOutput(self)
        self._audio_out.setVolume(0.9)
        self._player.setAudioOutput(self._audio_out)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_player_error)
        self._preview_thread.chunk_ready.connect(self._on_chunk_ready)
        self._preview_thread.finished_all.connect(self._on_synthesis_finished)
        self._preview_thread.failed.connect(self._on_preview_failed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(10)

        hdr_col = QVBoxLayout()
        hdr_col.setContentsMargins(0, 0, 0, 0)
        hdr_col.setSpacing(4)
        self.title_lbl = QLabel(heading_text, self)
        self.title_lbl.setObjectName("SectionTitle")
        self.title_lbl.setVisible(show_heading)
        hdr_col.addWidget(self.title_lbl)

        self.note_lbl = QLabel(
            "Preview or change the voice matched to each character.",
            self,
        )
        self.note_lbl.setObjectName("Caption")
        self.note_lbl.setWordWrap(True)
        hdr_col.addWidget(self.note_lbl)
        root.addLayout(hdr_col)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("WizardScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.viewport().setAutoFillBackground(False)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._host = QWidget(self._scroll)
        self._host.setObjectName("WizardPage")
        self._cards_layout = QVBoxLayout(self._host)
        self._cards_layout.setContentsMargins(0, 2, 8, 8)
        self._cards_layout.setSpacing(10)
        self._cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._scroll.setWidget(self._host)
        root.addWidget(self._scroll, 1)

        self.status_lbl = QLabel("", self)
        self.status_lbl.setObjectName("Caption")
        root.addWidget(self.status_lbl)

        self._cards: list[QFrame] = []
        self._combos: list[QComboBox] = []
        self._accent_combos: list[QComboBox] = []
        self._emotion_combos: list[QComboBox] = []
        self._pitch_sliders: list[QSlider] = []
        self._pitch_labels: list[QLabel] = []
        self._preview_buttons: list[QPushButton] = []
        self._user_edited_style: list[bool] = []

    def set_cast(
        self,
        cast: Sequence[CastMember],
        narrator_voice: str,
        speed: float,
        *,
        engine: str | None = None,
        device_mode: str = "auto",
        language: str = DEFAULT_LANGUAGE,
        chapter_texts: Sequence[str] | None = None,
        preview_text: str | None = None,
        preserve_styles: bool = False,
    ) -> None:
        """Populate or refresh character voice cards with the latest cast and narrator."""
        self.stop_preview()
        self.use_single_narrator = False
        self._cast = list(cast)
        self._narrator_voice = narrator_voice
        self._speed = speed
        self._engine = normalize_engine_id(engine, narrator_voice)
        self._device_mode = device_mode
        self._language = normalize_language(language)
        self._fallback_preview_text = (
            preview_text or ""
        ).strip() or extract_preview_excerpt(chapter_texts or ())
        self._row_samples = extract_character_preview_lines(
            chapter_texts or (),
            [m.character_name for m in self._cast],
        )

        # Clear existing card widgets cleanly
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._cards.clear()
        self._combos.clear()
        self._accent_combos.clear()
        self._emotion_combos.clear()
        self._pitch_sliders.clear()
        self._pitch_labels.clear()
        self._preview_buttons.clear()
        self._user_edited_style.clear()
        self._last_styled_preview_row = None

        voices = list_voices_for_engine(self._engine)
        is_zonos = self._engine == ENGINE_ZONOS3
        narrator_label = next(
            (v.label for v in voices if v.voice_id == self._narrator_voice),
            "",
        )
        if narrator_label:
            short_narrator = narrator_label.split(" (", 1)[0]
            self.note_lbl.setText(
                f"Narration uses {short_narrator}. Preview or change the voice matched to each character."
            )
        else:
            self.note_lbl.setText("Preview or change the voice matched to each character.")

        tokens = self.tokens
        supports_en = get_language_option(self._language).supports_english_accents

        for row, member in enumerate(self._cast):
            card = QFrame(self._host)
            card.setObjectName("Card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 14)
            cl.setSpacing(10)

            top = QHBoxLayout()
            top.setSpacing(10)

            name_lbl = QLabel(member.character_name, card)
            name_lbl.setFont(ui_font(15, semibold=True))
            top.addWidget(name_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            line_word = "line" if member.line_count == 1 else "lines"
            lines_lbl = QLabel(f"{member.line_count} {line_word}", card)
            lines_lbl.setObjectName("LanguagePillBadge")
            top.addWidget(lines_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            top.addStretch(1)

            prev_btn = QPushButton(strings.BTN_PREVIEW, card)
            prev_btn.setObjectName("DialogSecondaryButton")
            prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            prev_btn.setMinimumWidth(96)
            set_button_icon(prev_btn, "play", tokens.text, size=ICON_SM, gap=ICON_TEXT_GAP)
            row_sample = (
                self._row_samples.get(member.character_name) or self._fallback_preview_text
            )
            prev_btn.setToolTip(f'Hear sample: "{_preview_snippet(row_sample)}"')
            prev_btn.setAccessibleName(f"Preview {member.character_name}")
            prev_btn.clicked.connect(lambda _=False, r=row: self._preview_row(r))
            top.addWidget(prev_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self._preview_buttons.append(prev_btn)
            cl.addLayout(top)

            card_div = QFrame(card)
            card_div.setObjectName("SettingDivider")
            card_div.setFixedHeight(1)
            cl.addWidget(card_div)

            controls_grid = QGridLayout()
            controls_grid.setContentsMargins(0, 0, 0, 0)
            controls_grid.setHorizontalSpacing(18)
            controls_grid.setVerticalSpacing(10)
            controls_grid.setColumnStretch(0, 1)
            controls_grid.setColumnStretch(1, 1)

            voice_col = QVBoxLayout()
            voice_col.setContentsMargins(0, 0, 0, 0)
            voice_col.setSpacing(4)
            voice_lbl = QLabel("Voice", card)
            voice_lbl.setObjectName("Caption")
            voice_col.addWidget(voice_lbl)

            voice_combo = QComboBox(card)
            voice_combo.setAccessibleName(f"Voice for {member.character_name}")
            for v in voices:
                voice_combo.addItem(v.label, v.voice_id)

            chosen_gender = (
                member.gender if member.gender in ("Female", "Male") else "Unknown"
            )
            chosen_voice = member.voice
            if (
                not preserve_styles
                and chosen_gender in ("Female", "Male")
                and voice_gender(chosen_voice) != chosen_gender
            ):
                chosen_voice = default_voice_for_gender(
                    chosen_gender,
                    self._narrator_voice,
                    engine=self._engine,
                    name=member.character_name,
                )
            v_idx = voice_combo.findData(chosen_voice)
            if v_idx >= 0:
                voice_combo.setCurrentIndex(v_idx)
            else:
                chosen_voice = str(voice_combo.currentData() or self._narrator_voice)
            voice_col.addWidget(voice_combo)
            self._combos.append(voice_combo)
            controls_grid.addLayout(voice_col, 0, 0)

            resolved_gender = voice_gender(chosen_voice)
            def_acc, def_emo, def_pitch = default_style_for_voice(
                chosen_voice,
                gender=resolved_gender if resolved_gender != "Unknown" else chosen_gender,
            )
            if preserve_styles:
                init_acc = member.accent
                init_emo = member.emotion
                init_pitch = member.pitch
            else:
                init_acc = member.accent if member.accent != "auto" else def_acc
                init_emo = member.emotion if member.emotion != "neutral" else def_emo
                init_pitch = member.pitch if abs(member.pitch) > 0.01 else def_pitch

            accent_wrap = QWidget(card)
            accent_wrap.setObjectName("TransparentPanel")
            accent_col = QVBoxLayout(accent_wrap)
            accent_col.setContentsMargins(0, 0, 0, 0)
            accent_col.setSpacing(4)
            acc_lbl = QLabel(strings.SETTINGS_ACCENT_LABEL, accent_wrap)
            acc_lbl.setObjectName("Caption")
            accent_combo = QComboBox(accent_wrap)
            accent_combo.setAccessibleName(f"Accent for {member.character_name}")
            for acc in ACCENT_OPTIONS:
                accent_combo.addItem(acc.label, acc.accent_id)
            a_idx = accent_combo.findData(init_acc)
            if a_idx >= 0:
                accent_combo.setCurrentIndex(a_idx)
            accent_combo.setEnabled(supports_en)
            if not supports_en:
                accent_combo.setToolTip(
                    "English accents apply only when US or UK English is selected"
                )
            self._accent_combos.append(accent_combo)
            accent_col.addWidget(acc_lbl)
            accent_col.addWidget(accent_combo)
            accent_wrap.setVisible(is_zonos)
            controls_grid.addWidget(accent_wrap, 0, 1)

            emo_wrap = QWidget(card)
            emo_wrap.setObjectName("TransparentPanel")
            emo_col = QVBoxLayout(emo_wrap)
            emo_col.setContentsMargins(0, 0, 0, 0)
            emo_col.setSpacing(4)
            emo_lbl = QLabel(strings.SETTINGS_EMOTION_LABEL, emo_wrap)
            emo_lbl.setObjectName("Caption")
            emotion_combo = QComboBox(emo_wrap)
            emotion_combo.setAccessibleName(f"Emotion for {member.character_name}")
            for emo in EMOTION_PRESETS:
                emotion_combo.addItem(emo.label, emo.emotion_id)
            e_idx = emotion_combo.findData(init_emo)
            if e_idx >= 0:
                emotion_combo.setCurrentIndex(e_idx)
            self._emotion_combos.append(emotion_combo)
            emo_col.addWidget(emo_lbl)
            emo_col.addWidget(emotion_combo)
            emo_wrap.setVisible(is_zonos)
            controls_grid.addWidget(emo_wrap, 1, 0, Qt.AlignmentFlag.AlignTop)

            pitch_wrap = QWidget(card)
            pitch_wrap.setObjectName("TransparentPanel")
            pitch_col = QVBoxLayout(pitch_wrap)
            pitch_col.setContentsMargins(0, 0, 0, 0)
            pitch_col.setSpacing(4)
            pitch_hdr = QHBoxLayout()
            pitch_hdr.setContentsMargins(0, 0, 0, 0)
            pitch_title = QLabel(strings.SETTINGS_PITCH_LABEL, pitch_wrap)
            pitch_title.setObjectName("Caption")
            pitch_hdr.addWidget(pitch_title)
            pitch_hdr.addStretch(1)
            pitch_lbl = QLabel("", pitch_wrap)
            pitch_lbl.setObjectName("Caption")
            pitch_lbl.setFixedWidth(38)
            pitch_lbl.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            pitch_hdr.addWidget(pitch_lbl)
            pitch_col.addLayout(pitch_hdr)

            lbl_h = max(
                emo_lbl.sizeHint().height(),
                pitch_title.sizeHint().height(),
                pitch_lbl.sizeHint().height(),
            )
            emo_lbl.setFixedHeight(lbl_h)
            pitch_title.setFixedHeight(lbl_h)
            pitch_lbl.setFixedHeight(lbl_h)

            emotion_combo.ensurePolished()
            ctrl_h = max(38, emotion_combo.sizeHint().height())
            pitch_slider = QSlider(Qt.Orientation.Horizontal, pitch_wrap)
            pitch_slider.setAccessibleName(f"Pitch for {member.character_name}")
            pitch_slider.setRange(-20, 20)
            pitch_slider.setSingleStep(2)
            pitch_slider.setValue(max(-20, min(20, int(round(init_pitch * 10)))))
            attach_slider_reset(
                pitch_slider,
                0,
                tooltip="Double-click handle to reset (+0.0)",
            )
            pitch_lbl.setText(f"{pitch_slider.value() / 10.0:+.1f}")
            self._pitch_sliders.append(pitch_slider)
            self._pitch_labels.append(pitch_lbl)
            pitch_slider_slot = QHBoxLayout()
            pitch_slider_slot.setContentsMargins(0, 0, 0, 0)
            pitch_slider_wrap = QWidget(pitch_wrap)
            pitch_slider_wrap.setObjectName("TransparentPanel")
            pitch_slider_wrap.setFixedHeight(ctrl_h)
            pitch_slot_l = QHBoxLayout(pitch_slider_wrap)
            pitch_slot_l.setContentsMargins(0, 0, 0, 0)
            pitch_slot_l.addWidget(pitch_slider, 1, Qt.AlignmentFlag.AlignVCenter)
            pitch_slider_slot.addWidget(pitch_slider_wrap, 1)
            pitch_col.addLayout(pitch_slider_slot)
            pitch_wrap.setVisible(is_zonos)
            controls_grid.addWidget(pitch_wrap, 1, 1, Qt.AlignmentFlag.AlignTop)

            cl.addLayout(controls_grid)

            self._user_edited_style.append(preserve_styles)

            voice_combo.currentIndexChanged.connect(
                lambda _i=0, r=row: self._on_voice_changed(r)
            )
            accent_combo.currentIndexChanged.connect(
                lambda _i=0, r=row: self._mark_style_edited(r)
            )
            emotion_combo.currentIndexChanged.connect(
                lambda _i=0, r=row: self._mark_style_edited(r)
            )
            pitch_slider.valueChanged.connect(
                lambda v, r=row, lbl=pitch_lbl: self._on_pitch_changed(r, v, lbl)
            )

            self._cards.append(card)
            self._cards_layout.addWidget(card)

    def _mark_style_edited(self, row: int) -> None:
        self._user_edited_style[row] = True

    def _on_pitch_changed(self, row: int, val: int, lbl: QLabel) -> None:
        lbl.setText(f"{val / 10.0:+.1f}")
        self._user_edited_style[row] = True

    def _on_voice_changed(self, row: int) -> None:
        if self._user_edited_style[row]:
            return
        voice = str(self._combos[row].currentData() or self._narrator_voice)
        gender = voice_gender(voice)
        if gender == "Unknown":
            gender = self._cast[row].gender
        acc, emo, pitch = default_style_for_voice(voice, gender=gender)
        self._apply_row_style(row, acc, emo, pitch)

    def _apply_row_style(self, row: int, accent: str, emotion: str, pitch: float) -> None:
        a_combo = self._accent_combos[row]
        e_combo = self._emotion_combos[row]
        p_slider = self._pitch_sliders[row]
        p_lbl = self._pitch_labels[row]
        for w in (a_combo, e_combo, p_slider):
            w.blockSignals(True)
        try:
            a_idx = a_combo.findData(accent)
            if a_idx >= 0:
                a_combo.setCurrentIndex(a_idx)
            e_idx = e_combo.findData(emotion)
            if e_idx >= 0:
                e_combo.setCurrentIndex(e_idx)
            p_slider.setValue(max(-20, min(20, int(round(pitch * 10)))))
            p_lbl.setText(f"{p_slider.value() / 10.0:+.1f}")
        finally:
            for w in (a_combo, e_combo, p_slider):
                w.blockSignals(False)

    def _row_style_values(self, row: int) -> tuple[str, str, str, str, float]:
        voice = str(self._combos[row].currentData() or self._narrator_voice)
        gender = voice_gender(voice)
        if gender == "Unknown":
            gender = self._cast[row].gender
        accent = str(self._accent_combos[row].currentData() or "auto")
        emotion = str(self._emotion_combos[row].currentData() or "neutral")
        pitch = round(self._pitch_sliders[row].value() / 10.0, 1)
        return (gender, voice, accent, emotion, pitch)

    def _set_row_button_playing(self, row: int | None) -> None:
        prev = self._last_styled_preview_row
        targets: set[int] = set()
        if prev is not None:
            targets.add(prev)
        if row is not None:
            targets.add(row)
        self._last_styled_preview_row = row
        for idx in targets:
            if 0 <= idx < len(self._preview_buttons):
                btn = self._preview_buttons[idx]
                active = row is not None and idx == row
                btn.setText("Stop" if active else strings.BTN_PREVIEW)
                set_button_icon(
                    btn,
                    "pause" if active else "play",
                    self.tokens.text,
                    size=ICON_SM,
                    gap=ICON_TEXT_GAP,
                )

    def stop_preview(self) -> None:
        """Stop any playing or pending character preview sample."""
        self._active_req_id += 1
        self._preview_thread.stop_preview()
        self._pending_paths.clear()
        self._player.stop()
        self._player.setSource(QUrl())
        self._active_preview_row = None
        self._synthesis_done = False
        self._set_row_button_playing(None)
        self.status_lbl.setText("")

    def _preview_row(self, row: int) -> None:
        if self._active_preview_row == row:
            self.stop_preview()
            return
        self.stop_preview()
        self._active_preview_row = row
        self._synthesis_done = False
        self._set_row_button_playing(row)

        _gender, voice, accent, emotion, pitch = self._row_style_values(row)
        char_name = self._cast[row].character_name
        sample_text = self._row_samples.get(char_name) or self._fallback_preview_text

        self.status_lbl.setText(f"Preparing {char_name}'s sample...")
        self._active_req_id = self._preview_thread.request_preview(
            sample_text,
            voice,
            self._speed,
            engine=self._engine,
            device_mode=self._device_mode,
            language=self._language,
            accent=accent,
            emotion=emotion,
            pitch=pitch,
        )

    def _on_chunk_ready(self, wav_path: str, req_id: int) -> None:
        if req_id != self._active_req_id or self._active_preview_row is None:
            return
        if is_media_player_busy(self._player):
            self._pending_paths.append(wav_path)
            return
        self.status_lbl.setText(
            f"Playing {self._cast[self._active_preview_row].character_name}'s sample..."
        )
        self._player.setSource(QUrl.fromLocalFile(wav_path))
        self._player.play()

    def _on_synthesis_finished(self) -> None:
        self._synthesis_done = True
        if (
            self._active_preview_row is not None
            and not self._pending_paths
            and not is_media_player_busy(self._player)
        ):
            self.stop_preview()

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._pending_paths and self._active_preview_row is not None:
                nxt = self._pending_paths.pop(0)
                self._player.setSource(QUrl.fromLocalFile(nxt))
                self._player.play()
            elif (
                self._active_preview_row is not None
                and not self._synthesis_done
                and self._preview_thread.isRunning()
            ):
                self.status_lbl.setText("Loading...")
            else:
                self.stop_preview()
        elif (
            status == QMediaPlayer.MediaStatus.InvalidMedia
            and self._active_preview_row is not None
        ):
            self._on_player_error(
                QMediaPlayer.Error.FormatError, "Could not play preview audio."
            )

    def _on_player_error(self, _error: QMediaPlayer.Error, msg: str) -> None:
        if self._active_preview_row is None:
            return
        self.stop_preview()
        self.status_lbl.setText(
            msg.strip() or "Audio output device could not play preview."
        )

    def _on_preview_failed(self, msg: str, req_id: int = 0) -> None:
        if req_id and req_id != self._active_req_id:
            return
        self.stop_preview()
        self.status_lbl.setText(msg)

    def resulting_cast(self) -> list[CastMember]:
        """Return updated cast with user dropdown and expressive style selections."""
        if self.use_single_narrator:
            return []
        updated: list[CastMember] = []
        for row, member in enumerate(self._cast):
            gender, voice, accent, emotion, pitch = self._row_style_values(row)
            updated.append(
                CastMember(
                    character_name=member.character_name,
                    gender=gender,
                    voice=voice,
                    line_count=member.line_count,
                    accent=accent,
                    emotion=emotion,
                    pitch=pitch,
                )
            )
        return updated

    def cleanup(self, *, park_engine: bool = False) -> None:
        """Stop playback and cleanly dispose the background preview thread."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self.stop_preview()
        self._preview_thread.cleanup(park_engine=park_engine)
        try:
            self._player.setAudioOutput(None)
            self._player.deleteLater()
            self._audio_out.deleteLater()
        except Exception:
            pass


class VoiceCastDialog(QDialog):
    """Modal wrapper around VoiceCastPanel for standalone cast editing and tests."""

    def __init__(
        self,
        tokens: ThemeTokens,
        cast: list[CastMember],
        narrator_voice: str,
        speed: float,
        parent: QWidget | None = None,
        *,
        engine: str | None = None,
        device_mode: str = "auto",
        language: str = DEFAULT_LANGUAGE,
        storage: BookStorage | None = None,
        chapter_texts: Sequence[str] | None = None,
        preview_text: str | None = None,
        confirm_label: str = strings.ACTION_GENERATE_AUDIO,
        preserve_styles: bool = False,
    ) -> None:
        super().__init__(parent)
        self.tokens = tokens
        self.setObjectName("VoiceCastDialog")
        self.setWindowTitle("Character Voices")
        self.setModal(True)
        self.resize(840, 580)
        self.setMinimumSize(700, 460)
        self.setStyleSheet(dialog_editor_stylesheet(tokens, "VoiceCastDialog"))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        self.panel = VoiceCastPanel(
            tokens,
            self,
            storage=storage,
            heading_text="Character Voices",
            show_heading=True,
        )
        self.panel.set_cast(
            cast,
            narrator_voice,
            speed,
            engine=engine,
            device_mode=device_mode,
            language=language,
            chapter_texts=chapter_texts,
            preview_text=preview_text,
            preserve_styles=preserve_styles,
        )
        root.addWidget(self.panel, 1)

        footer_div = QFrame(self)
        footer_div.setObjectName("SettingDivider")
        footer_div.setFixedHeight(1)
        root.addWidget(footer_div)

        footer = QHBoxLayout()
        footer.setSpacing(10)

        single_btn = QPushButton("Use single narrator", self)
        single_btn.setObjectName("DialogSecondaryButton")
        single_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            single_btn, "volume-2", self.tokens.text, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        single_btn.clicked.connect(self._choose_single_narrator)
        footer.addWidget(single_btn)

        footer.addStretch(1)

        ok_btn = QPushButton(confirm_label, self)
        ok_btn.setObjectName("PrimaryButton")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_button_icon(
            ok_btn, "check", self.tokens.on_brand, size=ICON_MD, gap=ICON_TEXT_GAP
        )
        ok_btn.clicked.connect(self.accept)
        footer.addWidget(ok_btn)
        root.addLayout(footer)

    @property
    def use_single_narrator(self) -> bool:
        return self.panel.use_single_narrator

    @use_single_narrator.setter
    def use_single_narrator(self, value: bool) -> None:
        self.panel.use_single_narrator = value

    @property
    def _cast(self) -> list[CastMember]:
        return self.panel._cast

    @property
    def _cards(self) -> list[QFrame]:
        return self.panel._cards

    @property
    def _combos(self) -> list[QComboBox]:
        return self.panel._combos

    @property
    def _accent_combos(self) -> list[QComboBox]:
        return self.panel._accent_combos

    @property
    def _emotion_combos(self) -> list[QComboBox]:
        return self.panel._emotion_combos

    @property
    def _pitch_sliders(self) -> list[QSlider]:
        return self.panel._pitch_sliders

    @property
    def _pitch_labels(self) -> list[QLabel]:
        return self.panel._pitch_labels

    @property
    def _preview_buttons(self) -> list[QPushButton]:
        return self.panel._preview_buttons

    @property
    def _row_samples(self) -> dict[str, str]:
        return self.panel._row_samples

    @property
    def _fallback_preview_text(self) -> str:
        return self.panel._fallback_preview_text

    @property
    def _preview_thread(self) -> PreviewThread:
        return self.panel._preview_thread

    @property
    def status_lbl(self) -> QLabel:
        return self.panel.status_lbl

    def _choose_single_narrator(self) -> None:
        self.panel.use_single_narrator = True
        self.accept()

    def resulting_cast(self) -> list[CastMember]:
        """Return updated cast with user dropdown and expressive style selections."""
        return self.panel.resulting_cast()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._cleanup(park_engine=False)
        super().closeEvent(event)

    def reject(self) -> None:
        self._cleanup(park_engine=False)
        super().reject()

    def accept(self) -> None:
        self._cleanup(park_engine=True)
        super().accept()

    def _cleanup(self, *, park_engine: bool = False) -> None:
        self.panel.cleanup(park_engine=park_engine)
