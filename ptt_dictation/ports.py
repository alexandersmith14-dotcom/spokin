"""Interfaces the controller depends on. Real and fake implementations both satisfy these."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Protocol

import numpy as np


class MicUnavailable(RuntimeError):
    pass


class TranscriptionError(RuntimeError):
    pass


ChunkSink = Callable[[str, int, np.ndarray], None]  # (session_id, index, samples float32 mono)


class Recorder(Protocol):
    def check_available(self) -> None:
        """Raise MicUnavailable if no usable input device / permission."""

    def start(self, session_id: str, sink: ChunkSink) -> None:
        """Open the mic and begin delivering chunks to sink. Raise MicUnavailable on failure."""

    def stop(self) -> None:
        """Stop capture. All chunks recorded so far must be delivered before this returns."""

    @property
    def level(self) -> float:
        """Current input level 0..1 for the indicator."""


class Transcriber(Protocol):
    def transcribe(self, audio: np.ndarray, sample_rate: int) -> str:
        """Return final text. Raise TranscriptionError on failure."""


@dataclass
class Transcript:
    text: str
    covered_s: Optional[float] = None  # end time of the last recognised speech, if known
    language: Optional[str] = None  # language code the engine heard ("en", "es"), if known


class DetailedTranscriber(Transcriber, Protocol):
    """Optional extension: also report how much of the audio the text covers (R27)."""

    def transcribe_detailed(self, audio: np.ndarray, sample_rate: int) -> Transcript: ...


@dataclass
class InsertResult:
    paste_id: str
    ok: bool
    method: str  # "paste" or "type"
    detail: str = ""


class Inserter(Protocol):
    def is_ready(self) -> bool: ...

    def insert(self, text: str, press_enter: bool = False,
               restore_ms: Optional[int] = None) -> InsertResult: ...

    def press_keys(self, keys: tuple[str, ...], times: int = 1) -> bool:
        """Press a key combination (names from keys.py). False if it failed."""


class Foreground(Protocol):
    def app_name(self) -> Optional[str]:
        """Executable name of the foreground app, lowercase, e.g. 'notepad.exe'."""

    def text_before_cursor(self) -> Optional[str]:
        """Text immediately before the caret in the focused field, or None if unknown."""


class Indicator(Protocol):
    def show(self, state: str, locked: bool = False, message: Optional[str] = None) -> None: ...


class Executor(Protocol):
    def submit(self, fn: Callable[[], None]) -> None: ...


class Sound(Protocol):
    def success(self) -> None: ...
