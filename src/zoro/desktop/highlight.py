"""Point before acting (5.2): a click-through, topmost outline around one element (D57).

Each outline is a WS_EX_LAYERED | WS_EX_TRANSPARENT popup whose window region is only a frame,
so input passes through it and the element stays visible. It lives on its own short thread
with its own message loop; close() only posts WM_QUIT, so the asyncio loop never waits.
"""

import ctypes
import threading
from ctypes import wintypes

from zoro.desktop import win32
from zoro.desktop.geometry import Rect, frame, monitor_for

BORDER = 4
_CLASS = "ZoroTargetOutline"
_EX = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
# WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
_WS_POPUP = 0x80000000
_WM_QUIT = 0x0012
_SW_SHOWNOACTIVATE = 4
_LWA_ALPHA = 2
_RGN_DIFF = 4
_ORANGE = 0x00008CFF  # COLORREF 0x00BBGGRR

user32 = win32.user32
kernel32 = win32.kernel32
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE,
    ctypes.c_void_p,
]  # fmt: skip
user32.CreateWindowExW.restype = wintypes.HWND
user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD
]  # fmt: skip
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.CreateRectRgn.argtypes = [ctypes.c_int] * 4
gdi32.CreateRectRgn.restype = wintypes.HRGN
gdi32.CombineRgn.argtypes = [wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

_registered = threading.Lock()
_class_ready = False


def _register() -> None:
    global _class_ready
    with _registered:
        if _class_ready:
            return
        wc = WNDCLASSW(
            lpfnWndProc=ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p).value,
            hInstance=kernel32.GetModuleHandleW(None),
            hbrBackground=gdi32.CreateSolidBrush(_ORANGE),  # Kept for the process lifetime.
            lpszClassName=_CLASS,
        )
        if not user32.RegisterClassW(ctypes.byref(wc)) and ctypes.get_last_error() != 1410:
            raise OSError("RegisterClassW failed")  # 1410: class already exists
        _class_ready = True


class Outline:
    def __init__(self, rect: Rect, owner: "LayeredHighlighter"):
        self._rect = rect
        self._owner = owner
        self._ready = threading.Event()
        self._thread_id = 0
        self.hwnd = 0
        self._thread = threading.Thread(target=self._run, name="zoro-highlight", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def _run(self) -> None:
        try:
            win32.set_thread_per_monitor_v2()  # Same physical pixels as the UIA worker.
            self._thread_id = kernel32.GetCurrentThreadId()
            _register()
            screens = win32.monitors()
            index = monitor_for(self._rect, screens)
            bounds = screens[index].rect if index is not None else win32.virtual_desktop(screens)
            left, top, right, bottom = frame(self._rect, bounds, BORDER)
            width, height = right - left, bottom - top
            hwnd = user32.CreateWindowExW(
                _EX, _CLASS, "Zoro target", _WS_POPUP, left, top, width, height,
                None, None, kernel32.GetModuleHandleW(None), None,
            )  # fmt: skip
            if not hwnd:
                return
            self.hwnd = hwnd
            user32.SetLayeredWindowAttributes(hwnd, 0, 235, _LWA_ALPHA)
            outer = gdi32.CreateRectRgn(0, 0, width, height)
            inner = gdi32.CreateRectRgn(BORDER, BORDER, width - BORDER, height - BORDER)
            gdi32.CombineRgn(outer, outer, inner, _RGN_DIFF)
            gdi32.DeleteObject(inner)
            user32.SetWindowRgn(hwnd, outer, True)  # The system owns the region now.
            user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
        finally:
            self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.DestroyWindow(hwnd)
            self.hwnd = 0
            self._owner._forget(self)

    def close(self) -> None:
        """Post WM_QUIT; the outline thread destroys its window. Never waits."""
        if self._thread_id and self._thread.is_alive():
            user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)

    def wait(self, timeout_s: float = 2.0) -> None:
        self._thread.join(timeout_s)


class LayeredHighlighter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: set[Outline] = set()

    def show(self, rect: Rect) -> Outline:
        outline = Outline(rect, self)
        with self._lock:
            if outline.hwnd:
                self._open.add(outline)
        return outline

    def _forget(self, outline: Outline) -> None:
        with self._lock:
            self._open.discard(outline)

    def close_all(self) -> None:
        """Called off the loop at shutdown: close every outline and wait for its thread."""
        with self._lock:
            outlines = list(self._open)
        for outline in outlines:
            outline.close()
        for outline in outlines:
            outline.wait()
