"""Many small accessibility questions in one go (D184).

libatspi asks one question and waits for its answer, about 15 times per control, so a large window
took half a second to read. This sends a batch of the same questions at once over a connection of
its own and then collects the answers. It only reads: everything that acts stays with libatspi.
Nothing is kept between two readings, so every answer is what the app says now."""

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from jeepney import DBusAddress, HeaderFields, MessageType, Properties, new_method_call
from jeepney.io.blocking import DBusConnection, open_dbus_connection

from zoro.desktop.backend import DesktopError

_VALUE = "org.a11y.atspi.Value"
_ACCESSIBLE = "org.a11y.atspi.Accessible"
_NOTHING = "/org/a11y/atspi/null"
MOST_AT_ONCE = 256  # Questions on their way at the same time.


@dataclass(frozen=True)
class Ref:
    """One object of one app."""

    bus: str
    path: str


def _call(
    ref: Ref, interface: str, method: str, signature: str = "", body: tuple[Any, ...] = ()
) -> Any:
    address = DBusAddress(ref.path, ref.bus, f"org.a11y.atspi.{interface}")
    return new_method_call(address, method, signature or None, body)


class Bundle:
    def __init__(self, timeout_s: float):
        self._timeout, self._link, self._lost = timeout_s, self._open(), False

    @staticmethod
    def _open() -> DBusConnection:
        try:
            with open_dbus_connection(bus="SESSION") as session:
                bus = DBusAddress("/org/a11y/bus", "org.a11y.Bus", "org.a11y.Bus")
                answer = session.send_and_get_reply(new_method_call(bus, "GetAddress"), timeout=5)
            if answer.header.message_type is not MessageType.method_return:
                raise OSError
            return open_dbus_connection(bus=str(answer.body[0]))
        except (OSError, ValueError, KeyError, TimeoutError):
            raise DesktopError(
                "desktop_unavailable", "The accessibility bus is not running"
            ) from None

    def close(self) -> None:
        self._link.close()

    def ask(self, questions: Sequence[Any], shape: str) -> list[Any]:
        """The value of each answer, in order; None where the app had none (it closed that control
        meanwhile, or does not know the question) or sent another shape than the one asked for."""
        found: list[Any] = [None] * len(questions)
        try:
            for start in range(0, len(questions), MOST_AT_ONCE):
                self._part(questions[start : start + MOST_AT_ONCE], start, found, shape)
        except TimeoutError:
            raise DesktopError(
                "desktop_no_accessibility", "That app does not answer at the moment"
            ) from None
        except (OSError, EOFError):  # The bus itself went away: the next reading opens a new one.
            self._lost = True
            raise DesktopError(
                "desktop_no_accessibility", "The accessibility bus was interrupted"
            ) from None
        return found

    def _part(self, part: Sequence[Any], start: int, found: list[Any], shape: str) -> None:
        if self._lost:
            self._link.close()
            self._link, self._lost = self._open(), False
        waiting: dict[int, int] = {}
        for index, question in enumerate(part, start):
            serial = next(self._link.outgoing_serial)
            waiting[serial] = index
            self._link.send(question, serial=serial)
        end = time.monotonic() + self._timeout
        while waiting:
            left = end - time.monotonic()
            if left <= 0:  # Also when other messages keep coming.
                raise TimeoutError
            answer = self._link.receive(timeout=left)
            fields = answer.header.fields
            index = waiting.pop(int(fields.get(HeaderFields.reply_serial, -1)), -1)
            if index < 0 or answer.header.message_type is not MessageType.method_return:
                continue  # Late, not for this bundle, or an error.
            if fields.get(HeaderFields.signature) == shape:
                found[index] = answer.body[0]

    # The questions.

    def states(self, refs: Iterable[Ref]) -> list[int | None]:
        """All state flags of each as one number."""
        rows = self.ask([_call(r, "Accessible", "GetState") for r in refs], "au")
        return [
            None if row is None else sum(int(v) << 32 * n for n, v in enumerate(row))
            for row in rows
        ]

    def children(self, refs: Sequence[Ref], most: int) -> list[list[Ref | None]]:
        """Of each, in the app's order; None keeps the place of one that is not there."""
        rows = self.ask([_call(r, "Accessible", "GetChildren") for r in refs], "a(so)")
        return [
            [None if path == _NOTHING else Ref(bus, path) for bus, path in (row or [])[:most]]
            for row in rows
        ]

    def extents(self, refs: Iterable[Ref]) -> list[tuple[int, int, int, int] | None]:
        """Left, top, width and height inside the window."""
        return self.ask([_call(r, "Component", "GetExtents", "u", (1,)) for r in refs], "(iiii)")

    def details(self, refs: Sequence[Ref]) -> list[tuple[int, str, list[str]] | None]:
        """Role, name and interfaces of each."""
        roles = self.ask([_call(r, "Accessible", "GetRole") for r in refs], "u")
        properties = (Properties(DBusAddress(r.path, r.bus, _ACCESSIBLE)) for r in refs)
        names = self.ask([p.get("Name") for p in properties], "v")
        faces = self.ask([_call(r, "Accessible", "GetInterfaces") for r in refs], "as")
        found: list[tuple[int, str, list[str]] | None] = []
        for role, name, known in zip(roles, names, faces, strict=True):
            if role is None or known is None:
                found.append(None)
                continue
            text = name[1] if name is not None and name[0] == "s" else ""
            found.append((role, text, [k.removeprefix("org.a11y.atspi.") for k in known]))
        return found

    def values(self, refs: Sequence[Ref]) -> list[float | None]:
        """Where a slider or a number field stands."""
        asked = (Properties(DBusAddress(r.path, r.bus, _VALUE)) for r in refs)
        rows = self.ask([p.get("CurrentValue") for p in asked], "v")
        return [float(r[1]) if r is not None and r[0] == "d" else None for r in rows]

    def actions(self, refs: Sequence[Ref]) -> list[list[str]]:
        rows = self.ask([_call(r, "Action", "GetActions") for r in refs], "a(sss)")
        return [[str(a[0]).lower() for a in row or []] for row in rows]
