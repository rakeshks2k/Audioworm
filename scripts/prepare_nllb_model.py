r"""Dev/build-time script to prepare offline NLLB-200 INT8 CTranslate2 assets & checksums.

Run manually during development or release packaging (never at app runtime):
    .\.venv\Scripts\python.exe scripts/prepare_nllb_model.py --revision <40-hex-commit-sha>
"""

from __future__ import annotations

import argparse
import hmac
import json
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.security import sha256_file  # noqa: E402

PRECONVERTED_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
FILES_TO_FETCH: tuple[tuple[str, str, str], ...] = (
    (PRECONVERTED_REPO, "model.bin", "model.bin"),
    (PRECONVERTED_REPO, "config.json", "config.json"),
    (PRECONVERTED_REPO, "shared_vocabulary.txt", "shared_vocabulary.txt"),
    (PRECONVERTED_REPO, "sentencepiece.bpe.model", "sentencepiece.bpe.model"),
)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ALLOWED_HOSTS = frozenset({"huggingface.co"})


def _validate_download_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in _ALLOWED_HOSTS:
        raise ValueError(f"Refusing download from untrusted scheme or host: {url}")


def _download_file(url: str, dest: Path) -> None:
    _validate_download_url(url)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Audioworm-ModelPrep/1.0"})
    try:
        with (
            urllib.request.urlopen(req, timeout=120) as resp,
            tmp.open("wb") as out,
        ):  # noqa: S310
            shutil.copyfileobj(resp, out, length=1024 * 1024)
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--revision",
        required=True,
        help="Exact 40-character Hugging Face commit SHA (never mutable 'main').",
    )
    parser.add_argument(
        "--update-checksums",
        action="store_true",
        help="Explicitly update models/checksums.json after reviewing downloaded hashes.",
    )
    args = parser.parse_args()
    revision = args.revision.strip().lower()
    if not _SHA_RE.match(revision):
        raise SystemExit(
            "Error: --revision must be a pinned 40-character lowercase hex commit SHA."
        )

    models_dir = ROOT_DIR / "models"
    nllb_dir = models_dir / "nllb200"
    nllb_dir.mkdir(parents=True, exist_ok=True)
    checksums_path = models_dir / "checksums.json"
    checksums = json.loads(checksums_path.read_text(encoding="utf-8"))

    for repo, remote_name, local_name in FILES_TO_FETCH:
        dest = nllb_dir / local_name
        url = f"https://huggingface.co/{repo}/resolve/{revision}/{remote_name}"
        print(f"Downloading {url} -> {dest}")
        _download_file(url, dest)
        actual_hash = sha256_file(dest)
        key = f"nllb200/{local_name}"
        expected_entry = checksums.get(key)
        if not args.update_checksums:
            if not isinstance(expected_entry, dict) or "sha256" not in expected_entry:
                dest.unlink(missing_ok=True)
                raise SystemExit(
                    f"Missing pinned checksum for {key}; pass --update-checksums after verification."
                )
            if not hmac.compare_digest(actual_hash, str(expected_entry["sha256"]).lower()):
                dest.unlink(missing_ok=True)
                raise SystemExit(
                    f"SHA-256 mismatch for {key}: expected={expected_entry['sha256']} actual={actual_hash}"
                )
            print(f"Verified pinned SHA-256 for {key}")
        else:
            checksums[key] = {
                "sha256": actual_hash,
                "size_bytes": dest.stat().st_size,
            }

    if args.update_checksums:
        checksums_path.write_text(
            json.dumps(checksums, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print("Updated models/checksums.json successfully.")
    else:
        print("All downloaded NLLB-200 assets matched pinned SHA-256 checksums.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
