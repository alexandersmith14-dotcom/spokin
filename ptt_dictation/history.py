"""Dictation history and recording recovery.

Every recording is streamed to disk while you speak (raw 16-bit PCM in history/audio/<id>.pcm),
so a crash, a cancel or a failed transcription never loses what you said. When a dictation is
pasted its audio is deleted and only the text is kept; when it is not, the audio stays so the
history window can transcribe it later. Entries live in history/history.jsonl, newest last.
Everything is local and pruned after `keep_days`.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import numpy as np

log = logging.getLogger(__name__)

# outcomes
PASTED = "pasted"
PASTE_FAILED = "paste failed"
CANCELLED = "cancelled"
FAILED = "failed"
NO_TEXT = "no text"
INTERRUPTED = "interrupted"
RECOVERED = "transcribed later"
BETTER = "better model"
REVERTED = "reverted"


@dataclass
class Entry:
    id: str
    time: float          # epoch seconds when recording started
    app: Optional[str]
    status: str
    text: str = ""
    seconds: float = 0.0
    audio: bool = False  # True while the recording is kept on disk
    raw: str = ""        # what Whisper heard, before cleanup (fillers, commands, dictionary)

    @property
    def can_transcribe(self) -> bool:
        return self.audio


class History:
    def __init__(self, folder: Path, sample_rate: int = 16000, keep_days: int = 7,
                 max_items: int = 200, min_seconds: float = 1.0, clock=time.time,
                 max_audio: int = 50):
        self.folder = folder
        self.audio_dir = folder / "audio"
        self.path = folder / "history.jsonl"
        self.sample_rate = sample_rate
        self.keep_days = keep_days
        self.max_items = max_items
        self.min_seconds = min_seconds
        self.max_audio = max_audio  # newest recordings kept on disk; older ones keep text only
        self.clock = clock
        self._lock = threading.RLock()
        self._open: dict[str, tuple[object, float, Optional[str], int]] = {}  # id -> (file, t0, app, frames)
        self.audio_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- recording

    def _pcm(self, sid: str) -> Path:
        return self.audio_dir / f"{sid}.pcm"

    def _meta(self, sid: str) -> Path:
        return self.audio_dir / f"{sid}.json"

    def begin(self, sid: str, app: Optional[str]) -> None:
        with self._lock:
            try:
                t0 = self.clock()
                self._meta(sid).write_text(json.dumps({"time": t0, "app": app}), encoding="utf-8")
                f = open(self._pcm(sid), "wb")
                self._open[sid] = (f, t0, app, 0)
            except OSError:
                log.exception("[%s] could not start saving the recording", sid)

    def add_audio(self, sid: str, samples: np.ndarray) -> None:
        with self._lock:
            rec = self._open.get(sid)
            if rec is None:
                return
            f, t0, app, frames = rec
            try:
                pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
                f.write(pcm.tobytes())
                f.flush()  # on disk at once, so a crash keeps it
                self._open[sid] = (f, t0, app, frames + len(pcm))
            except (OSError, ValueError):
                log.exception("[%s] could not save audio", sid)

    def is_open(self, sid: Optional[str]) -> bool:
        return sid is not None and sid in self._open

    def finish(self, sid: str, status: str, text: str = "", app: Optional[str] = None,
               keep_audio: bool = False, record: bool = True, raw: str = "") -> Optional[Entry]:
        """Close the recording and add a history entry. record=False (commands like
        "scratch that") or a recording shorter than min_seconds leaves no trace."""
        with self._lock:
            rec = self._open.pop(sid, None)
            if rec is None:
                return None
            f, t0, start_app, frames = rec
            try:
                f.close()
            except OSError:
                pass
            seconds = frames / self.sample_rate
            if not record or (seconds < self.min_seconds and not text):
                self._remove_audio(sid)
                return None
            if not keep_audio:
                self._remove_audio(sid)
            else:
                self._meta(sid).unlink(missing_ok=True)  # the entry now holds the details
            entry = Entry(sid, t0, app or start_app, status, text, round(seconds, 1), keep_audio,
                          raw if raw != text else "")
            self._append(entry)
            if keep_audio:
                self._trim_audio()
            return entry

    def _trim_audio(self) -> None:
        """Keep only the newest max_audio recordings; older entries keep their text."""
        with_audio = [e for e in sorted(self._read(), key=lambda e: e.time, reverse=True) if e.audio]
        old = with_audio[self.max_audio:]
        if not old:
            return
        old_ids = {e.id for e in old}
        for sid in old_ids:
            self._remove_audio(sid)
        entries = self._read()
        for e in entries:
            if e.id in old_ids:
                e.audio = False
        self._write_all(sorted(entries, key=lambda e: e.time))

    # --------------------------------------------------------------- storage

    def _remove_audio(self, sid: str) -> None:
        for p in (self._pcm(sid), self._meta(sid)):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                log.warning("[%s] could not delete %s", sid, p.name)

    def _append(self, entry: Entry) -> None:
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(entry)) + "\n")
        except OSError:
            log.exception("could not write history")

    def _read(self) -> list[Entry]:
        if not self.path.exists():
            return []
        out: dict[str, Entry] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
                out[d["id"]] = Entry(**{k: d[k] for k in Entry.__dataclass_fields__ if k in d})
            except (ValueError, KeyError, TypeError):
                continue  # a torn last line after a crash
        return list(out.values())

    def _write_all(self, entries: list[Entry]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(asdict(e)) + "\n" for e in entries), encoding="utf-8")
        tmp.replace(self.path)

    def entries(self) -> list[Entry]:
        """Newest first."""
        with self._lock:
            return sorted(self._read(), key=lambda e: e.time, reverse=True)

    def get(self, sid: str) -> Optional[Entry]:
        return next((e for e in self.entries() if e.id == sid), None)

    def update(self, sid: str, **changes) -> None:
        with self._lock:
            entries = self._read()
            for e in entries:
                if e.id == sid:
                    for k, v in changes.items():
                        setattr(e, k, v)
            self._write_all(entries)

    def delete(self, sid: str) -> None:
        with self._lock:
            self._write_all([e for e in self._read() if e.id != sid])
            self._remove_audio(sid)

    def clear(self) -> None:
        with self._lock:
            for e in self._read():
                self._remove_audio(e.id)
            self._write_all([])

    def load_audio(self, sid: str) -> Optional[np.ndarray]:
        p = self._pcm(sid)
        if not p.exists():
            return None
        data = np.frombuffer(p.read_bytes(), dtype="<i2")
        return (data.astype(np.float32) / 32767.0)

    def discard_audio(self, sid: str) -> None:
        """Keep the text, drop the recording (after it was transcribed later)."""
        with self._lock:
            self._remove_audio(sid)
            self.update(sid, audio=False)

    # ------------------------------------------------------ startup chores

    def recover(self) -> int:
        """Recordings left on disk by a crash become 'interrupted' entries. Returns how many."""
        with self._lock:
            known = {e.id for e in self._read()}
            found = 0
            for pcm in self.audio_dir.glob("*.pcm"):
                sid = pcm.stem
                if sid in known or sid in self._open:
                    continue
                meta = {}
                try:
                    meta = json.loads(self._meta(sid).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    pass
                seconds = pcm.stat().st_size / 2 / self.sample_rate
                if seconds < self.min_seconds:
                    self._remove_audio(sid)
                    continue
                self._meta(sid).unlink(missing_ok=True)
                self._append(Entry(sid, meta.get("time", pcm.stat().st_mtime), meta.get("app"),
                                   INTERRUPTED, "", round(seconds, 1), True))
                found += 1
            if found:
                log.warning("recovered %d interrupted recording(s)", found)
            return found

    def prune(self) -> None:
        """Drop entries (and their audio) older than keep_days, and beyond max_items."""
        with self._lock:
            cutoff = self.clock() - self.keep_days * 86400
            entries = sorted(self._read(), key=lambda e: e.time, reverse=True)
            keep = [e for e in entries if e.time >= cutoff][: self.max_items]
            kept_ids = {e.id for e in keep}
            for e in entries:
                if e.id not in kept_ids:
                    self._remove_audio(e.id)
            if len(keep) != len(entries):
                self._write_all(sorted(keep, key=lambda e: e.time))
            # stray audio files nobody refers to (and not being recorded)
            for p in self.audio_dir.glob("*"):
                if p.stem not in kept_ids and p.stem not in self._open and p.suffix in (".pcm", ".json"):
                    try:
                        if p.stat().st_mtime < cutoff:
                            p.unlink()
                    except OSError:
                        pass
