"""Tests for Step 1: ZONOS3-Mini 43-language (44-code) registry and engine language routing."""

from __future__ import annotations

import sys
from pathlib import Path

from app.core.languages import (
    COUNTRIES,
    DEFAULT_LANGUAGE,
    LANGUAGE_BY_CODE,
    LANGUAGES_BY_COUNTRY,
    ZONOS3_LANGUAGES,
    country_for_language,
    detect_book_language,
    detect_script_language,
    format_language_with_script,
    get_language_option,
    list_countries,
    list_languages_for_country,
    normalize_language,
)
from app.core.zonos3_engine import ZONOS3_VOICES, Zonos3Engine, build_steer_controls

EXPECTED_SERVER_CODES = frozenset(
    {
        "en_us",
        "en_gb",
        "fr_fr",
        "de",
        "es",
        "it",
        "pt_br",
        "ja",
        "cmn",
        "ko",
        "ar",
        "bn",
        "bg",
        "cs",
        "da",
        "nl",
        "fi",
        "ka",
        "el",
        "gu",
        "he",
        "hi",
        "hu",
        "id",
        "kn",
        "ms",
        "ml",
        "mr",
        "no",
        "or",
        "pl",
        "pa",
        "ro",
        "ru",
        "sk",
        "sv",
        "tl",
        "ta",
        "te",
        "th",
        "tr",
        "uk",
        "ur",
        "vi",
    }
)


def test_registry_has_all_44_codes_and_43_languages_grouped_by_country() -> None:
    assert len(ZONOS3_LANGUAGES) == 44
    assert set(LANGUAGE_BY_CODE.keys()) == EXPECTED_SERVER_CODES

    # Distinct languages: en_us + en_gb are both English -> 43 distinct languages
    distinct_languages = {
        "English" if opt.code in ("en_us", "en_gb") else opt.label
        for opt in ZONOS3_LANGUAGES
    }
    assert len(distinct_languages) == 43

    assert COUNTRIES == list_countries()
    assert len(COUNTRIES) == 35
    total_grouped = sum(len(list_languages_for_country(c)) for c in COUNTRIES)
    assert total_grouped == 44
    assert len(LANGUAGES_BY_COUNTRY["India"]) == 10
    assert {opt.code for opt in LANGUAGES_BY_COUNTRY["India"]} == {
        "bn",
        "gu",
        "hi",
        "kn",
        "ml",
        "mr",
        "or",
        "pa",
        "ta",
        "te",
    }
    assert country_for_language("hi") == "India"
    assert country_for_language("en_us") == "United States"
    assert country_for_language("en_gb") == "United Kingdom"
    assert all(opt.sample_text for opt in ZONOS3_LANGUAGES)


def test_normalize_language_and_aliases() -> None:
    assert normalize_language(None) == DEFAULT_LANGUAGE
    assert normalize_language("unknown-lang") == DEFAULT_LANGUAGE
    assert normalize_language("HI") == "hi"
    assert normalize_language("en-us") == "en_us"
    assert normalize_language("en-gb") == "en_gb"
    assert normalize_language("fr") == "fr_fr"
    assert normalize_language("pt") == "pt_br"
    assert normalize_language("zh-CN") == "cmn"
    assert normalize_language("fil") == "tl"
    assert get_language_option("hi").label == "Hindi"
    assert get_language_option("ar").is_rtl is True
    assert get_language_option("cmn").is_unspaced is True


def test_detect_script_language() -> None:
    assert detect_script_language("नमस्ते, यह हिंदी किताब का पहला अध्याय है।") == "hi"
    assert detect_script_language("নমস্কার, এই বইটি বাংলায় লেখা হয়েছে।") == "bn"
    assert detect_script_language("வணக்கம், இது ஒரு தமிழ் புத்தகம்.") == "ta"
    assert detect_script_language("你好，这是一本中文有声读物测试。") == "cmn"
    assert detect_script_language("こんにちは、これは日本語の小説のテストです。") == "ja"
    assert detect_script_language("안녕하세요, 이것은 한국어 책 테스트입니다.") == "ko"
    assert detect_script_language("مرحبا، هذا كتاب باللغة العربية للاختبار.") == "ar"
    assert (
        detect_script_language("سلام، یہ اردو کتاب کا پہلا باب ہے اور یہ ٹیسٹ ہے۔") == "ur"
    )
    assert detect_script_language("שלום, זהו ספר בעברית לבדיקה אוטומטית.") == "he"
    assert detect_script_language("สวัสดี นี่คือการทดสอบหนังสือภาษาไทย") == "th"
    assert (
        detect_script_language("Привіт, це українська книга для перевірки тексту.") == "uk"
    )
    assert (
        detect_script_language("Здравствуйте, это русская книга для проверки текста.")
        == "ru"
    )
    assert (
        detect_script_language("This is an English book chapter with Latin letters.")
        is None
    )


