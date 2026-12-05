"""Small "Add 'Zentrix' to your words?" bubble for auto-learn.

Shown above the dictation pill without taking focus (you keep typing where you were); it
closes itself after a while if ignored. One suggestion at a time.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections import deque
from typing import Callable, Optional

from .learn import Correction

log = logging.getLogger(__name__)

BG, FG, DIM, ACCENT = "#212121", "white", "#bdbdbd", "#a5d6a7"


class SuggestionBubble:
    """Create on the Tk thread at startup (creating a window later would take focus)."""

    def __init__(self, root, on_add: Callable[[str], None], on_decline: Callable[[str], None],
                 timeout_ms: int = 20000):
        import tkinter as tk

        self.root = root
        self.on_add = on_add
        self.on_decline = on_decline
        self.timeout_ms = timeout_ms
        self._queue: deque[Correction] = deque()
        self._current: Optional[Correction] = None
        self._timer = None
        self.title = tk.StringVar(master=root)
        self.detail = tk.StringVar(master=root)
        win = self.win = tk.Toplevel(root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=BG)
        frm = tk.Frame(win, bg=BG, padx=12, pady=8)
        frm.pack()
        tk.Label(frm, textvariable=self.title, fg=FG, bg=BG, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        tk.Label(frm, textvariable=self.detail, fg=DIM, bg=BG, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 6))
        row = tk.Frame(frm, bg=BG)
        row.pack(anchor="e")
        tk.Button(row, text="Add", width=8, command=lambda: self._answer(True), bg=ACCENT, fg="black",
                  relief="flat", font=("Segoe UI", 9, "bold"), cursor="hand2").pack(side="left", padx=(0, 6))
        tk.Button(row, text="No", width=8, command=lambda: self._answer(False), bg="#424242", fg=FG,
                  relief="flat", font=("Segoe UI", 9), cursor="hand2").pack(side="left")
        self._hwnd = 0
        if sys.platform == "win32":
            # Map it once, invisible and off-screen, so the native window exists; then hide it
            # with Win32 and from now on only show it without activating.
            win.attributes("-alpha", 0.0)
            win.geometry("+-10000+-10000")
            win.deiconify()
            win.update_idletasks()
            self._hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
            GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = -20, 0x08000000, 0x80, 0x8
            style = ctypes.windll.user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(self._hwnd, GWL_EXSTYLE,
                                                style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)
            ctypes.windll.user32.ShowWindow(self._hwnd, 0)  # SW_HIDE
            win.attributes("-alpha", 1.0)

    def offer(self, c: Correction) -> None:
        """Call on the Tk thread."""
        self._queue.append(c)
        if self._current is None:
            self._next()

    def _next(self) -> None:
        if not self._queue:
            return
        c = self._current = self._queue.popleft()
        self.title.set(f"Add “{c.new}” to your words?")
        self.detail.set(f"You changed “{c.old}”. Dictation will spell it your way.")
        win = self.win
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = (win.winfo_screenwidth() - w) // 2
        y = win.winfo_screenheight() - h - 140  # just above the pill
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.update_idletasks()
        if self._hwnd:
            HWND_TOPMOST, SWP_NOACTIVATE, SWP_SHOWWINDOW = -1, 0x0010, 0x0040
            ctypes.windll.user32.SetWindowPos(self._hwnd, HWND_TOPMOST, x, y, w, h,
                                              SWP_NOACTIVATE | SWP_SHOWWINDOW)
            ctypes.windll.user32.ShowWindow(self._hwnd, 4)  # SW_SHOWNOACTIVATE
        else:
            win.deiconify()
        self._timer = win.after(self.timeout_ms, lambda: self._answer(None))

    def _answer(self, add) -> None:
        c, self._current = self._current, None
        if self._timer is not None:
            try:
                self.win.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None
        if self._hwnd:
            ctypes.windll.user32.ShowWindow(self._hwnd, 0)
        else:
            self.win.withdraw()
        if c is not None:
            try:
                if add is True:
                    self.on_add(c.new)
                elif add is False:
                    self.on_decline(c.new)
                # None: ignored; it may be offered again after the app restarts
            except Exception:
                log.exception("auto-learn: saving the answer failed")
        self._next()
