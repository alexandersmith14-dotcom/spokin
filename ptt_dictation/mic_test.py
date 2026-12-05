"""Mic test for the Settings window: a live level meter, and a side-by-side compare that records
the same sentence from several mics at once and scores each transcript against it."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from . import mics

log = logging.getLogger(__name__)

# Read aloud for the compare test: names, numbers and short words that weak audio loses.
TEST_SENTENCE = ("Please send the quarterly compliance report to Sarah by Friday at three, "
                 "and copy the audit team on it.")

GOOD, QUIET, SILENT = "good", "quiet", "silent"


def verdict(peak_rms: float, quiet_rms: float = 0.01) -> str:
    """How loud the mic got while you spoke: SILENT (muted), QUIET, or GOOD."""
    if peak_rms < 1e-5:
        return SILENT
    if peak_rms < max(quiet_rms * 3, 0.02):  # test asks you to speak: expect clearly more than the floor
        return QUIET
    return GOOD


VERDICT_TEXT = {
    GOOD: "Good level.",
    QUIET: "Quiet: move closer, or raise the input volume in Windows sound settings.",
    SILENT: "No sound at all: the mic may be muted (check a mute switch or key).",
}


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def word_errors(reference: str, heard: str) -> tuple[int, int]:
    """(word edits needed to turn what was heard into the reference, words in the reference)."""
    ref, hyp = _words(reference), _words(heard)
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1], len(ref)


def word_accuracy(reference: str, heard: str) -> float:
    """1 - word error rate, floored at 0: share of the sentence that came through right."""
    edits, n = word_errors(reference, heard)
    return max(0.0, 1.0 - edits / n) if n else 0.0


@dataclass
class Track:
    choice: mics.Choice
    chunks: list = field(default_factory=list)
    level: float = 0.0      # live, 0..1 for the meter
    peak_rms: float = 0.0
    error: Optional[str] = None

    def audio(self) -> np.ndarray:
        return np.concatenate(self.chunks).astype(np.float32) if self.chunks else np.zeros(0, np.float32)


class Probe:
    """Records from one or more mics at the same time until stop()."""

    def __init__(self, choices: list[mics.Choice], sample_rate: int = 16000, chunk_ms: int = 100):
        self.tracks = [Track(c) for c in choices]
        self.sample_rate = sample_rate
        self.blocksize = int(sample_rate * chunk_ms / 1000)
        self._streams = []
        self._lock = threading.Lock()

    def start(self) -> None:
        import sounddevice as sd

        mics.refresh_if_stale()
        for t in self.tracks:
            def callback(indata, frames, time_info, status, t=t):
                mono = indata[:, 0].copy()
                rms = float(np.sqrt(np.mean(mono * mono))) if len(mono) else 0.0
                t.chunks.append(mono)
                t.level = min(1.0, rms * 8)
                t.peak_rms = max(t.peak_rms, rms)

            try:
                s = sd.InputStream(samplerate=self.sample_rate, channels=1, dtype="float32",
                                   blocksize=self.blocksize, callback=callback, **mics.stream_kwargs(t.choice))
                s.start()
                mics.retain()
                self._streams.append(s)
            except Exception as e:
                log.warning("mic test could not open %r: %s", t.choice.name, e)
                t.error = str(e)

    def stop(self) -> None:
        with self._lock:
            streams, self._streams = self._streams, []
        for s in streams:
            try:
                s.stop()
                s.close()
            except Exception:
                log.exception("closing mic test stream failed")
            finally:
                mics.release()
        for t in self.tracks:
            t.level = 0.0
