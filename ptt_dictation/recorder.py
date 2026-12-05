"""Microphone capture with sounddevice (spec 4.3)."""

from __future__ import annotations

import logging
import threading
from typing import Optional

import numpy as np

from . import mics
from .ports import ChunkSink, MicUnavailable

log = logging.getLogger(__name__)


class SoundDeviceRecorder:
    def __init__(self, sample_rate: int = 16000, chunk_ms: int = 100, priority: Optional[list[str]] = None):
        self.sample_rate = sample_rate
        self.blocksize = int(sample_rate * chunk_ms / 1000)
        self.priority = list(priority or [])
        self.current_mic: Optional[str] = None  # name of the mic the last recording used
        self._changed: Optional[str] = None
        self._stream = None
        self._lock = threading.Lock()
        self._level = 0.0

    @property
    def level(self) -> float:
        return self._level

    def check_available(self) -> None:
        import sounddevice as sd

        mics.refresh_if_stale()
        if len(mics.candidates(self.priority)) > 1:
            return  # one of the listed mics is connected
        try:
            info = sd.query_devices(None, kind="input")
        except Exception as e:
            raise MicUnavailable(str(e)) from e
        if not info or info.get("max_input_channels", 0) < 1:
            raise MicUnavailable("no input device")

    def start(self, session_id: str, sink: ChunkSink) -> None:
        import sounddevice as sd

        index = 0

        def callback(indata, frames, time_info, status):  # runs on the audio thread
            nonlocal index
            if status:
                log.debug("audio status: %s", status)
            mono = indata[:, 0].copy()
            self._level = float(min(1.0, np.sqrt(np.mean(mono * mono)) * 8))
            try:
                sink(session_id, index, mono)
            except Exception:  # never let an error escape into the audio driver
                log.exception("audio chunk handler failed")
            index += 1

        with self._lock:
            if self._stream is not None:
                self._close()
            mics.refresh_if_stale()
            error: Optional[Exception] = None
            for choice in mics.candidates(self.priority):
                stream = None
                try:
                    stream = sd.InputStream(samplerate=self.sample_rate, channels=1, dtype="float32",
                                            blocksize=self.blocksize, callback=callback,
                                            **mics.stream_kwargs(choice))
                    stream.start()
                except Exception as e:
                    log.warning("could not open mic %r: %s", choice.name, e)
                    error = e
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    continue
                self._stream = stream
                mics.retain()
                self._mic_used(choice.name)
                return
            raise MicUnavailable(str(error) if error else "no input device")

    def _mic_used(self, name: str) -> None:
        if name == self.current_mic:
            return
        first = self.current_mic is None
        self.current_mic = name
        log.info("recording from %s", name)
        if not first:
            self._changed = name

    def pop_mic_change(self) -> Optional[str]:
        """The mic's name if this recording uses a different mic than the last one, once."""
        name, self._changed = self._changed, None
        return name

    def _close(self) -> None:
        try:
            self._stream.stop()  # stop() waits for pending callbacks, so all chunks are delivered
            self._stream.close()
        finally:
            self._stream = None
            self._level = 0.0
            mics.release()

    def stop(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._close()
