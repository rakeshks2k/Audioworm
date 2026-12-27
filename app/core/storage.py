"""SQLite persistence, local data paths, migrations, and rotating logging."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from app.core.languages import DEFAULT_LANGUAGE, get_language_option, normalize_language
from app.core.paths import default_data_dir
from app.core.pronunciation import (
    PronunciationRule,
    merge_rule_sets,
    validate_rule,
)
from app.core.security import MAX_EPUB_BYTES, MAX_PDF_BYTES, PathSafetyError, safe_join

_ENGINE_ZONOS3 = "zonos3"
_VALID_ENGINES = frozenset({_ENGINE_ZONOS3})
_DEVICE_MODES = frozenset({"auto", "gpu", "cpu"})
_ACCENT_IDS = frozenset(
    {"auto", "american", "british", "indian", "irish", "scottish", "australian", "welsh"}
)
_EMOTION_IDS = frozenset(
    {"neutral", "calm", "warm", "happy", "dramatic", "suspenseful", "sad", "angry"}
)

CURRENT_SCHEMA_VERSION = 10

VALID_SPEED_MIN = 0.2
VALID_SPEED_MAX = 3.0
VALID_GEN_SPEED_MIN = 0.25
VALID_GEN_SPEED_MAX = 3.0
BOOKMARK_NOTE_MAX_CHARS = 300


def normalize_engine_id(engine: str | None, voice: str | None = None) -> str:
    """Resolve active TTS engine ID (ZONOS3-Mini)."""
    del voice
    clean = str(engine or "").strip().lower()
    if clean in _VALID_ENGINES:
        return clean
    return _ENGINE_ZONOS3


def normalize_device_mode(mode: str | None) -> str:
    clean = str(mode or "auto").strip().lower()
    return clean if clean in _DEVICE_MODES else "auto"


def normalize_accent(accent: str | None) -> str:
    clean = str(accent or "auto").strip().lower()
    return clean if clean in _ACCENT_IDS else "auto"


def normalize_emotion(emotion: str | None) -> str:
    clean = str(emotion or "neutral").strip().lower()
    return clean if clean in _EMOTION_IDS else "neutral"


def validate_uuid(book_id: str) -> str:
    """Ensure book_id is a canonical UUID string before any path or SQL use."""
    parsed = uuid.UUID(str(book_id))
    return str(parsed)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def configure_logging(logs_dir: Path) -> logging.Logger:
    """Configure rotating file logger (2 MB x 3) without book text or user paths."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = safe_join(logs_dir, "app.log")
    logger = logging.getLogger("audioworm")
    logger.setLevel(logging.INFO)
    if not any(
        isinstance(h, RotatingFileHandler) and Path(h.baseFilename) == log_file
        for h in logger.handlers
    ):
        handler = RotatingFileHandler(
            log_file,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


@dataclass(frozen=True)
class ChapterInput:
    """Chapter payload saved during import or chapter editing."""

    title: str
    text: str
    word_count: int


@dataclass(frozen=True)
class ImportedAudioChapterInput:
    """Imported audiobook chapter row backed by a local audio file."""

    title: str
    audio_path: Path
    audio_start_ms: int
    duration_ms: int


DEFAULT_PREVIEW_FALLBACK = (
    "Audioworm reads your documents aloud offline in a natural voice."
)


def extract_preview_excerpt(
    chapter_texts: Iterable[str],
    max_chars: int = 240,
    fallback: str = DEFAULT_PREVIEW_FALLBACK,
) -> str:
    """Return a clean body-paragraph sample from chapter texts, skipping short headings."""
    for raw in chapter_texts:
        paras = [p.strip() for p in re.split(r"\n\s*\n", str(raw or "")) if p.strip()]
        candidates = paras[1:] if len(paras) > 1 and len(paras[0]) < 80 else paras
        for para in candidates:
            clean = re.sub(r"\s+", " ", para).strip()
            if any(c.isalnum() for c in clean):
                if len(clean) <= max_chars:
                    return clean
                cut = clean.rfind(" ", 0, max_chars)
                return clean[: cut if cut > 40 else max_chars].strip()
    return fallback


class BookStorage:
    """Thread-safe boundary for SQLite and safe book folder paths."""

    def __init__(
        self, root_dir: Path | None = None, *, skip_maintenance: bool = False
    ) -> None:
        self.root_dir = (root_dir or default_data_dir()).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.library_dir = safe_join(self.root_dir, "library")
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir = safe_join(self.root_dir, "logs")
        self.logger = configure_logging(self.logs_dir)
        self.db_path = safe_join(self.root_dir, "audioworm.db")
        self._local = threading.local()
        self._conn_lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        if not skip_maintenance or not self.db_path.is_file():
            self._init_db()
        if not skip_maintenance:
            self._rebase_legacy_audio_paths()
            self._sweep_trash_dirs()

    def _get_connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16384;")
        conn.execute("PRAGMA mmap_size=134217728;")
        self._local.conn = conn
        self._local.tx_depth = 0
        with self._conn_lock:
            self._conns.append(conn)
        return conn

    def close_thread_connection(self) -> None:
        """Close the calling thread's cached SQLite connection, if open."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            return
        self._local.conn = None
        self._local.tx_depth = 0
        with self._conn_lock:
            try:
                self._conns.remove(conn)
            except ValueError:
                pass
        try:
            conn.close()
        except Exception:
            pass

    def close(self) -> None:
        """Close all cached SQLite connections across threads."""
        with self._conn_lock:
            conns = list(self._conns)
            self._conns.clear()
        self._local.conn = None
        self._local.tx_depth = 0
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass

    def _safe_remove_dir(self, target: Path, *, retries: int = 5) -> None:
        """Remove a directory safely on Windows, retrying transient file locks."""
        if not target.exists():
            return

        def _on_rm_error(func, path_str, exc) -> None:
            if isinstance(exc, PermissionError):
                try:
                    os.chmod(path_str, stat.S_IWRITE)
                    func(path_str)
                    return
                except OSError:
                    pass
            raise exc

        delays = (0.05, 0.1, 0.2, 0.4, 0.6)
        last_exc: OSError | None = None
        for attempt in range(max(1, retries)):
            try:
                shutil.rmtree(target, onexc=_on_rm_error)
                return
            except FileNotFoundError:
                return
            except OSError as exc:
                last_exc = exc
                if attempt < len(delays):
                    time.sleep(delays[attempt])

        # Last-resort quarantine so UI deletion never crashes on an external lock
        try:
            trash_dir = safe_join(self.library_dir, f".trash_{uuid.uuid4().hex}")
            target.rename(trash_dir)
            self.logger.warning(
                "Deferred locked folder deletion (%s -> %s): %s",
                target.name,
                trash_dir.name,
                last_exc,
            )
        except OSError as rename_exc:
            self.logger.warning(
                "Could not remove or quarantine folder %s: %s (rename: %s)",
                target,
                last_exc,
                rename_exc,
            )

    def _sweep_trash_dirs(self) -> None:
        """Best-effort removal of previously locked folders and stale audio files."""
        if not self.library_dir.exists():
            return
        for child in self.library_dir.iterdir():
            if child.is_dir() and child.name.startswith(".trash_"):
                shutil.rmtree(child, ignore_errors=True)
        for stale in self.library_dir.rglob("*.stale"):
            if stale.is_file():
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass

    def _rebase_legacy_audio_paths(self) -> None:
        """Update chapter audio paths if the library folder moved on disk."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, book_id, audio_path FROM chapters WHERE audio_path != ''"
            ).fetchall()
            for r in rows:
                apath = str(r["audio_path"])
                p = Path(apath)
                if not p.is_file() and "library" in p.parts:
                    last_lib_idx = len(p.parts) - 1 - p.parts[::-1].index("library")
                    rel_parts = p.parts[last_lib_idx + 1 :]
                    try:
                        candidate = safe_join(self.library_dir, *rel_parts)
                    except PathSafetyError:
                        continue
                    if candidate.is_file():
                        conn.execute(
                            "UPDATE chapters SET audio_path = ? WHERE id = ?",
                            (str(candidate), int(r["id"])),
                        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = self._get_connection()
        depth = int(getattr(self._local, "tx_depth", 0))
        self._local.tx_depth = depth + 1
        try:
            yield conn
            if depth == 0 and conn.in_transaction:
                conn.commit()
        except BaseException:
            if depth == 0 and conn.in_transaction:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            self._local.tx_depth = depth

    @contextmanager
    def _connect_immediate(self) -> Iterator[sqlite3.Connection]:
        """Acquire a write lock up-front via BEGIN IMMEDIATE for atomic RMW updates."""
        conn = self._get_connection()
        depth = int(getattr(self._local, "tx_depth", 0))
        started = False
        if depth == 0 and not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            started = True
        self._local.tx_depth = depth + 1
        try:
            yield conn
            if (depth == 0 or started) and conn.in_transaction:
                conn.commit()
        except BaseException:
            if (depth == 0 or started) and conn.in_transaction:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            self._local.tx_depth = depth

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INT NOT NULL)")
            row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
            version = int(row["version"]) if row else 0
            if version < 1:
                self._migrate_v1(conn)
            if version < 2:
                self._migrate_v2(conn)
            if version < 3:
                self._migrate_v3(conn)
            if version < 4:
                self._migrate_v4(conn)
            if version < 5:
                self._migrate_v5(conn)
            if version < 6:
                self._migrate_v6(conn)
            if version < 7:
                self._migrate_v7(conn)
            if version < 8:
                self._migrate_v8(conn)
            if version < 9:
                self._migrate_v9(conn)
            if version < 10:
                self._migrate_v10(conn)
            if version < CURRENT_SCHEMA_VERSION:
                if row is None:
                    conn.execute(
                        "INSERT INTO schema_version(version) VALUES (?)",
                        (CURRENT_SCHEMA_VERSION,),
                    )
                else:
                    conn.execute(
                        "UPDATE schema_version SET version = ?",
                        (CURRENT_SCHEMA_VERSION,),
                    )

    @staticmethod
    def _migrate_v1(conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT NOT NULL DEFAULT '',
                page_count INT NOT NULL DEFAULT 0,
                voice TEXT NOT NULL DEFAULT 'zonos_savannah',
                speed REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                last_played_at TEXT NOT NULL DEFAULT '',
                position_ms INT NOT NULL DEFAULT 0,
                current_chapter INT NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'needs_audio'
            );

            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                idx INT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                word_count INT NOT NULL DEFAULT 0,
                audio_path TEXT NOT NULL DEFAULT '',
                duration_ms INT NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'waiting'
            );

            CREATE INDEX IF NOT EXISTS idx_chapters_book_idx
                ON chapters(book_id, idx);

            CREATE TABLE IF NOT EXISTS segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_id INT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
                idx INT NOT NULL,
                text TEXT NOT NULL,
                char_start INT NOT NULL,
                char_end INT NOT NULL,
                start_ms INT NOT NULL,
                end_ms INT NOT NULL,
                voice TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_segments_chapter_idx
                ON segments(chapter_id, idx);

            CREATE TABLE IF NOT EXISTS bookmarks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                chapter_idx INT NOT NULL,
                position_ms INT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """)

    @staticmethod
    def _migrate_v2(conn: sqlite3.Connection) -> None:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        if "book_type" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN book_type TEXT NOT NULL DEFAULT 'non_fiction'"
            )
        if "smart_voice" not in cols:
            conn.execute("ALTER TABLE books ADD COLUMN smart_voice INT NOT NULL DEFAULT 0")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS book_cast (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                character_name TEXT NOT NULL,
                gender TEXT NOT NULL DEFAULT 'Unknown',
                voice TEXT NOT NULL,
                line_count INT NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_book_cast_book
                ON book_cast(book_id);
            """)

    @staticmethod
    def _migrate_v3(conn: sqlite3.Connection) -> None:
        # Deprecated legacy column retained solely for backwards-compatible v1/v2 DB upgrades.
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        if "atmosphere" not in cols:
            conn.execute("ALTER TABLE books ADD COLUMN atmosphere INT NOT NULL DEFAULT 0")

    @staticmethod
    def _migrate_v4(conn: sqlite3.Connection) -> None:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()}
        added_engine = False
        if "engine" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN engine TEXT NOT NULL DEFAULT 'zonos3'"
            )
            added_engine = True
        if "device_mode" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN device_mode TEXT NOT NULL DEFAULT 'auto'"
            )
        if "accent" not in cols:
            conn.execute("ALTER TABLE books ADD COLUMN accent TEXT NOT NULL DEFAULT 'auto'")
        if "accent_strength" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN accent_strength REAL NOT NULL DEFAULT 1.0"
            )
        if "emotion" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN emotion TEXT NOT NULL DEFAULT 'neutral'"
            )
        if "emotion_strength" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN emotion_strength REAL NOT NULL DEFAULT 1.0"
            )
        if "pitch" not in cols:
            conn.execute("ALTER TABLE books ADD COLUMN pitch REAL NOT NULL DEFAULT 0.0")
        if "expressiveness" not in cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN expressiveness REAL NOT NULL DEFAULT 0.0"
            )
        if added_engine:
            conn.execute("UPDATE books SET engine = 'zonos3'")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS pronunciation_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT REFERENCES books(id) ON DELETE CASCADE,
                pattern TEXT NOT NULL,
                replacement TEXT NOT NULL,
                match_type TEXT NOT NULL DEFAULT 'word',
                case_sensitive INT NOT NULL DEFAULT 0,
                enabled INT NOT NULL DEFAULT 1,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_pronunciation_book
                ON pronunciation_rules(book_id, id);
            """)

    @staticmethod
    def _migrate_v5(conn: sqlite3.Connection) -> None:
        book_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()
        }
        if "source_type" not in book_cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN source_type TEXT NOT NULL DEFAULT 'pdf_tts'"
            )
        if "source_format" not in book_cols:
            conn.execute(
                "ALTER TABLE books ADD COLUMN source_format TEXT NOT NULL DEFAULT ''"
            )
        ch_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(chapters)").fetchall()
        }
        if "audio_start_ms" not in ch_cols:
            conn.execute(
                "ALTER TABLE chapters ADD COLUMN audio_start_ms INT NOT NULL DEFAULT 0"
            )

    @staticmethod
    def _migrate_v6(conn: sqlite3.Connection) -> None:
        cast_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(book_cast)").fetchall()
        }
        if "accent" not in cast_cols:
            conn.execute(
                "ALTER TABLE book_cast ADD COLUMN accent TEXT NOT NULL DEFAULT 'auto'"
            )
        if "emotion" not in cast_cols:
            conn.execute(
                "ALTER TABLE book_cast ADD COLUMN emotion TEXT NOT NULL DEFAULT 'neutral'"
            )
        if "pitch" not in cast_cols:
            conn.execute("ALTER TABLE book_cast ADD COLUMN pitch REAL NOT NULL DEFAULT 0.0")

    @staticmethod
    def _migrate_v7(conn: sqlite3.Connection) -> None:
        book_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(books)").fetchall()
        }
        if "language" not in book_cols:
            conn.execute(
                f"ALTER TABLE books ADD COLUMN language TEXT NOT NULL DEFAULT '{DEFAULT_LANGUAGE}'"
            )

    @staticmethod
    def _migrate_v8(conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS book_translations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                source_language TEXT NOT NULL,
                target_language TEXT NOT NULL,
                voice TEXT NOT NULL DEFAULT 'zonos_savannah',
                speed REAL NOT NULL DEFAULT 1.0,
                device_mode TEXT NOT NULL DEFAULT 'auto',
                accent TEXT NOT NULL DEFAULT 'auto',
                accent_strength REAL NOT NULL DEFAULT 1.0,
                emotion TEXT NOT NULL DEFAULT 'neutral',
                emotion_strength REAL NOT NULL DEFAULT 1.0,
                pitch REAL NOT NULL DEFAULT 0.0,
                expressiveness REAL NOT NULL DEFAULT 0.0,
                text_status TEXT NOT NULL DEFAULT 'waiting',
                audio_status TEXT NOT NULL DEFAULT 'needs_audio',
                created_at TEXT NOT NULL,
                UNIQUE(book_id, target_language)
            );
            CREATE INDEX IF NOT EXISTS idx_book_translations_book
                ON book_translations(book_id, target_language);

            CREATE TABLE IF NOT EXISTS chapter_translations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                translation_id INT NOT NULL REFERENCES book_translations(id) ON DELETE CASCADE,
                chapter_id INT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
                idx INT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL DEFAULT '',
                word_count INT NOT NULL DEFAULT 0,
                text_status TEXT NOT NULL DEFAULT 'waiting',
                audio_path TEXT NOT NULL DEFAULT '',
                duration_ms INT NOT NULL DEFAULT 0,
                audio_status TEXT NOT NULL DEFAULT 'waiting',
                UNIQUE(translation_id, chapter_id)
            );
            CREATE INDEX IF NOT EXISTS idx_chapter_translations_idx
                ON chapter_translations(translation_id, idx);

            CREATE TABLE IF NOT EXISTS translation_segments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_translation_id INT NOT NULL REFERENCES chapter_translations(id) ON DELETE CASCADE,
                idx INT NOT NULL,
                text TEXT NOT NULL,
                char_start INT NOT NULL,
                char_end INT NOT NULL,
                start_ms INT NOT NULL,
                end_ms INT NOT NULL,
                voice TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_translation_segments_idx
                ON translation_segments(chapter_translation_id, idx);
            """)

    @staticmethod
    def _migrate_v9(conn: sqlite3.Connection) -> None:
        bm_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(bookmarks)").fetchall()
        }
        if "char_offset" not in bm_cols:
            conn.execute(
                "ALTER TABLE bookmarks ADD COLUMN char_offset INT NOT NULL DEFAULT -1"
            )
        if "translation_id" not in bm_cols:
            conn.execute(
                "ALTER TABLE bookmarks ADD COLUMN translation_id INT DEFAULT NULL "
                "REFERENCES book_translations(id) ON DELETE CASCADE"
            )
        if "excerpt" not in bm_cols:
            conn.execute(
                "ALTER TABLE bookmarks ADD COLUMN excerpt TEXT NOT NULL DEFAULT ''"
            )

    @staticmethod
    def _migrate_v10(conn: sqlite3.Connection) -> None:
        ch_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(chapters)").fetchall()
        }
        if "has_text" not in ch_cols:
            conn.execute("ALTER TABLE chapters ADD COLUMN has_text INT NOT NULL DEFAULT 0")
            conn.execute(
                "UPDATE chapters SET has_text = CASE WHEN TRIM(text) != '' THEN 1 ELSE 0 END"
            )
        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_bookmarks_book
                ON bookmarks(book_id, translation_id, chapter_idx);
            CREATE INDEX IF NOT EXISTS idx_books_last_played
                ON books(last_played_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chapters_book_has_text
                ON chapters(book_id, has_text, idx);
            """)

    def book_dir(self, book_id: str) -> Path:
        """Return validated directory for a book UUID."""
        clean_id = validate_uuid(book_id)
        return safe_join(self.library_dir, clean_id)

    def ensure_book_dirs(self, book_id: str) -> Path:
        """Create book and audio subdirectories safely."""
        bdir = self.book_dir(book_id)
        bdir.mkdir(parents=True, exist_ok=True)
        safe_join(bdir, "audio").mkdir(parents=True, exist_ok=True)
        return bdir

    def audio_dir(self, book_id: str) -> Path:
        """Return safe audio subdirectory path for a book."""
        return safe_join(self.book_dir(book_id), "audio")

    def cover_path(self, book_id: str) -> Path:
        """Return safe cover.jpg path for a book."""
        return safe_join(self.book_dir(book_id), "cover.jpg")

    def source_file_path(self, book_id: str, ext: str = "pdf") -> Path:
        """Return safe archived original source path (source.pdf or source.epub)."""
        clean_ext = ext.lower().lstrip(".")
        if clean_ext not in ("pdf", "epub"):
            raise ValueError(f"Unsupported original source format: {ext}")
        return safe_join(self.book_dir(book_id), f"source.{clean_ext}")

    def _get_source_file_for_book(
        self, book_id: str, book: dict[str, Any] | None
    ) -> Path | None:
        if book is None or str(book.get("source_type") or "") == "imported_audio":
            return None
        fmt = str(book.get("source_format") or "").lower().lstrip(".")
        pref = "epub" if fmt == "epub" or book.get("source_type") == "epub_tts" else "pdf"
        candidates = (pref, "epub" if pref == "pdf" else "pdf")
        for ext in candidates:
            p = self.source_file_path(book_id, ext)
            if p.is_file():
                return p
        return None

    def get_source_file(self, book_id: str) -> Path | None:
        """Return archived original .pdf/.epub path if present on disk."""
        return self._get_source_file_for_book(book_id, self.get_book(book_id))

    def save_source_file(self, book_id: str, src_path: Path | str) -> Path:
        """Atomically archive a validated original .pdf or .epub inside the book folder."""
        clean_id = validate_uuid(book_id)
        src = Path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: {src}")
        ext = src.suffix.lower().lstrip(".")
        if ext not in ("pdf", "epub"):
            raise ValueError(f"Unsupported source extension: {src.suffix}")
        limit = MAX_EPUB_BYTES if ext == "epub" else MAX_PDF_BYTES
        if src.stat().st_size > limit:
            raise ValueError("Source file exceeds size limit.")
        dest = self.source_file_path(clean_id, ext)
        self.ensure_book_dirs(clean_id)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=dest.parent,
                prefix=".source_",
                suffix=f".{ext}.tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                with src.open("rb") as rf:
                    shutil.copyfileobj(rf, tmp)
            os.replace(tmp_path, dest)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
        return dest

    def chapter_audio_path(self, book_id: str, idx: int, ext: str = "mp3") -> Path:
        """Return safe ch_NNN.ext path under the book's audio folder."""
        if idx < 0:
            raise ValueError("Chapter index must be non-negative")
        clean_ext = ext.lower().lstrip(".")
        safe_ext = clean_ext if clean_ext in ("mp3", "flac", "m4b", "m4a") else "mp3"
        return safe_join(self.book_dir(book_id), "audio", f"ch_{idx + 1:03d}.{safe_ext}")

    def translation_audio_dir(self, book_id: str, target_language: str) -> Path:
        """Return safe audio subdirectory path for a book's translated language variant."""
        lang_code = normalize_language(target_language)
        return safe_join(self.book_dir(book_id), "translations", lang_code, "audio")

    def translation_chapter_audio_path(
        self, book_id: str, target_language: str, idx: int, ext: str = "mp3"
    ) -> Path:
        """Return safe ch_NNN.ext path under a book's translated language audio folder."""
        if idx < 0:
            raise ValueError("Chapter index must be non-negative")
        clean_ext = ext.lower().lstrip(".")
        safe_ext = clean_ext if clean_ext in ("mp3", "flac", "m4b", "m4a") else "mp3"
        return safe_join(
            self.translation_audio_dir(book_id, target_language),
            f"ch_{idx + 1:03d}.{safe_ext}",
        )

    def create_book(
        self,
        title: str,
        author: str,
        page_count: int,
        chapters: list[ChapterInput],
        voice: str = "zonos_savannah",
        speed: float = 1.0,
        book_id: str | None = None,
        *,
        engine: str | None = None,
        device_mode: str = "auto",
        language: str | None = None,
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
        source_type: str = "pdf_tts",
        source_format: str = "",
    ) -> str:
        """Insert a book and its chapters in one transaction and return book UUID."""
        clean_id = validate_uuid(book_id) if book_id else str(uuid.uuid4())
        self.ensure_book_dirs(clean_id)
        now = utc_now_iso()
        clamped_speed = max(VALID_GEN_SPEED_MIN, min(VALID_GEN_SPEED_MAX, float(speed)))
        chosen_engine = normalize_engine_id(engine, voice)
        chosen_device = normalize_device_mode(device_mode)
        chosen_language = normalize_language(
            language if language is not None else self.get_default_language()
        )
        chosen_accent = normalize_accent(accent)
        clamped_acc_s = max(0.0, min(1.8, float(accent_strength)))
        chosen_emotion = normalize_emotion(emotion)
        clamped_emo_s = max(0.0, min(1.5, float(emotion_strength)))
        clamped_pitch = max(-2.0, min(2.0, float(pitch)))
        clamped_expr = max(-1.5, min(3.0, float(expressiveness)))
        clean_source_type = (
            "epub_tts"
            if str(source_type or "").strip().lower() == "epub_tts"
            else "pdf_tts"
        )
        clean_source_format = str(source_format or "").strip().lower()[:16]

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO books (
                    id, title, author, page_count, voice, speed,
                    engine, device_mode, language, accent, accent_strength,
                    emotion, emotion_strength, pitch, expressiveness,
                    source_type, source_format,
                    created_at, last_played_at, position_ms, current_chapter, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 'needs_audio')
                """,
                (
                    clean_id,
                    title.strip() or "Untitled Book",
                    author.strip(),
                    max(0, int(page_count)),
                    voice,
                    clamped_speed,
                    chosen_engine,
                    chosen_device,
                    chosen_language,
                    chosen_accent,
                    clamped_acc_s,
                    chosen_emotion,
                    clamped_emo_s,
                    clamped_pitch,
                    clamped_expr,
                    clean_source_type,
                    clean_source_format,
                    now,
                    "",
                ),
            )
            if chapters:
                conn.executemany(
                    """
                    INSERT INTO chapters (
                        book_id, idx, title, text, word_count, has_text,
                        audio_path, duration_ms, status
                    ) VALUES (?, ?, ?, ?, ?, ?, '', 0, 'waiting')
                    """,
                    [
                        (
                            clean_id,
                            idx,
                            ch.title.strip() or f"Part {idx + 1}",
                            ch.text,
                            max(0, int(ch.word_count)),
                            1 if (ch.text and ch.text.strip()) else 0,
                        )
                        for idx, ch in enumerate(chapters)
                    ],
                )
        self.logger.info("Created book %s with %d chapters", clean_id, len(chapters))
        return clean_id

    def create_imported_audiobook(
        self,
        title: str,
        author: str,
        source_format: str,
        chapters: list[ImportedAudioChapterInput],
        book_id: str | None = None,
    ) -> str:
        """Insert a ready imported audiobook and validate all audio paths stay inside library."""
        if not chapters:
            raise ValueError("Imported audiobook must contain at least one chapter")
        clean_id = validate_uuid(book_id) if book_id else str(uuid.uuid4())
        self.ensure_book_dirs(clean_id)
        audio_root = self.audio_dir(clean_id).resolve()

        validated: list[tuple[str, str, int, int]] = []
        for idx, ch in enumerate(chapters):
            resolved = Path(ch.audio_path).resolve()
            resolved.relative_to(audio_root)
            if not resolved.is_file():
                raise ValueError(f"Audio chapter file missing: {resolved.name}")
            validated.append(
                (
                    ch.title.strip() or f"Chapter {idx + 1}",
                    str(resolved),
                    max(0, int(ch.audio_start_ms)),
                    max(0, int(ch.duration_ms)),
                )
            )

        clean_fmt = "m4b" if str(source_format).strip().lower() == "m4b" else "mp3"
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO books (
                    id, title, author, page_count, voice, speed,
                    engine, device_mode, accent, accent_strength,
                    emotion, emotion_strength, pitch, expressiveness,
                    source_type, source_format,
                    created_at, last_played_at, position_ms, current_chapter, status
                ) VALUES (
                    ?, ?, ?, 0, '', 1.0,
                    'imported', 'auto', 'auto', 1.0,
                    'neutral', 1.0, 0.0, 0.0,
                    'imported_audio', ?,
                    ?, '', 0, 0, 'ready'
                )
                """,
                (
                    clean_id,
                    title.strip() or "Untitled Audiobook",
                    author.strip(),
                    clean_fmt,
                    now,
                ),
            )
            conn.executemany(
                """
                INSERT INTO chapters (
                    book_id, idx, title, text, word_count, has_text,
                    audio_path, audio_start_ms, duration_ms, status
                ) VALUES (?, ?, ?, '', 0, 0, ?, ?, ?, 'ready')
                """,
                [
                    (clean_id, idx, ch_title, audio_str, start_ms, dur_ms)
                    for idx, (ch_title, audio_str, start_ms, dur_ms) in enumerate(validated)
                ],
            )
        self.logger.info(
            "Imported %s audiobook %s with %d chapters",
            clean_fmt.upper(),
            clean_id,
            len(validated),
        )
        return clean_id

    def replace_chapters(self, book_id: str, chapters: list[ChapterInput]) -> None:
        """Replace chapter list for a book after user edits in Step 2."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            conn.execute("DELETE FROM chapters WHERE book_id = ?", (clean_id,))
            if chapters:
                conn.executemany(
                    """
                    INSERT INTO chapters (
                        book_id, idx, title, text, word_count, has_text,
                        audio_path, duration_ms, status
                    ) VALUES (?, ?, ?, ?, ?, ?, '', 0, 'waiting')
                    """,
                    [
                        (
                            clean_id,
                            idx,
                            ch.title.strip() or f"Part {idx + 1}",
                            ch.text,
                            max(0, int(ch.word_count)),
                            1 if (ch.text and ch.text.strip()) else 0,
                        )
                        for idx, ch in enumerate(chapters)
                    ],
                )
        self.logger.info("Updated chapters for %s (%d chapters)", clean_id, len(chapters))

    def list_books(
        self,
        search: str = "",
        sort_by: str = "recent",
        *,
        include_cover_exists: bool = True,
    ) -> list[dict[str, Any]]:
        """Return library book summaries with chapter counts and playback progress."""
        order_clause = (
            "CASE WHEN b.last_played_at = '' THEN b.created_at ELSE b.last_played_at END DESC, b.created_at DESC"
            if sort_by == "recent"
            else "LOWER(b.title) ASC, b.created_at DESC"
        )
        query = f"""
            SELECT
                b.*,
                COUNT(c.id) AS total_chapters,
                SUM(CASE WHEN c.status = 'ready' THEN 1 ELSE 0 END) AS ready_chapters,
                COALESCE(SUM(c.has_text), 0) AS text_chapters,
                COALESCE(SUM(c.duration_ms), 0) AS total_duration_ms,
                COALESCE(SUM(CASE WHEN c.idx < b.current_chapter THEN c.duration_ms ELSE 0 END), 0) AS completed_duration_ms,
                COALESCE(SUM(c.word_count), 0) AS total_words
            FROM books b
            LEFT JOIN chapters c ON c.book_id = b.id
            WHERE (? = '' OR LOWER(b.title) LIKE ? ESCAPE '\\' OR LOWER(b.author) LIKE ? ESCAPE '\\')
            GROUP BY b.id
            ORDER BY {order_clause}
        """
        term = search.strip().lower()
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_term = f"%{escaped}%"
        with self._connect() as conn:
            rows = conn.execute(query, (term, like_term, like_term)).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if include_cover_exists:
                item["cover_exists"] = self.cover_path(item["id"]).is_file()
            item["has_text"] = bool(
                int(item.get("text_chapters") or 0) > 0
                and str(item.get("source_type") or "pdf_tts") != "imported_audio"
            )
            results.append(item)
        return results

    def get_book(self, book_id: str) -> dict[str, Any] | None:
        """Return a single book row as a dict, or None if missing."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    b.*,
                    COUNT(c.id) AS total_chapters,
                    SUM(CASE WHEN c.status = 'ready' THEN 1 ELSE 0 END) AS ready_chapters,
                    COALESCE(SUM(c.has_text), 0) AS text_chapters,
                    COALESCE(SUM(c.duration_ms), 0) AS total_duration_ms,
                    COALESCE(SUM(CASE WHEN c.idx < b.current_chapter THEN c.duration_ms ELSE 0 END), 0) AS completed_duration_ms,
                    COALESCE(SUM(c.word_count), 0) AS total_words
                FROM books b
                LEFT JOIN chapters c ON c.book_id = b.id
                WHERE b.id = ?
                GROUP BY b.id
                """,
                (clean_id,),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["cover_exists"] = self.cover_path(clean_id).is_file()
        item["has_text"] = bool(
            int(item.get("text_chapters") or 0) > 0
            and str(item.get("source_type") or "pdf_tts") != "imported_audio"
        )
        return item

    def get_chapters(
        self, book_id: str, include_text: bool = False
    ) -> list[dict[str, Any]]:
        """Return ordered chapters for a book."""
        clean_id = validate_uuid(book_id)
        cols = (
            "id, book_id, idx, title, text, word_count, audio_path, audio_start_ms, duration_ms, status"
            if include_text
            else "id, book_id, idx, title, word_count, audio_path, audio_start_ms, duration_ms, status"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM chapters WHERE book_id = ? ORDER BY idx ASC",
                (clean_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_book_meta(
        self,
        book_id: str,
        *,
        title: str | None = None,
        author: str | None = None,
        voice: str | None = None,
        speed: float | None = None,
        status: str | None = None,
        language: str | None = None,
    ) -> None:
        """Update allowed metadata fields for a book."""
        clean_id = validate_uuid(book_id)
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title.strip() or "Untitled Book")
        if author is not None:
            updates.append("author = ?")
            params.append(author.strip())
        if voice is not None:
            updates.append("voice = ?")
            params.append(voice)
        if speed is not None:
            updates.append("speed = ?")
            params.append(max(VALID_GEN_SPEED_MIN, min(VALID_GEN_SPEED_MAX, float(speed))))
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if language is not None:
            updates.append("language = ?")
            params.append(normalize_language(language))
        if not updates:
            return
        params.append(clean_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE books SET {', '.join(updates)} WHERE id = ?",
                params,
            )

    def rename_chapters(self, book_id: str, chapter_titles: list[tuple[int, str]]) -> None:
        """Update chapter titles by chapter idx in a single transaction."""
        clean_id = validate_uuid(book_id)
        if not chapter_titles:
            return
        with self._connect() as conn:
            conn.executemany(
                "UPDATE chapters SET title = ? WHERE book_id = ? AND idx = ?",
                [
                    (title.strip() or f"Chapter {int(idx) + 1}", clean_id, int(idx))
                    for idx, title in chapter_titles
                ],
            )

    def delete_book(self, book_id: str) -> None:
        """Delete a book's database rows, per-book settings, and local library folder."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            conn.execute("DELETE FROM books WHERE id = ?", (clean_id,))
            conn.execute(
                """
                DELETE FROM settings
                WHERE key = ? OR key LIKE ? OR key LIKE ? OR key = ?
                """,
                (
                    f"reading_pos:{clean_id}",
                    f"reading_pos:{clean_id}:%",
                    f"audio_pos:{clean_id}:%",
                    f"last_played_variant:{clean_id}",
                ),
            )
        bdir = self.book_dir(clean_id)
        if bdir.exists():
            self._safe_remove_dir(bdir)
        self.logger.info("Deleted book %s", clean_id)

    def prepare_generation(
        self,
        book_id: str,
        voice: str,
        speed: float,
        regenerate: bool = False,
        *,
        engine: str | None = None,
        device_mode: str | None = None,
        language: str | None = None,
        accent: str | None = None,
        accent_strength: float | None = None,
        emotion: str | None = None,
        emotion_strength: float | None = None,
        pitch: float | None = None,
        expressiveness: float | None = None,
    ) -> None:
        """Set book status to generating and reset incomplete or regenerated chapters."""
        clean_id = validate_uuid(book_id)
        clamped_speed = max(VALID_GEN_SPEED_MIN, min(VALID_GEN_SPEED_MAX, float(speed)))
        chosen_engine = normalize_engine_id(engine, voice)
        updates = ["voice = ?", "speed = ?", "engine = ?", "status = 'generating'"]
        params: list[Any] = [voice, clamped_speed, chosen_engine]
        if device_mode is not None:
            updates.append("device_mode = ?")
            params.append(normalize_device_mode(device_mode))
        if language is not None:
            updates.append("language = ?")
            params.append(normalize_language(language))
        if accent is not None:
            updates.append("accent = ?")
            params.append(normalize_accent(accent))
        if accent_strength is not None:
            updates.append("accent_strength = ?")
            params.append(max(0.0, min(1.8, float(accent_strength))))
        if emotion is not None:
            updates.append("emotion = ?")
            params.append(normalize_emotion(emotion))
        if emotion_strength is not None:
            updates.append("emotion_strength = ?")
            params.append(max(0.0, min(1.5, float(emotion_strength))))
        if pitch is not None:
            updates.append("pitch = ?")
            params.append(max(-2.0, min(2.0, float(pitch))))
        if expressiveness is not None:
            updates.append("expressiveness = ?")
            params.append(max(-1.5, min(3.0, float(expressiveness))))
        params.append(clean_id)

        # Inspect chapter audio file existence outside the write transaction
        with self._connect() as conn:
            existing_rows = conn.execute(
                "SELECT id, idx, audio_path, status FROM chapters WHERE book_id = ? ORDER BY idx ASC",
                (clean_id,),
            ).fetchall()
        reset_ids = [
            int(row["id"])
            for row in existing_rows
            if regenerate
            or str(row["status"]) != "ready"
            or not (row["audio_path"] and Path(str(row["audio_path"])).is_file())
        ]

        with self._connect() as conn:
            conn.execute(
                f"UPDATE books SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if reset_ids:
                for start in range(0, len(reset_ids), 500):
                    chunk = reset_ids[start : start + 500]
                    ph = ",".join("?" for _ in chunk)
                    conn.execute(f"DELETE FROM segments WHERE chapter_id IN ({ph})", chunk)
                    conn.execute(
                        f"UPDATE chapters SET status = 'waiting', audio_path = '', duration_ms = 0 WHERE id IN ({ph})",
                        chunk,
                    )

        if regenerate:
            adir = safe_join(self.book_dir(clean_id), "audio")
            if adir.exists():
                for child in adir.iterdir():
                    if not child.is_file():
                        continue
                    removed = False
                    for attempt in range(5):
                        try:
                            child.unlink(missing_ok=True)
                            removed = True
                            break
                        except PermissionError:
                            time.sleep(0.05 * (attempt + 1))
                    if not removed:
                        try:
                            stale = child.with_name(f"{child.name}.stale")
                            os.replace(child, stale)
                        except OSError:
                            self.logger.warning(
                                "Skipping locked audio file during regeneration: %s",
                                child.name,
                            )
        self.logger.info("Prepared generation for %s (regenerate=%s)", clean_id, regenerate)

    def get_pending_chapters(self, book_id: str) -> list[dict[str, Any]]:
        """Return chapters not yet marked ready, ordered by idx."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, book_id, idx, title, text, word_count, status
                FROM chapters
                WHERE book_id = ? AND status != 'ready'
                ORDER BY idx ASC
                """,
                (clean_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_chapter_status(self, chapter_id: int, status: str) -> None:
        """Update a single chapter's generation status."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE chapters SET status = ? WHERE id = ?",
                (status, int(chapter_id)),
            )

    def save_chapter_audio(
        self,
        book_id: str,
        chapter_id: int,
        audio_path: Path,
        duration_ms: int,
        timings: list[Any],
    ) -> bool:
        """Persist chapter audio path, segment timestamps, and return True if book is complete."""
        clean_id = validate_uuid(book_id)
        # Validate path stays inside book's audio dir
        resolved_audio = audio_path.resolve()
        resolved_audio.relative_to(safe_join(self.book_dir(clean_id), "audio"))

        with self._connect() as conn:
            conn.execute("DELETE FROM segments WHERE chapter_id = ?", (int(chapter_id),))
            conn.executemany(
                """
                INSERT INTO segments (
                    chapter_id, idx, text, char_start, char_end, start_ms, end_ms, voice
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(chapter_id),
                        int(t.idx),
                        t.text,
                        int(t.char_start),
                        int(t.char_end),
                        int(t.start_ms),
                        int(t.end_ms),
                        str(t.voice),
                    )
                    for t in timings
                ],
            )
            conn.execute(
                """
                UPDATE chapters
                SET audio_path = ?, duration_ms = ?, status = 'ready'
                WHERE id = ? AND book_id = ?
                """,
                (str(resolved_audio), int(duration_ms), int(chapter_id), clean_id),
            )
            rem = conn.execute(
                "SELECT COUNT(*) AS cnt FROM chapters WHERE book_id = ? AND status != 'ready'",
                (clean_id,),
            ).fetchone()
            all_done = rem is not None and int(rem["cnt"]) == 0
            if all_done:
                conn.execute("UPDATE books SET status = 'ready' WHERE id = ?", (clean_id,))
        return all_done

    def list_incomplete_generating_books(self) -> list[str]:
        """Return book IDs left in 'generating' state for crash resume."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM books WHERE status = 'generating' ORDER BY created_at ASC"
            ).fetchall()
        return [str(r["id"]) for r in rows]

    def list_incomplete_translations(self) -> list[dict[str, Any]]:
        """Return book_translations rows interrupted while translating or generating audio."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT *
                FROM book_translations
                WHERE text_status = 'translating' OR audio_status = 'generating'
                ORDER BY id ASC
                """).fetchall()
        return [dict(r) for r in rows]

    def mark_book_after_cancel(self, book_id: str) -> None:
        """Update book and in-flight chapter statuses cleanly after user cancels generation."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            conn.execute(
                "UPDATE chapters SET status = 'waiting' "
                "WHERE book_id = ? AND status = 'generating'",
                (clean_id,),
            )
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cnt,
                    SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready_cnt
                FROM chapters WHERE book_id = ?
                """,
                (clean_id,),
            ).fetchone()
            total_cnt = int(row["total_cnt"] or 0) if row else 0
            ready_cnt = int(row["ready_cnt"] or 0) if row else 0
            new_status = (
                "ready" if total_cnt > 0 and ready_cnt == total_cnt else "needs_audio"
            )
            conn.execute(
                "UPDATE books SET status = ? WHERE id = ?",
                (new_status, clean_id),
            )

    def get_preview_text(self, book_id: str, max_chars: int = 240) -> str:
        """Return a short clean paragraph sample from the book's earliest text chapters."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT SUBSTR(text, 1, 2000) AS text
                FROM chapters
                WHERE book_id = ? AND has_text = 1
                ORDER BY idx ASC
                LIMIT 3
                """,
                (clean_id,),
            ).fetchall()
        return extract_preview_excerpt(
            (str(r["text"] or "") for r in rows),
            max_chars=max_chars,
        )

    def get_translation_preview_text(
        self, translation_id: int, max_chars: int = 240
    ) -> str:
        """Return a short clean paragraph sample from a translation's earliest text chapters."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT SUBSTR(text, 1, 2000) AS text
                FROM chapter_translations
                WHERE translation_id = ? AND text_status = 'ready'
                ORDER BY idx ASC
                LIMIT 3
                """,
                (int(translation_id),),
            ).fetchall()
        return extract_preview_excerpt(
            (str(r["text"] or "") for r in rows),
            max_chars=max_chars,
        )

    def save_book_cast(
        self,
        book_id: str,
        book_type: str,
        smart_voice: bool,
        cast_entries: list[Any],
    ) -> None:
        """Persist book_type, smart_voice flag, and character cast profiles."""
        clean_id = validate_uuid(book_id)
        safe_type = "fiction" if book_type == "fiction" else "non_fiction"
        rows_to_insert: list[tuple[str, str, str, str, int, str, str, float]] = []
        for entry in cast_entries:
            if hasattr(entry, "character_name"):
                name = str(entry.character_name)
                gender = str(entry.gender)
                voice = str(entry.voice)
                lines = int(entry.line_count)
                accent = normalize_accent(getattr(entry, "accent", "auto"))
                emotion = normalize_emotion(getattr(entry, "emotion", "neutral"))
                pitch = max(-2.0, min(2.0, float(getattr(entry, "pitch", 0.0))))
            elif len(entry) >= 7:
                name, gender, voice, lines, raw_acc, raw_emo, raw_pitch = entry[:7]
                accent = normalize_accent(raw_acc)
                emotion = normalize_emotion(raw_emo)
                pitch = max(-2.0, min(2.0, float(raw_pitch)))
            else:
                name, gender, voice, lines = entry[:4]
                accent = "auto"
                emotion = "neutral"
                pitch = 0.0
            rows_to_insert.append(
                (
                    clean_id,
                    str(name)[:80],
                    gender if gender in ("Male", "Female", "Unknown") else "Unknown",
                    str(voice),
                    max(0, int(lines)),
                    accent,
                    emotion,
                    round(pitch, 1),
                )
            )
        with self._connect() as conn:
            conn.execute(
                "UPDATE books SET book_type = ?, smart_voice = ? WHERE id = ?",
                (safe_type, 1 if smart_voice else 0, clean_id),
            )
            conn.execute("DELETE FROM book_cast WHERE book_id = ?", (clean_id,))
            if smart_voice and rows_to_insert:
                conn.executemany(
                    """
                    INSERT INTO book_cast (
                        book_id, character_name, gender, voice, line_count,
                        accent, emotion, pitch
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )

    def get_book_cast(self, book_id: str) -> list[dict[str, Any]]:
        """Return saved character cast entries for a book."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT character_name, gender, voice, line_count, accent, emotion, pitch
                FROM book_cast
                WHERE book_id = ?
                ORDER BY line_count DESC, LOWER(character_name) ASC
                """,
                (clean_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_bookmark(
        self,
        book_id: str,
        chapter_idx: int,
        position_ms: int,
        note: str = "",
        *,
        char_offset: int = -1,
        translation_id: int | None = None,
        excerpt: str = "",
    ) -> int:
        """Save a bookmark at the given chapter, millisecond, or text character offset."""
        clean_id = validate_uuid(book_id)
        safe_ch = max(0, int(chapter_idx))
        safe_pos = max(0, int(position_ms))
        safe_char = int(char_offset) if int(char_offset) >= 0 else -1
        safe_tid = int(translation_id) if translation_id is not None else None
        clean_note = note.strip()[:BOOKMARK_NOTE_MAX_CHARS]
        clean_excerpt = re.sub(r"\s+", " ", excerpt).strip()[:140]
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO bookmarks (
                    book_id, chapter_idx, position_ms, note,
                    char_offset, translation_id, excerpt, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_id,
                    safe_ch,
                    safe_pos,
                    clean_note,
                    safe_char,
                    safe_tid,
                    clean_excerpt,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_bookmarks(
        self,
        book_id: str,
        *,
        translation_id: int | None = None,
        filter_translation: bool = False,
    ) -> list[dict[str, Any]]:
        """Return bookmarks for a book ordered by chapter, character offset, and position."""
        clean_id = validate_uuid(book_id)
        where = "book_id = ?"
        params: list[Any] = [clean_id]
        if filter_translation:
            if translation_id is None:
                where += " AND translation_id IS NULL"
            else:
                where += " AND translation_id = ?"
                params.append(int(translation_id))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    id, book_id, chapter_idx, position_ms, note,
                    char_offset, translation_id, excerpt, created_at
                FROM bookmarks
                WHERE {where}
                ORDER BY
                    chapter_idx ASC,
                    CASE WHEN char_offset >= 0 THEN char_offset ELSE 0 END ASC,
                    position_ms ASC,
                    id ASC
                """,
                tuple(params),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_bookmark(self, bookmark_id: int, note: str = "") -> None:
        """Update the optional note on an existing bookmark."""
        clean_note = note.strip()[:BOOKMARK_NOTE_MAX_CHARS]
        with self._connect() as conn:
            conn.execute(
                "UPDATE bookmarks SET note = ? WHERE id = ?",
                (clean_note, int(bookmark_id)),
            )

    def delete_bookmark(self, bookmark_id: int) -> None:
        """Delete a single bookmark by row ID."""
        with self._connect() as conn:
            conn.execute("DELETE FROM bookmarks WHERE id = ?", (int(bookmark_id),))

    @staticmethod
    def _sanitize_export_name(raw: str, fallback: str, max_len: int = 80) -> str:
        safe = re.sub(r"[^A-Za-z0-9 _-]+", "", raw or "")
        safe = re.sub(r"\s+", " ", safe).strip()[:max_len]
        return safe or fallback

    def _ready_audio_items(
        self, book_id: str, *, translation_id: int | None = None
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], int]:
        """Return (book, ready chapter audio descriptors, total chapters sharing source counts)."""
        clean_id = validate_uuid(book_id)
        book = self.get_book(clean_id)
        if translation_id is not None:
            tr = self.get_translation(int(translation_id))
            if tr is None or str(tr["book_id"]) != clean_id:
                return book, [], 0
            audio_root = self.translation_audio_dir(
                clean_id, str(tr["target_language"])
            ).resolve()
            rows = self.get_translation_chapters(int(translation_id), include_text=False)
            status_key = "audio_status"
        else:
            audio_root = safe_join(self.book_dir(clean_id), "audio").resolve()
            rows = self.get_chapters(clean_id, include_text=False)
            status_key = "status"

        items: list[dict[str, Any]] = []
        for ch in rows:
            if ch.get(status_key) != "ready" or not ch.get("audio_path"):
                continue
            src = Path(str(ch["audio_path"])).resolve()
            src.relative_to(audio_root)
            if not src.is_file():
                continue
            items.append(
                {
                    "idx": int(ch["idx"]),
                    "title": str(ch.get("title") or f"Chapter {int(ch['idx']) + 1}"),
                    "src": src,
                    "audio_start_ms": int(ch.get("audio_start_ms") or 0),
                    "duration_ms": int(ch.get("duration_ms") or 0),
                }
            )
        return book, items, len(rows)

    def default_export_filename(
        self,
        book_id: str,
        chapter_idx: int = -1,
        *,
        translation_id: int | None = None,
    ) -> str:
        """Build a sanitized default filename for full-book or single-chapter export."""
        from app.core.audio_store import preferred_audio_ext

        book, items, _ = self._ready_audio_items(book_id, translation_id=translation_id)
        default_ext = f".{preferred_audio_ext()}"
        if chapter_idx >= 0:
            match = next((it for it in items if it["idx"] == chapter_idx), None)
            ch_title = (
                str(match["title"]) if match is not None else f"Chapter {chapter_idx + 1}"
            )
            src_ext = (
                match["src"].suffix.lower()
                if match is not None and match["src"].suffix
                else default_ext
            )
            if src_ext == ".m4b":
                src_ext = default_ext
            safe_ch = self._sanitize_export_name(ch_title, f"Chapter {chapter_idx + 1}", 60)
            return f"{chapter_idx + 1:02d} - {safe_ch}{src_ext}"

        raw_title = str((book or {}).get("title") or "Audiobook")
        safe_book = self._sanitize_export_name(raw_title, "Audiobook", 80)
        if translation_id is not None:
            tr = self.get_translation(int(translation_id))
            if tr is not None:
                lang_lbl = self._sanitize_export_name(
                    get_language_option(str(tr["target_language"])).label,
                    "Translation",
                    30,
                )
                safe_book = f"{safe_book} ({lang_lbl})"
        unique_srcs = {it["src"] for it in items}
        if len(unique_srcs) == 1 and items and items[0]["src"].suffix:
            ext = items[0]["src"].suffix.lower()
        elif items and all(it["src"].suffix.lower() == ".flac" for it in items):
            ext = ".flac"
        else:
            ext = default_ext
        return f"{safe_book}{ext}"

    def export_full_audio(
        self,
        book_id: str,
        dest_path: Path,
        *,
        translation_id: int | None = None,
    ) -> Path:
        """Export all ready chapters of a book (or translation) into one combined audio file."""

        book, items, _ = self._ready_audio_items(book_id, translation_id=translation_id)
        if not items:
            raise ValueError("No ready audio chapters found to export.")

        title = str((book or {}).get("title") or "Audiobook")
        author = str((book or {}).get("author") or "")
        if translation_id is not None:
            tr = self.get_translation(int(translation_id))
            if tr is not None:
                title = f"{title} ({get_language_option(str(tr['target_language'])).label})"

        dest = Path(dest_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        unique_srcs = {it["src"] for it in items}
        if len(unique_srcs) == 1:
            src = items[0]["src"]
            if dest.suffix.lower() != src.suffix.lower() and src.suffix.lower() == ".m4b":
                dest = dest.with_suffix(".m4b")
            if dest.suffix.lower() == src.suffix.lower():
                tmp_path = dest.with_name(f"{dest.name}.tmp")
                try:
                    shutil.copy2(src, tmp_path)
                    os.replace(tmp_path, dest)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
                return dest

        from app.core.audio_store import merge_audio_files

        return merge_audio_files(
            [it["src"] for it in items],
            dest,
            title=title,
            artist=author,
            album=title,
        )

    def export_chapter_audio(
        self,
        book_id: str,
        chapter_idx: int,
        dest_path: Path,
        *,
        translation_id: int | None = None,
    ) -> Path:
        """Export a single chapter's audio to dest_path."""
        book, items, total_ch = self._ready_audio_items(
            book_id, translation_id=translation_id
        )
        item = next((it for it in items if it["idx"] == int(chapter_idx)), None)
        if item is None:
            raise ValueError("Selected chapter audio is not ready yet.")

        src: Path = item["src"]
        shared_count = sum(1 for it in items if it["src"] == src)
        book_title = str((book or {}).get("title") or "Audiobook")
        author = str((book or {}).get("author") or "")
        ch_title = str(item["title"])
        track_str = f"{item['idx'] + 1}/{max(total_ch, len(items))}"

        dest = Path(dest_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)

        from app.core.audio_store import export_audio_slice

        if shared_count > 1:
            if src.suffix.lower() == ".m4b":
                raise ValueError(
                    "Single-chapter export is not supported for multi-chapter M4B files. "
                    "Use Export audio to save the full audiobook."
                )
            return export_audio_slice(
                src,
                dest,
                start_ms=int(item["audio_start_ms"]),
                duration_ms=int(item["duration_ms"]),
                title=ch_title,
                artist=author,
                album=book_title,
                track=track_str,
            )

        if dest.suffix.lower() == src.suffix.lower():
            tmp_path = dest.with_name(f"{dest.name}.tmp")
            try:
                shutil.copy2(src, tmp_path)
                os.replace(tmp_path, dest)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
            return dest

        return export_audio_slice(
            src,
            dest,
            start_ms=0,
            duration_ms=0,
            title=ch_title,
            artist=author,
            album=book_title,
            track=track_str,
        )

    def default_doc_export_filename(
        self,
        book_id: str,
        fmt: str,
        *,
        translation_id: int | None = None,
    ) -> str:
        """Build a sanitized filename for PDF/EPUB document export."""
        clean_id = validate_uuid(book_id)
        book = self.get_book(clean_id)
        clean_fmt = "epub" if fmt.lower().lstrip(".") == "epub" else "pdf"
        raw_title = str((book or {}).get("title") or "Book")
        safe_title = self._sanitize_export_name(raw_title, "Book", 80)
        if translation_id is not None:
            tr = self.get_translation(int(translation_id))
            if tr is not None:
                lang_lbl = self._sanitize_export_name(
                    get_language_option(str(tr["target_language"])).label,
                    "Translation",
                    30,
                )
                safe_title = f"{safe_title} ({lang_lbl})"
        return f"{safe_title}.{clean_fmt}"

    def _chapters_for_doc_export(
        self, book_id: str, translation_id: int | None
    ) -> tuple[dict[str, Any], str, list[tuple[str, str]]]:
        clean_id = validate_uuid(book_id)
        book = self.get_book(clean_id)
        if book is None:
            raise ValueError("Book not found.")
        if str(book.get("source_type") or "") == "imported_audio" or not book.get(
            "has_text"
        ):
            raise ValueError("This book does not have readable text to export.")

        if translation_id is not None:
            tr = self.get_translation(int(translation_id))
            if tr is None or str(tr["book_id"]) != clean_id:
                raise ValueError("Selected translation was not found.")
            rows = self.get_translation_chapters(int(translation_id), include_text=True)
            has_any_text = any(str(r.get("text") or "").strip() for r in rows)
            if not has_any_text:
                raise ValueError("Translation text is not ready yet.")
            lang_code = str(tr["target_language"])
            chapters = [
                (
                    str(r.get("title") or f"Chapter {int(r['idx']) + 1}"),
                    str(r.get("text") or "").strip() or "[Translation pending...]",
                )
                for r in rows
            ]
        else:
            rows = self.get_chapters(clean_id, include_text=True)
            if not rows:
                raise ValueError("No readable chapters found to export.")
            lang_code = str(book.get("language") or DEFAULT_LANGUAGE)
            chapters = [
                (
                    str(r.get("title") or f"Chapter {int(r['idx']) + 1}"),
                    str(r.get("text") or ""),
                )
                for r in rows
            ]
        return book, lang_code, chapters

    def prepare_pdf_export_payload(
        self,
        book_id: str,
        translation_id: int | None = None,
    ) -> tuple[str, str, list[tuple[str, str]], str]:
        """Load book/chapter text for PDF rendering without invoking Qt GUI classes."""
        book, lang_code, chapters = self._chapters_for_doc_export(book_id, translation_id)
        title = str(book.get("title") or "Untitled Book")
        author = str(book.get("author") or "")
        return title, author, chapters, lang_code

    def export_book_document(
        self,
        book_id: str,
        dest_path: Path,
        fmt: str,
        *,
        translation_id: int | None = None,
    ) -> Path:
        """Export original or translated book text as a paginated PDF or EPUB 3 file."""
        clean_fmt = fmt.lower().lstrip(".")
        if clean_fmt not in ("pdf", "epub"):
            raise ValueError(f"Unsupported document export format: {fmt}")
        book, lang_code, chapters = self._chapters_for_doc_export(book_id, translation_id)
        title = str(book.get("title") or "Untitled Book")
        author = str(book.get("author") or "")
        from app.core.doc_export import export_book_to_epub, export_book_to_pdf

        if clean_fmt == "epub":
            cover = self.cover_path(str(book["id"]))
            return export_book_to_epub(
                Path(dest_path),
                title=title,
                author=author,
                chapters=chapters,
                language=lang_code,
                cover_path=cover if cover.is_file() else None,
            )
        return export_book_to_pdf(
            Path(dest_path),
            title=title,
            author=author,
            chapters=chapters,
            language=lang_code,
        )

    def export_original_file(self, book_id: str, dest_path: Path) -> Path:
        """Export the archived original imported file, or synthesize from original chapters if legacy."""
        clean_id = validate_uuid(book_id)
        book = self.get_book(clean_id)
        if book is None:
            raise ValueError("Book not found.")
        dest = Path(dest_path).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = self._get_source_file_for_book(clean_id, book)
        if src is not None and src.is_file():
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=dest.parent,
                    prefix=".orig_export_",
                    suffix=f"{src.suffix}.tmp",
                    delete=False,
                ) as tmp:
                    tmp_path = Path(tmp.name)
                shutil.copy2(src, tmp_path)
                os.replace(tmp_path, dest)
                tmp_path = None
            finally:
                if tmp_path is not None and tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            return dest

        fmt = (
            "epub"
            if (
                str(book.get("source_format") or "").lower() == "epub"
                or str(book.get("source_type") or "") == "epub_tts"
            )
            else "pdf"
        )
        return self.export_book_document(clean_id, dest, fmt, translation_id=None)

    def export_chapters(
        self, book_id: str, dest_dir: Path, chapter_idx: int | None = None
    ) -> list[Path]:
        """Copy ready chapter audio files to a user-chosen folder with safe names."""
        clean_id = validate_uuid(book_id)
        chapters = self.get_chapters(clean_id, include_text=False)
        target_dir = Path(dest_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        audio_root = safe_join(self.book_dir(clean_id), "audio").resolve()

        exported: list[Path] = []
        ready_items: list[tuple[int, str, Path]] = []
        for ch in chapters:
            idx = int(ch["idx"])
            if chapter_idx is not None and idx != chapter_idx:
                continue
            if ch.get("status") != "ready" or not ch.get("audio_path"):
                continue
            src = Path(str(ch["audio_path"])).resolve()
            src.relative_to(audio_root)
            if not src.is_file():
                continue
            ready_items.append((idx, str(ch["title"]), src))

        def _copy_atomic(src_file: Path, dest_file: Path) -> None:
            tmp_file: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=dest_file.parent,
                    prefix=".export_",
                    suffix=f"{src_file.suffix.lower()}.tmp",
                    delete=False,
                ) as tmp:
                    tmp_file = Path(tmp.name)
                shutil.copy2(src_file, tmp_file)
                os.replace(tmp_file, dest_file)
                tmp_file = None
            finally:
                if tmp_file is not None and tmp_file.exists():
                    tmp_file.unlink(missing_ok=True)

        # Avoid duplicating one shared container file (e.g. multi-chapter M4B) on full export
        unique_srcs = {src for _, _, src in ready_items}
        if chapter_idx is None and len(ready_items) > 1 and len(unique_srcs) == 1:
            book = self.get_book(clean_id)
            raw_book_title = str((book or {}).get("title") or "Audiobook")
            safe_book = re.sub(r"[^A-Za-z0-9 _-]+", "", raw_book_title)
            safe_book = re.sub(r"\s+", " ", safe_book).strip()[:80] or "Audiobook"
            src = ready_items[0][2]
            dest_file = safe_join(target_dir, f"{safe_book}{src.suffix.lower()}")
            _copy_atomic(src, dest_file)
            return [dest_file]

        for idx, ch_title, src in ready_items:
            safe_title = re.sub(r"[^A-Za-z0-9 _-]+", "", ch_title)
            safe_title = re.sub(r"\s+", " ", safe_title).strip()[:60]
            safe_title = safe_title or f"Chapter {idx + 1}"
            filename = f"{idx + 1:02d} - {safe_title}{src.suffix.lower()}"
            dest_file = safe_join(target_dir, filename)
            _copy_atomic(src, dest_file)
            exported.append(dest_file)
        return exported

    def clear_all_data(self) -> None:
        """Delete all library books, chapters, segments, bookmarks, settings, and audio files."""
        with self._connect() as conn:
            conn.executescript("""
                DELETE FROM pronunciation_rules WHERE book_id IS NOT NULL;
                DELETE FROM translation_segments;
                DELETE FROM chapter_translations;
                DELETE FROM book_translations;
                DELETE FROM bookmarks;
                DELETE FROM book_cast;
                DELETE FROM segments;
                DELETE FROM chapters;
                DELETE FROM books;
                DELETE FROM settings
                WHERE key LIKE 'reading_pos:%'
                   OR key LIKE 'audio_pos:%'
                   OR key LIKE 'last_played_variant:%'
                   OR key = 'eta_calibration_v1';
                """)
        if self.library_dir.exists():
            for child in self.library_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                elif child.is_file():
                    try:
                        child.unlink(missing_ok=True)
                    except OSError:
                        pass
            remaining = list(self.library_dir.iterdir())
            if remaining:
                self.logger.warning(
                    "Clear all data left %d locked item(s) in library directory",
                    len(remaining),
                )
        self.logger.info("Cleared all library data")

    def get_chapter_segments(self, chapter_id: int) -> list[dict[str, Any]]:
        """Return ordered sentence segments for a chapter."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, chapter_id, idx, text, char_start, char_end, start_ms, end_ms, voice
                FROM segments
                WHERE chapter_id = ?
                ORDER BY idx ASC
                """,
                (int(chapter_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def save_playback_position(
        self,
        book_id: str,
        chapter_idx: int,
        position_ms: int,
        touch_last_played: bool = True,
    ) -> None:
        """Persist validated current chapter and playback position in ms."""
        clean_id = validate_uuid(book_id)
        safe_ch = max(0, int(chapter_idx))
        safe_pos = max(0, int(position_ms))
        with self._connect() as conn:
            if touch_last_played:
                conn.execute(
                    """
                    UPDATE books
                    SET current_chapter = ?, position_ms = ?, last_played_at = ?
                    WHERE id = ?
                    """,
                    (safe_ch, safe_pos, utc_now_iso(), clean_id),
                )
                conn.execute(
                    """
                    INSERT INTO settings(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (f"last_played_variant:{clean_id}", ""),
                )
            else:
                conn.execute(
                    """
                    UPDATE books
                    SET current_chapter = ?, position_ms = ?
                    WHERE id = ?
                    """,
                    (safe_ch, safe_pos, clean_id),
                )

    def save_translation_playback_position(
        self,
        book_id: str,
        translation_id: int,
        chapter_idx: int,
        position_ms: int,
        touch_last_played: bool = True,
    ) -> None:
        """Persist per-translation playback position without touching original progress."""
        clean_id = validate_uuid(book_id)
        tid = int(translation_id)
        safe_ch = max(0, int(chapter_idx))
        safe_pos = max(0, int(position_ms))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (f"audio_pos:{clean_id}:{tid}", f"{safe_ch},{safe_pos}"),
            )
            if touch_last_played:
                conn.execute(
                    "UPDATE books SET last_played_at = ? WHERE id = ?",
                    (utc_now_iso(), clean_id),
                )
                conn.execute(
                    """
                    INSERT INTO settings(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (f"last_played_variant:{clean_id}", str(tid)),
                )

    def get_translation_playback_position(
        self, book_id: str, translation_id: int
    ) -> tuple[int, int] | None:
        """Return saved (chapter_idx, position_ms) for a translation variant, if any."""
        clean_id = validate_uuid(book_id)
        raw = self.get_setting(f"audio_pos:{clean_id}:{int(translation_id)}", "")
        if not raw or "," not in raw:
            return None
        parts = raw.split(",", 1)
        try:
            return (max(0, int(parts[0])), max(0, int(parts[1])))
        except ValueError:
            return None

    def get_last_played_variant(self, book_id: str) -> int | None:
        """Return the last-played translation_id for ``book_id``, or None for original."""
        clean_id = validate_uuid(book_id)
        raw = self.get_setting(f"last_played_variant:{clean_id}", "").strip()
        if not raw:
            return None
        try:
            tid = int(raw)
        except ValueError:
            return None
        tr = self.get_translation(tid)
        if tr is None or str(tr.get("book_id")) != clean_id:
            return None
        if int(tr.get("ready_audio_chapters") or 0) <= 0:
            return None
        return tid

    def get_last_played_book_id(self) -> str | None:
        """Return the most recently played book that has ready original or translated audio."""
        with self._connect() as conn:
            row = conn.execute("""
                SELECT b.id
                FROM books b
                WHERE b.last_played_at != ''
                  AND (
                    EXISTS (
                        SELECT 1 FROM chapters c
                        WHERE c.book_id = b.id AND c.status = 'ready'
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM book_translations bt
                        JOIN chapter_translations ct ON ct.translation_id = bt.id
                        WHERE bt.book_id = b.id AND ct.audio_status = 'ready'
                    )
                  )
                ORDER BY b.last_played_at DESC
                LIMIT 1
                """).fetchone()
        return str(row["id"]) if row else None

    def get_setting(self, key: str, default: str = "") -> str:
        """Fetch a persisted setting value."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        """Persist a setting key/value pair."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def save_reading_progress(
        self,
        book_id: str,
        chapter_idx: int,
        pct: int,
        *,
        translation_id: int | None = None,
    ) -> None:
        """Persist per-book (or per-translation) Reading Mode chapter index and percentage."""
        clean_id = validate_uuid(book_id)
        key = (
            f"reading_pos:{clean_id}"
            if translation_id is None
            else f"reading_pos:{clean_id}:{int(translation_id)}"
        )
        safe_ch = max(0, int(chapter_idx))
        safe_pct = max(0, min(100, int(pct)))
        self.set_setting(key, f"{safe_ch},{safe_pct}")

    def get_reading_progress(
        self, book_id: str, *, translation_id: int | None = None
    ) -> tuple[int, int] | None:
        """Return saved (chapter_idx, pct) from Reading Mode if recorded."""
        clean_id = validate_uuid(book_id)
        key = (
            f"reading_pos:{clean_id}"
            if translation_id is None
            else f"reading_pos:{clean_id}:{int(translation_id)}"
        )
        raw = self.get_setting(key, "")
        if not raw or "," not in raw:
            return None
        parts = raw.split(",", 1)
        try:
            return (max(0, int(parts[0])), max(0, min(100, int(parts[1]))))
        except ValueError:
            return None

    def get_all_reading_progress(self) -> dict[str, tuple[int, int]]:
        """Batch-load saved original-book Reading Mode (chapter_idx, pct) entries."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE key LIKE 'reading_pos:%'"
            ).fetchall()
        out: dict[str, tuple[int, int]] = {}
        for r in rows:
            key = str(r["key"])
            parts_k = key.split(":")
            if len(parts_k) != 2:
                continue
            raw = str(r["value"] or "")
            if "," not in raw:
                continue
            c_s, p_s = raw.split(",", 1)
            try:
                out[parts_k[1]] = (max(0, int(c_s)), max(0, min(100, int(p_s))))
            except ValueError:
                continue
        return out

    def library_disk_usage_bytes(self) -> int:
        """Return total bytes stored inside the library directory using os.scandir."""
        if not self.library_dir.exists():
            return 0
        total = 0
        stack = [str(self.library_dir)]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
        return total

    def update_book_voice_style(
        self,
        book_id: str,
        *,
        engine: str | None = None,
        device_mode: str | None = None,
        language: str | None = None,
        accent: str | None = None,
        accent_strength: float | None = None,
        emotion: str | None = None,
        emotion_strength: float | None = None,
        pitch: float | None = None,
        expressiveness: float | None = None,
    ) -> None:
        """Update expressive TTS voice controls and runtime mode for a book."""
        clean_id = validate_uuid(book_id)
        updates: list[str] = []
        params: list[Any] = []
        if engine is not None:
            updates.append("engine = ?")
            params.append(normalize_engine_id(engine))
        if device_mode is not None:
            updates.append("device_mode = ?")
            params.append(normalize_device_mode(device_mode))
        if language is not None:
            updates.append("language = ?")
            params.append(normalize_language(language))
        if accent is not None:
            updates.append("accent = ?")
            params.append(normalize_accent(accent))
        if accent_strength is not None:
            updates.append("accent_strength = ?")
            params.append(max(0.0, min(1.8, float(accent_strength))))
        if emotion is not None:
            updates.append("emotion = ?")
            params.append(normalize_emotion(emotion))
        if emotion_strength is not None:
            updates.append("emotion_strength = ?")
            params.append(max(0.0, min(1.5, float(emotion_strength))))
        if pitch is not None:
            updates.append("pitch = ?")
            params.append(max(-2.0, min(2.0, float(pitch))))
        if expressiveness is not None:
            updates.append("expressiveness = ?")
            params.append(max(-1.5, min(3.0, float(expressiveness))))
        if not updates:
            return
        params.append(clean_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE books SET {', '.join(updates)} WHERE id = ?",
                params,
            )

    def add_pronunciation_rule(
        self, rule: PronunciationRule, book_id: str | None = None
    ) -> int:
        """Insert a validated global or book-scoped pronunciation rule."""
        clean_rule = validate_rule(rule)
        clean_book = validate_uuid(book_id) if book_id else None
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pronunciation_rules (
                    book_id, pattern, replacement, match_type, case_sensitive, enabled, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_book,
                    clean_rule.pattern,
                    clean_rule.replacement,
                    clean_rule.match_type,
                    1 if clean_rule.case_sensitive else 0,
                    1 if clean_rule.enabled else 0,
                    clean_rule.notes,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_pronunciation_rules(
        self,
        book_id: str | None = None,
        *,
        include_global: bool = True,
        enabled_only: bool = False,
    ) -> list[dict[str, Any]]:
        """List saved pronunciation rules (book rules first, then global rules)."""
        clean_book = validate_uuid(book_id) if book_id else None
        clauses: list[str] = []
        params: list[Any] = []
        if clean_book and include_global:
            clauses.append("(book_id = ? OR book_id IS NULL)")
            params.append(clean_book)
        elif clean_book:
            clauses.append("book_id = ?")
            params.append(clean_book)
        else:
            clauses.append("book_id IS NULL")
        if enabled_only:
            clauses.append("enabled = 1")
        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, book_id, pattern, replacement, match_type, case_sensitive, enabled, notes, created_at
                FROM pronunciation_rules
                WHERE {where_sql}
                ORDER BY CASE WHEN book_id IS NULL THEN 1 ELSE 0 END ASC, id ASC
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def get_effective_pronunciation_rules(
        self, book_id: str | None = None
    ) -> list[PronunciationRule]:
        """Return merged enabled pronunciation rules (book overrides global)."""
        rows = self.list_pronunciation_rules(
            book_id=book_id, include_global=True, enabled_only=True
        )
        book_rules: list[PronunciationRule] = []
        global_rules: list[PronunciationRule] = []
        for r in rows:
            rule = PronunciationRule(
                pattern=str(r["pattern"]),
                replacement=str(r["replacement"]),
                match_type=str(r["match_type"]),
                case_sensitive=bool(r["case_sensitive"]),
                enabled=bool(r["enabled"]),
                notes=str(r["notes"] or ""),
            )
            if r["book_id"] is None:
                global_rules.append(rule)
            else:
                book_rules.append(rule)
        return merge_rule_sets(global_rules, book_rules)

    def update_pronunciation_rule(self, rule_id: int, rule: PronunciationRule) -> None:
        """Update an existing pronunciation rule after validation."""
        clean_rule = validate_rule(rule)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pronunciation_rules
                SET pattern = ?, replacement = ?, match_type = ?, case_sensitive = ?, enabled = ?, notes = ?
                WHERE id = ?
                """,
                (
                    clean_rule.pattern,
                    clean_rule.replacement,
                    clean_rule.match_type,
                    1 if clean_rule.case_sensitive else 0,
                    1 if clean_rule.enabled else 0,
                    clean_rule.notes,
                    int(rule_id),
                ),
            )

    def delete_pronunciation_rule(self, rule_id: int) -> None:
        """Delete a pronunciation rule by ID."""
        with self._connect() as conn:
            conn.execute("DELETE FROM pronunciation_rules WHERE id = ?", (int(rule_id),))

    def get_default_engine(self) -> str:
        """Return preferred default TTS engine ('zonos3')."""
        return normalize_engine_id(self.get_setting("default_engine", _ENGINE_ZONOS3))

    def set_default_engine(self, engine_id: str) -> None:
        """Persist preferred default TTS engine."""
        self.set_setting("default_engine", normalize_engine_id(engine_id))

    def get_device_mode(self) -> str:
        """Return hardware execution mode ('auto', 'gpu', or 'cpu')."""
        return normalize_device_mode(self.get_setting("device_mode", "auto"))

    def set_device_mode(self, mode: str) -> None:
        """Persist hardware execution mode."""
        self.set_setting("device_mode", normalize_device_mode(mode))

    def get_default_language(self) -> str:
        """Return preferred default ZONOS3-Mini generation language code."""
        return normalize_language(self.get_setting("default_language", DEFAULT_LANGUAGE))

    def set_default_language(self, language: str) -> None:
        """Persist preferred default generation language code."""
        self.set_setting("default_language", normalize_language(language))

    def get_translation_quality(self) -> str:
        """Return preferred offline translation mode ('balanced' or 'fast')."""
        clean = (
            str(self.get_setting("translation_quality", "balanced") or "balanced")
            .strip()
            .lower()
        )
        return "fast" if clean == "fast" else "balanced"

    def set_translation_quality(self, mode: str) -> None:
        """Persist preferred offline translation mode ('balanced' or 'fast')."""
        clean = str(mode or "balanced").strip().lower()
        self.set_setting("translation_quality", "fast" if clean == "fast" else "balanced")

    def get_eta_calibration_store(self) -> dict[str, dict[str, Any]]:
        """Load persisted ETA calibration buckets from settings JSON."""
        raw = self.get_setting("eta_calibration_v1", "")
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {str(k): v for k, v in parsed.items() if isinstance(v, dict)}

    def load_eta_calibration(self, lookup_keys: list[str]) -> dict[str, Any] | None:
        """Return the most-specific persisted calibration dict matching ``lookup_keys``."""
        store = self.get_eta_calibration_store()
        for key in lookup_keys:
            val = store.get(key)
            if isinstance(val, dict):
                return val
        return None

    def save_eta_calibration_batch(
        self, entries: dict[str, dict[str, Any]], *, max_buckets: int = 64
    ) -> None:
        """Atomically merge and persist ETA calibration profiles under BEGIN IMMEDIATE."""
        if not entries:
            return
        try:
            with self._connect_immediate() as conn:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?",
                    ("eta_calibration_v1",),
                ).fetchone()
                store: dict[str, dict[str, Any]] = {}
                if row and row["value"]:
                    try:
                        parsed = json.loads(str(row["value"]))
                        if isinstance(parsed, dict):
                            store = {
                                str(k): v for k, v in parsed.items() if isinstance(v, dict)
                            }
                    except Exception:
                        store = {}
                updated = False
                for key, profile_dict in entries.items():
                    clean_key = str(key or "").strip().lower()
                    if not clean_key or not isinstance(profile_dict, dict):
                        continue
                    store[clean_key] = dict(profile_dict)
                    updated = True
                if not updated:
                    return
                if len(store) > max_buckets:
                    ordered = sorted(
                        store.items(),
                        key=lambda kv: str(kv[1].get("updated_at") or ""),
                        reverse=True,
                    )[:max_buckets]
                    store = dict(ordered)
                conn.execute(
                    """
                    INSERT INTO settings(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (
                        "eta_calibration_v1",
                        json.dumps(store, separators=(",", ":"), sort_keys=True),
                    ),
                )
        except Exception:
            self.logger.warning("Failed to persist ETA calibration batch")

    def save_eta_calibration(
        self, key: str, profile_dict: dict[str, Any], *, max_buckets: int = 64
    ) -> None:
        """Persist one ETA calibration profile safely in the settings table."""
        self.save_eta_calibration_batch({key: profile_dict}, max_buckets=max_buckets)

    def create_or_get_translation(
        self,
        book_id: str,
        source_language: str,
        target_language: str,
        *,
        voice: str = "zonos_savannah",
        speed: float = 1.0,
        device_mode: str = "auto",
        accent: str = "auto",
        accent_strength: float = 1.0,
        emotion: str = "neutral",
        emotion_strength: float = 1.0,
        pitch: float = 0.0,
        expressiveness: float = 0.0,
    ) -> int:
        """Create or retrieve a saved translation record and seed chapter translation rows."""
        clean_id = validate_uuid(book_id)
        src_lang = normalize_language(source_language)
        tgt_lang = normalize_language(target_language)
        clamped_speed = max(VALID_GEN_SPEED_MIN, min(VALID_GEN_SPEED_MAX, float(speed)))
        chosen_device = normalize_device_mode(device_mode)
        chosen_accent = normalize_accent(accent)
        clamped_acc_s = max(0.0, min(1.8, float(accent_strength)))
        chosen_emotion = normalize_emotion(emotion)
        clamped_emo_s = max(0.0, min(1.5, float(emotion_strength)))
        clamped_pitch = max(-2.0, min(2.0, float(pitch)))
        clamped_expr = max(-1.5, min(3.0, float(expressiveness)))

        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id, audio_status FROM book_translations
                WHERE book_id = ? AND target_language = ?
                """,
                (clean_id, tgt_lang),
            ).fetchone()
            if existing is not None:
                trans_id = int(existing["id"])
                if str(existing["audio_status"] or "") != "ready":
                    conn.execute(
                        """
                        UPDATE book_translations
                        SET source_language = ?, voice = ?, speed = ?, device_mode = ?,
                            accent = ?, accent_strength = ?, emotion = ?, emotion_strength = ?,
                            pitch = ?, expressiveness = ?
                        WHERE id = ?
                        """,
                        (
                            src_lang,
                            voice,
                            clamped_speed,
                            chosen_device,
                            chosen_accent,
                            clamped_acc_s,
                            chosen_emotion,
                            clamped_emo_s,
                            clamped_pitch,
                            clamped_expr,
                            trans_id,
                        ),
                    )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO book_translations (
                        book_id, source_language, target_language, voice, speed,
                        device_mode, accent, accent_strength, emotion, emotion_strength,
                        pitch, expressiveness, text_status, audio_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', 'needs_audio', ?)
                    """,
                    (
                        clean_id,
                        src_lang,
                        tgt_lang,
                        voice,
                        clamped_speed,
                        chosen_device,
                        chosen_accent,
                        clamped_acc_s,
                        chosen_emotion,
                        clamped_emo_s,
                        clamped_pitch,
                        clamped_expr,
                        utc_now_iso(),
                    ),
                )
                trans_id = int(cur.lastrowid or 0)

            chapters = conn.execute(
                "SELECT id, idx, title FROM chapters WHERE book_id = ? ORDER BY idx ASC",
                (clean_id,),
            ).fetchall()
            if chapters:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO chapter_translations (
                        translation_id, chapter_id, idx, title, text, word_count,
                        text_status, audio_path, duration_ms, audio_status
                    ) VALUES (?, ?, ?, ?, '', 0, 'waiting', '', 0, 'waiting')
                    """,
                    [
                        (trans_id, int(ch["id"]), int(ch["idx"]), str(ch["title"]))
                        for ch in chapters
                    ],
                )
        return trans_id

    def get_translation(self, translation_id: int) -> dict[str, Any] | None:
        """Return a single book_translations summary row with chapter counts."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    bt.*,
                    COUNT(ct.id) AS total_chapters,
                    SUM(CASE WHEN ct.text_status = 'ready' THEN 1 ELSE 0 END) AS translated_chapters,
                    SUM(CASE WHEN ct.audio_status = 'ready' THEN 1 ELSE 0 END) AS ready_audio_chapters,
                    COALESCE(SUM(ct.duration_ms), 0) AS total_duration_ms,
                    COALESCE(SUM(ct.word_count), 0) AS total_words
                FROM book_translations bt
                LEFT JOIN chapter_translations ct ON ct.translation_id = bt.id
                WHERE bt.id = ?
                GROUP BY bt.id
                """,
                (int(translation_id),),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_book_translation_by_language(
        self, book_id: str, target_language: str
    ) -> dict[str, Any] | None:
        """Return translation summary for a book and target language, if present."""
        clean_id = validate_uuid(book_id)
        tgt_lang = normalize_language(target_language)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    bt.*,
                    COUNT(ct.id) AS total_chapters,
                    SUM(CASE WHEN ct.text_status = 'ready' THEN 1 ELSE 0 END) AS translated_chapters,
                    SUM(CASE WHEN ct.audio_status = 'ready' THEN 1 ELSE 0 END) AS ready_audio_chapters,
                    COALESCE(SUM(ct.duration_ms), 0) AS total_duration_ms,
                    COALESCE(SUM(ct.word_count), 0) AS total_words
                FROM book_translations bt
                LEFT JOIN chapter_translations ct ON ct.translation_id = bt.id
                WHERE bt.book_id = ? AND bt.target_language = ?
                GROUP BY bt.id
                """,
                (clean_id, tgt_lang),
            ).fetchone()
        return dict(row) if row is not None else None

    def list_book_translations(self, book_id: str) -> list[dict[str, Any]]:
        """List all saved translations for a book with chapter readiness counts."""
        clean_id = validate_uuid(book_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    bt.*,
                    COUNT(ct.id) AS total_chapters,
                    SUM(CASE WHEN ct.text_status = 'ready' THEN 1 ELSE 0 END) AS translated_chapters,
                    SUM(CASE WHEN ct.audio_status = 'ready' THEN 1 ELSE 0 END) AS ready_audio_chapters,
                    COALESCE(SUM(ct.duration_ms), 0) AS total_duration_ms,
                    COALESCE(SUM(ct.word_count), 0) AS total_words
                FROM book_translations bt
                LEFT JOIN chapter_translations ct ON ct.translation_id = bt.id
                WHERE bt.book_id = ?
                GROUP BY bt.id
                ORDER BY bt.id ASC
                """,
                (clean_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_translation_chapters(
        self, translation_id: int, include_text: bool = False
    ) -> list[dict[str, Any]]:
        """Return ordered chapter translation rows for a translation."""
        cols = (
            "id, translation_id, chapter_id, idx, title, text, word_count, "
            "text_status, audio_path, duration_ms, audio_status"
            if include_text
            else "id, translation_id, chapter_id, idx, title, word_count, "
            "text_status, audio_path, duration_ms, audio_status"
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {cols} FROM chapter_translations WHERE translation_id = ? ORDER BY idx ASC",
                (int(translation_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_translation_chapters_batch(
        self, translation_ids: Iterable[int]
    ) -> dict[int, list[dict[str, Any]]]:
        """Batch-fetch lightweight chapter metadata for multiple translation IDs."""
        tids = sorted({int(t) for t in translation_ids})
        if not tids:
            return {}
        out: dict[int, list[dict[str, Any]]] = {tid: [] for tid in tids}
        with self._connect() as conn:
            for start in range(0, len(tids), 500):
                chunk = tids[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT id, translation_id, chapter_id, idx, title, word_count,
                           text_status, audio_path, duration_ms, audio_status
                    FROM chapter_translations
                    WHERE translation_id IN ({ph})
                    ORDER BY translation_id ASC, idx ASC
                    """,
                    chunk,
                ).fetchall()
                for r in rows:
                    item = dict(r)
                    out[int(item["translation_id"])].append(item)
        return out

    def get_pending_translation_text_chapters(
        self, translation_id: int
    ) -> list[dict[str, Any]]:
        """Return chapters whose translated text is not yet marked ready."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    ct.id AS id,
                    ct.translation_id AS translation_id,
                    ct.chapter_id AS chapter_id,
                    ct.idx AS idx,
                    c.title AS source_title,
                    c.text AS source_text
                FROM chapter_translations ct
                JOIN chapters c ON c.id = ct.chapter_id
                WHERE ct.translation_id = ? AND ct.text_status != 'ready'
                ORDER BY ct.idx ASC
                """,
                (int(translation_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_translation_text_status(self, translation_id: int, status: str) -> None:
        """Update top-level translation text status."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE book_translations SET text_status = ? WHERE id = ?",
                (status, int(translation_id)),
            )

    def set_chapter_translation_text_status(
        self, chapter_translation_id: int, status: str
    ) -> None:
        """Update one chapter translation's text status."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE chapter_translations SET text_status = ? WHERE id = ?",
                (status, int(chapter_translation_id)),
            )

    def save_chapter_translation_text(
        self,
        translation_id: int,
        chapter_translation_id: int,
        title: str,
        text: str,
        word_count: int,
    ) -> bool:
        """Persist translated chapter title/text and return True if all chapters are translated."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE chapter_translations
                SET title = ?, text = ?, word_count = ?, text_status = 'ready'
                WHERE id = ? AND translation_id = ?
                """,
                (
                    title.strip() or "Chapter",
                    text,
                    max(0, int(word_count)),
                    int(chapter_translation_id),
                    int(translation_id),
                ),
            )
            rem = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM chapter_translations
                WHERE translation_id = ? AND text_status != 'ready'
                """,
                (int(translation_id),),
            ).fetchone()
            all_done = rem is not None and int(rem["cnt"]) == 0
            if all_done:
                conn.execute(
                    "UPDATE book_translations SET text_status = 'ready' WHERE id = ?",
                    (int(translation_id),),
                )
        return all_done

    def prepare_translation_generation(
        self,
        translation_id: int,
        *,
        voice: str | None = None,
        speed: float | None = None,
        regenerate: bool = False,
        device_mode: str | None = None,
        accent: str | None = None,
        accent_strength: float | None = None,
        emotion: str | None = None,
        emotion_strength: float | None = None,
        pitch: float | None = None,
        expressiveness: float | None = None,
    ) -> None:
        """Set translation audio_status to generating and reset pending/regenerated chapters."""
        trans = self.get_translation(translation_id)
        if trans is None:
            raise ValueError(f"Translation not found: {translation_id}")
        book_id = str(trans["book_id"])
        tgt_lang = str(trans["target_language"])

        updates = ["audio_status = 'generating'"]
        params: list[Any] = []
        if voice is not None:
            updates.append("voice = ?")
            params.append(voice)
        if speed is not None:
            updates.append("speed = ?")
            params.append(max(VALID_GEN_SPEED_MIN, min(VALID_GEN_SPEED_MAX, float(speed))))
        if device_mode is not None:
            updates.append("device_mode = ?")
            params.append(normalize_device_mode(device_mode))
        if accent is not None:
            updates.append("accent = ?")
            params.append(normalize_accent(accent))
        if accent_strength is not None:
            updates.append("accent_strength = ?")
            params.append(max(0.0, min(1.8, float(accent_strength))))
        if emotion is not None:
            updates.append("emotion = ?")
            params.append(normalize_emotion(emotion))
        if emotion_strength is not None:
            updates.append("emotion_strength = ?")
            params.append(max(0.0, min(1.5, float(emotion_strength))))
        if pitch is not None:
            updates.append("pitch = ?")
            params.append(max(-2.0, min(2.0, float(pitch))))
        if expressiveness is not None:
            updates.append("expressiveness = ?")
            params.append(max(-1.5, min(3.0, float(expressiveness))))
        params.append(int(translation_id))

        # Inspect chapter audio file existence outside the write transaction
        with self._connect() as conn:
            existing_rows = conn.execute(
                """
                SELECT id, audio_path, audio_status
                FROM chapter_translations
                WHERE translation_id = ?
                ORDER BY idx ASC
                """,
                (int(translation_id),),
            ).fetchall()
        reset_ids = [
            int(row["id"])
            for row in existing_rows
            if regenerate
            or str(row["audio_status"]) != "ready"
            or not (row["audio_path"] and Path(str(row["audio_path"])).is_file())
        ]

        with self._connect() as conn:
            conn.execute(
                f"UPDATE book_translations SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if reset_ids:
                for start in range(0, len(reset_ids), 500):
                    chunk = reset_ids[start : start + 500]
                    ph = ",".join("?" for _ in chunk)
                    conn.execute(
                        f"DELETE FROM translation_segments WHERE chapter_translation_id IN ({ph})",
                        chunk,
                    )
                    conn.execute(
                        f"""
                        UPDATE chapter_translations
                        SET audio_status = 'waiting', audio_path = '', duration_ms = 0
                        WHERE id IN ({ph})
                        """,
                        chunk,
                    )

        if regenerate:
            adir = self.translation_audio_dir(book_id, tgt_lang)
            if adir.exists():
                for child in adir.iterdir():
                    if not child.is_file():
                        continue
                    removed = False
                    for attempt in range(5):
                        try:
                            child.unlink(missing_ok=True)
                            removed = True
                            break
                        except PermissionError:
                            time.sleep(0.05 * (attempt + 1))
                    if not removed:
                        try:
                            os.replace(child, child.with_name(f"{child.name}.stale"))
                        except OSError:
                            self.logger.warning(
                                "Skipping locked translated audio file during regeneration: %s",
                                child.name,
                            )

    def get_pending_translation_audio_chapters(
        self, translation_id: int
    ) -> list[dict[str, Any]]:
        """Return translated chapters ready for TTS synthesis whose audio is not yet ready."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, translation_id, chapter_id, idx, title, text, word_count, audio_status
                FROM chapter_translations
                WHERE translation_id = ? AND text_status = 'ready' AND audio_status != 'ready'
                ORDER BY idx ASC
                """,
                (int(translation_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_chapter_translation_audio_status(
        self, chapter_translation_id: int, status: str
    ) -> None:
        """Update one translated chapter's audio generation status."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE chapter_translations SET audio_status = ? WHERE id = ?",
                (status, int(chapter_translation_id)),
            )

    def save_translation_chapter_audio(
        self,
        book_id: str,
        translation_id: int,
        chapter_translation_id: int,
        target_language: str,
        audio_path: Path,
        duration_ms: int,
        timings: list[Any],
    ) -> bool:
        """Persist translated chapter audio path & segment timings; return True when complete."""
        clean_id = validate_uuid(book_id)
        resolved_audio = audio_path.resolve()
        resolved_audio.relative_to(
            self.translation_audio_dir(clean_id, target_language).resolve()
        )
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM translation_segments WHERE chapter_translation_id = ?",
                (int(chapter_translation_id),),
            )
            conn.executemany(
                """
                INSERT INTO translation_segments (
                    chapter_translation_id, idx, text, char_start, char_end,
                    start_ms, end_ms, voice
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(chapter_translation_id),
                        int(t.idx),
                        t.text,
                        int(t.char_start),
                        int(t.char_end),
                        int(t.start_ms),
                        int(t.end_ms),
                        str(t.voice),
                    )
                    for t in timings
                ],
            )
            conn.execute(
                """
                UPDATE chapter_translations
                SET audio_path = ?, duration_ms = ?, audio_status = 'ready'
                WHERE id = ? AND translation_id = ?
                """,
                (
                    str(resolved_audio),
                    int(duration_ms),
                    int(chapter_translation_id),
                    int(translation_id),
                ),
            )
            rem = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM chapter_translations
                WHERE translation_id = ? AND audio_status != 'ready'
                """,
                (int(translation_id),),
            ).fetchone()
            all_done = rem is not None and int(rem["cnt"]) == 0
            if all_done:
                conn.execute(
                    "UPDATE book_translations SET audio_status = 'ready' WHERE id = ?",
                    (int(translation_id),),
                )
        return all_done

    def get_translation_segments(self, chapter_translation_id: int) -> list[dict[str, Any]]:
        """Return ordered sentence segments for a translated chapter."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, chapter_translation_id, idx, text, char_start, char_end,
                       start_ms, end_ms, voice
                FROM translation_segments
                WHERE chapter_translation_id = ?
                ORDER BY idx ASC
                """,
                (int(chapter_translation_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_translation_after_cancel(self, translation_id: int) -> None:
        """Normalize translation and in-flight chapter statuses after cancellation."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE chapter_translations SET text_status = 'waiting' "
                "WHERE translation_id = ? AND text_status = 'translating'",
                (int(translation_id),),
            )
            conn.execute(
                "UPDATE chapter_translations SET audio_status = 'waiting' "
                "WHERE translation_id = ? AND audio_status = 'generating'",
                (int(translation_id),),
            )
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cnt,
                    SUM(CASE WHEN text_status = 'ready' THEN 1 ELSE 0 END) AS text_cnt,
                    SUM(CASE WHEN audio_status = 'ready' THEN 1 ELSE 0 END) AS audio_cnt
                FROM chapter_translations
                WHERE translation_id = ?
                """,
                (int(translation_id),),
            ).fetchone()
            total_cnt = int(row["total_cnt"] or 0) if row else 0
            text_cnt = int(row["text_cnt"] or 0) if row else 0
            audio_cnt = int(row["audio_cnt"] or 0) if row else 0
            new_text = "ready" if total_cnt > 0 and text_cnt == total_cnt else "waiting"
            new_audio = (
                "ready" if total_cnt > 0 and audio_cnt == total_cnt else "needs_audio"
            )
            conn.execute(
                """
                UPDATE book_translations
                SET text_status = ?, audio_status = ?
                WHERE id = ?
                """,
                (new_text, new_audio, int(translation_id)),
            )

    def delete_book_translation(self, translation_id: int) -> None:
        """Delete a saved translation variant and its local audio files."""
        trans = self.get_translation(translation_id)
        if trans is None:
            return
        book_id = str(trans["book_id"])
        tgt_lang = normalize_language(str(trans["target_language"]))
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM book_translations WHERE id = ?",
                (int(translation_id),),
            )
            conn.execute(
                "DELETE FROM settings WHERE key IN (?, ?)",
                (
                    f"reading_pos:{book_id}:{int(translation_id)}",
                    f"audio_pos:{book_id}:{int(translation_id)}",
                ),
            )
            conn.execute(
                "DELETE FROM settings WHERE key = ? AND value = ?",
                (f"last_played_variant:{book_id}", str(int(translation_id))),
            )
        tdir = safe_join(self.book_dir(book_id), "translations", tgt_lang)
        if tdir.exists():
            self._safe_remove_dir(tdir)
