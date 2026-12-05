"""Global hotkey: turns raw key events into chord down/up, other-key, dismiss, and paste-last."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)

# Side-specific key names and the generic name each one also counts as.
_ALIASES = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl",
    "alt_l": "alt", "alt_r": "alt", "alt_gr": "alt",
    "shift_l": "shift", "shift_r": "shift",
    "cmd_l": "cmd", "cmd_r": "cmd", "win": "cmd",
}
MODIFIERS = {"ctrl", "alt", "shift", "cmd"}


def normalize(name: str) -> str:
    """Generic name of a key: ctrl_r -> ctrl. Used where the side does not matter."""
    name = name.lower()
    return _ALIASES.get(name, name)


def _canon(name: str) -> str:
    if len(name) == 1 and ord(name) < 32:  # control character from Ctrl+letter: "" -> "x"
        name = chr(ord(name) + 64)
    name = name.lower()
    return "cmd" if name == "win" else name


def matches(spec: str, key: str) -> bool:
    """Does a pressed key satisfy a shortcut entry? "ctrl" accepts either Ctrl key;
    "ctrl_r" accepts only the right one."""
    return spec == key or _ALIASES.get(key) == spec


def is_modifier(name: str) -> bool:
    return normalize(name) in MODIFIERS


def _describe_keys(keys) -> str:
    """For the log: modifier names, but only a count of other keys, so the log never
    records which letters or digits you typed."""
    mods = sorted(k for k in keys if is_modifier(k))
    others = len(keys) - len(mods)
    parts = mods + ([f"{others} other key{'s' if others != 1 else ''}"] if others else [])
    return ", ".join(parts) or "none"


class ChordTracker:
    """Pure key-state logic. Feed it press/release names; it fires edge callbacks.

    OS auto-repeat sends repeated presses while a key is held; only edges are reported.
    Shortcut entries may be generic ("ctrl", either side) or side-specific ("ctrl_r").

    tap_only: for a shortcut that is a single modifier key (e.g. right Ctrl) in toggle
    mode. A press counts only when the key is released with no other key pressed in
    between, so Right Ctrl+C and similar shortcuts never start dictation. Both edges
    are reported together on release.
    """

    def __init__(self, shortcut: list[str], dismiss_key: str, paste_last: list[str],
                 on_down: Callable[[], None], on_up: Callable[[], None],
                 on_other: Callable[[], None], on_dismiss: Callable[[], None],
                 on_paste_last: Callable[[], None], tap_only: bool = False,
                 is_down: Optional[Callable[[str], Optional[bool]]] = None,
                 edit_chord: Optional[list[str]] = None, on_edit: Optional[Callable[[], None]] = None):
        self.shortcut = {_canon(k) for k in shortcut}
        self.dismiss_key = _canon(dismiss_key)
        self.paste_last = {_canon(k) for k in paste_last}
        self.on_down, self.on_up, self.on_other = on_down, on_up, on_other
        self.on_dismiss, self.on_paste_last = on_dismiss, on_paste_last
        self.tap_only = tap_only and len(self.shortcut) == 1 and is_modifier(next(iter(self.shortcut)))
        self.pressed: set[str] = set()
        self.chord_active = False
        self.button_active = False  # mouse push-to-talk button held
        self._paste_armed = False
        self._tap_armed = False
        # is_down(name) -> True/False from the OS, or None if unknown. Used to forget keys whose
        # release was never seen (eaten by the screenshot tool, a lock screen, an admin window);
        # otherwise a "held" ghost key makes every later shortcut tap look like a combination.
        self.is_down = is_down
        # Edit mode chord (fires once when all its keys are down, like paste-last).
        self.edit_chord = {_canon(k) for k in (edit_chord or [])} if on_edit else set()
        self.on_edit = on_edit
        self._edit_armed = False
        # Toggle mode: the edit fires when the chord is released with no other key pressed
        # in between, so Right Ctrl + Right Shift + arrows (selecting text) never opens an edit.
        self._edit_pending = False

    def held(self, spec: str) -> bool:
        return any(matches(spec, k) for k in self.pressed)

    def _all_held(self, specs: set[str]) -> bool:
        return all(self.held(s) for s in specs)

    def _in_shortcut(self, key: str) -> bool:
        return any(matches(s, key) for s in self.shortcut)

    def modifiers_held(self) -> bool:
        return any(is_modifier(k) for k in self.pressed)

    def _forget_ghost_keys(self, current: str) -> None:
        if self.is_down is None or not self.pressed:
            return
        ghosts = set()
        for k in self.pressed:
            if k == current:
                continue
            try:
                if self.is_down(k) is False:
                    ghosts.add(k)
            except Exception:
                pass
        if ghosts:
            log.info("forgot key(s) whose release was missed: %s", _describe_keys(ghosts))
            self.pressed -= ghosts
            if self.chord_active and not self._all_held(self.shortcut):
                self.chord_active = False
            if self._paste_armed and not self._all_held(self.paste_last):
                self._paste_armed = False
            if self._edit_armed and not self._all_held(self.edit_chord):
                self._edit_armed = False
                self._edit_pending = False

    def _in_edit_chord(self, key: str) -> bool:
        return any(matches(s, key) for s in self.edit_chord)

    def press(self, raw: str) -> None:
        key = _canon(raw)
        self._forget_ghost_keys(key)
        if key in self.pressed:
            return  # auto-repeat
        self.pressed.add(key)
        if matches(self.dismiss_key, key):
            self.on_dismiss()
        if not self._paste_armed and self._all_held(self.paste_last):
            self._paste_armed = True
            self.on_paste_last()
        if self.edit_chord and not self._edit_armed and self._all_held(self.edit_chord):
            self._edit_armed = True
            if self.tap_only:
                self._edit_pending = all(self._in_edit_chord(k) for k in self.pressed)
            else:
                self.on_edit()
                return  # in hold mode the edit chord must not also start a dictation
        elif self._edit_pending and not self._in_edit_chord(key):
            self._edit_pending = False  # another key joined: a shortcut like selecting text
        if self.tap_only:
            if self._in_shortcut(key) and len(self.pressed) == 1:
                self._tap_armed = True
            else:
                self._tap_armed = False  # another key joined: it is a shortcut, not a tap
            return
        if not self.chord_active and self._all_held(self.shortcut):
            self.chord_active = True
            if not self.button_active:
                self.on_down()
        elif self.chord_active and not self._in_shortcut(key):
            self.on_other()

    def release(self, raw: str) -> None:
        key = _canon(raw)
        self.pressed.discard(key)
        if self._edit_pending and self._in_edit_chord(key):
            self._edit_pending = False
            self.on_edit()
        if self._paste_armed and not self._all_held(self.paste_last):
            self._paste_armed = False
        if self._edit_armed and not self._all_held(self.edit_chord):
            self._edit_armed = False
        if self.tap_only:
            if self._tap_armed and self._in_shortcut(key):
                self._tap_armed = False
                if not self.button_active:
                    self.on_down()
                    self.on_up()
            elif self._in_shortcut(key) and self.pressed:
                log.info("shortcut tap ignored: other keys seen as held (%s)", _describe_keys(self.pressed))
            return
        if self.chord_active and self._in_shortcut(key) and not self._all_held(self.shortcut):
            self.chord_active = False
            if not self.button_active:
                self.on_up()

    def cancel_tap(self) -> None:
        """Something other than a key (e.g. a mouse click) happened while the tap key was down."""
        self._tap_armed = False
        self._edit_pending = False

    # The mouse button is a second trigger for the same gestures (hold, double tap,
    # triple tap). Edges are only reported when the other trigger is not already held,
    # so holding both never starts or stops a session twice. Keys typed while the
    # mouse button is held are not treated as a shortcut conflict (R9 is keyboard only).

    def button_press(self) -> None:
        if self.button_active:
            return
        self.button_active = True
        if not self.chord_active:
            self.on_down()

    def button_release(self) -> None:
        if not self.button_active:
            return
        self.button_active = False
        if not self.chord_active:
            self.on_up()


# Low-level mouse hook messages (WinUser.h) and the X button ids in mouseData's high word.
_WM_MBUTTONDOWN, _WM_MBUTTONUP = 0x0207, 0x0208
_WM_XBUTTONDOWN, _WM_XBUTTONUP = 0x020B, 0x020C
MOUSE_BUTTONS = ("middle", "x1", "x2")


def mouse_event_button(msg: int, mouse_data: int) -> Optional[tuple[str, bool]]:
    """Map a low-level mouse hook message to (button, pressed), or None for other events."""
    if msg in (_WM_MBUTTONDOWN, _WM_MBUTTONUP):
        return "middle", msg == _WM_MBUTTONDOWN
    if msg in (_WM_XBUTTONDOWN, _WM_XBUTTONUP):
        which = (mouse_data >> 16) & 0xFFFF
        name = {1: "x1", 2: "x2"}.get(which)
        if name:
            return name, msg == _WM_XBUTTONDOWN
    return None


def _key_name(key) -> str:
    from pynput.keyboard import Key, KeyCode

    if isinstance(key, Key):
        return key.name
    if isinstance(key, KeyCode):
        # Name keys by their physical key code first: the character can differ between press
        # and release (Ctrl+X presses "" but releases "x"; Shift+1 presses "!" and may
        # release "1"), and a press without a matching release leaves a "held" ghost key
        # that makes every later shortcut tap look like a combination.
        if key.vk is not None:
            if 0x41 <= key.vk <= 0x5A or 0x30 <= key.vk <= 0x39:
                return chr(key.vk).lower()
            return f"vk{key.vk}"
        if key.char:
            return _canon(key.char)
    return str(key)


_WM_KEYDOWN, _WM_KEYUP, _WM_SYSKEYDOWN, _WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
# Side-specific modifier virtual-key codes (WinUser.h).
_MODIFIER_VKS = {"ctrl_l": 0xA2, "ctrl_r": 0xA3, "ctrl": 0x11, "alt_l": 0xA4, "alt_r": 0xA5, "alt_gr": 0xA5,
                 "alt": 0x12, "shift_l": 0xA0, "shift_r": 0xA1, "shift": 0x10, "cmd": 0x5B, "cmd_l": 0x5B,
                 "cmd_r": 0x5C}


def key_vk(name: str) -> Optional[int]:
    """Virtual-key code for a tracker key name, or None if unknown."""
    name = name.lower()
    if name in _MODIFIER_VKS:
        return _MODIFIER_VKS[name]
    if name.startswith("vk") and name[2:].isdigit():
        return int(name[2:])
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    try:
        from pynput.keyboard import Key

        if name in Key.__members__:
            return Key[name].value.vk
    except Exception:
        pass
    return None


def os_key_down() -> Callable[[str], Optional[bool]]:
    """is_down(name) for ChordTracker, read from GetAsyncKeyState (the physical key state)."""
    import ctypes

    get = ctypes.WinDLL("user32").GetAsyncKeyState
    get.argtypes = [ctypes.c_int]
    get.restype = ctypes.c_short

    def is_down(name: str) -> Optional[bool]:
        vk = key_vk(name)
        if vk is None:
            return None
        if name in ("cmd", "cmd_l"):  # either Windows key
            return bool(get(0x5B) & 0x8000 or get(0x5C) & 0x8000)
        return bool(get(vk) & 0x8000)

    return is_down


def suppressible_vk(shortcut: list[str]) -> Optional[int]:
    """Virtual-key code of a single-key, non-modifier shortcut (e.g. scroll_lock), else None.

    Only such shortcuts can be blocked: blocking Ctrl or Win would break them everywhere.
    """
    if len(shortcut) != 1:
        return None
    name = normalize(shortcut[0])
    if name in MODIFIERS:
        return None
    from pynput.keyboard import Key

    if name in Key.__members__:
        return Key[name].value.vk
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    return None


class PynputHotkey:
    """Global keyboard hook feeding the ChordTracker.

    block_vk: a single-key shortcut whose key events are swallowed, so the key never
    reaches other apps and toggle keys like Scroll Lock never switch on or off.
    """

    def __init__(self, tracker: ChordTracker, block_vk: Optional[int] = None):
        self.tracker = tracker
        self.block_vk = block_vk
        self._listener = None
        self.last_event = time.monotonic()  # when the hook last saw any key (for the watchdog)

    def handle_blocked(self, msg: int, vk: int) -> bool:
        """Process one hook event for the blocked key. Returns True if it was that key."""
        if self.block_vk is None or vk != self.block_vk:
            return False
        name = next(iter(self.tracker.shortcut))
        try:
            if msg in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
                self.tracker.press(name)
            elif msg in (_WM_KEYUP, _WM_SYSKEYUP):
                self.tracker.release(name)
        except Exception:
            log.exception("hotkey blocked-key handler failed")
        return True

    def start(self) -> None:
        from pynput import keyboard

        def win32_filter(msg, data):
            self.last_event = time.monotonic()
            if self.handle_blocked(msg, data.vkCode):
                self._listener.suppress_event()  # raises inside pynput; the key is swallowed
            return True

        def on_press(key):
            self.last_event = time.monotonic()
            try:
                self.tracker.press(_key_name(key))
            except Exception:
                log.exception("hotkey press handler failed")

        def on_release(key):
            self.last_event = time.monotonic()
            try:
                self.tracker.release(_key_name(key))
            except Exception:
                log.exception("hotkey release handler failed")

        extra = {}
        if self.block_vk is not None and sys.platform == "win32":
            extra["win32_event_filter"] = win32_filter
            log.info("shortcut key blocked from other apps (vk 0x%02X)", self.block_vk)
        self._listener = keyboard.Listener(on_press=on_press, on_release=on_release, **extra)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()

    def restart(self) -> None:
        """Install a fresh hook (after Windows silently dropped the old one)."""
        self.stop()
        t = self.tracker
        t.pressed.clear()  # key-ups were missed while the hook was gone
        t.chord_active = t._paste_armed = t._tap_armed = t._edit_armed = t._edit_pending = False
        self.last_event = time.monotonic()
        self.start()


class SerialDispatcher:
    """Runs hotkey callbacks one at a time, in order, on a worker thread.

    The keyboard hook must answer Windows quickly: a low-level hook that takes longer than
    about a second (LowLevelHooksTimeout) is removed by Windows without any notice, and the
    app never sees a key again. Starting or stopping a recording can take that long (opening
    the mic, waiting for a paste in progress), so the hook only queues the work here.
    """

    def __init__(self, name: str = "hotkey-events"):
        self._q: "queue.Queue[Optional[Callable[[], None]]]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True, name=name)
        self._thread.start()

    def wrap(self, fn: Callable[[], None]) -> Callable[[], None]:
        return lambda: self._q.put(fn)

    def _run(self) -> None:
        while True:
            fn = self._q.get()
            if fn is None:
                return
            try:
                fn()
            except Exception:
                log.exception("hotkey callback failed")

    def wait_idle(self, timeout: float = 2.0) -> None:
        """For tests: wait until everything queued so far has run."""
        done = threading.Event()
        self._q.put(done.set)
        done.wait(timeout)

    def stop(self) -> None:
        self._q.put(None)


_MOUSE_VKS = {0x01, 0x02, 0x04, 0x05, 0x06}
_KEY_VKS = [vk for vk in range(0x08, 0xFF) if vk not in _MOUSE_VKS]


def async_key_presses() -> Callable[[], set[int]]:
    """A poller that returns the virtual keys that went down since its last call, read with
    GetAsyncKeyState: a channel independent of the hook, used to notice a dead hook."""
    import ctypes

    get = ctypes.WinDLL("user32").GetAsyncKeyState
    get.argtypes = [ctypes.c_int]
    get.restype = ctypes.c_short
    down: set[int] = {vk for vk in _KEY_VKS if get(vk) & 0x8000}

    def poll() -> set[int]:
        nonlocal down
        now_down, rose = set(), set()
        for vk in _KEY_VKS:
            state = get(vk)
            if state & 0x8000:
                now_down.add(vk)
                if vk not in down:
                    rose.add(vk)
            elif state & 1:  # pressed and released between two polls
                rose.add(vk)
        down = now_down
        return rose

    return poll


class HookWatchdog:
    """Notices when the keyboard hook has stopped receiving keys and reinstalls it.

    If the poller saw a key go down but the hook reported nothing since then (allowing
    `grace` seconds for it to catch up), the hook is gone.
    """

    def __init__(self, hook, poll: Callable[[], Iterable[int]], clock: Callable[[], float] = time.monotonic,
                 interval: float = 0.2, grace: float = 1.5, slack: float = 0.4):
        self.hook, self.poll, self.clock = hook, poll, clock
        self.interval, self.grace, self.slack = interval, grace, slack
        self._pending: Optional[float] = None  # when unconfirmed key activity was first seen
        self.restarts = 0
        self._stop = threading.Event()

    def check(self) -> bool:
        """One poll. Returns True if the hook was found dead and reinstalled."""
        now = self.clock()
        if self.poll() and self._pending is None:
            self._pending = now
        if self._pending is None:
            return False
        if self.hook.last_event >= self._pending - self.slack:
            self._pending = None  # the hook saw it too
            return False
        if now - self._pending < self.grace:
            return False
        self._pending = None
        self.restarts += 1
        log.warning("keyboard hook stopped receiving keys (Windows removed it); reinstalling (%d)",
                    self.restarts)
        try:
            self.hook.restart()
        except Exception:
            log.exception("could not reinstall the keyboard hook")
        return True

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.wait(self.interval):
                try:
                    self.check()
                except Exception:
                    log.exception("hook watchdog check failed")

        threading.Thread(target=loop, daemon=True, name="hook-watchdog").start()

    def stop(self) -> None:
        self._stop.set()


class PynputMouseTrigger:
    """Global mouse hook that turns one mouse button into the push-to-talk trigger.

    With suppress on (default), that button's clicks are swallowed so they do not also
    do their normal job, such as Back in a browser for the side button x1.
    """

    def __init__(self, tracker: ChordTracker, button: str, suppress: bool = True):
        if button not in MOUSE_BUTTONS:
            raise ValueError(f"mouse button must be one of {MOUSE_BUTTONS}, got {button!r}")
        self.tracker = tracker
        self.button = button
        self.suppress = suppress
        self._listener = None

    def handle(self, msg: int, mouse_data: int) -> bool:
        """Process one hook event. Returns True when it was our button (caller may suppress)."""
        hit = mouse_event_button(msg, mouse_data)
        if not hit or hit[0] != self.button:
            return False
        try:
            if hit[1]:
                self.tracker.button_press()
            else:
                self.tracker.button_release()
        except Exception:
            log.exception("mouse trigger handler failed")
        return True

    def start(self) -> None:
        if sys.platform != "win32":
            log.warning("mouse push-to-talk is only supported on Windows; ignoring mouse_button")
            return
        from pynput import mouse

        def win32_filter(msg, data):
            if self.handle(msg, data.mouseData) and self.suppress:
                self._listener.suppress_event()  # raises inside pynput; the event is dropped
            return True

        self._listener = mouse.Listener(win32_event_filter=win32_filter)
        self._listener.daemon = True
        self._listener.start()
        log.info("mouse push-to-talk on button %s%s", self.button, " (clicks suppressed)" if self.suppress else "")

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
