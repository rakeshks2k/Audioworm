"""Smart Voice (Lite): book type detection, speaker attribution, and voice cast."""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core.languages import (
    DEFAULT_LANGUAGE,
    get_language_option,
    normalize_language,
)
from app.core.paths import default_assets_dir
from app.core.segmenter import (
    MAX_SEGMENT_CHARS,
    TextSegment,
    _has_speakable_chars,
    _looks_like_heading,
    _split_long_span,
    effective_max_chars_for_language,
    segment_chapter_text,
)

ZONOS3_FEMALE_POOL = (
    "zonos_savannah",
    "zonos_imogen",
    "zonos_willow",
    "zonos_morgana",
    "zonos_sakura",
)
ZONOS3_MALE_POOL = (
    "zonos_wyatt",
    "zonos_rupert",
    "zonos_cillian",
    "zonos_thaddeus",
    "zonos_jett",
)
ZONOS3_ALL_POOL = ZONOS3_FEMALE_POOL + ZONOS3_MALE_POOL

_QUOTE_SPAN_RE = re.compile(r'["\u201c]([^"\u201d]{2,2000})["\u201d]')
_SPEECH_VERBS = (
    "said|asked|replied|answered|whispered|murmured|muttered|shouted|cried|"
    "called|laughed|sighed|noted|added|continued|explained|warned|told|"
    "yelled|snapped|snarled|growled|chuckled|gasped|exclaimed|sobbed|wept|"
    "breathed|stammered|announced|declared|insisted|demanded|begged|pleaded|"
    "hissed|bellowed|roared|barked|interrupted|protested|observed|remarked|"
    "admitted|confessed|agreed|mused|rejoined"
)
_VERB_BEFORE_NAME_RE = re.compile(
    rf"\b(?P<verb>{_SPEECH_VERBS})\s+(?:(?:Mr|Mrs|Ms|Miss|Dr|Sir|Lord|Lady|King|Queen|Prince|Princess|Duke|Duchess|Master|Madam|Madame|Father|Mother|Uncle|Aunt|Brother|Sister|Monsieur)\.?\s+)?(?P<name>[A-Z][a-z]{{1,24}})\b"
)
_NAME_BEFORE_VERB_RE = re.compile(
    rf"\b(?P<name>[A-Z][a-z]{{1,24}})\s+(?P<verb>{_SPEECH_VERBS})\b"
)
_TITLE_BEFORE_NAME_RE = re.compile(
    r"\b(?P<title>Mr|Mrs|Ms|Miss|Lord|Lady|Sir|King|Queen|Prince|Princess|Duke|Duchess|Master|Madam|Madame|Father|Mother|Brother|Sister|Uncle|Aunt|Monsieur)\.?\s+$",
    re.IGNORECASE,
)
_COLON_SPEAKER_RE = re.compile(
    r"(?:^|[\s\n.!?\u201d\"\u2014\u2013\u2022\-])"
    r"(?:(?P<title>Mr|Mrs|Ms|Miss|Dr|Sir|Lord|Lady|King|Queen|Prince|Princess|Duke|Duchess|Master|Madam|Madame|Father|Mother|Uncle|Aunt|Brother|Sister|Monsieur)\.?\s+)?"
    r"(?P<name>[A-Z][a-z]{1,24})\s*:\s*$"
)
_SCRIPT_CUE_RE = re.compile(
    r"(?:^|(?<=[\s\n.!?\u201d\"\u2014\u2013\u2022]))(?P<name>[A-Z]{2,20}):[ \t]+(?=\S)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_STAGE_DIRECTION_RE = re.compile(
    r"^(?:"
    r"(?:(?:Mr|Mrs|Ms|Miss|Dr|Sir|Lord|Lady|King|Queen|Prince|Princess|Duke|Duchess|Master|Madam|Madame|Father|Mother|Uncle|Aunt|Brother|Sister|Monsieur)\.?\s+)?"
    r"[A-Z][a-z]{1,24}\s+"
    r"(?:entered|turned|smiled|studied|approached|walked|looked|stood|sat|nodded|"
    r"sighed|paused|moved|stepped|opened|closed|stared|frowned|laughed|shook|"
    r"raised|dropped|lifted|reached|grabbed|held|pulled|pushed|glanced|waited|"
    r"crossed|leaned|hurried|left|ran|spoke|watched|listened|whispered|murmured)\b"
    r"|A\s+moment\s+of\s+silence\b"
    r"|Silence\s+(?:fell|passed|hung|followed)\b"
    r")"
)
_NON_SCRIPT_LABELS = frozenset(
    {
        "NOTE",
        "WARNING",
        "WARN",
        "TIP",
        "IMPORTANT",
        "TODO",
        "FIXME",
        "HTTP",
        "HTTPS",
        "URL",
        "URI",
        "PDF",
        "EPUB",
        "ISBN",
        "ISSN",
        "DOI",
        "AM",
        "PM",
        "ID",
        "NO",
        "OK",
        "RE",
        "FW",
        "CC",
        "BCC",
        "TO",
        "FROM",
        "DATE",
        "TIME",
        "SUBJECT",
        "RTO",
        "BANK",
        "TOTAL",
        "AMOUNT",
        "SCORE",
        "RESULT",
        "PASS",
        "FAIL",
        "STATUS",
        "TYPE",
        "NAME",
        "ERROR",
        "ERR",
        "INFO",
        "DEBUG",
        "TRACE",
        "STEP",
        "PART",
        "BOOK",
        "ACT",
        "SCENE",
        "CHAPTER",
        "SECTION",
        "TABLE",
        "FIGURE",
        "FIG",
        "APPENDIX",
        "INDEX",
        "SUMMARY",
        "ABSTRACT",
        "EXAMPLE",
        "EX",
        "QUOTE",
        "ANSWER",
        "QUESTION",
        "AUTHOR",
        "TITLE",
        "SOURCE",
        "PAGE",
        "FILE",
        "LINE",
        "KEY",
        "VALUE",
        "CODE",
        "TEST",
        "BUG",
        "FIX",
        "ISSUE",
        "VERSION",
        "LICENSE",
        "COPYRIGHT",
        "UPDATE",
        "CHANGELOG",
        "CAUTION",
        "DANGER",
        "NOTICE",
        "HINT",
        "MEMO",
        "REF",
        "CLASS",
        "FEE",
        "TAX",
        "SUBTOTAL",
        "BALANCE",
        "ADDRESS",
        "PHONE",
        "EMAIL",
        "FAX",
        "WEB",
        "APP",
        "API",
        "CLI",
        "GUI",
        "CPU",
        "GPU",
        "RAM",
        "USB",
        "SSD",
        "HDD",
        "OS",
        "USA",
        "UK",
        "EU",
        "UN",
        "NASA",
        "FBI",
        "CIA",
        "WHO",
        "FAQ",
        "TLDR",
        "PS",
        "PPS",
        "NB",
        "EG",
        "IE",
        "ETC",
        "VS",
    }
)
_MALE_TITLES = frozenset(
    {
        "mr",
        "lord",
        "sir",
        "king",
        "prince",
        "duke",
        "master",
        "father",
        "brother",
        "uncle",
        "monsieur",
    }
)
_FEMALE_TITLES = frozenset(
    {
        "mrs",
        "ms",
        "miss",
        "lady",
        "queen",
        "princess",
        "duchess",
        "madam",
        "madame",
        "mother",
        "sister",
        "aunt",
    }
)
_VERB_EMOTION_MAP: dict[str, str] = {
    "whispered": "suspenseful",
    "murmured": "suspenseful",
    "shouted": "angry",
    "yelled": "angry",
    "snapped": "angry",
    "snarled": "angry",
    "growled": "angry",
    "laughed": "happy",
    "chuckled": "happy",
    "sighed": "sad",
    "cried": "sad",
    "sobbed": "sad",
    "wept": "sad",
    "muttered": "sad",
    "warned": "dramatic",
    "gasped": "dramatic",
    "exclaimed": "dramatic",
    "noted": "calm",
    "explained": "calm",
    "observed": "calm",
    "remarked": "calm",
    "mused": "calm",
    "hissed": "suspenseful",
    "breathed": "suspenseful",
    "bellowed": "angry",
    "roared": "angry",
    "barked": "angry",
    "demanded": "angry",
    "insisted": "dramatic",
    "declared": "dramatic",
    "announced": "dramatic",
    "begged": "sad",
    "pleaded": "sad",
    "confessed": "sad",
    "stammered": "suspenseful",
}
_PRONOUN_F_RE = re.compile(r"\b(?:she|her|hers|herself)\b", re.IGNORECASE)
_PRONOUN_M_RE = re.compile(r"\b(?:he|his|him|himself)\b", re.IGNORECASE)
_PARAGRAPH_RE = re.compile(r"\S[\s\S]*?(?=\n\s*\n|\Z)")
_WS_COLLAPSE_RE = re.compile(r"\s+")

