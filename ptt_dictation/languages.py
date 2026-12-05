"""Languages Whisper can transcribe, for the Settings picker (item 30)."""

from __future__ import annotations

from typing import Optional

# Whisper's language codes and English names. The common ones come first in the picker.
NAMES = {
    "en": "English", "es": "Spanish", "pt": "Portuguese", "fr": "French", "de": "German",
    "it": "Italian", "nl": "Dutch", "pl": "Polish", "ru": "Russian", "uk": "Ukrainian",
    "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "hi": "Hindi", "ar": "Arabic",
    "he": "Hebrew", "tr": "Turkish", "vi": "Vietnamese", "id": "Indonesian", "th": "Thai",
    "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish", "el": "Greek",
    "cs": "Czech", "ro": "Romanian", "hu": "Hungarian", "tl": "Tagalog", "ms": "Malay",
    "af": "Afrikaans", "am": "Amharic", "as": "Assamese", "az": "Azerbaijani", "ba": "Bashkir",
    "be": "Belarusian", "bg": "Bulgarian", "bn": "Bengali", "bo": "Tibetan", "br": "Breton",
    "bs": "Bosnian", "ca": "Catalan", "cy": "Welsh", "et": "Estonian", "eu": "Basque",
    "fa": "Persian", "fo": "Faroese", "gl": "Galician", "gu": "Gujarati", "ha": "Hausa",
    "haw": "Hawaiian", "hr": "Croatian", "ht": "Haitian Creole", "hy": "Armenian", "is": "Icelandic",
    "jw": "Javanese", "ka": "Georgian", "kk": "Kazakh", "km": "Khmer", "kn": "Kannada",
    "la": "Latin", "lb": "Luxembourgish", "ln": "Lingala", "lo": "Lao", "lt": "Lithuanian",
    "lv": "Latvian", "mg": "Malagasy", "mi": "Maori", "mk": "Macedonian", "ml": "Malayalam",
    "mn": "Mongolian", "mr": "Marathi", "mt": "Maltese", "my": "Myanmar", "ne": "Nepali",
    "nn": "Nynorsk", "oc": "Occitan", "pa": "Punjabi", "ps": "Pashto", "sa": "Sanskrit",
    "sd": "Sindhi", "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian", "sn": "Shona",
    "so": "Somali", "sq": "Albanian", "sr": "Serbian", "su": "Sundanese", "sw": "Swahili",
    "ta": "Tamil", "te": "Telugu", "tg": "Tajik", "tk": "Turkmen", "tt": "Tatar", "ur": "Urdu",
    "uz": "Uzbek", "yi": "Yiddish", "yo": "Yoruba", "yue": "Cantonese",
}
AUTO = "Detect automatically"
_BY_NAME = {v.lower(): k for k, v in NAMES.items()}


def label(code: Optional[str]) -> str:
    return AUTO if not code else NAMES.get(code, code)


def code(text: str) -> Optional[str]:
    """'Spanish', 'es' or 'ES' -> 'es'. Detect / blank -> None. Unknown -> ValueError."""
    t = text.strip().lower()
    if not t or t == AUTO.lower() or t in ("auto", "detect"):
        return None
    if t in NAMES:
        return t
    if t in _BY_NAME:
        return _BY_NAME[t]
    raise ValueError(f"unknown language: {text.strip()}")


def codes(text: str) -> list[str]:
    """'English, Spanish' -> ['en', 'es'] (order kept, duplicates dropped)."""
    out: list[str] = []
    for part in text.replace(";", ",").split(","):
        if part.strip():
            c = code(part)
            if c and c not in out:
                out.append(c)
    return out


def model_for(model: str, language: Optional[str]) -> str:
    """English-only models ('small.en') can't do other languages or detection: use the
    multilingual one of the same size instead."""
    if model.endswith(".en") and language != "en":
        return model[:-3]
    return model
