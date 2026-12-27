"""Tests for isolated EPUB import, TOC/fragment splitting, security guards, and UI flow."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from app.core import epub_import
from app.core.epub_import import EpubImportError, ExtractedEpub, extract_epub_isolated
from app.core.languages import language_from_bcp47
from app.core.player_controller import PlayerController
from app.core.storage import BookStorage
from app.ui.add_book_dialog import AddBookDialog
from app.ui.edit_book_dialog import EditBookDialog
from app.ui.reader_view import ReaderView
from app.ui.theme import resolve_tokens


def _get_app() -> QApplication:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app
    return QApplication([])


def _png_bytes(color: tuple[int, int, int] = (40, 130, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 180), color).save(buf, format="PNG")
    return buf.getvalue()


def _write_zip(out_path: Path, files: dict[str, bytes | str]) -> None:
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)


def _container_xml(opf_path: str = "OEBPS/content.opf") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        f'<rootfiles><rootfile full-path="{opf_path}" '
        'media-type="application/oebps-package+xml"/></rootfiles>'
        "</container>"
    )


def test_bcp47_language_mapping() -> None:
    assert language_from_bcp47("en") == "en_us"
    assert language_from_bcp47("en-GB") == "en_gb"
    assert language_from_bcp47("en-AU") == "en_us"
    assert language_from_bcp47("fr-CA") == "fr_fr"
    assert language_from_bcp47("zh-Hans-CN") == "cmn"
    assert language_from_bcp47("kan") == "kn"
    assert language_from_bcp47("hin") == "hi"
    assert language_from_bcp47("xx-unknown") is None
    assert language_from_bcp47("") is None


def test_extract_epub3_with_nav_cover_ruby_and_hidden_elements(tmp_path: Path) -> None:
    epub_path = tmp_path / "sample3.epub"
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Les Misérables</dc:title>
    <dc:creator>Victor Hugo</dc:creator>
    <dc:language>fr-FR</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="cov" href="images/cover.png" media-type="image/png" properties="cover-image"/>
    <item id="c1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="nav" linear="no"/>
    <itemref idref="c1"/>
    <itemref idref="c2"/>
  </spine>
</package>"""
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<body>
  <nav epub:type="toc">
    <ol>
      <li><a href="text/ch1.xhtml">Chapitre Un</a></li>
      <li><a href="text/ch2.xhtml">Chapitre Deux</a></li>
    </ol>
  </nav>
</body>
</html>"""
    ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Ignored Head</title><style>p { color: red; }</style></head>
<body>
  <h1>Chapitre Un</h1>
  <p>Jean Valjean <ruby>東京<rt>とうきょう</rt></ruby> marchait dans la rue.</p>
  <p hidden="hidden">Should not appear.</p>
  <p style="display: none">Also hidden.</p>
</body>
</html>"""
    ch2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<body>
  <p>Le soleil se lève sur la ville silencieuse et paisible.</p>
</body>
</html>"""
    _write_zip(
        epub_path,
        {
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": _container_xml("OEBPS/content.opf"),
            "OEBPS/content.opf": opf,
            "OEBPS/nav.xhtml": nav,
            "OEBPS/images/cover.png": _png_bytes(),
            "OEBPS/text/ch1.xhtml": ch1,
            "OEBPS/text/ch2.xhtml": ch2,
        },
    )

    extracted = extract_epub_isolated(epub_path)
    assert isinstance(extracted, ExtractedEpub)
    assert extracted.title == "Les Misérables"
    assert extracted.author == "Victor Hugo"
    assert extracted.language == "fr_fr"
    assert extracted.cover_bytes is not None
    assert [c.title for c in extracted.chapters] == ["Chapitre Un", "Chapitre Deux"]
    assert "とうきょう" not in extracted.chapters[0].text
    assert "Should not appear" not in extracted.chapters[0].text
    assert "Also hidden" not in extracted.chapters[0].text
    assert "Ignored Head" not in extracted.chapters[0].text
    assert "Jean Valjean 東京 marchait dans la rue." in extracted.chapters[0].text


def test_extract_epub2_ncx_fragments_and_split_spine(tmp_path: Path) -> None:
    epub_path = tmp_path / "sample2.epub"
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Multi-Pattern Book</dc:title>
    <dc:creator>Ada Lovelace</dc:creator>
    <dc:language>en-GB</dc:language>
    <meta name="cover" content="cover-img"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cover-img" href="cover.png" media-type="image/png"/>
    <item id="copy" href="copyright.html" media-type="application/xhtml+xml"/>
    <item id="part1" href="part1.html" media-type="application/xhtml+xml"/>
    <item id="part2a" href="part2a.html" media-type="application/xhtml+xml"/>
    <item id="part2b" href="part2b.html" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="copy"/>
    <itemref idref="part1"/>
    <itemref idref="part2a"/>
    <itemref idref="part2b"/>
  </spine>
</package>"""
    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="np0"><navLabel><text>Copyright</text></navLabel><content src="copyright.html"/></navPoint>
    <navPoint id="np1"><navLabel><text>One: Dawn</text></navLabel><content src="part1.html#ch1"/></navPoint>
    <navPoint id="np2"><navLabel><text>Two: Noon</text></navLabel><content src="part1.html#ch2"/></navPoint>
    <navPoint id="np3"><navLabel><text>Three: Dusk</text></navLabel><content src="part2a.html"/></navPoint>
  </navMap>
