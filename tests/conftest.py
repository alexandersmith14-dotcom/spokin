from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
import pytest

from ptt_dictation.config import Config
from ptt_dictation.controller import Controller
from ptt_dictation.formatter import Formatter
from ptt_dictation.ports import InsertResult, MicUnavailable, TranscriptionError
from ptt_dictation.scheduler import FakeScheduler
from ptt_dictation.state import State


class FakeVault:
    """Stands in for Windows Credential Manager in every test."""

    available = True

    def __init__(self):
        self.value = ""

    def get(self):
        return self.value or None

    def set(self, value):
        self.value = value
        return True


@pytest.fixture(autouse=True)
def _fake_vault(monkeypatch):
    from ptt_dictation import credstore

    vault = FakeVault()
    monkeypatch.setattr(credstore, "store", vault)
    return vault


class FakeRecorder:
    """Delivers one chunk per advance via feed(); stop() flushes a final chunk."""

    def __init__(self) -> None:
        self.available = True
        self.fail_start = False
        self.running = False
        self.session: Optional[str] = None
        self.sink = None
        self.index = 0
        self.emit_on_stop = True
        self.level = 0.0
        self.amplitude = 0.1  # value of every sample fed
        self.mic_change = None  # returned once by pop_mic_change

    def pop_mic_change(self):
        name, self.mic_change = self.mic_change, None
        return name

    def check_available(self) -> None:
        if not self.available:
            raise MicUnavailable("no device")

    def start(self, session_id, sink) -> None:
        if self.fail_start:
            raise MicUnavailable("in use")
        self.running, self.session, self.sink, self.index = True, session_id, sink, 0

    def feed(self, n: int = 1) -> None:
        for _ in range(n):
            self.sink(self.session, self.index, np.full(1600, self.amplitude, dtype=np.float32))
            self.index += 1

    def stop(self) -> None:
        if self.running and self.emit_on_stop:
            self.feed(1)
        self.running = False


class FakeTranscriber:
    def __init__(self, text: str = "hello world") -> None:
        self.text = text
        self.fail = False
        self.calls = 0

    def transcribe(self, audio, sample_rate):
        self.calls += 1
        if self.fail:
            raise TranscriptionError("engine down")
        return self.text


class FakeInserter:
    def __init__(self) -> None:
        self.ready = True
        self.ok = True
        self.inserted: list[tuple[str, bool]] = []
        self.keys: list[tuple[tuple[str, ...], int]] = []
        self.keys_ok = True

    def is_ready(self) -> bool:
        return self.ready

    def insert(self, text: str, press_enter: bool = False, restore_ms=None) -> InsertResult:
        self.inserted.append((text, press_enter))
        self.restore_ms = restore_ms
        return InsertResult("p1", self.ok, "paste")

    def press_keys(self, keys, times=1) -> bool:
        self.keys.append((tuple(keys), times))
        return self.keys_ok


@dataclass
class FakeForeground:
    app: Optional[str] = "notepad.exe"
    before: Optional[str] = None
    raise_on_app: bool = False

    def app_name(self):
        if self.raise_on_app:
            raise RuntimeError("lookup failed")
        return self.app

    def text_before_cursor(self):
        return self.before


class FakeIndicator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool, Optional[str]]] = []

    def show(self, state, locked=False, message=None):
        self.calls.append((state, locked, message))


class SyncExecutor:
    def submit(self, fn: Callable[[], None]) -> None:
        fn()


class ManualExecutor:
    def __init__(self) -> None:
        self.jobs: list[Callable[[], None]] = []

    def submit(self, fn) -> None:
        self.jobs.append(fn)

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for j in jobs:
            j()


class FakeSound:
    def __init__(self) -> None:
        self.count = 0

    def success(self) -> None:
        self.count += 1


@dataclass
class Rig:
    c: Controller
    clock: FakeScheduler
    rec: FakeRecorder
    stt: FakeTranscriber
    ins: FakeInserter
    fg: FakeForeground
    ind: FakeIndicator
    sound: FakeSound
    executor: object

    def states(self) -> list[State]:
        return [s for _, s in self.c.history]

    def hold(self, ms: float) -> None:
        """Press, record for ms (one chunk per 100 ms), release."""
        self.c.key_down()
        steps = int(ms // 100)
        for _ in range(steps):
            self.clock.advance(100)
            if self.rec.running:
                self.rec.feed()
        self.clock.advance(ms - steps * 100)
        self.c.key_up()


def make_rig(cfg: Optional[Config] = None, executor=None, **fg) -> Rig:
    cfg = cfg or Config(error_display_ms=1500)
    clock = FakeScheduler()
    rec, stt, ins = FakeRecorder(), FakeTranscriber(), FakeInserter()
    foreground, ind, sound = FakeForeground(**fg), FakeIndicator(), FakeSound()
    executor = executor or SyncExecutor()
    fmt = Formatter(cfg.snippets, cfg.dictionary, cfg.messaging_apps)
    c = Controller(cfg, clock, rec, stt, fmt, ins, foreground, ind, executor, sound)
    return Rig(c, clock, rec, stt, ins, foreground, ind, sound, executor)


@pytest.fixture
def rig() -> Rig:
    return make_rig()
