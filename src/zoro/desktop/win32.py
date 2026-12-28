"""Win32 calls for the zoro-uia and highlight threads (ctypes only, D53).

Private WinDLL instances: setting argtypes here never changes prototypes that the shell,
voice or workspace code set on ctypes.windll.
"""

import ctypes
import os
from ctypes import wintypes

from zoro.desktop.backend import DesktopError
from zoro.desktop.geometry import Monitor, Rect, absolute_input
from zoro.desktop.keys import Stroke

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_QUERY_LIMITED = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25
_GA_ROOT = 2
_GW_OWNER = 4
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_CLOAKED = 14
_TITLE_CHARS = 512

user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.AreDpiAwarenessContextsEqual.restype = wintypes.BOOL
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_MONITOR_PROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)
user32.EnumDisplayMonitors.argtypes = [
    wintypes.HDC,
    ctypes.c_void_p,
    _MONITOR_PROC,
    wintypes.LPARAM,
]
shcore.GetDpiForMonitor.argtypes = [
    wintypes.HMONITOR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.UINT),
    ctypes.POINTER(wintypes.UINT),
]
shcore.GetDpiForMonitor.restype = ctypes.c_long
dwmapi.DwmGetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
advapi32.OpenProcessToken.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
]
advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

_MOUSE, _KEYBOARD = 0, 1
_MOVE, _LEFTDOWN, _LEFTUP, _VIRTUALDESK, _ABSOLUTE = 0x1, 0x2, 0x4, 0x4000, 0x8000
_KEYUP, _UNICODE, _EXTENDED = 0x2, 0x4, 0x1
_EXTENDED_KEYS = frozenset({0x2E, 0x26, 0x28, 0x25, 0x27, 0x24, 0x23})


def set_thread_per_monitor_v2() -> None:
    if not user32.SetThreadDpiAwarenessContext(PER_MONITOR_AWARE_V2):
        raise DesktopError("desktop_unavailable", "Per-monitor DPI awareness unavailable")


def thread_is_per_monitor_v2() -> bool:
    return bool(
        user32.AreDpiAwarenessContextsEqual(
            user32.GetThreadDpiAwarenessContext(), PER_MONITOR_AWARE_V2
        )
    )


def window_handles(limit: int) -> list[int]:
    """Visible, uncloaked, unowned, non-tool top-level windows with a title, front to back."""
    found: list[int] = []

    def visit(hwnd: int, _: int) -> bool:
        if (
            user32.IsWindowVisible(hwnd)
            and not user32.GetWindow(hwnd, _GW_OWNER)
            and not user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW
            and user32.GetWindowTextLengthW(hwnd) > 0
            and not _cloaked(hwnd)
        ):
            found.append(hwnd)
        return len(found) < limit

    user32.EnumWindows(_ENUM_PROC(visit), 0)
    return found


def _cloaked(hwnd: int) -> bool:
    value = wintypes.DWORD()
    result = dwmapi.DwmGetWindowAttribute(
        hwnd, _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value)
    )
    return result == 0 and value.value != 0


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def window_title(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(_TITLE_CHARS + 1)
    user32.GetWindowTextW(hwnd, buffer, _TITLE_CHARS + 1)
    return buffer.value


def window_rect(hwnd: int) -> Rect:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def is_window(hwnd: int) -> bool:
    return bool(user32.IsWindow(hwnd))


def foreground() -> int:
    hwnd = user32.GetForegroundWindow()
    return int(user32.GetAncestor(hwnd, _GA_ROOT) or 0) if hwnd else 0


def bring_to_front(hwnd: int) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return foreground() == hwnd


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_MAX_ANCESTRY = 16


def descends_from(pid: int, ancestor: int) -> bool:
    """True for the ancestor itself or any process below it (parent links, at most 16 deep).

    An unreadable process table counts as descending: refusing is the safe direction."""
    if pid == ancestor:
        return True
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == _INVALID_HANDLE:
        return True
    parents: dict[int, int] = {}
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    current = pid
    for _ in range(_MAX_ANCESTRY):
        parent = parents.get(current)
        if parent is None or parent == 0 or parent == current:
            return False
        if parent == ancestor:
            return True
        current = parent
    return False


def process_name(pid: int) -> str:
    handle = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value).casefold()
    finally:
        kernel32.CloseHandle(handle)


