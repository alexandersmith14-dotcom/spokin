"""Item 23: edit mode (rewrite the selected text through the LLM gateway)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ptt_dictation.edit import EditError, EditResult, clean_reply, rewrite, selected_text_via_clipboard
from ptt_dictation.hotkey import ChordTracker
from ptt_dictation.state import State

from .conftest import make_rig


# --- reply cleanup ------------------------------------------------------------------------

@pytest.mark.parametrize("reply,original,expected", [
    ("Short version.", "long version", "Short version."),
    ('"Short version."', "long version", "Short version."),
    ("“Short.”", "long", "Short."),
    ("```\nline one\nline two\n```", "x", "line one\nline two"),
    ("Here is the shorter text:\nShort.", "long", "Short."),
    ('"Quoted stays"', '"quoted original"', '"Quoted stays"'),  # original was quoted too
    ("Line", "whole line\n", "Line\n"),
])
def test_clean_reply(reply, original, expected):
    assert clean_reply(reply, original) == expected


# --- gateway calls ---------------------------------------------------------------------------

class Gateway:
    def __init__(self):
        self.seen = []
        self.replies = {}  # model -> (code, content)
        gw = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                gw.seen.append((body, dict(self.headers)))
                code, content = gw.replies.get(body["model"], (404, None))
                data = json.dumps({"choices": [{"message": {"content": content}}]} if code == 200
                                  else {"error": "no"}).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                if code == 200:
                    self.send_header("X-Routed-Via", f"test/{body['model']}")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def gw():
    g = Gateway()
    yield g
    g.httpd.shutdown()


def test_rewrite_sends_instruction_text_and_key(gw):
    gw.replies["m1"] = (200, "Shorter.")
    res = rewrite("make this shorter", "A much longer text.", gw.url, "k1", ["m1"])
    assert res == EditResult("Shorter.", "m1", "test/m1")
    body, headers = gw.seen[-1]
    assert headers["Authorization"] == "Bearer k1"
    assert body["messages"][0]["role"] == "system"
    assert "make this shorter" in body["messages"][1]["content"]
    assert "A much longer text." in body["messages"][1]["content"]


def test_rewrite_falls_back_to_next_model(gw):
    gw.replies["bad"] = (429, None)
    gw.replies["good"] = (200, "Done.")
    assert rewrite("x", "text", gw.url, "k", ["bad", "good"]).model == "good"


def test_rewrite_errors(gw):
    with pytest.raises(EditError, match="no text selected"):
        rewrite("x", "  ", gw.url, "k", ["m"])
    with pytest.raises(EditError, match="too long"):
        rewrite("x", "a" * 9000, gw.url, "k", ["m"])
    with pytest.raises(EditError, match="HTTP 404"):
        rewrite("x", "text", gw.url, "k", ["missing"])
    gw.replies["blank"] = (200, "   ")
    with pytest.raises(EditError, match="empty"):
        rewrite("x", "text", gw.url, "k", ["blank"])
    with pytest.raises(EditError, match="not reachable"):
        rewrite("x", "text", "http://127.0.0.1:9/v1", "k", ["m"], timeout_s=2)


# --- reading the selection with Ctrl+C ------------------------------------------------------

class Board:
    def __init__(self, value="old clipboard"):
        self.value = value

    def get(self):
        return self.value

    def set(self, v):
        self.value = v


class Keys:
    def __init__(self, board, selection):
        self.board, self.selection, self.pressed = board, selection, []

    def press_keys(self, keys, times=1):
        self.pressed.append(tuple(keys))
        if self.selection is not None:
            self.board.value = self.selection  # what the app copies


def test_clipboard_selection_read_and_restored():
    b = Board()
    k = Keys(b, "selected words")
    assert selected_text_via_clipboard(b, k, sleep=lambda s: None) == "selected words"
    assert k.pressed == [("ctrl", "c")] and b.value == "old clipboard"


class SnapBoard(Board):
    """A clipboard that also holds an image."""
    def __init__(self):
        super().__init__("")
        self.image = b"PNG"

    def snapshot(self):
        return [("text", self.value), ("image", self.image)]

    def restore(self, snap):
        d = dict(snap)
        self.value, self.image = d["text"], d["image"]

    def set(self, v):
        self.value, self.image = v, None


def test_clipboard_image_survives_reading_the_selection():
    b = SnapBoard()
    assert selected_text_via_clipboard(b, Keys(b, "words"), sleep=lambda s: None) == "words"
    assert b.image == b"PNG" and b.value == ""


def test_clipboard_nothing_selected():
    b = Board()
    assert selected_text_via_clipboard(b, Keys(b, None), sleep=lambda s: None) is None
    assert b.value == "old clipboard"


# --- the edit shortcut ----------------------------------------------------------------------

def _tracker(tap_only=True):
    ev = []
    t = ChordTracker(["ctrl_r"], "esc", ["alt", "shift", "v"], lambda: ev.append("down"),
                     lambda: ev.append("up"), lambda: None, lambda: None, lambda: None,
                     tap_only=tap_only, edit_chord=["ctrl_r", "shift_r"], on_edit=lambda: ev.append("edit"))
    return t, ev


def test_edit_chord_fires_once_and_is_not_a_dictation_tap():
    t, ev = _tracker()
    t.press("ctrl_r")
    t.press("shift_r")
    t.press("shift_r")  # auto-repeat
    t.release("shift_r")
    t.release("ctrl_r")
    assert ev == ["edit"]
    t.press("ctrl_r")  # a plain tap still dictates
    t.release("ctrl_r")
    assert ev == ["edit", "down", "up"]


def test_edit_chord_with_another_key_is_a_shortcut_not_an_edit():
    t, ev = _tracker()
    t.press("ctrl_r"), t.press("shift_r"), t.press("right")  # selecting text by word
    t.release("right"), t.release("shift_r"), t.release("ctrl_r")
    assert ev == []
    t.press("shift_r"), t.press("ctrl_r"), t.release("ctrl_r"), t.release("shift_r")
    assert ev == ["edit"]  # either order, fires once on release


def test_edit_chord_cancelled_by_mouse_click():
    t, ev = _tracker()
    t.press("ctrl_r"), t.press("shift_r")
    t.cancel_tap()
    t.release("shift_r"), t.release("ctrl_r")
    assert ev == []


def test_edit_chord_off_when_no_callback():
    ev = []
    t = ChordTracker(["ctrl_r"], "esc", ["alt", "shift", "v"], lambda: ev.append("down"),
                     lambda: ev.append("up"), lambda: None, lambda: None, lambda: None,
                     tap_only=True, edit_chord=["ctrl_r", "shift_r"], on_edit=None)
    t.press("ctrl_r"), t.press("shift_r"), t.release("shift_r"), t.release("ctrl_r")
    assert ev == []


# --- controller flow ------------------------------------------------------------------------

def _rig(selection="the long original text", result="Short text.", fail=None):
    r = make_rig()
    calls = []

    def do_rewrite(instruction, text):
        calls.append((instruction, text))
        if fail:
            raise EditError(fail)
        return EditResult(result, "m1", "test/m1")

    r.c.read_selection = lambda: selection
    r.c.rewrite = do_rewrite
    return r, calls


def _edit(r, instruction="make this shorter"):
    r.stt.text = instruction
    r.c.edit_key()  # start (hands-free)
    for _ in range(10):
        r.clock.advance(100)
        if r.rec.running:
            r.rec.feed()
    r.c.edit_key()  # stop


def test_edit_replaces_selection_and_revert_brings_it_back():
    r, calls = _rig()
    _edit(r)
    assert calls == [("make this shorter", "the long original text")]
    assert r.ins.inserted[-1] == ("Short text.", False)
    assert r.c.state is State.IDLE
    last = r.c._last_insert
    assert last.text == "Short text." and last.raw == "the long original text"
    assert r.c.edit_session is True
    r.stt.text = "normal dictation"
    r.hold(1000)
    assert r.c.edit_session is False  # only that one session was an edit


def test_edit_without_selection_changes_nothing():
    r, calls = _rig(selection=None)
    _edit(r)
    assert calls == [] and r.ins.inserted == []
    assert any(m == "select some text first" for _, _, m in r.ind.calls)


def test_edit_failure_leaves_text():
    r, _ = _rig(fail="gateway not reachable")
    _edit(r)
    assert r.ins.inserted == []
    assert any("edit failed (gateway not reachable)" in (m or "") for _, _, m in r.ind.calls)


def test_edit_needs_gateway():
    r = make_rig()
    r.c.edit_key()
    assert r.c.state is State.IDLE and "Settings > Cloud" in r.c.notices[-1]


def test_edit_stops_when_focus_moved():
    r, calls = _rig()
    r.stt.text = "shorter"
    r.c.edit_key()
    for _ in range(10):
        r.clock.advance(100)
        r.rec.feed()
    r.fg.app = "chrome.exe"  # you clicked into another app before it finished
    r.c.edit_key()
    assert r.ins.inserted == [] and calls == []


def test_edit_cancelled_with_dismiss_key():
    from .conftest import ManualExecutor

    r = make_rig(executor=ManualExecutor())
    r.c.read_selection = lambda: "text"
    r.c.rewrite = lambda i, t: EditResult("NEW", "m", "")
    r.stt.text = "shorter"
    r.c.edit_key()
    for _ in range(10):
        r.clock.advance(100)
        r.rec.feed()
    r.c.edit_key()
    r.executor.run_all()  # transcription: queues the edit job
    r.c.dismiss_key()     # Esc while the AI is working
    r.executor.run_all()
    assert r.ins.inserted == []


def test_edit_not_pasted_when_selection_changed():
    r, calls = _rig()
    r.c.selection_still = lambda text: False  # you clicked somewhere else meanwhile
    _edit(r)
    assert calls and r.ins.inserted == []
    assert any(m == "selection changed, text unchanged" for _, _, m in r.ind.calls)
