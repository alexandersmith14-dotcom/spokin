"""Tests for the gaps closed on 2026-12-05: R13 inserter wait, R27 tail retry, R30 caret reader."""

from __future__ import annotations

import logging
import sys
import time

import numpy as np
import pytest

from ptt_dictation.controller import _drop_overlap
from ptt_dictation.ports import Transcript
from ptt_dictation.state import State

from .conftest import make_rig

S = State


# --- R13: wait up to 3 s for the inserter --------------------------------------

def test_R13_inserter_becomes_ready_within_wait():
    r = make_rig()
    r.ins.ready = False
    r.c.key_down()
    assert r.c.state is S.INITIALIZING and r.rec.running is False
    r.clock.advance(1000)
    r.ins.ready = True
    r.clock.advance(100)
    assert r.c.state is S.LISTENING and r.rec.running is True
    r.clock.advance(1000); r.rec.feed(3); r.c.key_up()  # the session continues normally
    assert r.ins.inserted == [("hello world", False)]


def test_R13_inserter_never_ready_persistent_error():
    r = make_rig()
    r.ins.ready = False
    r.c.key_down()
    r.clock.advance(3100)
    assert r.c.state is S.ERROR
    assert r.rec.running is False
    r.clock.advance(60_000)  # persistent: does not drop back to idle on its own
    assert r.c.state is S.ERROR
    r.ins.ready = True
    r.c.key_down()  # next press starts fresh
    assert r.c.state is S.LISTENING


def test_R13_release_while_waiting_dismisses():
    r = make_rig()
    r.ins.ready = False
    r.c.key_down()
    r.clock.advance(1000)
    r.c.key_up()
    assert S.DISMISSED in r.states() and r.c.state is S.IDLE
    r.clock.advance(5000)
    assert S.ERROR not in r.states() and r.ins.inserted == []


def test_R13_esc_while_waiting_dismisses():
    r = make_rig()
    r.ins.ready = False
    r.c.key_down()
    r.clock.advance(500)
    r.c.dismiss_key()
    r.clock.advance(5000)
    assert S.DISMISSED in r.states() and S.ERROR not in r.states()


# --- R27: partial-loss tail retry ----------------------------------------------

class CoverageTranscriber:
    """First call covers only `covered_s`; later calls (the tail) return `tail_text`."""

    def __init__(self, text="hello there", covered_s=0.5, tail_text="there my friend", fail_tail=False):
        self.text, self.covered_s, self.tail_text, self.fail_tail = text, covered_s, tail_text, fail_tail
        self.calls: list[int] = []

    def transcribe(self, audio, sample_rate):
        return self.transcribe_detailed(audio, sample_rate).text

    def transcribe_detailed(self, audio, sample_rate):
        self.calls.append(len(audio))
        if len(self.calls) == 1:
            return Transcript(self.text, self.covered_s)
        if self.fail_tail:
            from ptt_dictation.ports import TranscriptionError
            raise TranscriptionError("tail engine down")
        return Transcript(self.tail_text, None)


def _rig_with(stt):
    r = make_rig()
    r.c.transcriber = stt
    return r


def _record(r, chunks: int, value: float) -> None:
    r.rec.emit_on_stop = False
    r.c.key_down()
    for _ in range(chunks):
        r.clock.advance(100)
        r.rec.sink(r.rec.session, r.rec.index, np.full(1600, value, dtype=np.float32))
        r.rec.index += 1
    r.c.key_up()


def test_R27_tail_with_sound_is_retried_once(caplog):
    stt = CoverageTranscriber()
    r = _rig_with(stt)
    with caplog.at_level(logging.WARNING):
        _record(r, 30, 0.1)  # 3 s of sound, transcript covers 0.5 s
    assert "partial loss" in caplog.text
    assert len(stt.calls) == 2 and stt.calls[1] < stt.calls[0]
    assert r.ins.inserted == [("hello there my friend", False)]  # overlap "there" dropped


def test_R27_trailing_silence_is_not_retried():
    stt = CoverageTranscriber()
    r = _rig_with(stt)
    _record(r, 30, 0.0)  # silent tail
    assert len(stt.calls) == 1
    assert r.ins.inserted == [("hello there", False)]


def test_R27_full_coverage_not_retried():
    stt = CoverageTranscriber(covered_s=2.8)
    r = _rig_with(stt)
    _record(r, 30, 0.1)
    assert len(stt.calls) == 1


def test_R27_tail_failure_keeps_first_result():
    stt = CoverageTranscriber(fail_tail=True)
    r = _rig_with(stt)
    _record(r, 30, 0.1)
    assert r.ins.inserted == [("hello there", False)]


def test_drop_overlap():
    assert _drop_overlap("hello there", "There, my friend") == "my friend"
    assert _drop_overlap("one two three", "two three four") == "four"
    assert _drop_overlap("abc", "xyz") == "xyz"
    assert _drop_overlap("same", "same") == ""


