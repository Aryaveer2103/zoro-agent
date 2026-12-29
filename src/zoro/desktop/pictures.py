"""Bare pixels: read, shrink, cut, compare and write as PNG, without a picture library."""

import struct
import zlib

from zoro.desktop.backend import DesktopError
from zoro.desktop.geometry import Rect


def read(data: bytes) -> tuple[int, int, bytes]:
    """Width, height and three bytes per point of a binary PPM, as grim writes it."""
    parts = data.split(maxsplit=4)[:4] if data[:2] == b"P6" else []
    try:
        width, height, most = (int(p) for p in parts[1:4])
    except ValueError:
        width = height = most = 0
    start = len(data) - width * height * 3
    if most != 255 or not 0 < width <= 16384 or not 0 < height <= 16384 or start < 11:
        raise DesktopError("desktop_action_failed", "The picture could not be read")
    return width, height, data[start:]


def smaller(width: int, height: int, pixels: bytes, step: int) -> tuple[int, int, bytes]:
    """Every `step`th point of every `step`th row."""
    if step <= 1:
        return width, height, pixels
    rows = []
    for y in range(0, height - step + 1, step):
        row = pixels[y * width * 3 : (y + 1) * width * 3]
        cut = bytearray(3 * (width // step))
        for colour in range(3):
            cut[colour::3] = row[colour :: 3 * step][: width // step]
        rows.append(bytes(cut))
    return width // step, len(rows), b"".join(rows)


def cut(width: int, pixels: bytes, rect: Rect) -> bytes:
    left, top, right, bottom = rect
    return b"".join(
        pixels[(y * width + left) * 3 : (y * width + right) * 3] for y in range(top, bottom)
    )


def png(width: int, height: int, pixels: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    rows = b"".join(b"\0" + pixels[y * width * 3 : (y + 1) * width * 3] for y in range(height))
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(rows, 6))
        + chunk(b"IEND", b"")
    )


def differs(before: bytes, now: bytes, most: float = 0.02) -> bool:
    """Whether more than a small share of the colour values changed clearly."""
    if len(before) != len(now) or not before:
        return True
    changed = sum(abs(a - b) > 24 for a, b in zip(before, now, strict=True))
    return changed > most * len(before)


def is_plain(pixels: bytes) -> bool:
    """One colour everywhere: there is nothing to press."""
    return all(max(pixels[c::3]) - min(pixels[c::3]) <= 12 for c in range(3))


def mark(width: int, height: int, pixels: bytes, x: int, y: int) -> bytes:
    """A ring with a dark edge around the point. The point itself stays visible."""
    out = bytearray(pixels)
    for row in range(max(0, y - 26), min(height, y + 27)):
        for column in range(max(0, x - 26), min(width, x + 27)):
            far = ((row - y) ** 2 + (column - x) ** 2) ** 0.5
            if 17 <= far <= 25:
                at = (row * width + column) * 3
                out[at : at + 3] = bytes((255, 60, 0)) if 19 <= far <= 23 else bytes((20, 20, 20))
    return bytes(out)
