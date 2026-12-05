"""Notification-area (tray) icon: shows the state and offers Pause, Settings, Open log, Quit."""

from __future__ import annotations

import logging
import os
from typing import Callable

log = logging.getLogger(__name__)

_STATE_COLORS = {
    "idle": (84, 110, 122),
    "paused": (158, 158, 158),
    "initializing": (97, 97, 97),
    "listening": (46, 125, 50),
    "stopping": (109, 76, 65),
    "processing": (239, 108, 0),
    "error": (198, 40, 40),
    "dismissed": (84, 110, 122),
}
_STATE_TEXT = {
    "idle": "ready",
    "paused": "paused",
    "initializing": "starting",
    "listening": "listening",
    "stopping": "finishing",
    "processing": "transcribing",
    "error": "error",
    "dismissed": "ready",
}


def make_icon_image(state: str, size: int = 64):
    """A round badge with a simple microphone, coloured by state."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, size - 2, size - 2), fill=_STATE_COLORS.get(state, _STATE_COLORS["idle"]) + (255,))
    s = size / 64
    white = (255, 255, 255, 255)
    d.rounded_rectangle((25 * s, 12 * s, 39 * s, 38 * s), radius=7 * s, fill=white)     # mic head
    d.arc((18 * s, 22 * s, 46 * s, 46 * s), start=0, end=180, fill=white, width=max(2, int(3 * s)))
    d.line((32 * s, 46 * s, 32 * s, 52 * s), fill=white, width=max(2, int(3 * s)))      # stand
    d.line((24 * s, 52 * s, 40 * s, 52 * s), fill=white, width=max(2, int(3 * s)))
    if state == "paused":
        d.line((14 * s, 14 * s, 50 * s, 50 * s), fill=white, width=max(2, int(4 * s)))
    return img


class TrayIcon:
    def __init__(self, shortcut_text: str, on_pause_toggle: Callable[[bool], None],
                 on_settings: Callable[[], None], on_quit: Callable[[], None], log_path: str,
                 on_history: Callable[[], None] | None = None,
                 on_cheatsheet: Callable[[], None] | None = None):
        self.shortcut_text = shortcut_text
        self.on_pause_toggle = on_pause_toggle
        self.on_settings = on_settings
        self.on_history = on_history
        self.on_cheatsheet = on_cheatsheet
        self.on_quit = on_quit
        self.log_path = log_path
        self.paused = False
        self._state = "idle"
        self._icon = None

    def _title(self) -> str:
        state = "paused" if self.paused else self._state
        return f"Spokin: {_STATE_TEXT.get(state, state)} ({self.shortcut_text})"

    def start(self) -> None:
        import pystray

        def toggle_pause(icon, item):
            self.paused = not self.paused
            self.on_pause_toggle(self.paused)
            self._refresh()

        def open_log(icon, item):
            try:
                os.startfile(self.log_path)  # opens in the default text editor
            except OSError:
                log.exception("could not open log")

        menu = pystray.Menu(
            pystray.MenuItem(lambda item: self._title(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Pause dictation", toggle_pause, checked=lambda item: self.paused),
            pystray.MenuItem("History...", lambda icon, item: self.on_history and self.on_history(),
                             visible=lambda item: self.on_history is not None),
            pystray.MenuItem("What can I say?", lambda icon, item: self.on_cheatsheet and self.on_cheatsheet(),
                             visible=lambda item: self.on_cheatsheet is not None),
            pystray.MenuItem("Settings...", lambda icon, item: self.on_settings(), default=True),
            pystray.MenuItem("Open log", open_log),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda icon, item: self.on_quit()),
        )
        self._icon = pystray.Icon("ptt-dictation", make_icon_image("idle"), self._title(), menu)
        self._icon.run_detached()

    def set_state(self, state: str) -> None:
        if state in ("dismissed",):
            state = "idle"
        if state != self._state:
            self._state = state
            self._refresh()

    def _refresh(self) -> None:
        if self._icon is None:
            return
        try:
            self._icon.icon = make_icon_image("paused" if self.paused else self._state)
            self._icon.title = self._title()
        except Exception:
            log.exception("tray refresh failed")

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