def integrity(pid: int | None) -> int | None:
    """Mandatory integrity level RID of a process (None = Zoro), or None if unreadable."""
    handle = (
        kernel32.GetCurrentProcess()
        if pid is None
        else kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    )
    if not handle:
        return None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            needed = wintypes.DWORD()
            advapi32.GetTokenInformation(
                token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed)
            )
            if not 0 < needed.value <= 256:
                return None
            buffer = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(
                token, _TOKEN_INTEGRITY_LEVEL, buffer, needed, ctypes.byref(needed)
            ):
                return None
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            count = advapi32.GetSidSubAuthorityCount(sid)[0]
            return int(advapi32.GetSidSubAuthority(sid, count - 1)[0])
        finally:
            kernel32.CloseHandle(token)
    finally:
        if pid is not None:
            kernel32.CloseHandle(handle)


def monitors() -> list[Monitor]:
    found: list[Monitor] = []

    def visit(handle: int, _: int, __: object, ___: int) -> bool:
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            x, y = wintypes.UINT(), wintypes.UINT()
            failed = shcore.GetDpiForMonitor(handle, 0, ctypes.byref(x), ctypes.byref(y))
            box = info.rcMonitor
            found.append(
                Monitor(
                    index=len(found),
                    rect=(box.left, box.top, box.right, box.bottom),
                    dpi=96 if failed else int(x.value),  # MDT_EFFECTIVE_DPI
                    primary=bool(info.dwFlags & 1),
                )
            )
        return len(found) < 16

    user32.EnumDisplayMonitors(None, None, _MONITOR_PROC(visit), 0)
    return found


def virtual_desktop(screens: list[Monitor]) -> Rect:
    return (
        min(m.rect[0] for m in screens),
        min(m.rect[1] for m in screens),
        max(m.rect[2] for m in screens),
        max(m.rect[3] for m in screens),
    )


def _send(events: list[INPUT]) -> None:
    array = (INPUT * len(events))(*events)
    if user32.SendInput(len(events), array, ctypes.sizeof(INPUT)) != len(events):
        raise DesktopError("desktop_input_blocked", "Windows blocked the input")


def click(x: int, y: int) -> None:
    nx, ny = absolute_input(x, y, virtual_desktop(monitors()))
    flags = _ABSOLUTE | _VIRTUALDESK
    _send(
        [
            INPUT(_MOUSE, _INPUTUNION(mi=MOUSEINPUT(nx, ny, 0, flags | _MOVE, 0, 0))),
            INPUT(_MOUSE, _INPUTUNION(mi=MOUSEINPUT(nx, ny, 0, flags | _LEFTDOWN, 0, 0))),
            INPUT(_MOUSE, _INPUTUNION(mi=MOUSEINPUT(nx, ny, 0, flags | _LEFTUP, 0, 0))),
        ]
    )


def type_strokes(strokes: tuple[Stroke, ...]) -> None:
    events: list[INPUT] = []
    for kind, value in strokes:
        if kind == "vk":
            assert isinstance(value, int)
            extended = _EXTENDED if value in _EXTENDED_KEYS else 0
            for up in (0, _KEYUP):
                events.append(INPUT(_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(value, 0, extended | up))))
        else:
            assert isinstance(value, str)
            data = value.encode("utf-16-le")
            for index in range(0, len(data), 2):
                unit = int.from_bytes(data[index : index + 2], "little")
                for up in (0, _KEYUP):
                    events.append(
                        INPUT(_KEYBOARD, _INPUTUNION(ki=KEYBDINPUT(0, unit, _UNICODE | up)))
                    )
    _send(events)
