"""Auto-learn (item 26): notice when you fix a word we just pasted, and offer it for the word list.

After a paste, a watcher re-reads the text around the cursor in the same app every couple of
seconds for about a minute. When the text has stopped changing, it lines up what we pasted
with what is there now. A changed word that looks like a name or term ("Centrix" fixed to
"Zentrix", "ofac" to "OFAC") becomes a suggestion; the app asks before adding anything.

Only suggestions that look like names or terms are made: the new spelling must contain a
capital letter or a digit (a plain lowercase edit is a wording change, not vocabulary) and
must look like the old one (a different word entirely is a rewrite, not a mishearing).
Password fields are never read (the field reader refuses them).
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

_WORD = re.compile(r"[^\W_](?:[\w'’\-]*[^\W_])?")
_CONTEXT_WORDS = 6        # words before the paste used to find it again
_MAX_PHRASE = 3           # longest correction, in words
_MIN_SIMILAR = 0.6        # how alike old and new must be (0..1)


@dataclass(frozen=True)
class Correction:
    old: str  # what we pasted
    new: str  # what you changed it to: the suggestion


def words(text: str) -> list[str]:
    return _WORD.findall(text or "")


def _similar(a: str, b: str) -> float:
    a, b = a.lower().replace(" ", ""), b.lower().replace(" ", "")
    return difflib.SequenceMatcher(None, a, b).ratio()


def worth_learning(old: str, new: str) -> bool:
    """Does this edit look like a misheard name or term (worth adding to the word list)?"""
    if not (2 <= len(new) <= 40) or len(new.split()) > _MAX_PHRASE:
        return False
    if not any(c.isupper() or c.isdigit() for c in new):
        return False  # plain lowercase edit: wording, not vocabulary
    if old.lower() == new.lower():
        # case-only fix: only capitals inside a word count ("OFAC", "FinCEN", "iPhone"),
        # not a capital at the start (that is just the start of a sentence)
        return any(c.isupper() for w in new.split() for c in w[1:]) or any(c.isdigit() for c in new)
    return _similar(old, new) >= _MIN_SIMILAR


def find_corrections(pasted: str, field_text: str, before: str = "") -> list[Correction]:
    """Edits made to `pasted` inside `field_text` (the text around the cursor now).
    `before` is what was in front of the cursor when we pasted; its last words help find a
    short paste again."""
    context = words(before)[-_CONTEXT_WORDS:]
    ours = words(pasted)
    if not ours:
        return []
    a = context + ours
    start = len(context)
    b = words(field_text)
    sm = difflib.SequenceMatcher(None, [w.lower() for w in a], [w.lower() for w in b], autojunk=False)
    ops = sm.get_opcodes()
    # Is our paste still there? Count our words that lined up unchanged (ignoring case).
    kept = sum(max(0, min(i2, len(a)) - max(i1, start)) for tag, i1, i2, _, _ in ops if tag == "equal")
    changed_ok = len(ours) <= 3 or kept >= len(ours) / 2
    if not changed_ok:
        return []
    found: list[Correction] = []
    for n, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                if i >= start and a[i] != b[j]:  # same word, different capitals
                    found.append(Correction(a[i], b[j]))
            continue
        if tag != "replace" or i1 < start:
            continue
        if i2 - i1 > _MAX_PHRASE or j2 - j1 > _MAX_PHRASE:
            continue
        # anchored: unchanged text right before or right after it
        prev_eq = n > 0 and ops[n - 1][0] == "equal"
        next_eq = n + 1 < len(ops) and ops[n + 1][0] == "equal"
        if not (prev_eq or next_eq):
            continue
        found.append(Correction(" ".join(a[i1:i2]), " ".join(b[j1:j2])))
    return [c for c in found if worth_learning(c.old, c.new)]


@dataclass
class _Watch:
    pasted: str
    before: str
    app: Optional[str]
    until: float
    last_text: Optional[str] = None
    checked_text: Optional[str] = None
    lost: int = 0


class CorrectionWatcher:
    """Watches the last paste for corrections and reports new ones through `on_found`.

    read_field() -> text around the cursor, or None if it can't be read
    app_name() -> the foreground app (we only look while you're still in the same app)
    known() -> words already in the word list or already declined (never suggested again)
    """

    def __init__(self, read_field: Callable[[], Optional[str]], app_name: Callable[[], Optional[str]],
                 on_found: Callable[[Correction], None], known: Callable[[], Iterable[str]],
                 poll_s: float = 2.0, watch_s: float = 60.0, clock: Callable[[], float] = time.monotonic,
                 background: bool = True):
        self.read_field = read_field
        self.app_name = app_name
        self.on_found = on_found
        self.known = known
        self.poll_s = poll_s
        self.watch_s = watch_s
        self.clock = clock
        self.background = background  # False in tests: call poll_once() yourself
        self._watch: Optional[_Watch] = None
        self._offered: set[str] = set()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def watch(self, pasted: str, before: Optional[str], app: Optional[str]) -> None:
        """Start watching a new paste (replaces any earlier one)."""
        if not pasted.strip() or not app:
            return
        with self._lock:
            self._watch = _Watch(pasted, before or "", app, self.clock() + self.watch_s)
        if self.background and self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="auto-learn")
            self._thread.start()
        self._wake.set()

    def stop(self) -> None:
        """Stop watching (a new dictation started, or the paste was scratched)."""
        with self._lock:
            self._watch = None

    @property
    def watching(self) -> bool:
        return self._watch is not None

    def poll_once(self) -> list[Correction]:
        """One look at the field. Returns the corrections it reported."""
        with self._lock:
            w = self._watch
        if w is None:
            return []
        if self.clock() > w.until:
            self.stop()
            return []
        try:
            if self.app_name() != w.app:
                return []  # you're somewhere else; maybe you'll come back
            text = self.read_field()
        except Exception as e:
            log.debug("auto-learn read failed: %s", e)
            return []
        if text is None:
            return []
        if text != w.last_text:
            w.last_text = text  # still typing: wait until it stops changing
            return []
        if text == w.checked_text:
            return []
        w.checked_text = text
        if not find_corrections(w.pasted, text, w.before) and not _still_there(w.pasted, text):
            w.lost += 1
            if w.lost >= 1:  # the paste is gone (deleted, or you moved far away)
                self.stop()
            return []
        w.lost = 0
        known = {k.lower() for k in self.known()}
        new = []
        for c in find_corrections(w.pasted, text, w.before):
            key = c.new.lower()
            if key in known or key in self._offered:
                continue
            self._offered.add(key)
            new.append(c)
        for c in new:
            log.info("auto-learn: suggesting a word for the word list")
            try:
                self.on_found(c)
            except Exception:
                log.exception("auto-learn: showing the suggestion failed")
        return new

    def _loop(self) -> None:
        while True:
            if self._watch is None:
                self._wake.wait()
                self._wake.clear()
                continue
            time.sleep(self.poll_s)
            self.poll_once()


def _still_there(pasted: str, text: str) -> bool:
    ours = [w.lower() for w in words(pasted)]
    theirs = [w.lower() for w in words(text)]
    if not ours:
        return False
    sm = difflib.SequenceMatcher(None, ours, theirs, autojunk=False)
    kept = sum(size for _, _, size in sm.get_matching_blocks())
    return kept >= max(1, len(ours) // 2)
