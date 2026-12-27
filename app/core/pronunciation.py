"""Custom pronunciation dictionary and phonetic respelling rules for Audioworm."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import asdict, dataclass

VALID_MATCH_TYPES = frozenset({"word", "literal", "regex"})
MAX_PATTERN_CHARS = 256
MAX_REPLACEMENT_CHARS = 512
MAX_RULES_COUNT = 500
MAX_RULES_JSON_BYTES = 512 * 1024
MAX_REGEX_BACKREFS = 4
_BACKREF_RE = re.compile(r"(?<!\\)\\(?:[1-9]\d*|g<[^>]+>)")


def _has_unsafe_quantified_group(pattern: str) -> bool:
    """Detect nested quantifiers and quantified alternation groups across arbitrary nesting."""
    n = len(pattern)
    i = 0
    in_char_class = False
    # Each stack frame: [has_quantifier_inside, has_alternation_inside]
    stack: list[list[bool]] = []

    def _is_repeating_quantifier(pos: int) -> tuple[bool, int]:
        if pos >= n:
            return (False, pos)
        ch = pattern[pos]
        if ch in ("+", "*"):
            return (True, pos + 1)
        if ch == "{":
            close = pattern.find("}", pos + 1)
            if close != -1:
                body = pattern[pos + 1 : close]
                if "," in body:
                    return (True, close + 1)
                if body.isdigit() and int(body) >= 2:
                    return (True, close + 1)
        return (False, pos)

    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            i += 1
            continue
        if ch == "(":
            stack.append([False, False])
            i += 1
            continue
        if ch == "|":
            if stack:
                stack[-1][1] = True
            i += 1
            continue
        if ch == ")":
            if stack:
                has_q, has_alt = stack.pop()
                is_rep, next_i = _is_repeating_quantifier(i + 1)
                if is_rep and (has_q or has_alt):
                    return True
                if stack and (has_q or is_rep):
                    stack[-1][0] = True
                i = next_i if is_rep else i + 1
                continue
            i += 1
            continue
        is_rep, next_i = _is_repeating_quantifier(i)
        if is_rep:
            if stack:
                stack[-1][0] = True
            i = next_i
            continue
        i += 1
    return False


class PronunciationRuleError(ValueError):
    """Raised when a user pronunciation rule is malformed or unsafe."""


@dataclass(frozen=True)
class PronunciationRule:
    """Single text rewrite rule applied before TTS text normalization."""

    pattern: str
    replacement: str
    match_type: str = "word"  # word | literal | regex
    case_sensitive: bool = False
    enabled: bool = True
    notes: str = ""


def validate_rule(rule: PronunciationRule) -> PronunciationRule:
    """Validate pattern, replacement, and regex syntax for one rule."""
    pattern = unicodedata.normalize("NFC", str(rule.pattern or "").strip())
    replacement = unicodedata.normalize("NFC", str(rule.replacement or "").strip())
    match_type = str(rule.match_type or "word").strip().lower()
    if not pattern:
        raise PronunciationRuleError("Pronunciation word or pattern cannot be empty.")
    if not replacement:
        raise PronunciationRuleError("Spoken pronunciation cannot be empty.")
    if len(pattern) > MAX_PATTERN_CHARS:
        raise PronunciationRuleError(f"Pattern exceeds {MAX_PATTERN_CHARS} characters.")
    if len(replacement) > MAX_REPLACEMENT_CHARS:
        raise PronunciationRuleError(
            f"Pronunciation exceeds {MAX_REPLACEMENT_CHARS} characters."
        )
    if match_type not in VALID_MATCH_TYPES:
        raise PronunciationRuleError(f"Unsupported match type: {match_type}")
    if match_type == "regex":
        if _has_unsafe_quantified_group(pattern):
            raise PronunciationRuleError(
                "Regex pattern contains nested quantifiers or repeated alternation and may be unsafe."
            )
        if len(_BACKREF_RE.findall(replacement)) > MAX_REGEX_BACKREFS:
            raise PronunciationRuleError(
                f"Regex replacement cannot contain more than {MAX_REGEX_BACKREFS} backreferences."
            )
        flags = 0 if rule.case_sensitive else re.IGNORECASE
        try:
            compiled = re.compile(pattern, flags=flags)
            # Verify replacement backreferences do not raise re.error at synthesis time
            compiled.sub(replacement, "")
        except re.error as exc:
            raise PronunciationRuleError(
                f"Invalid regex pattern or replacement: {exc}"
            ) from exc

    return PronunciationRule(
        pattern=pattern,
        replacement=replacement,
        match_type=match_type,
        case_sensitive=bool(rule.case_sensitive),
        enabled=bool(rule.enabled),
        notes=str(rule.notes or "").strip()[:200],
    )


def _is_word_char(ch: str) -> bool:
    """Return True for Unicode letters, digits, combining marks/matras, and underscores."""
    if not ch:
        return False
    if ch == "_":
        return True
    return unicodedata.category(ch)[0] in ("L", "N", "M")


def _is_unspaced_script_char(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x312F  # Hiragana, Katakana, Bopomofo
        or 0x3400 <= cp <= 0x4DBF  # CJK Extension A
        or 0x4E00 <= cp <= 0x9FFF  # CJK Unified Ideographs
        or 0x0E00 <= cp <= 0x0EFF  # Thai & Lao
        or 0x1000 <= cp <= 0x109F  # Myanmar
        or 0x1780 <= cp <= 0x17FF  # Khmer
    )


def infer_language_for_text(text: str, fallback: str = "en_us") -> str:
    """Infer a canonical ZONOS3 language code in a single pass for non-Latin scripts."""
    fb = str(fallback or "en_us").strip().lower()
    raw = str(text or "")
    if not raw or raw.isascii():
        return fb or "en_us"
    clean = unicodedata.normalize("NFC", raw)
    has_cjk = False
    other_lang: str | None = None
    for ch in clean:
        cp = ord(ch)
        if cp < 0x0370:
            continue
        if 0x3040 <= cp <= 0x30FF:
            return "ja"
        if 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF:
            return "ko"
        if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
            has_cjk = True
            continue
        if other_lang is None:
            if 0x0900 <= cp <= 0x097F:
                other_lang = fb if fb == "mr" else "hi"
            elif 0x0980 <= cp <= 0x09FF:
                other_lang = "bn"
            elif 0x0A00 <= cp <= 0x0A7F:
                other_lang = "pa"
            elif 0x0A80 <= cp <= 0x0AFF:
                other_lang = "gu"
            elif 0x0B00 <= cp <= 0x0B7F:
                other_lang = "or"
            elif 0x0B80 <= cp <= 0x0BFF:
                other_lang = "ta"
            elif 0x0C00 <= cp <= 0x0C7F:
                other_lang = "te"
            elif 0x0C80 <= cp <= 0x0CFF:
                other_lang = "kn"
            elif 0x0D00 <= cp <= 0x0D7F:
                other_lang = "ml"
            elif 0x0E00 <= cp <= 0x0E7F:
                other_lang = "th"
            elif 0x10A0 <= cp <= 0x10FF:
                other_lang = "ka"
            elif 0x0590 <= cp <= 0x05FF:
                other_lang = "he"
            elif 0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F:
                other_lang = fb if fb in ("ar", "ur") else "ar"
            elif 0x0400 <= cp <= 0x04FF:
                other_lang = fb if fb in ("ru", "uk", "bg") else "ru"
            elif 0x0370 <= cp <= 0x03FF:
                other_lang = "el"
    if has_cjk:
        return fb if fb in ("cmn", "ja") else "cmn"
    return other_lang or fb or "en_us"


@dataclass(frozen=True)
class CompiledPronunciationRule:
    """Pre-validated, pre-compiled pronunciation rule for fast per-segment rewriting."""

    pattern: re.Pattern[str]
    replacement: str
    match_type: str  # word | literal | regex
    check_word_bounds: bool = False
    needle_lower: str = ""


def _compile_rule(rule: PronunciationRule) -> re.Pattern[str]:
    flags = 0 if rule.case_sensitive else re.IGNORECASE
    if rule.match_type in ("word", "literal"):
        return re.compile(re.escape(rule.pattern), flags=flags)
    if rule.match_type == "regex":
        return re.compile(rule.pattern, flags=flags)
    raise PronunciationRuleError(f"Unsupported match type: {rule.match_type}")


def compile_pronunciation_rules(
    rules: Iterable[PronunciationRule] | None,
) -> tuple[CompiledPronunciationRule, ...]:
    """Validate and compile enabled pronunciation rules once before a generation job."""
    if not rules:
        return ()
    compiled_list: list[CompiledPronunciationRule] = []
    for raw_rule in rules:
        if not raw_rule.enabled:
            continue
        rule = validate_rule(raw_rule)
        pat = _compile_rule(rule)
        check_bounds = rule.match_type == "word" and not any(
            _is_unspaced_script_char(ch) for ch in rule.pattern
        )
        compiled_list.append(
            CompiledPronunciationRule(
                pattern=pat,
                replacement=rule.replacement,
                match_type=rule.match_type,
                check_word_bounds=check_bounds,
                needle_lower="" if rule.match_type == "regex" else rule.pattern.lower(),
            )
        )
    return tuple(compiled_list)


def _make_word_replacer(src: str, rep: str):
    n = len(src)

    def _replace_word(m: re.Match[str]) -> str:
        s, e = m.start(), m.end()
        if (s > 0 and _is_word_char(src[s - 1])) or (e < n and _is_word_char(src[e])):
            return m.group(0)
        return rep

    return _replace_word


def apply_compiled_pronunciation_rules(
    text: str, compiled_rules: Iterable[CompiledPronunciationRule] | None
) -> str:
    """Apply pre-compiled pronunciation rules to text without re-validating or recompiling."""
    if not text or not compiled_rules:
        return text
    out = unicodedata.normalize("NFC", str(text))
    out_lower = out.lower()
    max_output_chars = max(4096, len(out) * 8)
    for rule in compiled_rules:
        if rule.needle_lower and rule.needle_lower not in out_lower:
            continue
        if rule.match_type == "regex":
            total_len = 0
            last_end = 0
            pieces: list[str] = []
            for m in rule.pattern.finditer(out):
                prefix = out[last_end : m.start()]
                expanded = m.expand(rule.replacement)
                total_len += len(prefix) + len(expanded)
                if total_len > max_output_chars:
                    raise PronunciationRuleError(
                        "Pronunciation rules expanded text beyond the safety limit."
                    )
                pieces.append(prefix)
                pieces.append(expanded)
                last_end = m.end()
            if pieces:
                tail = out[last_end:]
                if total_len + len(tail) > max_output_chars:
                    raise PronunciationRuleError(
                        "Pronunciation rules expanded text beyond the safety limit."
                    )
                pieces.append(tail)
                new_out = "".join(pieces)
            else:
                new_out = out
        elif rule.check_word_bounds:
            new_out = rule.pattern.sub(_make_word_replacer(out, rule.replacement), out)
        else:
            # Unspaced scripts and literal phrases replace directly without backreference parsing.
            new_out = rule.pattern.sub(lambda _m, rep=rule.replacement: rep, out)
        if new_out != out:
            out = new_out
            if len(out) > max_output_chars:
                raise PronunciationRuleError(
                    "Pronunciation rules expanded text beyond the safety limit."
                )
            out_lower = out.lower()
    return out


def apply_pronunciation_rules(text: str, rules: Iterable[PronunciationRule] | None) -> str:
    """Apply enabled pronunciation rules to text in sequence before synthesis."""
    if not text or not rules:
        return text
    return apply_compiled_pronunciation_rules(text, compile_pronunciation_rules(rules))


_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
_VALID_ROMAN_RE = re.compile(
    r"^M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$"
)
_ROMAN_CONTEXT_RE = re.compile(
    r"\b(?P<kw>Chapter|Part|Book|Section|Act|Volume|Vol\.|Scene|Phase|Stage|"
    r"Grade|Level|Class|Episode|Canto|Psalm|Article|Clause|Rule|Appendix|"
    r"Table|Figure|Fig\.|World War|War|King|Queen|Prince|Princess|Pope|"
    r"Emperor|Tsar|Czar|Henry|Edward|George|Louis|Charles|Philip|James|"
    r"William|Richard|Elizabeth|Victoria|John|Paul|Leo|Pius|Benedict|Gregory|"
    r"Alexander|Nicholas|Frederick|Ferdinand|Peter|Catherine|Mary)\s+"
    r"(?P<rom>[IVXLCDM]{1,7})\b",
    re.IGNORECASE,
)
_ROMAN_HEADING_RE = re.compile(r"(?m)^(?P<lead>\s*)(?P<rom>[IVXLCDM]{2,7}|[VX])\.(?=\s|$)")
_ROMAN_IVX_STANDALONE_RE = re.compile(r"\b(?P<rom>[IVX]{2,7})\b")

_SYMBOL_STRIP_RE = re.compile(r"[|¦│┃─━═*`_~^#@\\\[\]{}<>=+•▪●◆■□◦‣†‡§¶©®™]+")
_MULTI_DASH_RE = re.compile(r"(?:\s*[—–]\s*|\s*-{2,}\s*)")
_ELLIPSIS_RE = re.compile(r"(?:\u2026|\.\s*\.\s*\.(?:\s*\.)*)")
_SLASH_RE = re.compile(r"\s*/+\s*")
_PARENS_RE = re.compile(r"[()]")
_QUOTE_CHARS_RE = re.compile(r'["\u201c\u201d\u00ab\u00bb\u201e]')
_OUTER_SINGLE_QUOTE_RE = re.compile(r"(?<!\w)['\u2018\u2019]|['\u2018\u2019](?!\w)")
_STANDALONE_PUNCT_RE = re.compile(r"(?:(?<=^)|(?<=\s))[.,;:!?।॥。！？،؛؟۔]+(?=\s|$)")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,;:!?।॥。！？،؛؟۔])")
_PUNCT_BEFORE_END_RE = re.compile(r"[,;:،؛、，]+\s*([.,;:!?।॥。！？،؛؟۔])")
_DUP_PUNCT_RE = re.compile(r"([.,;:!?।॥。！？،؛؟۔]){2,}")
_WS_COLLAPSE_RE = re.compile(r"\s+")
_LEADING_CLAUSE_PUNCT_RE = re.compile(r"^[,;:،؛、，\s]+")
_ALL_CAPS_WORD_RE = re.compile(r"\b[A-Z]{4,}\b")
_SENTENCE_END_PUNCT = frozenset(".?!।॥。！？؟۔")
_CLAUSE_END_PUNCT = frozenset(",;:،؛、，")


def roman_to_int(token: str) -> int | None:
    """Convert a strict uppercase Roman numeral (1..3999) to int, or None if invalid."""
    clean = str(token or "").strip().upper()
    if not clean or not _VALID_ROMAN_RE.match(clean):
        return None
    total = 0
    prev = 0
    for ch in reversed(clean):
        val = _ROMAN_VALUES[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if 1 <= total <= 3999 else None


def convert_roman_numerals(text: str) -> str:
    """Convert Roman numerals in safe heading/title/standalone contexts to numbers."""
    if not text:
        return text

    def _replace_ctx(match: re.Match[str]) -> str:
        rom = match.group("rom")
        if rom != rom.upper():
            return match.group(0)
        val = roman_to_int(rom)
        if val is None:
            return match.group(0)
        return f"{match.group('kw')} {val}"

    out = _ROMAN_CONTEXT_RE.sub(_replace_ctx, text)

    def _replace_heading(match: re.Match[str]) -> str:
        val = roman_to_int(match.group("rom"))
        if val is None:
            return match.group(0)
        return f"{match.group('lead')}{val}."

    out = _ROMAN_HEADING_RE.sub(_replace_heading, out)

    def _replace_ivx(match: re.Match[str]) -> str:
        token = match.group("rom")
        if token == "IV":
            return token
        val = roman_to_int(token)
        return str(val) if val is not None else match.group(0)

    return _ROMAN_IVX_STANDALONE_RE.sub(_replace_ivx, out)


def normalize_text_for_tts(text: str) -> str:
    """Clean symbols, standalone punctuation, and Roman numerals for natural speech."""
    if not text:
        return ""
    out = unicodedata.normalize("NFC", str(text))
    out = convert_roman_numerals(out)
    out = _QUOTE_CHARS_RE.sub(" ", out)
    out = _OUTER_SINGLE_QUOTE_RE.sub(" ", out)
    out = _SYMBOL_STRIP_RE.sub(" ", out)
    out = _SLASH_RE.sub(" ", out)
    out = _MULTI_DASH_RE.sub(", ", out)
    out = _ELLIPSIS_RE.sub(". ", out)
    out = _PARENS_RE.sub(", ", out)
    out = _STANDALONE_PUNCT_RE.sub(" ", out)
    out = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", out)
    out = _PUNCT_BEFORE_END_RE.sub(r"\1", out)
    out = _DUP_PUNCT_RE.sub(r"\1", out)
    out = _ALL_CAPS_WORD_RE.sub(lambda m: m.group(0).lower(), out)
    out = _WS_COLLAPSE_RE.sub(" ", out).strip()
    out = _LEADING_CLAUSE_PUNCT_RE.sub("", out).strip()
    if not out or not any(ch.isalnum() for ch in out):
        return ""
    if out[-1] in _CLAUSE_END_PUNCT:
        out = out[:-1].rstrip() + "."
    elif out[-1] not in _SENTENCE_END_PUNCT:
        out += "."
    return out


def merge_rule_sets(
    global_rules: Iterable[PronunciationRule] | None,
    book_rules: Iterable[PronunciationRule] | None,
) -> list[PronunciationRule]:
    """Merge book-specific rules (first priority) with global dictionary rules."""
    merged: list[PronunciationRule] = []
    if book_rules:
        merged.extend(validate_rule(r) for r in book_rules if r.enabled)
    if global_rules:
        seen = {(r.pattern.lower(), r.match_type) for r in merged}
        for r in global_rules:
            if not r.enabled:
                continue
            vr = validate_rule(r)
            if (vr.pattern.lower(), vr.match_type) not in seen:
                seen.add((vr.pattern.lower(), vr.match_type))
                merged.append(vr)
    return merged[:MAX_RULES_COUNT]


def spell_out_hint(token: str, style: str = "letters") -> str:
    """Suggest spaced pronunciation helpers for initialisms or syllable guides."""
    cleaned = str(token or "").strip()
    if not cleaned:
        return ""
    if style == "letters":
        letters = [ch for ch in cleaned if ch.isalnum()]
        return " ".join(letters)
    return cleaned


def rules_to_json(rules: Iterable[PronunciationRule]) -> str:
    """Serialize pronunciation rules to compact JSON."""
    payload = [asdict(validate_rule(r)) for r in rules]
    return json.dumps(payload, ensure_ascii=False)


def rules_from_json(raw: str | None) -> list[PronunciationRule]:
    """Parse pronunciation rules from JSON safely, returning an empty list if blank."""
    if not raw or not str(raw).strip():
        return []
    raw_str = str(raw)
    if len(raw_str) > MAX_RULES_JSON_BYTES:
        raise PronunciationRuleError("Pronunciation rules payload exceeds size limit.")
    try:
        parsed = json.loads(raw_str)
    except json.JSONDecodeError as exc:
        raise PronunciationRuleError(f"Invalid pronunciation rules JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise PronunciationRuleError("Pronunciation rules payload must be a JSON list.")
    out: list[PronunciationRule] = []
    for item in parsed[:MAX_RULES_COUNT]:
        if not isinstance(item, dict):
            continue
        out.append(
            validate_rule(
                PronunciationRule(
                    pattern=str(item.get("pattern") or ""),
                    replacement=str(item.get("replacement") or ""),
                    match_type=str(item.get("match_type") or "word"),
                    case_sensitive=bool(item.get("case_sensitive", False)),
                    enabled=bool(item.get("enabled", True)),
                    notes=str(item.get("notes") or ""),
                )
            )
        )
    return out