_NON_NAME_WORDS = frozenset(
    {
        "I",
        "He",
        "She",
        "They",
        "We",
        "You",
        "It",
        "The",
        "A",
        "An",
        "And",
        "But",
        "Or",
        "Nor",
        "For",
        "So",
        "Yet",
        "Yes",
        "No",
        "Well",
        "Now",
        "Then",
        "Here",
        "There",
        "When",
        "Where",
        "Why",
        "How",
        "What",
        "Who",
        "This",
        "That",
        "These",
        "Those",
        "Someone",
        "Everyone",
        "Nobody",
        "Chapter",
        "Part",
        "Book",
        "Sir",
        "Madam",
        "Doctor",
        "Captain",
        "Note",
        "Warning",
        "Tip",
        "Example",
        "Quote",
        "Author",
        "Narrator",
        "Prologue",
        "Epilogue",
        "Title",
        "Answer",
        "Question",
        "Summary",
        "Scene",
        "Act",
    }
)


@dataclass(frozen=True)
class CastMember:
    """Detected speaking character and assigned voice with expressive defaults."""

    character_name: str
    gender: str  # 'Male', 'Female', 'Unknown'
    voice: str
    line_count: int
    accent: str = "auto"
    emotion: str = "neutral"
    pitch: float = 0.0