</ncx>"""
    copy_html = "<html><body><p>Copyright 2026. ISBN 978-0-00-000000-0. All rights reserved.</p></body></html>"
    part1 = """<html><body>
      <h2 id="ch1">One: Dawn</h2>
      <p>The morning sky cleared over the harbor and ships departed slowly.</p>
      <h2 id="ch2">Two: Noon</h2>
      <p>By midday the harbor bells rang across the busy stone square.</p>
    </body></html>"""
    part2a = "<html><body><p>Evening settled over the cliffs.</p></body></html>"
    part2b = (
        "<html><body><p>Continuation of chapter three after split file.</p></body></html>"
    )

    _write_zip(
        epub_path,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "content.opf": opf,
            "toc.ncx": ncx,
            "cover.png": _png_bytes((10, 20, 30)),
            "copyright.html": copy_html,
            "part1.html": part1,
            "part2a.html": part2a,
            "part2b.html": part2b,
        },
    )

    extracted = extract_epub_isolated(epub_path)
    assert extracted.language == "en_gb"
    assert extracted.cover_bytes is not None
    assert [c.title for c in extracted.chapters] == [
        "One: Dawn",
        "Two: Noon",
        "Three: Dusk",
    ]
    assert "harbor bells" not in extracted.chapters[0].text
    assert "harbor bells" in extracted.chapters[1].text
    assert "Continuation of chapter three" in extracted.chapters[2].text


def test_epub_allows_font_obfuscation_but_rejects_drm(tmp_path: Path) -> None:
    base_opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Font Book</dc:title>
  </metadata>
  <manifest>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""
    body_html = (
        "<html><body><h1>Chapter 1</h1>"
        "<p>Long enough narrative paragraph for readability and text extraction checks.</p>"
        "</body></html>"
    )

    # 1. Font obfuscation only -> MUST succeed
    obf_path = tmp_path / "font_obf.epub"
    enc_fonts = """<?xml version="1.0" encoding="utf-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:CipherData><enc:CipherReference URI="fonts/BookFont.woff2"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
    _write_zip(
        obf_path,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "META-INF/encryption.xml": enc_fonts,
            "content.opf": base_opf,
            "ch1.xhtml": body_html,
        },
    )
    res = extract_epub_isolated(obf_path)
    assert res.title == "Font Book"
    assert len(res.chapters) == 1

    # 2. Content encryption -> MUST reject as encrypted
    drm_path = tmp_path / "drm.epub"
    enc_drm = """<?xml version="1.0" encoding="utf-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:CipherData><enc:CipherReference URI="ch1.xhtml"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>"""
    _write_zip(
        drm_path,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "META-INF/encryption.xml": enc_drm,
            "content.opf": base_opf,
            "ch1.xhtml": body_html,
        },
    )
    with pytest.raises(EpubImportError) as exc_info:
        extract_epub_isolated(drm_path)
    assert exc_info.value.code == "encrypted"


