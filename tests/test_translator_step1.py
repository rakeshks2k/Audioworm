"""Tests for Step 1 (Translation): FLORES-200 codes, checksums, and NllbTranslator."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.languages import ZONOS3_LANGUAGES, flores_code_for_language
from app.core.security import ChecksumError, sha256_file
from app.core.translator import (
    NllbTranslator,
    TranslationModelMissingError,
    is_translation_model_available,
    verify_nllb_models,
)


class _FakeSp:
    def encode(self, text: str, out_type: type = str) -> list[str]:
        del out_type
        return [f"▁{tok}" for tok in text.split()]

    def decode(self, tokens: list[str]) -> str:
        return " ".join(tok.lstrip("▁") for tok in tokens)


class _FakeCt2Translator:
    def __init__(self, prefix_tag: str = "TR:") -> None:
        self.calls: list[tuple[list[list[str]], list[list[str]]]] = []
        self.prefix_tag = prefix_tag

    def translate_batch(
        self,
        source: list[list[str]],
        target_prefix: list[list[str]],
        **_kwargs: object,
    ) -> list[SimpleNamespace]:
        self.calls.append((source, target_prefix))
        results: list[SimpleNamespace] = []
        for src_tokens, tgt_pref in zip(source, target_prefix, strict=True):
            body = [t for t in src_tokens[1:-1]]
            hyp = [tgt_pref[0], f"▁{self.prefix_tag}", *body, "</s>"]
            results.append(SimpleNamespace(hypotheses=[hyp]))
        return results


def test_all_44_languages_have_valid_flores_codes() -> None:
    pattern = re.compile(r"^[a-z]{3}_[A-Z][a-z]{3}$")
    for opt in ZONOS3_LANGUAGES:
        assert pattern.match(
            opt.flores_code
        ), f"Invalid FLORES code for {opt.code}: {opt.flores_code}"
    assert flores_code_for_language("en_us") == "eng_Latn"
    assert flores_code_for_language("kn") == "kan_Knda"
    assert flores_code_for_language("hi") == "hin_Deva"
    assert flores_code_for_language("te") == "tel_Telu"
    assert flores_code_for_language("or") == "ory_Orya"


def test_nllb_model_availability_and_checksum_verification(tmp_path: Path) -> None:
    models = tmp_path / "models"
    models.mkdir()
    assert not is_translation_model_available(models)
    with pytest.raises(TranslationModelMissingError):
        verify_nllb_models(models)

    ndir = models / "nllb200"
    ndir.mkdir()
    files = {
        "model.bin": b"fake-int8-model",
        "config.json": b"{}",
        "shared_vocabulary.txt": b"<s>\n</s>\n",
        "sentencepiece.bpe.model": b"sp-model",
    }
    checksums: dict[str, dict[str, object]] = {}
    for fname, content in files.items():
        p = ndir / fname
        p.write_bytes(content)
        checksums[f"nllb200/{fname}"] = {
            "sha256": sha256_file(p),
            "size_bytes": len(content),
        }
    (models / "checksums.json").write_text(json.dumps(checksums), encoding="utf-8")

    assert is_translation_model_available(models)
    verify_nllb_models(models)

    # Tamper with model.bin -> ChecksumError
    (ndir / "model.bin").write_bytes(b"corrupted")
    with pytest.raises(ChecksumError):
        verify_nllb_models(models)


def test_nllb_translator_batches_preserves_paragraphs_and_cancels(tmp_path: Path) -> None:
    fake_ct2 = _FakeCt2Translator(prefix_tag="KN")
    translator = NllbTranslator(models_dir=tmp_path, _translator=fake_ct2, _sp=_FakeSp())

    text = "First sentence. Second sentence.\n\nThird paragraph."
    out = translator.translate_text(text, "en_us", "kn")
    assert "\n\n" in out
    assert out.startswith("KN First sentence.")
    assert fake_ct2.calls[0][0][0][0] == "eng_Latn"
    assert fake_ct2.calls[0][0][0][-1] == "</s>"
    assert fake_ct2.calls[0][1][0] == ["kan_Knda"]

    # Same FLORES code returns input untouched
    assert translator.translate_text("Hello.", "en_us", "en_gb") == "Hello."
    assert translator.translate_title("Chapter 1", "en_us", "kn") == "KN Chapter 1"

    # Cancellation stops early
    assert translator.translate_text(text, "en_us", "kn", should_cancel=lambda: True) == ""


def test_phase1_token_batching_dedup_cache_and_decode_cap(tmp_path: Path) -> None:
    from app.core.translator import _decoding_length_cap, _plan_token_batches

    # Length sorting groups short and long sentences into separate token-budget batches
    batches = _plan_token_batches([60, 4, 58, 5, 6, 55], max_batch_tokens=120)
    assert len(batches) >= 2
    assert sorted(i for b in batches for i in b) == [0, 1, 2, 3, 4, 5]
    # Single sentence exceeding budget still forms a batch of 1
    assert _plan_token_batches([500, 10], max_batch_tokens=120) == [[1], [0]]

    # Decoding cap scales with source length and script expansion
    assert _decoding_length_cap(4, "eng_Latn") == 34
    assert _decoding_length_cap(20, "kan_Knda") == 84
    assert _decoding_length_cap(200, "kan_Knda") == 512

    fake_ct2 = _FakeCt2Translator(prefix_tag="KN")
    translator = NllbTranslator(models_dir=tmp_path, _translator=fake_ct2, _sp=_FakeSp())

    # Duplicate sentences inside a chapter are translated once and scattered back in order
    text = "Yes.\n\nWait! Listen.\n\nYes.\n\nYes."
    prepared = translator.prepare_chapter(text, "en_us")
    assert len(prepared.flat_sentences) == 4
    assert len(prepared.unique_texts) == 2

    out = translator.translate_text(text, "en_us", "kn", _prepared=prepared)
    assert out.split("\n\n") == ["KN Yes.", "KN Wait! Listen.", "KN Yes.", "KN Yes."]
    total_inferred = sum(len(call_src) for call_src, _ in fake_ct2.calls)
    assert total_inferred == 2

    # Second call with same sentences hits per-job cache (zero new model calls)
    calls_before = len(fake_ct2.calls)
    out2 = translator.translate_text("Yes.", "en_us", "kn")
    assert out2 == "KN Yes."
    assert len(fake_ct2.calls) == calls_before


def test_phase2_vmap_covers_all_43_languages_and_caps_batch_examples() -> None:
    from app.core.translator import (
        _SCRIPT_UNICODE_RANGES,
        _build_script_vmap_tokens,
        _plan_token_batches,
        _script_tag_for_flores,
    )

    # Every supported language maps to a covered Unicode script range
    for opt in ZONOS3_LANGUAGES:
        script = _script_tag_for_flores(opt.flores_code)
        assert (
            script in _SCRIPT_UNICODE_RANGES
        ), f"Missing vmap range for {opt.code} ({opt.flores_code})"

    # max_batch_examples prevents packing dozens of short sentences into one decoder batch
    short_lens = [6] * 30
    batches = _plan_token_batches(short_lens, max_batch_tokens=1024, max_batch_examples=12)
    assert [len(b) for b in batches] == [12, 12, 6]

    sample_vocab = [
        "<s>",
        "<pad>",
        "</s>",
        "<unk>",
        "<mask>",
        "eng_Latn",
        "kan_Knda",
        "spa_Latn",
        "▁ನಮಸ್ಕಾರ",
        "▁Hello",
        "▁world",
        "▁A",
        "▁hi",
        "1894",
        "।",
        "▁مرحبا",
        "▁Привет",
    ]
    kn_kept = _build_script_vmap_tokens(sample_vocab, "knda")
    assert kn_kept is not None
    assert "▁ನಮಸ್ಕಾರ" in kn_kept
    assert "▁A" in kn_kept and "1894" in kn_kept and "।" in kn_kept
    assert "▁مرحبا" not in kn_kept and "▁Привет" not in kn_kept and "▁world" not in kn_kept

    latn_kept = _build_script_vmap_tokens(sample_vocab, "latn")
    assert latn_kept is not None
    assert "▁Hello" in latn_kept and "▁world" in latn_kept
    assert (
        "▁ನಮಸ್ಕಾರ" not in latn_kept
        and "▁مرحبا" not in latn_kept
        and "▁Привет" not in latn_kept
    )


def test_phase3_quality_modes_and_prefix_token_order(tmp_path: Path) -> None:
    from app.core.translator import TRANSLATION_MAX_CHUNK_CHARS, beam_size_for_quality

    assert beam_size_for_quality("balanced") == 2
    assert beam_size_for_quality("fast") == 1
    assert beam_size_for_quality(None) == 2
    assert beam_size_for_quality("unknown") == 2
    assert TRANSLATION_MAX_CHUNK_CHARS >= 500

    fake_ct2 = _FakeCt2Translator(prefix_tag="KN")
    translator = NllbTranslator(models_dir=tmp_path, _translator=fake_ct2, _sp=_FakeSp())
    assert translator._encode_sentence("Hello world.", "eng_Latn") == [
        "eng_Latn",
        "▁Hello",
        "▁world.",
        "</s>",
    ]


def test_phase4_batched_titles_device_diag_and_calibration_batch(tmp_path: Path) -> None:
    import os
    import time

    from app.core.storage import BookStorage
    from app.core.translator import _VERIFIED_MODEL_CACHE, _diagnose_ct2_device

    fake_ct2 = _FakeCt2Translator(prefix_tag="KN")
    translator = NllbTranslator(models_dir=tmp_path, _translator=fake_ct2, _sp=_FakeSp())

    titles = translator.translate_titles(
        ["Chapter 1", "Chapter 2", "Chapter 1", ""], "en_us", "kn"
    )
    assert titles == ["KN Chapter 1", "KN Chapter 2", "KN Chapter 1", ""]
    # Only 2 unique non-empty titles invoked inside 1 batch call
    assert len(fake_ct2.calls) == 1
    assert len(fake_ct2.calls[0][0]) == 2

    # Second call for Chapter 1 hits cache
    assert translator.translate_title("Chapter 1", "en_us", "kn") == "KN Chapter 1"
    assert len(fake_ct2.calls) == 1

    dev, reason = _diagnose_ct2_device("cpu")
    assert dev == "cpu" and "cpu" in reason.lower()

    # Coalesced calibration write saves multiple keys in one call
    store = BookStorage(tmp_path)
    store.save_eta_calibration_batch(
        {
            "translate:cpu:en_us:kn": {
                "rate_sec_per_unit": 0.05,
                "sample_count": 5,
                "updated_at": "2026-01-01T00:00:00Z",
            },
            "translate:cpu:*:*": {
                "rate_sec_per_unit": 0.05,
                "sample_count": 5,
                "updated_at": "2026-01-01T00:00:00Z",
            },
        }
    )
    cal = store.get_eta_calibration_store()
    assert "translate:cpu:en_us:kn" in cal and "translate:cpu:*:*" in cal

    # Checksum session cache caches aged files and still detects tampering
    models = tmp_path / "models_cache"
    ndir = models / "nllb200"
    ndir.mkdir(parents=True)
    files = {
        "model.bin": b"fake-int8-model",
        "config.json": b"{}",
        "shared_vocabulary.txt": b"<s>\n</s>\n",
        "sentencepiece.bpe.model": b"sp-model",
    }
    checksums: dict[str, dict[str, object]] = {}
    old_ts = time.time() - 60.0
    for fname, content in files.items():
        p = ndir / fname
        p.write_bytes(content)
        os.utime(p, (old_ts, old_ts))
        checksums[f"nllb200/{fname}"] = {
            "sha256": sha256_file(p),
            "size_bytes": len(content),
        }
    cj = models / "checksums.json"
    cj.write_text(json.dumps(checksums), encoding="utf-8")
    os.utime(cj, (old_ts, old_ts))

    verify_nllb_models(models)
    assert models.resolve() in _VERIFIED_MODEL_CACHE
    # Second call uses cache without error
    verify_nllb_models(models)
    # Tampering invalidates cache and raises ChecksumError
    (ndir / "model.bin").write_bytes(b"corrupted")
    with pytest.raises(ChecksumError):
        verify_nllb_models(models)


def test_phase5_cuda_discovery_and_compute_type_selection(tmp_path: Path) -> None:
    from app.core.translator import _candidate_cuda_dll_dirs, _select_ct2_compute_type

    assert _select_ct2_compute_type("cpu") == "int8"
    cuda_ct = _select_ct2_compute_type("cuda")
    assert cuda_ct in ("int8_float16", "int8_float32", "int8", "float16", "default")

    # Optional <models_parent>/cuda directory is discovered when present
    models = tmp_path / "models"
    cuda_dir = tmp_path / "cuda"
    models.mkdir()
    cuda_dir.mkdir()
    discovered = _candidate_cuda_dll_dirs(models)
    assert cuda_dir.resolve() in discovered


def test_real_nllb_offline_english_kannada_round_trip() -> None:
    if not is_translation_model_available():
        pytest.skip("Optional models/nllb200 pack not installed")
    from app.core.security import install_no_network_guard

    install_no_network_guard()
    verify_nllb_models()
    with NllbTranslator(device_mode="cpu", verify_hashes=True) as translator:
        kn = translator.translate_text(
            "Hello, welcome to Audioworm. This book will be read aloud offline.",
            "en_us",
            "kn",
        )
        assert any(0x0C80 <= ord(ch) <= 0x0CFF for ch in kn)
        back = translator.translate_text(kn, "kn", "en_us")
        assert "audioworm" in back.lower()
        assert "offline" in back.lower()
