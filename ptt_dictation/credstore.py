"""Keep the cloud/gateway API key in Windows Credential Manager instead of config.json.

Credential Manager encrypts stored secrets with your Windows sign-in (DPAPI), so the key is
not lying around as plain text in a settings file that backups, sync tools or other
programs might pick up. Seen in Control Panel > Credential Manager > Windows Credentials
as "Spokin/cloud_api_key".

`store` is what the app uses; tests replace it with MemoryStore so they never touch your
real credentials.
"""

from __future__ import annotations

import logging
import sys
from typing import Optional

log = logging.getLogger(__name__)

TARGET = "Spokin/cloud_api_key"


class MemoryStore:
    """For tests, and for platforms without Credential Manager (keeps the key in memory)."""

    available = False

    def __init__(self, value: str = "") -> None:
        self.value = value

    def get(self) -> Optional[str]:
        return self.value or None

    def set(self, value: str) -> bool:
        self.value = value
        return False  # not persisted: the caller keeps the key in the file instead


class WindowsCredentialStore:
    available = True
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2  # this PC only, never roamed with the profile
    ERROR_NOT_FOUND = 1168

    def __init__(self, target: str = TARGET) -> None:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                        ("LastWritten", FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
                        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

        self._ct, self._C = ctypes, CREDENTIALW
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        a.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
        a.CredReadW.restype = wintypes.BOOL
        a.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        a.CredWriteW.restype = wintypes.BOOL
        a.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        a.CredDeleteW.restype = wintypes.BOOL
        a.CredFree.argtypes = [ctypes.c_void_p]
        self._a, self.target = a, target

    def get(self) -> Optional[str]:
        ct = self._ct
        p = ct.POINTER(self._C)()
        if not self._a.CredReadW(self.target, self.CRED_TYPE_GENERIC, 0, ct.byref(p)):
            err = ct.get_last_error()
            if err != self.ERROR_NOT_FOUND:
                log.warning("reading the API key from Credential Manager failed (error %s)", err)
            return None
        try:
            c = p.contents
            return ct.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le") or None
        finally:
            self._a.CredFree(p)

    def set(self, value: str) -> bool:
        """Store (or with "" delete) the key. True if Credential Manager now holds it."""
        ct = self._ct
        if not value:
            if not self._a.CredDeleteW(self.target, self.CRED_TYPE_GENERIC, 0):
                err = ct.get_last_error()
                if err != self.ERROR_NOT_FOUND:
                    log.warning("removing the API key from Credential Manager failed (error %s)", err)
            return True
        blob = value.encode("utf-16-le")
        buf = (ct.c_ubyte * len(blob)).from_buffer_copy(blob)
        c = self._C()
        c.Type = self.CRED_TYPE_GENERIC
        c.TargetName = self.target
        c.UserName = "Spokin"
        c.CredentialBlobSize = len(blob)
        c.CredentialBlob = ct.cast(buf, ct.POINTER(ct.c_ubyte))
        c.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        if not self._a.CredWriteW(ct.byref(c), 0):
            log.warning("saving the API key to Credential Manager failed (error %s)", ct.get_last_error())
            return False
        return True


def _default():
    if sys.platform == "win32":
        try:
            return WindowsCredentialStore()
        except Exception:
            log.warning("Credential Manager unavailable; the API key stays in config.json", exc_info=True)
    return MemoryStore()


store = _default()
