"""Clock and timer abstraction so gesture timing can be tested on a fake clock."""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from typing import Callable, Protocol


class TimerHandle(Protocol):
    def cancel(self) -> None: ...


class Scheduler(Protocol):
    def now_ms(self) -> float: ...
    def call_later(self, delay_ms: float, fn: Callable[[], None]) -> TimerHandle: ...


class RealScheduler:
    def now_ms(self) -> float:
        return time.monotonic() * 1000

    def call_later(self, delay_ms: float, fn: Callable[[], None]) -> TimerHandle:
        t = threading.Timer(delay_ms / 1000, fn)
        t.daemon = True
        t.start()
        return t


class _FakeHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeScheduler:
    """Deterministic clock. Timers fire only when advance() passes their due time."""

    def __init__(self) -> None:
        self._now = 0.0
        self._queue: list[tuple[float, int, _FakeHandle, Callable[[], None]]] = []
        self._seq = itertools.count()

    def now_ms(self) -> float:
        return self._now

    def call_later(self, delay_ms: float, fn: Callable[[], None]) -> _FakeHandle:
        h = _FakeHandle()
        heapq.heappush(self._queue, (self._now + delay_ms, next(self._seq), h, fn))
        return h

    def advance(self, ms: float) -> None:
        target = self._now + ms
        while self._queue and self._queue[0][0] <= target:
            due, _, h, fn = heapq.heappop(self._queue)
            self._now = due
            if not h.cancelled:
                fn()
        self._now = target

    def set(self, ms: float) -> None:
        """Advance to an absolute time."""
        self.advance(ms - self._now)
