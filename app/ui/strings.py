"""Centralized user-facing copy for Audioworm."""

APP_NAME = "Audioworm"

# Navigation
NAV_LIBRARY = "Library"
NAV_READING_MODE = "Reading Mode"
NAV_SETTINGS = "Settings"

# Library screen
LIBRARY_TITLE = "Library"
LIBRARY_SEARCH_PLACEHOLDER = "Search by title or author"
LIBRARY_SORT_RECENT = "Recently played"
LIBRARY_SORT_TITLE = "Title (A-Z)"
LIBRARY_ADD_BOOK = "Add book"
LIBRARY_EMPTY_TITLE = "Add your first book"
LIBRARY_EMPTY_BODY = "Add a PDF, EPUB, or M4B/MP3 audiobook to get started."
LIBRARY_NO_MATCHES = "No books match your search."

# Book statuses
STATUS_READY = "Ready"
STATUS_WAITING = "Waiting"
STATUS_GENERATING = "Generating"
STATUS_FAILED = "Failed"

# Context / book actions
ACTION_OPEN = "Open"
ACTION_PLAY = "Play"
ACTION_RESUME = "Resume"
ACTION_READING_MODE = "Reading Mode"
ACTION_GENERATE_AUDIO = "Generate audio"
ACTION_REGENERATE_AUDIO = "Regenerate audio"
ACTION_TRANSLATE = "Translate"
ACTION_TRANSLATE_AND_GENERATE = "Translate & generate audio"
ACTION_CHANGE_COVER = "Change cover"
ACTION_EDIT_METADATA = "Edit details"
ACTION_REMOVE = "Remove"

# Confirmations
CONFIRM_REMOVE_TITLE = "Remove book"
CONFIRM_REMOVE_BODY = (
    'Remove "{title}" from your library? This deletes its saved audio and cover.'
)

# Add book dialog
ADD_DIALOG_TITLE = "Add book"
STEP_1_LABEL = "1 Choose"
STEP_2_LABEL = "2 Review"
STEP_3_LABEL = "3 Options"
STEP_4_LABEL = "4 Voice"
STEP3_HEADING = "Choose how to add this book"
STEP4_VOICE_HEADING = "Choose voice and delivery"
STEP5_CAST_HEADING = "Assign character voices"
MODE_READ_ONLY_TITLE = "Read only"
MODE_READ_ONLY_DESC = "Save text for Reading Mode."
MODE_READ_LISTEN_TITLE = "With audio"
MODE_READ_LISTEN_DESC = "Read and generate narrated audio."
TRANSLATE_TOGGLE_TITLE = "Translate to another language"
TRANSLATE_TOGGLE_DESC = "Add a translated edition you can read alongside the original book."
BTN_SAVE_BOOK = "Save book"
BTN_TRANSLATE_SAVE = "Translate & save"
DROP_HINT_TITLE = "Drop a PDF or EPUB file here"
DROP_HINT_SUBTITLE = "Or browse files. Text-based PDF and EPUB up to 100 MB."
BTN_BROWSE = "Browse"
BTN_BACK = "Back"
BTN_NEXT = "Next"
BTN_CANCEL = "Cancel"
BTN_MERGE_NEXT = "Merge with next"
BTN_DELETE_CHAPTER = "Delete"
BTN_PREVIEW = "Preview"
BTN_GENERATE = "Generate audiobook"
BTN_SAVE_FOR_LATER = "Save for later"

# Single-task & sequential execution copy
SINGLE_TASK_NOTE = (
    "Audioworm takes things one step at a time, working on one book at a time "
    "and running translation before audio so your computer stays smooth."
)
CHAINED_TASK_TITLE = "What happens next"
CHAINED_TASK_BODY = "These run in sequence, one book at a time, in the background."
BUSY_TASK_TITLE_GEN = '"{title}" is generating audio right now'
BUSY_TASK_TITLE_TRANS = '"{title}" is translating right now'
BUSY_TASK_BODY = (
    "You can add this book now and start it from the book page once "
    "that finishes. Audioworm works on one book at a time so your computer stays smooth."
)

# Translate dialog (2-screen progressive disclosure)
BTN_NEXT_CHOOSE_VOICE = "Next"
BTN_TRANSLATE_GENERATE = "Translate and generate"
TRANSLATE_GEN_AUDIO_TITLE = "Generate audiobook"
TRANSLATE_GEN_AUDIO_DESC = "Generate audio in the translated language."

# Generation messaging
GEN_TIME_NOTE = "Generation time depends on your device's capability. Please be patient and let it run in the background."

# Reader empty & shelf state
READER_EMPTY_TITLE = "No readable books yet"
READER_EMPTY_BODY = "Add a PDF or EPUB to read distraction-free, with optional narration."
READER_NO_MATCHES = "No readable books match your search."