@dataclass(frozen=True)
class CastAnalysis:
    """Result of scanning a book for fiction/non-fiction and character cast."""

    book_type: str  # 'fiction' | 'non_fiction'
    suggested_narrator: str
    quote_count: int
    cast: list[CastMember]


def _assets_names_csv() -> Path:
    return default_assets_dir() / "names_gender.csv"


@lru_cache(maxsize=1)
def load_name_genders() -> dict[str, str]:
    """Load bundled public-domain first-name gender mapping."""
    path = _assets_names_csv()
    mapping: dict[str, str] = {}
    if not path.is_file():
        return mapping
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            name = str(row.get("name") or "").strip().lower()
            code = str(row.get("gender") or "").strip().upper()
            if name and code in ("F", "M"):
                mapping[name] = "Female" if code == "F" else "Male"
    return mapping


def _extract_script_turns(
    para_text: str,
) -> list[tuple[str, int, int, int, int]]:
    """Return (speaker_display, cue_start, cue_end, speech_start, speech_end) for ALL-CAPS cues."""
    matches = [
        m
        for m in _SCRIPT_CUE_RE.finditer(para_text)
        if m.group("name") not in _NON_SCRIPT_LABELS
        and m.group("name").title() not in _NON_NAME_WORDS
    ]
    if not matches:
        return []
    turns: list[tuple[str, int, int, int, int]] = []
    for idx, m in enumerate(matches):
        display_name = m.group("name").title()
        cue_start = m.start()
        cue_end = m.end()
        raw_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(para_text)
        speech_slice = para_text[cue_end:raw_end]
        speech_end = raw_end

        # Trim trailing third-person stage-direction sentences back to narration.
        sent_parts = [sm for sm in _SENTENCE_SPLIT_RE.finditer(speech_slice)]
        if sent_parts:
            boundaries = [0] + [sm.end() for sm in sent_parts]
            for s_idx in range(1, len(boundaries)):
                sent_start = boundaries[s_idx]
                sent_txt = speech_slice[sent_start:].strip()
                if _STAGE_DIRECTION_RE.match(sent_txt):
                    speech_end = cue_end + sent_start
                    break

        while speech_end > cue_end and para_text[speech_end - 1].isspace():
            speech_end -= 1
        if speech_end > cue_end:
            turns.append((display_name, cue_start, cue_end, cue_end, speech_end))
    return turns


def detect_book_type(chapter_texts: list[str]) -> tuple[str, int]:
    """Classify book as 'fiction' or 'non_fiction' from quoted or script dialogue density."""
    total_words = 0
    quote_count = 0
    quote_chars = 0
    script_turns = 0
    script_chars = 0
    total_chars = 0

    for text in chapter_texts:
        total_chars += len(text)
        total_words += len(text.split())
        for m in _QUOTE_SPAN_RE.finditer(text):
            quote_count += 1
            quote_chars += len(m.group(0))
        for pm in _PARAGRAPH_RE.finditer(text):
            for _spk, _cs, _ce, ss, se in _extract_script_turns(pm.group(0)):
                script_turns += 1
                script_chars += se - ss

    if total_words <= 0 or total_chars <= 0:
        return ("non_fiction", 0)

    total_turns = quote_count + (script_turns if script_turns >= 2 else 0)
    total_dialogue_chars = quote_chars + (script_chars if script_turns >= 2 else 0)
    turns_per_1k = (total_turns / total_words) * 1000.0
    dialogue_ratio = total_dialogue_chars / total_chars
    is_fiction = (
        (total_turns >= 4 and turns_per_1k >= 3.5)
        or (total_turns >= 3 and dialogue_ratio >= 0.05)
        or (script_turns >= 4 and dialogue_ratio >= 0.08)
    )
    return ("fiction" if is_fiction else "non_fiction", total_turns)


