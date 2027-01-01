"""Main application window with 220 px sidebar, views stack, player bar, and shortcuts."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.casting import analyze_book_cast, merge_cast_with_saved
from app.core.doc_export import export_book_to_pdf
from app.core.generator import GenerationEvent
from app.core.languages import detect_book_language, get_language_option
from app.core.pdf_import import CoverImageError, sanitize_cover_file
from app.core.player_controller import PlayerController, find_segment_index_at_ms
from app.core.storage import BOOKMARK_NOTE_MAX_CHARS, BookStorage
from app.core.translation_job import TranslationEvent
from app.ui import strings
from app.ui.add_book_dialog import IMAGE_ERROR_MESSAGES, AddBookDialog, AddSourceDialog
from app.ui.book_page import BookPage
from app.ui.chapters_page import ChaptersOverlayPage
from app.ui.cover_cache import SHARED_COVER_CACHE
from app.ui.edit_book_dialog import EditBookDialog
from app.ui.import_audio_dialog import ImportAudiobookDialog
from app.ui.library_view import LibraryView
from app.ui.player_bar import PlayerBar
from app.ui.reader_view import ReaderView
from app.ui.settings_view import SettingsView
from app.ui.theme import (
    ICON_LG,
    NAV_ICON_TEXT_GAP,
    ThemeTokens,
    apply_app_palette,
    build_stylesheet,
    confirm_dialog,
    load_app_icon,
    prompt_text_dialog,
    resolve_tokens,
    set_button_icon,
    warning_dialog,
)
from app.ui.translate_dialog import TranslateDialog
from app.ui.voice_preview import (
    GenerationCoordinator,
    ModelVerifyThread,
    VoicePickerDialog,
    release_warm_engine,
)


class _GlobalKeyFilter(QObject):
    """Handles playback/media shortcuts unless user is typing inside an editable input."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window = window

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.KeyPress or not isinstance(event, QKeyEvent):
            return False
        if (
            QApplication.activeModalWidget() is not None
            or QApplication.activePopupWidget() is not None
        ):
            return False

        key = event.key()
        mods = event.modifiers()

        # Media keys always work regardless of focus
        if key in (
            Qt.Key.Key_MediaPlay,
            Qt.Key.Key_MediaPause,
            Qt.Key.Key_MediaTogglePlayPause,
        ):
            self.window.player.toggle_play_pause()
            return True
        if key == Qt.Key.Key_MediaNext:
            self.window.player.next_chapter()
            return True
        if key == Qt.Key.Key_MediaPrevious:
            self.window.player.previous_chapter()
            return True

        # Reading Mode fullscreen Exit (Esc) and toggle (F11) must work even when
        # ReaderTextEdit (a read-only QTextEdit) holds keyboard focus.
        if mods == Qt.KeyboardModifier.NoModifier:
            if key == Qt.Key.Key_Escape and self.window._reader_fullscreen:
                self.window._on_reader_fullscreen_toggled(False)
                return True
            if key == Qt.Key.Key_F11 and (
                self.window.stack.currentWidget() is self.window.reader_view
                and self.window.reader_view.stack.currentWidget()
                is self.window.reader_view.canvas
            ):
                self.window._on_reader_fullscreen_toggled(
                    not self.window._reader_fullscreen
                )
                return True

        focus = QApplication.focusWidget()
        is_text_input = isinstance(
            focus,
            (QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox),
        )

        if key == Qt.Key.Key_Left and (mods & Qt.KeyboardModifier.ControlModifier):
            self.window.player.previous_chapter()
            return True
        if key == Qt.Key.Key_Right and (mods & Qt.KeyboardModifier.ControlModifier):
            self.window.player.next_chapter()
            return True

        if is_text_input or mods not in (
            Qt.KeyboardModifier.NoModifier,
            Qt.KeyboardModifier.ShiftModifier,
        ):
            return False

        if key == Qt.Key.Key_Space and not isinstance(
            focus, (QAbstractButton, QAbstractItemView)
        ):
            self.window.player.toggle_play_pause()
            return True
        if key == Qt.Key.Key_Left:
            self.window.player.skip_back()
            return True
        if key == Qt.Key.Key_Right:
            self.window.player.skip_forward()
            return True
        if key == Qt.Key.Key_Up and not isinstance(
            focus, (QAbstractScrollArea, QSlider, QAbstractItemView)
        ):
            self.window.player.step_volume(0.05)
            return True
        if key == Qt.Key.Key_Down and not isinstance(
            focus, (QAbstractScrollArea, QSlider, QAbstractItemView)
        ):
            self.window.player.step_volume(-0.05)
            return True
        if key == Qt.Key.Key_BracketLeft:
            self.window.player.step_rate(-0.1)
            return True
        if key == Qt.Key.Key_BracketRight:
            self.window.player.step_rate(0.1)
            return True
        if key == Qt.Key.Key_R:
            self.window.toggle_reading_mode()
            return True
        if key == Qt.Key.Key_M:
            self.window.player.toggle_mute()
            return True
        if (
            key == Qt.Key.Key_Escape
            and self.window.stack.currentWidget() is self.window.chapters_page
        ):
            self.window._close_chapters_overlay()
            return True
        return False


class _ExportAudioThread(QThread):
    """Exports full combined audio or a single chapter off the GUI thread."""

    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        storage: BookStorage,
        book_id: str,
        chapter_idx: int,
        dest_path: Path,
        translation_id: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._storage = storage
        self._book_id = book_id
        self._chapter_idx = chapter_idx
        self._dest_path = dest_path
        self._translation_id = translation_id

    def run(self) -> None:
        try:
            if self._chapter_idx < 0:
                out = self._storage.export_full_audio(
                    self._book_id,
                    self._dest_path,
                    translation_id=self._translation_id,
                )
            else:
                out = self._storage.export_chapter_audio(
                    self._book_id,
                    self._chapter_idx,
                    self._dest_path,
                    translation_id=self._translation_id,
                )
            self.succeeded.emit(out.name)
        except Exception as exc:
            self.failed.emit(str(exc) or "Could not export audio.")
        finally:
            self._storage.close_thread_connection()


