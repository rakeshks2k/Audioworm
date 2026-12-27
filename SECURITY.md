# Security Policy

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues.

Instead, report them privately via GitHub **Private Vulnerability Reporting** (Security → Advisories → Report a vulnerability) on the repository, or contact the maintainer with:
- A clear description of the issue and potential impact.
- Minimal reproduction steps (no copyrighted book files or personal data).
- Your Windows version (for example, Windows 11 24H2).

## Security Architecture

Audioworm is designed to operate **100% offline**:
- `app.core.security.install_no_network_guard()` blocks Python `socket` networking at process startup before Qt or application modules load as defense in depth. *(Note: Python monkey-patching cannot intercept native C/C++ libraries such as QtMultimedia/FFmpeg, PDFium, or `zonos3-worker.exe`; verify zero egress with OS firewall/network monitoring on release builds.)*
- `app.core.security.safe_join()` rejects parent traversal (`..`), absolute paths, alternate data streams (`:`), null bytes, and reserved Windows device names.
- PDF and EPUB parsing execute in isolated spawned worker processes (`app.core.worker_pool.run_isolated_worker()`) with strict byte/page/character/entry limits, timeouts, and zip-bomb / XML-entity guards.
- Bundled models (`models/checksums.json`) and the native TTS worker (`bin/checksums.json`) are SHA-256 verified both during release packaging (`scripts/build_windows.ps1`) and at runtime.
- Optional external CUDA 12 runtime DLLs (used for GPU-accelerated NLLB translation) are **never** added blindly to the process-wide Windows DLL search path; each DLL is offline Authenticode-verified (must be signed by `NVIDIA Corporation`) using `WTD_CACHE_ONLY_URL_RETRIEVAL` before loading by full absolute path.
- `zonos3-worker.exe` is bound to a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and an `atexit` handler to prevent orphaned background processes.
- Runtime dependencies are hash-pinned in `requirements.txt` and installed with `--require-hashes`.

## Installation Security & Local Data

- **Per-user vs. all-users installation:** `Audioworm.exe` (installer) defaults to per-user installation (`%LOCALAPPDATA%\Programs\Audioworm`, no admin rights required). Using `{autopf}`, selecting **Install for all users** places binaries in `C:\Program Files\Audioworm` (recommended on shared machines to prevent standard-user processes from modifying installed EXEs/DLLs).
- **Local storage:** Your library database (`audioworm.db`), archived books, and generated audio are stored unencrypted under `%LOCALAPPDATA%\Audioworm`, protected by Windows NTFS user-profile permissions (use BitLocker for encryption at rest).
- **Logs:** Rotating logs under `%LOCALAPPDATA%\Audioworm\logs\app.log` exclude book text and bookmark notes, though exception tracebacks or media errors may include local file paths/usernames. Please redact personal paths if sharing logs publicly.
- **Release integrity & code signing:** Release builds publish `Audioworm.exe.sha256` alongside the installer. `scripts/build_windows.ps1` and `installer/audioworm.iss` support Authenticode signing (`AUDIOWORM_SIGN_CMD` / `-SignToolCommand`). Until free OSS signing (e.g., SignPath.io) is enabled, pre-releases are unsigned and should be verified against the published SHA-256 checksum.

## Supported Releases

Security fixes are provided for the current public release of Audioworm published on GitHub Releases. Please download the latest `Audioworm.exe` from the repository's Releases page.

## Known Non-Reachable Advisories

- **Pillow `13.0.0` (`CVE-2026-137940`):** Medium-severity integer overflow in `ImageMath` `DIV_I`/`MOD_I` (fixed in Pillow `13.1.0`, not yet published on PyPI as of 2026-12-26). Audioworm does **not** use `ImageMath` anywhere and only decodes PNG/JPG cover images for sanitization and JPEG re-encoding. Will upgrade as soon as `13.1.0` is available on PyPI.
