"""Settings window (also shown on first run). Saving writes config.json and restarts the app."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable, Optional

from . import startup
from .config import Config

log = logging.getLogger(__name__)

SHORTCUTS = {
    "Right Ctrl": ["ctrl_r"],
    "Ctrl + Win": ["ctrl", "cmd"],
    "Right Alt": ["alt_r"],
    "Scroll Lock": ["scroll_lock"],
    "F8": ["f8"],
    "Pause/Break": ["pause"],
}
MODELS = {
    "tiny.en (fastest, least accurate)": "tiny.en",
    "base.en (fast)": "base.en",
    "small (balanced, recommended)": "small",
    "medium (slower, more accurate)": "medium",
    "large-v3 (slowest, most accurate; GPU advised)": "large-v3",
}
MOUSE = {"Off": None, "Side button (back)": "x1", "Side button (forward)": "x2", "Middle button": "middle"}
_SINGLE_KEYS_TO_BLOCK = {"scroll_lock", "f8", "pause"}


def _label_for(mapping: dict, value) -> Optional[str]:
    for label, v in mapping.items():
        if v == value:
            return label
    return None


def build_changes(shortcut_label: str, custom_shortcut: list[str], mode: str, mouse_label: str,
                  model_label: str, custom_model: str, flags: dict[str, bool], vocabulary_text: str,
                  mic_priority: Optional[list[str]] = None) -> dict:
    """Turn the form's values into config.json keys (kept separate from Tk so it can be tested)."""
    shortcut = SHORTCUTS.get(shortcut_label, custom_shortcut)
    changes = {
        "shortcut": shortcut,
        "trigger_mode": mode,
        "block_shortcut_key": len(shortcut) == 1 and shortcut[0] in _SINGLE_KEYS_TO_BLOCK,
        "mouse_button": MOUSE.get(mouse_label),
        "model": MODELS.get(model_label, custom_model),
        "vocabulary": [w.strip() for w in vocabulary_text.replace(",", "\n").splitlines() if w.strip()],
    }
    changes.update({k: bool(v) for k, v in flags.items()})
    if mic_priority is not None:
        changes["mic_priority"] = [m for m in mic_priority if m.strip()]
    return changes


def language_changes(choice: str, among_text: str) -> dict:
    """Language picker values -> config keys. Raises ValueError for an unknown language."""
    from . import languages

    lang = languages.code(choice)
    among = languages.codes(among_text) if lang is None else []
    return {"language": lang, "detect_languages": among}


