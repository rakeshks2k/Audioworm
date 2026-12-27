<div align="center">
  <img src="assets/logo.png" alt="Audioworm logo" width="112" />
  <h1>Audioworm</h1>
  <p><strong>Turn your PDF and EPUB books into natural, private audiobooks — 100% offline on Windows.</strong></p>
  <p>No accounts. No subscriptions. No internet required. Your books never leave your computer.</p>

  <br />

  <a href="https://github.com/rakeshks2k/Audioworm/releases/latest/download/Audioworm.exe">
    <img src="https://img.shields.io/badge/Download_for_Windows-Audioworm.exe-2BB673?style=for-the-badge&logo=windows&logoColor=white" alt="Download Audioworm for Windows" />
  </a>

  <p>
    <sub>
      Windows 10 &amp; 11 (64-bit) &nbsp;&bull;&nbsp; Free &amp; Open Source &nbsp;&bull;&nbsp;
      <a href="https://github.com/rakeshks2k/Audioworm/releases">All Releases &amp; Checksum</a>
    </sub>
  </p>
</div>

---

## Download & Get Started (Windows)

Getting started takes less than two minutes:

1. **Download Audioworm** — Click the green **[Download for Windows](https://github.com/rakeshks2k/Audioworm/releases/latest/download/Audioworm.exe)** button above to download **`Audioworm.exe`** (~1.43 GB, because all voice and translation models are built right in for offline use).
2. **Run the installer** — Double-click **`Audioworm.exe`**. It installs Audioworm for your user account with **no administrator password required**. *(Shared PC? Choose "Install for all users" during setup.)*
3. **If Windows SmartScreen appears** — Because Audioworm is a free, independent open-source app without a paid code-signing certificate, Windows may show *"Windows protected your PC"* on the first launch. You can verify the file against **`Audioworm.exe.sha256`** on the Releases page, then click **More info → Run anyway**.
4. **Add your first book** — Open **Audioworm**, click **Add book**, choose any **PDF**, **EPUB**, **M4B**, or **MP3** file, pick a voice you like, and press play.

> **Optional checksum verification (PowerShell):**
> ```powershell
> Get-FileHash .\Audioworm.exe -Algorithm SHA256
> ```
> Compare the printed hash with the `Audioworm.exe.sha256` file on the [Releases page](https://github.com/rakeshks2k/Audioworm/releases).

---

## What is Audioworm?

**Audioworm** is a private Windows desktop app that reads your books aloud in natural, expressive voices, lets you read along with word-and-sentence highlighting, translates books into another language, and keeps your entire audiobook collection neatly organized — **all completely offline**.

Everything runs directly on your PC. Once installed, you can disconnect from the internet and keep reading, translating, listening, and creating audiobooks forever.

### What problem does it solve?

Most book-to-audio apps force you to **upload your private files to someone else's server**, charge recurring subscriptions or per-character fees, require a constant internet connection, and sound robotic. Audioworm replaces all of that with one free, private app you own and run locally.

### Who is Audioworm for?

- **Fiction readers** who want expressive narration and distinct **Character Voices** for dialogue.
- **Students & researchers** turning dense PDFs, papers, and textbooks into audio they can study with.
- **Commuters & multitaskers** who want to listen to their own books while traveling, exercising, or doing chores.
- **Language learners & multilingual readers** reading and translating books side by side across **44 languages**.
- **Accessibility & eye-strain users** who prefer adjustable themes (Dark, Light, Sepia), larger text, and comfortable pacing.
- **Existing audiobook fans** who want one clean library for both generated books and imported **M4B / MP3** audiobooks.
- **Privacy-conscious users** who refuse to upload personal documents or track their reading habits online.

---

## Key Features & Benefits

### 1. Import Anything Local
- **PDF & EPUB books:** Drop in a book and Audioworm automatically cleans up messy headers/footers, detects chapters, extracts the cover art, and lets you review, rename, merge, or remove chapters before saving.
- **M4B & MP3 audiobooks:** Import a single audiobook file or a whole multi-file folder — embedded chapters, titles, authors, and covers are imported automatically.
- **Custom covers:** Keep the extracted cover or upload your own PNG, JPG, or WebP image.

### 2. Natural, Expressive Offline Narration
- **10 curated voices** powered by built-in **ZONOS3-Mini** neural speech synthesis.
- Tune **accent, emotion & mood, pitch, expressiveness, and speaking pace** — and preview your settings before generating a book.
- **Automatic GPU acceleration** (any Vulkan-capable graphics card) with seamless **CPU fallback** if you don't have a dedicated GPU.
- **Pause, cancel, and resume anytime:** Chapter-by-chapter background generation saves progress as it goes, so you can start listening to Chapter 1 while the rest finishes.

### 3. Character Voices for Dialogue
- Turn on **Character Voices** and Audioworm automatically detects speaking characters in your book — whether written as quoted dialogue (`"Hello," Clara said.`), labeled quotes (`Paul: "Hello."`), or screenplay/script dialogue (`PAUL: Hello.`).
- Review every detected character on a clean inline screen right inside the wizard — preview each character's own line and customize their **voice, accent, emotion, and pitch**, while your narrator reads everything else.

### 4. Custom Pronunciation Dictionary
- Teach Audioworm how to pronounce tricky character names, acronyms, fantasy terms, or technical jargon — globally across every book or just for one book.
- Test rules instantly with live audio preview before generating.

### 5. Offline Translation (44 Languages)
- Translate any imported book using built-in offline **NLLB-200** translation.
- Read the translated edition right alongside the original, or generate narrated audio in the translated language.

### 6. Synced Reading Mode & Modern Player
- **Sentence-synced highlighting** keeps your eyes and ears in sync as your book plays.
- **Bookmarks with notes & excerpts** jump straight back to the exact line you saved.
- **Full-book scroll or per-chapter view**, distraction-free **fullscreen mode (`F11`)**, and **System, Dark, Light, and Sepia** themes.
- **Persistent bottom player bar** with seek, chapter switcher overlay, speed controls, volume, sleep timer, and keyboard shortcuts.
- **Take your books anywhere:** Export chapters as **MP3**, or export books and translations as **PDF** or **EPUB**.

### 7. Built for Privacy
- **Zero telemetry. Zero analytics. Zero accounts. Zero ads. Zero update checks.**
- Built-in safeguards block Python network access on startup, and all book data stays inside your own Windows user folder.

---

## Windows Requirements

| Requirement | Minimum | Recommended |
| :--- | :--- | :--- |
| **Operating System** | Windows 10 (64-bit) | Windows 11 (64-bit) |
| **Memory (RAM)** | 8 GB | 16 GB (for faster translation + narration) |
| **Free Disk Space** | 2.5 GB | 5 GB+ (plus space for your library) |
| **Graphics Card (GPU)** | Not required (CPU works out of the box) | Any Vulkan-capable GPU for faster audio generation |
| **Internet Connection** | Only to download the installer | Not needed after installation |

---

## Frequently Asked Questions & Troubleshooting

<details>
<summary><strong>Windows says "Windows protected your PC" when I run Audioworm.exe. Is it safe?</strong></summary>

Yes. Independent open-source apps that do not pay for an annual commercial code-signing certificate trigger this SmartScreen notice on Windows. Verify the download matches `Audioworm.exe.sha256` from the Releases page, then click **More info → Run anyway**.
</details>

<details>
<summary><strong>Why is the installer around 1.43 GB?</strong></summary>

Because Audioworm is genuinely 100% offline. The neural speech voices, native synthesis engine, and 44-language offline translation model are all bundled inside the installer — nothing else is downloaded after setup.
</details>

<details>
<summary><strong>How long does generating an audiobook take?</strong></summary>

Generation speed depends on your computer and the length of your book. Computers with a Vulkan-capable GPU generate audio significantly faster than CPU-only systems. Generation runs in the background so you can keep using your PC — and you can pause, cancel, or resume anytime without losing finished chapters.
</details>

<details>
<summary><strong>Why is Character Voices disabled for my book?</strong></summary>

Character Voices is currently available for English books where dialogue characters are detected. It supports quoted dialogue (`"..." Clara said`), labeled quotes (`Paul: "..."`), and ALL-CAPS script dialogue (`PAUL: ...`). Receipts, notes, textbooks, and books without detected dialogue keep Character Voices turned off automatically so your narrator reads them cleanly.
</details>

<details>
<summary><strong>Where are my books, audio files, and bookmarks stored?</strong></summary>

Everything is stored locally on your PC under:
`%LOCALAPPDATA%\Audioworm`

You can view storage usage or open your library folder anytime inside **Settings → Storage**.
</details>

<details>
<summary><strong>If I uninstall Audioworm, do I lose my books?</strong></summary>

No — the uninstaller asks whether you want to keep or remove your audiobook library and settings. Choose **Yes** to keep all your books safely on disk.
</details>

<details>
<summary><strong>Why is Audioworm failing to open or play audio?</strong></summary>

- Confirm your default Windows playback device is working and not muted.
- If a graphics driver issue prevents GPU narration, switch your device mode in **Settings** to **CPU**.
- Check `%LOCALAPPDATA%\Audioworm\logs\app.log` for details (redact personal file paths before sharing logs publicly).
</details>

---

## Credits, Privacy & Licensing

- **Audioworm** is open-source software licensed under the **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** — see [LICENSE](LICENSE).
- **Offline translation model (`NLLB-200-Distilled-600M`):** Licensed separately by Meta AI under **CC-BY-NC-4.0 (Non-Commercial Use Only)** — see [LICENSES/CC-BY-NC-4.0.txt](LICENSES/CC-BY-NC-4.0.txt).
- **Powered by open-source projects:** [ZONOS3-Mini](https://huggingface.co/Zyphra/ZONOS3-Mini) (MIT), [PySide6 / Qt 6](https://code.qt.io/cgit/pyside/pyside-setup.git/) (LGPL-3.0), [CTranslate2](https://github.com/OpenNMT/CTranslate2) (MIT), [SentencePiece](https://github.com/google/sentencepiece) (Apache-2.0), [Lucide Icons](https://lucide.dev/) (ISC), and more. Full attributions and license texts live in [THIRD_PARTY_LICENSES.txt](THIRD_PARTY_LICENSES.txt), `LICENSES/`, and **Settings → About**.
- **Security & privacy details:** See [SECURITY.md](SECURITY.md).

---

<details>
<summary><strong>For Developers (Running from Source &amp; Building)</strong></summary>

<br />

### Run from source (Windows 10/11 64-bit, Python 3.14)
```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m app.main
```

Large binary artifacts are excluded from git via `.gitignore`:
- **ZONOS3-Mini weights & voices:** Place `backbone-ptq.gguf`, `zac-keep2.gguf`, `steer.gguf`, and `voices/English/*.embedding.npy` under `models/zonos3/` (matching [models/checksums.json](models/checksums.json)).
- **Native TTS worker:** Place `zonos3-worker.exe` under `bin/` (matching [bin/checksums.json](bin/checksums.json)).
- **Optional NLLB-200 translation model:** Run once online with a pinned 40-hex Hugging Face commit SHA:
  ```powershell
  .\.venv\Scripts\python.exe scripts/prepare_nllb_model.py --revision <40-hex-commit-sha>
  ```

### Test, Lint & Build Installer
```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check app tests scripts
.\.venv\Scripts\black.exe --check app tests scripts
.\.venv\Scripts\pip-audit.exe -r requirements.txt
.\scripts\build_windows.ps1
```

Building the installer requires **Inno Setup 6**:
```powershell
winget install --id JRSoftware.InnoSetup --source winget --scope user
```

See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
</details>
