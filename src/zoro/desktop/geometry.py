"""Rect math in physical pixels. The UIA worker is per-monitor-v2 aware, so UIA and Win32
report physical screen coordinates; Zoro never rescales them (D55)."""

from dataclasses import dataclass

type Rect = tuple[int, int, int, int]  # left, top, right (exclusive), bottom (exclusive)


@dataclass(frozen=True)
class Monitor:
    index: int
    rect: Rect
    dpi: int
    primary: bool


def center(rect: Rect) -> tuple[int, int]:
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def contains(rect: Rect, x: int, y: int) -> bool:
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def overlaps(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def monitor_for(rect: Rect, monitors: list[Monitor]) -> int | None:
    """The monitor holding the rect's centre; None when it is on no monitor."""
    x, y = center(rect)
    return next((m.index for m in monitors if contains(m.rect, x, y)), None)


def physical(rect: Rect, dpi: int) -> Rect:
    """Logical (96 DPI) to physical pixels on a monitor of this DPI."""
    return (
        round(rect[0] * dpi / 96),
        round(rect[1] * dpi / 96),
        round(rect[2] * dpi / 96),
        round(rect[3] * dpi / 96),
    )


def absolute_input(x: int, y: int, virtual: Rect) -> tuple[int, int]:
    """SendInput MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK coordinates (0..65535)."""
    if not contains(virtual, x, y):
        raise ValueError("Point is outside the virtual desktop")
    width, height = virtual[2] - virtual[0], virtual[3] - virtual[1]
    return (
        round((x - virtual[0]) * 65535 / max(1, width - 1)),
        round((y - virtual[1]) * 65535 / max(1, height - 1)),
    )


def frame(rect: Rect, bounds: Rect, border: int) -> Rect:
    """The highlight outline: the rect grown by its border, clamped to the monitor."""
    return (
        max(bounds[0], rect[0] - border),
        max(bounds[1], rect[1] - border),
        min(bounds[2], rect[2] + border),
        min(bounds[3], rect[3] + border),
    )
