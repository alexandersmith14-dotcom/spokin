"""The dictation controller: owns state, gesture timing, gates, and the session pipeline.

Spec sections 3 and 4. Every public method is safe to call from any thread.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from .config import Config
from .formatter import Formatter
from . import history as H
from .keys import KeyCommand
from .ports import (
    Executor,
    Foreground,
    Indicator,
    Inserter,
    MicUnavailable,
    Recorder,
    Sound,
    Transcriber,
    TranscriptionError,
)
from .scheduler import Scheduler, TimerHandle
from .state import ALLOWED, BUSY, CAPTURING, RESTING, IllegalTransition, State

log = logging.getLogger(__name__)
_DIGITAL_SILENCE = 1e-5  # a muted mic delivers exact zeros (or nearly)
_SILENT_MIC_MS = 2000    # warn while still listening once this much audio was pure silence


@dataclass
class LastInsert:
    """The last thing we pasted, while "scratch that" / "revert" can still act on it."""
    app: Optional[str]
    text: str              # what was pasted
    raw: str = ""          # what Whisper heard before cleanup
    session: Optional[str] = None


class Controller:
    def __init__(
        self,
        config: Config,
        scheduler: Scheduler,
        recorder: Recorder,
        transcriber: Transcriber,
        formatter: Formatter,
        inserter: Inserter,
        foreground: Foreground,
        indicator: Indicator,
        executor: Executor,
        sound: Sound,
        marker_path: Optional[Path] = None,
        partial_executor: Optional[Executor] = None,
        journal: Optional["H.History"] = None,
    ) -> None:
        self.cfg = config
        self.clock = scheduler
        self.recorder = recorder
        self.transcriber = transcriber
        self.formatter = formatter
        self.inserter = inserter
        self.foreground = foreground
        self.indicator = indicator
        self.executor = executor
        self.sound = sound
        self.marker_path = marker_path
        self.journal = journal  # dictation history + saved recordings (optional)
        self.learner = None  # auto-learn watcher (learn.CorrectionWatcher), set by the app
        # (audio, sample_rate) -> ms of voice in it. The app sets a voice detector (Silero VAD);
        # without one, loud 30 ms frames are counted, which mistakes a noisy mic for speech.
        self.speech_detector = None
        # Incremental transcription: pieces cut at pauses are transcribed while still recording.
        self.partial_executor = partial_executor if config.incremental else None
        self._levels: list[float] = []       # RMS of each chunk, for pause detection
        self._cut = 0                         # first chunk not yet sent as a piece
        self._pieces: list[Optional[str]] = []  # piece texts in order; None = pending or failed
        self._pieces_failed = False
        self._piece_busy = False
        self._piece_idle = threading.Event()
        self._piece_idle.set()

        self._lock = threading.RLock()
        self.state = State.IDLE
        self.locked = False
        self.session_id: Optional[str] = None
        self.start_ms = 0.0
        self.start_app: Optional[str] = None
        self.chunks: list[np.ndarray] = []
        self._pending_chunks: deque = deque()  # filled on the audio thread, see on_chunk
        self.last_transcript: Optional[str] = None
        # (app, text) of the last thing we pasted, while "scratch that" can still remove it
        self._last_insert: Optional[LastInsert] = None
        self.better_transcriber: Optional[Transcriber] = None  # History > Better transcript
        self.history: list[tuple[str, State]] = []  # (session_id, state) transitions, for tests/logs
        self.notices: list[str] = []
        self._last_busy_notice_ms = -1e12
        self._tap_timer: Optional[TimerHandle] = None
        self._max_timer: Optional[TimerHandle] = None
        self._proc_timer: Optional[TimerHandle] = None
        self._rest_timer: Optional[TimerHandle] = None
        self._ready_timer: Optional[TimerHandle] = None  # R13 inserter wait
        self.paused = False  # set from the tray: new sessions are not started
        self._stop_requested = False
        # Edit mode (item 23): the next session is an instruction for the selected text.
        self.edit_session = False
        self._next_is_edit = False
        self.read_selection = None  # () -> selected text or None, set by the app
        self.rewrite = None  # (instruction, text) -> edit.EditResult, set by the app
        self.selection_still = None  # (text) -> False if a different selection is now known
        # Live preview (item 24), set by the app: a local engine with transcribe_preview(),
        # its own executor, and where to show the words.
        self.preview_engine = None
        self.heard_language: Optional[str] = None  # what the engine reported for this dictation
        self.preview_executor: Optional[Executor] = None
        self.show_preview = None  # (text) -> None; "" hides
        self._preview_busy = False
        self._preview_shown = False
        self._preview_tail = ""  # latest preview of the not-yet-cut audio
        self._provisional: dict[int, str] = {}  # piece index -> preview text until it is done
        self._last_preview_ms = -1e12

        self._recover_crashed_session()

    # ------------------------------------------------------------------ helpers

    @property
    def T(self) -> int:
        return self.cfg.debounce_ms

    def _set(self, new: State, message: Optional[str] = None) -> None:
        if new not in ALLOWED[self.state]:
            raise IllegalTransition(f"{self.state.value} -> {new.value}")
        log.info("[%s] %s -> %s%s", self.session_id, self.state.value, new.value,
                 f" ({message})" if message else "")
        self.state = new
        self.history.append((self.session_id or "-", new))
        if self._preview_shown and new not in CAPTURING:
            self._preview_shown = False
            self._show_preview("")
        try:
            self.indicator.show(new.value, self.locked, message)
        except Exception:  # the indicator must never break dictation
            log.exception("indicator.show failed")

    def _nothing_heard(self) -> str:
        """Why a recording gave no text: a muted or very quiet mic, or nothing to understand."""
        peak = max(self._levels, default=0.0)
        if peak < _DIGITAL_SILENCE:
            return "mic sends no sound: check mute or input"
        if peak < self.cfg.quiet_mic_rms:
            return "mic very quiet: check mute or input"
        return "didn't catch that"

    def _notice(self, text: str) -> None:
        log.info("[%s] notice: %s", self.session_id, text)
        self.notices.append(text)
        try:
            self.indicator.show(self.state.value, self.locked, text)
        except Exception:
            log.exception("indicator.show failed")

    @staticmethod
    def _cancel(h: Optional[TimerHandle]) -> None:
        if h is not None:
            h.cancel()

    def _cancel_session_timers(self) -> None:
        for name in ("_tap_timer", "_max_timer", "_proc_timer", "_ready_timer"):
            self._cancel(getattr(self, name))
            setattr(self, name, None)

    def _settle(self, final: State, message: Optional[str] = None, persistent: bool = False) -> None:
        """Move to a terminal state and schedule the return to idle.

        persistent: stay in that state (notice stays on screen) until the next key press.
        """
        self._cancel_session_timers()
        self._clear_marker()
        # anything not finished explicitly keeps its recording so it can be transcribed later
        self._journal_finish({State.DISMISSED: H.CANCELLED, State.ERROR: H.FAILED}.get(final, H.NO_TEXT),
                             keep=True)
        if final is State.IDLE:
            self._set(State.IDLE, message)
            return
        self._set(final, message)
        self._cancel(self._rest_timer)
        if persistent:
            return
        token = self.session_id

        def back_to_idle() -> None:
            with self._lock:
                if self.session_id == token and self.state is final:
                    self._set(State.IDLE)

        delay = self.cfg.error_display_ms if final is State.ERROR else 0
        if delay:
            self._rest_timer = self.clock.call_later(delay, back_to_idle)
        else:
            back_to_idle()

    # ------------------------------------------------------------- crash marker

    def _write_marker(self) -> None:
        if self.marker_path:
            try:
                self.marker_path.parent.mkdir(parents=True, exist_ok=True)
                self.marker_path.write_text(self.session_id or "", encoding="utf-8")
            except OSError:
                log.exception("could not write session marker")

    def _clear_marker(self) -> None:
        if self.marker_path and self.marker_path.exists():
            try:
                self.marker_path.unlink()
            except OSError:
                log.exception("could not clear session marker")

    def _recover_crashed_session(self) -> None:
        if self.marker_path and self.marker_path.exists():
            stale = self.marker_path.read_text(encoding="utf-8").strip()
            log.warning("Found unfinished session %s from a previous run; discarding", stale)
            self._clear_marker()

    # ------------------------------------------------------------ hotkey input

    def key_down(self) -> None:
        with self._lock:
            now = self.clock.now_ms()
            if self.paused and self.state in RESTING:
                return
            if self.cfg.trigger_mode == "toggle":
                self._toggle_press(now)
                return
            if self.state in RESTING:
                self._start_session()
                return
            if self.state in BUSY:  # R11
                if now - self._last_busy_notice_ms >= self.T:
                    self._last_busy_notice_ms = now
                    self._notice("still processing")
                return
            # capturing
            elapsed = now - self.start_ms
            if elapsed < self.T:
                if self.locked:  # R7 triple tap
                    self._dismiss("triple tap")
                else:  # R5 double tap
                    self._cancel(self._tap_timer)
                    self._tap_timer = None
                    self.locked = True
                    log.info("[%s] locked (hands-free)", self.session_id)
                    self.indicator.show(self.state.value, True, None)
            elif self.locked:  # R6
                self._stop("locked press")
            # else: unlocked and past T while capturing: key is already held, ignore

    def _toggle_press(self, now: float) -> None:
        """Toggle mode (R1b): press to start hands-free, press again to stop. Key up is ignored."""
        if self.state in RESTING:
            self._start_session()
            if self.state in CAPTURING:
                self.locked = True
                self.indicator.show(self.state.value, True, None)
        elif self.state in BUSY:  # R11
            if now - self._last_busy_notice_ms >= self.T:
                self._last_busy_notice_ms = now
                self._notice("still processing")
        else:
            self._stop("toggle press")

    def key_up(self) -> None:
        with self._lock:
            if self.state not in CAPTURING or self.locked:  # R8 (also every key up in toggle mode)
                return
            elapsed = self.clock.now_ms() - self.start_ms
            if elapsed < self.T:  # R4
                token = self.session_id
                self._cancel(self._tap_timer)

                def tap_expired() -> None:
                    with self._lock:
                        if self.session_id == token and self.state in CAPTURING and not self.locked:
                            self._dismiss("short tap")

                self._tap_timer = self.clock.call_later(self.T, tap_expired)
            else:  # R3
                self._stop("key release")

    def other_key(self) -> None:
        """A non-shortcut key was pressed while the shortcut is held (R9)."""
        with self._lock:
            if (self.state in CAPTURING and not self.locked
                    and self.clock.now_ms() - self.start_ms < self.cfg.other_key_window_ms):
                self._dismiss("other shortcut")

    def dismiss_key(self) -> None:
        with self._lock:  # R10
            if self.state in CAPTURING or self.state in BUSY:
                self._dismiss("dismiss key")

    def edit_key(self) -> None:
        """Edit shortcut: start an edit (hands-free until you press again), or stop one."""
        with self._lock:
            if self.paused and self.state in RESTING:
                return
            if self.state in RESTING:
                if self.rewrite is None or self.read_selection is None:
                    self._notice("edit mode needs the gateway: Settings > Cloud")
                    return
                self._next_is_edit = True
                self._start_session()
                self._next_is_edit = False
                if self.state in CAPTURING:
                    self.locked = True
                    self._notice("edit: say what to change, then press again")
            elif self.state in CAPTURING:
                self._stop("edit key")
            elif self.state in BUSY:
                self._notice("still processing")

    def paste_last(self) -> None:
        with self._lock:  # R36
            text = self.last_transcript
        if not text:
            self._notice("nothing to paste")
            return
        res = self.inserter.insert(text)
        log.info("paste-last %s ok=%s", res.paste_id, res.ok)
        if res.ok:
            try:
                app = self.foreground.app_name()
            except Exception:
                app = None
            with self._lock:
                self._last_insert = LastInsert(app, text)

    # --------------------------------------------------------------- lifecycle

    def _gates(self) -> Optional[str]:
        """Return an error message if a gate fails, else None (R12, R14, R15).

        R13 (inserter ready) is checked separately because it may wait.
        """
        # R12 sign-in: not applicable, transcription is local.
        try:  # R14
            self.recorder.check_available()
        except MicUnavailable as e:
            return f"microphone unavailable: {e}"
        try:  # R15
            app = self.foreground.app_name()
            if app and app.lower() in self.cfg.deny_apps:
                return f"dictation blocked in {app}"
        except Exception:
            log.warning("deny-list check failed; allowing", exc_info=True)
        return None

    def _start_session(self) -> None:
        self._cancel(self._rest_timer)
        self.session_id = uuid.uuid4().hex[:12]  # R16
        self.locked = False
        self.chunks = []
        self._levels = []
        self._cut = 0
        self._pieces = []
        self._pieces_failed = False
        self._piece_busy = False
        self._piece_idle = threading.Event()
        self._piece_idle.set()
        self._stop_requested = False
        self.start_ms = self.clock.now_ms()
        self.edit_session, self._next_is_edit = self._next_is_edit, False
        self.heard_language: Optional[str] = None
        # first preview after preview_first_ms, later ones every preview_interval_ms
        self._last_preview_ms = self.start_ms - self.cfg.preview_interval_ms + min(
            self.cfg.preview_first_ms, self.cfg.preview_interval_ms)
        self._preview_tail = ""
        self._provisional = {}
        self._learn_stop()
        try:
            self.start_app = self.foreground.app_name()
        except Exception:
            self.start_app = None
        self._set(State.INITIALIZING)
        problem = self._gates()
        if problem:
            self._settle(State.ERROR, problem)
            return
        if not self.inserter.is_ready():  # R13
            self._wait_for_inserter()
            return
        self._begin_capture()

    def _wait_for_inserter(self) -> None:
        """R13: poll the inserter for up to inserter_wait_ms, then fail with a persistent notice."""
        token = self.session_id
        deadline = self.clock.now_ms() + self.cfg.inserter_wait_ms
        log.info("[%s] text inserter not ready; waiting up to %s ms", token, self.cfg.inserter_wait_ms)

        def poll() -> None:
            with self._lock:
                self._ready_timer = None
                if self.session_id != token or self.state is not State.INITIALIZING:
                    return
                if self.inserter.is_ready():
                    log.info("[%s] text inserter ready", token)
                    self._begin_capture()
                elif self.clock.now_ms() >= deadline:
                    self._settle(State.ERROR, "text inserter not ready", persistent=True)
                else:
                    self._ready_timer = self.clock.call_later(100, poll)

        self._ready_timer = self.clock.call_later(100, poll)

    def _begin_capture(self) -> None:
        self._write_marker()
        try:
            self.recorder.start(self.session_id, self.on_chunk)
        except MicUnavailable as e:
            self._settle(State.ERROR, f"microphone unavailable: {e}")
            return
        if self.state is not State.INITIALIZING:  # dismissed while opening
            return
        if self.journal is not None:
            try:
                self.journal.begin(self.session_id, self.start_app)
            except Exception:
                log.exception("[%s] history begin failed", self.session_id)
        self._set(State.LISTENING)
        switched = getattr(self.recorder, "pop_mic_change", lambda: None)()
        if switched:
            self._notice(f"using {switched}")
        token = self.session_id

        def max_reached() -> None:  # R20
            with self._lock:
                if self.session_id == token and self.state in CAPTURING:
                    log.info("[%s] max duration reached", token)
                    self._stop("max duration")

        self._max_timer = self.clock.call_later(self.cfg.max_duration_ms, max_reached)

    def on_chunk(self, session_id: str, index: int, samples: np.ndarray) -> None:
        """Called on the audio thread. It must never wait for the controller lock: stopping
        the recorder holds that lock while it waits for the audio thread, and a blocked
        audio callback made PortAudio force the stream closed and crash. So the chunk is
        queued, and taken in now only if the lock is free; otherwise the lock holder (or
        the next chunk) takes it in. _stop() collects whatever is left after the recorder stops."""
        self._pending_chunks.append((session_id, index, samples))  # deque: safe across threads
        if self._lock.acquire(blocking=False):
            try:
                self._drain_chunks()
            finally:
                self._lock.release()

    def _drain_chunks(self) -> None:
        """Take in queued chunks, oldest first. Call with the lock held."""
        while self._pending_chunks:
            try:
                session_id, index, samples = self._pending_chunks.popleft()
            except IndexError:
                return
            self._accept_chunk(session_id, index, samples)

    def _accept_chunk(self, session_id: str, index: int, samples: np.ndarray) -> None:
        with self._lock:  # R18
            if session_id != self.session_id:
                log.warning("dropping chunk from stale session %s", session_id)
                return
            if index < 0:
                log.warning("[%s] dropping chunk with invalid index %s", session_id, index)
                return
            if self.state not in (State.INITIALIZING, State.LISTENING, State.STOPPING):
                log.warning("[%s] dropping chunk received in state %s", session_id, self.state.value)
                return
            expected = len(self.chunks)
            if index != expected:
                log.error("[%s] chunk out of order: got %s expected %s", session_id, index, expected)
            self.chunks.append(samples)
            if self.journal is not None:
                try:
                    self.journal.add_audio(session_id, samples)
                except Exception:
                    log.exception("[%s] saving audio failed", session_id)
            self._levels.append(float(np.sqrt(np.mean(np.square(samples)))) if len(samples) else 0.0)
            if (len(self._levels) == max(1, round(_SILENT_MIC_MS / self.cfg.chunk_ms))
                    and max(self._levels) < _DIGITAL_SILENCE and self.state is State.LISTENING):
                self._notice("mic sends no sound: is it muted?")
            if self.partial_executor is not None and self.state is State.LISTENING:
                self._maybe_cut_piece()
            if self.preview_engine is not None and self.state is State.LISTENING:
                self._maybe_preview()

    # ------------------------------------------------------------- live preview

    def _show_preview(self, text: str) -> None:
        if self.show_preview is None:
            return
        try:
            self.show_preview(text)
        except Exception:
            log.exception("preview display failed")

    def _maybe_preview(self) -> None:
        """Every preview_interval_ms, transcribe the not-yet-finished stretch quickly and show
        it after the pieces already done. Skipped while a piece or an earlier preview is
        still being transcribed, so it never holds up the real result."""
        now = self.clock.now_ms()
        # Until the first words are on screen, try every preview_first_ms; then calmer.
        gap = (self.cfg.preview_interval_ms if self._preview_shown
               else min(self.cfg.preview_first_ms, self.cfg.preview_interval_ms))
        if (self._preview_busy or self.preview_executor is None
                or now - self._last_preview_ms < gap):
            return
        sr = self.cfg.sample_rate
        if (now - self.start_ms) < self.cfg.preview_after_s * 1000:
            return  # short dictations don't get a preview
        tail_chunks = self.chunks[self._cut:]
        if not tail_chunks:
            return
        tail = np.concatenate(tail_chunks).astype(np.float32, copy=False)
        if len(tail) < 0.8 * sr:
            return
        if max(self._levels[-len(tail_chunks):], default=0.0) < self.cfg.pause_rms:
            return  # only silence since the last piece: nothing new to show
        cut_short = len(tail) > self.cfg.preview_max_s * sr
        if cut_short:
            tail = tail[-int(self.cfg.preview_max_s * sr):]
        self._last_preview_ms = now
        self._preview_busy = True
        token = self.session_id
        cut = self._cut
        self.preview_executor.submit(lambda: self._preview_job(token, cut, tail, cut_short))

    def _preview_text(self) -> str:
        parts = [p if p is not None else self._provisional.get(i, "") for i, p in enumerate(self._pieces)]
        parts.append(self._preview_tail)
        return " ".join(p for p in parts if p).strip()

    def _refresh_preview(self) -> None:
        text = self._preview_text()
        if text:
            self._preview_shown = True
            self._show_preview(text)

    def _preview_job(self, token: str, cut: int, tail: np.ndarray, cut_short: bool) -> None:
        try:
            text = self.preview_engine.transcribe_preview(tail, self.cfg.sample_rate)
        except Exception as e:
            log.debug("[%s] preview failed: %s", token, e)
            text = None
        with self._lock:
            self._preview_busy = False
            if token != self.session_id or self.state not in CAPTURING or not text:
                return
            if cut != self._cut:
                return  # a piece was cut meanwhile: this audio now belongs to it
            self._preview_tail = ("… " + text) if cut_short else text
            self._refresh_preview()

    def _maybe_cut_piece(self) -> None:
        """Send the audio since the last cut for transcription if it is long enough and the
        speaker has just paused, cutting in the middle of the pause so no word is split."""
        if self._piece_busy:
            return
        sr = self.cfg.sample_rate
        pending = sum(len(c) for c in self.chunks[self._cut:])
        if pending < self.cfg.incremental_min_s * sr:
            return
        chunk_ms = max(1.0, len(self.chunks[-1]) * 1000 / sr)
        need = max(1, int(round(self.cfg.pause_ms / chunk_ms)))
        recent = self._levels[-need:]
        if len(recent) < need or max(recent) > self.cfg.pause_rms:
            return
        end = len(self.chunks) - need // 2
        if end <= self._cut:
            return
        piece = np.concatenate(self.chunks[self._cut:end]).astype(np.float32, copy=False)
        self._cut = end
        idx = len(self._pieces)
        self._pieces.append(None)
        self._provisional[idx] = self._preview_tail  # shown until the piece's real text arrives
        self._preview_tail = ""
        self._piece_busy = True
        self._piece_idle.clear()
        token, done = self.session_id, self._piece_idle
        log.debug("[%s] piece %d sent early (%.1f s)", token, idx, len(piece) / sr)
        self.partial_executor.submit(lambda: self._piece_job(token, idx, piece, done))

    def _piece_job(self, token: str, idx: int, audio: np.ndarray, done: threading.Event) -> None:
        try:
            text, _ = self._run_transcriber(audio)
        except Exception as e:
            log.warning("[%s] early piece %d failed (%s); will redo the whole recording", token, idx, e)
            text = None
        with self._lock:
            if token == self.session_id:
                if text is None:
                    self._pieces_failed = True
                else:
                    self._pieces[idx] = text.strip()
                self._piece_busy = False
                if self.state in CAPTURING and self.preview_engine is not None:
                    self._refresh_preview()
        done.set()

    def _dismiss(self, reason: str) -> None:
        log.info("[%s] dismissed: %s", self.session_id, reason)
        if self.state in CAPTURING:
            self._safe_stop_recorder()
        self._settle(State.DISMISSED, reason)

    def _safe_stop_recorder(self) -> None:
        try:
            self.recorder.stop()
        except Exception:
            log.exception("[%s] recorder.stop failed", self.session_id)

    def _stop(self, reason: str) -> None:
        if self._stop_requested:  # duplicate stop signals
            return
        if self.state is State.INITIALIZING:  # still waiting on a gate (R13): nothing recorded yet
            self._dismiss(f"{reason} before recording started")
            return
        self._stop_requested = True
        self._cancel(self._tap_timer)
        self._cancel(self._max_timer)
        log.info("[%s] stop: %s", self.session_id, reason)
        self._set(State.STOPPING)
        self._safe_stop_recorder()  # flushes remaining chunks into on_chunk
        self._drain_chunks()        # ...which may have queued them while we held the lock
        if self.state is not State.STOPPING:
            return
        if not self.chunks:
            self._notice("no audio captured")
            self._settle(State.IDLE)
            return
        audio = np.concatenate(self.chunks).astype(np.float32, copy=False)
        self._set(State.PROCESSING)
        token = self.session_id

        def timeout() -> None:  # R26
            with self._lock:
                if self.session_id == token and self.state is State.PROCESSING:
                    self._settle(State.ERROR, "transcription timed out")

        self._proc_timer = self.clock.call_later(self.cfg.processing_timeout_ms, timeout)
        if self._pieces:
            rest = (np.concatenate(self.chunks[self._cut:]).astype(np.float32, copy=False)
                    if self._cut < len(self.chunks) else np.zeros(0, np.float32))
            pieces, done = self._pieces, self._piece_idle
            self.executor.submit(lambda: self._finish_pieces_job(token, audio, rest, pieces, done))
        else:
            self.executor.submit(lambda: self._transcribe_job(token, audio))

    # ---------------------------------------------------------- transcription

    def _run_transcriber(self, audio: np.ndarray) -> tuple[str, Optional[float]]:
        fn = getattr(self.transcriber, "transcribe_detailed", None)
        if fn is not None:
            t = fn(audio, self.cfg.sample_rate)
            if getattr(t, "language", None):
                self.heard_language = t.language
            return t.text, t.covered_s
        return self.transcriber.transcribe(audio, self.cfg.sample_rate), None

    def _retry_tail(self, token: str, audio: np.ndarray, text: str, covered_s: Optional[float]) -> str:
        """R27: if the transcript stops well before the audio ends and the tail holds sound
        (not silence), log a partial-loss warning and transcribe the tail once more."""
        sr = self.cfg.sample_rate
        if covered_s is None or not text:
            return text
        duration_s = len(audio) / sr
        if (duration_s - covered_s) * 1000 <= self.cfg.partial_loss_ms:
            return text
        tail = audio[max(0, int((covered_s - 0.25) * sr)):]  # small overlap so no word is cut
        # Is there really speech after the transcript ends? Measure only past the overlap (which
        # holds the end of the last word) and count short frames that are loud enough, so a pause
        # before stopping never looks like lost speech.
        after = audio[int((covered_s + 0.3) * sr):]
        speech_ms = 0
        detector = getattr(self, "speech_detector", None)
        if detector is not None:
            try:
                speech_ms = int(detector(after, sr))
            except Exception:
                log.debug("speech detector failed; using loudness", exc_info=True)
                detector = None
        if detector is None:
            frame = int(0.03 * sr)
            if len(after) >= frame:
                frames = after[: len(after) // frame * frame].reshape(-1, frame)
                speech_ms = int(np.count_nonzero(np.sqrt(np.mean(np.square(frames), axis=1))
                                                 > self.cfg.tail_speech_rms) * 30)
        if speech_ms < self.cfg.tail_speech_min_ms:
            return text  # just trailing silence or noise
        log.warning("[%s] partial loss: transcript covers %.1f s of %.1f s; retrying the tail once",
                    token, covered_s, duration_s)
        try:
            extra, _ = self._run_transcriber(tail)
        except Exception as e:
            log.warning("[%s] tail retry failed: %s; keeping the first result", token, e)
            return text
        extra = _drop_overlap(text, extra.strip())
        # near-silence can make Whisper invent a sentence: no more words than the speech allows
        if extra and len(extra.split()) > max(2, speech_ms // 1000 * 5 + 2):
            log.info("[%s] tail retry gave more words than the tail holds; ignored", token)
            return text
        if extra:
            log.info("[%s] tail retry recovered %d chars", token, len(extra))
            return f"{text} {extra}"
        return text

    def _finish_pieces_job(self, token: str, audio: np.ndarray, rest: np.ndarray,
                           pieces: list, done: threading.Event) -> None:
        """Incremental path: wait for the early piece in flight, transcribe only what is left,
        and join. Falls back to the whole recording if any early piece failed."""
        done.wait(self.cfg.processing_timeout_ms / 1000)
        with self._lock:
            ok = token == self.session_id and not self._pieces_failed and all(p is not None for p in pieces)
            parts = list(pieces)
        if not ok:
            self._transcribe_job(token, audio)
            return
        try:
            if len(rest) >= self.cfg.sample_rate * 0.2:
                tail, covered = self._run_transcriber(rest)
                parts.append(self._retry_tail(token, rest, tail, covered).strip())
            text, err = " ".join(p for p in parts if p), None
            log.info("[%s] joined %d early piece(s) + final part", token, len(pieces))
        except TranscriptionError as e:
            text, err = None, str(e)
        except Exception as e:
            log.exception("[%s] transcriber crashed", token)
            text, err = None, f"transcription failed: {e}"
        self._on_transcript(token, text, err)

    def _transcribe_job(self, token: str, audio: np.ndarray) -> None:
        try:
            text, covered = self._run_transcriber(audio)
            text = self._retry_tail(token, audio, text, covered)
            err = None
        except TranscriptionError as e:
            text, err = None, str(e)
        except Exception as e:  # unexpected engine failure
            log.exception("[%s] transcriber crashed", token)
            text, err = None, f"transcription failed: {e}"
        self._on_transcript(token, text, err)

    def _on_transcript(self, token: str, text: Optional[str], err: Optional[str]) -> None:
        with self._lock:
            if token != self.session_id or self.state is not State.PROCESSING:
                log.info("discarding stale result for session %s", token)  # R29-style
                return
            if err is not None:
                self._settle(State.ERROR, err)
                return
            raw = (text or "").strip()
            if not raw:
                self._notice(self._nothing_heard())
                self._settle(State.IDLE)
                return
            try:
                app = self.foreground.app_name()
            except Exception:
                app = None
            if app != self.start_app:
                log.info("[%s] focus changed %s -> %s; inserting into current focus", token,
                         self.start_app, app)
            if self.edit_session:
                self._begin_edit(token, raw, app)
                return
            try:
                before = self.foreground.text_before_cursor()
            except Exception:
                before = None
            language = self.heard_language or self.cfg.language
            if language and not language.startswith("en"):
                log.info("[%s] heard language: %s", token, language)
            result = self.formatter.format(raw, app_name=app, text_before_cursor=before, language=language)
            command_only = (result.scratch or result.revert
                            or (result.keys is not None or result.press_enter) and not result.text.strip())
            if command_only:
                self._journal_finish("command", record=False)  # commands leave no history
            if result.scratch:
                self._replace_last(token, app, before, revert=False)
                return
            if result.revert:
                self._replace_last(token, app, before, revert=True)
                return
            if result.keys is not None and not result.text.strip():
                self._press(token, result.keys)
                return
            if result.press_enter and not result.text.strip():
                self._press(token, KeyCommand(("enter",)))
                return
            if not result.text.strip():
                self._notice(self._nothing_heard())
                self._settle(State.IDLE)
                return
            self.last_transcript = result.text  # R37
            if not self.inserter.is_ready():
                self._journal_finish(H.PASTE_FAILED, result.text, app)
                self._settle(State.ERROR, "inserter unavailable, use paste-last")
                return
            slow = bool(app) and app.lower() in self.cfg.slow_paste_apps
            res = self.inserter.insert(result.text, press_enter=result.press_enter,
                                       restore_ms=self.cfg.slow_paste_restore_ms if slow else None)
            log.info("[%s] insert %s into %s (%d chars%s) via %s ok=%s %s", token, res.paste_id, app or "?",
                     len(result.text), ", slow paste" if slow else "", res.method, res.ok, res.detail)
            self._journal_finish(H.PASTED if res.ok else H.PASTE_FAILED, result.text, app, raw=raw,
                                 keep=res.ok and self.cfg.history_keep_audio)
            if not res.ok:
                self._last_insert = None
                self._settle(State.ERROR, "insert failed, use paste-last")
                return
            # after Enter or other keys the text may be sent or focus moved: no scratching it
            self._last_insert = (None if (result.press_enter or result.keys)
                                 else LastInsert(app, result.text, raw, token))
            if self._last_insert is not None and self.learner is not None:
                try:
                    self.learner.watch(result.text, before, app)
                except Exception:
                    log.exception("auto-learn watch failed")
            if result.keys is not None:
                time.sleep(0.05)  # let the paste land before the keys
                if not self._send_keys(token, result.keys):
                    self._settle(State.ERROR, "key press failed")
                    return
            self._success_sound()
            self._settle(State.IDLE)

    # ---------------------------------------------------------------- history

    # ------------------------------------------------------------------ edit mode

    def _begin_edit(self, token: str, instruction: str, app: Optional[str]) -> None:
        """Called with the lock held, state PROCESSING. The slow part runs on the executor."""
        self._journal_finish("command", record=False)  # the selected text is not kept in history
        if app != self.start_app:
            self._settle(State.ERROR, "focus changed, not editing")
            return
        self._cancel(self._proc_timer)

        def timeout() -> None:
            with self._lock:
                if self.session_id == token and self.state is State.PROCESSING:
                    self._settle(State.ERROR, "edit timed out, text unchanged")

        self._proc_timer = self.clock.call_later(self.cfg.edit_timeout_s * 1000 + 5000, timeout)
        self._notice("editing...")
        self.executor.submit(lambda: self._edit_job(token, instruction, app))

    def _edit_job(self, token: str, instruction: str, app: Optional[str]) -> None:
        try:
            selected = self.read_selection()
        except Exception:
            log.exception("[%s] reading the selection failed", token)
            selected = None
        if not selected or not selected.strip():
            with self._lock:
                if token == self.session_id and self.state is State.PROCESSING:
                    self._settle(State.ERROR, "select some text first")
            return
        try:
            res = self.rewrite(instruction, selected)
            err = None
        except Exception as e:  # EditError or anything unexpected
            res, err = None, str(e) or "edit failed"
        with self._lock:
            if token != self.session_id or self.state is not State.PROCESSING:
                log.info("[%s] edit result discarded (cancelled)", token)
                return
            if err is not None:
                log.warning("[%s] edit failed: %s", token, err)
                self._settle(State.ERROR, f"edit failed ({err}), text unchanged")
                return
            try:
                now_app = self.foreground.app_name()
            except Exception:
                now_app = None
            if now_app != app:
                self._settle(State.ERROR, "focus changed, not editing")
                return
            try:
                same = self.selection_still is None or self.selection_still(selected)
            except Exception:
                same = True
            if not same:
                self._settle(State.ERROR, "selection changed, text unchanged")
                return
            ins = self.inserter.insert(res.text)
            log.info("[%s] edit %s via %s (%s): %d -> %d chars ok=%s", token, ins.paste_id, res.model,
                     res.routed or "?", len(selected), len(res.text), ins.ok)
            if not ins.ok:
                self._settle(State.ERROR, "edit paste failed, text unchanged")
                return
            # "revert that" pastes the original selection back
            self._last_insert = LastInsert(app, res.text, selected, token)
            self._success_sound()
            self._settle(State.IDLE)

    def _journal_finish(self, status: str, text: str = "", app: Optional[str] = None,
                        keep: bool = False, record: bool = True, raw: str = "") -> None:
        if self.journal is None or not self.journal.is_open(self.session_id):
            return
        try:
            self.journal.finish(self.session_id, status, text, app, keep_audio=keep, record=record, raw=raw)
        except Exception:
            log.exception("[%s] history finish failed", self.session_id)

    def transcribe_recording(self, sid: str, better: bool = False) -> str:
        """Transcribe a saved recording from the history (runs on the caller's thread).
        better=True uses the bigger model (better_transcriber), loaded for this and then freed."""
        if self.journal is None:
            raise RuntimeError("history is off")
        audio = self.journal.load_audio(sid)
        if audio is None or not len(audio):
            raise RuntimeError("the recording is no longer on disk")
        if better:
            engine = self.better_transcriber
            if engine is None:
                raise RuntimeError("no better model is set up")
            try:
                raw = engine.transcribe(audio, self.cfg.sample_rate)
            finally:
                unload = getattr(engine, "unload", None)
                if unload is not None:
                    unload()
        else:
            raw, _ = self._run_transcriber(audio)
        raw = (raw or "").strip()
        text = self.formatter.format(raw).text if raw else ""
        if not text.strip():
            text = raw  # a recording that reads like a command: keep the words
        if not text:
            raise RuntimeError("no speech found in the recording")
        self.journal.update(sid, text=text, raw=raw if raw != text else "",
                            status=H.BETTER if better else H.RECOVERED)
        log.info("[%s] transcribed from history%s (%d chars)", sid, " with better model" if better else "",
                 len(text))
        return text

    # ------------------------------------------------------- spoken commands

    def _success_sound(self) -> None:
        if self.cfg.play_sound:
            try:
                self.sound.success()
            except Exception:
                log.exception("sound failed")

    def _send_keys(self, token: str, cmd: KeyCommand) -> bool:
        if set(self.cfg.shortcut) <= set(cmd.keys):
            log.info("[%s] refusing keys %s: they would trigger dictation", token, cmd.keys)
            return False
        ok = self.inserter.press_keys(cmd.keys, cmd.times)
        log.info("[%s] keys %s x%d ok=%s", token, "+".join(cmd.keys), cmd.times, ok)
        return ok

    def _press(self, token: str, cmd: KeyCommand) -> None:
        """Called with the lock held, in PROCESSING."""
        if not self._send_keys(token, cmd):
            self._settle(State.ERROR, "key press failed")
            return
        self._last_insert = None  # the cursor or focus may have moved
        self._success_sound()
        self._settle(State.IDLE)

    def _learn_stop(self) -> None:
        if self.learner is not None:
            try:
                self.learner.stop()
            except Exception:
                log.exception("auto-learn stop failed")

    def _replace_last(self, token: str, app: Optional[str], before: Optional[str], revert: bool) -> None:
        """"scratch that": remove the last dictation with Backspace. "revert": also paste back
        exactly what Whisper heard. Only if that text is still right before the cursor."""
        verb = "revert" if revert else "scratch"
        last = self._last_insert
        if last is None:
            self._notice(f"nothing to {verb}")
            self._settle(State.IDLE)
            return
        if app != last.app:
            self._notice(f"nothing to {verb} here")
            self._settle(State.IDLE)
            return
        if revert and (not last.raw or last.raw == last.text.strip()):
            self._notice("nothing was cleaned up")
            self._settle(State.IDLE)
            return
        if before is not None and not _still_before_cursor(last.text, before):
            log.info("[%s] %s refused: text before cursor no longer ends with last dictation", token, verb)
            self._notice(f"text changed, not {'reverting' if revert else 'scratching'}")
            self._settle(State.IDLE)
            return
        n = len(last.text.replace("\r\n", "\n"))
        ok = self.inserter.press_keys(("backspace",), n)
        log.info("[%s] %s: removed %d chars in %s ok=%s", token, verb, n, app or "?", ok)
        self._last_insert = None
        if not ok:
            self._settle(State.ERROR, f"{verb} failed")
            return
        if revert:
            lead = last.text[: len(last.text) - len(last.text.lstrip())]  # keep the leading space
            original = lead + last.raw
            time.sleep(0.05)
            res = self.inserter.insert(original)
            if not res.ok:
                self._settle(State.ERROR, "revert failed, use paste-last")
                return
            self.last_transcript = original
            self._last_insert = LastInsert(app, original, "", last.session)
            if self.journal is not None and last.session:
                try:
                    self.journal.update(last.session, text=last.raw, status=H.REVERTED)
                except Exception:
                    log.exception("[%s] history update failed", token)
        self._success_sound()
        self._settle(State.IDLE, "reverted" if revert else "scratched")


def _still_before_cursor(text: str, before: str, min_seen: int = 150) -> bool:
    """True if the field still ends with `text` right before the caret. The caret reader only
    returns the last ~200 characters, so for long dictations compare what it saw."""
    def norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n")

    t, b = norm(text), norm(before)
    if b.endswith(t):
        return True
    return len(b) >= min_seen and t.endswith(b)


def _drop_overlap(text: str, extra: str, max_words: int = 5) -> str:
    """Remove words at the start of `extra` that repeat the end of `text` (from the tail overlap)."""
    def norm(w: str) -> str:
        return "".join(ch for ch in w.lower() if ch.isalnum())

    head, tail = text.split(), extra.split()
    for k in range(min(max_words, len(head), len(tail)), 0, -1):
        if [norm(w) for w in head[-k:]] == [norm(w) for w in tail[:k]]:
            return " ".join(tail[k:])
    # the overlap caught only the end of the last word: "intended" then "Tended"
    if head and tail:
        last, first = norm(head[-1]), norm(tail[0])
        if len(first) >= 2 and len(last) > len(first) and last.endswith(first):
            return " ".join(tail[1:])
    return extra