def suggest_narrator(book_type: str, engine: str = "zonos3") -> str:
    """Suggest a warm narrator for fiction or steady narrator for non-fiction."""
    del engine
    return "zonos_savannah" if book_type == "fiction" else "zonos_wyatt"


_VOICE_PITCH_DEFAULTS: dict[str, float] = {
    "zonos_thaddeus": -0.4,
    "zonos_wyatt": -0.2,
    "zonos_rupert": -0.2,
    "zonos_cillian": -0.2,
    "zonos_jett": 0.0,
    "zonos_savannah": 0.1,
    "zonos_imogen": 0.1,
    "zonos_willow": 0.2,
    "zonos_morgana": -0.1,
    "zonos_sakura": 0.4,
}

_STYLE_TO_EMOTION: dict[str, str] = {
    "warm": "warm",
    "calm": "calm",
    "soft": "calm",
    "steady": "calm",
    "dramatic": "dramatic",
    "energetic": "happy",
    "bright": "happy",
    "expressive": "warm",
}


def voice_gender(voice_id: str) -> str:
    """Return 'Female', 'Male', or 'Unknown' for a curated voice ID."""
    from app.core.zonos3_engine import ZONOS3_VOICE_BY_ID

    vid = str(voice_id or "").strip()
    z = ZONOS3_VOICE_BY_ID.get(vid)
    if z is not None:
        return "Female" if z.gender == "female" else "Male"
    if vid in ZONOS3_FEMALE_POOL:
        return "Female"
    if vid in ZONOS3_MALE_POOL:
        return "Male"
    return "Unknown"


def default_voice_for_gender(
    gender: str,
    narrator_voice: str = "",
    engine: str | None = None,
    name: str = "",
) -> str:
    """Pick a voice matching gender, avoiding narrator_voice when possible."""
    if not name:
        if gender == "Female" and "zonos_savannah" != narrator_voice:
            return "zonos_savannah"
        if gender == "Male" and "zonos_wyatt" != narrator_voice:
            return "zonos_wyatt"
    return deterministic_voice_for_character(
        name or gender, gender, narrator_voice, engine=engine
    )


def default_style_for_voice(
    voice_id: str,
    gender: str = "Unknown",
    emotion_hint: str | None = None,
) -> tuple[str, str, float]:
    """Return sensible default (accent, emotion, pitch) for a character voice."""
    from app.core.zonos3_engine import ACCENT_BY_ID, EMOTION_BY_ID, ZONOS3_VOICE_BY_ID

    vid = str(voice_id or "").strip()
    accent = "auto"
    style = ""
    z = ZONOS3_VOICE_BY_ID.get(vid)
    if z is not None:
        if z.accent in ACCENT_BY_ID:
            accent = z.accent
        style = z.style

    if emotion_hint and emotion_hint in EMOTION_BY_ID:
        emotion = emotion_hint
    else:
        mapped = _STYLE_TO_EMOTION.get(style, "neutral")
        emotion = mapped if mapped in EMOTION_BY_ID else "neutral"

    if vid in _VOICE_PITCH_DEFAULTS:
        pitch = _VOICE_PITCH_DEFAULTS[vid]
    elif gender == "Male":
        pitch = -0.2
    elif gender == "Female":
        pitch = 0.1
    else:
        pitch = 0.0
    return (accent, emotion, pitch)


def deterministic_voice_for_character(
    name: str, gender: str, narrator_voice: str, engine: str | None = None
) -> str:
    """Assign a consistent pool voice per character name, avoiding narrator when possible."""
    del engine
    if gender == "Female":
        pool = [v for v in ZONOS3_FEMALE_POOL if v != narrator_voice] or list(
            ZONOS3_FEMALE_POOL
        )
    elif gender == "Male":
        pool = [v for v in ZONOS3_MALE_POOL if v != narrator_voice] or list(
            ZONOS3_MALE_POOL
        )
    else:
        pool = [v for v in ZONOS3_ALL_POOL if v != narrator_voice] or list(ZONOS3_ALL_POOL)

    digest = hashlib.sha256(name.strip().lower().encode("utf-8")).hexdigest()
    idx = int(digest, 16) % len(pool)
    return pool[idx]


