"""Tests for security guards, path safety, and checksum verification."""

from __future__ import annotations

import json
import socket
import urllib.request
from pathlib import Path

import pytest

from app.core.security import (
    ChecksumError,
    NetworkBlockedError,
    PathSafetyError,
    install_no_network_guard,
    safe_join,
    verify_checksums,
)


def test_safe_join_valid(tmp_path: Path) -> None:
    resolved = safe_join(tmp_path, "library", "1234", "cover.jpg")
    assert resolved == (tmp_path / "library" / "1234" / "cover.jpg").resolve()


@pytest.mark.parametrize(
    "bad_part",
    [
        "..",
        "../outside",
        "sub/../../outside",
        "C:\\Windows\\System32\\cmd.exe",
        "/etc/passwd",
        "\\escaped",
    ],
)
def test_safe_join_rejects_traversal_and_absolute(tmp_path: Path, bad_part: str) -> None:
    with pytest.raises(PathSafetyError):
        safe_join(tmp_path, bad_part)


def test_verify_checksums_detects_mismatch(tmp_path: Path) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"original")
    (tmp_path / "checksums.json").write_text(
        json.dumps({"sample.bin": {"sha256": "0" * 64}}),
        encoding="utf-8",
    )
    with pytest.raises(ChecksumError):
        verify_checksums(tmp_path, ["sample.bin"])


def test_no_network_guard_blocks_sockets() -> None:
    install_no_network_guard()

    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.com", 80)

    with pytest.raises(NetworkBlockedError):
        socket.create_connection(("1.1.1.1", 443), timeout=1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(NetworkBlockedError):
            sock.connect(("1.1.1.1", 80))
    finally:
        sock.close()

    with pytest.raises(NetworkBlockedError):
        urllib.request.urlopen("https://example.com", timeout=1)


def test_epub_parse_xml_blocks_bomless_entities_and_deep_nesting() -> None:
    from app.core.epub_import import EpubImportError, _parse_xml

    # Valid EPUB 2 PUBLIC DOCTYPE with no internal subset remains supported
    ncx = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
        b'"http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">'
        b'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/">'
        b"<docTitle><text>Book</text></docTitle></ncx>"
    )
    root = _parse_xml(ncx)
    assert root.tag.endswith("}ncx")

    # BOM-less UTF-16LE entity declaration must be blocked
    bomless_u16 = (
        '<?xml version="1.0" encoding="UTF-16LE"?>'
        '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'
    ).encode("utf-16-le")
    with pytest.raises(EpubImportError):
        _parse_xml(bomless_u16)

    # Excessively deep XML nesting must be rejected
    nested = b"<a>" * 150 + b"x" + b"</a>" * 150
    with pytest.raises(EpubImportError):
        _parse_xml(nested)


def test_pronunciation_regex_hardening() -> None:
    from app.core.pronunciation import (
        PronunciationRule,
        PronunciationRuleError,
        apply_pronunciation_rules,
        validate_rule,
    )

    for bad_pat in ("((a){2,}){2,}", "(a+){1,5}", "((a)+)+", "(a|aa)+"):
        with pytest.raises(PronunciationRuleError):
            validate_rule(PronunciationRule(bad_pat, "x", match_type="regex"))

    # Benign non-nested alternation and simple groups remain allowed
    validate_rule(
        PronunciationRule(r"(?:Mr|Mrs)\.?\s+(\w+)", r"Mister \1", match_type="regex")
    )

    # Excessive backreferences rejected
    with pytest.raises(PronunciationRuleError):
        validate_rule(PronunciationRule(r"(a)", r"\1\1\1\1\1", match_type="regex"))

    # Incremental output cap prevents runaway expansion from chained backrefs
    rule = PronunciationRule(r"(\w+)", r"\1\1\1\1", match_type="regex")
    with pytest.raises(PronunciationRuleError):
        apply_pronunciation_rules("word " * 1000, [rule, rule])


def test_storage_rebase_rejects_traversal_and_prefix_escape(tmp_path: Path) -> None:
    from app.core.storage import BookStorage, ChapterInput

    root = tmp_path / "data"
    sibling = tmp_path / "data_evil"
    sibling.mkdir(parents=True)
    evil_file = sibling / "evil.mp3"
    evil_file.write_bytes(b"evil")
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"out")

    store = BookStorage(root)
    book_id = store.create_book(
        "Test", "Auth", 1, [ChapterInput("Ch 1", "Hello world.", 2)]
    )
    evil_rel = str(tmp_path / "library" / ".." / ".." / "outside.mp3")
    with store._connect() as conn:
        conn.execute(
            "UPDATE chapters SET audio_path = ? WHERE book_id = ?",
            (evil_rel, book_id),
        )
    store._rebase_legacy_audio_paths()
    ch = store.get_chapters(book_id)[0]
    assert ch["audio_path"] == evil_rel
    store.close()


