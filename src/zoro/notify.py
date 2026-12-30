"""Desktop notifications (D145): Zoro's own fixed words, never text from a model, page or task.

They say that something waits in the window; they carry no buttons, so nothing can be approved
from one. Linux: org.freedesktop.Notifications over D-Bus. Elsewhere nothing is shown.
"""

import asyncio
import sys
from enum import StrEnum
from typing import Any

from zoro.product import NAME


class Notice(StrEnum):
    APPROVAL = "I need your OK for one step. Open my window to look at it."
    DONE = "Your task is finished."
    TIMER = "Your timer has ended."
    DOWNLOADED = "Your download is finished."
    DOWNLOAD_STOPPED = "Your download ended without leaving a file."
    ROUTINE = "A routine ran while you were away. The result is in my window."
    WAITING = "A routine ran while you were away. Something waits for you in my window."
    NOT_STARTED = "I could not start. Type zoro-shell in a terminal to see why."
    UPDATE_WAITS = "I am still working on a task. Quit me afterwards and the new version opens."
    STOPPED = "Your task stopped before it was finished."


def _show(title: str, notice: Notice) -> bool:
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.wrappers import unwrap_msg

    service = DBusAddress(
        "/org/freedesktop/Notifications",
        bus_name="org.freedesktop.Notifications",
        interface="org.freedesktop.Notifications",
    )
    hints: dict[str, tuple[str, Any]] = {"urgency": ("y", 1), "transient": ("b", True)}
    body: tuple[Any, ...] = (title, 0, "", title, notice.value, [], hints, 8000)
    message = new_method_call(service, "Notify", "susssasa{sv}i", body)
    with open_dbus_connection(bus="SESSION") as connection:
        unwrap_msg(connection.send_and_get_reply(message, timeout=2.0))
    return True


async def notify(notice: Notice, title: str = NAME) -> bool:
    """True when the desktop took it. A failure is never an error of the task."""
    if sys.platform != "linux":
        return False
    try:
        return await asyncio.to_thread(_show, title, notice)
    except Exception:  # No session bus, no notification service, or it did not answer.
        return False