def _extract_speaker_details(
    para_text: str, q_start: int, q_end: int
) -> tuple[str | None, int, int, str | None]:
    """Look after and before a quote for speaker name, gender votes, and speech verb."""
    after = para_text[q_end : min(len(para_text), q_end + 90)]
    before = para_text[max(0, q_start - 90) : q_start]

    speaker: str | None = None
    verb: str | None = None
    title_f = 0
    title_m = 0

    # Explicit script/dialogue label immediately before the quote (e.g. `Paul: "Hello."`)
    cm = _COLON_SPEAKER_RE.search(before.rstrip())
    if cm:
        cand = cm.group("name")
        if cand not in _NON_NAME_WORDS:
            speaker = cand
            title_word = (cm.group("title") or "").lower()
            if title_word in _FEMALE_TITLES:
                title_f += 3
            elif title_word in _MALE_TITLES:
                title_m += 3

    if speaker is None:
        for chunk in (after, before):
            for pat in (_NAME_BEFORE_VERB_RE, _VERB_BEFORE_NAME_RE):
                m = pat.search(chunk)
                if m:
                    cand = m.group("name")
                    if cand not in _NON_NAME_WORDS:
                        speaker = cand
                        verb = m.group("verb").lower()
                        prefix = chunk[max(0, m.start("name") - 20) : m.start("name")]
                        tm = _TITLE_BEFORE_NAME_RE.search(prefix)
                        if tm:
                            title_word = tm.group("title").lower()
                            if title_word in _FEMALE_TITLES:
                                title_f += 3
                            elif title_word in _MALE_TITLES:
                                title_m += 3
                        break
            if speaker:
                break

    context = f"{before} {after}"
    f_votes = len(_PRONOUN_F_RE.findall(context)) + title_f
    m_votes = len(_PRONOUN_M_RE.findall(context)) + title_m
    return (speaker, f_votes, m_votes, verb)


def analyze_book_cast(
    chapter_texts: list[str],
    narrator_voice: str | None = None,
    engine: str = "zonos3",
    language: str = DEFAULT_LANGUAGE,
) -> CastAnalysis:
    """Analyze chapters for book type, suggested narrator, and speaking character cast."""
    del engine
    resolved_lang = normalize_language(language)
    lang_opt = get_language_option(resolved_lang)
    book_type, quote_count = detect_book_type(chapter_texts)
    chosen_engine = "zonos3"
    chosen_narrator = narrator_voice or suggest_narrator(book_type, engine=chosen_engine)
    if not lang_opt.supports_english_accents:
        return CastAnalysis(
            book_type=book_type,
            suggested_narrator=chosen_narrator,
            quote_count=quote_count,
            cast=[],
        )
    names_map = load_name_genders()

    line_counts: Counter[str] = Counter()
    pronoun_votes: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # [female, male]
    emotion_votes: dict[str, Counter[str]] = defaultdict(Counter)

    script_line_counts: Counter[str] = Counter()
    total_script_turns = 0

    for text in chapter_texts:
        for para_match in _PARAGRAPH_RE.finditer(text):
            para = para_match.group(0)
            q_matches = list(_QUOTE_SPAN_RE.finditer(para))
            for qm in q_matches:
                speaker, f_v, m_v, verb = _extract_speaker_details(
                    para, qm.start(), qm.end()
                )
                if speaker:
                    line_counts[speaker] += 1
                    pronoun_votes[speaker][0] += f_v
                    pronoun_votes[speaker][1] += m_v
                    if verb and verb in _VERB_EMOTION_MAP:
                        emotion_votes[speaker][_VERB_EMOTION_MAP[verb]] += 1
            if not q_matches:
                for spk, _cs, _ce, _ss, _se in _extract_script_turns(para):
                    script_line_counts[spk] += 1
                    total_script_turns += 1

    # Require at least 2 ALL-CAPS script turns across the book to avoid single-heading false positives.
    if total_script_turns >= 2:
        line_counts.update(script_line_counts)

    cast: list[CastMember] = []
    for name, count in line_counts.most_common(20):
        f_v, m_v = pronoun_votes[name]
        csv_gender = names_map.get(name.lower())
        if csv_gender:
            # Allow overwhelming pronoun/title evidence (>= 3 opposite votes, 0 matching) to override
            if csv_gender == "Female" and m_v >= 3 and f_v == 0:
                gender = "Male"
            elif csv_gender == "Male" and f_v >= 3 and m_v == 0:
                gender = "Female"
            else:
                gender = csv_gender
        elif f_v > m_v:
            gender = "Female"
        elif m_v > f_v:
            gender = "Male"
        else:
            gender = "Unknown"

        if gender == "Unknown":
            voice = chosen_narrator
        else:
            voice = deterministic_voice_for_character(
                name, gender, chosen_narrator, engine=chosen_engine
            )
            if voice_gender(voice) != gender:
                voice = default_voice_for_gender(
                    gender, chosen_narrator, engine=chosen_engine, name=name
                )

        emo_counter = emotion_votes.get(name)
        emotion_hint = emo_counter.most_common(1)[0][0] if emo_counter else None
        accent, emotion, pitch = default_style_for_voice(
            voice, gender=gender, emotion_hint=emotion_hint
        )

        cast.append(
            CastMember(
                character_name=name,
                gender=gender,
                voice=voice,
                line_count=count,
                accent=accent,
                emotion=emotion,
                pitch=pitch,
            )
        )

    return CastAnalysis(
        book_type=book_type,
        suggested_narrator=chosen_narrator,
        quote_count=quote_count,
        cast=cast,
    )