def test_tinted_icon_cache_avoids_shared_temp_and_validates_inputs(
    tmp_path: Path, monkeypatch
) -> None:
    from app.ui import theme

    monkeypatch.setattr("app.core.paths.default_data_dir", lambda: tmp_path)
    assert theme._tinted_icon_qss_url("../evil", "#ffffff") == ""
    url = theme._tinted_icon_qss_url("check", "#112233", stroke_width="2.5")
    assert url
    out_path = Path(url)
    assert out_path.parent.resolve() == (tmp_path / "cache" / "icons").resolve()

    # Tampered cached SVG must be overwritten cleanly rather than reused blindly
    out_path.write_text("<svg>tampered</svg>", encoding="utf-8")
    url2 = theme._tinted_icon_qss_url("check", "#112233", stroke_width="2.5")
    assert "tampered" not in Path(url2).read_text(encoding="utf-8")


def test_cuda_authenticode_verifier_fails_closed(tmp_path: Path) -> None:
    import sys

    from app.core.translator import _load_verified_cuda_dlls, _verify_authenticode_signer

    if sys.platform != "win32":
        pytest.skip("Windows-only Authenticode test")

    fake_dir = tmp_path / "cuda"
    fake_dir.mkdir()
    for name in ("cublas64_12.dll", "cublasLt64_12.dll", "cudart64_12.dll"):
        (fake_dir / name).write_bytes(b"MZfake")
    assert (
        _verify_authenticode_signer(fake_dir / "cublas64_12.dll", "NVIDIA Corporation")
        is False
    )
    ok, reason = _load_verified_cuda_dlls([fake_dir])
    assert ok is False
    assert "failed NVIDIA Authenticode verification" in reason


def test_audio_store_format_allowlist_and_model_prep_url_guard() -> None:
    from app.core.audio_store import _soundfile_format_for_path, preferred_audio_format
    from scripts.prepare_nllb_model import _validate_download_url

    assert _soundfile_format_for_path(Path("out.aiff")) == preferred_audio_format()
    assert _soundfile_format_for_path(Path("out.caf")) == preferred_audio_format()
    assert _soundfile_format_for_path(Path("out.wav")) == "WAV"

    _validate_download_url("https://huggingface.co/JustFrederik/repo/resolve/abc/model.bin")
    for bad_url in (
        "http://huggingface.co/file",
        "file:///C:/Windows/win.ini",
        "https://evil.example/model.bin",
    ):
        with pytest.raises(ValueError):
            _validate_download_url(bad_url)


def test_list_books_escapes_like_wildcards(tmp_path: Path) -> None:
    from app.core.storage import BookStorage, ChapterInput

    store = BookStorage(tmp_path)
    store.create_book("Normal Book", "Alice", 1, [ChapterInput("Ch 1", "Hi.", 1)])
    store.create_book("100% Real_Book", "Bob", 1, [ChapterInput("Ch 1", "Hi.", 1)])
    assert [b["title"] for b in store.list_books(search="%")] == ["100% Real_Book"]
    assert [b["title"] for b in store.list_books(search="_")] == ["100% Real_Book"]
    store.close()


def test_metadata_labels_use_plain_text_format(tmp_path: Path) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from app.core.player_controller import PlayerController
    from app.core.storage import BookStorage
    from app.ui.book_page import BookPage
    from app.ui.library_view import BookCard
    from app.ui.player_bar import PlayerBar
    from app.ui.theme import resolve_tokens

    _app = QApplication.instance() or QApplication([])
    del _app
    tokens = resolve_tokens("dark")
    store = BookStorage(tmp_path)
    bp = BookPage(store, tokens)
    assert bp.title_lbl.textFormat() == Qt.TextFormat.PlainText
    assert bp.author_lbl.textFormat() == Qt.TextFormat.PlainText

    ctrl = PlayerController(store)
    pb = PlayerBar(store, ctrl, tokens)
    assert pb.title_lbl.textFormat() == Qt.TextFormat.PlainText
    assert pb.chapter_lbl.textFormat() == Qt.TextFormat.PlainText

    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QLabel

    card = BookCard(
        {
            "id": "00000000-0000-4000-8000-000000000001",
            "title": '<img src="x"><b>Fake</b>',
            "author": "<b>Auth</b>",
            "total_chapters": 1,
            "ready_chapters": 0,
            "total_duration_ms": 0,
            "completed_duration_ms": 0,
            "position_ms": 0,
            "cover_exists": False,
        },
        QPixmap(160, 160),
        tokens,
    )

    texts = {lbl.textFormat() for lbl in card.findChildren(QLabel) if "<" in lbl.text()}
    assert texts == {Qt.TextFormat.PlainText}
    ctrl.shutdown()
    bp.close()
    pb.close()
    card.close()
    store.close()
