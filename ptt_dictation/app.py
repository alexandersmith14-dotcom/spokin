"""Wire the real components together and run."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import Config, default_config_dir
from .controller import Controller
from .formatter import Formatter
from .hotkey import (ChordTracker, HookWatchdog, PynputHotkey, PynputMouseTrigger, SerialDispatcher,
                     async_key_presses, os_key_down, suppressible_vk)
from .inserter import ClipboardInserter, PynputKeyboard, default_clipboard
from .recorder import SoundDeviceRecorder
from .scheduler import RealScheduler
from .transcriber import FallbackTranscriber, WhisperTranscriber

log = logging.getLogger("ptt_dictation")


class PoolExecutor:
    def __init__(self, name: str = "transcribe") -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class WinSound:
    def success(self) -> None:
        if sys.platform == "win32":
            import winsound

            winsound.MessageBeep(winsound.MB_OK)


class ShortcutAwareKeyboard(PynputKeyboard):
    """Wait for the user to let go of modifier keys before sending Ctrl+V, so the paste
    is not combined with a still-held Win/Alt/Shift key."""

    def __init__(self, tracker: ChordTracker, max_wait_s: float = 1.5):
        super().__init__()
        self.tracker = tracker
        self.max_wait_s = max_wait_s

    def _wait(self) -> None:
        deadline = time.monotonic() + self.max_wait_s
        while self.tracker.modifiers_held() and time.monotonic() < deadline:
            time.sleep(0.02)

    def paste(self) -> None:
        self._wait()
        super().paste()

    def type(self, text: str) -> None:
        self._wait()
        super().type(text)

    def press_keys(self, keys, times: int = 1) -> None:
        self._wait()
        super().press_keys(keys, times)


def setup_logging(log_dir: Path, verbose: bool) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.FileHandler(log_dir / "app.log", encoding="utf-8")
    fh.setFormatter(fmt)
    root.handlers[:] = [fh]
    if sys.stderr is not None:  # no console when started windowless (pythonw)
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.handlers.append(sh)


def _ensure_std_streams() -> None:
    """Under pythonw there is no console: stdout/stderr are None, and libraries that print
    (model download progress bars) would crash. Send them nowhere instead."""
    import os

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


_instance_mutex = None


def _already_running(wait_s: float = 0) -> bool:
    """Single instance: a second copy would add a second set of hotkey hooks.

    The running copy owns a named mutex until it exits. wait_s > 0 (a restart) waits that
    long for the previous copy to let go before giving up.
    """
    global _instance_mutex
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _instance_mutex = kernel32.CreateMutexW(None, False, r"Local\ptt-dictation-single-instance")
    WAIT_OBJECT_0, WAIT_ABANDONED = 0x0, 0x80
    result = kernel32.WaitForSingleObject(_instance_mutex, int(wait_s * 1000))
    return result not in (WAIT_OBJECT_0, WAIT_ABANDONED)


class _TeeIndicator:
    """Sends state changes to both the on-screen pill and the tray icon."""

    def __init__(self, pill, tray):
        self.pill, self.tray = pill, tray

    def show(self, state, locked=False, message=None):
        self.pill.show(state, locked, message)
        self.tray.set_state(state)


def _start_tray(cfg: Config, cfg_path: Path, cfg_dir: Path, ui, first_run: bool):
    """Tray icon + settings window. Returns (tray, indicator to give the controller)."""
    from . import startup
    from .settings_ui import open_settings
    from .tray import TrayIcon

    shortcut_text = {"ctrl_r": "Right Ctrl"}.get("+".join(cfg.shortcut), "+".join(cfg.shortcut))
    shortcut_text = ("tap " if cfg.trigger_mode == "toggle" else "hold ") + shortcut_text

    def quit_app() -> None:
        log.info("Quit from tray")
        ui.call_soon(ui.root.destroy)

    def restart() -> None:
        log.info("Restarting to apply settings")
        startup.relaunch()
        ui.call_soon(ui.root.destroy)

    def show_settings(first: bool = False) -> None:
        ui.call_soon(lambda: open_settings(ui.root, cfg, cfg_path, first, restart,
                                           on_history=tray.on_history,
                                           transcribe=getattr(tray, "transcribe", None)))

    tray = TrayIcon(shortcut_text, on_pause_toggle=lambda paused: None,
                    on_settings=show_settings, on_quit=quit_app,
                    log_path=str(cfg_dir / "app.log"))
    try:
        tray.start()
    except Exception:
        log.exception("tray icon could not start; continuing without it")
        return None, ui
    if first_run:
        show_settings(first=True)
    return tray, _TeeIndicator(ui, tray)


def set_vocabulary(engines, words: list[str]) -> None:
    """Give every speech engine the current word list (takes effect on the next dictation)."""
    joined = ", ".join(w.strip() for w in words if w.strip())
    for e in engines:
        if e is None:
            continue
        if hasattr(e, "hotwords"):
            e.hotwords = joined or None
        if hasattr(e, "prompt"):
            e.prompt = joined[:800]


TERMINALS = {"windowsterminal.exe", "conhost.exe", "openconsole.exe", "cmd.exe", "powershell.exe",
             "pwsh.exe", "wezterm-gui.exe", "alacritty.exe", "mintty.exe"}


def _setup_edit_mode(cfg: Config, controller, foreground, inserter) -> None:
    """Item 23: rewrite the selection through the LLM gateway."""
    from .edit import rewrite, selected_text_via_clipboard

    def read_selection():
        text = foreground.selected_text()
        if text:
            return text
        try:
            app = foreground.app_name()
        except Exception:
            app = None
        if app in TERMINALS:  # Ctrl+C with nothing selected would stop the running program
            return None
        return selected_text_via_clipboard(inserter.clipboard, inserter.keyboard)

    def still_selected(text: str) -> bool:
        now = foreground.selected_text()
        return now is None or now == text  # None: can't tell (app hides its text), go ahead

    controller.read_selection = read_selection
    controller.selection_still = still_selected
    controller.rewrite = lambda instruction, text: rewrite(
        instruction, text, cfg.cloud_url, cfg.cloud_api_key, cfg.edit_models, cfg.edit_timeout_s)
    log.info("edit mode on: select text, press %s, say what to change", "+".join(cfg.edit_shortcut))


def _start_auto_learn(cfg: Config, cfg_path: Path, ui, foreground, controller, engines) -> None:
    """Item 26: offer words you correct for the word list."""
    from .learn import CorrectionWatcher
    from .settings_ui import save_config

    bubble: dict = {}

    def add(word: str) -> None:
        if word.lower() not in {w.lower() for w in cfg.vocabulary}:
            cfg.vocabulary.append(word)
            save_config(cfg_path, {"vocabulary": cfg.vocabulary})
            set_vocabulary(engines, cfg.vocabulary)
            log.info("auto-learn: word list now has %d entries", len(cfg.vocabulary))
        controller._notice("added to your words")

    def decline(word: str) -> None:
        if word.lower() not in {w.lower() for w in cfg.learn_declined}:
            cfg.learn_declined.append(word)
            save_config(cfg_path, {"learn_declined": cfg.learn_declined})

    def make_bubble() -> None:
        from .learn_ui import SuggestionBubble

        bubble["b"] = SuggestionBubble(ui.root, add, decline)

    def found(c) -> None:
        ui.call_soon(lambda: bubble["b"].offer(c) if "b" in bubble else None)

    ui.call_soon(make_bubble)
    controller.learner = CorrectionWatcher(
        foreground.text_around_cursor, foreground.app_name, found,
        known=lambda: list(cfg.vocabulary) + list(cfg.learn_declined))
    log.info("auto-learn on")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ptt-dictation", description="Hold a hotkey, speak, release.")
    p.add_argument("--config", type=Path, help="path to config.json")
    p.add_argument("--headless", action="store_true", help="no on-screen indicator")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--wait-for-previous", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    cfg_dir = default_config_dir()
    no_console = sys.stderr is None
    setup_logging(cfg_dir, args.verbose)
    _ensure_std_streams()
    if _already_running(wait_s=15 if args.wait_for_previous else 0):
        log.info("Another copy is already running; exiting.")
        return 0
    if no_console:
        log.info("Started without a console window")
    cfg_path = args.config or cfg_dir / "config.json"
    first_run = not cfg_path.exists()
    cfg = Config.load(cfg_path)

    from .foreground import NullForeground, WindowsForeground

    foreground = WindowsForeground() if sys.platform == "win32" else NullForeground()
    recorder = SoundDeviceRecorder(cfg.sample_rate, cfg.chunk_ms, cfg.mic_priority)
    if sys.platform == "win32":
        from . import mics

        mics.watch_devices()
    from .languages import model_for

    lang, among = cfg.language, cfg.detect_languages
    primary = WhisperTranscriber(model_for(cfg.model, lang), cfg.device, lang, cfg.vocabulary,
                                 detect_among=among)
    fallback = (WhisperTranscriber(model_for(cfg.fallback_model, lang), "cpu", lang, cfg.vocabulary,
                                   detect_among=among)
                if cfg.fallback_model else None)
    if lang != "en":
        log.info("language: %s", lang or ("detect among " + ", ".join(among) if among else "detect"))
    transcriber = FallbackTranscriber(primary, fallback)
    if cfg.cloud_transcription and cfg.cloud_url:
        from .cloud import CloudTranscriber

        cloud = CloudTranscriber(cfg.cloud_url, cfg.cloud_api_key, cfg.cloud_model, cfg.language,
                                 cfg.vocabulary, cfg.cloud_timeout_s)
        transcriber = FallbackTranscriber(cloud, transcriber)  # local model if the cloud fails
        log.info("cloud accuracy mode on (%s, %s); local model is the fallback", cfg.cloud_url, cfg.cloud_model)

    if args.headless:
        from .indicator import LogIndicator

        indicator = LogIndicator()
    else:
        from .indicator import TkIndicator

        indicator = TkIndicator(lambda: recorder.level)
    ui = indicator  # the Tk-backed indicator (None-safe uses below)
    tray = None
    if not args.headless:
        tray, indicator = _start_tray(cfg, cfg_path, cfg_dir, ui, first_run)

    # The tracker's callbacks need the controller, and the keyboard needs the tracker.
    holder: dict = {}
    events = SerialDispatcher()
    tracker = ChordTracker(
        cfg.shortcut, cfg.dismiss_key, cfg.paste_last_shortcut,
        # The hook only queues these; they run in order on the dispatcher thread (see
        # SerialDispatcher: a slow hook gets silently removed by Windows).
        on_down=events.wrap(lambda: holder["c"].key_down()),
        on_up=events.wrap(lambda: holder["c"].key_up()),
        on_other=events.wrap(lambda: holder["c"].other_key()),
        on_dismiss=events.wrap(lambda: holder["c"].dismiss_key()),
        on_paste_last=lambda: threading.Thread(target=holder["c"].paste_last, daemon=True).start(),
        tap_only=cfg.trigger_mode == "toggle",
        is_down=os_key_down() if sys.platform == "win32" else None,
        edit_chord=cfg.edit_shortcut if cfg.edit_mode else None,
        on_edit=events.wrap(lambda: holder["c"].edit_key()) if cfg.edit_mode else None,
    )
    inserter = ClipboardInserter(default_clipboard(cfg.private_clipboard), ShortcutAwareKeyboard(tracker),
                                 cfg.clipboard_restore_ms)

    journal = None
    if cfg.history_enabled:
        from .history import History

        try:
            journal = History(cfg_dir / "history", cfg.sample_rate, keep_days=cfg.history_keep_days)
            recovered = journal.recover()
            journal.prune()
        except Exception:
            log.exception("history unavailable; continuing without it")
            journal, recovered = None, 0
    controller = Controller(
        cfg, RealScheduler(), recorder, transcriber,
        Formatter(cfg.snippets, cfg.dictionary, cfg.messaging_apps,
                  remove_fillers=cfg.remove_fillers, voice_commands=cfg.voice_commands,
                  drop_phantoms=cfg.drop_phantoms, ignored_phrases=cfg.ignored_phrases),
        inserter, foreground, indicator, PoolExecutor(), WinSound(),
        marker_path=cfg_dir / "active_session",
        partial_executor=PoolExecutor("transcribe-early"),
        journal=journal,
    )
    if cfg.better_model and cfg.better_model != cfg.model:
        # History > Better transcript: loaded only when used, freed afterwards.
        controller.better_transcriber = WhisperTranscriber(model_for(cfg.better_model, lang), cfg.device, lang,
                                                           cfg.vocabulary, detect_among=among)
    from .transcriber import voice_ms

    controller.speech_detector = voice_ms  # lost-speech check uses a voice detector, not loudness
    holder["c"] = controller
    if cfg.live_preview and not args.headless:
        preview = WhisperTranscriber(model_for(cfg.preview_model, lang), "cpu", lang, cfg.vocabulary,
                                     cpu_threads=2, detect_among=among)
        controller.preview_engine = preview  # always local, even in cloud mode
        controller.preview_executor = PoolExecutor("preview")
        controller.show_preview = ui.preview
        ui._preview.linger_ms = cfg.preview_linger_ms
        threading.Thread(target=preview.load, daemon=True, name="preview-load").start()
    if cfg.edit_mode and cfg.cloud_url and cfg.cloud_api_key:
        _setup_edit_mode(cfg, controller, foreground, inserter)
    if cfg.auto_learn and tray is not None and sys.platform == "win32":
        engines = [primary, fallback, controller.better_transcriber, controller.preview_engine]
        if cfg.cloud_transcription and cfg.cloud_url:
            engines.append(cloud)
        _start_auto_learn(cfg, cfg_path, ui, foreground, controller, engines)
    if tray is not None:
        tray.on_pause_toggle = lambda paused: setattr(controller, "paused", paused)
        if journal is not None:
            from .history_ui import open_history

            copy_board = default_clipboard(cfg.private_clipboard)
            tray.on_history = lambda: ui.call_soon(
                lambda: open_history(ui.root, journal, copy_board.set, controller.transcribe_recording,
                                     cfg.better_model if controller.better_transcriber else ""))
            if recovered:
                indicator.show("idle", False, f"recovered {recovered} recording(s): tray > History")

    if tray is not None:
        from .cheatsheet import open_cheatsheet

        tray.on_cheatsheet = lambda: ui.call_soon(lambda: open_cheatsheet(ui.root, cfg))
        tray.transcribe = lambda audio: transcriber.transcribe(audio, cfg.sample_rate)

    # Load the main model in the background so the first dictation is fast.
    threading.Thread(target=primary.load, daemon=True, name="model-load").start()

    block_vk = suppressible_vk(cfg.shortcut) if cfg.block_shortcut_key else None
    if cfg.block_shortcut_key and block_vk is None:
        log.warning("block_shortcut_key only works with a single non-modifier key; not blocking %s",
                    "+".join(cfg.shortcut))
    hotkey = PynputHotkey(tracker, block_vk)
    hotkey.start()
    watchdog = None
    if sys.platform == "win32":
        watchdog = HookWatchdog(hotkey, async_key_presses())
        watchdog.start()
    click_watch = None
    if tracker.tap_only:
        # A mouse click while the tap key is down (Ctrl+click) is a shortcut, not a tap.
        from pynput import mouse

        click_watch = mouse.Listener(on_click=lambda x, y, b, pressed: pressed and tracker.cancel_tap())
        click_watch.daemon = True
        click_watch.start()
    mouse_trigger = None
    if cfg.mouse_button:
        mouse_trigger = PynputMouseTrigger(tracker, cfg.mouse_button, cfg.mouse_button_suppress)
        mouse_trigger.start()
    trigger = "+".join(cfg.shortcut) + (f" or mouse {cfg.mouse_button}" if cfg.mouse_button else "")
    if cfg.trigger_mode == "toggle":
        log.info("Ready. Press %s to start dictating, press again to stop, %s to cancel.",
                 trigger, cfg.dismiss_key)
    else:
        log.info("Ready. Hold %s to dictate, double-tap for hands-free, %s to cancel.",
                 trigger, cfg.dismiss_key)

    try:
        if args.headless:
            while True:
                time.sleep(3600)
        else:
            ui.run()
    except KeyboardInterrupt:
        pass
    finally:
        if tray is not None:
            tray.stop()
        if watchdog:
            watchdog.stop()
        hotkey.stop()
        events.stop()
        if mouse_trigger:
            mouse_trigger.stop()
        if click_watch:
            click_watch.stop()
        recorder.stop()
    return 0
