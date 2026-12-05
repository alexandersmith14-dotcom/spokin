"""Small always-on-top status pill that never takes focus (spec 4.7, R39, R40)."""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
from typing import Callable, Optional

log = logging.getLogger(__name__)

_COLORS = {
    "listening": "#2e7d32",
    "locked": "#1565c0",
    "initializing": "#616161",
    "stopping": "#6d4c41",
    "processing": "#ef6c00",
    "error": "#c62828",
}
_LABELS = {
    "initializing": "Starting",
    "listening": "Listening",
    "stopping": "Finishing",
    "processing": "Transcribing",
    "error": "Error",
}


class TkIndicator:
    """Thread-safe: show() can be called from any thread; the Tk loop runs on the main thread."""

    def __init__(self, level: Callable[[], float]):
        import tkinter as tk

        self._level = level
        self._q: "queue.Queue[tuple[str, bool, Optional[str]]]" = queue.Queue()
        self._calls: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#212121")
        self.label = tk.Label(self.root, text="", fg="white", bg="#212121", font=("Segoe UI", 10, "bold"),
                              padx=12, pady=6)
        self.label.pack(side="left")
        self.meter = tk.Canvas(self.root, width=40, height=10, bg="#212121", highlightthickness=0)
        self.meter.pack(side="left", padx=(0, 10))
        self._bar = self.meter.create_rectangle(0, 0, 0, 10, fill="#a5d6a7", width=0)
        self._state = "idle"
        self._message_until = 0
        self.root.update_idletasks()
        self._hwnd = 0
        self._visible = False
        if sys.platform == "win32":
            # Map the window once while fully transparent so its native window exists, then
            # hide it with Win32. From here on it is only shown with SW_SHOWNOACTIVATE: Tk's
            # deiconify() activates the window, which steals focus from the app being typed in.
            self.root.attributes("-alpha", 0.0)
            self.root.geometry("+-10000+-10000")
            self.root.deiconify()
            self.root.update_idletasks()
            self._hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            self._no_activate()
            ctypes.windll.user32.ShowWindow(self._hwnd, 0)  # SW_HIDE
            self.root.attributes("-alpha", 1.0)
        self._preview_q: "queue.Queue[str]" = queue.Queue()
        self._preview = _PreviewBubble(self.root)
        self.root.after(50, self._pump)

    def preview(self, text: str) -> None:
        """Live words while you speak ("" hides it). Any thread."""
        self._preview_q.put(text)

    def _no_activate(self) -> None:
        GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = -20, 0x08000000, 0x80, 0x8
        style = ctypes.windll.user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(self._hwnd, GWL_EXSTYLE,
                                            style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)

    def _show_window(self) -> None:
        if not self._hwnd:
            self.root.deiconify()
            return
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y = (sw - w) // 2, sh - h - 80
        # Tell Tk the position too, or it moves the window back to where it last placed it.
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.update_idletasks()
        HWND_TOPMOST, SWP_NOACTIVATE, SWP_SHOWWINDOW = -1, 0x0010, 0x0040
        ctypes.windll.user32.SetWindowPos(self._hwnd, HWND_TOPMOST, x, y, w, h,
                                          SWP_NOACTIVATE | SWP_SHOWWINDOW)
        if not self._visible:
            ctypes.windll.user32.ShowWindow(self._hwnd, 4)  # SW_SHOWNOACTIVATE
        self._visible = True

    def _hide_window(self) -> None:
        if not self._hwnd:
            self.root.withdraw()
            return
        ctypes.windll.user32.ShowWindow(self._hwnd, 0)  # SW_HIDE
        self._visible = False

    def show(self, state: str, locked: bool = False, message: Optional[str] = None) -> None:
        self._q.put((state, locked, message))

    def call_soon(self, fn: Callable[[], None]) -> None:
        """Run fn on the Tk thread (Tk may only be used from that thread)."""
        self._calls.put(fn)

    def _pump(self) -> None:
        try:
            while True:
                state, locked, message = self._q.get_nowait()
                self._render(state, locked, message)
        except queue.Empty:
            pass
        latest = None
        while True:
            try:
                latest = self._preview_q.get_nowait()  # only the newest preview matters
            except queue.Empty:
                break
        if latest is not None:
            try:
                self._preview.set(latest)
            except Exception:
                log.exception("preview failed")
        while True:
            try:
                fn = self._calls.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("UI call failed")
        if self._state == "listening":
            lvl = max(0.0, min(1.0, self._level()))
            self.meter.coords(self._bar, 0, 0, int(40 * lvl), 10)
        now = int(self.root.tk.call("clock", "milliseconds"))
        if self._state in ("idle", "dismissed") and self._message_until and now > self._message_until:
            self._message_until = 0
            self._hide_window()
        self.root.after(50, self._pump)

    def _render(self, state: str, locked: bool, message: Optional[str]) -> None:
        self._state = state
        if state in ("idle", "dismissed") and not message:
            if not self._message_until:
                self._hide_window()
            return
        key = "locked" if (state == "listening" and locked) else state
        bg = _COLORS.get(key, "#212121")
        text = message or _LABELS.get(state, state)
        if state == "listening" and locked and not message:
            text = "Hands-free (press to stop)"
        for w in (self.root, self.label, self.meter):
            w.configure(bg=bg)
        self.label.configure(text=text)
        self.meter.coords(self._bar, 0, 0, 0, 10)
        if message and state in ("idle", "dismissed", "error"):
            self._message_until = int(self.root.tk.call("clock", "milliseconds")) + 1500
        self.root.update_idletasks()
        self._show_window()

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.root.after(0, self.root.destroy)


