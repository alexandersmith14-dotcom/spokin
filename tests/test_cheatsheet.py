"""The 'What can I say?' list: built from config, and every spoken example really works."""

import re

from ptt_dictation.cheatsheet import (FIXING, KEYS, LINES, PUNCTUATION, build_groups, filter_groups,
                                      key_label)
from ptt_dictation.config import Config
from ptt_dictation.formatter import Formatter


def fmt():
    return Formatter({}, {}, [], remove_fillers=True, voice_commands=True, drop_phantoms=True)


def quoted(cmd):
    return re.findall(r'"([^"]+)"', cmd.say)


def test_key_labels():
    assert key_label(["ctrl_r"]) == "Right Ctrl"
    assert key_label(["alt", "shift", "v"]) == "Alt+Shift+V"
    assert key_label("esc") == "Esc"


def test_punctuation_examples_work():
    marks = {"comma": ",", "question mark": "?", "exclamation point": "!", "exclamation mark": "!",
             "colon": ":", "semicolon": ";"}
    for c in PUNCTUATION:
        for phrase in quoted(c):
            out = fmt().format(f"hello {phrase} world").text
            assert marks[phrase] in out and phrase not in out.lower(), (phrase, out)


def test_line_examples_work():
    for c in LINES:
        for phrase in quoted(c):
            assert "\n" in fmt().format(f"first {phrase} second").text, phrase


def test_key_examples_are_commands():
    for c in KEYS:
        for phrase in quoted(c):
            r = fmt().format(phrase)
            assert r.keys is not None and r.text == "", (phrase, r)


def test_fixing_examples_work():
    assert fmt().format("scratch that").scratch
    assert fmt().format("delete that").scratch
    assert fmt().format("undo that").scratch
    assert fmt().format("revert").revert
    assert len(FIXING) == 2


def test_enter_example_works():
    assert fmt().format("press enter").press_enter
    assert fmt().format("send it now press enter").press_enter


def test_groups_follow_config():
    cfg = Config(shortcut=["ctrl_r"], trigger_mode="toggle", snippets={"my sig": "Best, A"})
    titles = [g.title for g in build_groups(cfg)]
    assert titles[0] == "Keyboard and mouse" and "Punctuation" in titles and "Your snippets" in titles
    kb = build_groups(cfg)[0].commands
    assert kb[0].say == "Tap Right Ctrl"

    off = Config(voice_commands=False, mouse_button="x1")
    titles = [g.title for g in build_groups(off)]
    assert "Punctuation" not in titles and "Fixing mistakes" not in titles and "Turned off" in titles
    assert any("Mouse" in c.say for c in build_groups(off)[0].commands)


def test_search_filters():
    groups = build_groups(Config())
    hits = filter_groups(groups, "scratch")
    assert [g.title for g in hits] == ["Fixing mistakes"]
    assert filter_groups(groups, "") == groups
    assert filter_groups(groups, "zzzz") == []
