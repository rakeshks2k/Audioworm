# Audioworm — Application Store Listing (Microsoft Store)

This document contains ready-to-use copy, ASO keywords, and screenshot messaging for listing **Audioworm** in the **Microsoft Store** (or similar Windows software directories). It shares Audioworm's core positioning with [README.md](../README.md) while tailoring tone and structure for store shoppers discovering the app for the first time.

> **Important Pre-Submission Notes**
> - **License requirement (free / non-commercial):** The bundled `NLLB-200-Distilled-600M` translation model is licensed under **CC-BY-NC-4.0 (Non-Commercial Use Only)**. Audioworm must be distributed for free if this model remains bundled.
> - **Packaging:** The repository currently builds an Inno Setup `.exe` installer (`installer/Output/Audioworm.exe`, unsigned). For Microsoft Store distribution, confirm whether you will submit as a Win32 installer (which typically requires code signing) or package as MSIX.
> - **Verified scope:** Do not advertise word-level highlighting (Audioworm provides **sentence-level** highlighting and click-to-seek), OCR for scanned PDFs, DRM removal, or cloud sync.

---

## 1. Product Title & Tagline

- **App Title:** `Audioworm — Offline Audiobook Reader & Creator`
- **Alternative Short Title:** `Audioworm`
- **Short Tagline (one-liner):** `Turn your PDF and EPUB books into expressive audiobooks — offline on Windows.`

---

## 2. Short Description

*(176 characters — concise summary suitable for store cards and search snippets)*

> Turn PDF and EPUB books into natural audiobooks right on your Windows PC. Read along with synced highlights, assign character voices, and translate across 43 languages offline.

---

## 3. Full Application Description

Listen to your own books without uploading them to the cloud or paying monthly fees.

Audioworm is a free, private Windows desktop app that turns text-based PDF and EPUB books into natural, expressive audiobooks right on your PC. All voices, speech synthesis, and offline translation tools are built in — install once and keep reading, translating, and listening even without an internet connection.

**Turn books into expressive narration**
Drop in a PDF or EPUB book, review or tidy up its detected chapters, and choose from 10 built-in English voices. Shape the delivery with 7 English accent options, 8 emotion and mood presets, pitch, expressiveness, and speaking pace controls — and preview every setting before you generate. Chapters generate in the background with pause and resume, so you can start listening to Chapter 1 while the rest finishes.

**Bring dialogue to life with Character Voices**
For English fiction and scripts, Audioworm automatically spots speaking characters in quoted dialogue, labeled lines, and script cues. Review each detected speaker, hear a quick preview, and assign unique voices, accents, and moods while your narrator handles the rest.

**Read along in sync**
Open Reading Mode to follow every sentence highlighted in time with playback, or click any sentence to jump straight to that spot. Adjust font size and line width, switch between full-book scroll and chapter view, go fullscreen, save bookmarks with notes, and pick from System, Dark, Light, or Sepia themes.

**Translate and listen across 43 languages**
Translate books offline into 43 languages (44 locale options), including 10 Indian languages and right-to-left scripts such as Arabic, Hebrew, and Urdu. Choose Balanced accuracy or Fast speed, read translated editions alongside the original, or generate audio in the translated language.

**One home for all your audiobooks**
Already own M4B or MP3 audiobooks? Import single files or entire multi-file folders (up to 4 GB) with embedded chapters, titles, authors, and covers preserved. Manage everything through a clean player featuring 15s/30s skip buttons, playback speed (0.2× to 3.0×), chapter crossfades, sleep timer, and keyboard/media keys.

**Custom pronunciations & flexible export**
Fix unusual names, acronyms, and technical terms globally or per book using whole-word, exact-phrase, or regex rules with live preview. When you're ready to take a book on the go, export the full combined audiobook or individual chapters (MP3, or M4B preserved for single-file M4B imports), or export books and translations as PDF or EPUB 3.

**Built for local-first reading**
Audioworm requires no account, no subscription, and no cloud uploads. Your books, audio, and bookmarks stay in your Windows user folder (`%LOCALAPPDATA%\Audioworm`). Note that local library files are stored unencrypted and protected by your Windows account permissions (use BitLocker for encryption at rest).

**Good to know before installing**
- Supports text-based, non-encrypted PDF and EPUB files up to 100 MB (2,000 PDF pages max) and M4B/MP3 imports up to 4 GB. Scanned/image-only PDFs and DRM-protected books are not supported.
- Character Voices is currently available for English books with detected dialogue.
- Uses ~1.91 GiB installed (~4 GB free disk space recommended during installation) because all offline voice and translation models are bundled in.
- Works on CPU out of the box and automatically accelerates narration on Vulkan-capable GPUs.
- Free and open-source (`GPL-3.0-or-later`). The bundled offline translation model (`NLLB-200-Distilled-600M` by Meta AI) is licensed separately under **CC-BY-NC-4.0 (Non-Commercial Use Only)**.

