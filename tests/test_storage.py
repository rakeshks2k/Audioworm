"""Tests for SQLite storage, path safety, disk usage, and deletion."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.core.pronunciation import PronunciationRule
from app.core.storage import (
    CURRENT_SCHEMA_VERSION,
    BookStorage,
    ChapterInput,
    ImportedAudioChapterInput,
    validate_uuid,
)


def test_create_list_delete_book(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    chapters = [
        ChapterInput(title="Chapter 1", text="Hello world.", word_count=2),
        ChapterInput(title="Chapter 2", text="Second part here.", word_count=3),
    ]
    book_id = store.create_book(
        title="The Little Test",
        author="A. Writer",
        page_count=12,
        chapters=chapters,
    )

    books = store.list_books()
    assert len(books) == 1
    assert books[0]["id"] == book_id
    assert books[0]["total_chapters"] == 2
    assert books[0]["total_words"] == 5

    loaded_chapters = store.get_chapters(book_id, include_text=True)
    assert [c["title"] for c in loaded_chapters] == ["Chapter 1", "Chapter 2"]
    assert loaded_chapters[0]["text"] == "Hello world."

    # Write dummy cover and audio file to verify disk accounting and deletion
    cover = store.cover_path(book_id)
    cover.write_bytes(b"jpegdata")
    audio = store.chapter_audio_path(book_id, 0)
    audio.write_bytes(b"mp3bytes" * 100)
    assert store.library_disk_usage_bytes() >= 808

    store.delete_book(book_id)
    assert store.list_books() == []
    assert not store.book_dir(book_id).exists()
    assert store.library_disk_usage_bytes() == 0


def test_sql_injection_is_inert(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    evil_title = "Book'); DROP TABLE books; --"
    book_id = store.create_book(
        title=evil_title,
        author="Evil",
        page_count=1,
        chapters=[ChapterInput(title="Part 1", text="Safe text", word_count=2)],
    )
    rows = store.list_books(search="DROP TABLE")
    assert len(rows) == 1
    assert rows[0]["id"] == book_id


def test_book_dir_rejects_non_uuid(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    with pytest.raises(ValueError):
        store.book_dir("../outside")
    with pytest.raises(ValueError):
        store.chapter_audio_path("12345678-1234-5678-1234-567812345678", -1)


def test_settings_round_trip(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    assert store.get_setting("theme", "system") == "system"
    store.set_setting("theme", "dark")
    assert store.get_setting("theme", "system") == "dark"


def test_logs_never_contain_book_text(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    secret_phrase = "SECRET_BOOK_CONTENT_NEVER_LOGGED"
    store.create_book(
        title="Secret Book",
        author="Anon",
        page_count=1,
        chapters=[ChapterInput(title="Ch 1", text=secret_phrase, word_count=1)],
    )
    log_text = (store.logs_dir / "app.log").read_text(encoding="utf-8")
    assert secret_phrase not in log_text


def test_v3_to_v4_migration_upgrades_to_zonos3(tmp_path: Path) -> None:
    db_path = tmp_path / "audioworm.db"
    legacy_id = validate_uuid("12345678-1234-5678-1234-567812345678")
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (3)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        conn.execute(
            """
            INSERT INTO books (
                id, title, author, page_count, voice, speed,
                created_at, last_played_at, position_ms, current_chapter, status
            ) VALUES (?, 'Legacy Book', 'Author', 5, 'zonos_savannah', 1.0, '2026-01-01T00:00:00Z', '', 0, 0, 'ready')
            """,
            (legacy_id,),
        )

    store = BookStorage(tmp_path)
    assert CURRENT_SCHEMA_VERSION >= 8
    migrated = store.get_book(legacy_id)
    assert migrated is not None
    assert migrated["engine"] == "zonos3"
    assert migrated["device_mode"] == "auto"
    assert migrated["language"] == "en_us"
    assert migrated["accent"] == "auto"
    assert migrated["emotion"] == "neutral"
    assert migrated["source_type"] == "pdf_tts"


def test_book_voice_style_pronunciation_and_settings(tmp_path: Path) -> None:
    store = BookStorage(tmp_path)
    assert store.get_default_engine() == "zonos3"
    assert store.get_device_mode() == "auto"
    store.set_default_engine("zonos3")
    store.set_device_mode("gpu")
    assert store.get_default_engine() == "zonos3"
    assert store.get_device_mode() == "gpu"

    book_id = store.create_book(
        title="Expressive Tale",
        author="Writer",
        page_count=10,
        chapters=[ChapterInput("Ch 1", "Dr. Elena saw Hermione.", 4)],
        voice="zonos_savannah",
        speed=1.15,
        engine="zonos3",
        device_mode="gpu",
        accent="british",
        accent_strength=1.25,
        emotion="warm",
        emotion_strength=1.1,
        pitch=-0.3,
        expressiveness=1.4,
    )
    book = store.get_book(book_id)
    assert book is not None
    assert book["engine"] == "zonos3"
    assert book["accent"] == "british"
    assert book["accent_strength"] == pytest.approx(1.25)
    assert book["emotion"] == "warm"
    assert book["pitch"] == pytest.approx(-0.3)

    store.update_book_voice_style(
        book_id, accent="indian", emotion="dramatic", expressiveness=2.0
    )
    updated = store.get_book(book_id)
    assert updated is not None
    assert updated["accent"] == "indian"
    assert updated["emotion"] == "dramatic"
    assert updated["expressiveness"] == pytest.approx(2.0)

    # Global + book pronunciation rules CRUD + precedence
    gid = store.add_pronunciation_rule(PronunciationRule("SQL", "S Q L"))
    bid = store.add_pronunciation_rule(PronunciationRule("SQL", "sequel"), book_id=book_id)
    assert gid > 0 and bid > 0
    effective = store.get_effective_pronunciation_rules(book_id)
    assert [r.replacement for r in effective if r.pattern == "SQL"] == ["sequel"]

    store.update_pronunciation_rule(
        bid, PronunciationRule("SQL", "see-kwel", notes="Database term")
    )
    rows = store.list_pronunciation_rules(book_id, include_global=False)
    assert len(rows) == 1 and rows[0]["replacement"] == "see-kwel"

    store.delete_book(book_id)
    assert store.list_pronunciation_rules(include_global=True)  # global kept
    store.delete_pronunciation_rule(gid)
    assert store.list_pronunciation_rules(include_global=True) == []


def test_v4_to_v5_migration_and_imported_audiobook_crud(tmp_path: Path) -> None:
    v4_root = tmp_path / "v4_upgrade"
    v4_root.mkdir(parents=True)
    db_path = v4_root / "audioworm.db"
    v4_id = validate_uuid("87654321-4321-8765-4321-876543218765")
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (4)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        BookStorage._migrate_v4(conn)
        conn.execute(
            """
            INSERT INTO books (
                id, title, author, page_count, voice, speed,
                created_at, last_played_at, position_ms, current_chapter, status
            ) VALUES (?, 'V4 Zonos Book', 'Author', 8, 'zonos_savannah', 1.0,
                      '2026-02-01T00:00:00Z', '', 0, 0, 'ready')
            """,
            (v4_id,),
        )
        conn.execute(
            """
            INSERT INTO chapters (book_id, idx, title, text, word_count, audio_path, duration_ms, status)
            VALUES (?, 0, 'Intro', 'Hello', 1, '', 1200, 'ready')
            """,
            (v4_id,),
        )

    store = BookStorage(v4_root)
    migrated = store.get_book(v4_id)
    assert migrated is not None
    assert migrated["source_type"] == "pdf_tts"
    assert migrated["source_format"] == ""
    migrated_chs = store.get_chapters(v4_id)
    assert migrated_chs[0]["audio_start_ms"] == 0

    # Create an imported multi-chapter M4B inside its own validated library folder
    import_id = validate_uuid("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
    store.ensure_book_dirs(import_id)
    m4b_dest = store.chapter_audio_path(import_id, 0, "m4b")
    m4b_dest.write_bytes(b"fake-m4b-container-bytes")

    outside_file = tmp_path / "escape.m4b"
    outside_file.write_bytes(b"outside")
    with pytest.raises(ValueError):
        store.create_imported_audiobook(
            title="Bad Book",
            author="",
            source_format="m4b",
            chapters=[ImportedAudioChapterInput("Ch 1", outside_file, 0, 1000)],
            book_id=import_id,
        )

    saved_id = store.create_imported_audiobook(
        title="Distant Shores",
        author="A. Reader",
        source_format="m4b",
        chapters=[
            ImportedAudioChapterInput("Prologue", m4b_dest, 0, 3000),
            ImportedAudioChapterInput("Chapter One", m4b_dest, 3000, 4500),
        ],
        book_id=import_id,
    )
    assert saved_id == import_id
    book = store.get_book(saved_id)
    assert book is not None
    assert book["source_type"] == "imported_audio"
    assert book["source_format"] == "m4b"
    assert book["status"] == "ready"
    assert book["total_duration_ms"] == 7500

    chs = store.get_chapters(saved_id)
    assert [(c["title"], c["audio_start_ms"], c["duration_ms"]) for c in chs] == [
        ("Prologue", 0, 3000),
        ("Chapter One", 3000, 4500),
    ]

    export_dir = tmp_path / "exported"
    exported = store.export_chapters(saved_id, export_dir)
    assert len(exported) == 1
    assert exported[0].name == "Distant Shores.m4b"


def test_v5_to_v6_cast_style_migration(tmp_path: Path) -> None:
    v5_root = tmp_path / "v5_upgrade"
    v5_root.mkdir(parents=True)
    db_path = v5_root / "audioworm.db"
    bid = validate_uuid("12121212-3434-4565-8989-121212121212")
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (5)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        BookStorage._migrate_v4(conn)
        BookStorage._migrate_v5(conn)
        conn.execute(
            """
            INSERT INTO books (
                id, title, author, page_count, voice, speed,
                created_at, last_played_at, position_ms, current_chapter, status
            ) VALUES (?, 'V5 Cast Book', 'Author', 4, 'zonos_savannah', 1.0,
                      '2026-03-01T00:00:00Z', '', 0, 0, 'needs_audio')
            """,
            (bid,),
        )
        conn.execute(
            """
            INSERT INTO book_cast (book_id, character_name, gender, voice, line_count)
            VALUES (?, 'Elena', 'Female', 'zonos_imogen', 5)
            """,
            (bid,),
        )

    store = BookStorage(v5_root)
    rows = store.get_book_cast(bid)
    assert len(rows) == 1
    assert rows[0]["character_name"] == "Elena"
    assert rows[0]["accent"] == "auto"
    assert rows[0]["emotion"] == "neutral"
    assert rows[0]["pitch"] == 0.0

    store.save_book_cast(
        bid,
        "fiction",
        True,
        [("Elena", "Female", "zonos_imogen", 5, "british", "calm", 0.2)],
    )
    updated = store.get_book_cast(bid)
    assert updated[0]["accent"] == "british"
    assert updated[0]["emotion"] == "calm"
    assert updated[0]["pitch"] == 0.2