def save_config(path: Path, changes: dict) -> None:
    """Merge changes into the existing file so settings not shown in the window are kept."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    changes = dict(changes)
    if "cloud_api_key" in changes:
        from . import credstore

        key = changes.pop("cloud_api_key")
        # into Credential Manager; only if that is not possible does it stay in the file
        data["cloud_api_key"] = "" if credstore.store.set(key) else key
    data.update(changes)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    Config.load(path)  # validates; raises if the result cannot be read back


def open_settings(root, cfg: Config, cfg_path: Path, first_run: bool, on_saved: Callable[[], None],
                  on_history: Optional[Callable[[], None]] = None,
                  transcribe: Optional[Callable] = None) -> None:
    """transcribe(audio) -> text, used by the mic compare test (None: levels only)."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    win = tk.Toplevel(root)
    win.title("Spokin: Settings" if not first_run else "Welcome to Spokin")
    win.resizable(False, False)
    win.attributes("-topmost", True)
    try:
        from PIL import ImageTk

        from .tray import make_icon_image

        win._icon = ImageTk.PhotoImage(make_icon_image("idle", 32))  # keep a reference
        win.iconphoto(False, win._icon)
    except Exception:
        pass
    pad = {"padx": 10, "pady": 4}
    outer = ttk.Frame(win, padding=12)
    outer.grid(sticky="nsew")
    tabs = ttk.Notebook(outer)
    tabs.grid(row=0, column=0, sticky="nsew")
    frm = ttk.Frame(tabs, padding=8)
    tabs.add(frm, text="General")
    mic_frame = ttk.Frame(tabs, padding=8)
    tabs.add(mic_frame, text="Microphone")
    mic_tab = _MicTab(mic_frame, cfg, transcribe, win)
    cloud_frame = ttk.Frame(tabs, padding=8)
    tabs.add(cloud_frame, text="Cloud")
    cloud_tab = _CloudTab(cloud_frame, cfg, win)
    row = 0

    if first_run:
        ttk.Label(frm, text="Pick how you want to start dictating. You can change this any time from the\n"
                            "microphone icon by the clock (right-click, Settings).",
                  justify="left").grid(row=row, column=0, columnspan=2, sticky="w", **pad)
        row += 1

    # Shortcut
    current_sc = _label_for(SHORTCUTS, cfg.shortcut) or "Custom: " + "+".join(cfg.shortcut)
    sc_var = tk.StringVar(value=current_sc)
    ttk.Label(frm, text="Shortcut key").grid(row=row, column=0, sticky="w", **pad)
    sc_values = list(SHORTCUTS) + ([current_sc] if current_sc.startswith("Custom") else [])
    ttk.Combobox(frm, textvariable=sc_var, values=sc_values, state="readonly", width=34).grid(
        row=row, column=1, sticky="w", **pad)
    row += 1

    mode_var = tk.StringVar(value=cfg.trigger_mode)
    ttk.Label(frm, text="How it works").grid(row=row, column=0, sticky="nw", **pad)
    mf = ttk.Frame(frm)
    mf.grid(row=row, column=1, sticky="w", **pad)
    ttk.Radiobutton(mf, text="Press to start, press again to stop", value="toggle",
                    variable=mode_var).pack(anchor="w")
    ttk.Radiobutton(mf, text="Hold while speaking (double-tap for hands-free)", value="hold",
                    variable=mode_var).pack(anchor="w")
    row += 1

    mouse_var = tk.StringVar(value=_label_for(MOUSE, cfg.mouse_button) or "Off")
    ttk.Label(frm, text="Mouse button (optional)").grid(row=row, column=0, sticky="w", **pad)
    ttk.Combobox(frm, textvariable=mouse_var, values=list(MOUSE), state="readonly", width=34).grid(
        row=row, column=1, sticky="w", **pad)
    row += 1

    current_model = _label_for(MODELS, cfg.model) or cfg.model
    model_var = tk.StringVar(value=current_model)
    ttk.Label(frm, text="Speech model").grid(row=row, column=0, sticky="w", **pad)
    ttk.Combobox(frm, textvariable=model_var, state="readonly", width=34,
                 values=list(MODELS) + ([] if current_model in MODELS else [current_model])).grid(
        row=row, column=1, sticky="w", **pad)
    row += 1
    ttk.Label(frm, text="A new model downloads once the first time it is used.",
              foreground="#666").grid(row=row, column=1, sticky="w", padx=10)
    row += 1

    flags = {
        "remove_fillers": ("Remove filler words (um, uh) and repeats", cfg.remove_fillers),
        "voice_commands": ('Spoken commands ("comma", "new line", "press tab", "scratch that")',
                           cfg.voice_commands),
        "drop_phantoms": ('Drop phantom text Whisper invents ("Thanks for watching!")', cfg.drop_phantoms),
        "incremental": ("Faster results on long dictations", cfg.incremental),
        "live_preview": ("Show words as I speak (preview above the pill)", cfg.live_preview),
        "auto_learn": ("Offer to add names and terms I correct to my words", cfg.auto_learn),
        "edit_mode": ("Edit mode: select text, press Right Ctrl + Right Shift, say what to change",
                      cfg.edit_mode),
        "play_sound": ("Play a sound when text is pasted", cfg.play_sound),
        "private_clipboard": ("Keep dictations out of clipboard history (Win+V)", cfg.private_clipboard),
        "history_enabled": (f"Keep a history of my dictations (tray > History, last {cfg.history_keep_days} days)",
                            cfg.history_enabled),
    }
    flag_vars = {}
    for key, (text, value) in flags.items():
        flag_vars[key] = tk.BooleanVar(value=value)
        ttk.Checkbutton(frm, text=text, variable=flag_vars[key]).grid(row=row, column=1, sticky="w", **pad)
        row += 1
    login_var = tk.BooleanVar(value=startup.is_enabled() or first_run)
    ttk.Checkbutton(frm, text="Start when I sign in to Windows", variable=login_var).grid(
        row=row, column=1, sticky="w", **pad)
    row += 1

    row += 1

    from . import languages

    lang_var = tk.StringVar(value=languages.label(cfg.language))
    ttk.Label(frm, text="Language").grid(row=row, column=0, sticky="w", **pad)
    ttk.Combobox(frm, textvariable=lang_var, state="readonly", width=34,
                 values=[languages.AUTO] + list(languages.NAMES.values())).grid(row=row, column=1, sticky="w", **pad)
    row += 1
    among_var = tk.StringVar(value=", ".join(languages.label(c) for c in cfg.detect_languages))
    ttk.Label(frm, text="Detect only among\n(optional, e.g. English, Spanish)", justify="left").grid(
        row=row, column=0, sticky="nw", **pad)
    ttk.Entry(frm, textvariable=among_var, width=36).grid(row=row, column=1, sticky="w", **pad)
    row += 1
    ttk.Label(frm, text="Fixed language is most accurate. Spoken commands stay in English.",
              foreground="#666").grid(row=row, column=1, sticky="w", padx=10)
    row += 1

    ttk.Label(frm, text="Words to expect\n(names, terms; one per line)", justify="left").grid(
        row=row, column=0, sticky="nw", **pad)
    vocab = tk.Text(frm, width=36, height=5, font=("Segoe UI", 9))
    vocab.insert("1.0", "\n".join(cfg.vocabulary))
    vocab.grid(row=row, column=1, sticky="w", **pad)
    row += 1

    def save() -> None:
        changes = build_changes(sc_var.get(), cfg.shortcut, mode_var.get(), mouse_var.get(),
                                model_var.get(), cfg.model, {k: v.get() for k, v in flag_vars.items()},
                                vocab.get("1.0", "end"), mic_tab.priority)
        try:
            changes.update(cloud_tab.values())
            changes.update(language_changes(lang_var.get(), among_var.get()))
        except ValueError as e:
            messagebox.showerror("Settings", str(e), parent=win)
            return
        try:
            save_config(cfg_path, changes)
            startup.set_enabled(login_var.get())
        except Exception as e:
            log.exception("saving settings failed")
            messagebox.showerror("Settings", f"Could not save settings:\n{e}", parent=win)
            return
        log.info("settings saved: %s", sorted(changes))
        close()
        on_saved()

    def close() -> None:
        mic_tab.stop()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)
    if on_history is not None and not first_run:
        ttk.Button(outer, text="View history...", command=on_history).grid(
            row=1, column=0, sticky="w", pady=(10, 0))
    bf = ttk.Frame(outer)
    bf.grid(row=1, column=0, sticky="e", pady=(10, 0))
    ttk.Button(bf, text="Cancel", command=close).pack(side="right", padx=4)
    ttk.Button(bf, text="Save and restart" if not first_run else "Save and start",
               command=save).pack(side="right", padx=4)

    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    win.geometry(f"+{(win.winfo_screenwidth() - w) // 2}+{(win.winfo_screenheight() - h) // 3}")
    win.lift()
    win.focus_force()


