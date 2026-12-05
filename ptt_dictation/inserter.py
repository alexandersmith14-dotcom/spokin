"""Insert text into the focused field via clipboard + paste keystroke (spec 4.6)."""

from __future__ import annotations

import logging
import sys
import threading
import time
import uuid
from typing import Callable, Optional, Protocol, Sequence

from .ports import InsertResult

log = logging.getLogger(__name__)


class Clipboard(Protocol):
    def get(self) -> str: ...
    def set(self, text: str) -> None: ...


class Keyboard(Protocol):
    def paste(self) -> None: ...
    def enter(self) -> None: ...
    def type(self, text: str) -> None: ...
    def press_keys(self, keys: Sequence[str], times: int = 1) -> None: ...


class PyperclipClipboard:
    def get(self) -> str:
        import pyperclip

        return pyperclip.paste() or ""

    def set(self, text: str) -> None:
        import pyperclip

        pyperclip.copy(text)


class PynputKeyboard:
    def __init__(self) -> None:
        from pynput.keyboard import Controller

        self._kb = Controller()

    def paste(self) -> None:
        from pynput.keyboard import Key

        with self._kb.pressed(Key.ctrl):
            self._kb.press("v")
            self._kb.release("v")

    def enter(self) -> None:
        from pynput.keyboard import Key

        self._kb.press(Key.enter)
        self._kb.release(Key.enter)

    def type(self, text: str) -> None:
        self._kb.type(text)

    def press_keys(self, keys: Sequence[str], times: int = 1) -> None:
        """Press a combination like ("ctrl", "shift", "t") `times` times. Names come from keys.py."""
        from pynput.keyboard import Key, KeyCode

        def resolve(name: str):
            if len(name) == 1:
                return KeyCode.from_char(name)
            return getattr(Key, name)

        resolved = [resolve(k) for k in keys]  # raises before anything is pressed
        mods, key = resolved[:-1], resolved[-1]
        for i in range(times):
            for m in mods:
                self._kb.press(m)
            try:
                self._kb.press(key)
                self._kb.release(key)
            finally:
                for m in reversed(mods):
                    self._kb.release(m)
            if i + 1 < times:
                time.sleep(0.015)


# Formats held as GDI handles rather than memory: they can't be copied as bytes. Windows
# makes CF_BITMAP and CF_ENHMETAFILE again from CF_DIB / CF_METAFILEPICT when needed.
_HANDLE_FORMATS = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}
_SNAPSHOT_MAX_FORMAT = 64 * 1024 * 1024
_SNAPSHOT_MAX_TOTAL = 128 * 1024 * 1024


class WinClipboard:
    """Windows clipboard through Win32. With private=True, text we put there is marked so
    Windows leaves it out of clipboard history (Win+V) and cloud clipboard sync, and
    clipboard managers that honour the standard marker skip it too."""

    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002

    def __init__(self, private: bool = True, open_tries: int = 10):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self.private = private
        self.open_tries = open_tries
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.OpenClipboard.restype = wintypes.BOOL
        u.CloseClipboard.restype = wintypes.BOOL
        u.EmptyClipboard.restype = wintypes.BOOL
        u.GetClipboardData.argtypes = [wintypes.UINT]
        u.GetClipboardData.restype = wintypes.HANDLE
        u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u.SetClipboardData.restype = wintypes.HANDLE
        u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        u.RegisterClipboardFormatW.restype = wintypes.UINT
        u.EnumClipboardFormats.argtypes = [wintypes.UINT]
        u.EnumClipboardFormats.restype = wintypes.UINT
        k.GlobalSize.argtypes = [wintypes.HGLOBAL]
        k.GlobalSize.restype = ctypes.c_size_t
        k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = wintypes.HGLOBAL
        k.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k.GlobalUnlock.restype = wintypes.BOOL
        k.GlobalFree.argtypes = [wintypes.HGLOBAL]
        k.GlobalFree.restype = wintypes.HGLOBAL
        self._u, self._k = u, k
        self.fmt_exclude = u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
        self.fmt_history = u.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
        self.fmt_cloud = u.RegisterClipboardFormatW("CanUploadToCloudClipboard")

    def _open(self) -> None:
        for _ in range(self.open_tries):  # another app may hold the clipboard for a moment
            if self._u.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise OSError("clipboard is busy")

    def _alloc(self, data: bytes):
        h = self._k.GlobalAlloc(self.GMEM_MOVEABLE, len(data))
        if not h:
            raise MemoryError("GlobalAlloc failed")
        p = self._k.GlobalLock(h)
        self._ctypes.memmove(p, data, len(data))
        self._k.GlobalUnlock(h)
        return h

    def _put(self, fmt: int, data: bytes) -> None:
        h = self._alloc(data)
        if not self._u.SetClipboardData(fmt, h):
            self._k.GlobalFree(h)  # ownership only passes to Windows on success
            raise OSError("SetClipboardData failed")

    def get(self) -> str:
        self._open()
        try:
            h = self._u.GetClipboardData(self.CF_UNICODETEXT)
            if not h:
                return ""
            p = self._k.GlobalLock(h)
            if not p:
                return ""
            try:
                return self._ctypes.wstring_at(p)
            finally:
                self._k.GlobalUnlock(h)
        finally:
            self._u.CloseClipboard()

    def snapshot(self) -> Optional[list]:
        """Everything on the clipboard (text, formatting, images, copied files) as
        (format, bytes) pairs, so it can be put back after a paste. None if too big."""
        self._open()
        try:
            out, total, fmt = [], 0, 0
            while True:
                fmt = self._u.EnumClipboardFormats(fmt)
                if not fmt:
                    break
                if fmt in _HANDLE_FORMATS:
                    continue
                h = self._u.GetClipboardData(fmt)
                if not h:
                    continue
                n = self._k.GlobalSize(h)
                if not n or n > _SNAPSHOT_MAX_FORMAT:
                    continue
                p = self._k.GlobalLock(h)
                if not p:
                    continue
                try:
                    data = self._ctypes.string_at(p, n)
                finally:
                    self._k.GlobalUnlock(h)
                total += n
                if total > _SNAPSHOT_MAX_TOTAL:
                    return None
                out.append((fmt, data))
            return out
        finally:
            self._u.CloseClipboard()

    def restore(self, snap: list) -> None:
        self._open()
        try:
            self._u.EmptyClipboard()
            for fmt, data in snap:
                try:
                    self._put(fmt, data)
                except Exception:
                    log.debug("could not put clipboard format %s back", fmt)
        finally:
            self._u.CloseClipboard()

    def set(self, text: str) -> None:
        self._open()
        try:
            self._u.EmptyClipboard()
            self._put(self.CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))
            if self.private:
                zero = (0).to_bytes(4, "little")
                self._put(self.fmt_exclude, zero)
                self._put(self.fmt_history, zero)
                self._put(self.fmt_cloud, zero)
        finally:
            self._u.CloseClipboard()


