"""Build list items 11 to 14 (2026-12-05): dictation history, recording recovery, revert,
better-model transcripts."""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from ptt_dictation import history as H
from ptt_dictation.config import Config
from ptt_dictation.formatter import Formatter
from ptt_dictation.history import History
from ptt_dictation.history_ui import describe_time, preview

from .conftest import make_rig


def _audio(seconds: float, level: float = 0.1) -> np.ndarray:
    return np.full(int(16000 * seconds), level, dtype=np.float32)


@pytest.fixture
def hist(tmp_path):
    return History(tmp_path / "history", 16000, keep_days=7)


def _rig(hist, **kw):
    r = make_rig(**kw)
    r.c.journal = hist
    r.c.formatter = Formatter({}, {}, ["slack.exe"], remove_fillers=True, voice_commands=True)
    return r


def _say(r, text, ms=2000):
    r.stt.text = text
    r.hold(ms)


# --- store ------------------------------------------------------------------------

def test_pasted_keeps_text_drops_audio(hist):
    hist.begin("a1", "notepad.exe")
    hist.add_audio("a1", _audio(2))
    e = hist.finish("a1", H.PASTED, "Hello.", "notepad.exe")
    assert e.audio is False and e.seconds == 2.0
    assert not (hist.audio_dir / "a1.pcm").exists()
    [got] = hist.entries()
    assert (got.text, got.status, got.app) == ("Hello.", H.PASTED, "notepad.exe")


def test_cancelled_keeps_audio_and_round_trips(hist):
    hist.begin("a2", None)
    hist.add_audio("a2", _audio(1.5, 0.25))
    hist.finish("a2", H.CANCELLED, keep_audio=True)
    audio = hist.load_audio("a2")
    assert len(audio) == 24000 and abs(float(audio[0]) - 0.25) < 1e-3
    assert hist.get("a2").can_transcribe


def test_short_tap_leaves_no_trace(hist):
    hist.begin("a3", None)
    hist.add_audio("a3", _audio(0.3))
    assert hist.finish("a3", H.CANCELLED, keep_audio=True) is None
    assert hist.entries() == [] and list(hist.audio_dir.iterdir()) == []


def test_record_false_leaves_no_trace(hist):
    hist.begin("a4", None)
    hist.add_audio("a4", _audio(2))
    assert hist.finish("a4", "command", record=False) is None
    assert hist.entries() == [] and list(hist.audio_dir.iterdir()) == []


def test_crash_recovery(tmp_path):
    h1 = History(tmp_path / "h", 16000)
    h1.begin("crash1", "slack.exe")
    h1.add_audio("crash1", _audio(3))
    # the app dies here: no finish(). A new run finds the file.
    h1._open["crash1"][0].close()
    h2 = History(tmp_path / "h", 16000)
    assert h2.recover() == 1
    [e] = h2.entries()
    assert (e.id, e.status, e.app, e.audio, e.seconds) == ("crash1", H.INTERRUPTED, "slack.exe", True, 3.0)
    assert h2.recover() == 0  # not twice


def test_torn_last_line_ignored(hist):
    hist.begin("b1", None)
    hist.add_audio("b1", _audio(2))
    hist.finish("b1", H.PASTED, "ok")
    with open(hist.path, "a", encoding="utf-8") as f:
        f.write('{"id": "b2", "ti')
    assert [e.id for e in hist.entries()] == ["b1"]


def test_prune_by_age_and_count(tmp_path):
    now = [1_000_000.0]
    h = History(tmp_path / "h", 16000, keep_days=7, max_items=3, clock=lambda: now[0])
    for i in range(5):
        now[0] = 1_000_000.0 + i
        h.begin(f"n{i}", None)
        h.add_audio(f"n{i}", _audio(2))
        h.finish(f"n{i}", H.CANCELLED, keep_audio=True)
    now[0] = 1_000_010.0
    h.prune()
    assert [e.id for e in h.entries()] == ["n4", "n3", "n2"]
    assert not (h.audio_dir / "n0.pcm").exists() and (h.audio_dir / "n4.pcm").exists()
    now[0] += 8 * 86400
    h.prune()
    assert h.entries() == [] and not list(h.audio_dir.glob("*.pcm"))


def test_delete_clear_update(hist):
    for sid in ("c1", "c2"):
        hist.begin(sid, None)
        hist.add_audio(sid, _audio(2))
        hist.finish(sid, H.FAILED, keep_audio=True)
    hist.update("c1", text="fixed", status=H.RECOVERED)
    assert hist.get("c1").text == "fixed"
    hist.delete("c1")
    assert [e.id for e in hist.entries()] == ["c2"] and not (hist.audio_dir / "c1.pcm").exists()
    hist.clear()
    assert hist.entries() == [] and not list(hist.audio_dir.glob("*.pcm"))