class _MicTab:
    """Microphone tab: priority list, live level test, and side-by-side compare."""

    COMPARE_SECONDS = 8

    def __init__(self, frame, cfg: Config, transcribe: Optional[Callable], win):
        import tkinter as tk
        from tkinter import ttk

        from . import mics

        self.cfg, self.transcribe, self.win = cfg, transcribe, win
        self.priority: list[str] = list(cfg.mic_priority)
        self.probe = None
        self._meter_job = None
        pad = {"padx": 6, "pady": 3}

        ttk.Label(frame, text="Microphones to use, most preferred first. The first one that is\n"
                              "connected is used; if none is, the Windows default microphone.",
                  justify="left").grid(row=0, column=0, columnspan=3, sticky="w", **pad)
        self.listbox = tk.Listbox(frame, height=5, width=58, activestyle="none", exportselection=False)
        self.listbox.grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        side = ttk.Frame(frame)
        side.grid(row=1, column=2, sticky="n", **pad)
        ttk.Button(side, text="Move up", command=lambda: self._move(-1)).pack(fill="x", pady=1)
        ttk.Button(side, text="Move down", command=lambda: self._move(1)).pack(fill="x", pady=1)
        ttk.Button(side, text="Remove", command=self._remove).pack(fill="x", pady=1)

        self.add_var = tk.StringVar()
        self.add_box = ttk.Combobox(frame, textvariable=self.add_var, state="readonly", width=46)
        self.add_box.grid(row=2, column=0, sticky="w", **pad)
        addf = ttk.Frame(frame)
        addf.grid(row=2, column=1, columnspan=2, sticky="w", **pad)
        ttk.Button(addf, text="Add", command=self._add).pack(side="left")
        ttk.Button(addf, text="Look again", command=self._reload).pack(side="left", padx=(4, 0))
        ttk.Label(frame, foreground="#666", justify="left",
                  text="Connect a headset first to add it. While a Bluetooth headset's mic is in use,\n"
                       "Windows switches it to call quality, so music in it sounds flat until you stop.").grid(
            row=3, column=0, columnspan=3, sticky="w", padx=6)

        test = ttk.LabelFrame(frame, text="Test a mic", padding=6)
        test.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(10, 0), padx=6)
        self.test_var = tk.StringVar()
        self.test_box = ttk.Combobox(test, textvariable=self.test_var, state="readonly", width=44)
        self.test_box.grid(row=0, column=0, sticky="w")
        self.test_btn = ttk.Button(test, text="Start test", command=self._toggle_test)
        self.test_btn.grid(row=0, column=1, padx=6)
        self.meter = ttk.Progressbar(test, length=330, maximum=100)
        self.meter.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.verdict_var = tk.StringVar(value="Start the test and talk normally.")
        ttk.Label(test, textvariable=self.verdict_var, wraplength=420, justify="left").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))

        comp = ttk.LabelFrame(frame, text="Compare mics", padding=6)
        comp.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(10, 0), padx=6)
        from .mic_test import TEST_SENTENCE

        ttk.Label(comp, wraplength=440, justify="left",
                  text=f"Records every connected mic at once while you read this aloud, then shows "
                       f"what each one heard:\n“{TEST_SENTENCE}”").grid(row=0, column=0, sticky="w")
        self.comp_btn = ttk.Button(comp, text=f"Compare ({self.COMPARE_SECONDS} seconds)", command=self._compare)
        self.comp_btn.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.results = tk.Text(comp, height=7, width=62, wrap="word", font=("Segoe UI", 9))
        self.results.grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.results.configure(state="disabled")

        self.connected: list[str] = []
        self._reload(refresh=False)

    # ------------------------------------------------------------ priority list

    def _reload(self, refresh: bool = True) -> None:
        from . import mics

        try:
            self.connected = mics.list_mics(refresh=refresh) if refresh else sorted(mics.wasapi_inputs())
        except Exception:
            log.exception("could not list microphones")
            self.connected = []
        self._render()

    def _render(self, select: Optional[int] = None) -> None:
        from . import mics

        connected_lower = {c.lower() for c in self.connected}
        self.listbox.delete(0, "end")
        for name in self.priority:
            self.listbox.insert("end", name if name.lower() in connected_lower else f"{name}   (not connected)")
        if not self.priority:
            self.listbox.insert("end", "(empty: always the Windows default microphone)")
        if select is not None and self.priority:
            self.listbox.selection_set(select)
        listed = {p.lower() for p in self.priority}
        addable = [c for c in self.connected if c.lower() not in listed]
        self.add_box["values"] = addable
        self.add_var.set(addable[0] if addable else "")
        test_choices = [mics.DEFAULT_NAME] + self.connected
        self.test_box["values"] = test_choices
        if self.test_var.get() not in test_choices:
            self.test_var.set(test_choices[0])

    def _selected(self) -> Optional[int]:
        sel = self.listbox.curselection()
        return sel[0] if sel and self.priority else None

    def _add(self) -> None:
        name = self.add_var.get()
        if name and name.lower() not in {p.lower() for p in self.priority}:
            self.priority.append(name)
            self._render(len(self.priority) - 1)

    def _remove(self) -> None:
        i = self._selected()
        if i is not None:
            del self.priority[i]
            self._render(min(i, len(self.priority) - 1) if self.priority else None)

    def _move(self, step: int) -> None:
        i = self._selected()
        if i is None or not 0 <= i + step < len(self.priority):
            return
        self.priority[i], self.priority[i + step] = self.priority[i + step], self.priority[i]
        self._render(i + step)

    # ----------------------------------------------------------------- testing

    def _choice(self, name: str):
        from . import mics

        if name == mics.DEFAULT_NAME:
            return mics.Choice(None, name, False)
        index = mics.wasapi_inputs().get(name)
        return mics.Choice(index, name, True) if index is not None else None

    def _toggle_test(self) -> None:
        from .mic_test import Probe

        if self.probe is not None:
            self._finish_test()
            return
        choice = self._choice(self.test_var.get())
        if choice is None:
            self.verdict_var.set("That mic is not connected any more. Press Look again.")
            return
        self.probe = Probe([choice], self.cfg.sample_rate, self.cfg.chunk_ms)
        self.probe.start()
        if self.probe.tracks[0].error:
            self.verdict_var.set(f"Could not open the mic: {self.probe.tracks[0].error}")
            self.probe = None
            return
        self.test_btn.configure(text="Stop test")
        self.comp_btn.state(["disabled"])
        self.verdict_var.set("Listening... talk normally, then press Stop test.")
        self._tick()

    def _tick(self) -> None:
        if self.probe is None:
            return
        self.meter["value"] = self.probe.tracks[0].level * 100
        self._meter_job = self.win.after(50, self._tick)

    def _finish_test(self) -> None:
        from .mic_test import VERDICT_TEXT, verdict

        probe, self.probe = self.probe, None
        probe.stop()
        self.meter["value"] = 0
        self.test_btn.configure(text="Start test")
        self.comp_btn.state(["!disabled"])
        t = probe.tracks[0]
        self.verdict_var.set(f"{VERDICT_TEXT[verdict(t.peak_rms, self.cfg.quiet_mic_rms)]} "
                             f"(loudest: {min(100, int(t.peak_rms * 800))} of 100)")

    def _show(self, text: str) -> None:
        self.results.configure(state="normal")
        self.results.delete("1.0", "end")
        self.results.insert("1.0", text)
        self.results.configure(state="disabled")

    def _compare(self) -> None:
        import threading

        from .mic_test import Probe

        self._reload()
        choices = [c for c in (self._choice(n) for n in self.connected) if c is not None]
        if not choices:
            self._show("No microphones found.")
            return
        self.probe = Probe(choices, self.cfg.sample_rate, self.cfg.chunk_ms)
        self.probe.start()
        self.comp_btn.state(["disabled"])
        self.test_btn.state(["disabled"])
        note = "" if len(choices) > 1 else "Only one mic is connected; connect your headset to compare.\n"
        end = self.COMPARE_SECONDS

        def countdown(left: int) -> None:
            if self.probe is None:
                return
            if left > 0:
                self._show(f"{note}Read the sentence aloud now... {left}")
                self.win.after(1000, lambda: countdown(left - 1))
                return
            probe, self.probe = self.probe, None
            probe.stop()
            self._show("Transcribing...")
            threading.Thread(target=lambda: self._score(probe, note), daemon=True, name="mic-compare").start()

        countdown(end)

    def _score(self, probe, note: str) -> None:
        from .mic_test import TEST_SENTENCE, VERDICT_TEXT, verdict, word_accuracy

        lines = [note.strip()] if note else []
        for t in probe.tracks:
            lines.append(t.choice.name)
            if t.error:
                lines.append(f"   could not open: {t.error}")
                continue
            level = VERDICT_TEXT[verdict(t.peak_rms, self.cfg.quiet_mic_rms)]
            if self.transcribe is None:
                lines.append(f"   {level}")
                continue
            try:
                heard = (self.transcribe(t.audio()) or "").strip()
            except Exception as e:
                log.exception("mic compare transcription failed")
                heard, level = "", f"transcription failed: {e}"
            score = int(round(word_accuracy(TEST_SENTENCE, heard) * 100))
            lines.append(f"   {score}% of words right. {level}")
            lines.append(f"   heard: {heard or '(nothing)'}")

        def done() -> None:
            self._show("\n".join(lines))
            self.comp_btn.state(["!disabled"])
            self.test_btn.state(["!disabled"])

        try:
            self.win.after(0, done)
        except Exception:
            pass  # window closed meanwhile

    def stop(self) -> None:
        if self.probe is not None:
            probe, self.probe = self.probe, None
            probe.stop()


