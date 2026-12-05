"""One test per spec test case (spec.md section 7). T = 500 ms unless noted."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from ptt_dictation.config import Config
from ptt_dictation.formatter import Formatter
from ptt_dictation.inserter import ClipboardInserter
from ptt_dictation.state import State
from ptt_dictation.transcriber import FallbackTranscriber

from .conftest import FakeTranscriber, ManualExecutor, make_rig

S = State


def test_T01_hold_dictation(rig):
    rig.hold(2000)
    assert rig.states() == [S.INITIALIZING, S.LISTENING, S.STOPPING, S.PROCESSING, S.IDLE]
    assert rig.ins.inserted == [("hello world", False)]


def test_T02_short_tap_dismiss(rig):
    rig.c.key_down()
    rig.clock.advance(100)
    rig.c.key_up()
    rig.clock.advance(600)
    assert S.DISMISSED in rig.states() and rig.c.state is S.IDLE
    assert rig.ins.inserted == []
    assert S.ERROR not in rig.states()


def test_T03_double_tap_locks(rig):
    rig.c.key_down()
    rig.clock.set(100); rig.c.key_up()
    rig.clock.set(300); rig.c.key_down()
    assert rig.c.locked is True
    assert rig.c.state is S.LISTENING
    rig.clock.advance(600)  # the pending tap timer must not dismiss a locked session
    assert rig.c.state is S.LISTENING


def test_T04_locked_ignores_key_up(rig):
    test_T03_double_tap_locks(rig)
    rig.c.key_up()
    rig.clock.advance(3000)
    assert rig.c.state is S.LISTENING


def test_T05_stop_locked(rig):
    test_T04_locked_ignores_key_up(rig)
    rig.rec.feed(5)
    rig.clock.set(4000)
    rig.c.key_down()
    assert rig.c.state is S.IDLE
    assert rig.ins.inserted == [("hello world", False)]


def test_T06_triple_tap_dismiss(rig):
    rig.c.key_down(); rig.clock.set(100); rig.c.key_up()
    rig.clock.set(200); rig.c.key_down(); rig.clock.set(300); rig.c.key_up()
    rig.clock.set(400); rig.c.key_down()
    assert S.DISMISSED in rig.states()
    assert rig.ins.inserted == []


def test_T07_other_shortcut(rig):
    rig.c.key_down()
    rig.clock.set(300)
    rig.c.other_key()
    assert S.DISMISSED in rig.states()
    assert rig.ins.inserted == []


def test_T07b_other_key_after_window_is_ignored(rig):
    rig.c.key_down()
    rig.clock.set(1200)
    rig.c.other_key()
    assert rig.c.state is S.LISTENING


def test_T08_esc_dismiss(rig):
    rig.c.key_down()
    rig.clock.set(1000); rig.rec.feed(3)
    rig.c.dismiss_key()
    assert S.DISMISSED in rig.states()
    assert rig.ins.inserted == []


def test_T09_busy_refusal():
    ex = ManualExecutor()
    r = make_rig(executor=ex)
    r.hold(1000)
    assert r.c.state is S.PROCESSING
    r.c.key_down(); r.c.key_down()  # two presses within T
    assert r.c.notices.count("still processing") == 1
    r.clock.advance(600); r.c.key_down()
    assert r.c.notices.count("still processing") == 2
    ex.run_all()
    assert r.c.state is S.IDLE


def test_T10_signed_out_not_applicable():
    pytest.skip("N/A: transcription is local, there is no sign-in (R12)")


def test_T11_deny_listed_app():
    r = make_rig(cfg=Config(deny_apps=["keepass.exe"]), app="KeePass.exe")
    r.c.key_down()
    assert r.rec.running is False
    assert S.ERROR in r.states()


def test_T12_deny_list_check_fails_open(caplog):
    r = make_rig(cfg=Config(deny_apps=["x.exe"]), raise_on_app=True)
    with caplog.at_level(logging.WARNING):
        r.c.key_down()
    assert r.c.state is S.LISTENING
    assert "deny-list check failed" in caplog.text


def test_T13_codec_fallback_not_applicable():
    pytest.skip("N/A: audio is captured and transcribed as raw PCM locally; no compressed codec (R19)")


def test_T14_stale_chunks(rig, caplog):
    rig.c.key_down()
    with caplog.at_level(logging.WARNING):
        rig.c.on_chunk("old-session", 0, np.zeros(10, np.float32))
    assert rig.c.chunks == []
    assert "stale session" in caplog.text


def test_T15_out_of_order_chunk(rig, caplog):
    rig.c.key_down()
    sid = rig.c.session_id
    z = np.zeros(10, np.float32)
    with caplog.at_level(logging.ERROR):
        rig.c.on_chunk(sid, 0, z); rig.c.on_chunk(sid, 1, z); rig.c.on_chunk(sid, 3, z)
    assert "got 3 expected 2" in caplog.text


def test_T16_primary_fails_fallback_used():
    primary, backup = FakeTranscriber("x"), FakeTranscriber("from fallback")
    primary.fail = True
    r = make_rig()
    r.c.transcriber = FallbackTranscriber(primary, backup)
    r.hold(1000)
    assert r.ins.inserted == [("from fallback", False)]


def test_T17_both_engines_fail():
    a, b = FakeTranscriber(), FakeTranscriber()
    a.fail = b.fail = True
    r = make_rig()
    r.c.last_transcript = "earlier text"
    r.c.transcriber = FallbackTranscriber(a, b)
    r.hold(1000)
    assert S.ERROR in r.states()
    assert r.ins.inserted == []
    assert r.c.last_transcript == "earlier text"
    r.clock.advance(1500)
    assert r.c.state is S.IDLE


def test_T18_T19_host_allowlist_not_applicable():
    pytest.skip("N/A: no remote transcription host (R23)")


def _fmt(**kw) -> Formatter:
    return Formatter(kw.get("snippets", {}), kw.get("dictionary", {}), kw.get("apps", ["slack.exe"]))


def test_T20_snippet():
    f = _fmt(snippets={"my address": "1 Main St, Springfield"})
    out = f.format("My address.")
    assert out.text == "1 Main St, Springfield" and out.snippet


def test_T21_dictionary():
    f = _fmt(dictionary={"cooper netties": "Kubernetes"})
    assert f.format("deploy it on cooper netties today").text == "deploy it on Kubernetes today"


def test_T22_mid_sentence_casing():
    assert _fmt().format("World", text_before_cursor="hello ").text == "world"
    assert _fmt().format("World", text_before_cursor="hello").text == " world"
    assert _fmt().format("World", text_before_cursor="Done. ").text == "World"
    assert _fmt().format("I agree", text_before_cursor="so ").text == "I agree"


def test_T23_messaging_period():
    assert _fmt().format("see you.", app_name="slack.exe").text == "see you"
    assert _fmt().format("see you.", app_name="notepad.exe").text == "see you."
    assert _fmt().format("wait...", app_name="slack.exe").text == "wait..."


def test_T24_press_enter():
    out = _fmt().format("sounds good press enter")
    assert out.text == "sounds good" and out.press_enter
    out = _fmt().format("Sounds good, press enter.")
    assert out.text == "Sounds good" and out.press_enter


class _Clip:
    def __init__(self, v): self.v = v
    def get(self): return self.v
    def set(self, t): self.v = t


class _Keys:
    def __init__(self): self.log = []
    def paste(self): self.log.append("paste")
    def enter(self): self.log.append("enter")
    def type(self, t): self.log.append(("type", t))


def test_T25_clipboard_restored():
    clip, keys, pending = _Clip("abc"), _Keys(), []
    ins = ClipboardInserter(clip, keys, 300, later=lambda ms, fn: pending.append((ms, fn)), settle_s=0)
    res = ins.insert("dictated")
    assert res.ok and keys.log == ["paste"] and clip.v == "dictated"
    assert pending[0][0] == 300
    pending[0][1]()
    assert clip.v == "abc"


def test_T25b_restore_skipped_if_clipboard_changed():
    clip, pending = _Clip("abc"), []
    ins = ClipboardInserter(clip, _Keys(), 300, later=lambda ms, fn: pending.append(fn), settle_s=0)
    ins.insert("dictated")
    clip.v = "user copied this"
    pending[0]()
    assert clip.v == "user copied this"


def test_T26_inserter_down_then_paste_last(rig):
    rig.c.key_down()
    rig.ins.ready = False  # dies mid-session
    rig.clock.set(1000); rig.rec.feed(2)
    rig.c.key_up()
    assert S.ERROR in rig.states() and rig.ins.inserted == []
    assert rig.c.last_transcript == "hello world"
    rig.ins.ready = True
    rig.c.paste_last()
    assert rig.ins.inserted == [("hello world", False)]


def test_T27_max_duration(rig):
    rig.c.key_down(); rig.clock.set(100); rig.c.key_up(); rig.clock.set(200); rig.c.key_down()
    assert rig.c.locked
    rig.rec.feed(10)
    rig.clock.advance(6 * 60 * 1000)
    assert rig.c.state is S.IDLE
    assert rig.ins.inserted == [("hello world", False)]


def test_T28_empty_transcript(rig):
    rig.stt.text = "   "
    rig.hold(1000)
    assert rig.ins.inserted == []
    assert "didn't catch that" in rig.c.notices


def test_T29_stale_result():
    ex = ManualExecutor()
    r = make_rig(executor=ex)
    r.hold(1000)  # session A -> processing, job queued
    a_job = ex.jobs.pop()
    r.c.dismiss_key()  # user cancels A
    r.clock.advance(100)
    r.stt.text = "session b"
    r.hold(1000)  # session B
    a_job()  # A's result arrives late
    assert r.ins.inserted == []
    ex.run_all()
    assert r.ins.inserted == [("session b", False)]


def test_T30_indicator_focus_manual():
    pytest.skip("Manual: run the app, dictate into Notepad, confirm Notepad keeps focus (R40)")


def test_T31_custom_debounce():
    r = make_rig(cfg=Config(debounce_ms=300))
    r.c.key_down(); r.clock.set(100); r.c.key_up()
    r.clock.set(400)  # second press 400 ms after start, outside T=300: tap timer already fired
    r.c.key_down()
    assert any(s is S.DISMISSED for s in r.states())
    assert r.c.locked is False


# ---- extra edge cases from spec section 6


def test_no_audio_captured(rig):
    rig.rec.emit_on_stop = False
    rig.c.key_down(); rig.clock.set(800); rig.c.key_up()
    assert "no audio captured" in rig.c.notices
    assert rig.c.state is S.IDLE and rig.stt.calls == 0


def test_mic_unavailable(rig):
    rig.rec.available = False
    rig.c.key_down()
    assert S.ERROR in rig.states()
    assert "microphone unavailable" in rig.ind.calls[-1][2]


def test_processing_timeout():
    ex = ManualExecutor()
    r = make_rig(executor=ex)
    r.hold(1000)
    r.clock.advance(15000)
    assert S.ERROR in r.states()
    ex.run_all()  # late result is discarded
    assert r.ins.inserted == []


def test_crash_marker_recovered(tmp_path, caplog):
    from ptt_dictation.controller import Controller

    marker = tmp_path / "active_session"
    marker.write_text("abc123")
    r = make_rig()
    with caplog.at_level(logging.WARNING):
        Controller(r.c.cfg, r.clock, r.rec, r.stt, r.c.formatter, r.ins, r.fg, r.ind, r.executor, r.sound,
                   marker_path=marker)
    assert not marker.exists()
    assert "abc123" in caplog.text


def test_success_sound(rig):
    rig.hold(1000)
    assert rig.sound.count == 1
