"""Local speech-to-text with faster-whisper, plus a fallback engine (spec 4.4, adapted for local)."""

from __future__ import annotations

import logging
import threading
from typing import Optional

import numpy as np

from .ports import Transcriber, TranscriptionError, Transcript

log = logging.getLogger(__name__)


def voice_ms(audio: np.ndarray, sample_rate: int = 16000) -> int:
    """Milliseconds of voice in `audio` according to Silero VAD (bundled with faster-whisper).
    Background hum, fans and breathing don't count, unlike a loudness threshold."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    if len(audio) < sample_rate // 10:
        return 0
    if sample_rate != 16000:
        raise ValueError("voice_ms needs 16 kHz audio")
    spans = get_speech_timestamps(np.asarray(audio, dtype=np.float32), VadOptions())
    return int(sum(s["end"] - s["start"] for s in spans) * 1000 / sample_rate)


class WhisperTranscriber:
    def __init__(self, model: str, device: str = "auto", language: Optional[str] = "en",
                 vocabulary: Optional[list[str]] = None, cpu_threads: int = 0,
                 detect_among: Optional[list[str]] = None):
        self.model_name = model
        # Names and terms Whisper should expect, so it spells them right the first time.
        self.hotwords = ", ".join(w.strip() for w in (vocabulary or []) if w.strip()) or None
        self.device = device
        self.cpu_threads = cpu_threads  # 0 = library default (all cores)
        self.language = language  # None = detect on each dictation
        # With detection on: only choose among these (["en", "es"]); empty = any language.
        # Short clips are often misdetected as a random language; limiting the choice fixes that.
        self.detect_among = [c for c in (detect_among or []) if c]
        self._model = None
        self._lock = threading.Lock()

    def load(self) -> None:
        """Load the model now (call at startup so the first dictation is not slow)."""
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                compute = "int8" if self.device in ("cpu", "auto") else "float16"
                log.info("loading whisper model %s on %s (%s)", self.model_name, self.device, compute)
                self._model = WhisperModel(self.model_name, device=self.device, compute_type=compute,
                                           cpu_threads=self.cpu_threads)

    def unload(self) -> None:
        """Free the model's memory (it loads again on next use)."""
        with self._lock:
            if self._model is not None:
                log.info("unloading whisper model %s", self.model_name)
                self._model = None

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return self.transcribe_detailed(audio, sample_rate).text

    def transcribe_detailed(self, audio: np.ndarray, sample_rate: int) -> Transcript:
        if sample_rate != 16000:
            raise TranscriptionError(f"expected 16 kHz audio, got {sample_rate}")
        try:
            self.load()
            segments, info = self._model.transcribe(
                audio, language=self._pick_language(audio), vad_filter=True, beam_size=5,
                condition_on_previous_text=False, hotwords=self.hotwords,
            )
            segs = list(segments)
            text = " ".join(s.text.strip() for s in segs).strip()
            covered = max((s.end for s in segs), default=0.0)
            return Transcript(text, covered, getattr(info, "language", None) or self.language)
        except TranscriptionError:
            raise
        except Exception as e:
            raise TranscriptionError(f"{self.model_name}: {e}") from e


    def _pick_language(self, audio: np.ndarray) -> Optional[str]:
        """The language to transcribe in: the fixed one, or the likeliest of detect_among."""
        if self.language or len(self.detect_among) == 0:
            return self.language
        if len(self.detect_among) == 1:
            return self.detect_among[0]
        try:
            _lang, _p, probs = self._model.detect_language(audio, vad_filter=True)
        except Exception as e:
            log.debug("language detection failed (%s); using %s", e, self.detect_among[0])
            return self.detect_among[0]
        scores = dict(probs)
        return max(self.detect_among, key=lambda c: scores.get(c, 0.0))

    def transcribe_preview(self, audio: np.ndarray, sample_rate: int) -> str:
        """Quick, rougher pass for the live preview while you speak (greedy, one beam)."""
        if sample_rate != 16000:
            raise TranscriptionError(f"expected 16 kHz audio, got {sample_rate}")
        try:
            self.load()
            # Audio cut off mid-word can make Whisper repeat itself; by default it then retries
            # at higher temperatures, up to 6 decodes (a 2.5 s preview took 12.7 s). A preview
            # gets one greedy decode with a length cap instead.
            seconds = len(audio) / sample_rate
            segments, _info = self._model.transcribe(
                audio, language=self._pick_language(audio), vad_filter=True, beam_size=1,
                condition_on_previous_text=False, hotwords=self.hotwords, without_timestamps=True,
                temperature=0.0, max_new_tokens=min(440, int(seconds * 8) + 8), no_repeat_ngram_size=4,
            )
            return " ".join(s.text.strip() for s in segments).strip()
        except Exception as e:
            raise TranscriptionError(f"{self.model_name} preview: {e}") from e


class FallbackTranscriber:
    """Try the primary engine; if it fails, retry the same audio on the fallback (R24)."""

    def __init__(self, primary: Transcriber, fallback: Optional[Transcriber]):
        self.primary = primary
        self.fallback = fallback

    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        return self.transcribe_detailed(audio, sample_rate).text

    def transcribe_detailed(self, audio: np.ndarray, sample_rate: int) -> Transcript:
        try:
            return _detailed(self.primary, audio, sample_rate)
        except TranscriptionError as e:
            if self.fallback is None:
                raise
            log.warning("primary transcriber failed (%s); using fallback", e)
            try:
                return _detailed(self.fallback, audio, sample_rate)
            except TranscriptionError as e2:
                raise TranscriptionError(f"both engines failed: {e}; {e2}") from e2


def _detailed(engine: Transcriber, audio: np.ndarray, sample_rate: int) -> Transcript:
    """Call transcribe_detailed when the engine has it, else wrap plain transcribe()."""
    fn = getattr(engine, "transcribe_detailed", None)
    if fn is not None:
        return fn(audio, sample_rate)
    return Transcript(engine.transcribe(audio, sample_rate))
