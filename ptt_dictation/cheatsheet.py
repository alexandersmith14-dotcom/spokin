"""'What can I say?' window (tray menu): every spoken command and shortcut, grouped.

The list is built from the current config, so commands that are switched off are not shown and
the keyboard shortcuts match the ones in use. tests/test_cheatsheet.py runs every spoken example
through the formatter, so the list cannot drift from what the app actually understands.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from .config import Config

log = logging.getLogger(__name__)

_KEY_LABELS = {
    "ctrl_r": "Right Ctrl", "ctrl_l": "Left Ctrl", "ctrl": "Ctrl", "alt_r": "Right Alt",
    "alt_l": "Left Alt", "alt": "Alt", "shift": "Shift", "shift_r": "Right Shift",
    "cmd": "Windows", "win": "Windows", "esc": "Esc", "scroll_lock": "Scroll Lock",
    "pause": "Pause", "caps_lock": "Caps Lock", "space": "Space",
}
_MOUSE_LABELS = {"x1": "back side button", "x2": "forward side button", "middle": "middle button (wheel)"}


def key_label(keys: list[str] | str) -> str:
    """["ctrl_r"] -> "Right Ctrl"; ["alt", "shift", "v"] -> "Alt+Shift+V"."""
    if isinstance(keys, str):
        keys = [keys]
    return "+".join(_KEY_LABELS.get(k, k.upper() if len(k) == 1 else k.replace("_", " ").title())
                    for k in keys)


@dataclass(frozen=True)
class Command:
    say: str   # what to say or press
    does: str  # what happens


@dataclass(frozen=True)
class Group:
    title: str
    commands: tuple[Command, ...]


# Spoken examples, kept as data so the test can run each one through the formatter.
PUNCTUATION = (
    Command('"comma"', "types ,"),
    Command('"question mark"', "types ?"),
    Command('"exclamation point" or "exclamation mark"', "types !"),
    Command('"colon"', "types :"),
    Command('"semicolon"', "types ;"),
)
LINES = (
    Command('"new line"', "starts a new line"),
    Command('"new paragraph"', "leaves a blank line and starts a new paragraph"),
)
KEYS = (
    Command('"press tab", "press escape", "press delete"', "presses that key (say it on its own, "
            "or at the end of a dictation)"),
    Command('"press control A", "press control shift T"', "presses a key combination"),
    Command('"press down arrow 3 times", "press tab twice"', "presses a key several times (up to 20)"),
    Command('"press F5", "press page down", "press home"', "function keys, page and arrow keys"),
    Command('"backspace", "backspace 5", "tab", "delete"', "these keys also work without \"press\" "
            "(on their own)"),
)
FIXING = (
    Command('"scratch that"', "removes your last dictation (also \"delete that\", \"undo that\")"),
    Command('"revert"', "puts back exactly what was heard, before cleanup"),
)
ENTER = Command('"press enter" (on its own or at the end)', "presses Enter after the text")


def build_groups(cfg: Config) -> list[Group]:
    """The cheat sheet for this configuration, in display order."""
    start = "Tap" if cfg.trigger_mode == "toggle" else "Hold"
    keyboard = [Command(f"{start} {key_label(cfg.shortcut)}",
                        "starts dictation; tap again to stop" if cfg.trigger_mode == "toggle"
                        else "dictates while held; double-tap for hands-free")]
    if cfg.mouse_button:
        keyboard.append(Command(f"Mouse {_MOUSE_LABELS.get(cfg.mouse_button, cfg.mouse_button)}",
                                "same as the shortcut key"))
    keyboard.append(Command(key_label(cfg.dismiss_key), "cancels the dictation in progress"))
    keyboard.append(Command(key_label(cfg.paste_last_shortcut), "pastes your last dictation again"))
    if cfg.edit_mode:
        keyboard.append(Command(f"Select text, then {key_label(cfg.edit_shortcut)}",
                                'say what to change ("shorter", "more formal", "bullet points"), '
                                'press again; "revert" undoes it'))
    groups = [Group("Keyboard and mouse", tuple(keyboard))]

    if cfg.voice_commands:
        groups.append(Group("Punctuation", PUNCTUATION))
        groups.append(Group("Lines", LINES))
        groups.append(Group("Keys", (ENTER,) + KEYS))
        groups.append(Group("Fixing mistakes", FIXING))
    else:
        groups.append(Group("Keys", (ENTER,)))

    if cfg.snippets:
        groups.append(Group("Your snippets", tuple(
            Command(f'"{trigger}"', _snip(text)) for trigger, text in sorted(cfg.snippets.items()))))

    auto = []
    if cfg.remove_fillers:
        auto.append(Command("um, uh, repeated words", "removed automatically"))
    if cfg.drop_phantoms:
        auto.append(Command('"Thanks for watching!" and similar', "dropped when Whisper invents them"))
    if cfg.messaging_apps:
        auto.append(Command("chat apps", "no period at the end of a message"))
    if auto:
        groups.append(Group("Done for you", tuple(auto)))
    if not cfg.voice_commands:
        groups.append(Group("Turned off", (Command("Spoken commands",
                                                   "switch on in Settings to say \"comma\", \"new line\", "
                                                   "\"scratch that\" and more"),)))
    return groups


def _snip(text: str, width: int = 60) -> str:
    one = " ".join(text.split())
    return "types: " + (one if len(one) <= width else one[: width - 1] + "…")


def filter_groups(groups: list[Group], query: str) -> list[Group]:
    """Groups with only the commands whose text contains every word of the query."""
    words = query.lower().split()
    if not words:
        return groups
    out = []
    for g in groups:
        hits = tuple(c for c in g.commands
                     if all(w in f"{g.title} {c.say} {c.does}".lower() for w in words))
        if hits:
            out.append(Group(g.title, hits))
    return out


_open_window = None


def open_cheatsheet(root, cfg: Config) -> None:
    global _open_window
    import tkinter as tk
    from tkinter import ttk

    if _open_window is not None:
        try:
            _open_window.deiconify()
            _open_window.lift()
            _open_window.focus_force()
            return
        except tk.TclError:
            _open_window = None

    groups = build_groups(cfg)
    win = tk.Toplevel(root)
    _open_window = win
    win.title("What can I say?")
    win.attributes("-topmost", True)
    win.minsize(560, 380)
    try:
        from PIL import ImageTk

        from .tray import make_icon_image

        win._icon = ImageTk.PhotoImage(make_icon_image("idle", 32))  # keep a reference
        win.iconphoto(False, win._icon)
    except Exception:
        pass

    frm = ttk.Frame(win, padding=10)
    frm.pack(fill="both", expand=True)
    search_var = tk.StringVar()
    top = ttk.Frame(frm)
    top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
    ttk.Label(top, text="Search").pack(side="left")
    entry = ttk.Entry(top, textvariable=search_var)
    entry.pack(side="left", fill="x", expand=True, padx=(6, 0))

    tree = ttk.Treeview(frm, columns=("does",), show="tree headings", height=24, selectmode="none")
    tree.heading("#0", text="Say or press")
    tree.heading("does", text="What it does")
    tree.column("#0", width=300, stretch=False)
    tree.column("does", width=380, stretch=True)
    tree.tag_configure("group", font=("Segoe UI", 9, "bold"))
    scroll = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.grid(row=1, column=0, sticky="nsew")
    scroll.grid(row=1, column=1, sticky="ns")
    empty_var = tk.StringVar()
    ttk.Label(frm, textvariable=empty_var, foreground="#555").grid(row=2, column=0, sticky="w", pady=(6, 0))
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(1, weight=1)

    def fill(*_):
        tree.delete(*tree.get_children())
        shown = filter_groups(groups, search_var.get())
        for g in shown:
            parent = tree.insert("", "end", text=g.title, open=True, tags=("group",))
            for c in g.commands:
                tree.insert(parent, "end", text=c.say, values=(c.does,))
        empty_var.set("" if shown else "Nothing matches that search.")

    def close(*_):
        global _open_window
        _open_window = None
        win.destroy()

    ttk.Button(frm, text="Close", command=close).grid(row=2, column=0, columnspan=2, sticky="e", pady=(6, 0))
    search_var.trace_add("write", fill)
    win.bind("<Escape>", close)
    win.protocol("WM_DELETE_WINDOW", close)
    fill()
    win.update_idletasks()
    w, h = max(720, win.winfo_reqwidth()), win.winfo_reqheight()
    win.geometry(f"{w}x{h}+{(win.winfo_screenwidth() - w) // 2}+{(win.winfo_screenheight() - h) // 3}")
    win.lift()
    win.focus_force()
    entry.focus_set()
