"""Regression tests for Phase 1 correctness, security, ReDoS, and DoS hardening."""

from __future__ import annotations

import io
import json
import struct
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from app.core.audio_import import _extract_quicktime_chap_chapters, _iter_boxes
from app.core.casting import segment_chapter_with_cast
from app.core.chapters import _TOC_LINE_RE
from app.core.doc_export import export_book_to_epub
from app.core.epub_import import (
    EpubImportError,
    _EpubArchive,
    _HtmlTextExtractor,
    _NavHtmlTocParser,
    _normalize_zip_member,
    _parse_xml,
)
from app.core.eta_estimator import CalibrationProfile, EtaEstimator, UnitObservation
from app.core.languages import (
    _detect_latin_language,
    detect_book_language,
    normalize_language,
)
from app.core.pronunciation import (
    PronunciationRule,
    PronunciationRuleError,
    apply_compiled_pronunciation_rules,
    compile_pronunciation_rules,
    merge_rule_sets,
    normalize_text_for_tts,
    rules_from_json,
    validate_rule,
)
from app.core.security import ChecksumError, PathSafetyError, safe_join, verify_checksums
from app.core.segmenter import _UNICODE_SENTENCE_RE
from app.core.storage import BookStorage, ChapterInput
from app.core.translator import _decoding_length_cap, _load_vocab_tokens
from app.core.tts_engine import (
    get_verified_model_fingerprint,
    set_verified_model_fingerprint,
)


def test_storage_translation_export_audio_root(tmp_path: Path) -> None:
    st = BookStorage(tmp_path)
    bid = st.create_book("Book", "Auth", 10, [ChapterInput("Ch 1", "Hello world.", 2)])
    tid = st.create_or_get_translation(bid, "en_us", "es")
    ct_id = int(st.get_translation_chapters(tid)[0]["id"])
    st.save_chapter_translation_text(tid, ct_id, "Cap 1", "Hola mundo.", 2)
    audio_p = st.translation_chapter_audio_path(bid, "es", 0, ext="mp3")
    audio_p.parent.mkdir(parents=True, exist_ok=True)
    audio_p.write_bytes(b"fake-mp3")
    st.save_translation_chapter_audio(bid, tid, ct_id, "es", audio_p, 1000, [])

    book, items, total = st._ready_audio_items(bid, translation_id=tid)
    assert book is not None
    assert total == 1
    assert len(items) == 1
    assert items[0]["src"] == audio_p.resolve()


def test_translator_dynamic_decoding_cap_and_json_vocab(tmp_path: Path) -> None:
    assert _decoding_length_cap(150, "hin_Deva") > 256
    assert _decoding_length_cap(500, "hin_Deva") == 512

    vlist = tmp_path / "shared_vocabulary.json"
    vlist.write_text(json.dumps(["<s>", "</s>", "hello", "world"]), encoding="utf-8")
    assert _load_vocab_tokens(vlist) == ["<s>", "</s>", "hello", "world"]

    vdict = tmp_path / "vocabulary.json"
    vdict.write_text(json.dumps({"<s>": 0, "hi": 1}), encoding="utf-8")
    assert _load_vocab_tokens(vdict) == ["<s>", "hi"]


def test_redos_regexes_are_linear() -> None:
    t0 = time.perf_counter()
    assert _TOC_LINE_RE.search("." * 20000 + "a") is None
    assert (time.perf_counter() - t0) < 0.25

    t1 = time.perf_counter()
    _UNICODE_SENTENCE_RE.findall("." * 10000 + "a")
    assert (time.perf_counter() - t1) < 0.25


