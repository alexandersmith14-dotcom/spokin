"""Dictation states and the allowed transitions between them (spec section 3)."""

from __future__ import annotations

from enum import Enum


class State(str, Enum):
    IDLE = "idle"
    INITIALIZING = "initializing"
    LISTENING = "listening"
    STOPPING = "stopping"
    PROCESSING = "processing"
    ERROR = "error"
    DISMISSED = "dismissed"


ACTIVE = {State.INITIALIZING, State.LISTENING, State.STOPPING, State.PROCESSING}
CAPTURING = {State.INITIALIZING, State.LISTENING}
BUSY = {State.STOPPING, State.PROCESSING}
RESTING = {State.IDLE, State.ERROR, State.DISMISSED}

ALLOWED: dict[State, set[State]] = {
    State.IDLE: {State.INITIALIZING},
    State.INITIALIZING: {State.LISTENING, State.ERROR, State.DISMISSED},
    State.LISTENING: {State.STOPPING, State.DISMISSED, State.ERROR},
    State.STOPPING: {State.PROCESSING, State.IDLE, State.DISMISSED, State.ERROR},
    State.PROCESSING: {State.IDLE, State.ERROR, State.DISMISSED},
    State.ERROR: {State.IDLE, State.INITIALIZING},
    State.DISMISSED: {State.IDLE, State.INITIALIZING},
}


class IllegalTransition(RuntimeError):
    pass
