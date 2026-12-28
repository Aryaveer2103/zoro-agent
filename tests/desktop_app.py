"""A tiny Win32 app for the Phase 5 Part A gate (standard controls, ctypes only).

Tk 8.6 exposes no UI Automation patterns, so the gate uses classic Win32 controls, which the
system UIA proxies cover (also G5's "old Win32 controls").

The test starts it detached (cmd /c start), so it is not a descendant of the test process,
which Zoro would refuse as its own (D56). Usage: pythonw desktop_app.py <info-file>. It writes
{"hwnd", "pid", "port"} there; on 127.0.0.1:<port> each line "state" gets the app's own state
as one JSON line, and "quit" closes the app.
"""

import ctypes
import json
import os
import socket
import sys
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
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
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE,
    ctypes.c_void_p,
]  # fmt: skip
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetDlgItem.restype = wintypes.HWND
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
user32.IsDialogMessageW.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

WS_OVERLAPPEDWINDOW, WS_VISIBLE, WS_CHILD, WS_TABSTOP, WS_BORDER, WS_VSCROLL = (
    0x00CF0000, 0x10000000, 0x40000000, 0x00010000, 0x00800000, 0x00200000,
)  # fmt: skip
BS_AUTOCHECKBOX, ES_PASSWORD, ES_AUTOHSCROLL, LBS_NOTIFY, CBS_DROPDOWNLIST = (
    0x3, 0x20, 0x80, 0x1, 0x3,
)  # fmt: skip
WM_COMMAND, WM_DESTROY, WM_CLOSE, WM_APP = 0x0111, 0x0002, 0x0010, 0x8000
BN_CLICKED, BM_GETCHECK = 0, 0x00F0
LB_ADDSTRING, LB_GETCURSEL, LB_GETTEXT = 0x0180, 0x0188, 0x0189
CB_ADDSTRING, CB_GETDROPPEDSTATE, CB_GETCURSEL = 0x0143, 0x0157, 0x0147
EDIT_NAME, EDIT_SECRET, ADD, COUNT, REMEMBER, COLOUR, SIZE, BUY, DRAWN = range(101, 110)
WM_LBUTTONUP = 0x0202

state = {"count": 0, "buys": 0, "drawn": 0}
hwnd_main = 0


def text_of(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(4096)
    user32.GetWindowTextW(hwnd, buffer, 4096)
    return buffer.value


def report() -> dict:
    item = lambda i: user32.GetDlgItem(hwnd_main, i)  # noqa: E731
    colour = user32.SendMessageW(item(COLOUR), LB_GETCURSEL, 0, 0)
    colour_text = ""
    if colour >= 0:
        buffer = ctypes.create_unicode_buffer(64)
        user32.SendMessageW(item(COLOUR), LB_GETTEXT, colour, ctypes.addressof(buffer))
        colour_text = buffer.value
    snapshot = {
        "count": state["count"],
        "buys": state["buys"],
        "name": text_of(item(EDIT_NAME)),
        "secret_length": len(text_of(item(EDIT_SECRET))),
        "remember": bool(user32.SendMessageW(item(REMEMBER), BM_GETCHECK, 0, 0)),
        "colour": colour_text,
        "size_open": bool(user32.SendMessageW(item(SIZE), CB_GETDROPPEDSTATE, 0, 0)),
        "drawn": state["drawn"],
    }
    return snapshot


@WNDPROC
def proc(hwnd, message, wparam, lparam):
    if message == WM_COMMAND and (wparam >> 16) == BN_CLICKED:
        control = wparam & 0xFFFF
        if control == ADD:
            state["count"] += 1
            user32.SetWindowTextW(user32.GetDlgItem(hwnd, COUNT), f"Count: {state['count']}")
        elif control == BUY:
            state["buys"] += 1
        return 0
    if message == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, message, wparam, lparam)


@WNDPROC
def drawn_proc(hwnd, message, wparam, lparam):
    """A custom control with no UIA pattern: only a real click reaches it."""
    if message == WM_LBUTTONUP:
        state["drawn"] += 1
        return 0
    return user32.DefWindowProcW(hwnd, message, wparam, lparam)


