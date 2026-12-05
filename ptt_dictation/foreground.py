"""Foreground window info on Windows via ctypes."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import threading
from ctypes import wintypes
from typing import Optional

log = logging.getLogger(__name__)


class WindowsForeground:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsForeground only works on Windows")
        self._user32 = ctypes.windll.user32
        self._kernel32 = ctypes.windll.kernel32
        self._caret: Optional[UiaCaretReader] = None  # started on first use

    def app_name(self) -> Optional[str]:
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if self._kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return None
        finally:
            self._kernel32.CloseHandle(h)

    def text_before_cursor(self) -> Optional[str]:
        # R30: read through UI Automation. None (unsupported app, password field, timeout)
        # makes the formatter skip context matching.
        if self._caret is None:
            self._caret = UiaCaretReader()
        return self._caret.read()

    def text_around_cursor(self) -> Optional[str]:
        """Text near the cursor (for auto-learn), or None if it can't be read."""
        if self._caret is None:
            self._caret = UiaCaretReader()
        return self._caret.read_around()

    def selected_text(self) -> Optional[str]:
        """The selected text in the focused field (edit mode), or None."""
        if self._caret is None:
            self._caret = UiaCaretReader()
        return self._caret.read_selection()


class UiaCaretReader:
    """Reads up to `max_chars` of text before the caret in the focused field via UI Automation.

    Runs on its own thread (UI Automation needs COM set up on the calling thread, and a hung
    app must not stall dictation): each read waits at most `timeout_s`, then gives up.
    Password fields are never read.
    """

    def __init__(self, max_chars: int = 200, timeout_s: float = 0.3):
        self.max_chars = max_chars
        self.timeout_s = timeout_s
        self._requests: "queue.Queue[tuple]" = queue.Queue()
        self._busy = threading.Event()
        self._thread = threading.Thread(target=self._worker, daemon=True, name="uia-caret")
        self._thread.start()

    def read(self) -> Optional[str]:
        return self._ask(self._read_once)

    def read_around(self, back: int = 1500, ahead: int = 500) -> Optional[str]:
        """Up to `back` characters before the cursor and `ahead` after it."""
        return self._ask(lambda uia, mod: self._read_around(uia, mod, back, ahead))

    def read_selection(self, max_chars: int = 8001) -> Optional[str]:
        return self._ask(lambda uia, mod: self._read_selection(uia, mod, max_chars))

    def _ask(self, fn) -> Optional[str]:
        if self._busy.is_set():  # an earlier read is still stuck on a slow app
            log.debug("caret read skipped: previous read still running")
            return None
        reply: queue.Queue = queue.Queue(maxsize=1)
        self._requests.put((fn, reply))
        try:
            return reply.get(timeout=self.timeout_s)
        except queue.Empty:
            log.info("caret read timed out after %.0f ms", self.timeout_s * 1000)
            return None

    def _worker(self) -> None:
        uia = mod = None
        try:
            import comtypes
            import comtypes.client as cc

            try:
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            except OSError:
                pass  # importing comtypes on this thread already set COM up; that works too
            mod = cc.GetModule("UIAutomationCore.dll")
            uia = cc.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)
        except Exception:
            log.warning("UI Automation unavailable; context matching (R30) disabled", exc_info=True)
        while True:
            fn, reply = self._requests.get()
            self._busy.set()
            try:
                text = fn(uia, mod) if uia is not None else None
            except Exception as e:
                log.debug("caret read failed: %s", e)
                text = None
            finally:
                self._busy.clear()
            try:
                reply.put_nowait(text)
            except queue.Full:
                pass

    def _read_once(self, uia, mod) -> Optional[str]:
        el = uia.GetFocusedElement()
        if el is None or el.CurrentIsPassword:
            return None
        unk = el.GetCurrentPattern(mod.UIA_TextPatternId)
        if not unk:
            return None
        tp = unk.QueryInterface(mod.IUIAutomationTextPattern)
        sel = tp.GetSelection()
        if sel is None or sel.Length == 0:
            return None
        caret = sel.GetElement(0)
        before = caret.Clone()
        # collapse to the caret (selection start), then extend back max_chars characters
        before.MoveEndpointByRange(mod.TextPatternRangeEndpoint_End, caret, mod.TextPatternRangeEndpoint_Start)
        before.MoveEndpointByUnit(mod.TextPatternRangeEndpoint_Start, mod.TextUnit_Character, -self.max_chars)
        text = before.GetText(self.max_chars + 1)
        return text if text is not None else None

    @staticmethod
    def _text_pattern(uia, mod):
        el = uia.GetFocusedElement()
        if el is None or el.CurrentIsPassword:
            return None
        unk = el.GetCurrentPattern(mod.UIA_TextPatternId)
        if not unk:
            return None
        return unk.QueryInterface(mod.IUIAutomationTextPattern)

    def _read_selection(self, uia, mod, max_chars: int) -> Optional[str]:
        tp = self._text_pattern(uia, mod)
        if tp is None:
            return None
        sel = tp.GetSelection()
        if sel is None or sel.Length == 0:
            return None
        text = sel.GetElement(0).GetText(max_chars)
        return text or None

    def _read_around(self, uia, mod, back: int, ahead: int) -> Optional[str]:
        tp = self._text_pattern(uia, mod)
        if tp is None:
            return None
        sel = tp.GetSelection()
        if sel is None or sel.Length == 0:
            return None
        rng = sel.GetElement(0).Clone()
        rng.MoveEndpointByUnit(mod.TextPatternRangeEndpoint_Start, mod.TextUnit_Character, -back)
        rng.MoveEndpointByUnit(mod.TextPatternRangeEndpoint_End, mod.TextUnit_Character, ahead)
        return rng.GetText(back + ahead + 64)


class NullForeground:
    def app_name(self) -> Optional[str]:
        return None

    def text_before_cursor(self) -> Optional[str]:
        return None

    def text_around_cursor(self) -> Optional[str]:
        return None

    def selected_text(self) -> Optional[str]:
        return None
