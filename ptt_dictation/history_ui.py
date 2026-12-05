"""History window (tray > History): recent dictations, copy any of them, and transcribe
recordings that were cancelled, failed or cut off by a crash."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from .history import History

log = logging.getLogger(__name__)

_open_window = None  # only one History window at a time


def describe_time(t: float, now: Optional[float] = None) -> str:
    now = now or time.time()
    lt, ln = time.localtime(t), time.localtime(now)
    clock = time.strftime("%H:%M", lt)
    if lt.tm_yday == ln.tm_yday and lt.tm_year == ln.tm_year:
        return clock
    if now - t < 6 * 86400:
        return time.strftime("%a ", lt) + clock
    return time.strftime("%b %d ", lt) + clock


def preview(entry, width: int = 70) -> str:
    if entry.text:
        one_line = " ".join(entry.text.split())
        return one_line if len(one_line) <= width else one_line[: width - 1] + "…"
    if entry.audio:
        return f"[recording, {entry.seconds:.0f} s: select and press Transcribe]"
    return ""


def open_history(root, history: History, copy_text: Callable[[str], None],
                 transcribe: Callable[[str, bool], str], better_name: str = "") -> None:
    """Show the window. transcribe(id, better) runs on a worker thread and returns the text."""
    global _open_window
    import tkinter as tk
    from tkinter import messagebox, ttk

    if _open_window is not None:
        try:
            _open_window.deiconify()
            _open_window.lift()
            _open_window.focus_force()
            return
        except tk.TclError:
            _open_window = None

    win = tk.Toplevel(root)
    _open_window = win
    win.title("Dictation history")
    win.attributes("-topmost", True)
    win.minsize(640, 360)

    frm = ttk.Frame(win, padding=10)
    frm.pack(fill="both", expand=True)
    cols = ("time", "app", "status", "text")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=12, selectmode="browse")
    for c, label, w, stretch in (("time", "When", 90, False), ("app", "App", 110, False),
                                 ("status", "Status", 110, False), ("text", "Text", 380, True)):
        tree.heading(c, text=label)
        tree.column(c, width=w, stretch=stretch, anchor="w")
    scroll = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")

    full = tk.Text(frm, height=6, wrap="word", font=("Segoe UI", 10))
    full.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
    full.configure(state="disabled")
    status_var = tk.StringVar()
    ttk.Label(frm, textvariable=status_var, foreground="#555").grid(row=2, column=0, sticky="w", pady=(6, 0))

    bf = ttk.Frame(frm)
    bf.grid(row=3, column=0, columnspan=2, sticky="e", pady=(6, 0))
    frm.columnconfigure(0, weight=1)
    frm.rowconfigure(0, weight=3)
    frm.rowconfigure(1, weight=1)

    entries: dict[str, object] = {}

    def selected():
        sel = tree.selection()
        return entries.get(sel[0]) if sel else None

    def show_full(text: str) -> None:
        full.configure(state="normal")
        full.delete("1.0", "end")
        full.insert("1.0", text)
        full.configure(state="disabled")

    def refresh(select_id: Optional[str] = None) -> None:
        entries.clear()
        tree.delete(*tree.get_children())
        for e in history.entries():
            entries[e.id] = e
            tree.insert("", "end", iid=e.id, values=(describe_time(e.time), (e.app or "").removesuffix(".exe"),
                                                e.status, preview(e)))
        if select_id and select_id in entries:
            tree.selection_set(select_id)
            tree.see(select_id)
        elif entries:
            first = next(iter(entries))
            tree.selection_set(first)
        update_buttons()
        if not entries:
            status_var.set("No dictations yet.")

    def update_buttons(*_):
        e = selected()
        copy_btn.state(["!disabled"] if e is not None and e.text else ["disabled"])
        orig_btn.state(["!disabled"] if e is not None and e.raw else ["disabled"])
        trans_btn.state(["!disabled"] if e is not None and e.can_transcribe and not e.text else ["disabled"])
        better_btn.state(["!disabled"] if e is not None and e.can_transcribe and better_name else ["disabled"])
        del_btn.state(["!disabled"] if e is not None else ["disabled"])
        show_full(e.text if e is not None else "")

    def do_copy(*_):
        e = selected()
        if e is None or not e.text:
            return
        try:
            copy_text(e.text)
            status_var.set("Copied. Press Ctrl+V where you want it.")
        except Exception as ex:
            log.exception("copy from history failed")
            status_var.set(f"Could not copy: {ex}")

    def do_copy_original():
        e = selected()
        if e is None or not e.raw:
            return
        try:
            copy_text(e.raw)
            status_var.set("Copied the original words (before cleanup). Press Ctrl+V where you want it.")
        except Exception as ex:
            status_var.set(f"Could not copy: {ex}")

    def do_transcribe(better: bool = False):
        e = selected()
        if e is None or not e.can_transcribe:
            return
        trans_btn.state(["disabled"])
        better_btn.state(["disabled"])
        status_var.set(f"Transcribing with {better_name} (loading it can take a while the first time)..."
                       if better else "Transcribing the recording...")
        sid = e.id

        def work():
            try:
                text = transcribe(sid, better)
                copy_text(text)
                msg = "Transcribed and copied. Press Ctrl+V where you want it."
            except Exception as ex:
                log.exception("[%s] transcribe from history failed", sid)
                msg = f"Could not transcribe: {ex}"
            win.after(0, lambda: (status_var.set(msg), refresh(sid)))

        threading.Thread(target=work, daemon=True, name="history-transcribe").start()

    def do_delete():
        e = selected()
        if e is None:
            return
        history.delete(e.id)
        status_var.set("Deleted.")
        refresh()

    def do_clear():
        if not entries:
            return
        if messagebox.askyesno("Dictation history", "Delete all history and saved recordings?", parent=win):
            history.clear()
            status_var.set("History cleared.")
            refresh()

    def close():
        global _open_window
        _open_window = None
        win.destroy()

    ttk.Button(bf, text="Close", command=close).pack(side="right", padx=4)
    ttk.Button(bf, text="Clear all", command=do_clear).pack(side="right", padx=4)
    del_btn = ttk.Button(bf, text="Delete", command=do_delete)
    del_btn.pack(side="right", padx=4)
    better_btn = ttk.Button(bf, text="Better transcript", command=lambda: do_transcribe(True))
    better_btn.pack(side="right", padx=4)
    trans_btn = ttk.Button(bf, text="Transcribe recording", command=do_transcribe)
    trans_btn.pack(side="right", padx=4)
    orig_btn = ttk.Button(bf, text="Copy original", command=do_copy_original)
    orig_btn.pack(side="right", padx=4)
    copy_btn = ttk.Button(bf, text="Copy", command=do_copy)
    copy_btn.pack(side="right", padx=4)

    tree.bind("<<TreeviewSelect>>", update_buttons)
    tree.bind("<Double-1>", do_copy)
    win.bind("<Control-c>", do_copy)
    win.bind("<Escape>", lambda _e: close())
    win.protocol("WM_DELETE_WINDOW", close)

    refresh()
    win.update_idletasks()
    w, h = max(820, win.winfo_reqwidth()), win.winfo_reqheight()
    win.geometry(f"{w}x{h}+{(win.winfo_screenwidth() - w) // 2}+{(win.winfo_screenheight() - h) // 3}")
    win.lift()
    win.focus_force()