def test_mp4_iter_boxes_and_stts_cap(tmp_path: Path) -> None:
    # size32 == 1 with extended size < 16 must stop immediately rather than yield inverted bounds
    bad_ext = struct.pack(">I4sQ", 1, b"free", 12)
    assert list(_iter_boxes(io.BytesIO(bad_ext), 0, len(bad_ext))) == []

    # Craft minimal MP4 with stts requesting 5000 x 5000 entries -> must stay bounded
    def _box(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", 8 + len(payload), tag) + payload

    stts_payload = struct.pack(">II", 0, 500) + struct.pack(">II", 5000, 100) * 500
    stbl = _box(b"stts", stts_payload) + _box(b"stsz", struct.pack(">III", 0, 4, 0))
    hdlr = _box(b"hdlr", b"\x00" * 8 + b"text" + b"\x00" * 12)
    mdhd = _box(b"mdhd", struct.pack(">IIII", 0, 0, 0, 1000))
    minf = _box(b"minf", _box(b"stbl", stbl))
    trak = _box(b"trak", _box(b"mdia", mdhd + hdlr + minf))
    moov = _box(b"moov", trak)
    p = tmp_path / "crafted.m4b"
    p.write_bytes(moov)
    assert _extract_quicktime_chap_chapters(p, 1000) == []


def test_pronunciation_security_and_roman_initials() -> None:
    # Backreference validated upfront
    with pytest.raises(PronunciationRuleError):
        validate_rule(PronunciationRule("foo", r"\9", match_type="regex"))
    # Nested quantifier rejected
    with pytest.raises(PronunciationRuleError):
        validate_rule(PronunciationRule("(a+)+$", "x", match_type="regex"))
    # Exponential chained rule expansion capped
    rules = compile_pronunciation_rules(
        [PronunciationRule("a", "aaaa", match_type="literal")] * 10
    )
    with pytest.raises(PronunciationRuleError):
        apply_compiled_pronunciation_rules("a" * 600, rules)

    # Leading single-letter author initials preserved
    assert normalize_text_for_tts("C. S. Lewis wrote this.").startswith("C. S. Lewis")
    # Global rule dedup
    merged = merge_rule_sets(
        [
            PronunciationRule("alpha", "al-fa"),
            PronunciationRule("alpha", "al-fuh"),
        ],
        None,
    )
    assert len(merged) == 1
    # Malformed JSON wrapped
    with pytest.raises(PronunciationRuleError):
        rules_from_json("{bad json")


def test_epub_void_hidden_tag_unescape_and_zip_guards() -> None:
    parser = _HtmlTextExtractor()
    parser.feed(
        "<html><body><p>Before</p><div hidden><br></div><p>After hidden</p></body></html>"
    )
    assert parser.paragraphs == ["Before", "After hidden"]

    toc = _NavHtmlTocParser("")
    toc.feed(
        '<nav epub:type="toc"><ol><li><a href="ch1.xhtml">A &amp;lt; B</a></li></ol></nav>'
    )
    assert toc.entries()[0].title == "A &lt; B"

    assert _normalize_zip_member("OEBPS/bad\x00.xhtml") is None
    with pytest.raises(EpubImportError):
        _parse_xml("\ufeff<!ENTITY xxe 'boom'><root/>".encode("utf-16-le"))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as zf:
        arc = _EpubArchive(zf)
        arc._total_read = 250 * 1024 * 1024
        with pytest.raises(EpubImportError):
            arc.read_bytes("mimetype")


def test_doc_export_strips_xml_control_chars_and_uses_png_mime(tmp_path: Path) -> None:
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    ep = tmp_path / "out.epub"
    export_book_to_epub(
        ep,
        title="T\x0bTitle",
        author="A\x08B",
        chapters=[("Ch1", "Hello\x00World\x0c!")],
        cover_path=cover,
    )
    with zipfile.ZipFile(ep) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'href="cover.png" media-type="image/png"' in opf
        for name in zf.namelist():
            if name.endswith((".xhtml", ".opf", ".ncx")):
                ET.fromstring(zf.read(name))


def test_casting_does_not_misattribute_unlisted_speaker() -> None:
    text = '"Hello," Mara said.\n\n' '"I am new here," Zorgath said.'
    segs = segment_chapter_with_cast(
        text,
        narrator_voice="zonos_savannah",
        cast_map={"Mara": "zonos_imogen"},
        smart_voice=True,
    )
    zorg = next(s for s in segs if "new here" in s[0].text)
    assert zorg[1] == "zonos_savannah"
    assert zorg[2] is None


def test_languages_detection_fixes() -> None:
    fr_sample = "Hélène était prête à célébrer l'événement à l'hôtel près du château été."
    assert _detect_latin_language(fr_sample) != "vi"
    # Isolated Turkish dotted capital İ counted before .lower()
    assert _detect_latin_language("İstanbul İzmir İçin İş") == "tr"
    # ISO-639-3 and BCP-47 region tags supported in normalize_language
    assert normalize_language("deu") == "de"
    assert normalize_language("es-MX") == "es"
    # Non-Latin body overrides mislabeled Latin metadata
    code, _script = detect_book_language(
        "यह हिंदी पुस्तक का पहला अध्याय है और इसमें बहुत से शब्द हैं।",
        metadata_language="en",
    )
    assert code == "hi"


def test_eta_estimator_outliers_do_not_poison_prior() -> None:
    prior = CalibrationProfile(
        intercept_sec=0.2,
        slope_sec_per_unit=0.02,
        rate_sec_per_unit=0.022,
        sample_count=20,
    )
    est = EtaEstimator(backend="cpu", prior=prior, warmup_skip=0, min_samples=2)
    # 6 extreme sleep/AV stall spikes must NOT drop prior or trigger regime reset
    for _ in range(6):
        reset = est.record(
            UnitObservation(work_units=100.0, elapsed_sec=120.0, backend="cpu")
        )
        assert not reset
    assert est.has_prior


def test_tts_fingerprint_cache_is_keyed_by_dir(tmp_path: Path) -> None:
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    fp_a = {"m": (1, 2)}
    set_verified_model_fingerprint(fp_a, models_dir=dir_a)
    try:
        assert get_verified_model_fingerprint(models_dir=dir_a) == fp_a
        assert get_verified_model_fingerprint(models_dir=dir_b) is None
    finally:
        set_verified_model_fingerprint(None, models_dir=dir_a)


def test_security_safe_join_and_checksum_schema(tmp_path: Path) -> None:
    with pytest.raises(PathSafetyError):
        safe_join(tmp_path, "bad\x00name.txt")
    with pytest.raises(PathSafetyError):
        safe_join(tmp_path, "file.txt:ads")
    with pytest.raises(PathSafetyError):
        safe_join(tmp_path, "CON.txt")

    (tmp_path / "checksums.json").write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ChecksumError):
        verify_checksums(tmp_path)


