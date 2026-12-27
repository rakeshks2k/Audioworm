"""Tests for custom pronunciation rules, ZONOS3-Mini engine, and TTS text normalization."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

from app.core.casting import analyze_book_cast, suggest_narrator
from app.core.pronunciation import (
    PronunciationRule,
    PronunciationRuleError,
    apply_pronunciation_rules,
    convert_roman_numerals,
    infer_language_for_text,
    merge_rule_sets,
    normalize_text_for_tts,
    rules_from_json,
    rules_to_json,
    spell_out_hint,
    validate_rule,
)
from app.core.security import ChecksumError
from app.core.tts_engine import (
    ENGINE_ZONOS3,
    SAMPLE_RATE,
    create_tts_engine,
    default_models_dir,
    default_voice_for_engine,
    list_voices_for_engine,
    sample_rate_for_engine,
)
from app.core.zonos3_engine import (
    DEFAULT_ZONOS3_VOICE,
    ZONOS3_SAMPLE_RATE,
    ZONOS3_VOICES,
    Zonos3Engine,
    build_steer_controls,
    verify_zonos3_models,
)


def test_pronunciation_word_literal_regex_and_merge() -> None:
    rules = [
        PronunciationRule("lead", "led", match_type="word"),
        PronunciationRule("SQL", "sequel", match_type="word", case_sensitive=True),
        PronunciationRule("Dr. Jekyll", "Doctor Jeck-ull", match_type="literal"),
        PronunciationRule(r"\b(\d+)ms\b", r"\1 milliseconds", match_type="regex"),
    ]
    text = "The team leader found lead weights. Dr. Jekyll queried SQL in 25ms."
    out = apply_pronunciation_rules(text, rules)
    assert "team leader" in out
    assert "found led weights" in out
    assert "Doctor Jeck-ull" in out
    assert "queried sequel in 25 milliseconds." in out

    # JSON serialization round-trip and priority merging
    raw = rules_to_json(rules)
    restored = rules_from_json(raw)
    assert restored == [validate_rule(r) for r in rules]

    merged = merge_rule_sets(
        [PronunciationRule("SQL", "S Q L"), PronunciationRule("API", "A P I")],
        [PronunciationRule("SQL", "sequel")],
    )
    assert apply_pronunciation_rules("SQL and API", merged) == "sequel and A P I"
    assert spell_out_hint("HTML") == "H T M L"

    with pytest.raises(PronunciationRuleError):
        validate_rule(PronunciationRule("[unclosed", "oops", match_type="regex"))


def test_pronunciation_unicode_scripts_and_language_inference() -> None:
    # Devanagari whole-word respects combining matras (should not split किताबें into किताब + ें)
    rules = [
        PronunciationRule("किताब", "पुस्तक", match_type="word"),
        PronunciationRule("كتاب", "مجلد", match_type="word"),
        PronunciationRule("東京", "とうきょう", match_type="word"),
        PronunciationRule("สวัสดี", "सा-वात-दी", match_type="word"),
    ]
    assert apply_pronunciation_rules("यह किताब अच्छी है, किताबें नहीं।", rules) == (
        "यह पुस्तक अच्छी है, किताबें नहीं।"
    )
    assert apply_pronunciation_rules("قرأت كتاب جديد", rules) == "قرأت مجلد جديد"
    assert apply_pronunciation_rules("東京に行く", rules) == "とうきょうに行く"
    assert apply_pronunciation_rules("สวัสดีครับ", rules) == "सा-वात-दीครับ"

    # NFD decomposed accents still match NFC rule
    assert (
        apply_pronunciation_rules(
            "Cafe\u0301",
            [PronunciationRule("Café", "ka-fay", match_type="word")],
        )
        == "ka-fay"
    )

    # Multi-script language inference preserves Latin fallback and detects non-Latin scripts
    assert infer_language_for_text("Bonjour monde", fallback="fr") == "fr"
    assert infer_language_for_text("नमस्ते दुनिया", fallback="en_us") == "hi"
    assert infer_language_for_text("नमस्ते", fallback="mr") == "mr"
    assert infer_language_for_text("నమస్కారం", fallback="en_us") == "te"
    assert infer_language_for_text("こんにちは", fallback="en_us") == "ja"
    assert infer_language_for_text("안녕하세요", fallback="en_us") == "ko"
    assert infer_language_for_text("你好世界", fallback="en_us") == "cmn"
    assert infer_language_for_text("مرحبا", fallback="en_us") == "ar"


def test_zonos3_short_word_cutoff_retry(tmp_path: Path, monkeypatch) -> None:
    models = tmp_path / "models"
    zdir = models / "zonos3" / "voices" / "English"
    zdir.mkdir(parents=True, exist_ok=True)
    emb = zdir / "Savannah_en-American_F_1.embedding.npy"
    emb.write_bytes(b"emb")
    monkeypatch.setattr(Zonos3Engine, "_start_worker", lambda self: None)
    eng = Zonos3Engine(models_dir=models, verify_hashes=False)

    calls: list[tuple[float, int]] = []

    def fake_synth(spoken_text, emb_path, controls, speaking_rate, seed, max_frames, **_kw):
        calls.append((speaking_rate, seed))
        if len(calls) == 1:
            # Simulates mid-word EOS cutoff (high trailing amplitude)
            return np.full(18000, 0.15, dtype=np.float32)
        # Complete utterance decaying cleanly to silence
        wav = np.full(32000, 0.15, dtype=np.float32)
        wav[-2000:] = 0.0
        return wav

    monkeypatch.setattr(eng, "_run_synth_request", fake_synth)
    out = eng.synthesize("sequel", voice=DEFAULT_ZONOS3_VOICE, seed=42)
    assert len(calls) == 2
    assert calls[0][0] <= 8.0
    assert calls[1][0] <= 7.5
    assert len(out) > 25000
    eng.close()


def test_tts_text_normalization_and_roman_numerals() -> None:
    assert convert_roman_numerals("Chapter IV") == "Chapter 4"
    assert convert_roman_numerals("Part XII and Henry VIII") == "Part 12 and Henry 8"
    assert convert_roman_numerals("I must not fear.") == "I must not fear."
    assert convert_roman_numerals("IV. The Arrival") == "4. The Arrival"
    assert convert_roman_numerals("MIX CD XL") == "MIX CD XL"

    cleaned = normalize_text_for_tts(
        'Chapter IX | "Hold fast . . ." [1] — Henry VIII said *quietly* --- don\'t stop!'
    )
    assert "|" not in cleaned
    assert "*" not in cleaned
    assert "[" not in cleaned
    assert '"' not in cleaned
    assert "Chapter 9" in cleaned
    assert "Henry 8" in cleaned
    assert "don't stop!" in cleaned
    assert normalize_text_for_tts(" | • — . . . ") == ""


def test_build_steer_controls_clamping() -> None:
    controls, rate = build_steer_controls(
        speed=1.5,
        accent="british",
        accent_strength=1.4,
        emotion="happy",
        emotion_strength=1.0,
        pitch=1.2,
        expressiveness=1.0,
    )
    assert rate == pytest.approx(22.5)
    assert 0.5 < controls["delivery.tempo"] <= 2.2
    assert controls["accents_en.british"] == pytest.approx(1.4)
    assert controls["emotions.happy"] > 0.0
    assert controls["pitch.pitch"] == pytest.approx(1.2)
    assert controls["expressive.expressive"] == pytest.approx(1.0)

    slow_controls, slow_rate = build_steer_controls(speed=0.25)
    assert slow_rate == pytest.approx(3.75)
    assert -2.2 <= slow_controls["delivery.tempo"] < 0.0

    fast_controls, fast_rate = build_steer_controls(speed=3.0)
    assert fast_rate == pytest.approx(45.0)
    assert 0.0 < fast_controls["delivery.tempo"] <= 2.2


def test_engine_metadata_casting_and_checksums() -> None:
    assert len(list_voices_for_engine(ENGINE_ZONOS3)) == 10
    assert default_voice_for_engine(ENGINE_ZONOS3) == DEFAULT_ZONOS3_VOICE
    assert (
        sample_rate_for_engine(ENGINE_ZONOS3) == ZONOS3_SAMPLE_RATE == SAMPLE_RATE == 44100
    )

    assert suggest_narrator("fiction", engine=ENGINE_ZONOS3) == "zonos_savannah"
    assert suggest_narrator("non_fiction", engine=ENGINE_ZONOS3) == "zonos_wyatt"
    cast = analyze_book_cast(
        [
            '"Wait for the lantern," said Clara.\n'
            '"Right behind you," answered Thomas.\n'
            '"Hurry up," added Clara.'
        ],
        engine=ENGINE_ZONOS3,
    )
    assert cast.suggested_narrator == "zonos_savannah"
    assert all(m.voice.startswith("zonos_") for m in cast.cast)

    verify_zonos3_models(default_models_dir())

    engine = create_tts_engine(ENGINE_ZONOS3, device_mode="cpu")
    try:
        assert isinstance(engine, Zonos3Engine)
        assert engine.sample_rate == 44100
    finally:
        engine.close()


def test_zonos3_persistent_protocol_and_checksum_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build minimal dummy model tree + checksums + Python mock worker script (.py run via cmd batch/python)
    models = tmp_path / "models"
    zdir = models / "zonos3" / "voices" / "English"
    zdir.mkdir(parents=True)
    for fname in ("backbone-ptq.gguf", "zac-keep2.gguf", "steer.gguf"):
        (models / "zonos3" / fname).write_bytes(b"GGUF")
    for v in ZONOS3_VOICES:
        p = models / "zonos3" / v.embedding_relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"NPY")

    mock_script = tmp_path / "mock_worker.py"
    mock_script.write_text(
        """
