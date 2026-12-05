"""Microphone choice: a priority list with fallback, and noticing when mics come and go.

Mics are named by their full Windows name ("Headset Microphone (Bose QC35 II Hands-Free)").
A mic in the priority list is opened through WASAPI with sample-rate conversion on, because
WASAPI reports full names (MME cuts them at 31 characters) and can deliver Whisper's 16 kHz
from any mic. With an empty list, or when none of the listed mics is connected, the app uses
the Windows default mic, as before.

PortAudio reads the device list once, so a headset connected later is invisible until it is
re-read. Windows tells us when audio devices are added, removed or the default changes
(IMMNotificationClient); we only mark the list as stale then, and re-read it (about 30 ms)
the next time a recording starts and no stream is open.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from dataclasses import dataclass
from typing import Iterator, Optional

log = logging.getLogger(__name__)

# Inputs that are not microphones: they record what the PC plays.
_NOT_MICS = ("stereo mix", "what u hear", "wave out mix", "loopback")

_lock = threading.RLock()
_open_streams = 0
_stale = threading.Event()


@dataclass(frozen=True)
class Choice:
    device: Optional[int]  # PortAudio index; None = Windows default
    name: str              # what to show the user
    wasapi: bool           # open with WASAPI sample-rate conversion


DEFAULT_NAME = "Windows default microphone"


def is_mic_name(name: str) -> bool:
    low = name.lower()
    return not any(k in low for k in _NOT_MICS)


def order_candidates(priority: list[str], available: dict[str, int]) -> list[tuple[str, int]]:
    """The listed mics that are connected, in priority order. Names match case-insensitively."""
    by_lower = {n.lower(): (n, i) for n, i in available.items()}
    out, seen = [], set()
    for want in priority:
        hit = by_lower.get(want.strip().lower())
        if hit and hit[1] not in seen:
            out.append(hit)
            seen.add(hit[1])
    return out


def mark_stale() -> None:
    _stale.set()


def refresh_if_stale(force: bool = False) -> bool:
    """Re-read the device list if Windows reported a change and nothing is recording."""
    import sounddevice as sd

    with _lock:
        if not (force or _stale.is_set()) or _open_streams:
            return False
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            log.exception("could not re-read the audio device list")
            return False
        _stale.clear()
        log.info("audio devices changed; device list re-read")
        return True


def wasapi_inputs() -> dict[str, int]:
    """Full name -> PortAudio index of every WASAPI microphone."""
    import sounddevice as sd

    try:
        api = next(i for i, h in enumerate(sd.query_hostapis()) if "wasapi" in h["name"].lower())
    except StopIteration:
        return {}
    out: dict[str, int] = {}
    for i, d in enumerate(sd.query_devices()):
        if d["hostapi"] == api and d["max_input_channels"] > 0 and is_mic_name(d["name"]):
            out.setdefault(d["name"], i)
    return out


def list_mics(refresh: bool = True) -> list[str]:
    """Names of the microphones connected now, for the Settings window."""
    if refresh:
        refresh_if_stale(force=True)
    return sorted(wasapi_inputs())


def watching() -> bool:
    return _watcher is not None


def candidates(priority: list[str]) -> list[Choice]:
    """What to try, in order: the connected listed mics, then the Windows default."""
    out = []
    if priority:
        try:
            found = order_candidates(priority, wasapi_inputs())
            if not watching() and (not found or found[0][0].lower() != priority[0].strip().lower()):
                # No change notices from Windows: look again in case the preferred mic was connected.
                if refresh_if_stale(force=True):
                    found = order_candidates(priority, wasapi_inputs())
            out = [Choice(i, n, True) for n, i in found]
        except Exception:
            log.exception("could not list microphones; using the Windows default")
    out.append(Choice(None, DEFAULT_NAME, False))
    return out


def stream_kwargs(choice: Choice) -> dict:
    import sounddevice as sd

    kw: dict = {"device": choice.device}
    if choice.wasapi:
        kw["extra_settings"] = sd.WasapiSettings(auto_convert=True)
    return kw


@contextlib.contextmanager
def stream_open() -> Iterator[None]:
    """Count open streams, so the device list is never re-read under one."""
    global _open_streams
    with _lock:
        _open_streams += 1
    try:
        yield
    finally:
        with _lock:
            _open_streams -= 1


def retain() -> None:
    global _open_streams
    with _lock:
        _open_streams += 1


def release() -> None:
    global _open_streams
    with _lock:
        _open_streams = max(0, _open_streams - 1)


# ------------------------------------------------------------ device notifications

_watcher = None


def watch_devices() -> bool:
    """Ask Windows to tell us when audio devices change. Returns False if not possible."""
    global _watcher
    if _watcher is not None:
        return True
    try:
        import comtypes  # noqa: F401  first import sets up COM on the calling (main) thread, not ours

        _watcher = _DeviceWatcher()
        _watcher.start()
        return True
    except Exception:
        log.warning("cannot watch for audio device changes; new mics are found after a restart",
                    exc_info=True)
        _watcher = None
        return False


class _DeviceWatcher:
    """Registers an IMMNotificationClient on its own COM (MTA) thread."""

    def __init__(self):
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None
        self._stop = threading.Event()

    def start(self) -> None:
        t = threading.Thread(target=self._run, daemon=True, name="audio-device-watch")
        t.start()
        self._ready.wait(5)
        if self._error is not None:
            raise self._error

    def _run(self) -> None:
        try:
            import comtypes
            from comtypes import COMMETHOD, GUID, HRESULT, IUnknown, COMObject
            from ctypes import POINTER, Structure, c_int, c_uint32, c_ulong, c_wchar_p

            try:
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            except OSError:
                pass  # COM already set up on this thread; device callbacks arrive either way

            class PROPERTYKEY(Structure):
                _fields_ = [("fmtid", GUID), ("pid", c_ulong)]

            class IMMNotificationClient(IUnknown):
                _iid_ = GUID("{7991EEC9-7E89-4D85-8390-6C703CEC60C0}")
                _methods_ = [
                    COMMETHOD([], HRESULT, "OnDeviceStateChanged", (["in"], c_wchar_p), (["in"], c_uint32)),
                    COMMETHOD([], HRESULT, "OnDeviceAdded", (["in"], c_wchar_p)),
                    COMMETHOD([], HRESULT, "OnDeviceRemoved", (["in"], c_wchar_p)),
                    COMMETHOD([], HRESULT, "OnDefaultDeviceChanged", (["in"], c_int), (["in"], c_int),
                              (["in"], c_wchar_p)),
                    COMMETHOD([], HRESULT, "OnPropertyValueChanged", (["in"], c_wchar_p),
                              (["in"], PROPERTYKEY)),
                ]

            class IMMDeviceEnumerator(IUnknown):
                _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
                _methods_ = [
                    COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int), (["in"], c_uint32),
                              (["out"], POINTER(POINTER(IUnknown)))),
                    COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int), (["in"], c_int),
                              (["out"], POINTER(POINTER(IUnknown)))),
                    COMMETHOD([], HRESULT, "GetDevice", (["in"], c_wchar_p),
                              (["out"], POINTER(POINTER(IUnknown)))),
                    COMMETHOD([], HRESULT, "RegisterEndpointNotificationCallback",
                              (["in"], POINTER(IMMNotificationClient))),
                    COMMETHOD([], HRESULT, "UnregisterEndpointNotificationCallback",
                              (["in"], POINTER(IMMNotificationClient))),
                ]

            class Client(COMObject):
                _com_interfaces_ = [IMMNotificationClient]

                def OnDeviceStateChanged(self, device_id, state):
                    mark_stale()
                    return 0

                def OnDeviceAdded(self, device_id):
                    mark_stale()
                    return 0

                def OnDeviceRemoved(self, device_id):
                    mark_stale()
                    return 0

                def OnDefaultDeviceChanged(self, flow, role, device_id):
                    mark_stale()
                    return 0

                def OnPropertyValueChanged(self, device_id, key):
                    return 0  # fires constantly (volume, names); not a device change

            enum = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
                                             IMMDeviceEnumerator, comtypes.CLSCTX_ALL)
            client = Client()
            enum.RegisterEndpointNotificationCallback(client)
            log.info("watching for audio device changes")
        except BaseException as e:
            self._error = e
            self._ready.set()
            return
        self._ready.set()
        self._stop.wait()  # keep the thread (and the COM objects) alive
        try:
            enum.UnregisterEndpointNotificationCallback(client)
        except Exception:
            pass