---

## 4. Key Feature Highlights (Store Bullet List)

- Turn text-based PDF and EPUB books into natural 44.1 kHz audiobooks completely offline
- 10 built-in English voices with 7 accent options, 8 mood presets, pitch, and pace controls
- Automatic Character Voices for English dialogue, labeled quotes, and scripts
- Sentence-synced Reading Mode with click-to-seek, bookmarks with notes, and Light/Dark/Sepia themes
- Offline translation across 43 languages (including 10 Indian languages and RTL scripts)
- Custom pronunciation dictionary (whole word, exact phrase, or regex) with live preview
- Import M4B and MP3 audiobooks with embedded chapters and covers preserved
- Export full-book or chapter audio (MP3/M4B), plus PDF and EPUB 3 documents

---

## 5. Search Keywords (Microsoft Store Compliant)

Microsoft Store allows up to **7 search terms** (each ≤ 30 characters, ≤ 21 words total across all terms):

| # | Search Term | Characters | Words |
| :--- | :--- | :---: | :---: |
| 1 | `audiobook creator` | 17 | 2 |
| 2 | `pdf to audiobook` | 16 | 3 |
| 3 | `epub reader read aloud` | 22 | 4 |
| 4 | `offline text to speech` | 22 | 4 |
| 5 | `offline book translator` | 23 | 3 |
| 6 | `m4b mp3 player` | 14 | 3 |
| 7 | `character voices` | 16 | 2 |

**Totals:** 7 terms &bull; 21 words (exact Microsoft Store limit compliance).

### Additional Discovery Keywords (for non-MS directories / web listings)
`text to speech windows`, `local tts`, `private audiobook app`, `pdf reader aloud`, `ebook narrator`, `synced reading`, `ai narrator offline`, `no subscription audiobook`

---

## 6. Promotional Text / Release Highlights

- **Short Promo Blurb (for feature banners or launch posts):**
  > Meet Audioworm — a private, offline Windows app that reads your PDF and EPUB books aloud with natural voices, automatic character dialogue, synced highlighting, and 43-language translation. No account, no subscription, and nothing uploaded to the cloud.
- **What's New (Initial Release):**
  > Initial public release of Audioworm for Windows 10 & 11 (64-bit). Includes bundled offline narration (10 voices + Character Voices), sentence-synced Reading Mode, 43-language offline translation, M4B/MP3 audiobook import, custom pronunciation dictionary, and MP3/M4B/PDF/EPUB export.

---

## 7. Six Promotional Screenshots — Sequence & Messaging

Recommended export dimensions: **`1920×1080` (16:9 PNG)** for desktop store listings and GitHub README reuse. Keep a consistent dark theme (`#121413` background with `#2BB673` emerald accents) matching the app UI, using crisp device framing and short 3–6 word headlines.

| Order | Proposed Filename | Store Headline | Sub-caption / Supporting Line | What to Show on Screen |
| :---: | :--- | :--- | :--- | :--- |
| **1** | `01-library-overview.png` | **Your Private Audiobook Library** | Organize generated books and M4B/MP3 audiobooks — offline on Windows. | Main Library grid with colorful book covers, progress strips, search bar, and bottom player bar. |
| **2** | `02-add-book-voices.png` | **Natural Voices, Built Right In** | Turn PDF and EPUB books into expressive narration with 10 voices. | Add Book wizard showing voice picker, accent/emotion presets, speed slider, and preview button. |
| **3** | `03-character-voices.png` | **Bring Dialogue to Life** | Automatically cast distinct voices for speaking characters. | Character Voices assignment screen showing detected characters, sample lines, and assigned voices. |
| **4** | `04-reading-mode-sync.png` | **Read Along in Sync** | Sentence highlighting, click-to-seek, notes, and Dark, Light, or Sepia themes. | Reading Mode with a glowing highlighted sentence, bookmark drawer, and theme/font toolbar visible. |
| **5** | `05-offline-translation.png` | **Translate Into 43 Languages** | Read side by side or generate narration in the translated language. | Translate dialog / bilingual edition switcher showing source and translated text (consider showcasing an Indian or RTL script alongside English). |
| **6** | `06-player-and-export.png` | **Listen & Export Anywhere** | Sleep timer, speed controls, and MP3, M4B, PDF, or EPUB 3 export. | Book Detail page showing chapter list, ready badges, persistent bottom player bar, and open export menu. |
