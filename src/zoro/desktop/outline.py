"""Point before acting on Linux (D145): a click-through outline above every window.

One layer-shell surface per outline, drawn by Zoro's own Wayland client. It takes no input and no
focus. Closing it only closes a socket, so the event loop never waits.
"""

import struct
import threading

from zoro.desktop.backend import DesktopError
from zoro.desktop.compositor import detect
from zoro.desktop.geometry import Rect, frame, monitor_for
from zoro.desktop.wayland import _Client, _message

BORDER = 4
_AMBER = struct.pack("=I", 0xFFFF8C00)
_CLEAR = b"\0\0\0\0"
_OVERLAY = 3
_TOP_LEFT = 1 | 4


def picture(width: int, height: int) -> bytes:
    """ARGB pixels: a frame, and nothing inside it."""
    edge = _AMBER * width
    if height <= 2 * BORDER or width <= 2 * BORDER:
        return edge * height
    row = _AMBER * BORDER + _CLEAR * (width - 2 * BORDER) + _AMBER * BORDER
    return edge * BORDER + row * (height - 2 * BORDER) + edge * BORDER


class Outline:
    def __init__(self, client: _Client, owner: "WaylandHighlighter"):
        self._client = client
        self._owner = owner

    def close(self) -> None:
        self._client.close()  # The compositor removes everything the client had shown.
        self._owner._forget(self)


class WaylandHighlighter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: set[Outline] = set()

    def show(self, rect: Rect) -> Outline:
        screens = detect().monitors()
        index = monitor_for(rect, screens)
        if index is None:
            raise DesktopError("desktop_element_offscreen", "The element is on no screen")
        bounds = screens[index].rect
        left, top, right, bottom = frame(rect, bounds, BORDER)
        width, height = right - left, bottom - top
        client = _Client()
        try:
            compositor = client.bind("wl_compositor", "surfaces")
            shm = client.bind("wl_shm", "shared memory")
            shell = client.bind("zwlr_layer_shell_v1", "layer to draw an outline on")
            outputs = client.outputs()
            output = outputs.get(bounds[:2])
            if output is None and len(screens) > 1:
                raise DesktopError("desktop_unavailable", "The screen of the element is not known")
            surface, region, layer = client.new_id(), client.new_id(), client.new_id()
            client.send(
                _message(compositor, 0, surface),
                _message(compositor, 1, region),
                _message(surface, 5, region),  # An empty input region: clicks pass through.
                _message(shell, 0, layer, surface, output or 0, _OVERLAY, "zoro-outline"),
                _message(layer, 0, width, height),
                _message(layer, 1, _TOP_LEFT),
                _message(layer, 2, 0xFFFFFFFF),  # -1: ignore the space bars keep for themselves.
                _message(layer, 3, top - bounds[1], 0, 0, left - bounds[0]),
                _message(surface, 6),
            )
            client.roundtrip()
            configured = client.seen.get((layer, 0))
            if configured is None:
                raise OSError("not configured")
            pool, buffer = client.new_id(), client.new_id()
            client.send_file(_message(shm, 0, pool, width * height * 4), picture(width, height))
            client.send(
                _message(layer, 6, struct.unpack_from("=I", configured)[0]),
                _message(pool, 0, buffer, 0, width, height, width * 4, 0),
                _message(surface, 1, buffer, 0, 0),
                _message(surface, 2, 0, 0, width, height),
                _message(surface, 6),
            )
            client.roundtrip()
        except DesktopError:
            client.close()
            raise
        except OSError:
            client.close()
            raise DesktopError("desktop_unavailable", "The outline could not be drawn") from None
        outline = Outline(client, self)
        with self._lock:
            self._open.add(outline)
        return outline

    def _forget(self, outline: Outline) -> None:
        with self._lock:
            self._open.discard(outline)

    def close_all(self) -> None:
        with self._lock:
            still = list(self._open)
        for outline in still:
            outline.close()
