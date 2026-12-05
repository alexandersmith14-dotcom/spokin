"""User settings, loaded from a JSON file with defaults for anything missing."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)


def default_config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "ptt-dictation"


@dataclass
class Config:
    # Hotkey and gestures (R1, R2, R10, R36)
    shortcut: list[str] = field(default_factory=lambda: ["ctrl", "cmd"])  # cmd = Windows key
    dismiss_key: str = "esc"
    paste_last_shortcut: list[str] = field(default_factory=lambda: ["alt", "shift", "v"])
    debounce_ms: int = 500
    other_key_window_ms: int = 1000  # R9
    # "hold" = hold to talk (double tap for hands-free); "toggle" = press to start, press to stop.
    trigger_mode: str = "hold"
    # Swallow a single-key shortcut (e.g. scroll_lock) so other apps never see it
    # and toggle keys never switch on or off. Ignored for multi-key or modifier shortcuts.
    block_shortcut_key: bool = False
    # Optional mouse push-to-talk: "x1" / "x2" (side buttons) or "middle"; null = off.
    mouse_button: str | None = None
    mouse_button_suppress: bool = True  # swallow that button's normal click (e.g. browser Back)

    # Recording (R17, R20)
    sample_rate: int = 16000
    chunk_ms: int = 100
    # Microphones to use, most preferred first (full Windows names). The first one connected is
    # used; if none is, the Windows default mic. Empty = always the Windows default.
    mic_priority: list[str] = field(default_factory=list)
    quiet_mic_rms: float = 0.01      # a recording that never gets louder than this: mic too quiet
    max_duration_ms: int = 6 * 60 * 1000

    # Transcription (R24, R26)
    model: str = "small"
    fallback_model: str = "base.en"
    # Cloud accuracy mode: send recordings to an OpenAI-compatible endpoint (e.g. the FreeLLMAPI
    # gateway on this PC) and use the local model only if it fails. Off: nothing leaves the PC.
    cloud_transcription: bool = False
    cloud_url: str = "http://127.0.0.1:31415/v1"  # FreeLLMAPI desktop app (the Docker version uses :3001)
    cloud_api_key: str = ""
    cloud_model: str = "whisper-large-v3"
    cloud_timeout_s: float = 8.0
    device: str = "auto"  # auto, cpu, cuda
    language: str | None = "en"  # None = detect on each dictation
    detect_languages: list[str] = field(default_factory=list)  # with detection: only these (["en", "es"])
    processing_timeout_ms: int = 15000
    # Incremental transcription: while recording, transcribe finished stretches at pauses
    # so only the last stretch is left when you stop.
    incremental: bool = True
    incremental_min_s: float = 4.0   # shortest stretch worth sending early
    pause_ms: int = 300              # how long a pause must last to cut there
    pause_rms: float = 0.01          # below this level counts as a pause
    # R27: if the transcript stops this long before the end of the audio and the
    # remaining tail is louder than tail_speech_rms (not just silence), retry the tail once.
    partial_loss_ms: int = 1500
    tail_speech_rms: float = 0.01
    tail_speech_min_ms: int = 300  # this much loud audio after the transcript ends counts as lost speech

    # Gates (R13): how long to wait for the text inserter before failing
    inserter_wait_ms: int = 3000

    # Formatting (R28 to R32)
    remove_fillers: bool = True   # drop um/uh/hmm and accidental repeats
    voice_commands: bool = True   # "comma", "question mark", "new line", "new paragraph", ...
    drop_phantoms: bool = True   # drop lines Whisper invents on silence ("Thanks for watching!")
    ignored_phrases: list[str] = field(default_factory=list)  # your own: dropped as whole sentences
    vocabulary: list[str] = field(default_factory=list)  # names/terms Whisper should expect
    # Auto-learn: when you fix a name or term we just pasted, offer to add it to `vocabulary`.
    auto_learn: bool = True
    learn_declined: list[str] = field(default_factory=list)  # words you said No to: never asked again
    # Edit mode: select text, press edit_shortcut, say what to change ("shorter", "more formal").
    # Uses the LLM gateway at cloud_url / cloud_api_key; models tried in order, never "auto".
    edit_mode: bool = True
    # Live preview: words appear in a bubble above the pill while you speak (local model only).
    live_preview: bool = True
    preview_interval_ms: int = 1200
    preview_after_s: float = 0.0  # stay hidden until the dictation is this long (only long ones)
    preview_first_ms: int = 1000  # first preview this soon after you start, then every preview_interval_ms
    preview_linger_ms: int = 1200  # keep the bubble up this long after you stop
    preview_max_s: float = 10.0  # only the last stretch is previewed on long dictations
    # A small separate model on 2 cores, so previews never make the real result wait
    # (measured: sharing the main model delayed the final text by 0.5 to 0.8 s).
    preview_model: str = "base.en"
    edit_shortcut: list[str] = field(default_factory=lambda: ["ctrl_r", "shift_r"])
    edit_models: list[str] = field(default_factory=lambda: ["llama-3.3-70b-fp8-fast", "gemini-flash-lite"])
    edit_timeout_s: float = 10.0
    snippets: dict[str, str] = field(default_factory=dict)
    dictionary: dict[str, str] = field(default_factory=dict)
    messaging_apps: list[str] = field(
        default_factory=lambda: ["slack.exe", "discord.exe", "teams.exe", "ms-teams.exe", "whatsapp.exe",
                                 "telegram.exe", "signal.exe"]
    )

    # Gates (R15)
    deny_apps: list[str] = field(default_factory=list)

    # Insertion (R34, R38)
    clipboard_restore_ms: int = 300
    # Mark pasted text so Windows keeps it out of clipboard history (Win+V) and cloud sync.
    private_clipboard: bool = True
    # Dictation history (tray > History): text of recent dictations, plus the recording of any
    # that were not pasted (cancelled, failed, crash) so they can be transcribed later.
    history_enabled: bool = True
    history_keep_days: int = 7
    # Keep the recordings of pasted dictations too (newest 50), for "Better transcript".
    history_keep_audio: bool = True
    better_model: str = "medium"  # used by History > Better transcript; loaded only when used
    # Apps that read the clipboard late after Ctrl+V (terminals, Electron, browsers):
    # wait longer before putting the old clipboard back, or they paste the old one.
    slow_paste_apps: list[str] = field(
        default_factory=lambda: ["windowsterminal.exe", "conhost.exe", "openconsole.exe", "code.exe",
                                 "cursor.exe", "slack.exe", "teams.exe", "ms-teams.exe", "discord.exe",
                                 "chrome.exe", "msedge.exe", "firefox.exe"]
    )
    slow_paste_restore_ms: int = 2000
    play_sound: bool = True

    # UI
    error_display_ms: int = 1500

    def __post_init__(self) -> None:
        if not 200 <= self.debounce_ms <= 1000:
            log.warning("debounce_ms %s outside 200..1000, clamping", self.debounce_ms)
            self.debounce_ms = max(200, min(1000, self.debounce_ms))
        self.trigger_mode = str(self.trigger_mode).lower()
        if self.trigger_mode not in ("hold", "toggle"):
            log.warning("trigger_mode %r not hold or toggle; using hold", self.trigger_mode)
            self.trigger_mode = "hold"
        if self.mouse_button is not None:
            self.mouse_button = str(self.mouse_button).lower()
            if self.mouse_button not in ("x1", "x2", "middle"):
                log.warning("mouse_button %r not one of x1, x2, middle; mouse push-to-talk off",
                            self.mouse_button)
                self.mouse_button = None
        self.shortcut = [k.lower() for k in self.shortcut]
        self.paste_last_shortcut = [k.lower() for k in self.paste_last_shortcut]
        self.edit_shortcut = [k.lower() for k in self.edit_shortcut]
        if isinstance(self.language, str):
            self.language = self.language.strip().lower() or None
            if self.language in ("auto", "detect"):
                self.language = None
        self.detect_languages = [str(c).strip().lower() for c in self.detect_languages if str(c).strip()]
        self.edit_models = [m for m in self.edit_models if str(m).strip() and str(m).strip() != "auto"]
        self.messaging_apps = [a.lower() for a in self.messaging_apps]
        self.deny_apps = [a.lower() for a in self.deny_apps]
        self.slow_paste_apps = [a.lower() for a in self.slow_paste_apps]
        self.mic_priority = [str(m).strip() for m in self.mic_priority if str(m).strip()]

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or default_config_dir() / "config.json"
        if not path.exists():
            cfg = cls()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
            log.info("Wrote default config to %s", path)
            return cfg
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        unknown = set(raw) - known
        if unknown:
            log.warning("Ignoring unknown config keys: %s", sorted(unknown))
        cfg = cls(**{k: v for k, v in raw.items() if k in known})
        from . import credstore

        if raw.get("cloud_api_key"):
            # an older version (or a hand edit) left the key in the file: move it out
            if credstore.store.set(raw["cloud_api_key"]):
                raw["cloud_api_key"] = ""
                path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
                log.info("moved the cloud API key from config.json to Windows Credential Manager")
        else:
            cfg.cloud_api_key = credstore.store.get() or ""
        return cfg