class _ExportDocThread(QThread):
    """Prepares document export data off the GUI thread (PDF rendering stays on GUI thread)."""

    succeeded = Signal(str)
    failed = Signal(str)
    pdf_render_requested = Signal(object)

    def __init__(
        self,
        storage: BookStorage,
        book_id: str,
        kind: str,
        dest_path: Path,
        fmt: str = "",
        translation_id: int | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._storage = storage
        self._book_id = book_id
        self._kind = kind
        self._dest_path = dest_path
        self._fmt = fmt
        self._translation_id = translation_id

    def run(self) -> None:
        try:
            if self._kind == "trans_pdf":
                title, author, chapters, lang_code = (
                    self._storage.prepare_pdf_export_payload(
                        self._book_id, self._translation_id
                    )
                )
                self.pdf_render_requested.emit(
                    (self._dest_path, title, author, chapters, lang_code)
                )
                return
            if self._kind == "trans_epub":
                out = self._storage.export_book_document(
                    self._book_id,
                    self._dest_path,
                    self._fmt,
                    translation_id=self._translation_id,
                )
                self.succeeded.emit(out.name)
                return

            src = self._storage.get_source_file(self._book_id)
            if src is not None and src.is_file():
                out = self._storage.export_original_file(self._book_id, self._dest_path)
                self.succeeded.emit(out.name)
                return

            book = self._storage.get_book(self._book_id)
            fallback_fmt = (
                "epub"
                if book is not None
                and (
                    str(book.get("source_format") or "").lower() == "epub"
                    or str(book.get("source_type") or "") == "epub_tts"
                )
                else "pdf"
            )
            if fallback_fmt == "pdf":
                title, author, chapters, lang_code = (
                    self._storage.prepare_pdf_export_payload(self._book_id, None)
                )
                self.pdf_render_requested.emit(
                    (self._dest_path, title, author, chapters, lang_code)
                )
                return
            out = self._storage.export_original_file(self._book_id, self._dest_path)
            self.succeeded.emit(out.name)
        except Exception as exc:
            self.failed.emit(str(exc) or "Could not export document.")
        finally:
            self._storage.close_thread_connection()


class MainWindow(QMainWindow):
    """Primary desktop shell for the Audioworm layout."""

    def __init__(self, storage: BookStorage, verify_models_on_start: bool = True) -> None:
        super().__init__()
        self.storage = storage
        self.tokens = resolve_tokens(self.storage.get_setting("theme", "system"))
        self._models_ok = True
        self._models_error = ""
        self._last_non_reader_nav = "library"
        self._pre_chapters_widget: QWidget | None = None
        self._reader_show_player = False
        self._export_thread: _ExportAudioThread | None = None
        self._doc_export_thread: _ExportDocThread | None = None
        self._reader_fullscreen = False
        self._pre_fs_maximized = False

        self.generator = GenerationCoordinator(self.storage, self)
        self.player = PlayerController(self.storage, self)
        self._verify_thread: ModelVerifyThread | None = None

        self.setWindowTitle(strings.APP_NAME)
        self.setWindowIcon(load_app_icon())
        self.setMinimumSize(1000, 640)
        self._restore_geometry()

        central = QWidget(self)
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Sidebar (220 px)
        self.sidebar = QFrame(central)
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(self.tokens.sidebar_width)
        sb_layout = QVBoxLayout(self.sidebar)
        sb_layout.setContentsMargins(16, 16, 16, 16)
        sb_layout.setSpacing(8)

        self.nav_library = QPushButton(strings.NAV_LIBRARY, self.sidebar)
        self.nav_library.setObjectName("NavButton")
        self.nav_library.setAccessibleName(strings.NAV_LIBRARY)
        self.nav_library.setToolTip(f"{strings.NAV_LIBRARY}")
        self.nav_library.clicked.connect(lambda: self._switch_nav("library"))
        sb_layout.addWidget(self.nav_library)

        self.nav_reader = QPushButton(strings.NAV_READING_MODE, self.sidebar)
        self.nav_reader.setObjectName("NavButton")
        self.nav_reader.setAccessibleName(strings.NAV_READING_MODE)
        self.nav_reader.setToolTip(f"{strings.NAV_READING_MODE} (R)")
        self.nav_reader.clicked.connect(lambda: self._switch_nav("reader"))
        sb_layout.addWidget(self.nav_reader)

        self.nav_settings = QPushButton(strings.NAV_SETTINGS, self.sidebar)
        self.nav_settings.setObjectName("NavButton")
        self.nav_settings.setAccessibleName(strings.NAV_SETTINGS)
        self.nav_settings.setToolTip(f"{strings.NAV_SETTINGS}")
        self.nav_settings.clicked.connect(lambda: self._switch_nav("settings"))
        sb_layout.addWidget(self.nav_settings)

        sb_layout.addStretch(1)
        body.addWidget(self.sidebar)

        # Stacked main content
        self.stack = QStackedWidget(central)
        self.library_view = LibraryView(self.storage, self.tokens, self.stack)
        self.book_page = BookPage(self.storage, self.tokens, self.stack)
        self.reader_view = ReaderView(self.storage, self.player, self.tokens, self.stack)
        self.settings_view = SettingsView(self.storage, self.tokens, self.stack)
        self.chapters_page = ChaptersOverlayPage(
            self.storage, self.player, self.tokens, self.stack
        )

        self.stack.addWidget(self.library_view)
        self.stack.addWidget(self.book_page)
        self.stack.addWidget(self.reader_view)
        self.stack.addWidget(self.settings_view)
        self.stack.addWidget(self.chapters_page)
        body.addWidget(self.stack, 1)

        outer.addLayout(body, 1)

        # Persistent bottom player bar (104 px)
        self.player_bar = PlayerBar(self.storage, self.player, self.tokens, central)
        outer.addWidget(self.player_bar)

        # Floating toast banner (bottom-right)
        self.toast = QLabel("", self)
        self.toast.setObjectName("ElevatedPanel")
        self.toast.setContentsMargins(16, 10, 16, 10)
        self.toast.setWordWrap(True)
        self.toast.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.toast.setMaximumWidth(520)
        self.toast.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.toast.hide()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._wire_signals()
        self._lib_pb_key: tuple[str, int | None, int] | None = None
        self._lib_pb_total_dur: int = 0
        self._lib_pb_completed_ms: int = 0
        self._lib_last_sync_sig: tuple[str | None, bool, int | None] | None = None
        self._wire_shortcuts()
        self._apply_theme(self.tokens, initial=True)
        self._switch_nav("library")

        self._key_filter = _GlobalKeyFilter(self)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.installEventFilter(self._key_filter)

        if verify_models_on_start:
            QTimer.singleShot(500, self._start_model_verify)
        QTimer.singleShot(60, self._restore_last_played)

    def _start_model_verify(self) -> None:
        self._verify_thread = ModelVerifyThread(self)
        self._verify_thread.verified.connect(self._on_models_verified)
        self._verify_thread.finished.connect(self._on_verify_thread_finished)
        self._verify_thread.start()

    def _on_verify_thread_finished(self) -> None:
        worker = self._verify_thread
        self._verify_thread = None
        if worker is not None:
            worker.deleteLater()

    def _restore_last_played(self) -> None:
        if self.player.book_id is not None:
            return
        last_id = self.storage.get_last_played_book_id()
        if last_id:
            last_tid = self.storage.get_last_played_variant(last_id)
            self.player.load_book(last_id, autoplay=False, translation_id=last_tid)

    def _wire_signals(self) -> None:
        self.library_view.add_book_requested.connect(self._open_add_book_dialog)
        self.library_view.open_book_requested.connect(self._open_book_page)
        self.library_view.play_book_requested.connect(self._play_book)
        self.library_view.translate_book_requested.connect(self._open_translate_dialog)
        self.library_view.edit_book_requested.connect(self._edit_book_metadata)
        self.library_view.change_cover_requested.connect(self._change_cover_for_book)
        self.library_view.regenerate_book_requested.connect(
            lambda bid: self._prompt_generate(bid, regenerate=True)
        )
        self.library_view.before_book_removed.connect(self._release_book_resources)
        self.library_view.book_removed.connect(self._on_book_removed)

        self.book_page.back_requested.connect(lambda: self._switch_nav("library"))
        self.book_page.play_variant_requested.connect(self._play_book_chapter_variant)
        self.book_page.chapter_force_play_requested.connect(
            lambda bid, ci, tid: self._play_book_chapter_variant(
                bid, ci, tid, force_play=True
            )
        )
        self.book_page.bookmark_play_variant_requested.connect(self._play_bookmark)
        self.book_page.bookmark_read_requested.connect(self._read_bookmark)
        self.book_page.bookmarks_changed.connect(self._on_book_page_bookmarks_changed)
        self.book_page.reading_mode_variant_requested.connect(
            lambda bid, tid: self._open_reader_for_book_variant(
                bid, tid, from_book_page=True
            )
        )
        self.book_page.edit_requested.connect(self._edit_book_metadata)
        self.book_page.change_cover_requested.connect(self._change_cover_for_book)
        self.book_page.export_variant_requested.connect(self._export_audio)
        self.book_page.generate_requested.connect(
            lambda bid: self._prompt_generate(bid, regenerate=False)
        )
        self.book_page.generate_translation_requested.connect(
            self._prompt_generate_translation
        )
        self.book_page.regenerate_translation_requested.connect(
            lambda bid, tid: self._prompt_generate_translation(bid, tid, regenerate=True)
        )
        self.book_page.translate_requested.connect(self._open_translate_dialog)
        self.book_page.before_translation_deleted.connect(
            self._release_translation_resources
        )
        self.book_page.translation_deleted.connect(self._on_translation_deleted)
        self.book_page.regenerate_requested.connect(
            lambda bid: self._prompt_generate(bid, regenerate=True)
        )
        self.book_page.pause_resume_requested.connect(self.generator.toggle_pause)
        self.book_page.cancel_generation_requested.connect(self.generator.cancel)
        self.book_page.before_book_removed.connect(self._release_book_resources)
        self.book_page.book_removed.connect(self._on_book_removed)

        self.player_bar.open_book_requested.connect(self._open_player_book_page)
        self.player_bar.reading_mode_toggled.connect(self.toggle_reading_mode)
        self.player_bar.chapters_toggled.connect(self._toggle_chapters_overlay)
        self.player_bar.bookmark_requested.connect(self._add_bookmark)
        self.reader_view.show_player_toggled.connect(self._on_reader_show_player)
        self.reader_view.fullscreen_toggled.connect(self._on_reader_fullscreen_toggled)
        self.reader_view.back_requested.connect(self._on_reader_back_requested)
        self.reader_view.translate_requested.connect(self._open_translate_dialog)
        self.reader_view.generate_translation_requested.connect(
            self._prompt_generate_translation
        )
        self.reader_view.export_doc_requested.connect(self._export_reader_document)
        self.reader_view.bookmark_saved.connect(
            lambda _bid: self.show_toast("Bookmark saved.")
        )
        self.reader_view.bookmarks_changed.connect(self._on_reader_bookmarks_changed)
        self.reader_view.stack.currentChanged.connect(self._on_reader_stack_changed)
        self.chapters_page.chapter_selected.connect(self._on_overlay_chapter_selected)
        self.chapters_page.toggle_play_requested.connect(self.player.toggle_play_pause)
        self.chapters_page.export_chapter_requested.connect(self._export_audio)
        self.player.book_changed.connect(self._on_player_book_changed)
        self.player.chapter_changed.connect(self._on_player_chapter_changed)
        self.player.playback_state_changed.connect(self._on_player_state_changed)
        self.player.position_updated.connect(self._on_player_position_updated)
        self.player.error_occurred.connect(self.show_toast)

        self.generator.event_received.connect(self._on_generation_event)
        self.generator.state_changed.connect(self._on_generation_state_changed)
        self.generator.translation_event_received.connect(self._on_translation_event)
        self.generator.translation_state_changed.connect(self._on_translation_state_changed)

        self.settings_view.theme_changed.connect(self._on_theme_changed)
        self.settings_view.clear_data_requested.connect(self._clear_all_data)

    def _wire_shortcuts(self) -> None:
        sc_add = QShortcut(QKeySequence("Ctrl+O"), self)
        sc_add.activated.connect(self._open_add_book_dialog)

        sc_search = QShortcut(QKeySequence("Ctrl+F"), self)
        sc_search.activated.connect(self._focus_search)

        sc_bm = QShortcut(QKeySequence("Ctrl+B"), self)
        sc_bm.activated.connect(self._shortcut_add_bookmark)

    def _focus_search(self) -> None:
        self._switch_nav("library")
        self.library_view.search_input.setFocus()

    def _on_theme_changed(self, pref: str) -> None:
        self._apply_theme(resolve_tokens(pref))

    def _apply_theme(self, tokens: ThemeTokens, initial: bool = False) -> None:
        if not initial and tokens == self.tokens:
            return
        self.tokens = tokens
        app = QApplication.instance()
        self.setUpdatesEnabled(False)
        try:
            if isinstance(app, QApplication):
                apply_app_palette(app, tokens)
                # Clearing before applying avoids Qt6's slow incremental repolish
                if not initial:
                    app.setStyleSheet("")
                app.setStyleSheet(build_stylesheet(tokens))
            self.library_view.apply_theme(tokens, rerender=not initial)
            self.book_page.apply_theme(tokens)
            self.reader_view.apply_theme(tokens, rerender=not initial)
            self.chapters_page.apply_theme(tokens)
            self.player_bar.apply_theme(tokens)
            self.settings_view.apply_theme(tokens)
            self._refresh_nav_icons()
        finally:
            self.setUpdatesEnabled(True)

    def _refresh_nav_icons(self) -> None:
        mapping = [
            (self.nav_library, "library"),
            (self.nav_reader, "book-open"),
            (self.nav_settings, "settings"),
        ]
        for btn, icon_name in mapping:
            active = btn.property("active") == "true"
            color = self.tokens.brand_text if active else self.tokens.text_secondary
            set_button_icon(btn, icon_name, color, size=ICON_LG, gap=NAV_ICON_TEXT_GAP)

    def _switch_nav(self, target: str) -> None:
        if self._reader_fullscreen:
            self._on_reader_fullscreen_toggled(False)
        self.nav_library.setProperty("active", "true" if target == "library" else "false")
        self.nav_reader.setProperty("active", "true" if target == "reader" else "false")
        self.nav_settings.setProperty("active", "true" if target == "settings" else "false")
        for btn in (self.nav_library, self.nav_reader, self.nav_settings):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_nav_icons()
        self.player_bar.set_reader_active(target == "reader")
        self.player_bar.set_chapters_active(False)
        self._pre_chapters_widget = None

        if target == "library":
            self._last_non_reader_nav = "library"
            self.library_view.refresh()
            self.stack.setCurrentWidget(self.library_view)
        elif target == "reader":
            self._reader_show_player = True
            self.stack.setCurrentWidget(self.reader_view)
            self.reader_view.show_shelf()
        elif target == "settings":
            self._last_non_reader_nav = "settings"
            self.settings_view.refresh()
            self.stack.setCurrentWidget(self.settings_view)
        self._sync_player_bar_visibility()

    def _on_reader_stack_changed(self, _idx: int) -> None:
        if self.reader_view.stack.currentWidget() is self.reader_view.shelf_page:
            self._reader_show_player = True
        self._sync_player_bar_visibility()

    def _on_reader_show_player(self, visible: bool) -> None:
        self._reader_show_player = bool(visible)
        if (
            self._reader_show_player
            and self.reader_view._book_id
            and self.reader_view._has_ready_audio
        ):
            bid = self.reader_view._book_id
            tid = self.reader_view._translation_id
            if self.player.book_id != bid or self.player.translation_id != tid:
                ch_idx = self.reader_view._current_chapter_idx
                pos_ms: int | None = 0
                if tid is None:
                    book = self.storage.get_book(bid)
                    if book is not None and int(book.get("current_chapter") or 0) == ch_idx:
                        pos_ms = None
                self.player.load_book(
                    bid,
                    chapter_idx=ch_idx,
                    position_ms=pos_ms,
                    autoplay=False,
                    translation_id=tid,
                )
        self._sync_player_bar_visibility()

    def _on_reader_fullscreen_toggled(self, active: bool) -> None:
        in_reader_canvas = (
            self.stack.currentWidget() is self.reader_view
            and self.reader_view.stack.currentWidget() is self.reader_view.canvas
        )
        want = bool(active) and in_reader_canvas
        self._reader_fullscreen = want
        self.reader_view.set_fullscreen_state(want)
        self.sidebar.setVisible(not want)
        self._sync_player_bar_visibility()
        if want:
            if not self.isFullScreen():
                self._pre_fs_maximized = self.isMaximized()
                self.showFullScreen()
            self.show_toast("Full screen · Press Esc or F11 to exit")
        else:
            if self.isFullScreen():
                if self._pre_fs_maximized:
                    self.showMaximized()
                else:
                    self.showNormal()

    def _sync_player_bar_visibility(self) -> None:
        in_reader = self.stack.currentWidget() is self.reader_view
        in_reader_canvas = (
            in_reader and self.reader_view.stack.currentWidget() is self.reader_view.canvas
        )
        hide_in_reader = in_reader_canvas and (
            not self._reader_show_player or self._reader_fullscreen
        )
        self.player_bar.setVisible(self.player.book_id is not None and not hide_in_reader)

    def toggle_reading_mode(self) -> None:
        if self.stack.currentWidget() is self.reader_view:
            if self._reader_fullscreen:
                self._on_reader_fullscreen_toggled(False)
            if self._last_non_reader_nav == "book" and self.book_page._book_id:
                self._open_book_page(self.book_page._book_id)
            else:
                self._switch_nav("library")
        else:
            if self.stack.currentWidget() is self.book_page and self.book_page._book_id:
                book = self.storage.get_book(self.book_page._book_id)
                if book and book.get("has_text"):
                    self._last_non_reader_nav = "book"
                    self._open_reader_for_book_variant(
                        self.book_page._book_id,
                        self.book_page.selected_translation_id(),
                        from_book_page=True,
                    )
                    return
            elif self.player.book_id:
                book = self.storage.get_book(self.player.book_id)
                if book and book.get("has_text"):
                    self._open_reader_for_book_variant(
                        self.player.book_id,
                        self.player.translation_id,
                        from_book_page=False,
                    )
                    return
            self._switch_nav("reader")

    def _open_add_book_dialog(self) -> None:
        chooser = AddSourceDialog(self.tokens, parent=self)
        try:
            if not chooser.exec():
                return
            selected_kind = chooser.selected_kind
        finally:
            chooser.deleteLater()
        if selected_kind == "audio":
            self._open_import_audiobook_dialog()
            return
        active_task: tuple[str, str] | None = None
        if self.generator.is_translating():
            tid_bid = self.generator.active_translation_book_id
            tbook = self.storage.get_book(tid_bid) if tid_bid else None
            active_task = (
                "translating",
                str(tbook["title"]) if tbook else "Another book",
            )
        elif self.generator.is_generating():
            gid_bid = self.generator.active_book_id
            gbook = self.storage.get_book(gid_bid) if gid_bid else None
            active_task = (
                "generating",
                str(gbook["title"]) if gbook else "Another book",
            )
        dlg = AddBookDialog(
            self.storage,
            self.tokens,
            models_ok=self._models_ok,
            parent=self,
            active_task=active_task,
        )
        self._active_add_dialog = dlg
        dlg.book_saved.connect(self._on_book_saved)
        try:
            dlg.exec()
        finally:
            self._active_add_dialog = None
            dlg.deleteLater()

    def _open_import_audiobook_dialog(self) -> None:
        dlg = ImportAudiobookDialog(self.storage, self.tokens, parent=self)
        dlg.audiobook_imported.connect(self._on_audiobook_imported)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _on_audiobook_imported(self, book_id: str) -> None:
        self.library_view.refresh()
        self.settings_view.mark_storage_dirty()
        self.show_toast("Audiobook added to Library.")
        self._open_book_page(book_id)

    def _on_book_saved(
        self, book_id: str, start_generation: bool, voice: str, speed: float
    ) -> None:
        self.library_view.refresh()
        self.settings_view.mark_storage_dirty()
        add_dlg = getattr(self, "_active_add_dialog", None)
        pending_trans = add_dlg.pending_translation() if add_dlg is not None else None
        if pending_trans is not None:
            src_lang, tgt_lang, t_style, want_audio = pending_trans
            want_orig_audio = bool(start_generation and not want_audio)
            if (want_audio or want_orig_audio) and not self._models_ok:
                self.show_toast(self._models_error or "Model verification failed.")
            elif self.generator.is_busy():
                self.show_toast(
                    "Saved to library. Start translation once the current task finishes."
                )
            else:
                tid = self.generator.start_translation(
                    book_id,
                    src_lang,
                    tgt_lang,
                    generate_audio=want_audio,
                    generate_original_audio=want_orig_audio,
                    voice=str(t_style["voice"]),
                    speed=float(t_style["speed"]),  # type: ignore[arg-type]
                    device_mode=str(t_style["device_mode"]),
                    accent=str(t_style["accent"]),
                    accent_strength=float(t_style["accent_strength"]),  # type: ignore[arg-type]
                    emotion=str(t_style["emotion"]),
                    emotion_strength=float(t_style["emotion_strength"]),  # type: ignore[arg-type]
                    pitch=float(t_style["pitch"]),  # type: ignore[arg-type]
                    expressiveness=float(t_style["expressiveness"]),  # type: ignore[arg-type]
                )
                if tid is not None and not want_orig_audio:
                    self.book_page.select_translation(tid)
                t_opt = get_language_option(tgt_lang)
                self.show_toast(
                    f"Translating to {t_opt.label} and generating original audio."
                    if want_orig_audio
                    else f"Translating to {t_opt.label} in the background."
                )
        elif start_generation:
            if not self._models_ok:
                self.show_toast(self._models_error or "Model verification failed.")
            elif self.generator.is_busy():
                self.show_toast(
                    "Saved to library. Start audio generation once the current task finishes."
                )
            else:
                book = self.storage.get_book(book_id)
                style_args: dict[str, object] = {}
                if book is not None:
                    style_args = {
                        "engine": str(book.get("engine") or ""),
                        "device_mode": str(book.get("device_mode") or "auto"),
                        "language": str(
                            book.get("language") or self.storage.get_default_language()
                        ),
                        "accent": str(book.get("accent") or "auto"),
                        "accent_strength": (
                            1.0
                            if book.get("accent_strength") is None
                            else float(book["accent_strength"])
                        ),
                        "emotion": str(book.get("emotion") or "neutral"),
                        "emotion_strength": (
                            1.0
                            if book.get("emotion_strength") is None
                            else float(book["emotion_strength"])
                        ),
                        "pitch": float(book.get("pitch") or 0.0),
                        "expressiveness": float(book.get("expressiveness") or 0.0),
                    }
                self.generator.start_book(
                    book_id, voice=voice, speed=speed, regenerate=False, **style_args  # type: ignore[arg-type]
                )
                self.show_toast("Generating audiobook in the background.")
        else:
            self.show_toast("Book added to Library.")
        self._open_book_page(book_id)

    def _toggle_chapters_overlay(self) -> None:
        if self.stack.currentWidget() is self.chapters_page:
            self._close_chapters_overlay()
            return
        if not self.player.book_id:
            return
        self._pre_chapters_widget = self.stack.currentWidget()
        self.chapters_page.refresh(scroll_to_active=True)
        self.stack.setCurrentWidget(self.chapters_page)
        self.player_bar.set_chapters_active(True)
        self._sync_player_bar_visibility()

    def _close_chapters_overlay(self) -> None:
        self.player_bar.set_chapters_active(False)
        target = self._pre_chapters_widget
        self._pre_chapters_widget = None
        if (
            target is not None
            and target is not self.chapters_page
            and self.stack.indexOf(target) != -1
        ):
            self.stack.setCurrentWidget(target)
        else:
            self._switch_nav("library")
        self._sync_player_bar_visibility()

    def _on_overlay_chapter_selected(self, chapter_idx: int) -> None:
        if self.player.current_chapter_idx == chapter_idx:
            if not self.player.is_playing():
                self.player.toggle_play_pause()
        else:
            self.player.load_chapter(chapter_idx, start_ms=0, autoplay=True)
        if self.stack.currentWidget() is self.chapters_page:
            self.chapters_page.sync_playback_state(
                self.player.current_chapter_idx if self.player.book_id else None,
                self.player.is_playing(),
            )

    def _open_player_book_page(self, book_id: str) -> None:
        target_tid = self.player.translation_id if self.player.book_id == book_id else None
        self._open_book_page(book_id)
        if (
            target_tid is not None
            and self.book_page.selected_translation_id() != target_tid
        ):
            self.book_page.select_translation(target_tid)

    def _open_book_page(self, book_id: str) -> None:
        self.player_bar.set_chapters_active(False)
        self._pre_chapters_widget = None
        self._last_non_reader_nav = "book"
        is_gen = self.generator.is_generating(book_id)
        is_trans = self.generator.is_translating(book_id)
        is_queued = self.generator.has_queued_audio(book_id)
        playing_ch = (
            self.player.current_chapter_idx if self.player.book_id == book_id else None
        )
        self.book_page.load_book(
            book_id,
            is_generating=is_gen,
            is_translating=is_trans,
            is_audio_queued=is_queued,
            is_paused=self.generator.is_paused(),
            playing_chapter_idx=playing_ch,
            is_playing=self.player.is_playing(),
            loaded_book_id=self.player.book_id,
            loaded_translation_id=self.player.translation_id,
        )
        self._sync_book_page_playback()
        last_tev = self.generator.last_translation_event
        if is_trans and self.generator.is_cancelling_translation(book_id):
            self.book_page.set_cancelling_translation(True)
        elif is_trans and last_tev is not None and last_tev.book_id == book_id:
            self.book_page.update_translation_event(
                last_tev, is_paused=self.generator.is_paused()
            )
        last_gev = self.generator.last_event
        if is_gen and self.generator.is_cancelling_generation(book_id):
            self.book_page.set_cancelling_generation(True)
        elif is_gen and last_gev is not None and last_gev.book_id == book_id:
            self.book_page.update_generation_event(
                last_gev, is_paused=self.generator.is_paused()
            )
        self.player_bar.set_reader_active(False)
        self.stack.setCurrentWidget(self.book_page)
        self._sync_player_bar_visibility()

    def _play_book(self, book_id: str) -> None:
        if self.player.book_id == book_id and self.player.translation_id is None:
            self.player.toggle_play_pause()
            return
        self.player.load_book(book_id, autoplay=True)

    def _play_book_chapter(self, book_id: str, chapter_idx: int) -> None:
        self._play_book_chapter_variant(book_id, chapter_idx, None)

    def _play_book_chapter_variant(
        self,
        book_id: str,
        chapter_idx: int,
        translation_id: object,
        *,
        force_play: bool = False,
    ) -> None:
        tid = int(translation_id) if translation_id is not None else None
        if chapter_idx < 0:
            if self.player.book_id == book_id and self.player.translation_id == tid:
                ch = self.player.current_chapter()
                if ch is not None and ch.get("status") == "ready":
                    self.player.toggle_play_pause()
                    return
            self.player.load_book(book_id, autoplay=True, translation_id=tid)
        else:
            if (
                self.player.book_id == book_id
                and self.player.translation_id == tid
                and self.player.current_chapter_idx == chapter_idx
            ):
                ch = self.player.current_chapter()
                if ch is not None and ch.get("status") == "ready":
                    if force_play:
                        if not self.player.is_playing():
                            self.player.toggle_play_pause()
                    else:
                        self.player.toggle_play_pause()
                    return
            self.player.load_book(
                book_id,
                chapter_idx=chapter_idx,
                position_ms=0,
                autoplay=True,
                translation_id=tid,
            )

    def _play_bookmark(
        self,
        book_id: str,
        chapter_idx: int,
        position_ms: int,
        translation_id: object = None,
    ) -> None:
        tid = int(translation_id) if translation_id is not None else None
        self.player.load_book(
            book_id,
            chapter_idx=chapter_idx,
            position_ms=position_ms,
            autoplay=True,
            translation_id=tid,
        )

    def _read_bookmark(self, book_id: str, bookmark: object) -> None:
        if not isinstance(bookmark, dict):
            return
        book = self.storage.get_book(book_id)
        if book is None or not book.get("has_text"):
            return
        self._last_non_reader_nav = "book"
        self._open_reader_for_book_variant(
            book_id, bookmark.get("translation_id"), from_book_page=True
        )
        self.reader_view.jump_to_bookmark(bookmark)

    def _on_reader_bookmarks_changed(self, book_id: str) -> None:
        if self.book_page._book_id == book_id:
            self.book_page._render_bookmarks()

    def _on_book_page_bookmarks_changed(self, book_id: str) -> None:
        if self.reader_view._book_id == book_id:
            self.reader_view._refresh_bookmarks()

    def _shortcut_add_bookmark(self) -> None:
        if (
            self.stack.currentWidget() is self.reader_view
            and self.reader_view.stack.currentWidget() is self.reader_view.canvas
        ):
            self.reader_view.add_bookmark_at_current_position()
        else:
            self._add_bookmark()

    def _add_bookmark(
        self, *, prompt_note: bool = True, note: str | None = None
    ) -> int | None:
        book_id = self.player.book_id
        translation_id = self.player.translation_id
        if book_id:
            ch_idx = self.player.current_chapter_idx
            pos_ms = self.player.position_ms()
            char_offset = -1
            excerpt = ""
            segs = self.player.segments
            seg_idx = self.player.active_segment_idx
            if seg_idx < 0 and segs:
                resolved = find_segment_index_at_ms(segs, pos_ms)
                seg_idx = resolved if resolved is not None else 0
            if 0 <= seg_idx < len(segs):
                raw_cs = segs[seg_idx].get("char_start")
                char_offset = int(raw_cs) if raw_cs is not None else -1
                excerpt = str(segs[seg_idx].get("text") or "")
        elif (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id is not None
        ):
            book_id = self.book_page._book_id
            translation_id = self.book_page.selected_translation_id()
            ch_idx = 0
            pos_ms = 0
            char_offset = -1
            excerpt = ""
        else:
            return None

        if prompt_note and note is None:
            entered, ok = prompt_text_dialog(
                self,
                "Add bookmark",
                "Note (optional)",
                tokens=self.tokens,
                confirm_label="Save bookmark",
                max_length=BOOKMARK_NOTE_MAX_CHARS,
            )
            if not ok:
                return None
            chosen_note = entered
        else:
            chosen_note = note or ""

        bm_id = self.storage.add_bookmark(
            book_id,
            ch_idx,
            pos_ms,
            chosen_note,
            char_offset=char_offset,
            translation_id=translation_id,
            excerpt=excerpt,
        )
        if self.book_page._book_id == book_id:
            self.book_page._render_bookmarks()
        if self.reader_view._book_id == book_id:
            self.reader_view._refresh_bookmarks()
        self.show_toast("Bookmark saved.")
        return bm_id

    def _on_player_book_changed(self, _book_id: str) -> None:
        self._sync_player_bar_visibility()
        self._sync_book_page_playback()
        self._sync_library_playback()
        if self.stack.currentWidget() is self.chapters_page:
            self.chapters_page.refresh(scroll_to_active=True)

    def _on_player_state_changed(self, _playing: bool) -> None:
        self._sync_book_page_playback()
        self._sync_library_playback()
        if self.stack.currentWidget() is self.chapters_page:
            self.chapters_page.sync_playback_state(
                self.player.current_chapter_idx if self.player.book_id else None,
                self.player.is_playing(),
            )

    def _on_player_position_updated(self, pos_ms: int, _dur_ms: int) -> None:
        if (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id == self.player.book_id
            and self.player.book_id is not None
        ):
            self.book_page.sync_playback_state(
                self.player.book_id,
                self.player.translation_id,
                self.player.current_chapter_idx,
                self.player.is_playing(),
                position_ms=pos_ms,
            )
        elif (
            self.stack.currentWidget() is self.library_view
            and self.player.book_id is not None
        ):
            self._sync_library_playback(position_ms=pos_ms)

    def _sync_library_playback(self, *, position_ms: int | None = None) -> None:
        pct: int | None = None
        bid = self.player.book_id
        tid = self.player.translation_id
        if bid and tid is None:
            cur_ch = self.player.current_chapter_idx
            cache_key = (bid, tid, cur_ch)
            if cache_key != self._lib_pb_key:
                self._lib_pb_key = cache_key
                book = self.storage.get_book(bid)
                if book is not None:
                    self._lib_pb_total_dur = int(book.get("total_duration_ms") or 0)
                    if cur_ch == int(book.get("current_chapter") or 0):
                        self._lib_pb_completed_ms = int(
                            book.get("completed_duration_ms") or 0
                        )
                    else:
                        chs = self.storage.get_chapters(bid, include_text=False)
                        self._lib_pb_completed_ms = sum(
                            int(c.get("duration_ms") or 0)
                            for c in chs
                            if int(c["idx"]) < cur_ch
                        )
                else:
                    self._lib_pb_total_dur = 0
                    self._lib_pb_completed_ms = 0
            total_dur = self._lib_pb_total_dur
            if total_dur > 0:
                pos = position_ms if position_ms is not None else self.player.position_ms()
                elapsed = self._lib_pb_completed_ms + max(0, int(pos))
                pct = (
                    0
                    if elapsed <= 0
                    else max(1, min(100, int(round((elapsed / total_dur) * 100))))
                )
        else:
            self._lib_pb_key = None
        playing = self.player.is_playing()
        sig = (bid, playing, pct)
        if sig == self._lib_last_sync_sig:
            return
        self._lib_last_sync_sig = sig
        self.library_view.sync_playback_state(
            bid,
            playing,
            progress_pct=pct,
        )

    def _sync_book_page_playback(self) -> None:
        if self.book_page._book_id is not None:
            self.book_page.sync_playback_state(
                self.player.book_id,
                self.player.translation_id,
                self.player.current_chapter_idx if self.player.book_id else None,
                self.player.is_playing(),
                position_ms=self.player.position_ms() if self.player.book_id else None,
            )

    def _on_player_chapter_changed(self, ch_idx: int) -> None:
        if (
            self.book_page._book_id == self.player.book_id
            and self.player.book_id is not None
        ):
            self.book_page.sync_playback_state(
                self.player.book_id,
                self.player.translation_id,
                ch_idx,
                self.player.is_playing(),
                position_ms=self.player.position_ms(),
            )
        if self.stack.currentWidget() is self.chapters_page:
            self.chapters_page.sync_playback_state(
                ch_idx if self.player.book_id else None,
                self.player.is_playing(),
            )
        self._sync_library_playback()

    def _on_reader_back_requested(self) -> None:
        if self._reader_fullscreen:
            self._on_reader_fullscreen_toggled(False)
        if self.reader_view._return_to_book_page and self.reader_view._book_id:
            bid = self.reader_view._book_id
            tid = self.reader_view._translation_id
            self._reader_show_player = False
            self.reader_view.reset_show_player()
            self.book_page._selected_translation_id = tid
            self._open_book_page(bid)

    def _open_reader_for_book(self, book_id: str) -> None:
        self._open_reader_for_book_variant(book_id, None, from_book_page=False)

    def _open_reader_for_book_variant(
        self,
        book_id: str,
        translation_id: object,
        *,
        from_book_page: bool = False,
    ) -> None:
        book = self.storage.get_book(book_id)
        if book is None or not book.get("has_text"):
            return
        tid = int(translation_id) if translation_id is not None else None
        self.nav_library.setProperty("active", "false")
        self.nav_reader.setProperty("active", "true")
        self.nav_settings.setProperty("active", "false")
        for btn in (self.nav_library, self.nav_reader, self.nav_settings):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_nav_icons()
        self.player_bar.set_reader_active(True)
        self.player_bar.set_chapters_active(False)
        self._pre_chapters_widget = None
        ch_idx = (
            self.player.current_chapter_idx
            if self.player.book_id == book_id and self.player.translation_id == tid
            else None
        )
        self._reader_show_player = True
        self.stack.setCurrentWidget(self.reader_view)
        self.reader_view.open_book(
            book_id, ch_idx, translation_id=tid, from_book_page=from_book_page
        )
        self.reader_view.set_book_job_active(
            book_id, self.generator.is_audio_busy_or_queued(book_id)
        )
        last_tev = self.generator.last_translation_event
        if (
            self.generator.is_translating(book_id)
            and last_tev is not None
            and last_tev.book_id == book_id
            and last_tev.message
        ):
            self.reader_view.update_translation_progress(
                book_id, last_tev.translation_id, last_tev.message, active=True
            )
        self._sync_player_bar_visibility()

    def _on_models_verified(self, ok: bool, message: str) -> None:
        self._models_ok = ok
        self._models_error = message
        if not ok:
            self.storage.logger.error("Startup model verification failed")
            self.show_toast(message)
            return
        incomplete = self.storage.list_incomplete_generating_books()
        if incomplete and not self.generator.is_busy():
            resumed_id = incomplete[0]
            if self.generator.resume_book(resumed_id):
                self.show_toast("Resuming previous audiobook generation.")
                return
        incomplete_trans = self.storage.list_incomplete_translations()
        if incomplete_trans and not self.generator.is_busy():
            from app.core.translator import is_translation_model_available

            tr = incomplete_trans[0]
            t_id = int(tr["id"])
            t_book_id = str(tr["book_id"])
            t_text_status = str(tr.get("text_status") or "")
            t_audio_status = str(tr.get("audio_status") or "")
            t_opt = get_language_option(str(tr["target_language"]))
            if t_text_status == "ready" and t_audio_status == "generating":
                if self.generator.start_translation_audio(
                    t_book_id,
                    t_id,
                    regenerate=False,
                    voice=str(tr.get("voice") or "zonos_savannah"),
                    speed=float(tr.get("speed") or 1.0),
                    device_mode=str(tr.get("device_mode") or "auto"),
                    accent=str(tr.get("accent") or "auto"),
                    accent_strength=(
                        1.0
                        if tr.get("accent_strength") is None
                        else float(tr["accent_strength"])
                    ),
                    emotion=str(tr.get("emotion") or "neutral"),
                    emotion_strength=(
                        1.0
                        if tr.get("emotion_strength") is None
                        else float(tr["emotion_strength"])
                    ),
                    pitch=float(tr.get("pitch") or 0.0),
                    expressiveness=float(tr.get("expressiveness") or 0.0),
                ):
                    self.show_toast(f"Resuming {t_opt.label} audiobook generation.")
            elif is_translation_model_available():
                want_audio = t_audio_status == "generating"
                started_tid = self.generator.start_translation(
                    t_book_id,
                    str(tr.get("source_language") or "en_us"),
                    str(tr["target_language"]),
                    generate_audio=want_audio,
                    voice=str(tr.get("voice") or "zonos_savannah"),
                    speed=float(tr.get("speed") or 1.0),
                    device_mode=str(tr.get("device_mode") or "auto"),
                    accent=str(tr.get("accent") or "auto"),
                    accent_strength=(
                        1.0
                        if tr.get("accent_strength") is None
                        else float(tr["accent_strength"])
                    ),
                    emotion=str(tr.get("emotion") or "neutral"),
                    emotion_strength=(
                        1.0
                        if tr.get("emotion_strength") is None
                        else float(tr["emotion_strength"])
                    ),
                    pitch=float(tr.get("pitch") or 0.0),
                    expressiveness=float(tr.get("expressiveness") or 0.0),
                )
                if started_tid is not None:
                    self.show_toast(f"Resuming {t_opt.label} translation.")
            else:
                self.storage.mark_translation_after_cancel(t_id)

    def _prompt_generate(self, book_id: str, regenerate: bool) -> None:
        if not self._models_ok:
            warning_dialog(
                self,
                strings.APP_NAME,
                self._models_error or "Model verification failed.",
                tokens=self.tokens,
            )
            return
        if self.generator.is_busy():
            self.show_toast("Please wait for the current task to finish.")
            return
        book = self.storage.get_book(book_id)
        if book is None:
            return
        if str(book.get("source_type") or "pdf_tts") == "imported_audio":
            return
        if regenerate:
            if not confirm_dialog(
                self,
                strings.ACTION_REGENERATE_AUDIO,
                f"Regenerate audio for \"{book['title']}\"? Existing audio will be replaced.",
                tokens=self.tokens,
                confirm_label="Regenerate",
            ):
                return
            if self.player.book_id == book_id and self.player.translation_id is None:
                self.player.clear_book()
                self.player_bar.hide()

        book_engine = str(book.get("engine") or "") or None
        book_device = str(
            book.get("device_mode") or self.storage.get_device_mode() or "auto"
        )
        preview_text = self.storage.get_preview_text(book_id)
        book_language = str(book.get("language") or detect_book_language(preview_text)[0])
        chapters = self.storage.get_chapters(book_id, include_text=True)
        texts = [str(c.get("text") or "") for c in chapters]
        saved_cast = self.storage.get_book_cast(book_id)
        dlg = VoicePickerDialog(
            self.tokens,
            str(book["title"]),
            preview_text,
            str(book.get("voice") or "zonos_savannah"),
            float(book.get("speed") or 1.0),
            default_smart_voice=bool(book.get("smart_voice")),
            parent=self,
            default_engine=book_engine,
            default_device_mode=book_device,
            default_language=book_language,
            default_accent=str(book.get("accent") or "auto"),
            default_accent_strength=(
                1.0
                if book.get("accent_strength") is None
                else float(book["accent_strength"])
            ),
            default_emotion=str(book.get("emotion") or "neutral"),
            default_emotion_strength=(
                1.0
                if book.get("emotion_strength") is None
                else float(book["emotion_strength"])
            ),
            default_pitch=float(book.get("pitch") or 0.0),
            default_expressiveness=float(book.get("expressiveness") or 0.0),
            storage=self.storage,
            book_id=book_id,
            chapter_texts=texts,
            saved_cast=saved_cast,
            allow_character_voices=True,
        )
        try:
            if not dlg.exec():
                return
            voice = dlg.selector.selected_voice()
            speed = dlg.selector.selected_speed()
            style = dlg.selector.style_kwargs()
            smart_requested = dlg.smart_voice_chk.isChecked()
            dialog_cast = dlg.resulting_cast()
        finally:
            dlg.deleteLater()

        analysis = analyze_book_cast(
            texts,
            narrator_voice=voice,
            engine=str(style["engine"]),
            language=str(style["language"]),
        )
        smart_enabled = False
        cast_entries: list[object] = []
        if smart_requested and analysis.cast:
            chosen_eng = str(style["engine"])
            final_cast = (
                list(dialog_cast)
                if dialog_cast
                else merge_cast_with_saved(analysis.cast, saved_cast, engine=chosen_eng)
            )
            if final_cast:
                smart_enabled = True
                cast_entries = final_cast
        self.storage.save_book_cast(
            book_id, analysis.book_type, smart_enabled, cast_entries
        )
        self.generator.start_book(
            book_id,
            voice=voice,
            speed=speed,
            regenerate=regenerate,
            engine=str(style["engine"]),
            device_mode=str(style["device_mode"]),
            language=str(style["language"]),
            accent=str(style["accent"]),
            accent_strength=float(style["accent_strength"]),  # type: ignore[arg-type]
            emotion=str(style["emotion"]),
            emotion_strength=float(style["emotion_strength"]),  # type: ignore[arg-type]
            pitch=float(style["pitch"]),  # type: ignore[arg-type]
            expressiveness=float(style["expressiveness"]),  # type: ignore[arg-type]
        )
        self._open_book_page(book_id)

    def _open_translate_dialog(
        self, book_id: str, *, default_generate_audio: bool = False
    ) -> None:
        if self.generator.is_busy():
            self.show_toast("Please wait for the current task to finish.")
            return
        book = self.storage.get_book(book_id)
        if book is None or not book.get("has_text"):
            return
        preview_text = self.storage.get_preview_text(book_id)
        src_lang = str(book.get("language") or detect_book_language(preview_text)[0])
        saved_tgt = self.storage.get_setting("last_target_language", "").strip()
        if saved_tgt and saved_tgt != src_lang:
            tgt_default = saved_tgt
        else:
            tgt_default = "es" if src_lang != "es" else "en_us"
        dlg = TranslateDialog(
            self.storage,
            self.tokens,
            str(book["title"]),
            source_language=src_lang,
            default_target_language=tgt_default,
            preview_text=preview_text,
            default_generate_audio=default_generate_audio,
            models_ok=self._models_ok,
            models_error=self._models_error,
            parent=self,
        )
        try:
            if not dlg.exec():
                return
            chosen_src = dlg.source_language()
            chosen_tgt = dlg.target_language()
            gen_audio = dlg.generate_audio()
            voice = dlg.voice_selector.selected_voice()
            speed = dlg.voice_selector.selected_speed()
            style = dlg.voice_selector.style_kwargs()
        finally:
            dlg.deleteLater()
        self.storage.set_setting("last_target_language", chosen_tgt)
        if gen_audio and not self._models_ok:
            self.show_toast(self._models_error or "Model verification failed.")
            return
        tid = self.generator.start_translation(
            book_id,
            chosen_src,
            chosen_tgt,
            generate_audio=gen_audio,
            voice=voice,
            speed=speed,
            device_mode=str(style["device_mode"]),
            accent=str(style["accent"]),
            accent_strength=float(style["accent_strength"]),  # type: ignore[arg-type]
            emotion=str(style["emotion"]),
            emotion_strength=float(style["emotion_strength"]),  # type: ignore[arg-type]
            pitch=float(style["pitch"]),  # type: ignore[arg-type]
            expressiveness=float(style["expressiveness"]),  # type: ignore[arg-type]
        )
        if tid is not None:
            if (
                self.stack.currentWidget() is self.book_page
                and self.book_page._book_id == book_id
            ):
                self.book_page.select_translation(tid)
            t_opt = get_language_option(chosen_tgt)
            self.show_toast(f"Translating to {t_opt.label} in the background.")

    def _prompt_generate_translation(
        self, book_id: str, translation_id: int, *, regenerate: bool = False
    ) -> None:
        if not self._models_ok:
            warning_dialog(
                self,
                strings.APP_NAME,
                self._models_error or "Model verification failed.",
                tokens=self.tokens,
            )
            return
        if self.generator.is_busy():
            self.show_toast("Please wait for the current task to finish.")
            return
        book = self.storage.get_book(book_id)
        trans = self.storage.get_translation(translation_id)
        if book is None or trans is None:
            return
        t_opt = get_language_option(str(trans["target_language"]))
        if regenerate:
            if not confirm_dialog(
                self,
                f"Regenerate {t_opt.label} audio",
                f'Regenerate {t_opt.label} audio for "{book["title"]}"? Existing {t_opt.label} audio will be replaced.',
                tokens=self.tokens,
                confirm_label="Regenerate",
            ):
                return
            if (
                self.player.book_id == book_id
                and self.player.translation_id == translation_id
            ):
                self.player.clear_book()
                self.player_bar.hide()
        raw_sample = self.storage.get_translation_preview_text(translation_id)
        sample = (
            raw_sample
            if raw_sample
            and raw_sample
            != "Audioworm reads your documents aloud offline in a natural voice."
            else get_language_option(str(trans["target_language"])).sample_text
        )
        dlg = VoicePickerDialog(
            self.tokens,
            str(book["title"]),
            sample,
            str(trans.get("voice") or "zonos_savannah"),
            float(trans.get("speed") or 1.0),
            default_smart_voice=False,
            parent=self,
            default_device_mode=str(trans.get("device_mode") or "auto"),
            default_language=str(trans["target_language"]),
            default_accent=str(trans.get("accent") or "auto"),
            default_accent_strength=(
                1.0
                if trans.get("accent_strength") is None
                else float(trans["accent_strength"])
            ),
            default_emotion=str(trans.get("emotion") or "neutral"),
            default_emotion_strength=(
                1.0
                if trans.get("emotion_strength") is None
                else float(trans["emotion_strength"])
            ),
            default_pitch=float(trans.get("pitch") or 0.0),
            default_expressiveness=float(trans.get("expressiveness") or 0.0),
            storage=self.storage,
            book_id=book_id,
            allow_character_voices=False,
        )
        dlg.smart_voice_chk.setEnabled(False)
        dlg.smart_voice_chk.setChecked(False)
        try:
            if not dlg.exec():
                return
            style = dlg.selector.style_kwargs()
            voice = dlg.selector.selected_voice()
            speed = dlg.selector.selected_speed()
        finally:
            dlg.deleteLater()
        self.generator.start_translation_audio(
            book_id,
            translation_id,
            regenerate=regenerate,
            voice=voice,
            speed=speed,
            device_mode=str(style["device_mode"]),
            accent=str(style["accent"]),
            accent_strength=float(style["accent_strength"]),  # type: ignore[arg-type]
            emotion=str(style["emotion"]),
            emotion_strength=float(style["emotion_strength"]),  # type: ignore[arg-type]
            pitch=float(style["pitch"]),  # type: ignore[arg-type]
            expressiveness=float(style["expressiveness"]),  # type: ignore[arg-type]
        )
        self._open_book_page(book_id)

    def _on_translation_deleted(self, book_id: str, translation_id: int) -> None:
        if self.player.book_id == book_id and self.player.translation_id == translation_id:
            self.player.clear_book()
            self.player_bar.hide()
        if (
            self.stack.currentWidget() is self.reader_view
            and self.reader_view._book_id == book_id
        ):
            self.reader_view.refresh_translation_variants(book_id)
        self.settings_view.mark_storage_dirty()
        self.show_toast("Translation deleted.")

    def _on_translation_event(self, ev: TranslationEvent) -> None:
        if ev.kind in (
            "loading_model",
            "chapter_started",
            "progress",
            "chapter_done",
        ) and self.generator.is_cancelling_translation(ev.book_id):
            return
        if (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id == ev.book_id
        ):
            self.book_page.update_translation_event(
                ev, is_paused=self.generator.is_paused()
            )
        if self.reader_view._book_id == ev.book_id:
            self.reader_view.set_book_job_active(
                ev.book_id, self.generator.is_audio_busy_or_queued(ev.book_id)
            )
            if ev.kind == "chapter_done":
                self.reader_view.refresh_translation_variants(
                    ev.book_id, select_translation_id=ev.translation_id
                )
            if ev.kind in ("chapter_started", "progress", "chapter_done", "loading_model"):
                badge_msg = ev.message
                if not badge_msg and ev.kind in ("chapter_started", "progress"):
                    t_opt = get_language_option(ev.target_language)
                    badge_msg = f"Translating to {t_opt.label}: Ch. {ev.chapter_idx + 1}/{ev.total_chapters}"
                self.reader_view.update_translation_progress(
                    ev.book_id,
                    ev.translation_id,
                    badge_msg,
                    active=True,
                )
            elif ev.kind in ("translation_done", "cancelled", "error"):
                self.reader_view.update_translation_progress(
                    ev.book_id,
                    ev.translation_id,
                    "",
                    active=False,
                )
                self.reader_view.refresh_translation_variants(ev.book_id)
        if ev.kind == "translation_done":
            t_opt = get_language_option(ev.target_language)
            self.settings_view.mark_storage_dirty()
            if self.generator.is_generating(ev.book_id):
                self.show_toast(f"{t_opt.label} translation saved. Generating audio...")
            else:
                self.show_toast(
                    f"{t_opt.label} translation is ready. Select it from the language dropdown to read."
                )
        elif ev.kind == "cancelled":
            self.show_toast("Translation cancelled.")
        elif ev.kind == "error":
            self.show_toast(ev.message or "Translation failed.")

    def _on_translation_state_changed(self, book_id: str) -> None:
        if self.reader_view._book_id == book_id:
            self.reader_view.set_book_job_active(
                book_id, self.generator.is_audio_busy_or_queued(book_id)
            )
        if (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id == book_id
        ):
            playing_ch = (
                self.player.current_chapter_idx if self.player.book_id == book_id else None
            )
            is_trans = self.generator.is_translating(book_id)
            is_gen = self.generator.is_generating(book_id)
            is_queued = self.generator.has_queued_audio(book_id)
            is_paused = self.generator.is_paused()
            self.book_page.load_book(
                book_id,
                is_generating=is_gen,
                is_translating=is_trans,
                is_audio_queued=is_queued,
                is_paused=is_paused,
                playing_chapter_idx=playing_ch,
            )
            last_tev = self.generator.last_translation_event
            if is_trans and self.generator.is_cancelling_translation(book_id):
                self.book_page.set_cancelling_translation(True)
            elif is_trans and last_tev is not None and last_tev.book_id == book_id:
                self.book_page.update_translation_event(last_tev, is_paused=is_paused)
            last_gev = self.generator.last_event
            if is_gen and self.generator.is_cancelling_generation(book_id):
                self.book_page.set_cancelling_generation(True)
            elif is_gen and last_gev is not None and last_gev.book_id == book_id:
                self.book_page.update_generation_event(last_gev, is_paused=is_paused)

    def _export_reader_document(
        self, book_id: str, kind: str, translation_id: object = None
    ) -> None:
        if kind in ("trans_pdf", "trans_epub"):
            fmt = "epub" if kind == "trans_epub" else "pdf"
            tid = int(translation_id) if translation_id is not None else None
            default_name = self.storage.default_doc_export_filename(
                book_id, fmt, translation_id=tid
            )
            file_filter = (
                "EPUB Document (*.epub)" if fmt == "epub" else "PDF Document (*.pdf)"
            )
            dialog_title = (
                "Export translated EPUB" if fmt == "epub" else "Export translated PDF"
            )
        else:
            src = self.storage.get_source_file(book_id)
            book = self.storage.get_book(book_id)
            orig_ext = (
                src.suffix.lower().lstrip(".")
                if src is not None
                else (
                    "epub"
                    if book
                    and (
                        str(book.get("source_format") or "").lower() == "epub"
                        or str(book.get("source_type") or "") == "epub_tts"
                    )
                    else "pdf"
                )
            )
            tid = None
            default_name = self.storage.default_doc_export_filename(
                book_id, orig_ext, translation_id=None
            )
            file_filter = (
                "EPUB Document (*.epub)" if orig_ext == "epub" else "PDF Document (*.pdf)"
            )
            dialog_title = "Export original file"

        dest, _ = QFileDialog.getSaveFileName(self, dialog_title, default_name, file_filter)
        if not dest:
            return
        if self._doc_export_thread is not None and self._doc_export_thread.isRunning():
            self.show_toast("A document export is already in progress.")
            return
        self.show_toast("Exporting document...")
        doc_fmt = fmt if kind in ("trans_pdf", "trans_epub") else ""
        worker = _ExportDocThread(
            self.storage,
            book_id,
            kind,
            Path(dest),
            fmt=doc_fmt,
            translation_id=tid,
            parent=self,
        )
        worker.succeeded.connect(self._on_export_succeeded)
        worker.failed.connect(self._on_doc_export_failed)
        worker.pdf_render_requested.connect(
            self._on_doc_export_pdf_render, Qt.ConnectionType.QueuedConnection
        )
        worker.finished.connect(self._on_doc_export_thread_finished)
        self._doc_export_thread = worker
        worker.start()

    def _on_doc_export_pdf_render(self, payload: object) -> None:
        try:
            dest_path, title, author, chapters, lang_code = payload  # type: ignore[misc]
            out = export_book_to_pdf(
                Path(dest_path),
                title=str(title),
                author=str(author),
                chapters=chapters,
                language=str(lang_code),
            )
            self._on_export_succeeded(out.name)
        except Exception as exc:
            self._on_doc_export_failed(str(exc) or "Could not export document.")

    def _on_doc_export_failed(self, msg: str) -> None:
        warning_dialog(
            self,
            "Export failed",
            msg or "Could not export document.",
            tokens=self.tokens,
        )

    def _on_doc_export_thread_finished(self) -> None:
        worker = self._doc_export_thread
        self._doc_export_thread = None
        if worker is not None:
            worker.deleteLater()

    def _export_audio(
        self, book_id: str, chapter_idx: int, translation_id: object = None
    ) -> None:
        if self._export_thread is not None and self._export_thread.isRunning():
            self.show_toast("An audio export is already in progress.")
            return
        tid = int(translation_id) if translation_id is not None else None
        default_name = self.storage.default_export_filename(
            book_id, chapter_idx, translation_id=tid
        )
        ext = Path(default_name).suffix.lower()
        if ext == ".m4b":
            file_filter = "M4B Audiobook (*.m4b)"
        elif ext == ".flac":
            file_filter = "FLAC Audio (*.flac);;MP3 Audio (*.mp3);;WAV Audio (*.wav)"
        else:
            file_filter = "MP3 Audio (*.mp3);;FLAC Audio (*.flac);;WAV Audio (*.wav)"
        dialog_title = (
            "Export full audiobook" if chapter_idx < 0 else "Export chapter audio"
        )
        dest, _ = QFileDialog.getSaveFileName(self, dialog_title, default_name, file_filter)
        if not dest:
            return
        self.show_toast("Exporting audio...")
        worker = _ExportAudioThread(
            self.storage,
            book_id,
            chapter_idx,
            Path(dest),
            translation_id=tid,
            parent=self,
        )
        worker.succeeded.connect(self._on_export_succeeded)
        worker.failed.connect(self._on_export_failed)
        worker.finished.connect(self._on_export_thread_finished)
        self._export_thread = worker
        worker.start()

    def _on_export_thread_finished(self) -> None:
        worker = self._export_thread
        self._export_thread = None
        if worker is not None:
            worker.deleteLater()

    def _on_export_succeeded(self, filename: str) -> None:
        self.show_toast(f'Exported "{filename}".')

    def _on_export_failed(self, msg: str) -> None:
        self.show_toast(msg or "Could not export audio.")

    def _clear_all_data(self) -> None:
        if self.generator.is_busy():
            self.generator.cancel_all(wait_timeout=5.0)
        if self._export_thread is not None and self._export_thread.isRunning():
            self._export_thread.wait(3000)
        if self._doc_export_thread is not None and self._doc_export_thread.isRunning():
            self._doc_export_thread.wait(3000)
        self.player.clear_book()
        self.player_bar.hide()
        self.storage.clear_all_data()
        SHARED_COVER_CACHE.clear()
        self._lib_pb_key = None
        self._lib_last_sync_sig = None
        self.book_page._book_id = None
        self.reader_view._progress_save_timer.stop()
        self.reader_view._pending_reading_progress = None
        self.reader_view._book_id = None
        self.reader_view._translation_id = None
        self.reader_view.show_shelf()
        self.library_view.refresh()
        self.settings_view.mark_storage_dirty()
        self._switch_nav("library")
        leftover = (
            any(self.storage.library_dir.iterdir())
            if self.storage.library_dir.exists()
            else False
        )
        if leftover:
            self.show_toast("Library cleared, but some locked files could not be removed.")
        else:
            self.show_toast("All library data cleared.")

    def _on_generation_event(self, ev: GenerationEvent) -> None:
        if ev.kind in (
            "chapter_started",
            "progress",
            "chapter_done",
        ) and self.generator.is_cancelling_generation(ev.book_id):
            return
        if self.stack.currentWidget() is self.book_page:
            self.book_page.update_generation_event(ev, is_paused=self.generator.is_paused())
        elif self.stack.currentWidget() is self.chapters_page:
            self.chapters_page.update_generation_event(ev)
        if self.reader_view._book_id == ev.book_id:
            self.reader_view.set_book_job_active(
                ev.book_id, self.generator.is_audio_busy_or_queued(ev.book_id)
            )
        if ev.kind == "chapter_done":
            if self._lib_pb_key and self._lib_pb_key[0] == ev.book_id:
                self._lib_pb_key = None
            if self.player.book_id == ev.book_id:
                self.player.refresh_chapters()
            if self.reader_view._book_id == ev.book_id:
                self.reader_view._chapter_segments_cache.clear()
                self.reader_view._refresh_audio_controls()
            self.library_view.refresh()
        elif ev.kind == "book_done":
            if self._lib_pb_key and self._lib_pb_key[0] == ev.book_id:
                self._lib_pb_key = None
            if self.player.book_id == ev.book_id:
                self.player.refresh_chapters()
            if self.reader_view._book_id == ev.book_id:
                self.reader_view._chapter_segments_cache.clear()
                self.reader_view._refresh_audio_controls()
            self.library_view.refresh()
            self.settings_view.mark_storage_dirty()
            book = self.storage.get_book(ev.book_id)
            title = str(book["title"]) if book else "Audiobook"
            self.show_toast(f'"{title}" is ready to listen to.')
        elif ev.kind == "cancelled":
            self.library_view.refresh()
            self.show_toast("Generation cancelled.")
        elif ev.kind == "error":
            self.library_view.refresh()
            self.show_toast(ev.message or "Audio generation failed.")

    def _on_generation_state_changed(self, book_id: str) -> None:
        self.library_view.refresh()
        if self.reader_view._book_id == book_id:
            self.reader_view.set_book_job_active(
                book_id, self.generator.is_audio_busy_or_queued(book_id)
            )
        if (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id == book_id
        ):
            playing_ch = (
                self.player.current_chapter_idx if self.player.book_id == book_id else None
            )
            is_gen = self.generator.is_generating(book_id)
            is_trans = self.generator.is_translating(book_id)
            is_queued = self.generator.has_queued_audio(book_id)
            is_paused = self.generator.is_paused()
            self.book_page.load_book(
                book_id,
                is_generating=is_gen,
                is_translating=is_trans,
                is_audio_queued=is_queued,
                is_paused=is_paused,
                playing_chapter_idx=playing_ch,
            )
            last_gev = self.generator.last_event
            if is_gen and self.generator.is_cancelling_generation(book_id):
                self.book_page.set_cancelling_generation(True)
            elif is_gen and last_gev is not None and last_gev.book_id == book_id:
                self.book_page.update_generation_event(last_gev, is_paused=is_paused)
            last_tev = self.generator.last_translation_event
            if is_trans and self.generator.is_cancelling_translation(book_id):
                self.book_page.set_cancelling_translation(True)
            elif is_trans and last_tev is not None and last_tev.book_id == book_id:
                self.book_page.update_translation_event(last_tev, is_paused=is_paused)

    def _edit_book_metadata(self, book_id: str) -> None:
        book = self.storage.get_book(book_id)
        if book is None:
            return
        dlg = EditBookDialog(self.storage, book_id, self.tokens, parent=self)
        dlg.metadata_saved.connect(self._on_book_metadata_saved)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _on_book_metadata_saved(self, book_id: str) -> None:
        SHARED_COVER_CACHE.invalidate(book_id)
        self.library_view.refresh()
        if (
            self.stack.currentWidget() is self.book_page
            and self.book_page._book_id == book_id
        ):
            self._open_book_page(book_id)
        if self.player.book_id == book_id:
            self.player.refresh_chapters()
            self.player_bar._on_book_changed(book_id)
            self.player_bar._on_chapter_changed(self.player.current_chapter_idx)
        if self.reader_view._book_id == book_id:
            self.reader_view.open_book(
                book_id,
                self.reader_view._current_chapter_idx,
                translation_id=self.reader_view._translation_id,
            )
        elif self.reader_view.stack.currentWidget() is self.reader_view.shelf_page:
            self.reader_view.refresh_shelf()
        self.show_toast("Book details updated.")

    def _change_cover_for_book(self, book_id: str) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Choose cover image", "", "Images (*.png *.jpg *.jpeg *.webp)"
        )
        if not file_path:
            return
        try:
            sanitize_cover_file(Path(file_path), self.storage.cover_path(book_id))
            SHARED_COVER_CACHE.invalidate(book_id)
            self.library_view.refresh()
            if (
                self.stack.currentWidget() is self.book_page
                and self.book_page._book_id == book_id
            ):
                self._open_book_page(book_id)
            if self.player.book_id == book_id:
                self.player_bar._on_book_changed(book_id)
            self.show_toast("Cover updated.")
        except CoverImageError as exc:
            warning_dialog(
                self,
                strings.ACTION_CHANGE_COVER,
                IMAGE_ERROR_MESSAGES.get(exc.code, strings.ERR_IMAGE_CORRUPT),
                tokens=self.tokens,
            )

    def _release_translation_resources(self, book_id: str, translation_id: int) -> None:
        self.generator.cancel_translation(book_id, translation_id)
        if self.player.book_id == book_id and self.player.translation_id == translation_id:
            self.player.clear_book()
            self.player_bar.hide()

    def _release_book_resources(self, book_id: str) -> None:
        self.generator.cancel_book(book_id)
        if self.player.book_id == book_id:
            self.player.clear_book()
            self.player_bar.hide()
        if self.reader_view._book_id == book_id:
            self.reader_view._book_id = None
            self.reader_view.show_shelf()

    def _on_book_removed(self, book_id: str) -> None:
        if self.player.book_id == book_id:
            self.player.clear_book()
            self.player_bar.hide()
        if self.reader_view._book_id == book_id:
            self.reader_view._book_id = None
            self.reader_view.show_shelf()
        elif self.reader_view.stack.currentWidget() is self.reader_view.shelf_page:
            self.reader_view.refresh_shelf()
        self.library_view.refresh()
        self.settings_view.mark_storage_dirty()
        self.show_toast("Book removed.")

    def _position_toast(self) -> None:
        margin = 20
        max_w = max(260, min(520, self.width() - margin * 2))
        text = self.toast.text()
        cm = self.toast.contentsMargins()
        # QFrame#ElevatedPanel has a 1 px border on each side
        frame_pad_x = cm.left() + cm.right() + 2
        frame_pad_y = cm.top() + cm.bottom() + 2
        max_text_w = max(120, max_w - frame_pad_x)

        fm = self.toast.fontMetrics()
        lines = text.splitlines() or [""]
        natural_text_w = max(fm.horizontalAdvance(line) for line in lines)
        # Small horizontal slack avoids Qt6 word-wrap breaking the final character
        target_text_w = min(max_text_w, max(1, natural_text_w + 4))
        wrapped_rect = fm.boundingRect(
            0,
            0,
            target_text_w,
            10000,
            int(Qt.TextFlag.TextWordWrap),
            text or " ",
        )
        target_w = min(max_w, target_text_w + frame_pad_x)
        target_h = max(fm.lineSpacing(), wrapped_rect.height()) + frame_pad_y

        self.toast.setFixedSize(target_w, target_h)
        bottom_offset = self.player_bar.height() if self.player_bar.isVisible() else 0
        x = max(margin, self.width() - target_w - margin)
        y = max(margin, self.height() - target_h - margin - bottom_offset)
        self.toast.move(x, y)

    def show_toast(self, message: str) -> None:
        self.toast.setText(message)
        self._position_toast()
        self.toast.show()
        self.toast.raise_()
        self._toast_timer.start(4000)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self.toast.isVisible():
            self._position_toast()

    def _restore_geometry(self) -> None:
        raw_state = self.storage.get_setting("window_geometry_b64", "")
        if raw_state:
            try:
                data = QByteArray.fromBase64(raw_state.encode("ascii"))
                if not data.isEmpty() and self.restoreGeometry(data):
                    return
            except Exception:
                pass
        raw = self.storage.get_setting("window_geometry", "")
        if raw:
            parts = raw.split(",")
            if len(parts) == 4:
                try:
                    x, y, w, h = (int(p) for p in parts)
                    if w >= 1000 and h >= 640:
                        screens = QApplication.screens()
                        if any(
                            s.availableGeometry().intersects(
                                self.frameGeometry().adjusted(
                                    x - self.x(),
                                    y - self.y(),
                                    x - self.x() + w - self.width(),
                                    y - self.y() + h - self.height(),
                                )
                            )
                            for s in screens
                        ):
                            self.setGeometry(x, y, w, h)
                            return
                        self.resize(w, h)
                        return
                except ValueError:
                    pass
        self.resize(1200, 760)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._reader_fullscreen:
            self._on_reader_fullscreen_toggled(False)
        app = QApplication.instance()
        if isinstance(app, QApplication) and hasattr(self, "_key_filter"):
            app.removeEventFilter(self._key_filter)
        self.player.save_position_now()
        self.player.shutdown()
        for timer in (
            getattr(self, "_toast_timer", None),
            getattr(self.library_view, "_search_timer", None),
            getattr(self.chapters_page, "_search_timer", None),
            getattr(self.reader_view, "_progress_save_timer", None),
            getattr(self.reader_view, "_shelf_search_timer", None),
            getattr(self.settings_view, "_speed_save_timer", None),
        ):
            if timer is not None:
                timer.stop()
        self.generator.shutdown()
        release_warm_engine()
        if self._verify_thread and self._verify_thread.isRunning():
            self._verify_thread.wait(5000)
        if self._export_thread and self._export_thread.isRunning():
            self._export_thread.wait(5000)
        if self._doc_export_thread and self._doc_export_thread.isRunning():
            self._doc_export_thread.wait(5000)
        geom = self.normalGeometry() if self.isMaximized() else self.geometry()
        self.storage.set_setting(
            "window_geometry", f"{geom.x()},{geom.y()},{geom.width()},{geom.height()}"
        )
        self.storage.set_setting(
            "window_geometry_b64",
            bytes(self.saveGeometry().toBase64()).decode("ascii"),
        )
        super().closeEvent(event)
