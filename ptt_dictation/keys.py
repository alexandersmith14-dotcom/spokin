"""Spoken key commands: "press tab", "press control shift t", "backspace 5", "press tab 3 times".

parse_keys() turns the words after "press" into a KeyCommand, or None when the words are not
a key we know (so ordinary speech like "press the button" stays text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

MAX_TIMES = 20

MODIFIERS = {"control": "ctrl", "ctrl": "ctrl", "controls": "ctrl", "shift": "shift", "alt": "alt",
             "windows": "cmd", "window": "cmd", "win": "cmd"}

# spoken name (one or two words) -> canonical key name
_KEYS = {
    "enter": "enter", "return": "enter", "tab": "tab", "escape": "esc", "esc": "esc",
    "space": "space", "spacebar": "space", "space bar": "space",
    "backspace": "backspace", "back space": "backspace", "delete": "delete", "del": "delete",
    "insert": "insert", "home": "home", "end": "end",
    "page up": "page_up", "pageup": "page_up", "page down": "page_down", "pagedown": "page_down",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "up arrow": "up", "down arrow": "down", "left arrow": "left", "right arrow": "right",
    "arrow up": "up", "arrow down": "down", "arrow left": "left", "arrow right": "right",
    "escape key": "esc", "enter key": "enter", "tab key": "tab",
}
_KEYS.update({f"f{i}": f"f{i}" for i in range(1, 13)})
_KEYS.update({f"f {i}": f"f{i}" for i in range(1, 13)})

_NUMBER_WORDS = {"once": 1, "twice": 2, "one": 1, "two": 2, "to": 2, "too": 2, "three": 3, "four": 4,
                 "for": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
                 "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}

# keys that may be said on their own, without "press" (whole utterance only)
BARE_KEYS = {"backspace", "tab", "delete"}


@dataclass(frozen=True)
class KeyCommand:
    keys: tuple[str, ...]  # modifiers first, then the key, e.g. ("ctrl", "shift", "t")
    times: int = 1

    @property
    def is_plain_enter(self) -> bool:
        return self.keys == ("enter",) and self.times == 1


def tokens(phrase: str) -> list[str]:
    """Lowercase words with +, - and punctuation removed: "Ctrl+Shift-T." -> ["ctrl", "shift", "t"]."""
    phrase = re.sub(r"[+\-_/]", " ", phrase.lower())
    phrase = re.sub(r"[^\w\s]", " ", phrase)
    return phrase.split()


def _number(word: str) -> Optional[int]:
    if word.isdigit():
        return int(word)
    return _NUMBER_WORDS.get(word)


def _take_count(words: list[str]) -> tuple[list[str], Optional[int]]:
    """Strip a trailing count: "3 times", "times 3", "twice", "5". Returns (rest, count or None)."""
    if len(words) >= 2 and words[-1] in ("times", "time") and _number(words[-2]) is not None:
        return words[:-2], _number(words[-2])
    if len(words) >= 2 and words[-2] in ("times", "x") and _number(words[-1]) is not None:
        return words[:-2], _number(words[-1])
    if words and words[-1] in ("once", "twice"):
        return words[:-1], _number(words[-1])
    if len(words) >= 2 and words[-1].isdigit():
        return words[:-1], int(words[-1])
    return words, None


def parse_keys(phrase: str) -> Optional[KeyCommand]:
    """Parse the words after "press". None if they are not exactly one key combination."""
    all_words = tokens(phrase)
    words, count = _take_count(all_words)
    found = _combo(words, count)
    if found is None and count is not None:
        found = _combo(all_words, None)  # "f 5" is F5, not "f" five times
    return found


def _combo(words: list[str], count: Optional[int]) -> Optional[KeyCommand]:
    words = list(words)
    mods: list[str] = []
    while words and words[0] in MODIFIERS:
        m = MODIFIERS[words.pop(0)]
        if m not in mods:
            mods.append(m)
    if not words:
        return None
    joined = " ".join(words)
    if joined in _KEYS:
        key = _KEYS[joined]
    elif len(words) == 1 and len(joined) == 1 and joined.isalnum() and mods:
        key = joined  # a letter or digit, only together with a modifier ("control s")
    else:
        return None
    times = count if count is not None else 1
    if not 1 <= times <= MAX_TIMES:
        return None
    return KeyCommand(tuple(mods) + (key,), times)


def parse_bare(utterance: str) -> Optional[KeyCommand]:
    """A whole utterance that is a key on its own: "backspace", "backspace 5", "tab twice"."""
    words, count = _take_count(tokens(utterance))
    joined = " ".join(words)
    key = _KEYS.get(joined)
    if key not in BARE_KEYS:
        return None
    times = count if count is not None else 1
    if not 1 <= times <= MAX_TIMES:
        return None
    return KeyCommand((key,), times)
