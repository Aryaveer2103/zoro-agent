"""One shell per user session: a named Win32 mutex (D15)."""

import ctypes
import threading
from collections.abc import Callable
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
    api.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateEventW.restype = wintypes.HANDLE
    api.SetEvent.argtypes = [wintypes.HANDLE]
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


class SingleInstance:
    def __init__(self, name: str):
        self._name = name
        self._handle: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _event(self, api: Any) -> int:
        """The signal "show your window" (D228), named like the mutex."""
        handle = api.CreateEventW(None, False, False, self._name + "-show")
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        return int(handle)

    def show_other(self) -> None:
        """A second start: the running shell brings up its window."""
        api = _kernel32()
        handle = self._event(api)
        api.SetEvent(handle)
        api.CloseHandle(handle)

    def on_show(self, show: Callable[[], None]) -> None:
        api = _kernel32()
        handle = self._event(api)

        def wait() -> None:
            while not self._stop.is_set():
                if api.WaitForSingleObject(handle, 500) == 0 and not self._stop.is_set():
                    show()
            api.CloseHandle(handle)

        self._thread = threading.Thread(target=wait, name="zoro-show", daemon=True)
        self._thread.start()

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
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)
        handle, self._handle = self._handle, None
        if handle:
            _kernel32().CloseHandle(handle)
