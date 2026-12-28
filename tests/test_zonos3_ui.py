"""UI tests for ZONOS3-Mini controls, settings persistence, and Pronunciation dialog."""

from __future__ import annotations

import uuid
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.core.pronunciation import PronunciationRule
from app.core.storage import BookStorage, ChapterInput, ImportedAudioChapterInput
from app.core.tts_engine import ENGINE_ZONOS3
from app.ui.pronunciation_dialog import PronunciationDialog
from app.ui.settings_view import SettingsView
from app.ui.theme import resolve_tokens
from app.ui.voice_preview import VoicePickerDialog, VoiceSelectorWidget


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_settings_view_voice_device_and_speed_persistence(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")
    view = SettingsView(store, tokens)

    assert store.get_default_engine() == ENGINE_ZONOS3
    assert view.voice_combo.count() == 10
    assert view.device_combo.currentData() == "auto"

    # Hardware mode toggle
    c_idx = view.device_combo.findData("cpu")
    view.device_combo.setCurrentIndex(c_idx)
    assert store.get_device_mode() == "cpu"

    # Generation speed slider widened range (0.25x .. 3.00x)
    assert view.gen_speed_slider.minimum() == 25
    assert view.gen_speed_slider.maximum() == 300
    view.gen_speed_slider.setValue(25)
    assert store.get_setting("default_gen_speed") == "0.25"
    view.gen_speed_slider.setValue(300)
    assert store.get_setting("default_gen_speed") == "3.00"
    view.gen_speed_slider.setValue(145)
    assert store.get_setting("default_gen_speed") == "1.45"
    view.close()


def test_voice_selector_style_controls(tmp_path: Path) -> None:
    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("light")
    dlg = VoicePickerDialog(
        tokens,
        "Test Story",
        "Dr. Elena walked past Edinburgh.",
        default_voice="zonos_savannah",
        default_speed=1.1,
        default_engine=ENGINE_ZONOS3,
        default_accent="british",
        default_accent_strength=1.4,
        default_emotion="warm",
        default_emotion_strength=1.2,
        default_pitch=-0.5,
        default_expressiveness=1.5,
        storage=store,
    )
    sel: VoiceSelectorWidget = dlg.selector
    assert not sel.style_panel.isHidden()
    assert sel.selected_engine() == ENGINE_ZONOS3
    assert sel.selected_accent() == "british"
    assert sel.selected_accent_strength() == 1.4
    assert sel.selected_emotion() == "warm"
    assert sel.selected_emotion_strength() == 1.2
    assert sel.selected_pitch() == -0.5
    assert sel.selected_expressiveness() == 1.5
    assert sel.selected_speed() == 1.1
    assert sel.speed_slider.minimum() == 25
    assert sel.speed_slider.maximum() == 300
    sel.speed_slider.setValue(25)
    assert sel.selected_speed() == 0.25
    sel.speed_slider.setValue(300)
    assert sel.selected_speed() == 3.0

    dlg.reject()


def test_pronunciation_dialog_crud_edit_books_columns_and_staging(
    tmp_path: Path,
) -> None:
    from PySide6.QtWidgets import QHeaderView

    from app.ui.theme import build_stylesheet

    _get_app()
    store = BookStorage(tmp_path)
    tokens = resolve_tokens("dark")

    # Checkbox indicator QSS renders a checkmark SVG instead of solid fill
    assert "QCheckBox::indicator:checked" in build_stylesheet(tokens)
    assert 'image: url("' in build_stylesheet(tokens)

    # Create books (both TTS and imported_audio) to check scope dropdown filtering
    book_b = store.create_book(
        "Beta Chronicle",
        "Author",
        5,
        [ChapterInput("Ch 1", "I must not fear.", 4)],
        voice="zonos_savannah",
        engine=ENGINE_ZONOS3,
    )
    book_a = store.create_book(
        "Alpha Novel",
        "Author",
        5,
        [ChapterInput("Ch 1", "Hello world.", 2)],
        voice="zonos_savannah",
        engine=ENGINE_ZONOS3,
    )
    imported_id = str(uuid.uuid4())
    store.ensure_book_dirs(imported_id)
    imp_mp3 = store.audio_dir(imported_id) / "t1.mp3"
    imp_mp3.write_bytes(b"ID3" + b"\x00" * 64)
    store.create_imported_audiobook(
        title="Imported Audio Only",
        author="Narrator",
        source_format="mp3",
        chapters=[
            ImportedAudioChapterInput(
                title="Track 1",
                audio_path=str(imp_mp3),
                audio_start_ms=0,
                duration_ms=10000,
            )
        ],
        book_id=imported_id,
    )

    # 1. Staged mode: no spell_btn/test_input, draggable columns, Test Hear in composer, edit & save
    staged_dlg = PronunciationDialog(
        store,
        tokens,
        staged_book_rules=[PronunciationRule("Hermione", "Her-my-oh-nee")],
        engine=ENGINE_ZONOS3,
        book_title="New Story",
    )
    assert not hasattr(staged_dlg, "spell_btn")
    assert not hasattr(staged_dlg, "test_input")
    assert staged_dlg.test_btn.parent() is staged_dlg.composer_card
    assert 'image: url("' in staged_dlg.styleSheet()

    hdr = staged_dlg.table.horizontalHeader()
    for col in range(4):
        assert hdr.sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive
    assert hdr.sectionResizeMode(4) == QHeaderView.ResizeMode.Fixed

    # Dropdown shows global + staged book + sorted non-imported books (excluding imported_audio)
    scope_labels = [
        staged_dlg.scope_combo.itemText(i) for i in range(staged_dlg.scope_combo.count())
    ]
    assert scope_labels[0] == "All books (global)"
    assert "Alpha Novel" in scope_labels
    assert "Beta Chronicle" in scope_labels
    assert "Imported Audio Only" not in scope_labels

    # Edit existing staged rule
    staged_dlg._begin_edit_row(0)
    assert staged_dlg.add_btn.text() == "Update rule"
    assert not staged_dlg.cancel_edit_btn.isHidden()
    staged_dlg.replacement_input.setText("Her-my-uh-nee")
    staged_dlg.add_btn.click()
    assert staged_dlg.add_btn.text() == "Add rule"
    assert staged_dlg.cancel_edit_btn.isHidden()
    assert staged_dlg.pending_book_rules()[0].replacement == "Her-my-uh-nee"

    # Layout consistency: Close is left of Save, options + Add rule share one uncrowded row, centered on screen
    staged_dlg.show()
    QApplication.processEvents()
    avail = (staged_dlg.screen() or QApplication.primaryScreen()).availableGeometry()
    fg = staged_dlg.frameGeometry()
    assert fg.bottom() <= avail.bottom()
    assert fg.top() >= avail.top()
    assert abs(fg.center().x() - avail.center().x()) <= 24
    assert abs(fg.center().y() - avail.center().y()) <= 24
    assert staged_dlg.composer_card.objectName() == "Card"
    assert staged_dlg.rules_card.objectName() == "Card"
    assert staged_dlg.close_btn.text() == "Close"
    assert staged_dlg.save_btn.text() == "Save changes"
    assert staged_dlg.save_btn.objectName() == "PrimaryButton"
    assert staged_dlg.add_btn.objectName() == "ComposerActionButton"
    assert staged_dlg.match_combo.width() >= 160
    assert staged_dlg.scope_combo.width() >= 230
    assert staged_dlg.table.viewport().height() >= 132
    col_sum = sum(staged_dlg.table.columnWidth(c) for c in range(5))
    assert col_sum == staged_dlg.table.viewport().width()
    assert staged_dlg.close_btn.geometry().right() < staged_dlg.save_btn.geometry().left()
    if QApplication.platformName() != "offscreen":
        assert not staged_dlg.scope_combo.geometry().intersects(
            staged_dlg.case_chk.geometry()
        )
    assert not staged_dlg.case_chk.geometry().intersects(staged_dlg.add_btn.geometry())
    assert staged_dlg.case_chk.geometry().right() < staged_dlg.add_btn.geometry().left()
    assert (
        abs(
            staged_dlg.scope_combo.geometry().center().y()
            - staged_dlg.add_btn.geometry().center().y()
        )
        <= 6
    )
    assert not staged_dlg.replacement_input.geometry().intersects(
        staged_dlg.test_btn.geometry()
    )

    # Clicking Save with pending pattern/replacement commits the draft rule automatically
    staged_dlg.pattern_input.setText("SQL")
    staged_dlg.replacement_input.setText("sequel")
    staged_dlg.save_btn.click()
    pending = staged_dlg.pending_book_rules()
    assert len(pending) == 2
    assert any(r.pattern == "SQL" and r.replacement == "sequel" for r in pending)

    # Clicking Close (reject) discards new staged edits
    discard_dlg = PronunciationDialog(
        store,
        tokens,
        staged_book_rules=pending,
        engine=ENGINE_ZONOS3,
    )
    discard_dlg.pattern_input.setText("API")
    discard_dlg.replacement_input.setText("A P I")
    discard_dlg.add_btn.click()
    assert len(discard_dlg.pending_book_rules()) == 3
    discard_dlg.close_btn.click()
    assert len(discard_dlg.pending_book_rules()) == 2

    # 2. Direct DB mode: pre-selects book_a, add, edit, move scope, delete
    db_dlg = PronunciationDialog(store, tokens, book_id=book_a, engine=ENGINE_ZONOS3)
    assert db_dlg.scope_combo.currentData() == book_a
    assert db_dlg.table.rowCount() == 0
    assert not db_dlg.empty_label.isHidden()

    db_dlg.pattern_input.setText("Edinburgh")
    db_dlg.replacement_input.setText("Edin-burra")
    db_dlg.add_btn.click()
    assert db_dlg.table.rowCount() == 1
    assert any(
        r.pattern == "Edinburgh" for r in store.get_effective_pronunciation_rules(book_a)
    )

    # Edit rule to update replacement text
    db_dlg._begin_edit_row(0)
    db_dlg.replacement_input.setText("Edin-borough")
    db_dlg.add_btn.click()
    assert store.get_effective_pronunciation_rules(book_a)[0].replacement == "Edin-borough"

    # Switching book combo updates table without losing book list
    beta_idx = db_dlg.scope_combo.findData(book_b)
    assert beta_idx >= 0
    db_dlg.scope_combo.setCurrentIndex(beta_idx)
    assert db_dlg.table.rowCount() == 0

    alpha_idx = db_dlg.scope_combo.findData(book_a)
    db_dlg.scope_combo.setCurrentIndex(alpha_idx)
    assert db_dlg.table.rowCount() == 1

    db_dlg._on_delete_entry(0)
    assert db_dlg.table.rowCount() == 0
    db_dlg.accept()


def test_pronunciation_test_audio_updates_with_pattern_and_replacement(
    tmp_path, monkeypatch
) -> None:
    from PySide6.QtWidgets import QApplication

    from app.core.storage import BookStorage
    from app.ui.theme import DARK_TOKENS

    QApplication.instance() or QApplication([])
    store = BookStorage(tmp_path / "pron_test_audio.db")
    dlg = PronunciationDialog(store, DARK_TOKENS, engine=ENGINE_ZONOS3)

    calls: list[dict[str, object]] = []
    stops = {"count": 0}
    next_id = {"val": 10}

    def fake_request_preview(text: str, voice: str, speed: float, **kwargs) -> int:
        next_id["val"] += 1
        calls.append(
            {
                "text": text,
                "language": kwargs.get("language"),
                "rules": list(kwargs.get("pronunciation_rules") or []),
            }
        )
        return next_id["val"]

    def fake_stop_preview() -> None:
        stops["count"] += 1

    monkeypatch.setattr(dlg._preview_thread, "request_preview", fake_request_preview)
    monkeypatch.setattr(dlg._preview_thread, "stop_preview", fake_stop_preview)
    monkeypatch.setattr(dlg._preview_thread, "request_warmup", lambda **_: None)
    monkeypatch.setattr(dlg._player, "play", lambda: None)

    dlg.pattern_input.setText("Kyoto")
    dlg.replacement_input.setText("Key-oh-toh")

    dlg.test_btn.click()
    assert dlg._is_testing is True
    assert dlg.test_btn.text() == "Stop"
    assert len(calls) == 1
    assert calls[0]["text"] == "Kyoto"
    assert calls[0]["language"] == "en_us"
    assert any(
        r.pattern == "Kyoto" and r.replacement == "Key-oh-toh" for r in calls[0]["rules"]
    )

    # Editing replacement while active stops stale playback/synthesis cleanly.
    stale_req_id = dlg._active_req_id
    prev_stops = stops["count"]
    dlg.replacement_input.setText("Kee-oh-toh")
    assert stops["count"] > prev_stops
    assert dlg._is_testing is False
    assert dlg.test_btn.text() == "Preview"
    assert dlg._active_req_id > stale_req_id

    # Stale chunk from previous request must be ignored cleanly.
    played_sources: list[str] = []
    monkeypatch.setattr(
        dlg._player, "setSource", lambda url: played_sources.append(url.toLocalFile())
    )
    dlg._on_chunk_ready(str(tmp_path / "stale.wav"), stale_req_id)
    assert played_sources == []

    # Triggering Test Hear again sends the updated replacement.
    dlg.test_btn.click()
    assert len(calls) == 2
    assert any(
        r.pattern == "Kyoto" and r.replacement == "Kee-oh-toh" for r in calls[1]["rules"]
    )

    # Editing pattern cancels active audio and next Test Hear speaks latest pattern.
    dlg.pattern_input.setText("Osaka")
    assert dlg._is_testing is False
    dlg.test_btn.click()
    assert len(calls) == 3
    assert calls[2]["text"] == "Osaka"

    # Non-Latin replacement with no pattern infers matching script language automatically.
    dlg._stop_test_audio()
    dlg.pattern_input.clear()
    dlg.replacement_input.setText("नमस्ते")
    dlg.test_btn.click()
    assert calls[3]["text"] == "नमस्ते"
    assert calls[3]["language"] == "hi"

    # Regex pattern speaks latest replacement text directly.
    dlg._stop_test_audio()
    dlg.pattern_input.setText(r"\bSQL\b")
    dlg.replacement_input.setText("sequel")
    dlg.match_combo.setCurrentIndex(dlg.match_combo.findData("regex"))
    dlg.test_btn.click()
    assert calls[4]["text"] == "sequel"

    dlg.accept()


def test_pronunciation_test_audio_queues_chunks_and_overrides_saved_rule(
    tmp_path, monkeypatch
) -> None:
    from PySide6.QtMultimedia import QMediaPlayer
    from PySide6.QtWidgets import QApplication

    from app.core.pronunciation import PronunciationRule
    from app.core.storage import BookStorage
    from app.ui.theme import DARK_TOKENS

    QApplication.instance() or QApplication([])
    store = BookStorage(tmp_path / "pron_queue.db")
    store.add_pronunciation_rule(
        PronunciationRule(pattern="Kyoto", replacement="Old-kyoto", match_type="word"),
        book_id=None,
    )
    dlg = PronunciationDialog(store, DARK_TOKENS, engine=ENGINE_ZONOS3)

    dlg.pattern_input.setText("Kyoto")
    dlg.replacement_input.setText("New-kyoto")
    literal_idx = dlg.match_combo.findData("literal")
    dlg.match_combo.setCurrentIndex(literal_idx)

    playback_state = {"val": QMediaPlayer.PlaybackState.StoppedState}
    media_status = {"val": QMediaPlayer.MediaStatus.NoMedia}
    sources: list[str] = []
    seen_rules: list[list[PronunciationRule]] = []
    stop_calls = {"count": 0}

    def fake_stop() -> None:
        stop_calls["count"] += 1
        playback_state.update(val=QMediaPlayer.PlaybackState.StoppedState)

    monkeypatch.setattr(dlg._player, "playbackState", lambda: playback_state["val"])
    monkeypatch.setattr(dlg._player, "mediaStatus", lambda: media_status["val"])
    monkeypatch.setattr(dlg._player, "stop", fake_stop)

    def fake_set_source(url) -> None:
        local = url.toLocalFile()
        sources.append(local)
        media_status["val"] = (
            QMediaPlayer.MediaStatus.LoadingMedia
            if local
            else QMediaPlayer.MediaStatus.NoMedia
        )

    monkeypatch.setattr(dlg._player, "setSource", fake_set_source)
    monkeypatch.setattr(
        dlg._player,
        "play",
        lambda: playback_state.update(val=QMediaPlayer.PlaybackState.PlayingState),
    )

    def capture_preview(*_a, **kw) -> int:
        seen_rules.append(list(kw.get("pronunciation_rules") or []))
        return 42

    monkeypatch.setattr(dlg._preview_thread, "request_preview", capture_preview)
    monkeypatch.setattr(dlg._preview_thread, "stop_preview", lambda: None)

    dlg.test_btn.click()
    req_id = dlg._active_req_id
    assert req_id == 42
    # Draft rule precedes saved rule so it wins over Old-kyoto
    assert seen_rules[0][0].replacement == "New-kyoto"

    wav1 = str(tmp_path / "c1.wav")
    wav2 = str(tmp_path / "c2.wav")
    dlg._on_chunk_ready(wav1, req_id)
    assert sources[-1].endswith("c1.wav")
    assert playback_state["val"] == QMediaPlayer.PlaybackState.PlayingState

    # Synthesis finishing while chunk 1 is LoadingMedia/PlayingState must NOT stop playback
    dlg._on_chunk_ready(wav2, req_id)
    assert dlg._pending_paths == [wav2]
    dlg._on_synthesis_finished()
    assert dlg._is_testing is True

    media_status["val"] = QMediaPlayer.MediaStatus.EndOfMedia
    dlg._on_media_status(QMediaPlayer.MediaStatus.EndOfMedia)
    assert sources[-1].endswith("c2.wav")
    assert dlg._pending_paths == []

    stops_before_eom = stop_calls["count"]
    media_status["val"] = QMediaPlayer.MediaStatus.EndOfMedia
    dlg._on_media_status(QMediaPlayer.MediaStatus.EndOfMedia)
    assert dlg._is_testing is False
    assert dlg.test_btn.text() == "Preview"
    assert stop_calls["count"] == stops_before_eom
    dlg.accept()


def test_preview_thread_warmup_keeps_engine_across_cancel(monkeypatch) -> None:
    from PySide6.QtWidgets import QApplication

    import app.ui.voice_preview as vp

    QApplication.instance() or QApplication([])
    thread = vp.PreviewThread()
    closed = {"count": 0}

    class FakeEngine:
        sample_rate = 44100

        def close(self) -> None:
            closed["count"] += 1

    monkeypatch.setattr(vp, "create_tts_engine", lambda **_kw: FakeEngine())
    thread._mode = "warmup"
    thread._cancel = True  # Simulates request_preview cancelling warmup before shutdown
    thread.run()
    assert closed["count"] == 0
    assert thread._engine is not None

    thread.cleanup()
    assert closed["count"] == 1


def test_preview_thread_applies_pronunciation_rules_before_chunking(
    tmp_path, monkeypatch
) -> None:
    import numpy as np
    from PySide6.QtWidgets import QApplication

    import app.ui.voice_preview as vp
    from app.core.pronunciation import PronunciationRule

    QApplication.instance() or QApplication([])
    thread = vp.PreviewThread()
    seen_chunker_inputs: list[str] = []
    synth_calls: list[tuple[str, object]] = []

    class FakeEngine:
        sample_rate = 24000

        def synthesize(self, text: str, **kwargs):
            synth_calls.append((text, kwargs.get("pronunciation_rules")))
            return np.zeros(120, dtype=np.float32)

    def fake_split(text: str, language: str = "en-US") -> list[str]:
        seen_chunker_inputs.append(text)
        return [text]

    monkeypatch.setattr(vp, "split_preview_chunks", fake_split)
    monkeypatch.setattr(thread, "_ensure_engine", lambda *_args, **_kwargs: FakeEngine())

    thread._mode = "synthesize"
    thread._initial_request = vp.PreviewRequest(
        req_id=7,
        engine="zonos3",
        device_mode="auto",
        language="en-US",
        text="Arrive in New York tomorrow.",
        voice="zonos_savannah",
        speed=1.0,
        accent="auto",
        accent_strength=1.0,
        emotion="neutral",
        emotion_strength=1.0,
        pitch=0.0,
        expressiveness=0.0,
        pronunciation_rules=(
            PronunciationRule(
                pattern="New York", replacement="Noo Yawk", match_type="literal"
            ),
        ),
    )
    thread._req_id = 7
    thread._cancel = False
    thread._tmp_dir = tmp_path
    thread._tmp_finalizer.detach()
    thread.run()

    assert seen_chunker_inputs == ["Arrive in Noo Yawk tomorrow."]
    assert synth_calls == [("Arrive in Noo Yawk tomorrow.", None)]
    import soundfile as sf

    pcm, sr = sf.read(str(tmp_path / "preview_7_0.wav"))
    assert sr == 24000
    assert (
        len(pcm) > 120
    )  # Includes lead/tail silence padding so short words are not cut off
    thread.cleanup()


def test_preview_does_not_abort_during_async_media_loading(tmp_path) -> None:
    """Verify VoiceSelectorWidget & VoicePickerDialog keep preview playing through LoadingMedia."""
    import numpy as np
    import soundfile as sf
    from PySide6.QtMultimedia import QMediaPlayer
    from PySide6.QtWidgets import QApplication

    import app.ui.voice_preview as vp
    from app.ui.theme import resolve_tokens

    QApplication.instance() or QApplication([])
    tokens = resolve_tokens("dark")
    dlg = vp.VoicePickerDialog(tokens, "Test Book", "Sample line.", "zonos_savannah", 1.0)
    try:
        assert not hasattr(dlg, "atmosphere_chk")
        w = dlg.selector
        wav1 = tmp_path / "c1.wav"
        wav2 = tmp_path / "c2.wav"
        sf.write(str(wav1), np.zeros(22050, dtype=np.float32), 22050, format="WAV")
        sf.write(str(wav2), np.zeros(22050, dtype=np.float32), 22050, format="WAV")

        w._is_playing = True
        w._active_req_id = 5
        w._on_chunk_ready(str(wav1), 5)
        # Immediately after setSource+play, QMediaPlayer is LoadingMedia (not PlayingState yet)
        assert w._player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia
        # Second chunk arriving during LoadingMedia must queue rather than overwrite
        w._on_chunk_ready(str(wav2), 5)
        assert w._pending_paths == [str(wav2)]
        # finished_all arriving while LoadingMedia must NOT cancel playback
        w._on_synthesis_finished()
        assert w._is_playing is True
        assert w._player.mediaStatus() != QMediaPlayer.MediaStatus.NoMedia
    finally:
        dlg.reject()
        dlg.close()
        QApplication.processEvents()


def test_warm_engine_pool_and_generation_adoption(tmp_path) -> None:
    import numpy as np

    import app.ui.voice_preview as vp
    from app.core.generator import GenerationJob
    from app.core.storage import BookStorage, ChapterInput

    class FakeWarmEngine:
        sample_rate = 44100
        resolved_backend = "gpu"
        last_synth_stats = None

        def __init__(self) -> None:
            self.closed = 0
            self.synth_calls = 0

        def synthesize(self, text: str, **_kw):
            self.synth_calls += 1
            return np.full(4410, 0.1, dtype=np.float32)

        def close(self) -> None:
            self.closed += 1

    vp.release_warm_engine()
    eng1 = FakeWarmEngine()
    vp.park_warm_engine(("zonos3", "auto"), eng1)  # type: ignore[arg-type]
    # Matching key claims exact same instance without closing it
    claimed = vp.take_warm_engine(("zonos3", "auto"))
    assert claimed is eng1
    assert eng1.closed == 0

    # Mismatched key evicts and closes old engine cleanly
    vp.park_warm_engine(("zonos3", "auto"), eng1)  # type: ignore[arg-type]
    assert vp.take_warm_engine(("zonos3", "cpu")) is None
    assert eng1.closed == 1

    # GenerationJob adopts warm engine directly in thread mode and closes it on finish
    store = BookStorage(tmp_path)
    bid = store.create_book(
        "Warm Handoff",
        "Tester",
        1,
        [ChapterInput("Ch 1", "Hello warm world.", 3)],
    )
    store.prepare_generation(bid, voice="zonos_savannah", speed=1.0, regenerate=False)
    eng2 = FakeWarmEngine()
    job = GenerationJob(store, bid, warm_engine=eng2)
    job.start()
    job.join(timeout=15)
    events = job.poll_events()
    assert any(e.kind == "book_done" for e in events)
    assert eng2.synth_calls >= 1
    assert eng2.closed == 1
    assert store.get_book(bid)["status"] == "ready"  # type: ignore[index]
