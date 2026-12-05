"""Start-at-login shortcut and restarting the app (Windows)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

SHORTCUT_NAME = "Spokin.lnk"
OLD_SHORTCUT_NAMES = ("Push-to-Talk Dictation.lnk",)  # from before the app was named Spokin
PROJECT_DIR = Path(__file__).resolve().parents[1]


def windowless_python() -> Path:
    """pythonw.exe of the environment this app runs in (the venv, not the base Python)."""
    for candidate in (Path(sys.prefix) / "Scripts" / "pythonw.exe", Path(sys.executable).with_name("pythonw.exe")):
        if candidate.exists():
            return candidate
    return Path(sys.executable)


def startup_folder() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def shortcut_path() -> Path:
    return startup_folder() / SHORTCUT_NAME


def _old_shortcuts() -> list[Path]:
    return [startup_folder() / n for n in OLD_SHORTCUT_NAMES]


def is_enabled() -> bool:
    return shortcut_path().exists() or any(p.exists() for p in _old_shortcuts())


def _make_shortcut(path: Path) -> None:
    import comtypes.client as cc

    shell = cc.CreateObject("WScript.Shell", dynamic=True)
    lnk = shell.CreateShortcut(str(path))
    lnk.TargetPath = str(windowless_python())
    lnk.Arguments = "-m ptt_dictation"
    lnk.WorkingDirectory = str(PROJECT_DIR)
    lnk.Description = "Spokin: push-to-talk dictation"
    lnk.Save()


def set_enabled(enabled: bool) -> None:
    path = shortcut_path()
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        _make_shortcut(path)
        for old in _old_shortcuts():  # don't start twice
            old.unlink(missing_ok=True)
        log.info("start at login: on (%s)", path)
    else:
        for p in [path, *_old_shortcuts()]:
            if p.exists():
                p.unlink()
                log.info("start at login: off (%s removed)", p.name)


def relaunch() -> None:
    """Start a fresh copy that waits for this one to exit (used after saving settings)."""
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([str(windowless_python()), "-m", "ptt_dictation", "--wait-for-previous"],
                     cwd=str(PROJECT_DIR), creationflags=flags, close_fds=True)
