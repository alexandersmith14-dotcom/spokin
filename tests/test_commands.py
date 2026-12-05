"""Build list items 1, 3, 5 (2026-12-05): private clipboard, "scratch that", key commands."""

from __future__ import annotations

import sys

import pytest

from ptt_dictation.config import Config
from ptt_dictation.controller import _still_before_cursor
from ptt_dictation.formatter import Formatter
from ptt_dictation.inserter import ClipboardInserter
from ptt_dictation.keys import KeyCommand, parse_bare, parse_keys

from .conftest import make_rig


def _f(commands: bool = True) -> Formatter:
    return Formatter({}, {}, ["slack.exe"], remove_fillers=True, voice_commands=commands)


def _rig(**fg):
    r = make_rig(**fg)
    r.c.formatter = _f()
    return r


def _say(r, text: str) -> None:
    r.stt.text = text
    r.hold(1000)


# --- 5: key commands: parser ------------------------------------------------------

@pytest.mark.parametrize("words,keys,times", [
    ("tab", ("tab",), 1),
    ("Tab.", ("tab",), 1),
    ("escape", ("esc",), 1),
    ("control S", ("ctrl", "s"), 1),
    ("Ctrl+Shift+T", ("ctrl", "shift", "t"), 1),
    ("ctrl-z", ("ctrl", "z"), 1),
    ("alt F4", ("alt", "f4"), 1),
    ("F5", ("f5",), 1),
    ("f 5", ("f5",), 1),
    ("tab 3 times", ("tab",), 3),
    ("tab three times", ("tab",), 3),
    ("down arrow twice", ("down",), 2),
    ("page down", ("page_down",), 1),
    ("windows d", ("cmd", "d"), 1),
])
def test_parse_keys(words, keys, times):
    assert parse_keys(words) == KeyCommand(keys, times)


@pytest.mark.parametrize("words", [
    "the button", "a", "s", "control", "tab 50 times", "tab 0 times", "the red button then",
])
def test_parse_keys_rejects(words):
    assert parse_keys(words) is None


def test_parse_bare():
    assert parse_bare("Backspace.") == KeyCommand(("backspace",), 1)
    assert parse_bare("backspace 5") == KeyCommand(("backspace",), 5)
    assert parse_bare("Tab twice") == KeyCommand(("tab",), 2)
    assert parse_bare("escape") is None      # only backspace, tab and delete work without "press"
    assert parse_bare("tab the form") is None


# --- 5: key commands: formatter ---------------------------------------------------

def test_whole_utterance_key_command():
    r = _f().format("Press control S.")
    assert r.text == "" and r.keys == KeyCommand(("ctrl", "s"))


def test_trailing_key_command_after_text():
    r = _f().format("Hello there, press tab.")
    assert r.text == "Hello there" and r.keys == KeyCommand(("tab",))


def test_last_press_wins_and_earlier_press_stays_text():
    r = _f().format("Please press the red button then press escape")
    assert r.text == "Please press the red button then" and r.keys == KeyCommand(("esc",))


def test_ordinary_press_is_text():
    r = _f().format("I need to press the button.")
    assert r.text == "I need to press the button." and r.keys is None


def test_press_enter_still_uses_enter_path():
    r = _f().format("Send it. Press enter.")
    assert r.press_enter and r.keys is None
    whole = _f().format("Press enter.")
    assert whole.text == "" and whole.press_enter


def test_key_commands_off_with_voice_commands_off():
    r = _f(commands=False).format("Hello, press tab.")
    assert r.keys is None and "press tab" in r.text


# --- 5: key commands: controller --------------------------------------------------

def test_controller_presses_keys_without_text():
    r = _rig()
    _say(r, "Press tab three times.")
    assert r.ins.inserted == [] and r.ins.keys == [(("tab",), 3)]
    assert r.sound.count == 1


def test_controller_pastes_then_presses_keys():
    r = _rig()
    _say(r, "Dear team, press tab")
    assert r.ins.inserted == [("Dear team", False)] and r.ins.keys == [(("tab",), 1)]


def test_controller_whole_press_enter_now_works():
    # used to say "didn't catch that" because the text was empty
    r = _rig()
    _say(r, "Press enter.")
    assert r.ins.keys == [(("enter",), 1)] and "didn't catch that" not in r.c.notices


def test_controller_refuses_keys_that_are_the_dictation_shortcut():
    r = _rig()
    _say(r, "Press control windows")
    assert r.ins.keys == []


def test_controller_key_failure_is_an_error():
    r = _rig()
    r.ins.keys_ok = False
    _say(r, "Press escape")
    assert any(s.value == "error" for s in r.states())


# --- 3: scratch that --------------------------------------------------------------

def test_scratch_phrases():
    for p in ("Scratch that.", "delete that", "Undo that!", "erase that", "Strike that."):
        assert _f().format(p).scratch, p
    assert not _f().format("Delete that file please").scratch
    assert not _f(commands=False).format("Scratch that.").scratch


def test_scratch_removes_last_dictation():
    r = _rig()
    _say(r, "Hello world.")
    assert r.ins.inserted == [("Hello world.", False)]
    r.fg.before = "Earlier text. Hello world."
    _say(r, "Scratch that.")
    assert r.ins.keys == [(("backspace",), len("Hello world."))]
    assert len(r.ins.inserted) == 1  # nothing pasted for the command itself


def test_scratch_only_once():
    r = _rig()
    _say(r, "Hello world.")
    _say(r, "Scratch that.")
    _say(r, "Scratch that.")
    assert len(r.ins.keys) == 1 and "nothing to scratch" in r.c.notices


def test_scratch_with_nothing_dictated():
    r = _rig()
    _say(r, "Scratch that.")
    assert r.ins.keys == [] and "nothing to scratch" in r.c.notices


