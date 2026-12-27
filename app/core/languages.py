"""Canonical ZONOS3-Mini 43-language (44-code) registry grouped by country."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

DEFAULT_LANGUAGE = "en_us"


@dataclass(frozen=True)
class LanguageOption:
    """Metadata for a single ZONOS3-Mini supported language/locale."""

    code: str
    label: str
    country: str
    flores_code: str
    pysbd_code: str | None = None
    is_unspaced: bool = False
    is_rtl: bool = False
    is_caseless: bool = False
    supports_english_accents: bool = False
    sample_text: str = ""


ZONOS3_LANGUAGES: tuple[LanguageOption, ...] = (
    # Brazil
    LanguageOption(
        "pt_br",
        "Portuguese",
        "Brazil",
        flores_code="por_Latn",
        pysbd_code=None,
        sample_text="Olá, este livro será lido em voz alta.",
    ),
    # Bulgaria
    LanguageOption(
        "bg",
        "Bulgarian",
        "Bulgaria",
        flores_code="bul_Cyrl",
        pysbd_code="bg",
        sample_text="Здравейте, тази книга ще бъде прочетена на глас.",
    ),
    # China
    LanguageOption(
        "cmn",
        "Mandarin",
        "China",
        flores_code="zho_Hans",
        pysbd_code="zh",
        is_unspaced=True,
        is_caseless=True,
        sample_text="你好，这本书将为您朗读。",
    ),
    # Czechia
    LanguageOption(
        "cs",
        "Czech",
        "Czechia",
        flores_code="ces_Latn",
        pysbd_code=None,
        sample_text="Dobrý den, tato kniha bude přečtena nahlas.",
    ),
    # Denmark
    LanguageOption(
        "da",
        "Danish",
        "Denmark",
        flores_code="dan_Latn",
        pysbd_code="da",
        sample_text="Hej, denne bog vil blive læst højt.",
    ),
    # Finland
    LanguageOption(
        "fi",
        "Finnish",
        "Finland",
        flores_code="fin_Latn",
        pysbd_code=None,
        sample_text="Hei, tämä kirja luetaan ääneen.",
    ),
    # France
    LanguageOption(
        "fr_fr",
        "French",
        "France",
        flores_code="fra_Latn",
        pysbd_code="fr",
        sample_text="Bonjour, ce livre sera lu à haute voix.",
    ),
    # Georgia
    LanguageOption(
        "ka",
        "Georgian",
        "Georgia",
        flores_code="kat_Geor",
        pysbd_code=None,
        is_caseless=True,
        sample_text="გამარჯობა, ეს წიგნი ხმამაღლა წაიკითხება.",
    ),
    # Germany
    LanguageOption(
        "de",
        "German",
        "Germany",
        flores_code="deu_Latn",
        pysbd_code="de",
        sample_text="Hallo, dieses Buch wird laut vorgelesen.",
    ),
    # Greece
    LanguageOption(
        "el",
        "Greek",
        "Greece",
        flores_code="ell_Grek",
        pysbd_code="el",
        sample_text="Γεια σας, αυτό το βιβλίο θα διαβαστεί δυνατά.",
    ),
    # Hungary
    LanguageOption(
        "hu",
        "Hungarian",
        "Hungary",
        flores_code="hun_Latn",
        pysbd_code=None,
        sample_text="Üdvözöljük, ez a könyv hangosan lesz felolvasva.",
    ),
    # India (10 languages)
    LanguageOption(
        "bn",
        "Bengali",
        "India",
        flores_code="ben_Beng",
        pysbd_code=None,
        is_caseless=True,
        sample_text="নমস্কার, এই বইটি পড়ে শোনানো হবে।",
    ),
    LanguageOption(
        "gu",
        "Gujarati",
        "India",
        flores_code="guj_Gujr",
        pysbd_code=None,
        is_caseless=True,
        sample_text="નમસ્તે, આ પુસ્તક મોટેથી વાંચવામાં આવશે.",
    ),
    LanguageOption(
        "hi",
        "Hindi",
        "India",
        flores_code="hin_Deva",
        pysbd_code="hi",
        is_caseless=True,
        sample_text="नमस्ते, यह पुस्तक अब पढ़कर सुनाई जाएगी।",
    ),
    LanguageOption(
        "kn",
        "Kannada",
        "India",
        flores_code="kan_Knda",
        pysbd_code=None,
        is_caseless=True,
        sample_text="ನಮಸ್ಕಾರ, ಈ ಪುಸ್ತಕವನ್ನು ಗಟ್ಟಿಯಾಗಿ ಓದಲಾಗುತ್ತದೆ.",
    ),
    LanguageOption(
        "ml",
        "Malayalam",
        "India",
        flores_code="mal_Mlym",
        pysbd_code=None,
        is_caseless=True,
        sample_text="നമസ്കാരം, ഈ പുസ്തകം ഉറക്കെ വായിക്കുന്നതാണ്.",
    ),
    LanguageOption(
        "mr",
        "Marathi",
        "India",
        flores_code="mar_Deva",
        pysbd_code="mr",
        is_caseless=True,
        sample_text="नमस्कार, हे पुस्तक आता वाचून दाखवले जाईल.",
    ),
    LanguageOption(
        "or",
        "Odia",
        "India",
        flores_code="ory_Orya",
        pysbd_code=None,
        is_caseless=True,
        sample_text="ନମସ୍କାର, ଏହି ବହିଟି ପଢ଼ି ଶୁଣାଯିବ।",
    ),
    LanguageOption(
        "pa",
        "Punjabi",
        "India",
        flores_code="pan_Guru",
        pysbd_code=None,
        is_caseless=True,
        sample_text="ਸਤ ਸ੍ਰੀ ਅਕਾਲ, ਇਹ ਕਿਤਾਬ ਉੱਚੀ ਆਵਾਜ਼ ਵਿੱਚ ਪੜ੍ਹੀ ਜਾਵੇਗੀ।",
    ),
    LanguageOption(
        "ta",
        "Tamil",
        "India",
        flores_code="tam_Taml",
        pysbd_code=None,
        is_caseless=True,
        sample_text="வணக்கம், இந்த புத்தகம் இப்போது வாசிக்கப்படும்.",
    ),
    LanguageOption(
        "te",
        "Telugu",
        "India",
        flores_code="tel_Telu",
        pysbd_code=None,
        is_caseless=True,
        sample_text="నమస్కారం, ఈ పుస్తకం బిగ్గరగా చదవబడుతుంది.",
    ),
    # Indonesia
    LanguageOption(
        "id",
        "Indonesian",
        "Indonesia",
        flores_code="ind_Latn",
        pysbd_code=None,
        sample_text="Halo, buku ini akan dibacakan dengan suara lantang.",
    ),
    # Israel
    LanguageOption(
        "he",
        "Hebrew",
        "Israel",
        flores_code="heb_Hebr",
        pysbd_code=None,
        is_rtl=True,
        is_caseless=True,
        sample_text="שלום, ספר זה ייקרא בקול רם.",
    ),
    # Italy
    LanguageOption(
        "it",
        "Italian",
        "Italy",
        flores_code="ita_Latn",
        pysbd_code="it",
        sample_text="Ciao, questo libro sarà letto ad alta voce.",
    ),
    # Japan
    LanguageOption(
        "ja",
        "Japanese",
        "Japan",
        flores_code="jpn_Jpan",
        pysbd_code="ja",
        is_unspaced=True,
        is_caseless=True,
        sample_text="こんにちは、この本を音読します。",
    ),
    # Malaysia
    LanguageOption(
        "ms",
        "Malay",
        "Malaysia",
        flores_code="zsm_Latn",
        pysbd_code=None,
        sample_text="Halo, buku ini akan dibaca dengan kuat.",
    ),
    # Netherlands
    LanguageOption(
        "nl",
        "Dutch",
        "Netherlands",
        flores_code="nld_Latn",
        pysbd_code="nl",
        sample_text="Hallo, dit boek wordt hardop voorgelezen.",
    ),
    # Norway
    LanguageOption(
        "no",
        "Norwegian",
        "Norway",
        flores_code="nob_Latn",
        pysbd_code=None,
        sample_text="Hei, denne boken vil bli lest høyt.",
    ),
    # Pakistan
    LanguageOption(
        "ur",
        "Urdu",
        "Pakistan",
        flores_code="urd_Arab",
        pysbd_code="ur",
        is_rtl=True,
        is_caseless=True,
        sample_text="سلام، یہ کتاب بلند آواز میں پڑھی جائے گی۔",
    ),
    # Philippines
    LanguageOption(
        "tl",
        "Tagalog",
        "Philippines",
        flores_code="tgl_Latn",
        pysbd_code=None,
        sample_text="Kumusta, babasahin nang malakas ang librong ito.",
    ),
    # Poland
    LanguageOption(
        "pl",
        "Polish",
        "Poland",
        flores_code="pol_Latn",
        pysbd_code="pl",
        sample_text="Cześć, ta książka zostanie przeczytana na głos.",
    ),
    # Romania
    LanguageOption(
        "ro",
        "Romanian",
        "Romania",
        flores_code="ron_Latn",
        pysbd_code=None,
        sample_text="Bună ziua, această carte va fi citită cu voce tare.",
    ),
    # Russia
    LanguageOption(
        "ru",
        "Russian",
        "Russia",
        flores_code="rus_Cyrl",
        pysbd_code="ru",
        sample_text="Здравствуйте, эта книга будет прочитана вслух.",
    ),
    # Saudi Arabia
    LanguageOption(
        "ar",
        "Arabic",
        "Saudi Arabia",
        flores_code="arb_Arab",
        pysbd_code="ar",
        is_rtl=True,
        is_caseless=True,
        sample_text="مرحبًا، سيتم قراءة هذا الكتاب بصوت عالٍ.",
    ),
    # Slovakia
    LanguageOption(
        "sk",
        "Slovak",
        "Slovakia",
        flores_code="slk_Latn",
        pysbd_code="sk",
        sample_text="Ahoj, táto kniha bude prečítaná nahlas.",
    ),
    # South Korea
    LanguageOption(
        "ko",
        "Korean",
        "South Korea",
        flores_code="kor_Hang",
        pysbd_code=None,
        is_caseless=True,
        sample_text="안녕하세요, 이 책을 소리 내어 읽어 드립니다.",
    ),
    # Spain
    LanguageOption(
        "es",
        "Spanish",
        "Spain",
        flores_code="spa_Latn",
        pysbd_code="es",
        sample_text="Hola, este libro se leerá en voz alta.",
    ),
    # Sweden
    LanguageOption(
        "sv",
        "Swedish",
        "Sweden",
        flores_code="swe_Latn",
        pysbd_code=None,
        sample_text="Hej, den här boken kommer att läsas upp högt.",
    ),
    # Thailand
    LanguageOption(
        "th",
        "Thai",
        "Thailand",
        flores_code="tha_Thai",
        pysbd_code=None,
        is_unspaced=True,
        is_caseless=True,
        sample_text="สวัสดี หนังสือเล่มนี้จะถูกอ่านออกเสียง",
    ),
    # Turkey
    LanguageOption(
        "tr",
        "Turkish",
        "Turkey",
        flores_code="tur_Latn",
        pysbd_code=None,
        sample_text="Merhaba, bu kitap sesli olarak okunacaktır.",
    ),
    # Ukraine
    LanguageOption(
        "uk",
        "Ukrainian",
        "Ukraine",
        flores_code="ukr_Cyrl",
        pysbd_code=None,
        sample_text="Вітаю, цю книгу буде прочитано вголос.",
    ),
    # United Kingdom
    LanguageOption(
        "en_gb",
        "UK English",
        "United Kingdom",
        flores_code="eng_Latn",
        pysbd_code="en",
        supports_english_accents=True,
        sample_text="Audioworm reads your documents aloud offline in a natural voice.",
    ),
    # United States
    LanguageOption(
        "en_us",
        "US English",
        "United States",
        flores_code="eng_Latn",
        pysbd_code="en",
        supports_english_accents=True,
        sample_text="Audioworm reads your documents aloud offline in a natural voice.",
    ),
    # Vietnam
    LanguageOption(
        "vi",
        "Vietnamese",
        "Vietnam",
        flores_code="vie_Latn",
        pysbd_code=None,
        sample_text="Xin chào, cuốn sách này sẽ được đọc thành tiếng.",
    ),
)

LANGUAGE_BY_CODE: dict[str, LanguageOption] = {opt.code: opt for opt in ZONOS3_LANGUAGES}

_COUNTRIES_MAP: dict[str, list[LanguageOption]] = {}
for _opt in ZONOS3_LANGUAGES:
    _COUNTRIES_MAP.setdefault(_opt.country, []).append(_opt)

COUNTRIES: tuple[str, ...] = tuple(sorted(_COUNTRIES_MAP.keys()))
LANGUAGES_BY_COUNTRY: dict[str, tuple[LanguageOption, ...]] = {
    country: tuple(sorted(_COUNTRIES_MAP[country], key=lambda item: item.label))
    for country in COUNTRIES
}

_LANGUAGE_ALIASES: dict[str, str] = {
    "en": "en_us",
    "en-us": "en_us",
    "en-gb": "en_gb",
    "en_uk": "en_gb",
    "en-uk": "en_gb",
    "fr": "fr_fr",
    "fr-fr": "fr_fr",
    "pt": "pt_br",
    "pt-br": "pt_br",
    "zh": "cmn",
    "zh-cn": "cmn",
    "zh_cn": "cmn",
    "zh-hans": "cmn",
    "nb": "no",
    "fil": "tl",
}

_ISO639_3_ALIASES: dict[str, str] = {
    "ara": "ar",
    "arb": "ar",
    "ben": "bn",
    "bul": "bg",
    "ces": "cs",
    "cze": "cs",
    "dan": "da",
    "deu": "de",
    "ger": "de",
    "ell": "el",
    "gre": "el",
    "eng": "en_us",
    "fin": "fi",
    "fra": "fr_fr",
    "fre": "fr_fr",
    "geo": "ka",
    "kat": "ka",
    "guj": "gu",
    "heb": "he",
    "hin": "hi",
    "hun": "hu",
    "ind": "id",
    "ita": "it",
    "jpn": "ja",
    "kan": "kn",
    "kor": "ko",
    "mal": "ml",
    "mar": "mr",
    "may": "ms",
    "msa": "ms",
    "zsm": "ms",
    "dut": "nl",
    "nld": "nl",
    "nob": "no",
    "nor": "no",
    "ori": "or",
    "ory": "or",
    "pan": "pa",
    "pol": "pl",
    "por": "pt_br",
    "ron": "ro",
    "rum": "ro",
    "rus": "ru",
    "slk": "sk",
    "slo": "sk",
    "spa": "es",
    "swe": "sv",
    "tam": "ta",
    "tel": "te",
    "tgl": "tl",
    "tha": "th",
    "tur": "tr",
    "ukr": "uk",
    "urd": "ur",
    "vie": "vi",
    "chi": "cmn",
    "zho": "cmn",
}

_URDU_HINT_CHARS = frozenset("ٹڈڑںہھہیےپچژگک")
_UKRAINIAN_HINT_CHARS = frozenset("іїєґІЇЄҐ")


def language_from_bcp47(tag: str | None) -> str | None:
    """Resolve a BCP-47 / ISO-639 language tag (e.g. from EPUB dc:language) or return None."""
    raw = str(tag or "").strip().lower()
    if not raw:
        return None
    underscore = raw.replace("-", "_")
    if underscore in LANGUAGE_BY_CODE:
        return underscore
    aliased = _LANGUAGE_ALIASES.get(raw) or _LANGUAGE_ALIASES.get(underscore)
    if aliased and aliased in LANGUAGE_BY_CODE:
        return aliased
    if underscore in _ISO639_3_ALIASES:
        return _ISO639_3_ALIASES[underscore]

    parts = [p for p in underscore.split("_") if p]
    if not parts:
        return None
    # Try primary + region (e.g. en_au -> en, pt_pt -> pt_br, en_gb_x -> en_gb)
    if len(parts) >= 2:
        pair = f"{parts[0]}_{parts[1]}"
        if pair in LANGUAGE_BY_CODE:
            return pair
        if pair in _LANGUAGE_ALIASES:
            return _LANGUAGE_ALIASES[pair]
    primary = parts[0]
    if primary in LANGUAGE_BY_CODE:
        return primary
    if primary in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[primary]
    if primary in _ISO639_3_ALIASES:
        return _ISO639_3_ALIASES[primary]
    return None


def normalize_language(code: str | None) -> str:
    """Normalize a language tag or alias to a valid ZONOS3-Mini server code."""
    clean = str(code or DEFAULT_LANGUAGE).strip().lower().replace("-", "_")
    if clean in LANGUAGE_BY_CODE:
        return clean
    aliased = _LANGUAGE_ALIASES.get(clean) or _LANGUAGE_ALIASES.get(clean.replace("_", "-"))
    if aliased and aliased in LANGUAGE_BY_CODE:
        return aliased
    bcp = language_from_bcp47(clean.replace("_", "-"))
    if bcp and bcp in LANGUAGE_BY_CODE:
        return bcp
    return DEFAULT_LANGUAGE


def get_language_option(code: str | None) -> LanguageOption:
    """Return LanguageOption metadata for a language code (defaulting to en_us)."""
    return LANGUAGE_BY_CODE[normalize_language(code)]


def list_countries() -> tuple[str, ...]:
    """Return sorted tuple of all supported country names."""
    return COUNTRIES


def list_languages_for_country(country: str) -> tuple[LanguageOption, ...]:
    """Return supported ZONOS3-Mini languages for the given country."""
    return LANGUAGES_BY_COUNTRY.get(str(country or "").strip(), ())


def country_for_language(code: str | None) -> str:
    """Return the country name associated with a language code."""
    return get_language_option(code).country


def flores_code_for_language(code: str | None) -> str:
    """Return the FLORES-200 / NLLB-200 tag for a ZONOS3-Mini language code."""
    return get_language_option(code).flores_code


def _char_script_bucket(ch: str) -> str | None:
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
        return "latin"
    cp = ord(ch)
    if cp < 0x0370:
        return None
    if 0x0900 <= cp <= 0x097F:
        return "devanagari"
    if 0x0980 <= cp <= 0x09FF:
        return "bengali"
    if 0x0A00 <= cp <= 0x0A7F:
        return "gurmukhi"
    if 0x0A80 <= cp <= 0x0AFF:
        return "gujarati"
    if 0x0B00 <= cp <= 0x0B7F:
        return "odia"
    if 0x0B80 <= cp <= 0x0BFF:
        return "tamil"
    if 0x0C00 <= cp <= 0x0C7F:
        return "telugu"
    if 0x0C80 <= cp <= 0x0CFF:
        return "kannada"
    if 0x0D00 <= cp <= 0x0D7F:
        return "malayalam"
    if 0x0E00 <= cp <= 0x0E7F:
        return "thai"
    if 0x10A0 <= cp <= 0x10FF or 0x1C90 <= cp <= 0x1CBF:
        return "georgian"
    if 0x0370 <= cp <= 0x03FF or 0x1F00 <= cp <= 0x1FFF:
        return "greek"
    if 0x0590 <= cp <= 0x05FF:
        return "hebrew"
    if (
        0x0600 <= cp <= 0x06FF
        or 0x0750 <= cp <= 0x077F
        or 0xFB50 <= cp <= 0xFDFF
        or 0xFE70 <= cp <= 0xFEFF
    ):
        return "arabic"
    if 0x0400 <= cp <= 0x04FF or 0x0500 <= cp <= 0x052F:
        return "cyrillic"
    if 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF:
        return "kana"
    if 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F:
        return "hangul"
    if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
        return "cjk"
    return None


def detect_script_language(text: str, max_sample_chars: int = 8000) -> str | None:
    """Infer an unambiguous ZONOS3-Mini language code from non-Latin Unicode scripts.

    Returns None for Latin-script or insufficient text so user defaults remain intact.
    """
    if not text:
        return None

    sample = unicodedata.normalize("NFC", text[:max_sample_chars])
    counts: dict[str, int] = {}
    urdu_hits = 0
    ukr_hits = 0
    bul_hard_sign_hits = 0

    for ch in sample:
        bucket = _char_script_bucket(ch)
        if bucket is None:
            continue
        counts[bucket] = counts.get(bucket, 0) + 1
        if ch in _URDU_HINT_CHARS:
            urdu_hits += 1
        elif ch in _UKRAINIAN_HINT_CHARS:
            ukr_hits += 1
        elif ch in ("ъ", "Ъ"):
            bul_hard_sign_hits += 1

    total = sum(counts.values())
    if total < 12:
        return None

    # Japanese uses Kana alongside CJK Kanji.
    kana_cnt = counts.get("kana", 0)
    cjk_cnt = counts.get("cjk", 0)
    if kana_cnt >= 6 and (kana_cnt + cjk_cnt) / total >= 0.4:
        return "ja"

    top_bucket, top_cnt = max(counts.items(), key=lambda kv: kv[1])
    if top_bucket == "latin" or (top_cnt / total) < 0.45:
        return None

    simple_map = {
        "devanagari": "hi",
        "bengali": "bn",
        "gurmukhi": "pa",
        "gujarati": "gu",
        "odia": "or",
        "tamil": "ta",
        "telugu": "te",
        "kannada": "kn",
        "malayalam": "ml",
        "thai": "th",
        "georgian": "ka",
        "greek": "el",
        "hebrew": "he",
        "hangul": "ko",
        "cjk": "cmn",
    }
    if top_bucket in simple_map:
        return simple_map[top_bucket]

    if top_bucket == "arabic":
        return "ur" if urdu_hits >= max(3, int(top_cnt * 0.04)) else "ar"

    if top_bucket == "cyrillic":
        if ukr_hits >= max(2, int(top_cnt * 0.02)):
            return "uk"
        if bul_hard_sign_hits >= max(3, int(top_cnt * 0.03)):
            return "bg"
        return "ru"

    return None


_SCRIPT_LABELS: dict[str, str] = {
    "Latn": "Latin script",
    "Cyrl": "Cyrillic script",
    "Hans": "Chinese script",
    "Geor": "Georgian script",
    "Grek": "Greek script",
    "Beng": "Bengali script",
    "Gujr": "Gujarati script",
    "Deva": "Devanagari script",
    "Knda": "Kannada script",
    "Mlym": "Malayalam script",
    "Orya": "Odia script",
    "Guru": "Gurmukhi script",
    "Taml": "Tamil script",
    "Telu": "Telugu script",
    "Hebr": "Hebrew script",
    "Jpan": "Japanese script",
    "Arab": "Arabic script",
    "Hang": "Hangul script",
    "Thai": "Thai script",
}

_LATIN_STOPWORDS: dict[str, frozenset[str]] = {
    "en_us": frozenset(
        {
            "the",
            "and",
            "that",
            "have",
            "for",
            "with",
            "you",
            "this",
            "from",
            "they",
            "which",
            "would",
            "there",
            "their",
            "been",
            "were",
            "when",
        }
    ),
    "fr_fr": frozenset(
        {
            "les",
            "des",
            "une",
            "dans",
            "pour",
            "est",
            "que",
            "qui",
            "pas",
            "avec",
            "nous",
            "vous",
            "sont",
            "cette",
            "mais",
            "comme",
            "tout",
        }
    ),
    "es": frozenset(
        {
            "los",
            "las",
            "una",
            "con",
            "por",
            "para",
            "como",
            "pero",
            "más",
            "esta",
            "este",
            "sobre",
            "entre",
            "también",
            "cuando",
            "donde",
        }
    ),
    "de": frozenset(
        {
            "der",
            "die",
            "das",
            "und",
            "ein",
            "eine",
            "nicht",
            "mit",
            "sich",
            "auf",
            "für",
            "ist",
            "sind",
            "auch",
            "noch",
            "wird",
            "aber",
        }
    ),
    "pt_br": frozenset(
        {
            "não",
            "uma",
            "para",
            "com",
            "por",
            "como",
            "mais",
            "mas",
            "dos",
            "das",
            "isso",
            "esta",
            "muito",
            "sobre",
            "também",
            "quando",
        }
    ),
    "it": frozenset(
        {
            "che",
            "non",
            "una",
            "per",
            "con",
            "sono",
            "della",
            "nella",
            "come",
            "anche",
            "questo",
            "questa",
            "stato",
            "molto",
            "tutto",
        }
    ),
    "nl": frozenset(
        {
            "het",
            "een",
            "van",
            "dat",
            "voor",
            "zijn",
            "met",
            "niet",
            "ook",
            "maar",
            "aan",
            "deze",
            "wordt",
            "naar",
            "hebben",
            "door",
        }
    ),
    "pl": frozenset(
        {
            "nie",
            "jest",
            "się",
            "że",
            "jak",
            "dla",
            "przez",
            "jako",
            "tylko",
            "bardzo",
            "może",
            "już",
            "albo",
            "który",
            "wszystko",
        }
    ),
    "tr": frozenset(
        {
            "bir",
            "ve",
            "bu",
            "için",
            "ile",
            "olarak",
            "daha",
            "çok",
            "ama",
            "kadar",
            "olan",
            "gibi",
            "var",
            "sonra",
            "değil",
        }
    ),
    "vi": frozenset(
        {
            "của",
            "và",
            "là",
            "trong",
            "cho",
            "với",
            "những",
            "được",
            "một",
            "không",
            "này",
            "khi",
            "như",
            "người",
            "cũng",
        }
    ),
    "id": frozenset(
        {
            "yang",
            "dan",
            "dari",
            "untuk",
            "dengan",
            "pada",
            "adalah",
            "tidak",
            "ini",
            "itu",
            "dalam",
            "juga",
            "atau",
            "mereka",
            "akan",
        }
    ),
    "sv": frozenset(
        {
            "och",
            "att",
            "det",
            "som",
            "för",
            "med",
            "till",
            "inte",
            "har",
            "den",
            "ett",
            "från",
            "eller",
            "var",
            "men",
        }
    ),
    "da": frozenset(
        {
            "og",
            "at",
            "det",
            "som",
            "til",
            "med",
            "for",
            "ikke",
            "har",
            "den",
            "fra",
            "eller",
            "var",
            "men",
            "efter",
        }
    ),
    "no": frozenset(
        {
            "og",
            "det",
            "som",
            "til",
            "med",
            "for",
            "ikke",
            "har",
            "den",
            "fra",
            "eller",
            "var",
            "men",
            "også",
            "ble",
        }
    ),
    "fi": frozenset(
        {
            "ja",
            "on",
            "että",
            "oli",
            "mutta",
            "kun",
            "niin",
            "vain",
            "kuin",
            "jos",
            "vielä",
            "hän",
            "myös",
            "tämä",
        }
    ),
    "cs": frozenset(
        {
            "že",
            "jako",
            "ale",
            "jsou",
            "pro",
            "který",
            "také",
            "před",
            "bylo",
            "nebo",
            "jsme",
            "ještě",
            "velmi",
            "pouze",
        }
    ),
    "sk": frozenset(
        {
            "že",
            "ako",
            "ale",
            "sú",
            "pre",
            "ktorý",
            "tiež",
            "bolo",
            "alebo",
            "sme",
            "ešte",
            "veľmi",
            "iba",
            "však",
        }
    ),
    "hu": frozenset(
        {
            "hogy",
            "egy",
            "nem",
            "van",
            "volt",
            "vagy",
            "már",
            "csak",
            "még",
            "mint",
            "ezt",
            "azt",
            "mert",
            "nagyon",
        }
    ),
    "ro": frozenset(
        {
            "care",
            "pentru",
            "este",
            "sunt",
            "sau",
            "dar",
            "mai",
            "fost",
            "într",
            "doar",
            "când",
            "acest",
            "foarte",
            "după",
        }
    ),
    "tl": frozenset(
        {
            "ang",
            "mga",
            "sa",
            "ng",
            "na",
            "at",
            "ay",
            "para",
            "hindi",
            "ito",
            "isang",
            "kung",
            "niya",
            "naman",
            "sila",
        }
    ),
}

_LATIN_CHAR_HINTS: tuple[tuple[str, str], ...] = (
    ("ß", "de"),
    ("äöü", "de"),
    ("ăđơư", "vi"),
    ("ğış", "tr"),
    ("ąęćłńśźż", "pl"),
    ("őű", "hu"),
    ("șț", "ro"),
    ("řěů", "cs"),
    ("ľĺŕ", "sk"),
    ("ñ¿¡", "es"),
    ("ãõ", "pt_br"),
    ("æø", "da"),
    ("å", "sv"),
)


def script_label_for_language(code: str | None) -> str:
    """Return human-readable script name for a ZONOS3-Mini language code."""
    flores = get_language_option(code).flores_code
    suffix = flores.split("_", 1)[1] if "_" in flores else ""
    return _SCRIPT_LABELS.get(suffix, "Latin script")


def format_language_with_script(code: str | None) -> str:
    """Return a clean read-only label like 'United States · US English (Latin script)'."""
    opt = get_language_option(code)
    return f"{opt.country} · {opt.label} ({script_label_for_language(opt.code)})"


def _build_stopword_index() -> dict[str, tuple[str, ...]]:
    idx: dict[str, list[str]] = {}
    for code, sw in _LATIN_STOPWORDS.items():
        for word in sw:
            idx.setdefault(word, []).append(code)
    return {w: tuple(codes) for w, codes in idx.items()}


_LATIN_STOPWORD_INDEX: dict[str, tuple[str, ...]] = _build_stopword_index()
_LATIN_WORD_RE = re.compile(r"[a-z\u00c0-\u024f\u1e00-\u1eff]{2,}")


def _detect_latin_language(text: str, max_sample_chars: int = 8000) -> str:
    """Best-effort offline recognition of Latin-script languages using words & diacritics."""
    raw_sample = unicodedata.normalize("NFC", (text or "")[:max_sample_chars])
    tr_upper_i_hits = raw_sample.count("\u0130")  # Turkish dotted capital İ before .lower()
    sample = raw_sample.lower()
    if not sample.strip():
        return DEFAULT_LANGUAGE

    words = _LATIN_WORD_RE.findall(sample)
    scores: dict[str, float] = {}
    for w in words:
        langs = _LATIN_STOPWORD_INDEX.get(w)
        if langs is not None:
            for code in langs:
                scores[code] = scores.get(code, 0.0) + 1.0

    for chars, code in _LATIN_CHAR_HINTS:
        char_hits = sum(sample.count(ch) for ch in chars)
        if code == "tr":
            char_hits += tr_upper_i_hits
        if char_hits >= 2:
            bonus = 2.0 if chars in ("äöü", "å") else 4.0
            scores[code] = scores.get(code, 0.0) + min(12.0, char_hits * bonus)

    if not scores:
        return DEFAULT_LANGUAGE
    best_code, best_score = max(scores.items(), key=lambda kv: kv[1])
    min_threshold = max(3.0, min(8.0, len(words) * 0.03))
    # Require clear signal before deviating from US English default on ambiguous short snippets
    if best_code != DEFAULT_LANGUAGE and best_score < max(
        min_threshold, scores.get(DEFAULT_LANGUAGE, 0.0) + 1.5
    ):
        return DEFAULT_LANGUAGE
    return best_code


def detect_book_language(
    text: str, metadata_language: str | None = None
) -> tuple[str, str]:
    """Recognize book (language_code, script_label) from metadata, script, and text."""
    script_code = detect_script_language(text)
    meta_code = language_from_bcp47(metadata_language)
    if meta_code is not None:
        # Override blatantly mislabeled Latin metadata when actual body text is non-Latin script
        if (
            script_code is not None
            and script_label_for_language(meta_code) == "Latin script"
        ):
            return script_code, script_label_for_language(script_code)
        return meta_code, script_label_for_language(meta_code)
    if script_code is not None:
        return script_code, script_label_for_language(script_code)
    latin_code = _detect_latin_language(text)
    return latin_code, script_label_for_language(latin_code)