def test_detect_book_language_and_script() -> None:
    code, script = detect_book_language(
        "Chapter 1. This is an English novel about the desert planet Dune and its history."
    )
    assert code == "en_us"
    assert script == "Latin script"

    assert detect_book_language(
        "Le petit garçon et la rose dans le jardin avec les étoiles pour tout le monde."
    ) == ("fr_fr", "Latin script")
    assert detect_book_language(
        "Die große Geschichte über ein Haus und die Freunde in der Stadt ohne Ende."
    ) == ("de", "Latin script")
    assert detect_book_language("नमस्ते, यह हिंदी किताब का पहला अध्याय है।") == (
        "hi",
        "Devanagari script",
    )
    assert detect_book_language("שלום, זהו ספר בעברית לבדיקה אוטומטית.") == (
        "he",
        "Hebrew script",
    )
    assert detect_book_language("Some ambiguous text.", metadata_language="ja") == (
        "ja",
        "Japanese script",
    )
    assert "Latin script" in format_language_with_script("en_us")


def test_build_steer_controls_gates_english_accents_by_language() -> None:
    en_controls, _ = build_steer_controls(
        language="en_us", accent="british", accent_strength=1.4
    )
    assert en_controls.get("accents_en.british") == 1.4

    hi_controls, _ = build_steer_controls(
        language="hi", accent="british", accent_strength=1.4
    )
    assert "accents_en.british" not in hi_controls


def test_zonos3_engine_passes_requested_language_and_utf8_budget(tmp_path: Path) -> None:
    models = tmp_path / "models"
    (models / "zonos3").mkdir(parents=True)
    for fname in ("backbone-ptq.gguf", "zac-keep2.gguf", "steer.gguf"):
        (models / "zonos3" / fname).write_bytes(b"GGUF")
    for v in ZONOS3_VOICES:
        p = models / "zonos3" / v.embedding_relpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"NPY")

    req_log = tmp_path / "reqs.jsonl"
    mock_script = tmp_path / "mock_worker.py"
    mock_script.write_text(
        f"""
import json, sys, pathlib
import numpy as np
log_path = pathlib.Path({str(req_log)!r})
print('ZONOS3_READY:' + json.dumps({{'ok': True, 'backend': 'cpu', 'sample_rate': 44100}}), flush=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get('cmd') == 'quit':
        break
    with log_path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(req, ensure_ascii=False) + '\\n')
    samples = np.full(4410, 0.2, dtype=np.float32)
    with open(req['out_f32'], 'wb') as f:
        f.write(samples.tobytes())
    print('ZONOS3_RES:' + json.dumps({{'ok': True, 'samples': 4410, 'sample_rate': 44100, 'backend': 'cpu'}}), flush=True)
""",
        encoding="utf-8",
    )
    shim = tmp_path / "mock_worker.cmd"
    shim.write_text(f'@echo off\n"{sys.executable}" "{mock_script}" %*\n', encoding="utf-8")

    eng = Zonos3Engine(
        models_dir=models, device_mode="cpu", worker_path=shim, verify_hashes=False
    )
    try:
        audio = eng.synthesize(
            "नमस्ते दुनिया",
            voice="zonos_savannah",
            language="hi",
            accent="british",
            accent_strength=1.5,
        )
        assert len(audio) > 0
    finally:
        eng.close()

    import json

    sent = json.loads(req_log.read_text(encoding="utf-8").strip().splitlines()[0])
    assert sent["language"] == "hi"
    assert "accents_en.british" not in sent["controls"]