def merge_cast_with_saved(
    detected: Iterable[CastMember],
    saved: Iterable[object],
    *,
    engine: str = "zonos3",
) -> list[CastMember]:
    """Merge freshly detected cast members with saved CastMember or DB dict overrides."""
    saved_map: dict[str, dict[str, object]] = {}
    for entry in saved:
        if isinstance(entry, CastMember):
            saved_map[entry.character_name.lower()] = {
                "gender": entry.gender,
                "voice": entry.voice,
                "accent": entry.accent,
                "emotion": entry.emotion,
                "pitch": entry.pitch,
            }
        elif isinstance(entry, dict) and entry.get("character_name"):
            saved_map[str(entry["character_name"]).lower()] = dict(entry)

    merged: list[CastMember] = []
    for m in detected:
        prev = saved_map.get(m.character_name.lower())
        if prev is None:
            merged.append(m)
            continue
        prev_voice = str(prev.get("voice") or m.voice)
        same_eng = (
            prev_voice.startswith("zonos_")
            if engine == "zonos3"
            else not prev_voice.startswith("zonos_")
        )
        raw_pitch = prev.get("pitch")
        merged.append(
            CastMember(
                character_name=m.character_name,
                gender=str(prev.get("gender") or m.gender),
                voice=prev_voice if same_eng else m.voice,
                line_count=m.line_count,
                accent=str(prev.get("accent") or m.accent),
                emotion=str(prev.get("emotion") or m.emotion),
                pitch=float(raw_pitch) if raw_pitch is not None else m.pitch,
            )
        )
    return merged


def extract_character_preview_lines(
    chapter_texts: Iterable[str],
    character_names: Iterable[str],
    max_chars: int = 220,
) -> dict[str, str]:
    """Pick a representative spoken quote per character from chapter texts."""
    wanted = {
        str(name).strip().lower(): str(name)
        for name in character_names
        if str(name).strip()
    }
    if not wanted:
        return {}

    samples: dict[str, str] = {}
    for text in chapter_texts:
        if not text:
            continue
        for para_match in _PARAGRAPH_RE.finditer(text):
            para = para_match.group(0)
            for qm in _QUOTE_SPAN_RE.finditer(para):
                speaker, _fv, _mv, _verb = _extract_speaker_details(
                    para, qm.start(), qm.end()
                )
                if not speaker:
                    continue
                key = speaker.lower()
                canonical = wanted.get(key)
                if canonical is None:
                    continue
                quote = re.sub(r"\s+", " ", qm.group(1)).strip()
                if not any(ch.isalnum() for ch in quote):
                    continue
                if len(quote) > max_chars:
                    cut = quote.rfind(" ", 0, max_chars)
                    quote = quote[: cut if cut > 40 else max_chars].strip()
                prev = samples.get(canonical, "")
                if not prev or (len(prev) < 12 and len(quote) >= 12):
                    samples[canonical] = quote
                    if len(samples) == len(wanted) and all(
                        len(v) >= 12 for v in samples.values()
                    ):
                        return samples
    # Fallback to unquoted ALL-CAPS script turns for characters without quoted spans.
    if len(samples) < len(wanted) or any(len(v) < 12 for v in samples.values()):
        for text in chapter_texts:
            if not text:
                continue
            for para_match in _PARAGRAPH_RE.finditer(text):
                para = para_match.group(0)
                if _QUOTE_SPAN_RE.search(para):
                    continue
                for spk, _cs, _ce, ss, se in _extract_script_turns(para):
                    canonical = wanted.get(spk.lower())
                    if canonical is None:
                        continue
                    spoken = re.sub(r"\s+", " ", para[ss:se]).strip()
                    if not any(ch.isalnum() for ch in spoken):
                        continue
                    if len(spoken) > max_chars:
                        cut = spoken.rfind(" ", 0, max_chars)
                        spoken = spoken[: cut if cut > 40 else max_chars].strip()
                    prev = samples.get(canonical, "")
                    if not prev or (len(prev) < 12 and len(spoken) >= 12):
                        samples[canonical] = spoken
                        if len(samples) == len(wanted) and all(
                            len(v) >= 12 for v in samples.values()
                        ):
                            return samples
    return samples


