"""Turn a raw transcript into the final text to insert (spec 4.5, R28 to R32).

Each step is isolated: if one raises, it is logged and the text passes through unchanged.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable, Optional

from .keys import KeyCommand, parse_bare, parse_keys

log = logging.getLogger(__name__)

_PRESS_ENTER = re.compile(r"[\s,.;:!?-]*\bpress enter\b[\s.!?]*$", re.IGNORECASE)
_SENTENCE_END = (".", "!", "?", "\n")

# Whole utterance that takes back the last dictation.
SCRATCH_PHRASES = {"scratch that", "delete that", "undo that", "erase that", "strike that"}
# Whole utterance that swaps the last dictation for exactly what Whisper heard (no cleanup).
REVERT_PHRASES = {"revert", "revert that", "revert it"}
# "press ..." on its own, or at the end of a dictation; the words after it go to parse_keys.
_WHOLE_PRESS = re.compile(r"^\s*press\s+(?P<keys>.+?)[\s.!?]*$", re.IGNORECASE | re.DOTALL)
_TRAILING_PRESS = re.compile(r"^(?P<text>.*)[\s,.;:!?-]*\bpress\s+(?P<keys>[^\n]{1,40}?)[\s.!?]*$",
                             re.IGNORECASE | re.DOTALL)

# Filler sounds Whisper sometimes writes out. "ah" and "er" are left alone: they can be real words.
_FILLER = re.compile(r"(?<![\w'])(?:u+m+|u+h+m*|e+r+m+|h+m+|m{2,})(?![\w'])[,.]?", re.IGNORECASE)
# The same word twice in a row ("the the"), except pairs that are often meant ("had had").
_REPEAT = re.compile(r"\b(\w+)(?:,?\s+\1\b)+", re.IGNORECASE)
_KEEP_REPEATS = {"had", "that", "very", "really", "no", "yes", "bye", "so", "you", "is"}

# Spoken commands said mid-sentence. Whisper often wraps them in its own commas.
_NEWLINE_CMDS = [
    (re.compile(r"[\s,.;:]*\bnew paragraph\b[\s,.;:]*", re.IGNORECASE), "\n\n"),
    (re.compile(r"[\s,.;:]*\bnew line\b[\s,.;:]*", re.IGNORECASE), "\n"),
]
_PUNCT_CMDS = [
    (re.compile(r"[\s,.]*\bquestion mark\b[,.?]?", re.IGNORECASE), "?"),
    (re.compile(r"[\s,.]*\bexclamation (?:point|mark)\b[,.!]?", re.IGNORECASE), "!"),
    (re.compile(r"[\s,.]*\bsemicolon\b[,.;]?", re.IGNORECASE), ";"),
    (re.compile(r"[\s,.]*\bcolon\b[,.:]?", re.IGNORECASE), ":"),
    (re.compile(r"[\s,.]*\bcomma\b[,.]?", re.IGNORECASE), ","),
]
# Phantom text: lines Whisper invents on silence or noise, learned from video subtitles.
# Dropped when a whole sentence matches, at the end of a dictation or as all of it.
_PHANTOM_SENTENCES = [re.compile(p) for p in (
    r"(?:thanks|thank you)(?: (?:so|very) much)? for watching(?: (?:everyone|guys|and (?:see you|goodbye|bye|"
    r"don ?t forget|please|like|subscribe)\b.*))?",
    r"(?:please |don ?t forget to |and )?(?:like(?: comment)?(?: share)? and )?subscribe"
    r"(?: to (?:my|our|the) channel)?(?: (?:for more(?: videos)?|and hit the bell.*))?",
    r"(?:subtitles?|captions?|closed captions?|transcription|transcript|translation|subtitled|captioned|"
    r"transcribed|translated) (?:created |provided |done )?by .*",
    r".*\bamara org community\b.*",
    r"see you (?:in|on) the next (?:video|episode)",
    r"i ll see you in the next (?:video|one)",
)]
# Only dropped when they are the whole dictation: real words at other times.
_PHANTOM_WHOLE = {"you", ""}
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

_PUNCT_RUN = re.compile(r"[.,;:!?]{2,}")
_PUNCT = ".,!?;:"


def _phrase_key(s: str) -> str:
    """Lowercase words only: "Thanks for watching!" -> "thanks for watching"."""
    return " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())


def _normalize(s: str) -> str:
    return re.sub(r"[^\w\s]", "", s).strip().lower()


@dataclass
class FormatResult:
    text: str
    press_enter: bool = False
    snippet: bool = False
    keys: Optional[KeyCommand] = None  # keys to press after the text (or instead of it)
    scratch: bool = False              # "scratch that": remove the last dictation
    revert: bool = False               # "revert": replace the last dictation with the raw words


class Formatter:
    def __init__(self, snippets: dict[str, str], dictionary: dict[str, str], messaging_apps: list[str],
                 remove_fillers: bool = False, voice_commands: bool = False,
                 drop_phantoms: bool = False, ignored_phrases: Optional[list[str]] = None):
        self.snippets = {_normalize(k): v for k, v in snippets.items()}
        self.dictionary = dictionary
        self.messaging_apps = {a.lower() for a in messaging_apps}
        self.remove_fillers = remove_fillers
        self.voice_commands = voice_commands
        self.drop_phantoms = drop_phantoms
        self.ignored = {_phrase_key(p) for p in (ignored_phrases or []) if _phrase_key(p)}

    def format(self, raw: str, app_name: Optional[str] = None,
               text_before_cursor: Optional[str] = None, language: Optional[str] = None) -> FormatResult:
        """language: what was heard ("en", "pt"); None = unknown, treated as English."""
        english = language is None or language.lower().startswith("en")
        text = raw.strip()
        if self.drop_phantoms or self.ignored:
            try:
                text = self._drop_phantoms(text)
            except Exception:
                log.exception("format step phantoms failed; passing text through")
            if not text:
                return FormatResult("")

        # R28: whole utterance is a snippet trigger
        expansion = self.snippets.get(_normalize(text))
        if expansion is not None:
            return FormatResult(expansion, snippet=True)

        if self.voice_commands:
            whole = self._whole_command(text)
            if whole is not None:
                return whole

        press_enter = False
        keys: Optional[KeyCommand] = None

        def step(name: str, fn: Callable[[str], str]) -> None:
            nonlocal text
            try:
                text = fn(text)
            except Exception:
                log.exception("format step %s failed; passing text through", name)

        def strip_enter(t: str) -> str:  # R32
            nonlocal press_enter
            stripped = _PRESS_ENTER.sub("", t)
            if stripped != t:
                press_enter = True
            return stripped.rstrip(" ,;:-")

        def strip_keys(t: str) -> str:
            nonlocal keys
            m = _TRAILING_PRESS.match(t)
            if not m:
                return t
            cmd = parse_keys(m.group("keys"))
            if cmd is None:
                return t
            keys = cmd
            return m.group("text").rstrip(" ,;:-")

        step("press_enter", strip_enter)
        if self.voice_commands and not press_enter:
            step("press_keys", strip_keys)
        if self.voice_commands:
            step("commands", self._commands)
        if self.remove_fillers and english:  # "um" is a word in Portuguese, "er" in German
            step("fillers", self._fillers)
        step("dictionary", self._dictionary)
        step("context", lambda t: self._context(t, text_before_cursor))
        step("messaging", lambda t: self._messaging(t, app_name))
        return FormatResult(text, press_enter=press_enter, keys=keys)

    def _is_phantom(self, sentence: str) -> bool:
        key = _phrase_key(sentence)
        if key in self.ignored:
            return True
        return self.drop_phantoms and any(p.fullmatch(key) for p in _PHANTOM_SENTENCES)

    def _drop_phantoms(self, text: str) -> str:
        """Remove sentences Whisper made up, from the end backwards; the whole text if it is one."""
        if self.drop_phantoms and _phrase_key(text) in _PHANTOM_WHOLE:
            return ""
        parts = _SENTENCE_SPLIT.split(text)
        dropped = 0
        while parts and self._is_phantom(parts[-1]):
            parts.pop()
            dropped += 1
        if dropped:
            log.info("dropped %d phantom sentence(s)", dropped)  # never log the text itself
        return " ".join(parts).strip()

    @staticmethod
    def _whole_command(text: str) -> Optional[FormatResult]:
        """The whole utterance is a command, not text: "scratch that", "press tab", "backspace 5"."""
        if _normalize(text) in SCRATCH_PHRASES:
            return FormatResult("", scratch=True)
        if _normalize(text) in REVERT_PHRASES:
            return FormatResult("", revert=True)
        m = _WHOLE_PRESS.match(text)
        cmd = parse_keys(m.group("keys")) if m else parse_bare(text)
        if cmd is None:
            return None
        if cmd.is_plain_enter:
            return FormatResult("", press_enter=True)
        return FormatResult("", keys=cmd)

    @staticmethod
    def _tidy(text: str) -> str:
        """Fix spacing and punctuation left behind after removing or replacing words."""
        def collapse(m: re.Match) -> str:
            run = m.group(0)
            for strong in "?!":
                if strong in run:
                    return strong
            return run[-1]

        text = _PUNCT_RUN.sub(collapse, text)
        text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)            # no space before punctuation
        text = re.sub(r"([,;:!?])(?=[^\s\d.,;:!?])", r"\1 ", text)  # one space after it
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)                # no spaces around line breaks
        text = re.sub(r"^[ \t,;:]+", "", text)                      # nothing dangling at the start
        # capital letter after a sentence end or a new paragraph
        text = re.sub(r"([.!?][ \t]+|\n\n)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)
        return text.rstrip(" \t,;:")

    def _fillers(self, text: str) -> str:
        """Drop um/uh/hmm and accidental repeats ("the the")."""
        was_capital = text[:1].isupper()
        out = _FILLER.sub("", text)

        def dedupe(m: re.Match) -> str:
            word = m.group(1)
            return m.group(0) if word.lower() in _KEEP_REPEATS else word

        out = self._tidy(_REPEAT.sub(dedupe, out))
        if was_capital and out[:1].islower():
            out = out[0].upper() + out[1:]
        return out

    def _commands(self, text: str) -> str:
        """Spoken punctuation and line breaks: "comma", "question mark", "new line", ..."""
        for pattern, repl in _PUNCT_CMDS + _NEWLINE_CMDS:
            text = pattern.sub(repl, text)
        return self._tidy(text)

    def _dictionary(self, text: str) -> str:  # R29
        for heard, preferred in self.dictionary.items():
            text = re.sub(rf"\b{re.escape(heard)}\b", preferred, text, flags=re.IGNORECASE)
        return text

    @staticmethod
    def _context(text: str, before: Optional[str]) -> str:  # R30
        if not before or not text:
            return text
        tail = before.rstrip(" \t")
        mid_sentence = bool(tail) and not tail.endswith(_SENTENCE_END)
        if mid_sentence:
            first = text.split(" ", 1)[0]
            # keep "I", "I'm" and acronyms like "API"
            if not (first == "I" or first.startswith("I'") or (len(first) > 1 and first.isupper())):
                text = text[0].lower() + text[1:]
        # avoid doubled punctuation: "hello." + ". world"
        if tail and tail[-1] in _PUNCT and text[0] == tail[-1]:
            text = text[1:].lstrip()
        # leading space only when the previous char is not whitespace or an opening bracket
        if before and not before[-1].isspace() and before[-1] not in "([{\"'" and text and text[0] not in _PUNCT:
            text = " " + text
        return text

    def _messaging(self, text: str, app: Optional[str]) -> str:  # R31
        if app and app.lower() in self.messaging_apps and text.endswith(".") and not text.endswith(".."):
            return text[:-1]
        return text
