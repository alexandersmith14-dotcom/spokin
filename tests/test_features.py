"""Features added 2026-12-05: filler removal, spoken commands, vocabulary, incremental
transcription, tray, settings and installer helpers."""

from __future__ import annotations

from ptt_dictation.config import Config
from ptt_dictation.formatter import Formatter
from ptt_dictation.state import State

from .conftest import make_rig

S = State


def _f(**kw) -> Formatter:
    return Formatter({}, kw.get("dictionary", {}), ["slack.exe"],
                     remove_fillers=kw.get("fillers", True), voice_commands=kw.get("commands", True))


# --- 2: filler words ------------------------------------------------------------

def test_fillers_removed():
    assert _f().format("Um, so I think, uh, the plan is good.").text == "So I think, the plan is good."
    assert _f().format("Hmm, let me see.").text == "Let me see."


def test_repeats_collapsed_but_real_doubles_kept():
    assert _f().format("We should the the report.").text == "We should the report."
    assert _f().format("I had had enough.").text == "I had had enough."


def test_fillers_leave_real_words_alone():
    for t in ("Ah, I see.", "The umbrella is here.", "Summer is over.", "Uhuru Park."):
        assert _f().format(t).text == t


def test_fillers_off():
    assert _f(fillers=False).format("Um, okay.").text == "Um, okay."


def test_only_filler_inserts_nothing():
    r = make_rig()
    r.c.formatter = _f()
    r.stt.text = "Um."
    r.hold(1000)
    assert r.ins.inserted == [] and "didn't catch that" in r.c.notices


# --- 3: spoken commands -----------------------------------------------------------

def test_spoken_punctuation():
    assert _f().format("Hello comma how are you question mark").text == "Hello, how are you?"
    assert _f().format("That is it exclamation point").text == "That is it!"
    assert _f().format("Note colon buy milk").text == "Note: buy milk"
    assert _f().format("Is it ready? Question mark.").text == "Is it ready?"


def test_line_breaks():
    assert _f().format("First point, new line, second point.").text == "First point\nsecond point."
    assert _f().format("Dear team, new paragraph. thanks for the update.").text == \
        "Dear team\n\nThanks for the update."


def test_commands_off():
    assert _f(commands=False).format("Hello comma there").text == "Hello comma there"


def test_numbers_untouched():
    assert _f().format("We need 3.5 percent, okay.").text == "We need 3.5 percent, okay."


# --- 4: vocabulary --------------------------------------------------------------

def test_vocabulary_becomes_hotwords():
    from ptt_dictation.transcriber import WhisperTranscriber

    assert WhisperTranscriber("tiny", vocabulary=["Zentrix", " FinCEN ", ""]).hotwords == "Zentrix, FinCEN"
    assert WhisperTranscriber("tiny").hotwords is None


def test_new_settings_defaults():
    c = Config()
    assert c.remove_fillers and c.voice_commands and c.vocabulary == []


# --- 5: incremental transcription --------------------------------------------------

import numpy as np

from ptt_dictation.controller import Controller
from ptt_dictation.ports import TranscriptionError
from ptt_dictation.scheduler import FakeScheduler

from .conftest import (FakeForeground, FakeIndicator, FakeInserter, FakeRecorder, FakeSound,
                       ManualExecutor, SyncExecutor)


class CountingTranscriber:
    """Returns "pN" for the Nth call; records audio lengths. fail_on: call numbers that raise."""

    def __init__(self, fail_on=()):
        self.lengths: list[int] = []
        self.fail_on = set(fail_on)

    def transcribe(self, audio, sample_rate):
        self.lengths.append(len(audio))
        n = len(self.lengths)
        if n in self.fail_on:
            raise TranscriptionError("boom")
        return f"p{n}"


def _inc_rig(partial, stt, **cfg):
    cfg = Config(**{"error_display_ms": 1500, **cfg})
    clock, rec, ins = FakeScheduler(), FakeRecorder(), FakeInserter()
    rec.emit_on_stop = False
    fmt = Formatter({}, {}, [])
    c = Controller(cfg, clock, rec, stt, fmt, ins, FakeForeground(), FakeIndicator(), SyncExecutor(),
                   FakeSound(), partial_executor=partial)
    return c, clock, rec, ins


def _speak(c, rec, clock, chunks, level):
    for _ in range(chunks):
        clock.advance(100)
        rec.sink(rec.session, rec.index, np.full(1600, level, dtype=np.float32))
        rec.index += 1


def test_incremental_sends_piece_at_pause_and_joins():
    stt = CountingTranscriber()
    c, clock, rec, ins = _inc_rig(SyncExecutor(), stt, trigger_mode="toggle")
    c.key_down()
    _speak(c, rec, clock, 45, 0.1)   # 4.5 s speech
    _speak(c, rec, clock, 3, 0.0)    # 0.3 s pause -> piece cut
    assert len(stt.lengths) == 1     # sent while still recording
    _speak(c, rec, clock, 20, 0.1)   # 2 s more speech
    c.key_down()                     # stop
    assert ins.inserted == [("p1 p2", False)]
    assert sum(stt.lengths) == 68 * 1600  # every sample transcribed exactly once


class ThreadExecutor:
    """Runs each job on its own thread, like the app's pool."""

    def __init__(self):
        import threading
        self.threads: list = []
        self._t = threading

    def submit(self, fn):
        t = self._t.Thread(target=fn, daemon=True)
        self.threads.append(t)
        t.start()