# --- R30: caret reader plumbing (no real UI Automation) ---------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_R30_caret_reader_returns_text_and_times_out():
    from ptt_dictation.foreground import UiaCaretReader

    reader = UiaCaretReader(timeout_s=0.2)
    reader._read_once = lambda uia, mod: "hello "
    assert reader.read() == "hello "

    reader._read_once = lambda uia, mod: (time.sleep(0.6), "late")[1]
    assert reader.read() is None          # timed out
    assert reader.read() is None          # still stuck: skipped, not queued
    time.sleep(0.6)
    reader._read_once = lambda uia, mod: "back"
    assert reader.read() == "back"


# --- R1b: toggle mode (press to start, press to stop) ------------------------------

from ptt_dictation.config import Config


def _toggle_rig():
    return make_rig(cfg=Config(trigger_mode="toggle", error_display_ms=1500))


def test_toggle_press_start_press_stop():
    r = _toggle_rig()
    r.c.key_down(); r.clock.advance(50); r.c.key_up()     # quick press
    assert r.c.state is S.LISTENING and r.c.locked
    r.clock.advance(3000); r.rec.feed(5)                  # key up long ago: still recording
    assert r.c.state is S.LISTENING
    r.c.key_down(); r.c.key_up()
    assert r.c.state is S.IDLE
    assert r.ins.inserted == [("hello world", False)]


def test_toggle_quick_second_press_still_stops():
    r = _toggle_rig()
    r.c.key_down(); r.c.key_up()
    r.clock.advance(200); r.rec.feed(2)
    r.c.key_down()                                        # within T: stops, no hands-free/triple-tap logic
    assert S.DISMISSED not in r.states()
    assert r.ins.inserted == [("hello world", False)]


def test_toggle_esc_cancels():
    r = _toggle_rig()
    r.c.key_down(); r.clock.advance(1000); r.c.dismiss_key()
    assert S.DISMISSED in r.states() and r.ins.inserted == []


def test_toggle_typing_while_recording_is_fine():
    r = _toggle_rig()
    r.c.key_down(); r.clock.advance(300); r.c.other_key()
    assert r.c.state is S.LISTENING


def test_toggle_press_while_processing_is_refused():
    from .conftest import ManualExecutor
    r = make_rig(cfg=Config(trigger_mode="toggle"), executor=ManualExecutor())
    r.c.key_down(); r.clock.advance(1000); r.rec.feed(3); r.c.key_down()
    assert r.c.state is S.PROCESSING
    r.c.key_down()
    assert r.c.notices.count("still processing") == 1
    r.executor.run_all()
    assert r.c.state is S.IDLE


def test_trigger_mode_validation():
    assert Config(trigger_mode="TOGGLE").trigger_mode == "toggle"
    assert Config(trigger_mode="nope").trigger_mode == "hold"


# --- slow-paste apps: longer clipboard restore --------------------------------------

def test_slow_paste_app_gets_longer_restore():
    r = make_rig(app="WindowsTerminal.exe")
    r.c.key_down(); r.clock.advance(1000); r.rec.feed(3); r.c.key_up()
    assert r.ins.inserted and r.ins.restore_ms == 2000


def test_normal_app_uses_default_restore():
    r = make_rig(app="notepad.exe")
    r.c.key_down(); r.clock.advance(1000); r.rec.feed(3); r.c.key_up()
    assert r.ins.inserted and r.ins.restore_ms is None


def test_clipboard_inserter_per_call_restore():
    from ptt_dictation.inserter import ClipboardInserter

    class Clip:
        v = "old"
        def get(self): return self.v
        def set(self, t): self.v = t

    class Keys:
        def paste(self): pass
        def enter(self): pass
        def type(self, t): pass

    seen = []
    ins = ClipboardInserter(Clip(), Keys(), 300, later=lambda ms, fn: seen.append(ms), settle_s=0)
    ins.insert("a"); ins.insert("b", restore_ms=2000)
    assert seen == [300, 2000]


def test_dictation_keeps_a_copied_image_on_the_clipboard():
    """Review finding: only the text was saved, so a copied screenshot was lost."""
    from ptt_dictation.inserter import ClipboardInserter

    class Board:
        def __init__(self):
            self.formats = {"image": b"PNG-bytes"}  # a screenshot, no text

        def get(self):
            return self.formats.get("text", "")

        def set(self, text):
            self.formats = {"text": text}

        def snapshot(self):
            return list(self.formats.items())

        def restore(self, snap):
            self.formats = dict(snap)

    class Keys:
        def paste(self):
            pass

    b = Board()
    res = ClipboardInserter(b, Keys(), later=lambda ms, fn: fn()).insert("hello")
    assert res.ok and b.formats == {"image": b"PNG-bytes"}


def test_snapshot_failure_falls_back_to_text():
    from ptt_dictation.inserter import ClipboardInserter

    class Board:
        value = "old"

        def get(self):
            return self.value

        def set(self, text):
            self.value = text

        def snapshot(self):
            raise OSError("busy")

    class Keys:
        def paste(self):
            pass

    b = Board()
    ClipboardInserter(b, Keys(), later=lambda ms, fn: fn()).insert("hello")
    assert b.value == "old"