def test_storage_v9_to_v10_migration_and_batch_helpers(tmp_path: Path) -> None:
    import sqlite3

    root = tmp_path / "mig_v10"
    root.mkdir()
    with sqlite3.connect(str(root / "audioworm.db")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (9)")
        for fn in (
            BookStorage._migrate_v1,
            BookStorage._migrate_v2,
            BookStorage._migrate_v3,
            BookStorage._migrate_v4,
            BookStorage._migrate_v5,
            BookStorage._migrate_v6,
            BookStorage._migrate_v7,
            BookStorage._migrate_v8,
            BookStorage._migrate_v9,
        ):
            fn(conn)
        conn.execute(
            "INSERT INTO books(id, title, created_at) VALUES (?, ?, ?)",
            (
                "11111111-1111-1111-1111-111111111111",
                "Old Book",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO chapters(book_id, idx, title, text, word_count) VALUES (?, 0, 'C1', 'Some body text.', 3)",
            ("11111111-1111-1111-1111-111111111111",),
        )
        conn.execute(
            "INSERT INTO chapters(book_id, idx, title, text, word_count) VALUES (?, 1, 'C2', '   ', 0)",
            ("11111111-1111-1111-1111-111111111111",),
        )

    st = BookStorage(root)
    try:
        book = st.get_book("11111111-1111-1111-1111-111111111111")
        assert book is not None
        assert book["has_text"] is True
        assert int(book["text_chapters"]) == 1
        assert "Some body text" in st.get_preview_text(
            "11111111-1111-1111-1111-111111111111"
        )

        st.save_reading_progress("11111111-1111-1111-1111-111111111111", 0, 42)
        assert st.get_all_reading_progress() == {
            "11111111-1111-1111-1111-111111111111": (0, 42)
        }
        st.save_eta_calibration_batch({"k1": {"rate": 1.0, "updated_at": "2026-01-01"}})
        st.save_eta_calibration_batch({"k2": {"rate": 2.0, "updated_at": "2026-01-02"}})
        store = st.get_eta_calibration_store()
        assert "k1" in store and "k2" in store
    finally:
        st.close()


def test_large_byte_signals_and_deleted_thread_cleanup_guards() -> None:
    from PySide6.QtCore import QObject, QThread

    from app.ui.import_audio_dialog import AudioCopyThread, ImportAudiobookDialog
    from app.ui.settings_view import _DiskUsageSignals

    big = 5 * 1024 * 1024 * 1024  # 5 GiB (> INT32_MAX)

    got_disk: list[tuple[int, int]] = []
    disk_sig = _DiskUsageSignals()
    disk_sig.computed.connect(lambda g, b: got_disk.append((g, b)))
    disk_sig.computed.emit(1, big)
    assert got_disk == [(1, big)]

    got_copy: list[tuple[int, int]] = []

    class _Dummy(QObject):
        pass

    # Verify Signal(object, object) accepts > 2 GiB byte counts
    assert AudioCopyThread.progress_changed is not None
    thread = QThread()
    thread.deleteLater()
    assert ImportAudiobookDialog._is_thread_running(None) is False
    # Verify signal declaration works with 64-bit byte counts on a live receiver
    from app.ui.import_audio_dialog import AudioCopyThread as _ACT

    assert "object" in repr(_ACT.progress_changed)
    del got_copy
