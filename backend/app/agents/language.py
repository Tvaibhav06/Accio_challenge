from __future__ import annotations

import re
from typing import Literal

LanguageCode = Literal["en", "hinglish", "hi", "ta"]

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_WORD_RE = re.compile(r"[a-zA-Z]+")

# Roman Hinglish vocabulary (kept distinct from English; short ambiguous tokens inherit prev_lang)
_HINGLISH_MARKERS = {
    "aaj",
    "aao",
    "aa",
    "ab",
    "abhi",
    "accha",
    "acha",
    "aur",
    "baar",
    "band",
    "batao",
    "bekaar",
    "bekar",
    "bhaiya",
    "bhej",
    "bhejna",
    "bhejo",
    "bhi",
    "chahiye",
    "chhoot",
    "choot",
    "de",
    "dijiye",
    "dimaag",
    "dimag",
    "do",
    "dopahar",
    "dopehar",
    "ek",
    "galat",
    "ghar",
    "haan",
    "haanji",
    "hai",
    "hain",
    "hoga",
    "hogi",
    "hoon",
    "hun",
    "jao",
    "jeeta",
    "kal",
    "kar",
    "kardo",
    "karna",
    "karo",
    "karta",
    "karwa",
    "kaun",
    "ke",
    "khao",
    "ki",
    "kiya",
    "ko",
    "kya",
    "kyun",
    "le",
    "lo",
    "loonga",
    "lunga",
    "main",
    "maine",
    "mat",
    "mein",
    "mera",
    "meri",
    "nahi",
    "nhi",
    "paas",
    "pagal",
    "paisa",
    "paise",
    "parso",
    "parson",
    "pata",
    "pe",
    "pehle",
    "phir",
    "raha",
    "sahi",
    "sakta",
    "shaam",
    "sham",
    "subah",
    "subeh",
    "tera",
    "tha",
    "theek",
    "thi",
    "thik",
    "toh",
    "tum",
    "wapas",
}

_AMBIGUOUS_INHERIT_RE = re.compile(
    r"^(?:stop|ok|okay|k|thx|thanks|\d{4,7}|yes|no|haan|haanji)[\s!.,?]*$",
    re.IGNORECASE,
)


def normalize_preferred_language(pref: str | None) -> LanguageCode:
    if pref in ("hi", "ta", "hinglish", "en"):
        return pref  # type: ignore[return-value]
    return "en"


def detect_language_and_script(
    text: str,
    *,
    previous_language: LanguageCode = "en",
) -> LanguageCode:
    """
    Detect language and script per turn:
    - Devanagari -> 'hi'
    - Tamil script -> 'ta'
    - Short ambiguous tokens ('ok', 'stop', numeric pincode, 'yes') inherit previous_language
    - Latin text containing Roman Hindi markers -> 'hinglish'
    - Otherwise Latin -> 'en'
    """
    cleaned = text.strip()
    if not cleaned:
        return previous_language

    if _TAMIL_RE.search(cleaned):
        return "ta"
    if _DEVANAGARI_RE.search(cleaned):
        return "hi"

    if _AMBIGUOUS_INHERIT_RE.fullmatch(cleaned):
        return previous_language

    words = {w.lower() for w in _WORD_RE.findall(cleaned)}
    if words & _HINGLISH_MARKERS:
        # Short single-word ambiguous Hinglish/English fallback handled cleanly:
        # Explicit Hinglish markers like 'haan', 'sahi', 'kal', 'parso', 'hai', etc. switch cleanly.
        return "hinglish"

    if words:
        return "en"
    return previous_language