def default_clipboard(private: bool = True) -> Clipboard:
    if sys.platform == "win32":
        return WinClipboard(private=private)
    return PyperclipClipboard()


def save_clipboard(clipboard) -> Optional[tuple]:
    """What is on the clipboard now: every format if the clipboard supports snapshots
    (so a copied image or file survives a dictation), else its text. None if unreadable."""
    snapshot = getattr(clipboard, "snapshot", None)
    if snapshot is not None:
        try:
            snap = snapshot()
            if snap is not None:
                return ("all", snap)
        except Exception:
            log.debug("clipboard snapshot failed; keeping text only", exc_info=True)
    try:
        return ("text", clipboard.get())
    except Exception:
        return None


def restore_clipboard(clipboard, saved: tuple) -> None:
    kind, value = saved
    if kind == "all":
        clipboard.restore(value)
    else:
        clipboard.set(value)


class ClipboardInserter:
    def __init__(self, clipboard: Clipboard, keyboard: Keyboard, restore_ms: int = 300,
                 later: Optional[Callable[[float, Callable[[], None]], None]] = None,
                 settle_s: float = 0.05):
        self.clipboard = clipboard
        self.keyboard = keyboard
        self.restore_ms = restore_ms
        self.settle_s = settle_s
        self._later = later or self._thread_later
        self._ready = True

    @staticmethod
    def _thread_later(ms: float, fn: Callable[[], None]) -> None:
        t = threading.Timer(ms / 1000, fn)
        t.daemon = True
        t.start()

    def is_ready(self) -> bool:
        return self._ready

    def insert(self, text: str, press_enter: bool = False,
               restore_ms: Optional[int] = None) -> InsertResult:
        """restore_ms: override the clipboard restore delay for this paste (slow apps)."""
        paste_id = uuid.uuid4().hex[:8]
        saved = save_clipboard(self.clipboard)
        if saved is None:
            log.warning("[%s] could not read clipboard; it will not be restored", paste_id)

        method = "paste"
        for attempt in (1, 2):
            try:
                self.clipboard.set(text)
                break
            except Exception as e:
                log.warning("[%s] clipboard set failed (attempt %s): %s", paste_id, attempt, e)
                time.sleep(0.05)
        else:
            method = "type"

        try:
            if method == "paste":
                self.keyboard.paste()
            else:
                self.keyboard.type(text)
            if press_enter:
                time.sleep(self.settle_s)
                self.keyboard.enter()
        except Exception as e:
            return InsertResult(paste_id, False, method, f"keystroke failed: {e}")

        if method == "paste" and saved is not None:
            def restore() -> None:
                try:
                    # only restore if nobody else changed the clipboard in the meantime
                    if self.clipboard.get() == text:
                        restore_clipboard(self.clipboard, saved)
                except Exception:
                    log.warning("[%s] clipboard restore failed", paste_id)

            self._later(self.restore_ms if restore_ms is None else restore_ms, restore)
        return InsertResult(paste_id, True, method)

    def press_keys(self, keys: Sequence[str], times: int = 1) -> bool:
        try:
            self.keyboard.press_keys(keys, times)
            return True
        except Exception as e:
            log.warning("key press %s x%d failed: %s", "+".join(keys), times, e)
            return False
