"""Accuracy benchmark: record a fixed set of sentences in your real setting, then measure the word
error rate (WER) of any transcription setup on exactly those recordings.

    python -m ptt_dictation.benchmark record          # window: read each sentence aloud
    python -m ptt_dictation.benchmark score           # newest session, local model from config
    python -m ptt_dictation.benchmark score --engine medium
    python -m ptt_dictation.benchmark score --engine cloud
    python -m ptt_dictation.benchmark list

Recordings stay on this PC in %APPDATA%/ptt-dictation/benchmark/<session>/ (16 kHz WAV files
plus session.json). Because the reference text is known, every change (noise cleanup, a
different model, the cloud) is measured on the same audio and kept only if WER goes down.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .mic_test import word_errors

log = logging.getLogger(__name__)

SENTENCES = [
    "Please send the quarterly compliance report to Sarah by Friday at three.",
    "The customer due diligence file is missing a beneficial ownership certification.",
    "Can you move our meeting with the audit committee to next Tuesday afternoon?",
    "FinCEN published a new advisory on elder financial exploitation this week.",
    "I'll call you back after lunch, probably around one thirty.",
    "The suspicious activity report was filed within thirty days of detection.",
    "Let's grab coffee tomorrow morning before the board presentation.",
    "Our transaction monitoring alerts dropped by twelve percent last quarter.",
    "Thanks, that works for me. See you then.",
    "Zentrix tracks sanctions updates from OFAC and the UK every day.",
    "Remind me to renew the car lease paperwork before the end of the month.",
    "The examiner asked for our risk assessment and the last two independent tests.",
    "Could you double check the wire transfer limits for the Miami branch?",
    "Yes.",
    "Honestly, I think the new policy is clearer, but the training still needs work.",
]

_NUMBERS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_NUMBERS.update({"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
                 "eighty": "80", "ninety": "90", "hundred": "100"})


def normalize(text: str) -> str:
    """Make equal what a reader would call equal: "three" = "3", "12%" = "twelve percent",
    "1:30" = "one thirty", case and punctuation ignored."""
    t = text.lower().replace("%", " percent").replace("per cent", "percent").replace("o'clock", "")
    t = re.sub(r"(\d):(\d)", r"\1 \2", t)
    t = re.sub(r"[^\w\s']", " ", t).replace("'", "")
    return " ".join(_NUMBERS.get(w, w) for w in t.split())


def default_root() -> Path:
    from .config import default_config_dir

    return default_config_dir() / "benchmark"


def save_wav(path: Path, audio: np.ndarray, sample_rate: int = 16000) -> None:
    from .cloud import wav_bytes

    path.write_bytes(wav_bytes(audio, sample_rate))


def load_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.astype(np.float32) / 32767.0, sr


# ----------------------------------------------------------------- scoring


@dataclass
class Result:
    index: int
    reference: str
    heard: str
    edits: int
    words: int
    seconds: float  # transcription time


def score_session(folder: Path, transcribe: Callable[[np.ndarray, int], str],
                  pre: Optional[Callable[[np.ndarray, int], np.ndarray]] = None) -> list[Result]:
    """Transcribe every recording in a session and count word errors against its sentence.
    pre: optional audio processing to test (noise cleanup and the like)."""
    meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    out = []
    for i, ref in enumerate(meta["sentences"]):
        wav = folder / f"{i + 1:02d}.wav"
        if not wav.exists():
            continue
        audio, sr = load_wav(wav)
        if pre is not None:
            audio = pre(audio, sr)
        t0 = time.perf_counter()
        heard = transcribe(audio, sr) or ""
        dt = time.perf_counter() - t0
        edits, n = word_errors(normalize(ref), normalize(heard))
        out.append(Result(i + 1, ref, heard.strip(), edits, n, dt))
    return out


def wer(results: list[Result]) -> float:
    words = sum(r.words for r in results)
    return sum(r.edits for r in results) / words if words else 0.0


def sessions(root: Optional[Path] = None) -> list[Path]:
    root = root or default_root()
    if not root.exists():
        return []
    return sorted((p for p in root.iterdir() if (p / "session.json").exists()), key=lambda p: p.name)


# ---------------------------------------------------------------- recording


def record_window(root_dir: Optional[Path] = None) -> None:
    import tkinter as tk
    from tkinter import ttk

    from . import mics
    from .mic_test import Probe

    root_dir = root_dir or default_root()
    tk_root = tk.Tk()
    tk_root.title("Dictation benchmark: read each sentence")
    tk_root.attributes("-topmost", True)
    frm = ttk.Frame(tk_root, padding=16)
    frm.pack(fill="both", expand=True)

    connected = mics.list_mics()
    choices = [mics.DEFAULT_NAME] + connected
    mic_var = tk.StringVar(value=choices[0])
    top = ttk.Frame(frm)
    top.pack(fill="x")
    ttk.Label(top, text="Microphone").pack(side="left")
    mic_box = ttk.Combobox(top, textvariable=mic_var, values=choices, state="readonly", width=48)
    mic_box.pack(side="left", padx=8)
    ttk.Label(frm, foreground="#555", justify="left", wraplength=620,
              text="Read each sentence in your normal voice, where you usually dictate, with the usual "
                   "noise around you. Press Space (or the button) to start, and again when done. "
                   "Do one full set per microphone.").pack(anchor="w", pady=(10, 6))
    progress_var = tk.StringVar()
    ttk.Label(frm, textvariable=progress_var, foreground="#555").pack(anchor="w")
    sentence_var = tk.StringVar()
    ttk.Label(frm, textvariable=sentence_var, font=("Segoe UI", 16), wraplength=620, justify="left").pack(
        anchor="w", pady=(6, 12), fill="x")
    meter = ttk.Progressbar(frm, length=620, maximum=100)
    meter.pack(anchor="w")
    status_var = tk.StringVar()
    ttk.Label(frm, textvariable=status_var, foreground="#555").pack(anchor="w", pady=(6, 0))
    bf = ttk.Frame(frm)
    bf.pack(fill="x", pady=(12, 0))

    state = {"i": 0, "probe": None, "folder": None}

    def folder() -> Path:
        if state["folder"] is None:
            name = time.strftime("%Y%m%d-%H%M%S") + "-" + re.sub(r"[^\w]+", "-", mic_var.get()).strip("-")[:40]
            f = root_dir / name
            f.mkdir(parents=True, exist_ok=True)
            (f / "session.json").write_text(json.dumps({"mic": mic_var.get(), "sentences": SENTENCES,
                                                        "started": time.time()}, indent=2), encoding="utf-8")
            state["folder"] = f
            mic_box.state(["disabled"])
        return state["folder"]

    def show() -> None:
        i = state["i"]
        if i >= len(SENTENCES):
            sentence_var.set("All done. Thank you! You can close this window.")
            progress_var.set(f"Saved in {state['folder']}")
            status_var.set("")
            rec_btn.state(["disabled"])
            return
        progress_var.set(f"Sentence {i + 1} of {len(SENTENCES)}")
        sentence_var.set(SENTENCES[i])
        done = state["folder"] is not None and (state["folder"] / f"{i + 1:02d}.wav").exists()
        status_var.set("Recorded. Press Record to redo it, or Next." if done else "")

    def tick() -> None:
        p = state["probe"]
        if p is not None:
            meter["value"] = p.tracks[0].level * 100
            tk_root.after(50, tick)

    def toggle(*_) -> None:
        if state["i"] >= len(SENTENCES):
            return
        if state["probe"] is None:
            name = mic_var.get()
            index = None if name == mics.DEFAULT_NAME else mics.wasapi_inputs().get(name)
            choice = mics.Choice(index, name, index is not None)
            p = Probe([choice])
            p.start()
            if p.tracks[0].error:
                status_var.set(f"Could not open the mic: {p.tracks[0].error}")
                return
            state["probe"] = p
            rec_btn.configure(text="Stop (Space)")
            status_var.set("Recording... read the sentence, then press Space.")
            tick()
            return
        p, state["probe"] = state["probe"], None
        p.stop()
        meter["value"] = 0
        rec_btn.configure(text="Record (Space)")
        audio = p.tracks[0].audio()
        if len(audio) < 8000:
            status_var.set("That was very short; press Record to try again.")
            return
        save_wav(folder() / f"{state['i'] + 1:02d}.wav", audio)
        state["i"] += 1
        show()

    def move(step: int) -> None:
        if state["probe"] is not None:
            return
        state["i"] = max(0, min(len(SENTENCES) - 1, state["i"] + step))
        rec_btn.state(["!disabled"])
        show()

    ttk.Button(bf, text="Back", command=lambda: move(-1)).pack(side="left")
    ttk.Button(bf, text="Next", command=lambda: move(1)).pack(side="left", padx=6)
    rec_btn = ttk.Button(bf, text="Record (Space)", command=toggle)
    rec_btn.pack(side="right")
    tk_root.bind("<space>", toggle)
    show()
    tk_root.mainloop()
    if state["probe"] is not None:
        state["probe"].stop()


# --------------------------------------------------------------------- CLI


def _engine(name: str, cfg) -> Callable[[np.ndarray, int], str]:
    if name == "cloud":
        from .cloud import CloudTranscriber

        c = CloudTranscriber(cfg.cloud_url, cfg.cloud_api_key, cfg.cloud_model, cfg.language,
                             cfg.vocabulary, timeout_s=30, cooldown_s=0)
        return c.transcribe
    from .transcriber import WhisperTranscriber

    w = WhisperTranscriber(name, cfg.device, cfg.language, cfg.vocabulary)
    w.load()
    return w.transcribe


def main(argv: Optional[list[str]] = None) -> int:
    from .config import Config

    ap = argparse.ArgumentParser(prog="python -m ptt_dictation.benchmark")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("record")
    sub.add_parser("list")
    sc = sub.add_parser("score")
    sc.add_argument("session", nargs="?", help="folder name (default: newest)")
    sc.add_argument("--engine", help="model name (small, medium, large-v3...) or 'cloud'; default: config model")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)

    if args.cmd == "record":
        record_window()
        return 0
    found = sessions()
    if args.cmd == "list":
        for s in found:
            meta = json.loads((s / "session.json").read_text(encoding="utf-8"))
            print(f"{s.name}  ({len(list(s.glob('*.wav')))} recordings, {meta.get('mic')})")
        return 0
    if not found:
        print("No benchmark recordings yet. Run: python -m ptt_dictation.benchmark record")
        return 1
    folder = next((s for s in found if s.name == args.session), None) if args.session else found[-1]
    if folder is None:
        print(f"No session named {args.session}")
        return 1
    cfg = Config.load()
    engine = args.engine or cfg.model
    results = score_session(folder, _engine(engine, cfg))
    for r in results:
        mark = "ok " if r.edits == 0 else f"{r.edits:>2} "
        print(f"{r.index:02d} {mark} {r.seconds:5.1f}s  {r.heard}")
    print(f"\n{folder.name}  engine={engine}  WER {wer(results) * 100:.1f}%  "
          f"({sum(r.edits for r in results)} word errors / {sum(r.words for r in results)} words, "
          f"avg {np.mean([r.seconds for r in results]):.1f}s per sentence)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