def test_scratch_refused_in_another_app():
    r = _rig()
    _say(r, "Hello world.")
    r.fg.app = "chrome.exe"
    _say(r, "Scratch that.")
    assert r.ins.keys == [] and "nothing to scratch here" in r.c.notices


def test_scratch_refused_when_text_changed():
    r = _rig()
    _say(r, "Hello world.")
    r.fg.before = "Hello world. I typed more"
    _say(r, "Scratch that.")
    assert r.ins.keys == [] and "text changed, not scratching" in r.c.notices


def test_scratch_refused_after_enter_was_pressed():
    r = _rig()
    _say(r, "Ship it. Press enter.")
    _say(r, "Scratch that.")
    assert r.ins.keys == [] and "nothing to scratch" in r.c.notices


def test_scratch_refused_after_keys():
    r = _rig()
    _say(r, "Name, press tab")
    r.ins.keys.clear()
    _say(r, "Scratch that.")
    assert r.ins.keys == []


def test_scratch_after_paste_last():
    r = _rig()
    _say(r, "Hello world.")
    r.c.paste_last()
    _say(r, "Scratch that.")
    assert r.ins.keys == [(("backspace",), len("Hello world."))]


def test_still_before_cursor():
    assert _still_before_cursor(" hi there.", "Start. hi there.")
    assert _still_before_cursor("a\nb", "x a\r\nb")
    assert not _still_before_cursor("hi", "hi you")
    long = "word " * 60
    assert _still_before_cursor(long, long[-200:])      # reader only saw the end
    assert not _still_before_cursor(long, "word word")  # short field: the text is gone


# --- 1: private clipboard ---------------------------------------------------------

def test_private_clipboard_default_on():
    assert Config().private_clipboard is True


class _Board:
    def __init__(self):
        self.value = "user's own"

    def get(self):
        return self.value

    def set(self, text):
        self.value = text


class _Keys:
    def __init__(self):
        self.calls = []

    def paste(self):
        self.calls.append("paste")

    def enter(self):
        self.calls.append("enter")

    def type(self, text):
        self.calls.append(("type", text))

    def press_keys(self, keys, times=1):
        if keys == ("boom",):
            raise ValueError("unknown key")
        self.calls.append((tuple(keys), times))


def test_clipboard_inserter_press_keys():
    k = _Keys()
    ins = ClipboardInserter(_Board(), k, later=lambda ms, fn: fn())
    assert ins.press_keys(("ctrl", "s"), 2) and k.calls == [(("ctrl", "s"), 2)]
    assert ins.press_keys(("boom",)) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard")
def test_win_clipboard_marks_text_private():
    import ctypes

    from ptt_dictation.inserter import WinClipboard

    cb = WinClipboard(private=True)
    saved = cb.get()
    try:
        cb.set("ptt private test é中")
        assert cb.get() == "ptt private test é中"
        u = ctypes.windll.user32
        assert u.IsClipboardFormatAvailable(cb.fmt_exclude)
        assert u.IsClipboardFormatAvailable(cb.fmt_history)
        assert u.IsClipboardFormatAvailable(cb.fmt_cloud)
        WinClipboard(private=False).set("ptt public test")
        assert not u.IsClipboardFormatAvailable(cb.fmt_exclude)
    finally:
        WinClipboard(private=True).set(saved)


# --- 4: phantom text Whisper invents on silence -------------------------------------

def _p(**kw) -> Formatter:
    return Formatter({}, {}, [], remove_fillers=True, voice_commands=True, drop_phantoms=True, **kw)


@pytest.mark.parametrize("said", [
    "Thanks for watching!", "Thank you for watching.", "Thank you so much for watching and see you next time!",
    "Thanks for watching, everyone.", "Please subscribe.", "Like and subscribe!",
    "Subscribe to my channel for more videos.", "Subtitles by the Amara.org community",
    "Subtitles created by the Amara.org community", "Transcription by CastingWords", "You", "you.",
])
def test_phantom_whole_dictation_dropped(said):
    assert _p().format(said).text == ""


@pytest.mark.parametrize("said,kept", [
    ("Send the report today. Thanks for watching!", "Send the report today."),
    ("Meet at noon. Like and subscribe!", "Meet at noon."),
    ("Hi. Thanks for watching, everyone.", "Hi."),
    ("Done. Subtitles by John. Please subscribe.", "Done."),
])
def test_phantom_trailing_sentences_dropped(said, kept):
    assert _p().format(said).text == kept


@pytest.mark.parametrize("said", [
    "Thank you.", "Talk soon. Bye.", "Thanks for watching the kids yesterday.",
    "Please subscribe me to the newsletter.", "I translated by hand.", "We use Amara.org at work.",
    "Thanks for watching! I mean it.", "See you next time.", "Thank you, you were great.",
])
def test_real_speech_kept(said):
    assert _p().format(said).text != ""
    assert _p().format(said).text.rstrip(".!") in said


def test_phantoms_off():
    f = Formatter({}, {}, [], drop_phantoms=False)
    assert f.format("Thanks for watching!").text == "Thanks for watching!"


def test_user_ignored_phrases():
    f = Formatter({}, {}, [], ignored_phrases=["Okay, bye now", "MBC News"])
    assert f.format("Okay bye now.").text == ""
    assert f.format("All set. MBC news.").text == "All set."
    assert f.format("Okay bye now, call me later.").text != ""


def test_phantom_only_dictation_pastes_nothing():
    r = make_rig()
    r.c.formatter = _p()
    _say(r, "Thanks for watching!")
    assert r.ins.inserted == [] and "didn't catch that" in r.c.notices


def test_phantom_defaults():
    cfg = Config()
    assert cfg.drop_phantoms is True and cfg.ignored_phrases == []
