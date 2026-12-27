"""Offline 43-language NLLB-200 (CTranslate2 INT8 + SentencePiece) translator."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.languages import (
    flores_code_for_language,
    get_language_option,
    normalize_language,
)
from app.core.paths import bundle_root, default_models_dir, is_frozen
from app.core.security import (
    fingerprint_files,
    safe_join,
    verify_checksums,
    verify_fingerprint,
)
from app.core.segmenter import segment_chapter_text

NLLB_SUBDIR = "nllb200"
NLLB_MODEL_FILE = "model.bin"
NLLB_CONFIG_FILE = "config.json"
NLLB_SP_FILE = "sentencepiece.bpe.model"
NLLB_VOCAB_CANDIDATES: tuple[str, ...] = (
    "shared_vocabulary.txt",
    "shared_vocabulary.json",
    "vocabulary.json",
)

TRANSLATION_BATCH_SIZE = 12
TRANSLATION_CPU_TOKEN_BATCH_SIZE = 1024
TRANSLATION_CUDA_TOKEN_BATCH_SIZE = 2048
TRANSLATION_CPU_MAX_BATCH_EXAMPLES = 12
TRANSLATION_CUDA_MAX_BATCH_EXAMPLES = 32
TRANSLATION_MAX_CHUNK_CHARS = 600
TRANSLATION_MAX_CACHE_ENTRIES = 10_000
TRANSLATION_ENGINE_VERSION = 4
TRANSLATION_QUALITY_MODES: tuple[str, ...] = ("balanced", "fast")


def beam_size_for_quality(mode: str | None) -> int:
    """Map user-facing translation speed/quality mode to CTranslate2 beam size."""
    clean = str(mode or "balanced").strip().lower()
    if clean == "fast":
        return 1
    return 2


_SPECIAL_OUTPUT_TOKENS = frozenset({"<s>", "</s>", "<pad>", "<unk>", "<mask>"})
_HIGH_EXPANSION_SCRIPTS = frozenset(
    {
        "deva",
        "beng",
        "gujr",
        "guru",
        "knda",
        "mlym",
        "orya",
        "taml",
        "telu",
        "arab",
        "hebr",
        "thai",
        "grek",
        "geor",
    }
)

# Unicode ranges per FLORES-200 script tag (used for dynamic vocabulary reduction).
_SCRIPT_UNICODE_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "latn": ((0x0041, 0x005A), (0x0061, 0x007A), (0x00C0, 0x02AF), (0x1E00, 0x1EFF)),
    "cyrl": ((0x0400, 0x052F),),
    "deva": ((0x0900, 0x097F), (0xA8E0, 0xA8FF)),
    "beng": ((0x0964, 0x0965), (0x0980, 0x09FF)),
    "guru": ((0x0964, 0x0965), (0x0A00, 0x0A7F)),
    "gujr": ((0x0964, 0x0965), (0x0A80, 0x0AFF)),
    "orya": ((0x0964, 0x0965), (0x0B00, 0x0B7F)),
    "taml": ((0x0964, 0x0965), (0x0B80, 0x0BFF)),
    "telu": ((0x0964, 0x0965), (0x0C00, 0x0C7F)),
    "knda": ((0x0964, 0x0965), (0x0C80, 0x0CFF)),
    "mlym": ((0x0964, 0x0965), (0x0D00, 0x0D7F)),
    "thai": ((0x0E00, 0x0E7F),),
    "geor": ((0x10A0, 0x10FF), (0x1C90, 0x1CBF)),
    "grek": ((0x0370, 0x03FF), (0x1F00, 0x1FFF)),
    "hebr": ((0x0590, 0x05FF), (0xFB1D, 0xFB4F)),
    "arab": (
        (0x0600, 0x06FF),
        (0x0750, 0x077F),
        (0x08A0, 0x08FF),
        (0xFB50, 0xFDFF),
        (0xFE70, 0xFEFF),
    ),
    "hang": ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF)),
    "hans": ((0x3000, 0x303F), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xFF00, 0xFFEF)),
    "jpan": (
        (0x3000, 0x30FF),
        (0x31F0, 0x31FF),
        (0x3400, 0x4DBF),
        (0x4E00, 0x9FFF),
        (0xFF00, 0xFFEF),
    ),
}


def _script_tag_for_flores(flores_code: str) -> str:
    parts = flores_code.split("_")
    return parts[1].lower() if len(parts) > 1 else ""


def _in_ranges(cp: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    for lo, hi in ranges:
        if lo <= cp <= hi:
            return True
    return False


def _is_common_vmap_char(cp: int) -> bool:
    """Digits, ASCII punctuation, SentencePiece space, general punctuation, and basic symbols."""
    return (
        (0x0020 <= cp <= 0x0040)
        or (0x005B <= cp <= 0x0060)
        or (0x007B <= cp <= 0x007E)
        or cp == 0x2581
        or (0x2000 <= cp <= 0x206F)
        or (0x00A0 <= cp <= 0x00BF)
    )


def _is_special_or_lang_token(tok: str) -> bool:
    return (
        tok in _SPECIAL_OUTPUT_TOKENS
        or tok == "<mask>"
        or (len(tok) == 8 and tok[3] == "_")
    )


def _build_script_vmap_tokens(vocab_tokens: list[str], script_tag: str) -> list[str] | None:
    """Filter NLLB-200 vocabulary to tokens valid for ``script_tag`` (Tier B for non-Latin)."""
    ranges = _SCRIPT_UNICODE_RANGES.get(script_tag)
    if not ranges:
        return None
    is_latin = script_tag == "latn"
    kept: list[str] = []
    for tok in vocab_tokens:
        if not tok:
            continue
        if _is_special_or_lang_token(tok):
            kept.append(tok)
            continue
        if all(_is_common_vmap_char(ord(c)) or _in_ranges(ord(c), ranges) for c in tok):
            kept.append(tok)
        elif (
            not is_latin
            and len(tok) <= 3
            and all(ord(c) < 128 or ord(c) == 0x2581 for c in tok)
        ):
            # Keep short ASCII subwords so proper nouns/acronyms spell cleanly if kept in English
            kept.append(tok)
    return kept if len(kept) < len(vocab_tokens) else None


def _default_vmap_cache_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path(tempfile.gettempdir())
    return base / "Audioworm" / "cache" / "vmap"


def _prune_stale_sidecars(base: Path, max_age_sec: float = 3600.0) -> None:
    """Best-effort cleanup of orphaned .sidecar_* dirs left by crashed workers."""
    now = time.time()
    try:
        for child in base.iterdir():
            if not child.is_dir() or not child.name.startswith(".sidecar_"):
                continue
            try:
                if child.is_symlink() or (
                    hasattr(os.path, "isjunction") and os.path.isjunction(child)
                ):
                    continue
                if now - child.stat().st_mtime > max_age_sec:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


def _load_vocab_tokens(vocab_path: Path) -> list[str]:
    text = vocab_path.read_text(encoding="utf-8")
    if vocab_path.suffix.lower() == ".json":
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [str(tok) for tok in parsed]
        if isinstance(parsed, dict):
            return [str(tok) for tok in parsed.keys()]
        return []
    return text.splitlines()


def _ensure_cached_vmap_file(
    model_dir: Path, vocab_name: str, script_tag: str
) -> Path | None:
    """Build or reuse a cached per-script ``vmap.txt`` outside ``models/nllb200``."""
    if script_tag not in _SCRIPT_UNICODE_RANGES:
        return None
    vocab_path = safe_join(model_dir, vocab_name)
    st = vocab_path.stat()
    key = hashlib.sha256(
        f"{vocab_name}:{st.st_size}:{st.st_mtime_ns}:{TRANSLATION_ENGINE_VERSION}".encode(
            "utf-8"
        )
    ).hexdigest()[:12]
    cache_dir = _default_vmap_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f"vmap_{script_tag}_{key}.txt"
    if target.is_file() and target.stat().st_size > 0:
        return target

    tokens = _load_vocab_tokens(vocab_path)
    kept = _build_script_vmap_tokens(tokens, script_tag)
    if not kept:
        return None
    tmp = cache_dir / f".tmp_{script_tag}_{uuid.uuid4().hex}.txt"
    try:
        tmp.write_text("\t" + " ".join(kept) + "\n", encoding="utf-8")
        try:
            os.replace(tmp, target)
        except PermissionError:
            # Another process may currently hold target open/hardlinked on Windows
            if target.is_file() and target.stat().st_size > 0:
                return target
            raise
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return target


def _detect_physical_cores() -> int:
    """Return physical CPU core count to avoid OpenMP Hyper-Threading contention."""
    if os.name == "nt":
        try:

            class _ProcessorCore(ctypes.Structure):
                _fields_ = [("Flags", wintypes.BYTE)]

            class _NumaNode(ctypes.Structure):
                _fields_ = [("NodeNumber", wintypes.DWORD)]

            class _CacheDescriptor(ctypes.Structure):
                _fields_ = [
                    ("Level", wintypes.BYTE),
                    ("Associativity", wintypes.BYTE),
                    ("LineSize", wintypes.WORD),
                    ("Size", wintypes.DWORD),
                    ("Type", ctypes.c_int),
                ]

            class _SlpiUnion(ctypes.Union):
                _fields_ = [
                    ("ProcessorCore", _ProcessorCore),
                    ("NumaNode", _NumaNode),
                    ("Cache", _CacheDescriptor),
                    ("Reserved", ctypes.c_uint64 * 2),
                ]

            class _Slpi(ctypes.Structure):
                _fields_ = [
                    ("ProcessorMask", ctypes.c_size_t),
                    ("Relationship", ctypes.c_int),
                    ("u", _SlpiUnion),
                ]

            buf_len = wintypes.DWORD(0)
            kernel32 = ctypes.windll.kernel32
            kernel32.GetLogicalProcessorInformation.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.GetLogicalProcessorInformation.restype = wintypes.BOOL
            kernel32.GetLogicalProcessorInformation(None, ctypes.byref(buf_len))
            if buf_len.value > 0:
                entry_size = ctypes.sizeof(_Slpi)
                count = buf_len.value // entry_size
                if count > 0:
                    arr = (_Slpi * count)()
                    if kernel32.GetLogicalProcessorInformation(arr, ctypes.byref(buf_len)):
                        phys = sum(1 for item in arr if item.Relationship == 0)
                        if phys >= 1:
                            return phys
        except Exception:
            pass
    logical = os.cpu_count() or 2
    return max(1, logical // 2) if logical >= 2 else 1


def _decoding_length_cap(max_src_tokens: int, tgt_flores: str) -> int:
    """Bound per-batch max decoding length safely to stop runaway loops without truncating."""
    if max_src_tokens <= 0:
        return 512
    parts = tgt_flores.split("_")
    script = parts[1].lower() if len(parts) > 1 else ""
    factor = 3.0 if script in _HIGH_EXPANSION_SCRIPTS else 2.5
    return min(512, max(32, int(max_src_tokens * factor) + 24))


def _plan_token_batches(
    token_lens: list[int],
    max_batch_tokens: int,
    max_batch_examples: int = TRANSLATION_CPU_MAX_BATCH_EXAMPLES,
) -> list[list[int]]:
    """Sort indices by token length and pack bounded dynamic token-budget batches."""
    if not token_lens:
        return []
    budget = max(1, int(max_batch_tokens))
    max_ex = max(1, int(max_batch_examples))
    order = sorted(range(len(token_lens)), key=lambda i: token_lens[i])
    batches: list[list[int]] = []
    cur: list[int] = []
    cur_max = 0
    for idx in order:
        tlen = max(1, int(token_lens[idx]))
        next_max = max(cur_max, tlen)
        if cur and (len(cur) >= max_ex or (len(cur) + 1) * next_max > budget):
            batches.append(cur)
            cur = [idx]
            cur_max = tlen
        else:
            cur.append(idx)
            cur_max = next_max
    if cur:
        batches.append(cur)
    return batches


@dataclass(frozen=True)
class PreparedTranslationChapter:
    """Single-pass segmented and pre-tokenized chapter ready for batched translation."""

    para_sentences: list[list[str]]
    flat_sentences: list[str]
    unique_texts: list[str]
    sent_to_unique: list[int]
    raw_pieces: list[list[str]]
    token_lens: list[int]
    batches: list[list[int]]
    work_plan: list[float]


@dataclass(frozen=True)
class TranslationBatchMetrics:
    """Exact work-unit and wall-clock metrics for one translated batch."""

    done_items: int
    total_items: int
    batch_size: int
    src_chars: int
    max_src_tokens: int
    elapsed_sec: float
    resolved_device: str
    work_units: float


class TranslationModelMissingError(FileNotFoundError):
    """Raised when the optional offline NLLB-200 model pack is not installed."""


def nllb_model_dir(models_dir: Path | None = None) -> Path:
    """Return path to the bundled offline NLLB-200 CTranslate2 model folder."""
    root = (models_dir or default_models_dir()).resolve()
    return safe_join(root, NLLB_SUBDIR)


def _present_vocab_filename(model_dir: Path) -> str | None:
    for fname in NLLB_VOCAB_CANDIDATES:
        if safe_join(model_dir, fname).is_file():
            return fname
    return None


def is_translation_model_available(models_dir: Path | None = None) -> bool:
    """Return True if all required NLLB-200 CTranslate2 files exist locally."""
    try:
        mdir = nllb_model_dir(models_dir)
    except Exception:
        return False
    if not mdir.is_dir():
        return False
    req = (
        safe_join(mdir, NLLB_MODEL_FILE).is_file()
        and safe_join(mdir, NLLB_CONFIG_FILE).is_file()
        and safe_join(mdir, NLLB_SP_FILE).is_file()
        and _present_vocab_filename(mdir) is not None
    )
    return req


_VERIFIED_MODEL_CACHE: dict[Path, tuple[tuple[str, int, int], ...]] = {}
_VERIFIED_FINGERPRINTS: dict[Path, dict[str, tuple[int, int]]] = {}
_CACHE_LOCK = threading.Lock()
_CHECKSUM_CACHE_MIN_AGE_NS = 2_000_000_000


def get_verified_nllb_fingerprint(
    models_dir: Path | None = None,
) -> dict[str, tuple[int, int]] | None:
    """Return cached in-session NLLB (size, mtime_ns) fingerprint for models_dir, if any."""
    root = (models_dir or default_models_dir()).resolve()
    with _CACHE_LOCK:
        fp = _VERIFIED_FINGERPRINTS.get(root)
        return dict(fp) if fp else None


def _verification_signature(
    root: Path, targets: list[str]
) -> tuple[tuple[str, int, int], ...] | None:
    """Build a (relpath, size, mtime_ns) signature; return None if any file is too fresh to trust."""
    now_ns = time.time_ns()
    entries: list[tuple[str, int, int]] = []
    for rel in ("checksums.json", *targets):
        p = safe_join(root, rel)
        st = p.stat()
        # Guard against NTFS/FS coarse timestamp granularity on rapid same-size rewrites
        if now_ns - st.st_mtime_ns < _CHECKSUM_CACHE_MIN_AGE_NS:
            return None
        entries.append((rel, int(st.st_size), int(st.st_mtime_ns)))
    return tuple(entries)


def verify_nllb_models(
    models_dir: Path | None = None,
    *,
    use_cache: bool = True,
    expected_fingerprint: dict[str, tuple[int, int]] | None = None,
) -> dict[str, tuple[int, int]]:
    """Verify SHA-256 checksums for bundled NLLB-200 assets (session-cached if unchanged)."""
    root = (models_dir or default_models_dir()).resolve()
    if not is_translation_model_available(root):
        raise TranslationModelMissingError(
            "Offline translation model (models/nllb200) is not installed."
        )
    mdir = safe_join(root, NLLB_SUBDIR)
    vocab_name = _present_vocab_filename(mdir)
    assert vocab_name is not None
    targets = [
        f"{NLLB_SUBDIR}/{NLLB_MODEL_FILE}",
        f"{NLLB_SUBDIR}/{NLLB_CONFIG_FILE}",
        f"{NLLB_SUBDIR}/{NLLB_SP_FILE}",
        f"{NLLB_SUBDIR}/{vocab_name}",
    ]
    if (
        use_cache
        and expected_fingerprint
        and verify_fingerprint(root, targets, expected_fingerprint)
    ):
        with _CACHE_LOCK:
            _VERIFIED_FINGERPRINTS[root] = dict(expected_fingerprint)
        return dict(expected_fingerprint)
    sig = _verification_signature(root, targets) if use_cache else None
    with _CACHE_LOCK:
        if sig is not None and _VERIFIED_MODEL_CACHE.get(root) == sig:
            cached_fp = _VERIFIED_FINGERPRINTS.get(root)
            if cached_fp:
                return dict(cached_fp)
    verify_checksums(root, targets)
    fp = fingerprint_files(root, targets)
    with _CACHE_LOCK:
        if sig is not None:
            _VERIFIED_MODEL_CACHE[root] = sig
        _VERIFIED_FINGERPRINTS[root] = dict(fp)
    return fp


_CUDA_DLL_DIR_HANDLES: list[Any] = []
_CUDA_DLL_DIRS_REGISTERED: set[str] = set()
_VERIFIED_CUDA_DLL_HANDLES: list[Any] = []
_VERIFIED_CUDA_DLL_NAMES: dict[str, str] = {}
_CUDA_REQUIRED_DLLS: tuple[str, ...] = (
    "cublas64_12.dll",
    "cublasLt64_12.dll",
    "cudart64_12.dll",
)
_TRUSTED_CUDA_SIGNER = "nvidia corporation"

# WinVerifyTrust offline-safe flags (never trigger outbound CRL/OCSP network traffic)
_WTD_UI_NONE = 2
_WTD_REVOKE_NONE = 0
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
_WTD_CACHE_ONLY_URL_RETRIEVAL = 0x00001000
_WTD_DISABLE_MD2_MD4 = 0x00002000
_CERT_NAME_SIMPLE_DISPLAY_TYPE = 4
_LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR = 0x00000100
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800


def _verify_authenticode_signer(dll_path: Path, expected_signer_substr: str) -> bool:
    """Verify Windows Authenticode signature offline and match expected leaf signer name.

    Uses ``WTD_CACHE_ONLY_URL_RETRIEVAL`` so verification never makes outbound network
    requests. Fails closed (returns False) on any missing signature, error, or mismatch.
    """
    if os.name != "nt":
        return False
    try:
        resolved = dll_path.resolve(strict=True)
        if not resolved.is_file() or resolved.is_symlink():
            return False
    except OSError:
        return False

    try:

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class _WINTRUST_FILE_INFO(ctypes.Structure):
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("pcwszFilePath", wintypes.LPCWSTR),
                ("hFile", wintypes.HANDLE),
                ("pgKnownSubject", ctypes.c_void_p),
            ]

        class _WINTRUST_DATA(ctypes.Structure):
            _fields_ = [
                ("cbStruct", wintypes.DWORD),
                ("pPolicyCallbackData", ctypes.c_void_p),
                ("pSIPClientData", ctypes.c_void_p),
                ("dwUIChoice", wintypes.DWORD),
                ("fdwRevocationChecks", wintypes.DWORD),
                ("dwUnionChoice", wintypes.DWORD),
                ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
                ("dwStateAction", wintypes.DWORD),
                ("hWVTStateData", wintypes.HANDLE),
                ("pwszURLReference", wintypes.LPCWSTR),
                ("dwProvFlags", wintypes.DWORD),
                ("dwUIContext", wintypes.DWORD),
                ("pSignatureSettings", ctypes.c_void_p),
            ]

        # WINTRUST_ACTION_GENERIC_VERIFY_V2 = {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
        action_guid = _GUID(
            0x00AAC56B,
            0xCD44,
            0x11D0,
            (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
        )
        file_info = _WINTRUST_FILE_INFO(
            cbStruct=ctypes.sizeof(_WINTRUST_FILE_INFO),
            pcwszFilePath=str(resolved),
            hFile=None,
            pgKnownSubject=None,
        )
        trust_data = _WINTRUST_DATA(
            cbStruct=ctypes.sizeof(_WINTRUST_DATA),
            pPolicyCallbackData=None,
            pSIPClientData=None,
            dwUIChoice=_WTD_UI_NONE,
            fdwRevocationChecks=_WTD_REVOKE_NONE,
            dwUnionChoice=_WTD_CHOICE_FILE,
            pFile=ctypes.pointer(file_info),
            dwStateAction=_WTD_STATEACTION_VERIFY,
            hWVTStateData=None,
            pwszURLReference=None,
            dwProvFlags=_WTD_CACHE_ONLY_URL_RETRIEVAL | _WTD_DISABLE_MD2_MD4,
            dwUIContext=0,
            pSignatureSettings=None,
        )

        wintrust = ctypes.windll.wintrust
        wintrust.WinVerifyTrust.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(_WINTRUST_DATA),
        ]
        wintrust.WinVerifyTrust.restype = wintypes.LONG

        status = wintrust.WinVerifyTrust(
            None, ctypes.byref(action_guid), ctypes.byref(trust_data)
        )
        try:
            if status != 0:
                return False
            if not trust_data.hWVTStateData:
                return False

            wintrust.WTHelperProvDataFromStateData.argtypes = [wintypes.HANDLE]
            wintrust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
            prov_data = wintrust.WTHelperProvDataFromStateData(trust_data.hWVTStateData)
            if not prov_data:
                return False

            wintrust.WTHelperGetProvSignerFromChain.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.BOOL,
                wintypes.DWORD,
            ]
            wintrust.WTHelperGetProvSignerFromChain.restype = ctypes.c_void_p
            prov_signer = wintrust.WTHelperGetProvSignerFromChain(prov_data, 0, False, 0)
            if not prov_signer:
                return False

            wintrust.WTHelperGetProvCertFromChain.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            wintrust.WTHelperGetProvCertFromChain.restype = ctypes.c_void_p
            prov_cert_ptr = wintrust.WTHelperGetProvCertFromChain(prov_signer, 0)
            if not prov_cert_ptr:
                return False

            # CRYPT_PROVIDER_CERT starts with cbStruct (DWORD, padded to ptr) then pCert (PCCERT_CONTEXT)
            p_cert_offset = ctypes.sizeof(ctypes.c_void_p)
            cert_context = ctypes.c_void_p.from_address(prov_cert_ptr + p_cert_offset).value
            if not cert_context:
                return False

            crypt32 = ctypes.windll.crypt32
            crypt32.CertGetNameStringW.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.LPWSTR,
                wintypes.DWORD,
            ]
            crypt32.CertGetNameStringW.restype = wintypes.DWORD
            buf_size = 512
            buf = ctypes.create_unicode_buffer(buf_size)
            written = crypt32.CertGetNameStringW(
                cert_context,
                _CERT_NAME_SIMPLE_DISPLAY_TYPE,
                0,
                None,
                buf,
                buf_size,
            )
            if written <= 1:
                return False
            signer_name = buf.value.strip().lower()
            return signer_name == expected_signer_substr.strip().lower()
        finally:
            trust_data.dwStateAction = _WTD_STATEACTION_CLOSE
            wintrust.WinVerifyTrust(
                None, ctypes.byref(action_guid), ctypes.byref(trust_data)
            )
    except Exception:
        return False


def _load_verified_cuda_dlls(
    dirs: list[Path],
) -> tuple[bool, str]:
    """Verify Authenticode (NVIDIA Corporation) and load CUDA 12 DLLs by absolute path.

    Never adds unverified directories to the process-wide Windows DLL search path.
    """
    if os.name != "nt":
        return (True, "")

    missing_or_untrusted: list[str] = []
    search_flags = _LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | _LOAD_LIBRARY_SEARCH_SYSTEM32
    loaded_by_name: dict[str, str] = {}

    for dll_name in _CUDA_REQUIRED_DLLS:
        with _CACHE_LOCK:
            already = _VERIFIED_CUDA_DLL_NAMES.get(dll_name.lower())
        if already:
            loaded_by_name[dll_name] = already
            continue

        verified_path: Path | None = None
        saw_untrusted = False

        # Prefer already-trusted candidate directories first
        for d in dirs:
            candidate = d / dll_name
            if not candidate.is_file():
                continue
            if _verify_authenticode_signer(candidate, _TRUSTED_CUDA_SIGNER):
                verified_path = candidate.resolve()
                break
            saw_untrusted = True

        # Fallback: check Windows System32 only (never CWD or arbitrary PATH entries)
        if verified_path is None:
            sys_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
            sys_candidate = sys_root / dll_name
            if sys_candidate.is_file() and _verify_authenticode_signer(
                sys_candidate, _TRUSTED_CUDA_SIGNER
            ):
                verified_path = sys_candidate.resolve()
            elif sys_candidate.is_file():
                saw_untrusted = True

        if verified_path is None:
            reason = (
                f"{dll_name} failed NVIDIA Authenticode verification"
                if saw_untrusted
                else f"{dll_name} is not installed"
            )
            missing_or_untrusted.append(reason)
            return (False, reason)

        try:
            handle = ctypes.WinDLL(str(verified_path), winmode=search_flags)
            with _CACHE_LOCK:
                _VERIFIED_CUDA_DLL_HANDLES.append(handle)
                _VERIFIED_CUDA_DLL_NAMES[dll_name.lower()] = str(verified_path)
            loaded_by_name[dll_name] = str(verified_path)
        except OSError:
            return (False, f"{dll_name} could not be loaded securely")

    return (len(loaded_by_name) == len(_CUDA_REQUIRED_DLLS), "")


_EXTRA_DLL_DIR_HANDLES: list[Any] = []
_EXTRA_DLL_DIRS_REGISTERED: set[str] = set()


def _ensure_sentencepiece_dll_dirs() -> None:
    """Register delvewheel DLL directories in frozen builds before importing sentencepiece."""
    if os.name != "nt" or not hasattr(os, "add_dll_directory"):
        return
    if not is_frozen():
        return
    root = bundle_root()
    for subdir in ("sentencepiece.libs", "numpy.libs"):
        cand = root / subdir
        if not cand.is_dir():
            continue
        key = str(cand.resolve()).lower()
        with _CACHE_LOCK:
            if key in _EXTRA_DLL_DIRS_REGISTERED:
                continue
            try:
                _EXTRA_DLL_DIR_HANDLES.append(os.add_dll_directory(str(cand.resolve())))
                _EXTRA_DLL_DIRS_REGISTERED.add(key)
            except OSError:
                continue


def _candidate_cuda_dll_dirs(models_dir: Path | None = None) -> list[Path]:
    """Return existing optional Windows directories that may hold CUDA 12 runtime DLLs."""
    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Audioworm" / "cuda")
    if models_dir is not None:
        candidates.append(Path(models_dir).resolve().parent / "cuda")
    cuda_path = os.environ.get("CUDA_PATH")
    if cuda_path:
        candidates.append(Path(cuda_path) / "bin")
    # Support dev/power-user pip installs of nvidia-cublas-cu12 / nvidia-cuda-runtime-cu12
    for pkg in ("nvidia.cublas", "nvidia.cuda_runtime"):
        try:
            spec = importlib.util.find_spec(pkg)
            if spec and spec.submodule_search_locations:
                for loc in spec.submodule_search_locations:
                    candidates.append(Path(loc) / "bin")
        except Exception:
            pass
    out: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            if path.is_dir() and not path.is_symlink():
                key = str(path.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    out.append(path.resolve())
        except OSError:
            continue
    return out


def _register_cuda_dll_dirs(models_dir: Path | None = None) -> list[Path]:
    """Return candidate CUDA 12 DLL directories without exposing unverified dirs globally."""
    return _candidate_cuda_dll_dirs(models_dir)


def _select_ct2_compute_type(device: str) -> str:
    """Pick the fastest supported CTranslate2 compute type for ``device``."""
    if device == "cpu":
        return "int8"
    if device == "cuda":
        try:
            import ctranslate2

            supported = set(ctranslate2.get_supported_compute_types("cuda"))
            for pref in ("int8_float16", "int8_float32", "int8", "float16"):
                if pref in supported:
                    return pref
        except Exception:
            pass
    return "default"


def _diagnose_ct2_device(
    device_mode: str, models_dir: Path | None = None
) -> tuple[str, str]:
    """Return ``(resolved_device, reason)`` with clear diagnostics when CUDA is unavailable."""
    clean = str(device_mode or "auto").strip().lower()
    if clean == "cpu":
        return ("cpu", "cpu requested by settings")
    try:
        import ctranslate2

        cuda_count = ctranslate2.get_cuda_device_count()
        if cuda_count <= 0:
            return ("cpu", "no CUDA-capable GPU detected")
        if os.name == "nt":
            extra_dirs = _register_cuda_dll_dirs(models_dir)
            ok, reason = _load_verified_cuda_dlls(extra_dirs)
            if not ok:
                checked = (
                    f" (checked: {', '.join(str(d) for d in extra_dirs)})"
                    if extra_dirs
                    else " (no CUDA_PATH or %LOCALAPPDATA%\\Audioworm\\cuda folder found)"
                )
                return (
                    "cpu",
                    f"CUDA GPU detected (count={cuda_count}), but {reason}{checked}",
                )
        return ("cuda", f"CUDA GPU ready (count={cuda_count})")
    except Exception as exc:
        return ("cpu", f"CUDA probe failed ({exc.__class__.__name__})")


def _cuda_runtime_ready() -> bool:
    dev, _ = _diagnose_ct2_device("auto")
    return dev == "cuda"


def _resolve_ct2_device(device_mode: str) -> str:
    dev, _ = _diagnose_ct2_device(device_mode)
    return dev


class NllbTranslator:
    """Offline neural machine translator backed by CTranslate2 INT8 and SentencePiece."""

    def __init__(
        self,
        models_dir: Path | None = None,
        device_mode: str = "auto",
        verify_hashes: bool = True,
        intra_threads: int | None = None,
        *,
        target_language: str | None = None,
        use_vmap: bool = True,
        expected_fingerprint: dict[str, tuple[int, int]] | None = None,
        _translator: Any | None = None,
        _sp: Any | None = None,
    ) -> None:
        self.models_dir = (models_dir or default_models_dir()).resolve()
        self.device_mode = device_mode
        self._translator = _translator
        self._sp = _sp
        self._cache: OrderedDict[tuple[str, str, int, str], str] = OrderedDict()
        self._max_batch_tokens = TRANSLATION_CPU_TOKEN_BATCH_SIZE
        self._max_batch_examples = TRANSLATION_CPU_MAX_BATCH_EXAMPLES
        self._use_vmap = bool(use_vmap)
        self._active_vmap_script: str | None = None
        self._vmap_sidecar_dir: Path | None = None
        self._vocab_name: str | None = None
        self._vmap_disabled_reason: str | None = None

        if _translator is not None and _sp is not None:
            self.resolved_device = "mock"
            return

        if verify_hashes:
            verify_nllb_models(self.models_dir, expected_fingerprint=expected_fingerprint)
        elif not is_translation_model_available(self.models_dir):
            raise TranslationModelMissingError(
                "Offline translation model (models/nllb200) is not installed."
            )

        _ensure_sentencepiece_dll_dirs()
        import sentencepiece as spm

        mdir = nllb_model_dir(self.models_dir)
        sp_path = safe_join(mdir, NLLB_SP_FILE)
        threads = intra_threads if intra_threads is not None else _detect_physical_cores()
        self._intra_threads = max(1, int(threads))
        self._mdir = mdir
        self._vocab_name = _present_vocab_filename(mdir)
        self.resolved_device, self.device_reason = _diagnose_ct2_device(
            device_mode, self.models_dir
        )
        self._compute_type = _select_ct2_compute_type(self.resolved_device)
        self._apply_batch_limits()
        self._sp = spm.SentencePieceProcessor(model_file=str(sp_path))
        init_script = (
            _script_tag_for_flores(flores_code_for_language(target_language))
            if target_language
            else None
        )
        self._load_ct2_translator(init_script if self._use_vmap else None)

    def _apply_batch_limits(self) -> None:
        if self.resolved_device == "cuda":
            self._max_batch_tokens = TRANSLATION_CUDA_TOKEN_BATCH_SIZE
            self._max_batch_examples = TRANSLATION_CUDA_MAX_BATCH_EXAMPLES
        else:
            self._max_batch_tokens = TRANSLATION_CPU_TOKEN_BATCH_SIZE
            self._max_batch_examples = TRANSLATION_CPU_MAX_BATCH_EXAMPLES

    def _cleanup_sidecar_dir(self) -> None:
        sdir = self._vmap_sidecar_dir
        self._vmap_sidecar_dir = None
        if sdir is not None and sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)

    def _prepare_vmap_sidecar(self, script_tag: str) -> Path | None:
        """Create a zero-copy NTFS hardlink sidecar dir with cached ``vmap.txt``."""
        if not self._use_vmap or not self._vocab_name or self._vmap_disabled_reason:
            return None
        sdir: Path | None = None
        try:
            vmap_file = _ensure_cached_vmap_file(self._mdir, self._vocab_name, script_tag)
            if vmap_file is None:
                return None
            # Use app-private cache root only (avoid creating broad-ACL folders at drive roots).
            # If the model pack resides on a different volume, hardlinks fail cleanly and we
            # fall back to the full-vocabulary model directory with zero security compromise.
            base = _default_vmap_cache_dir()
            base.mkdir(parents=True, exist_ok=True)
            sdir = base / f".sidecar_{script_tag}_{os.getpid()}_{uuid.uuid4().hex[:8]}"
            _prune_stale_sidecars(base)
            sdir.mkdir(parents=True, exist_ok=True)
            for fname in (NLLB_MODEL_FILE, NLLB_CONFIG_FILE, self._vocab_name):
                src = safe_join(self._mdir, fname)
                os.link(src, sdir / fname)
            os.link(vmap_file, sdir / "vmap.txt")
            return sdir
        except OSError as exc:
            # Cross-volume link or restricted FS: clean up partial dir and fall back cleanly
            if sdir is not None and sdir.exists():
                shutil.rmtree(sdir, ignore_errors=True)
            self._vmap_disabled_reason = str(exc)
            return None
        except Exception:
            if sdir is not None and sdir.exists():
                shutil.rmtree(sdir, ignore_errors=True)
            return None

    def _load_ct2_translator(self, script_tag: str | None) -> None:
        import ctranslate2

        # Release previous translator handle before removing its sidecar directory
        self._translator = None
        self._cleanup_sidecar_dir()
        self._active_vmap_script = None

        model_path = self._mdir
        used_sidecar = False
        if script_tag and self._use_vmap:
            sidecar = self._prepare_vmap_sidecar(script_tag)
            if sidecar is not None:
                model_path = sidecar
                self._vmap_sidecar_dir = sidecar
                self._active_vmap_script = script_tag
                used_sidecar = True

        self._compute_type = _select_ct2_compute_type(self.resolved_device)
        try:
            self._translator = ctranslate2.Translator(
                str(model_path),
                device=self.resolved_device,
                compute_type=self._compute_type,
                intra_threads=self._intra_threads,
                inter_threads=1,
            )
        except Exception as exc:
            if not used_sidecar:
                raise
            # Fall back to full-vocabulary model directory if sidecar loading fails
            self._vmap_disabled_reason = f"sidecar load failed: {exc}"
            self._cleanup_sidecar_dir()
            self._active_vmap_script = None
            self._translator = ctranslate2.Translator(
                str(self._mdir),
                device=self.resolved_device,
                compute_type=self._compute_type,
                intra_threads=self._intra_threads,
                inter_threads=1,
            )

    def _ensure_translator_for_target(self, tgt_flores: str) -> None:
        if (
            self.resolved_device == "mock"
            or not self._use_vmap
            or self._vmap_disabled_reason
        ):
            return
        tgt_script = _script_tag_for_flores(tgt_flores)
        if tgt_script not in _SCRIPT_UNICODE_RANGES:
            return
        if self._translator is not None and self._active_vmap_script == tgt_script:
            return
        self._load_ct2_translator(tgt_script)

    def _fallback_to_cpu(self) -> None:
        if self.resolved_device == "cpu" or self.resolved_device == "mock":
            return
        self.resolved_device = "cpu"
        self.device_reason = "CUDA runtime error; fell back to CPU"
        self._apply_batch_limits()
        self._load_ct2_translator(self._active_vmap_script)

    def _encode_raw_pieces(self, texts: list[str]) -> list[list[str]]:
        if not texts:
            return []
        sp = self._sp
        if sp is None:
            return [[] for _ in texts]
        try:
            encoded = sp.encode(texts, out_type=str)
            return [list(pieces) for pieces in encoded]
        except TypeError, AttributeError:
            return [list(sp.encode(t, out_type=str)) for t in texts]

    def _encode_sentence(self, text: str, src_flores: str) -> list[str]:
        assert self._sp is not None
        return [src_flores, *self._sp.encode(text, out_type=str), "</s>"]

    def _cache_get(
        self, src_flores: str, tgt_flores: str, beam_size: int, text: str
    ) -> str | None:
        key = (src_flores, tgt_flores, beam_size, text)
        val = self._cache.get(key)
        if val is not None:
            self._cache.move_to_end(key)
        return val

    def _cache_put(
        self, src_flores: str, tgt_flores: str, beam_size: int, text: str, value: str
    ) -> None:
        key = (src_flores, tgt_flores, beam_size, text)
        if key in self._cache:
            self._cache.move_to_end(key)
            return
        if len(self._cache) >= TRANSLATION_MAX_CACHE_ENTRIES:
            self._cache.popitem(last=False)
        self._cache[key] = value

    def _split_paragraphs(
        self, text: str, src_code: str
    ) -> tuple[list[list[str]], list[str]]:
        if not text or not text.strip():
            return ([], [])
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
        if not paragraphs:
            return ([], [])
        para_sentences: list[list[str]] = []
        flat_sentences: list[str] = []
        for para in paragraphs:
            if not any(ch.isalnum() for ch in para):
                # Keep punctuation-only dividers out of NLLB inference
                continue
            segs = segment_chapter_text(
                para, max_chars=TRANSLATION_MAX_CHUNK_CHARS, language=src_code
            )
            sent_texts = [s.text for s in segs if s.text.strip()]
            if not sent_texts:
                continue
            para_sentences.append(sent_texts)
            flat_sentences.extend(sent_texts)
        return (para_sentences, flat_sentences)

    def prepare_chapter(
        self, text: str, source_language: str
    ) -> PreparedTranslationChapter:
        """Segment, deduplicate, batch-encode, and plan token batches once per chapter."""
        src_code = normalize_language(source_language)
        para_sentences, flat_sentences = self._split_paragraphs(text, src_code)
        if not flat_sentences:
            return PreparedTranslationChapter([], [], [], [], [], [], [], [])

        unique_texts: list[str] = []
        seen: dict[str, int] = {}
        sent_to_unique: list[int] = []
        for sent in flat_sentences:
            uidx = seen.get(sent)
            if uidx is None:
                uidx = len(unique_texts)
                seen[sent] = uidx
                unique_texts.append(sent)
            sent_to_unique.append(uidx)

        if self._sp is not None:
            raw_pieces = self._encode_raw_pieces(unique_texts)
            token_lens = [len(p) + 2 for p in raw_pieces]
        else:
            raw_pieces = [[] for _ in unique_texts]
            token_lens = [max(1, len(s) // 4) + 2 for s in unique_texts]

        batches = _plan_token_batches(
            token_lens, self._max_batch_tokens, self._max_batch_examples
        )
        work_plan = [
            max(1.0, float(len(b) * max(1, max(token_lens[i] for i in b)))) for b in batches
        ]
        return PreparedTranslationChapter(
            para_sentences=para_sentences,
            flat_sentences=flat_sentences,
            unique_texts=unique_texts,
            sent_to_unique=sent_to_unique,
            raw_pieces=raw_pieces,
            token_lens=token_lens,
            batches=batches,
            work_plan=work_plan,
        )

    def estimate_batch_work_plan(self, text: str, source_language: str) -> list[float]:
        """Return exact per-batch token work units (batch_size * max_src_tokens) for ``text``."""
        return self.prepare_chapter(text, source_language).work_plan

    def _decode_pieces(self, tokens: list[str], tgt_flores: str) -> str:
        assert self._sp is not None
        cleaned = [
            tok
            for tok in tokens
            if tok and tok != tgt_flores and tok not in _SPECIAL_OUTPUT_TOKENS
        ]
        if not cleaned:
            return ""
        return str(self._sp.decode(cleaned)).strip()

    def _run_ct2_batch(
        self,
        batch_inputs: list[list[str]],
        tgt_flores: str,
        *,
        beam_size: int = 2,
        max_decoding_length: int = 256,
    ) -> list[str]:
        self._ensure_translator_for_target(tgt_flores)
        assert self._translator is not None
        if not batch_inputs:
            return []
        eff_beam = max(1, int(beam_size))
        use_vmap_call = self._active_vmap_script is not None
        kwargs: dict[str, Any] = {
            "target_prefix": [[tgt_flores]] * len(batch_inputs),
            "beam_size": eff_beam,
            "max_decoding_length": max(16, min(512, int(max_decoding_length))),
            "repetition_penalty": 1.15,
            "return_scores": False,
        }
        if use_vmap_call:
            kwargs["use_vmap"] = True
        try:
            results = self._translator.translate_batch(batch_inputs, **kwargs)
        except RuntimeError:
            if self.resolved_device == "cuda":
                self._fallback_to_cpu()
                if self._active_vmap_script is not None:
                    kwargs["use_vmap"] = True
                else:
                    kwargs.pop("use_vmap", None)
                results = self._translator.translate_batch(batch_inputs, **kwargs)
            else:
                raise
        return [
            self._decode_pieces(
                list(res.hypotheses[0]) if getattr(res, "hypotheses", None) else [],
                tgt_flores,
            )
            for res in results
        ]

    def _translate_sentences(
        self,
        sentences: list[str],
        src_flores: str,
        tgt_flores: str,
        *,
        beam_size: int = 2,
    ) -> list[str]:
        assert self._translator is not None
        if not sentences:
            return []
        eff_beam = max(1, int(beam_size))
        raw_pieces = self._encode_raw_pieces(sentences)
        token_lens = [len(p) + 2 for p in raw_pieces]
        out = [""] * len(sentences)
        for idxs in _plan_token_batches(
            token_lens, self._max_batch_tokens, self._max_batch_examples
        ):
            batch_inputs = [[src_flores, *raw_pieces[i], "</s>"] for i in idxs]
            max_src = max(token_lens[i] for i in idxs)
            cap = _decoding_length_cap(max_src, tgt_flores)
            decoded = self._run_ct2_batch(
                batch_inputs, tgt_flores, beam_size=eff_beam, max_decoding_length=cap
            )
            for orig_idx, text_out in zip(idxs, decoded, strict=True):
                out[orig_idx] = text_out
        return out

    def translate_titles(
        self,
        titles: list[str],
        source_language: str,
        target_language: str,
        *,
        beam_size: int = 2,
    ) -> list[str]:
        """Batch-translate chapter titles in one deduplicated pass."""
        if not titles:
            return []
        cleaned = [str(t or "").strip() for t in titles]
        src_code = normalize_language(source_language)
        tgt_code = normalize_language(target_language)
        src_flores = flores_code_for_language(src_code)
        tgt_flores = flores_code_for_language(tgt_code)
        if src_flores == tgt_flores:
            return cleaned

        eff_beam = max(1, int(beam_size))
        results = list(cleaned)
        to_run_idx: dict[str, list[int]] = {}
        for idx, clean in enumerate(cleaned):
            if not clean or not any(ch.isalnum() for ch in clean):
                continue
            cached = self._cache_get(src_flores, tgt_flores, eff_beam, clean)
            if cached is not None:
                results[idx] = cached or clean
            else:
                to_run_idx.setdefault(clean, []).append(idx)

        if to_run_idx:
            unique_titles = list(to_run_idx.keys())
            translated = self._translate_sentences(
                unique_titles, src_flores, tgt_flores, beam_size=eff_beam
            )
            for orig, trans in zip(unique_titles, translated, strict=True):
                final = trans.strip() or orig
                self._cache_put(src_flores, tgt_flores, eff_beam, orig, final)
                for idx in to_run_idx[orig]:
                    results[idx] = final
        return results

    def translate_title(
        self,
        title: str,
        source_language: str,
        target_language: str,
        *,
        beam_size: int = 2,
    ) -> str:
        """Translate a short chapter/book title cleanly."""
        out = self.translate_titles(
            [title], source_language, target_language, beam_size=beam_size
        )
        return out[0] if out else str(title or "").strip()

    def translate_text(
        self,
        text: str,
        source_language: str,
        target_language: str,
        *,
        beam_size: int = 2,
        progress_cb: Callable[[int, int], None] | None = None,
        batch_cb: Callable[[TranslationBatchMetrics], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        _prepared: PreparedTranslationChapter | None = None,
    ) -> str:
        """Translate chapter text while preserving paragraph structure."""
        if not text or not text.strip():
            return ""
        src_code = normalize_language(source_language)
        tgt_code = normalize_language(target_language)
        src_flores = flores_code_for_language(src_code)
        tgt_flores = flores_code_for_language(tgt_code)
        if src_flores == tgt_flores:
            if progress_cb is not None:
                progress_cb(1, 1)
            return text

        prepared = (
            _prepared if _prepared is not None else self.prepare_chapter(text, src_code)
        )
        if not prepared.para_sentences:
            return ""

        eff_beam = max(1, int(beam_size))
        unique_count = len(prepared.unique_texts)
        translated_unique: list[str] = [""] * unique_count
        uncached_idxs: list[int] = []
        for uidx, utext in enumerate(prepared.unique_texts):
            cached = self._cache_get(src_flores, tgt_flores, eff_beam, utext)
            if cached is not None:
                translated_unique[uidx] = cached
            else:
                uncached_idxs.append(uidx)

        total_items = max(1, len(prepared.flat_sentences))
        done_unique = unique_count - len(uncached_idxs)

        if uncached_idxs:
            if len(uncached_idxs) == unique_count:
                batches = prepared.batches
            else:
                uncached_lens = [prepared.token_lens[i] for i in uncached_idxs]
                rel_batches = _plan_token_batches(
                    uncached_lens, self._max_batch_tokens, self._max_batch_examples
                )
                batches = [[uncached_idxs[r] for r in rb] for rb in rel_batches]

            for idxs in batches:
                if should_cancel and should_cancel():
                    return ""
                batch_inputs = [[src_flores, *prepared.raw_pieces[i], "</s>"] for i in idxs]
                max_src_tokens = max(prepared.token_lens[i] for i in idxs)
                cap = _decoding_length_cap(max_src_tokens, tgt_flores)
                t_b0 = time.perf_counter()
                decoded = self._run_ct2_batch(
                    batch_inputs,
                    tgt_flores,
                    beam_size=eff_beam,
                    max_decoding_length=cap,
                )
                batch_dt = max(0.001, time.perf_counter() - t_b0)
                for uidx, text_out in zip(idxs, decoded, strict=True):
                    translated_unique[uidx] = text_out
                    self._cache_put(
                        src_flores,
                        tgt_flores,
                        eff_beam,
                        prepared.unique_texts[uidx],
                        text_out,
                    )
                done_unique += len(idxs)
                done_items = (
                    total_items
                    if done_unique >= unique_count
                    else min(
                        total_items, int((done_unique / max(1, unique_count)) * total_items)
                    )
                )
                if batch_cb:
                    batch_cb(
                        TranslationBatchMetrics(
                            done_items=done_items,
                            total_items=total_items,
                            batch_size=len(idxs),
                            src_chars=sum(len(prepared.unique_texts[i]) for i in idxs),
                            max_src_tokens=max_src_tokens,
                            elapsed_sec=batch_dt,
                            resolved_device=self.resolved_device,
                            work_units=max(1.0, float(len(idxs) * max(1, max_src_tokens))),
                        )
                    )
                if progress_cb:
                    progress_cb(done_items, total_items)
        elif progress_cb:
            progress_cb(total_items, total_items)

        if should_cancel and should_cancel():
            return ""

        translated_flat = [translated_unique[uidx] for uidx in prepared.sent_to_unique]
        tgt_join = "" if get_language_option(tgt_code).is_unspaced else " "
        out_paragraphs: list[str] = []
        cursor = 0
        for sent_list in prepared.para_sentences:
            n = len(sent_list)
            pieces = [p.strip() for p in translated_flat[cursor : cursor + n] if p.strip()]
            cursor += n
            if pieces:
                out_paragraphs.append(tgt_join.join(pieces))
        return "\n\n".join(out_paragraphs)

    def close(self) -> None:
        """Release CTranslate2 and SentencePiece native handles, cache, and temp sidecar."""
        self._cache.clear()
        self._translator = None
        self._sp = None
        self._active_vmap_script = None
        self._cleanup_sidecar_dir()

    def __enter__(self) -> NllbTranslator:
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()