class _PreviewBubble:
    """Words-so-far bubble just above the pill. Created once at startup (a window created
    later would take focus); shown and hidden with Win32 so it never activates."""

    MAX_CHARS = 220

    def __init__(self, root, linger_ms: int = 1200):
        import tkinter as tk

        self.linger_ms = linger_ms  # stays up this long after you stop, so it doesn't vanish mid-read
        self._hide_after = None
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        # Light, so it stands out over dark apps and terminals, with a thin dark border.
        self.win.configure(bg="#5c5c5c")
        self.label = tk.Label(self.win, text="", fg="#1a1a1a", bg="#fafafa", font=("Segoe UI", 11),
                              wraplength=640, justify="left", padx=14, pady=8)
        self.label.pack(padx=1, pady=1)
        self._hwnd = 0
        self._visible = False
        if sys.platform == "win32":
            self.win.attributes("-alpha", 0.0)
            self.win.geometry("+-10000+-10000")
            self.win.deiconify()
            self.win.update_idletasks()
            self._hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST = -20, 0x08000000, 0x80, 0x8
            style = ctypes.windll.user32.GetWindowLongW(self._hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(self._hwnd, GWL_EXSTYLE,
                                                style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST)
            ctypes.windll.user32.ShowWindow(self._hwnd, 0)
            self.win.attributes("-alpha", 0.97)

    def set(self, text: str) -> None:
        text = " ".join(text.split())
        if self._hide_after is not None:
            self.win.after_cancel(self._hide_after)
            self._hide_after = None
        if not text:
            if self._visible:
                if self.linger_ms > 0:
                    self._hide_after = self.win.after(self.linger_ms, self._hide)
                else:
                    self._hide()
            return
        if len(text) > self.MAX_CHARS:
            text = "…" + text[-self.MAX_CHARS:].split(" ", 1)[-1]
        self.label.configure(text=text)
        self.win.update_idletasks()
        w, h = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
        x = (self.win.winfo_screenwidth() - w) // 2
        y = self.win.winfo_screenheight() - h - 125  # just above the pill
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.win.update_idletasks()
        if self._hwnd:
            HWND_TOPMOST, SWP_NOACTIVATE, SWP_SHOWWINDOW = -1, 0x0010, 0x0040
            ctypes.windll.user32.SetWindowPos(self._hwnd, HWND_TOPMOST, x, y, w, h,
                                              SWP_NOACTIVATE | SWP_SHOWWINDOW)
            if not self._visible:
                ctypes.windll.user32.ShowWindow(self._hwnd, 4)  # SW_SHOWNOACTIVATE
        else:
            self.win.deiconify()
        self._visible = True


    def _hide(self) -> None:
        self._hide_after = None
        if self._hwnd:
            ctypes.windll.user32.ShowWindow(self._hwnd, 0)
        else:
            self.win.withdraw()
        self._visible = False


class LogIndicator:
    """Headless fallback: just logs."""

    def show(self, state: str, locked: bool = False, message: Optional[str] = None) -> None:
        log.info("indicator: %s%s%s", state, " [locked]" if locked else "", f" - {message}" if message else "")