def child(cls, text, style, x, y, w, h, ident):
    return user32.CreateWindowExW(
        0, cls, text, WS_CHILD | WS_VISIBLE | style, x, y, w, h, hwnd_main, ident,
        kernel32.GetModuleHandleW(None), None,
    )  # fmt: skip


def main() -> None:
    global hwnd_main
    instance = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW(
        lpfnWndProc=proc, hInstance=instance, hbrBackground=16, lpszClassName="ZoroDeskTest"
    )
    user32.RegisterClassW(ctypes.byref(wc))
    drawn = WNDCLASSW(
        lpfnWndProc=drawn_proc, hInstance=instance, hbrBackground=6, lpszClassName="ZoroDrawn"
    )
    user32.RegisterClassW(ctypes.byref(drawn))
    title = "Zoro desktop test"
    hwnd_main = user32.CreateWindowExW(
        0, "ZoroDeskTest", title, WS_OVERLAPPEDWINDOW | WS_VISIBLE, 200, 150, 460, 420,
        None, None, instance, None,
    )  # fmt: skip
    tab = WS_TABSTOP
    child("STATIC", "Name", 0, 10, 12, 80, 20, 0)
    child("EDIT", "", tab | WS_BORDER | ES_AUTOHSCROLL, 100, 10, 300, 22, EDIT_NAME)
    child("STATIC", "Secret", 0, 10, 42, 80, 20, 0)
    child("EDIT", "", tab | WS_BORDER | ES_PASSWORD | ES_AUTOHSCROLL, 100, 40, 300, 22, EDIT_SECRET)
    child("BUTTON", "Add one", tab, 10, 75, 100, 28, ADD)
    child("STATIC", "Count: 0", 0, 120, 80, 120, 20, COUNT)
    child("BUTTON", "Remember me", tab | BS_AUTOCHECKBOX, 10, 112, 160, 22, REMEMBER)
    child("STATIC", "Colour", 0, 10, 145, 80, 20, 0)
    colour = child(
        "LISTBOX", "", tab | WS_BORDER | LBS_NOTIFY | WS_VSCROLL, 100, 145, 160, 70, COLOUR
    )
    for name in ("Red", "Green", "Blue"):
        buffer = ctypes.create_unicode_buffer(name)
        user32.SendMessageW(colour, LB_ADDSTRING, 0, ctypes.addressof(buffer))
    child("STATIC", "Size", 0, 10, 230, 80, 20, 0)
    size = child("COMBOBOX", "", tab | CBS_DROPDOWNLIST | WS_VSCROLL, 100, 228, 160, 120, SIZE)
    for name in ("Small", "Large"):
        buffer = ctypes.create_unicode_buffer(name)
        user32.SendMessageW(size, CB_ADDSTRING, 0, ctypes.addressof(buffer))
    child("BUTTON", "Buy now", tab, 10, 270, 100, 28, BUY)
    child("ZoroDrawn", "Drawn", 0, 140, 270, 100, 28, DRAWN)
    user32.SetForegroundWindow(hwnd_main)
    server = socket.create_server(("127.0.0.1", 0))
    port = server.getsockname()[1]
    info = {"hwnd": hwnd_main, "pid": kernel32.GetCurrentProcessId(), "port": port}
    target = sys.argv[1]
    with open(target + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(info, handle)
    os.replace(target + ".tmp", target)

    def serve() -> None:
        while True:
            connection, _ = server.accept()
            with connection, connection.makefile("rw", encoding="utf-8", newline="\n") as stream:
                for line in stream:
                    if line.strip() == "state":
                        stream.write(json.dumps(report()) + "\n")
                        stream.flush()
                    elif line.strip() == "quit":
                        user32.PostMessageW(hwnd_main, WM_CLOSE, 0, 0)
                        return

    threading.Thread(target=serve, daemon=True).start()
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if not user32.IsDialogMessageW(hwnd_main, ctypes.byref(msg)):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