def cloud_changes(enabled: bool, url: str, key: str, model: str) -> dict:
    """Config keys for the Cloud tab; raises ValueError for an unusable address when enabled."""
    url = url.strip()
    if enabled and not url.lower().startswith(("http://", "https://")):
        raise ValueError("The gateway address must start with http:// or https://")
    return {"cloud_transcription": bool(enabled), "cloud_url": url, "cloud_api_key": key.strip(),
            "cloud_model": model.strip() or "whisper-large-v3"}


class _CloudTab:
    """Cloud accuracy mode: on/off, gateway address, key, model, and a connection test."""

    def __init__(self, frame, cfg: Config, win):
        import tkinter as tk
        from tkinter import ttk

        self.cfg, self.win = cfg, win
        pad = {"padx": 6, "pady": 4}
        self.enabled = tk.BooleanVar(value=cfg.cloud_transcription)
        ttk.Checkbutton(frame, variable=self.enabled,
                        text="Cloud accuracy mode: transcribe with a large cloud model").grid(
            row=0, column=0, columnspan=2, sticky="w", **pad)
        ttk.Label(frame, foreground="#666", justify="left", wraplength=470,
                  text="Each recording is sent to the address below (your LLM gateway, which passes it "
                       "to a provider such as Groq). If it is offline, slow or out of free quota, this "
                       "PC's own model is used instead, so dictation keeps working. Off: nothing "
                       "leaves this PC.").grid(row=1, column=0, columnspan=2, sticky="w", padx=6)
        self.url = tk.StringVar(value=cfg.cloud_url)
        self.key = tk.StringVar(value=cfg.cloud_api_key)
        self.model = tk.StringVar(value=cfg.cloud_model)
        for r, (label, var, show) in enumerate((("Gateway address", self.url, ""),
                                                ("API key", self.key, "•"),
                                                ("Model", self.model, "")), start=2):
            ttk.Label(frame, text=label).grid(row=r, column=0, sticky="w", **pad)
            ttk.Entry(frame, textvariable=var, width=46, show=show).grid(row=r, column=1, sticky="w", **pad)
        self.status = tk.StringVar()
        ttk.Button(frame, text="Test connection", command=self._test).grid(row=5, column=1, sticky="w", **pad)
        ttk.Label(frame, textvariable=self.status, wraplength=470, justify="left").grid(
            row=6, column=0, columnspan=2, sticky="w", **pad)

    def values(self) -> dict:
        return cloud_changes(self.enabled.get(), self.url.get(), self.key.get(), self.model.get())

    def _test(self) -> None:
        import threading

        import numpy as np

        from .cloud import CloudTranscriber
        from .ports import TranscriptionError

        self.status.set("Testing...")
        engine = CloudTranscriber(self.url.get().strip(), self.key.get().strip(),
                                  self.model.get().strip() or "whisper-large-v3", self.cfg.language,
                                  timeout_s=10, cooldown_s=0)

        def work() -> None:
            import time

            t0 = time.perf_counter()
            try:
                engine.transcribe(np.zeros(16000, np.float32), 16000)  # one second of silence
                msg = f"Connected: the gateway answered in {(time.perf_counter() - t0) * 1000:.0f} ms."
            except TranscriptionError as e:
                msg = f"Not working: {e}"
            except Exception as e:
                msg = f"Not working: {e}"
            try:
                self.win.after(0, lambda: self.status.set(msg))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="cloud-test").start()