# --- controller -------------------------------------------------------------------

def test_controller_records_pasted_dictation(hist):
    r = _rig(hist)
    _say(r, "Hello world.")
    [e] = hist.entries()
    assert e.status == H.PASTED and e.text == "Hello world." and e.app == "notepad.exe" and e.audio


def test_controller_pasted_without_keeping_audio(hist):
    r = _rig(hist)
    r.c.cfg.history_keep_audio = False
    _say(r, "Hello world.")
    [e] = hist.entries()
    assert e.status == H.PASTED and not e.audio and not list(hist.audio_dir.glob("*.pcm"))


def test_controller_cancel_keeps_recording(hist):
    r = _rig(hist)
    r.c.key_down()
    for _ in range(20):
        r.clock.advance(100)
        r.rec.feed()
    r.c.dismiss_key()
    [e] = hist.entries()
    assert e.status == H.CANCELLED and e.audio and e.seconds >= 2.0


def test_controller_transcription_error_keeps_recording(hist):
    r = _rig(hist)
    r.stt.fail = True
    _say(r, "x")
    [e] = hist.entries()
    assert e.status == H.FAILED and e.audio


def test_controller_paste_failure_keeps_text(hist):
    r = _rig(hist)
    r.ins.ok = False
    _say(r, "Important note.")
    [e] = hist.entries()
    assert e.status == H.PASTE_FAILED and e.text == "Important note."


def test_controller_nothing_heard_keeps_recording(hist):
    r = _rig(hist)
    _say(r, "Thanks for watching!")  # phantom is not dropped here (drop_phantoms off) -> use empty
    hist.clear()
    _say(r, "  ")
    [e] = hist.entries()
    assert e.status == H.NO_TEXT and e.audio


def test_controller_commands_not_recorded(hist):
    r = _rig(hist)
    _say(r, "Hello.")
    _say(r, "Scratch that.")
    _say(r, "Press tab.")
    assert [e.text for e in hist.entries()] == ["Hello."]


def test_transcribe_recording_later(hist):
    r = _rig(hist)
    r.stt.fail = True
    _say(r, "x")
    [e] = hist.entries()
    r.stt.fail = False
    r.stt.text = "Recovered words"
    assert r.c.transcribe_recording(e.id) == "Recovered words"
    got = hist.get(e.id)
    assert got.status == H.RECOVERED and got.text == "Recovered words" and got.audio


def test_transcribe_recording_missing_audio(hist):
    r = _rig(hist)
    with pytest.raises(RuntimeError):
        r.c.transcribe_recording("nope")


def test_history_off_means_no_files(tmp_path):
    r = make_rig()
    assert r.c.journal is None
    _say(r, "Hello.")  # works without history


def test_history_defaults():
    cfg = Config()
    assert cfg.history_enabled is True and cfg.history_keep_days == 7


# --- window helpers ---------------------------------------------------------------

def test_preview_and_time():
    e = H.Entry("x", time.time(), None, H.CANCELLED, "", 12.0, True)
    assert "Transcribe" in preview(e)
    e2 = H.Entry("y", time.time(), None, H.PASTED, "word " * 40)
    assert len(preview(e2)) == 70
    now = time.mktime((2026, 12, 5, 15, 0, 0, 0, 0, -1))
    assert describe_time(now - 60, now) == "14:59"
    assert describe_time(now - 86400, now).startswith(time.strftime("%a", time.localtime(now - 86400)))


# --- spoken "send" was removed (2026-12-05): "send" is plain text again -------------

@pytest.mark.parametrize("said", ["See you at 3. Send.", "Send.", "Running late. Send message."])
def test_send_is_just_text(said):
    r = Formatter({}, {}, [], voice_commands=True).format(said)
    assert not r.press_enter and "end" in r.text.lower()


# --- 13: revert -------------------------------------------------------------------

class _Better:
    def __init__(self, text):
        self.text, self.calls, self.unloaded = text, 0, 0

    def transcribe(self, audio, sample_rate):
        self.calls += 1
        return self.text

    def unload(self):
        self.unloaded += 1


def test_raw_kept_when_cleanup_changed_text(hist):
    r = _rig(hist)
    _say(r, "Um, send the the report comma please.")
    [e] = hist.entries()
    assert e.text == "Send the report, please." and e.raw == "Um, send the the report comma please."


def test_raw_not_stored_when_same(hist):
    r = _rig(hist)
    _say(r, "Hello world.")
    assert hist.entries()[0].raw == ""