import json, sys
import numpy as np
print('ZONOS3_READY:' + json.dumps({'ok': True, 'backend': 'cpu', 'sample_rate': 44100}), flush=True)
count = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get('cmd') == 'quit':
        break
    count += 1
    assert req['text'] == 'Use sequel now.'
    samples = np.full(4410, 0.25 * count, dtype=np.float32)
    with open(req['out_f32'], 'wb') as f:
        f.write(samples.tobytes())
    print('ZONOS3_RES:' + json.dumps({'ok': True, 'samples': 4410, 'sample_rate': 44100, 'backend': 'cpu'}), flush=True)
""",
        encoding="utf-8",
    )

    # Batch shim so Zonos3Engine launches Python mock directly
    shim = tmp_path / "mock_worker.cmd"
    shim.write_text(
        f'@echo off\n"{sys.executable}" "{mock_script}" %*\n',
        encoding="utf-8",
    )

    eng = Zonos3Engine(
        models_dir=models,
        device_mode="cpu",
        worker_path=shim,
        verify_hashes=False,
    )
    try:
        audio = eng.synthesize(
            "Use SQL now.",
            voice="zonos_savannah",
            speed=1.1,
            accent="british",
            emotion="calm",
            pronunciation_rules=[PronunciationRule("SQL", "sequel")],
        )
        assert len(audio) == 4410
        assert audio.dtype == np.float32
        assert np.allclose(audio, 0.25)
    finally:
        eng.close()

    # Checksum enforcement rejects missing checksums.json
    with pytest.raises(ChecksumError):
        Zonos3Engine(models_dir=models, worker_path=shim, verify_hashes=True)

    # Corrupt real check via copy check
    (models / "checksums.json").write_text(
        json.dumps({"zonos3/backbone-ptq.gguf": {"sha256": "0" * 64}}),
        encoding="utf-8",
    )
    with pytest.raises(ChecksumError):
        verify_zonos3_models(models)


def test_session_fingerprint_fast_path_and_tamper_detection(tmp_path: Path) -> None:
    from app.core.security import fingerprint_files, verify_fingerprint

    f = tmp_path / "model.gguf"
    f.write_bytes(b"hello world")
    fp = fingerprint_files(tmp_path, ["model.gguf"])
    assert verify_fingerprint(tmp_path, ["model.gguf"], fp) is True
    assert verify_fingerprint(tmp_path, ["model.gguf"], None) is False

    # Any size change invalidates fast path immediately
    f.write_bytes(b"hello world!")
    assert verify_fingerprint(tmp_path, ["model.gguf"], fp) is False


def test_real_zonos3_persistent_worker_smoke() -> None:
    """Verify real compiled bin/zonos3-worker.exe + GGUF weights synthesize 44.1 kHz speech."""
    eng = create_tts_engine(ENGINE_ZONOS3, device_mode="auto")
    try:
        assert isinstance(eng, Zonos3Engine)
        assert eng.sample_rate == ZONOS3_SAMPLE_RATE
        assert eng.resolved_backend in ("gpu", "cpu")
        wav = eng.synthesize(
            "Dr. Vance tested SQL pronunciation.",
            voice=DEFAULT_ZONOS3_VOICE,
            speed=1.1,
            accent="british",
            accent_strength=1.2,
            emotion="warm",
            pronunciation_rules=[PronunciationRule("SQL", "sequel")],
            seed=42,
        )
        assert wav.dtype == np.float32
        assert wav.ndim == 1
        assert len(wav) > ZONOS3_SAMPLE_RATE // 2
        assert float(np.max(np.abs(wav))) > 0.01

        # Verify short utterances never drop to silence and edges fade cleanly
        for short_txt in ('"Yes,"', "No!", "Wait."):
            short_wav = eng.synthesize(
                short_txt, voice=DEFAULT_ZONOS3_VOICE, speed=1.0, seed=42
            )
            assert float(np.max(np.abs(short_wav))) > 0.04, f"Silent drop on {short_txt}"
            assert float(np.max(np.abs(short_wav[-16:]))) < 0.02
    finally:
        eng.close()
