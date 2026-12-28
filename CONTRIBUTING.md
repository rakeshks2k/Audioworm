# Contributing to Audioworm

Thank you for your interest in contributing to Audioworm!

## Development Setup (Windows 10/11 64-bit)

1. Install **Python 3.14** (64-bit) and **Git**.
2. Clone the repository and create a virtual environment:
   ```powershell
   git clone https://github.com/rakeshks2k/Audioworm.git
   cd Audioworm
   py -3.14 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.txt
   .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
   ```
3. Model weights (`models/zonos3/`, `models/nllb200/`) and `bin/zonos3-worker.exe` are excluded from git due to size. See [docs/development.md](docs/development.md#model-weights--native-worker-source-builds) for setup instructions.

## Checks Before Opening a Pull Request

```powershell
.\.venv\Scripts\ruff.exe check app tests
.\.venv\Scripts\black.exe --check app tests
.\.venv\Scripts\python.exe -m pytest -q
```

- Keep all user-facing strings centralized in `app/ui/strings.py`.
- Never introduce outbound network calls, telemetry, or runtime downloads into `app/`.
- Route filesystem paths derived from untrusted/database inputs through `app.core.security.safe_join()`.
- When adding or upgrading runtime dependencies, update `requirements.in` and regenerate hash-pinned `requirements.txt` with `pip-compile --generate-hashes --output-file=requirements.txt requirements.in`.
- Avoid committing audio files (`.m4b`, `.mp3`, `.wav`), build artifacts (`dist/`, `build/`, `installer/Output/`), or model weights.

## Licensing

By contributing to Audioworm, you agree that your contributions will be licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See [LICENSE](LICENSE).