# Settings screen
SETTINGS_TITLE = "Settings"
SETTINGS_APPEARANCE = "Appearance"
SETTINGS_THEME_LABEL = "Theme"
SETTINGS_THEME_SYSTEM = "System"
SETTINGS_THEME_DARK = "Dark"
SETTINGS_THEME_LIGHT = "Light"
SETTINGS_THEME_SEPIA = "Sepia"
SETTINGS_PLAYBACK = "Default narration"
SETTINGS_DEVICE_LABEL = "Hardware mode"
SETTINGS_VOICE_LABEL = "Narrator voice"
SETTINGS_ACCENT_LABEL = "Accent"
SETTINGS_ACCENT_STRENGTH_LABEL = "Accent strength"
SETTINGS_EMOTION_LABEL = "Emotion & mood"
SETTINGS_EMOTION_STRENGTH_LABEL = "Mood intensity"
SETTINGS_PITCH_LABEL = "Pitch"
SETTINGS_EXPR_LABEL = "Expressiveness"
SETTINGS_SPEED_LABEL = "Speaking pace"
SETTINGS_TRANSLATION = "Offline translation"
SETTINGS_TRANSLATION_QUALITY_LABEL = "Translation quality"
SETTINGS_TRANSLATION_QUALITY_BALANCED = "Balanced (best accuracy)"
SETTINGS_TRANSLATION_QUALITY_FAST = "Fast (quicker results)"
BTN_PRONUNCIATION = "Pronunciation dictionary"
SETTINGS_STORAGE = "Storage"
SETTINGS_FOLDER_LABEL = "Library folder"
SETTINGS_SPACE_LABEL = "Space used"
SETTINGS_OPEN_FOLDER = "Open folder"
SETTINGS_ABOUT = "About"
SETTINGS_COPYRIGHT_NOTE = (
    "Use Audioworm with books you own. All processing stays offline on this PC."
)

# Friendly error messages (no stack traces, no technical jargon)
ERR_NOT_A_PDF = "Please choose a PDF file ending in .pdf."
ERR_PDF_INVALID_MAGIC = "This file isn't a valid PDF."
ERR_PDF_TOO_LARGE = "This PDF is larger than 100 MB. Try a smaller file."
ERR_PDF_TOO_MANY_PAGES = (
    "This PDF has more than 2,000 pages. Split it into smaller parts and try again."
)
ERR_PDF_ENCRYPTED = "This PDF is password protected. Remove the password and try again."
ERR_PDF_SCANNED = "This PDF looks scanned. Choose a PDF with selectable text."
ERR_PDF_TIMEOUT = "This PDF took too long to read. Try a smaller file."
ERR_PDF_CORRUPT = "Couldn't read this PDF. The file may be damaged."
ERR_PDF_TEXT_LIMIT = "This PDF contains more text than Audioworm can process at once."
ERR_NOT_A_BOOK = "Please choose a PDF (.pdf) or EPUB (.epub) file."
ERR_NOT_AN_EPUB = "Please choose an EPUB file ending in .epub."
ERR_EPUB_INVALID_MAGIC = "This file isn't a valid EPUB archive."
ERR_EPUB_TOO_LARGE = "This EPUB is larger than 100 MB. Try a smaller file."
ERR_EPUB_ENCRYPTED = "This EPUB is DRM-protected or encrypted. Remove DRM and try again."
ERR_EPUB_NO_TEXT = "This EPUB contains no readable text (it may be image-only)."
ERR_EPUB_TIMEOUT = "This EPUB took too long to read. Try a smaller file."
ERR_EPUB_CORRUPT = "Couldn't read this EPUB. The file may be damaged."
ERR_EPUB_TEXT_LIMIT = "This EPUB contains more text than Audioworm can process at once."
ERR_IMAGE_TOO_LARGE = "That image is too large. Try a PNG or JPG under 10 MB."
ERR_IMAGE_CORRUPT = "Couldn't open that image. Try another PNG or JPG."
ERR_UNEXPECTED = "Something didn't work as expected. Please try again, or restart Audioworm if it keeps happening."
ERR_ALREADY_RUNNING = "Audioworm is already open."

EDIT_METADATA_TITLE = "Edit book details"
EDIT_RESET_COVER = "Reset cover"
BTN_SAVE_CHANGES = "Save changes"

# Add book source chooser
ADD_SOURCE_TITLE = "Add to library"
ADD_SOURCE_PROMPT = "Choose what you want to add"
ADD_SOURCE_PDF_TITLE = "PDF or EPUB book"
ADD_SOURCE_PDF_DESC = "Read, translate, or turn a PDF or EPUB into an audiobook."
ADD_SOURCE_AUDIO_TITLE = "Existing audiobook"
ADD_SOURCE_AUDIO_DESC = "Add M4B or MP3 audiobooks with chapters and covers."

# Audiobook importer strings
AUDIO_IMPORT_TITLE = "Import audiobook"
AUDIO_STEP_1_LABEL = "1. Choose M4B or MP3"
AUDIO_STEP_2_LABEL = "2. Review & import"
AUDIO_IMPORT_DROP = "Drop .m4b or .mp3 files (or a folder) here"
AUDIO_IMPORT_SUB = "Supports M4B audiobooks and single or multiple MP3 files."
AUDIO_CHOOSE_FILES = "Choose audio files"
AUDIO_CHOOSE_FOLDER = "Choose audiobook folder"
AUDIO_IMPORT_SAVE = "Add to library"
AUDIO_PROBING = "Reading chapters and details..."
AUDIO_COPYING = "Copying audiobook into your local library..."
