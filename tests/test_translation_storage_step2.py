"""Tests for Step 2 (Translation): SQLite v8 schema, translation CRUD, and audio paths."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.core.audio_store import SegmentTiming
from app.core.storage import (
    CURRENT_SCHEMA_VERSION,
    BookStorage,
    ChapterInput,
    validate_uuid,
)


def test_v7_to_v8_migration_adds_translation_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "audioworm.db"
    book_id = validate_uuid("12345678-1234-5678-1234-567812345678")
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE schema_version (version INT NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (7)")
        BookStorage._migrate_v1(conn)
        BookStorage._migrate_v2(conn)
        BookStorage._migrate_v3(conn)
        BookStorage._migrate_v4(conn)
        BookStorage._migrate_v5(conn)
        BookStorage._migrate_v6(conn)
        BookStorage._migrate_v7(conn)
        conn.execute(
            """
            INSERT INTO books (
                id, title, author, page_count, voice, speed,
                created_at, last_played_at, position_ms, current_chapter, status
            ) VALUES (?, 'V7 Book', 'Author', 2, 'zonos_savannah', 1.0, '2026-01-01T00:00:00Z', '', 0, 0, 'ready')
            """,
            (book_id,),
        )

    store = BookStorage(tmp_path)
    assert CURRENT_SCHEMA_VERSION >= 8
    assert store.list_book_translations(book_id) == []


def test_translation_crud_audio_persistence_and_delete_preserves_original(
    tmp_path: Path,
) -> None:
    store = BookStorage(tmp_path)
    book_id = store.create_book(
        title="Original Tale",
        author="Writer",
        page_count=4,
        chapters=[
            ChapterInput("Chapter 1", "Hello world. Good morning.", 4),
            ChapterInput("Chapter 2", "Goodbye now.", 2),
        ],
        language="en_us",
    )

    trans_id = store.create_or_get_translation(
        book_id,
        source_language="en_us",
        target_language="kn",
        voice="zonos_savannah",
        speed=1.0,
    )
    # Re-calling with same (book_id, target_language) reuses existing ID
    assert store.create_or_get_translation(book_id, "en_us", "kn") == trans_id

    pending_text = store.get_pending_translation_text_chapters(trans_id)
    assert [p["idx"] for p in pending_text] == [0, 1]
    assert not store.save_chapter_translation_text(
        trans_id, pending_text[0]["id"], "ಅಧ್ಯಾಯ 1", "ಹಲೋ ವರ್ಲ್ಡ್. ಶುಭೋದಯ.", 3
    )
    assert store.save_chapter_translation_text(
        trans_id, pending_text[1]["id"], "ಅಧ್ಯಾಯ 2", "ಈಗ ವಿದಾಯ.", 2
    )

    trans_row = store.get_book_translation_by_language(book_id, "kn")
    assert trans_row is not None
    assert trans_row["text_status"] == "ready"
    assert trans_row["translated_chapters"] == 2

    ch_rows = store.get_translation_chapters(trans_id, include_text=True)
    assert ch_rows[0]["text"] == "ಹಲೋ ವರ್ಲ್ಡ್. ಶುಭೋದಯ."

    # Audio generation persistence for translated chapters
    store.prepare_translation_generation(trans_id, voice="zonos_wyatt", speed=1.1)
    pending_audio = store.get_pending_translation_audio_chapters(trans_id)
    assert len(pending_audio) == 2

    audio0 = store.translation_chapter_audio_path(book_id, "kn", 0, ext="mp3")
    audio0.parent.mkdir(parents=True, exist_ok=True)
    audio0.write_bytes(b"fake-mp3-0")
    timings0 = [SegmentTiming(0, "ಹಲೋ ವರ್ಲ್ಡ್.", 0, 12, 0, 1200, "zonos_wyatt")]
    assert not store.save_translation_chapter_audio(
        book_id, trans_id, pending_audio[0]["id"], "kn", audio0, 1200, timings0
    )

    # Reject audio path outside translation audio dir
    outside = store.book_dir(book_id) / "audio" / "ch_002.mp3"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"outside")
    with pytest.raises(ValueError):
        store.save_translation_chapter_audio(
            book_id, trans_id, pending_audio[1]["id"], "kn", outside, 900, []
        )

    audio1 = store.translation_chapter_audio_path(book_id, "kn", 1, ext="mp3")
    audio1.write_bytes(b"fake-mp3-1")
    assert store.save_translation_chapter_audio(
        book_id, trans_id, pending_audio[1]["id"], "kn", audio1, 900, []
    )

    done_row = store.get_translation(trans_id)
    assert done_row is not None
    assert done_row["audio_status"] == "ready"
    assert done_row["total_duration_ms"] == 2100
    assert len(store.get_translation_segments(pending_audio[0]["id"])) == 1

    # Deleting translation removes translated audio folder while leaving original book intact
    store.delete_book_translation(trans_id)
    assert store.list_book_translations(book_id) == []
    assert not audio0.exists()
    orig_book = store.get_book(book_id)
    assert orig_book is not None
    assert len(store.get_chapters(book_id, include_text=True)) == 2
