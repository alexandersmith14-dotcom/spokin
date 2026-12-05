"""Item 26: auto-learn names and terms you correct after a paste."""

from __future__ import annotations

import pytest

from ptt_dictation.app import set_vocabulary
from ptt_dictation.learn import Correction, CorrectionWatcher, find_corrections, worth_learning

from .conftest import make_rig

P = "Centrix tracks sanctions updates from OFAC and the UK every day."


# --- what counts as a correction ---------------------------------------------------

@pytest.mark.parametrize("pasted,field,before,expected", [
    (P, "Notes: Zentrix tracks sanctions updates from OFAC and the UK every day.", "Notes:",
     [("Centrix", "Zentrix")]),
    ("ofac sent it", "OFAC sent it", "", [("ofac", "OFAC")]),
    ("ask Sara about fincen rules", "ask Sarah about FinCEN rules", "",
     [("Sara", "Sarah"), ("fincen", "FinCEN")]),
    # one-word paste found again by the words in front of it
    ("Centrix", "Hi team, Zentrix", "Hi team,", [("Centrix", "Zentrix")]),
    # a two-word name
    ("call Mara Lindquist today", "call Mara Lindqvist today", "", [("Lindquist", "Lindqvist")]),
])
def test_finds_corrections(pasted, field, before, expected):
    assert find_corrections(pasted, field, before) == [Correction(o, n) for o, n in expected]


@pytest.mark.parametrize("pasted,field", [
    ("it is clear but", "it is clearer but"),                    # wording, all lowercase
    ("the report is ready", "The report is ready"),               # sentence capital
    ("meet on Friday at 3", "meet on Monday at 3"),                # different word, not a mishearing
    ("renew the Carly's paperwork", "renew the car lease paperwork"),  # lowercase fix
    ("totally different sentence here now", "nothing like it whatsoever really"),  # paste is gone
    ("Centrix tracks updates", "Centrix tracks updates"),     # nothing changed
])
def test_ignores_non_vocabulary_edits(pasted, field):
    assert find_corrections(pasted, field) == []


def test_paste_mostly_rewritten_is_not_mined():
    pasted = "we will send the Acme report to the board on Friday"
    field = "Totally rewritten: Acme Corp numbers go out next week instead"
    assert find_corrections(pasted, field) == []


def test_worth_learning_rules():
    assert worth_learning("Centrix", "Zentrix")
    assert worth_learning("fin sen", "FinCEN")
    assert worth_learning("iphone", "iPhone")
    assert not worth_learning("Friday", "Monday")  # different word
    assert not worth_learning("lindqvist", "Lindqvist")  # capital at the start only
    assert not worth_learning("x", "X")
    assert not worth_learning("a b c d", "A B C D E")


# --- the watcher --------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _watcher(texts, app="notepad.exe", known=()):
    clock, seen = Clock(), []
    it = iter(texts)
    state = {"app": app, "text": None}

    def read():
        state["text"] = next(it, state["text"])
        return state["text"]

    w = CorrectionWatcher(read, lambda: state["app"], seen.append, lambda: list(known),
                          poll_s=0, watch_s=60, clock=clock, background=False)
    return w, seen, clock, state


def test_suggests_after_typing_stops():
    fixed = "Zentrix tracks sanctions updates from OFAC and the UK every day."
    w, seen, _, _ = _watcher([P, "Kle", "Klearanc", fixed, fixed])
    w.watch(P, "", "notepad.exe")
    for _ in range(5):
        w.poll_once()
    assert seen == [Correction("Centrix", "Zentrix")]  # once, only after the text settled


def test_no_suggestion_for_known_or_already_offered_words():
    fixed = P.replace("Centrix", "Zentrix")
    w, seen, _, _ = _watcher([fixed, fixed], known=["zentrix"])
    w.watch(P, "", "notepad.exe")
    w.poll_once(), w.poll_once()
    assert seen == []
    w2, seen2, _, _ = _watcher([fixed] * 6)
    w2.watch(P, "", "notepad.exe")
    for _ in range(3):
        w2.poll_once()
    w2.watch(P, "", "notepad.exe")  # same fix seen again after a new paste
    for _ in range(3):
        w2.poll_once()
    assert len(seen2) == 1


def test_only_looks_in_the_same_app_and_for_a_minute():
    fixed = P.replace("Centrix", "Zentrix")
    w, seen, clock, state = _watcher([fixed] * 10)
    w.watch(P, "", "notepad.exe")
    state["app"] = "chrome.exe"
    w.poll_once(), w.poll_once()
    assert seen == [] and w.watching  # paused, not ended
    state["app"] = "notepad.exe"
    clock.t = 61
    w.poll_once()
    assert seen == [] and not w.watching


def test_stops_when_paste_is_gone():
    w, seen, _, _ = _watcher(["something else entirely now"] * 10)
    w.watch(P, "", "notepad.exe")
    for _ in range(10):
        w.poll_once()
    assert not w.watching and seen == []


def test_unreadable_field_does_nothing():
    w, seen, _, _ = _watcher([None] * 5)
    w.watch(P, "", "notepad.exe")
    for _ in range(5):
        assert w.poll_once() == []


def test_watch_needs_text_and_app():
    w, _, _, _ = _watcher([])
    w.watch("   ", "", "notepad.exe")
    w.watch("hello", "", None)
    assert not w.watching


# --- controller hooks ------------------------------------------------------------------

class FakeLearner:
    def __init__(self):
        self.watched, self.stops = [], 0

    def watch(self, pasted, before, app):
        self.watched.append((pasted, before, app))

    def stop(self):
        self.stops += 1


def test_controller_watches_each_paste_and_stops_on_new_dictation():
    r = make_rig(before="Dear team, ")
    r.c.learner = learner = FakeLearner()
    r.stt.text = "Centrix is live"
    r.hold(1000)
    assert learner.watched == [(r.ins.inserted[-1][0], "Dear team, ", "notepad.exe")]
    assert learner.stops == 1  # the dictation itself started by stopping any earlier watch
    r.stt.text = "second one"
    r.hold(1000)
    assert learner.stops == 2 and len(learner.watched) == 2


def test_controller_survives_a_broken_learner():
    class Broken:
        def watch(self, *a):
            raise RuntimeError("boom")

        def stop(self):
            raise RuntimeError("boom")

    r = make_rig()
    r.c.learner = Broken()
    r.stt.text = "hello there"
    r.hold(1000)
    assert r.ins.inserted and r.ins.inserted[-1][0] == "hello there"


# --- live update of the word list ---------------------------------------------------------

def test_set_vocabulary_updates_engines():
    class Local:
        hotwords = None

    class Cloud:
        prompt = ""

    local, cloud = Local(), Cloud()
    set_vocabulary([local, cloud, None], ["Zentrix", " OFAC ", ""])
    assert local.hotwords == "Zentrix, OFAC" and cloud.prompt == "Zentrix, OFAC"
    set_vocabulary([local], [])
    assert local.hotwords is None
