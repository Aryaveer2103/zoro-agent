"""One shell per user session: a named Win32 mutex (D15)."""

import ctypes
from ctypes import wintypes
from typing import Any

from zoro import platform
from zoro.platform import Feature, PlatformUnavailable, System

_ERROR_ALREADY_EXISTS = 183


def _kernel32() -> Any:
    platform.require(Feature.SHELL)  # D127: before kernel32 loads.
    if platform.current() is not System.WINDOWS:  # Linux: unix_instance.UnixSingleInstance.
        raise PlatformUnavailable(Feature.SHELL, reason="the named-mutex singleton is Windows-only")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateMutexW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


class SingleInstance:
    def __init__(self, name: str):
        self._name = name
        self._handle: int | None = None

    def acquire(self) -> bool:
        """True if this is the only holder; the handle is kept until release()."""
        api = _kernel32()
        handle = api.CreateMutexW(None, False, self._name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            api.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            _kernel32().CloseHandle(handle)