def character_seed(voice: str, speaker_key: str | None = None) -> int:
    """Return a deterministic positive 31-bit seed locked to a voice and speaker."""
    tag = f"{str(voice or '').strip().lower()}:{str(speaker_key or 'narrator').strip().lower()}"
    digest = hashlib.sha256(tag.encode("utf-8")).hexdigest()
    return (int(digest[:8], 16) & 0x7FFFFFFE) or 42


def segment_chapter_with_cast(
    chapter_text: str,
    narrator_voice: str,
    cast_map: dict[str, str] | None = None,
    smart_voice: bool = False,
    language: str = DEFAULT_LANGUAGE,
) -> list[tuple[TextSegment, str, str | None]]:
    """Segment chapter text and assign consistent per-segment voice and speaker key."""
    resolved_lang = normalize_language(language)
    lang_opt = get_language_option(resolved_lang)
    if not smart_voice or not cast_map or not lang_opt.supports_english_accents:
        return [
            (seg, narrator_voice, None)
            for seg in segment_chapter_text(chapter_text, language=resolved_lang)
        ]

    if not chapter_text or not chapter_text.strip():
        return []

    lowered_cast = {k.lower(): v for k, v in cast_map.items()}
    cast_genders = {k: voice_gender(v) for k, v in lowered_cast.items()}
    eff_max = effective_max_chars_for_language(resolved_lang, MAX_SEGMENT_CHARS)
    raw_items: list[tuple[int, int, str, str, str | None]] = []

    last_female_speaker: str | None = None
    last_male_speaker: str | None = None

    for para_idx, para_match in enumerate(_PARAGRAPH_RE.finditer(chapter_text)):
        p_start = para_match.start()
        p_end = para_match.end()
        para_str = chapter_text[p_start:p_end]
        if not _has_speakable_chars(para_str):
            continue

        is_heading = _looks_like_heading(para_str.strip(), para_idx == 0)
        para_speaker: str | None = None

        pieces: list[tuple[int, int, str, str | None]] = []
        cursor = 0
        for qm in _QUOTE_SPAN_RE.finditer(para_str):
            if qm.start() > cursor:
                nar_piece = para_str[cursor : qm.start()].strip()
                if _has_speakable_chars(nar_piece):
                    n_s = p_start + para_str.find(nar_piece, cursor)
                    pieces.append((n_s, n_s + len(nar_piece), narrator_voice, None))

            speaker, f_v, m_v, _verb = _extract_speaker_details(
                para_str, qm.start(), qm.end()
            )
            explicit_unlisted = bool(speaker and speaker.lower() not in lowered_cast)
            spk_key = (
                speaker.lower() if speaker and speaker.lower() in lowered_cast else None
            )
            if spk_key is not None:
                para_speaker = spk_key
                g = cast_genders.get(spk_key, "Unknown")
                if g == "Female":
                    last_female_speaker = spk_key
                elif g == "Male":
                    last_male_speaker = spk_key
            elif not explicit_unlisted:
                # Resolve split quotes in the same paragraph or pronoun-attributed dialogue
                if f_v > m_v and last_female_speaker in lowered_cast:
                    spk_key = last_female_speaker
                    para_speaker = spk_key
                elif m_v > f_v and last_male_speaker in lowered_cast:
                    spk_key = last_male_speaker
                    para_speaker = spk_key
                elif para_speaker in lowered_cast:
                    spk_key = para_speaker

            q_voice = (
                lowered_cast.get(spk_key, narrator_voice) if spk_key else narrator_voice
            )
            pieces.append(
                (
                    p_start + qm.start(),
                    p_start + qm.end(),
                    q_voice,
                    spk_key,
                )
            )
            cursor = qm.end()

        if cursor == 0:
            # No quoted spans in this paragraph: check unquoted ALL-CAPS script cues.
            script_turns = _extract_script_turns(para_str)
            matched_turns = [t for t in script_turns if t[0].lower() in lowered_cast]
            if matched_turns:
                sc_cursor = 0
                for spk, cs, ce, ss, se in matched_turns:
                    if cs > sc_cursor:
                        lead = para_str[sc_cursor:cs].strip()
                        if _has_speakable_chars(lead):
                            l_s = p_start + para_str.find(lead, sc_cursor)
                            pieces.append((l_s, l_s + len(lead), narrator_voice, None))
                    cue_txt = para_str[cs:ce].strip()
                    if _has_speakable_chars(cue_txt):
                        pieces.append((p_start + cs, p_start + ce, narrator_voice, None))
                    spk_key = spk.lower()
                    para_speaker = spk_key
                    q_voice = lowered_cast.get(spk_key, narrator_voice)
                    pieces.append((p_start + ss, p_start + se, q_voice, spk_key))
                    sc_cursor = se
                if sc_cursor < len(para_str):
                    tail = para_str[sc_cursor:].strip()
                    if _has_speakable_chars(tail):
                        t_s = p_start + para_str.find(tail, sc_cursor)
                        pieces.append((t_s, t_s + len(tail), narrator_voice, None))
                cursor = len(para_str)

        if cursor < len(para_str):
            tail = para_str[cursor:].strip()
            if _has_speakable_chars(tail):
                t_s = p_start + para_str.find(tail, cursor)
                pieces.append((t_s, t_s + len(tail), narrator_voice, None))

        if not pieces:
            pieces = [(p_start, p_end, narrator_voice, None)]

        # Merge contiguous adjacent pieces with the same voice and speaker
        merged_pieces: list[tuple[int, int, str, str | None]] = []
        for s_start, s_end, p_voice, p_spk in pieces:
            if (
                merged_pieces
                and merged_pieces[-1][2] == p_voice
                and merged_pieces[-1][3] == p_spk
                and not chapter_text[merged_pieces[-1][1] : s_start].strip()
                and (s_end - merged_pieces[-1][0]) <= eff_max
            ):
                prev_s, _prev_e, _, _ = merged_pieces[-1]
                merged_pieces[-1] = (prev_s, s_end, p_voice, p_spk)
            else:
                merged_pieces.append((s_start, s_end, p_voice, p_spk))

        expanded: list[tuple[int, int, str, str | None]] = []
        for s_start, s_end, p_voice, p_spk in merged_pieces:
            for sub_s, sub_e in _split_long_span(chapter_text, s_start, s_end, eff_max):
                expanded.append((sub_s, sub_e, p_voice, p_spk))

        end_break = "heading" if is_heading else "paragraph"
        for i, (s_start, s_end, p_voice, p_spk) in enumerate(expanded):
            if i == len(expanded) - 1:
                brk = end_break
            else:
                cur_txt = chapter_text[s_start:s_end].rstrip()
                next_s, next_e, next_v, _ = expanded[i + 1]
                next_len = next_e - next_s
                mid_sentence = cur_txt.endswith((",", ',"', "\u201d", ";", ":")) or (
                    p_voice != next_v and (next_len < 45 or (s_end - s_start) < 45)
                )
                brk = "clause" if mid_sentence else "sentence"
            raw_items.append((s_start, s_end, brk, p_voice, p_spk))

    result: list[tuple[TextSegment, str, str | None]] = []
    for s_start, s_end, brk, p_voice, p_spk in raw_items:
        clean = _WS_COLLAPSE_RE.sub(" ", chapter_text[s_start:s_end]).strip()
        if not clean or not _has_speakable_chars(clean):
            continue
        seg = TextSegment(
            idx=len(result),
            text=clean,
            char_start=s_start,
            char_end=s_end,
            break_after=brk,
        )
        result.append((seg, p_voice, p_spk))
    return result


def segment_chapter_with_voices(
    chapter_text: str,
    narrator_voice: str,
    cast_map: dict[str, str] | None = None,
    smart_voice: bool = False,
    language: str = DEFAULT_LANGUAGE,
) -> list[tuple[TextSegment, str]]:
    """Segment chapter text and assign per-segment voices."""
    return [
        (seg, voice)
        for seg, voice, _spk in segment_chapter_with_cast(
            chapter_text,
            narrator_voice,
            cast_map=cast_map,
            smart_voice=smart_voice,
            language=language,
        )
    ]
