# Developer & Build Guide

Technical setup, model weights, testing, and Windows packaging instructions for **Audioworm**. For the consumer-facing overview, see [README.md](../README.md).

## Run from Source (Windows 10/11 64-bit, Python 3.14)

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m app.main
```

## Model Weights & Native Worker (Source Builds)

Large binary artifacts are excluded from git via `.gitignore`:

- **ZONOS3-Mini weights & voices:** Place `backbone-ptq.gguf`, `zac-keep2.gguf`, `steer.gguf`, and `voices/English/*.embedding.npy` under `models/zonos3/` matching `models/checksums.json`.
- **Native TTS worker:** Place `zonos3-worker.exe` under `bin/` matching `bin/checksums.json`.
- **Optional NLLB-200 translation model:** Run once online with a pinned 40-character Hugging Face commit SHA:
  ```powershell
  .\.venv\Scripts\python.exe scripts/prepare_nllb_model.py --revision <40-hex-commit-sha>
  ```

## Test, Lint, Security Audit & Installer Build

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check app tests
.\.venv\Scripts\black.exe --check app tests
.\.venv\Scripts\pip-audit.exe -r requirements.txt
.\scripts\build_windows.ps1
```

Building the installer requires **Inno Setup 6**:

```powershell
winget install --id JRSoftware.InnoSetup --source winget --scope user
```

## Architecture & Technical Notes

- **UI:** PySide6 / Qt 6 (`app/ui/`), centralized copy in `app/ui/strings.py`, System/Dark/Light/Sepia tokens in `app/ui/theme.py`, Lucide SVG icons in `assets/icons/`.
- **Offline speech synthesis:** Local `ZONOS3-Mini` GGUF models driven by `bin/zonos3-worker.exe` over stdio JSON with automatic Vulkan GPU acceleration and CPU fallback (`app/core/zonos3_engine.py`).
- **Offline translation:** `NLLB-200-Distilled-600M` (INT8) via `CTranslate2` and `SentencePiece` (`app/core/translator.py`), with optional Authenticode-verified external NVIDIA CUDA 12 DLL loading.
- **Audio & document processing:** Isolated PDF/EPUB parsing workers (`pypdf`, `pypdfium2`), `mutagen` for M4B/MP3 import and ID3 tagging, `soundfile`/`libsndfile` for MP3/FLAC audio handling, Qt `QPdfWriter` + custom EPUB 3 packager (`app/core/doc_export.py`).
- **Local storage & security:** SQLite (`audioworm.db`), archived books, covers, and audio stored under `%LOCALAPPDATA%\Audioworm` (unencrypted, NTFS user-profile permissions). Startup socket guard, path traversal protections, and runtime SHA-256 verification live in `app/core/security.py`. See [SECURITY.md](../SECURITY.md).
- **Bundle & installer sizes:** `models/zonos3/` (~1.04 GiB), `models/nllb200/` (~601 MB), `bin/zonos3-worker.exe` (~73 MB), PyInstaller bundle `dist/Audioworm/` (~1.91 GiB), Inno Setup installer `installer/Output/Audioworm.exe` (~1.43 GiB, currently unsigned).
- **Checksum verification for released installers (PowerShell):**
  ```powershell
  Get-FileHash .\Audioworm.exe -Algorithm SHA256
  ```
  Compare the hash with `Audioworm.exe.sha256` on the [Releases page](https://github.com/rakeshks2k/Audioworm/releases).

## Licensing Summary

- **Audioworm:** `GPL-3.0-or-later` ([LICENSE](../LICENSE)).
- **NLLB-200-Distilled-600M:** `CC-BY-NC-4.0`, non-commercial use only ([LICENSES/CC-BY-NC-4.0.txt](../LICENSES/CC-BY-NC-4.0.txt)).
- **All third-party attributions:** [THIRD_PARTY_LICENSES.txt](../THIRD_PARTY_LICENSES.txt) and `LICENSES/`.