def test_epub_security_and_error_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_ext = tmp_path / "book.txt"
    bad_ext.write_text("hello", encoding="utf-8")
    with pytest.raises(EpubImportError) as exc:
        extract_epub_isolated(bad_ext)
    assert exc.value.code == "not_an_epub"

    bad_magic = tmp_path / "fake.epub"
    bad_magic.write_bytes(b"NOTAZIP12345")
    with pytest.raises(EpubImportError) as exc2:
        extract_epub_isolated(bad_magic)
    assert exc2.value.code == "invalid_magic"

    zip_slip = tmp_path / "slip.epub"
    _write_zip(
        zip_slip,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "../evil.txt": "boom",
        },
    )
    with pytest.raises(EpubImportError) as exc3:
        extract_epub_isolated(zip_slip)
    assert exc3.value.code == "corrupt"

    entity_bomb = tmp_path / "bomb.epub"
    _write_zip(
        entity_bomb,
        {
            "META-INF/container.xml": '<!DOCTYPE a [<!ENTITY x "y">]><container/>',
        },
    )
    with pytest.raises(EpubImportError) as exc4:
        extract_epub_isolated(entity_bomb)
    assert exc4.value.code == "corrupt"

    empty_text = tmp_path / "images_only.epub"
    _write_zip(
        empty_text,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "content.opf": (
                '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                '<spine><itemref idref="c1"/></spine></package>'
            ),
            "c1.xhtml": '<html><body><img src="page.png"/></body></html>',
        },
    )
    with pytest.raises(EpubImportError) as exc5:
        extract_epub_isolated(empty_text)
    assert exc5.value.code == "no_text"

    # Entry size cap in synchronous parser check
    monkeypatch.setattr(epub_import, "MAX_EPUB_ENTRY_BYTES", 200)
    big_entry = tmp_path / "big_entry.epub"
    _write_zip(
        big_entry,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "content.opf": (
                '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
                '<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                '<spine><itemref idref="c1"/></spine></package>'
            ),
            "c1.xhtml": "<html><body><p>" + ("word " * 200) + "</p></body></html>",
        },
    )
    with pytest.raises(EpubImportError) as exc6:
        epub_import._parse_epub_sync(big_entry)
    assert exc6.value.code == "too_large"


def test_epub_end_to_end_ui_storage_reader_and_translation(tmp_path: Path) -> None:
    _get_app()
    epub_path = tmp_path / "french.epub"
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Le Petit Prince</dc:title>
    <dc:creator>Antoine de Saint-Exupéry</dc:creator>
    <dc:language>fr</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""
    nav = """<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<body><nav epub:type="toc"><ol><li><a href="c1.xhtml">Chapitre 1</a></li></ol></nav></body></html>"""
    c1 = (
        "<html xmlns='http://www.w3.org/1999/xhtml'><body>"
        "<p>Lorsque j'avais six ans j'ai vu, une fois, une magnifique image dans un livre.</p>"
        "</body></html>"
    )
    _write_zip(
        epub_path,
        {
            "META-INF/container.xml": _container_xml("content.opf"),
            "content.opf": opf,
            "nav.xhtml": nav,
            "c1.xhtml": c1,
        },
    )

    extracted = extract_epub_isolated(epub_path)
    store = BookStorage(tmp_path / "data")
    tokens = resolve_tokens("dark")

    dlg = AddBookDialog(store, tokens, models_ok=True)
    dlg._on_epub_extract_ok(extracted)
    assert dlg.stack.currentIndex() == 1
    assert dlg.title_input.text() == "Le Petit Prince"

    dlg._go_next()
    assert dlg.stack.currentIndex() == 2
    assert dlg.voice_selector.selected_language() == "fr_fr"

    saved_ids: list[str] = []
    dlg.book_saved.connect(lambda bid, _sg, _v, _sp: saved_ids.append(bid))
    dlg._save_book(start_generation=False)
    assert len(saved_ids) == 1

    book_id = saved_ids[0]
    book = store.get_book(book_id)
    assert book is not None
    assert book["source_type"] == "epub_tts"
    assert book["source_format"] == "epub"
    assert book["language"] == "fr_fr"
    assert book["has_text"] is True

    # EditBookDialog shows EPUB source label
    edit_dlg = EditBookDialog(store, book_id, tokens)
    edit_dlg.reject()

    # ReaderView opens EPUB book cleanly
    player = PlayerController(store)
    reader = ReaderView(store, player, tokens)
    reader.refresh_shelf()
    assert any(b["id"] == book_id for b in reader._shelf_books)
    reader.open_book(book_id)
    assert reader.stack.currentWidget() is reader.canvas
    assert "magnifique image" in reader.text_edit.toPlainText()

    # Translation job can be queued against the imported EPUB
    tid = store.create_or_get_translation(book_id, "fr_fr", "en_us")
    assert tid > 0