def test_revert_swaps_last_paste_for_raw(hist):
    r = _rig(hist)
    _say(r, "Um, call me comma please.")
    assert r.ins.inserted[-1][0] == "Call me, please."
    _say(r, "Revert.")
    assert r.ins.keys == [(("backspace",), len("Call me, please."))]
    assert r.ins.inserted[-1][0] == "Um, call me comma please."
    e = hist.entries()[0]
    assert e.status == H.REVERTED and e.text == "Um, call me comma please."
    assert len(hist.entries()) == 1  # the command itself is not recorded
    _say(r, "Scratch that.")  # the reverted text can still be scratched
    assert r.ins.keys[-1] == (("backspace",), len("Um, call me comma please."))


def test_revert_keeps_leading_space(hist):
    r = _rig(hist, before="Start.")
    _say(r, "um hello comma there")
    pasted = r.ins.inserted[-1][0]
    assert pasted.startswith(" ")
    r.fg.before = "Start." + pasted
    _say(r, "Revert that")
    assert r.ins.inserted[-1][0] == " um hello comma there"


def test_revert_nothing_cleaned(hist):
    r = _rig(hist)
    _say(r, "Hello world.")
    _say(r, "Revert.")
    assert r.ins.keys == [] and "nothing was cleaned up" in r.c.notices


def test_revert_refusals(hist):
    r = _rig(hist)
    _say(r, "Revert.")
    assert "nothing to revert" in r.c.notices
    _say(r, "Um, hi comma there.")
    r.fg.app = "chrome.exe"
    _say(r, "Revert.")
    assert "nothing to revert here" in r.c.notices
    assert r.ins.keys == []


def test_revert_works_without_history():
    r = make_rig()
    r.c.formatter = Formatter({}, {}, [], remove_fillers=True, voice_commands=True)
    _say(r, "Um, hi comma there.")
    _say(r, "Revert.")
    assert r.ins.inserted[-1][0] == "Um, hi comma there."


# --- 14: better model -------------------------------------------------------------

def test_better_transcript(hist):
    r = _rig(hist)
    _say(r, "Meet at the cafe.")
    [e] = hist.entries()
    better = _Better("Meet at the Café Rouge.")
    r.c.better_transcriber = better
    assert r.c.transcribe_recording(e.id, better=True) == "Meet at the Café Rouge."
    got = hist.get(e.id)
    assert got.status == H.BETTER and got.text == "Meet at the Café Rouge." and got.audio
    assert better.calls == 1 and better.unloaded == 1  # memory freed after use


def test_better_transcript_unloads_on_failure(hist):
    r = _rig(hist)
    _say(r, "Meet at noon.")
    class Boom(_Better):
        def transcribe(self, audio, sr):
            raise RuntimeError("out of memory")
    b = Boom("")
    r.c.better_transcriber = b
    with pytest.raises(RuntimeError):
        r.c.transcribe_recording(hist.entries()[0].id, better=True)
    assert b.unloaded == 1 and hist.entries()[0].text == "Meet at noon."


def test_better_transcript_not_set_up(hist):
    r = _rig(hist)
    _say(r, "Meet at noon.")
    with pytest.raises(RuntimeError, match="better model"):
        r.c.transcribe_recording(hist.entries()[0].id, better=True)


def test_audio_capped_to_newest(tmp_path):
    now = [1_000_000.0]
    h = History(tmp_path / "h", 16000, max_audio=2, clock=lambda: now[0])
    for i in range(4):
        now[0] += 1
        h.begin(f"k{i}", None)
        h.add_audio(f"k{i}", _audio(2))
        h.finish(f"k{i}", H.PASTED, f"text {i}", keep_audio=True)
    got = {e.id: e for e in h.entries()}
    assert [i for i in ("k0", "k1", "k2", "k3") if got[i].audio] == ["k2", "k3"]
    assert got["k0"].text == "text 0"  # text stays
    assert sorted(p.stem for p in h.audio_dir.glob("*.pcm")) == ["k2", "k3"]


def test_new_defaults():
    cfg = Config()
    assert cfg.history_keep_audio is True and cfg.better_model == "medium"


# --- crash fix: the audio thread must never wait for the controller lock ----------

def test_on_chunk_never_blocks_while_lock_held(hist):
    import threading

    r = _rig(hist)
    r.c.key_down()
    r.rec.feed(3)
    sid = r.c.session_id
    done = threading.Event()
    with r.c._lock:  # what _stop() does while it waits for the recorder
        t = threading.Thread(target=lambda: (r.c.on_chunk(sid, 3, np.zeros(1600, np.float32)), done.set()))
        t.start()
        assert done.wait(1.0), "audio callback blocked on the controller lock"
        assert len(r.c.chunks) == 3  # queued, not yet taken in
        r.c._drain_chunks()
    assert len(r.c.chunks) == 4
