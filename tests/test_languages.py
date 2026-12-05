"""Item 30: more languages and detection."""

from __future__ import annotations

import numpy as np
import pytest

from ptt_dictation import languages
from ptt_dictation.config import Config
from ptt_dictation.formatter import Formatter
from ptt_dictation.ports import Transcript
from ptt_dictation.settings_ui import language_changes
from ptt_dictation.transcriber import WhisperTranscriber

from .conftest import make_rig


def test_language_names_and_codes():
    assert languages.code("Spanish") == "es" and languages.code("ES") == "es"
    assert languages.code(languages.AUTO) is None and languages.code("") is None
    assert languages.codes("English, spanish; English") == ["en", "es"]
    with pytest.raises(ValueError):
        languages.code("Klingon")
    assert languages.label(None) == languages.AUTO and languages.label("pt") == "Portuguese"


def test_english_only_models_swapped_when_needed():
    assert languages.model_for("small.en", "en") == "small.en"
    assert languages.model_for("small.en", "es") == "small"
    assert languages.model_for("base.en", None) == "base"  # detection needs multilingual
    assert languages.model_for("small", "es") == "small"


def test_settings_values():
    assert language_changes("English", "Spanish") == {"language": "en", "detect_languages": []}
    assert language_changes(languages.AUTO, "English, Spanish") == {"language": None,
                                                                    "detect_languages": ["en", "es"]}
    with pytest.raises(ValueError):
        language_changes(languages.AUTO, "Elvish")


def test_config_normalizes():
    assert Config(language="Auto").language is None
    assert Config(language=" ES ").language == "es"
    assert Config(detect_languages=["EN", " es ", ""]).detect_languages == ["en", "es"]


def test_fillers_only_removed_in_english():
    f = Formatter({}, {}, [], remove_fillers=True)
    assert "um" not in f.format("so um yes", language="en").text.split()
    assert f.format("tenho um carro", language="pt").text == "tenho um carro"  # "um" = "a"
    assert "um" not in f.format("so um yes").text.split()  # unknown: treated as English


class FakeModel:
    def __init__(self, probs):
        self.probs, self.used = probs, None

    def detect_language(self, audio, vad_filter=False):
        best = max(self.probs, key=self.probs.get)
        return best, self.probs[best], list(self.probs.items())

    def transcribe(self, audio, language=None, **kw):
        self.used = language

        class Info:
            pass

        info = Info()
        info.language = language or "xx"
        return iter([]), info


def _engine(language, among, probs):
    w = WhisperTranscriber("small", language=language, detect_among=among)
    w._model = FakeModel(probs)
    return w


def test_detection_limited_to_chosen_languages():
    audio = np.zeros(16000, np.float32)
    # Whisper's top guess is Welsh on a short clip; you only speak English and Spanish
    w = _engine(None, ["en", "es"], {"cy": 0.6, "en": 0.3, "es": 0.1})
    t = w.transcribe_detailed(audio, 16000)
    assert w._model.used == "en" and t.language == "en"
    w = _engine(None, [], {"cy": 0.6, "en": 0.3})  # no list: Whisper decides
    w.transcribe_detailed(audio, 16000)
    assert w._model.used is None
    w = _engine("es", ["en"], {"en": 0.9})  # fixed language wins
    w.transcribe_detailed(audio, 16000)
    assert w._model.used == "es"


def test_controller_passes_heard_language_to_formatter():
    r = make_rig()
    seen = []
    real = r.c.formatter.format

    def spy(raw, **kw):
        seen.append(kw.get("language"))
        return real(raw, **kw)

    r.c.formatter.format = spy

    class Detailed:
        def transcribe_detailed(self, audio, sr):
            return Transcript("tenho um carro", None, "pt")

    r.c.transcriber = Detailed()
    r.hold(1000)
    assert seen == ["pt"]
    r.c.transcriber = r.stt  # engine that reports nothing: falls back to the setting
    r.hold(1000)
    assert seen[-1] == "en"