def test_incremental_waits_for_piece_in_flight():
    stt, partial, final = CountingTranscriber(), ManualExecutor(), ThreadExecutor()
    c, clock, rec, ins = _inc_rig(partial, stt, trigger_mode="toggle")
    c.executor = final
    c.key_down()
    _speak(c, rec, clock, 45, 0.1); _speak(c, rec, clock, 3, 0.0); _speak(c, rec, clock, 10, 0.1)
    c.key_down()                       # stop: final job starts and waits for the early piece
    final.threads[0].join(0.3)
    assert ins.inserted == [] and stt.lengths == []
    partial.run_all()                  # early piece finishes -> "p1"
    final.threads[0].join(5)
    assert ins.inserted == [("p1 p2", False)]


def test_incremental_no_pause_means_single_pass():
    stt = CountingTranscriber()
    c, clock, rec, ins = _inc_rig(SyncExecutor(), stt, trigger_mode="toggle")
    c.key_down(); _speak(c, rec, clock, 80, 0.1); c.key_down()
    assert ins.inserted == [("p1", False)] and len(stt.lengths) == 1


def test_incremental_short_speech_not_cut():
    stt = CountingTranscriber()
    c, clock, rec, ins = _inc_rig(SyncExecutor(), stt, trigger_mode="toggle")
    c.key_down(); _speak(c, rec, clock, 20, 0.1); _speak(c, rec, clock, 5, 0.0); _speak(c, rec, clock, 5, 0.1)
    c.key_down()
    assert len(stt.lengths) == 1


def test_incremental_failed_piece_falls_back_to_whole_recording():
    stt = CountingTranscriber(fail_on={1})
    c, clock, rec, ins = _inc_rig(SyncExecutor(), stt, trigger_mode="toggle")
    c.key_down(); _speak(c, rec, clock, 45, 0.1); _speak(c, rec, clock, 3, 0.0); _speak(c, rec, clock, 10, 0.1)
    c.key_down()
    assert ins.inserted == [("p2", False)]
    assert stt.lengths[-1] == 58 * 1600  # redo covered everything


def test_incremental_off():
    stt = CountingTranscriber()
    c, clock, rec, ins = _inc_rig(SyncExecutor(), stt, trigger_mode="toggle", incremental=False)
    c.key_down(); _speak(c, rec, clock, 45, 0.1); _speak(c, rec, clock, 3, 0.0); _speak(c, rec, clock, 10, 0.1)
    c.key_down()
    assert len(stt.lengths) == 1


# --- 1 and 6: tray, pause, settings ----------------------------------------------

def test_pause_blocks_new_sessions_only():
    r = make_rig(cfg=Config(trigger_mode="toggle"))
    r.c.paused = True
    r.c.key_down()
    assert r.c.state is S.IDLE and r.rec.running is False
    r.c.paused = False
    r.c.key_down()
    assert r.c.state is S.LISTENING
    r.c.paused = True          # pausing mid-session still lets you stop it
    r.clock.advance(1000); r.rec.feed(3); r.c.key_down()
    assert r.ins.inserted == [("hello world", False)]


def test_tray_icon_images():
    from ptt_dictation.tray import make_icon_image

    for st in ("idle", "listening", "processing", "paused", "error", "unknown"):
        img = make_icon_image(st)
        assert img.size == (64, 64) and img.getpixel((32, 4))[3] == 255


def test_settings_build_changes():
    from ptt_dictation.settings_ui import build_changes

    ch = build_changes("Scroll Lock", ["ctrl_r"], "toggle", "Side button (back)",
                       "base.en (fast)", "small", {"remove_fillers": False, "play_sound": True},
                       "Zentrix\nFinCEN, Mara Lindqvist\n\n")
    assert ch["shortcut"] == ["scroll_lock"] and ch["block_shortcut_key"] is True
    assert ch["mouse_button"] == "x1" and ch["model"] == "base.en"
    assert ch["vocabulary"] == ["Zentrix", "FinCEN", "Mara Lindqvist"]
    assert ch["remove_fillers"] is False and ch["play_sound"] is True

    ch = build_changes("Custom: ctrl+alt+d", ["ctrl", "alt", "d"], "hold", "Off", "my-model", "my-model", {}, "")
    assert ch["shortcut"] == ["ctrl", "alt", "d"] and ch["block_shortcut_key"] is False
    assert ch["mouse_button"] is None and ch["model"] == "my-model" and ch["vocabulary"] == []


def test_settings_save_keeps_other_keys(tmp_path):
    import json

    from ptt_dictation.settings_ui import save_config

    p = tmp_path / "config.json"
    p.write_text(json.dumps({"snippets": {"sig": "Best, A"}, "shortcut": ["f8"]}), encoding="utf-8")
    save_config(p, {"shortcut": ["ctrl_r"], "trigger_mode": "toggle"})
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["snippets"] == {"sig": "Best, A"} and data["shortcut"] == ["ctrl_r"]


def test_startup_shortcut_written(tmp_path):
    import sys

    import pytest

    if sys.platform != "win32":
        pytest.skip("Windows only")
    from ptt_dictation import startup

    lnk = tmp_path / "test.lnk"
    startup._make_shortcut(lnk)
    assert lnk.exists() and lnk.stat().st_size > 0
    assert startup.windowless_python().name.lower() == "pythonw.exe"
