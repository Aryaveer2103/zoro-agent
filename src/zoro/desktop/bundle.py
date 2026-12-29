"""Many small accessibility questions in one go (D184).

libatspi asks one question and waits for its answer, about 15 times per control, so a large window
took half a second to read. This sends a batch of the same questions at once over a connection of
its own and then collects the answers. Every answer is what the app says now. `Ear` hears what an
app tells by itself, so that after an action only what changed has to be read again."""

import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from jeepney import DBusAddress, HeaderFields, MessageType, Properties, new_method_call
from jeepney.bus_messages import MatchRule, message_bus
from jeepney.io.blocking import DBusConnection, open_dbus_connection

from zoro.desktop.backend import DesktopError

_VALUE = "org.a11y.atspi.Value"
_TEXT = "org.a11y.atspi.Text"
_CELL = "org.a11y.atspi.TableCell"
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

    def ask(self, questions: Sequence[Any], shape: str | Sequence[str]) -> list[Any]:
        """The value of each answer, in order; None where the app had none (it closed that control
        meanwhile, or does not know the question) or sent another shape than the one asked for."""
        found: list[Any] = [None] * len(questions)
        shapes = [shape] * len(questions) if isinstance(shape, str) else shape
        try:
            self._all(questions, found, shapes)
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

    def _all(self, questions: Sequence[Any], found: list[Any], shapes: Sequence[str]) -> None:
        if self._lost:
            self._link.close()
            self._link, self._lost = self._open(), False
        waiting: dict[int, int] = {}
        rest = iter(enumerate(questions))
        end = time.monotonic() + self._timeout
        more = True
        while more or waiting:
            while more and len(waiting) < MOST_AT_ONCE:  # A new one for each that was answered.
                index, question = next(rest, (-1, None))
                if index < 0:
                    more = False
                    break
                serial = next(self._link.outgoing_serial)
                waiting[serial] = index
                self._link.send(question, serial=serial)
            if not waiting:
                break
            left = end - time.monotonic()
            if left <= 0:  # Also when other messages keep coming.
                raise TimeoutError
            answer = self._link.receive(timeout=left)
            fields = answer.header.fields
            index = waiting.pop(int(fields.get(HeaderFields.reply_serial, -1)), -1)
            if index < 0:
                continue  # Late, or not for this bundle.
            end = time.monotonic() + self._timeout  # The app still answers.
            if (
                answer.header.message_type is MessageType.method_return
                and fields.get(HeaderFields.signature) == shapes[index]
            ):
                found[index] = answer.body[0]

    def one(self, question: Any, seconds: float) -> tuple[str, Any]:
        """("yes", answer), ("no", None) when the app refused, or ("late", None): an app that opens
        a dialog answers only when the dialog is closed again."""
        serial = next(self._link.outgoing_serial)
        end = time.monotonic() + seconds
        try:
            self._link.send(question, serial=serial)
            while (left := end - time.monotonic()) > 0:
                answer = self._link.receive(timeout=left)
                if answer.header.fields.get(HeaderFields.reply_serial, -1) != serial:
                    continue
                done = answer.header.message_type is MessageType.method_return
                return ("yes", answer.body[0] if answer.body else None) if done else ("no", None)
        except TimeoutError:
            pass
        except (OSError, EOFError):
            self._lost = True
            raise DesktopError(
                "desktop_action_failed", "The accessibility bus was interrupted; it may have worked"
            ) from None
        return "late", None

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
            [
                None if path == _NOTHING or not bus else Ref(bus, path)
                for bus, path in (row or [])[:most]
            ]
            for row in rows
        ]

    def counts(self, refs: Sequence[Ref]) -> list[int | None]:
        """How many children each has now."""
        asked = [
            Properties(DBusAddress(r.path, r.bus, _ACCESSIBLE)).get("ChildCount") for r in refs
        ]
        return [None if row is None else int(row[1]) for row in self.ask(asked, "v")]

    def extents(self, refs: Iterable[Ref]) -> list[tuple[int, int, int, int] | None]:
        """Left, top, width and height inside the window."""
        return self.ask([_call(r, "Component", "GetExtents", "u", (1,)) for r in refs], "(iiii)")

    def details(self, refs: Sequence[Ref]) -> list[tuple[int, str, list[str]] | None]:
        """Role, name and interfaces of each."""
        return [row[0] for row in self.whole(refs, places=False)]

    def whole(
        self, refs: Sequence[Ref], places: bool = True
    ) -> list[tuple[tuple[int, str, list[str]] | None, tuple[int, int, int, int] | None]]:
        """Role, name, interfaces and place of each, all asked for in one bundle."""
        asked, shapes = [], []
        for r in refs:
            asked += [
                _call(r, "Accessible", "GetRole"),
                Properties(DBusAddress(r.path, r.bus, _ACCESSIBLE)).get("Name"),
                _call(r, "Accessible", "GetInterfaces"),
            ]
            shapes += ["u", "v", "as"]
            if places:
                asked.append(_call(r, "Component", "GetExtents", "u", (1,)))
                shapes.append("(iiii)")
        rows, step = self.ask(asked, shapes), 4 if places else 3
        found: list[tuple[tuple[int, str, list[str]] | None, tuple[int, int, int, int] | None]] = []
        for start in range(0, len(rows), step):
            role, name, known = rows[start : start + 3]
            where = rows[start + 3] if places else None
            if role is None or known is None:
                found.append((None, where))
                continue
            text = name[1] if name is not None and name[0] == "s" else ""
            faces = [str(k).removeprefix("org.a11y.atspi.") for k in known]
            found.append(((role, text, faces), where))
        return found

    def names(self, refs: Sequence[Ref]) -> list[str | None]:
        asked = [Properties(DBusAddress(r.path, r.bus, _ACCESSIBLE)).get("Name") for r in refs]
        return [None if n is None or n[0] != "s" else n[1] for n in self.ask(asked, "v")]

    def texts(self, refs: Sequence[Ref], most: int) -> list[str]:
        """The start of what each holds. Some apps answer nothing when asked for more than there
        is, so the length is asked first."""
        asked = [Properties(DBusAddress(r.path, r.bus, _TEXT)).get("CharacterCount") for r in refs]
        sizes = [int(n[1]) if n is not None and n[0] == "i" else 0 for n in self.ask(asked, "v")]
        some = [(i, min(n, most)) for i, n in enumerate(sizes) if n > 0]
        got = self.ask([_call(refs[i], "Text", "GetText", "ii", (0, n)) for i, n in some], "s")
        out = [""] * len(refs)
        for (i, _), text in zip(some, got, strict=True):
            out[i] = text or ""
        return out

    def between(self, ref: Ref, most: int) -> str | None:
        """The first selected part of a text."""
        serial = next(self._link.outgoing_serial)
        self._link.send(_call(ref, "Text", "GetSelection", "i", (0,)), serial=serial)
        end = time.monotonic() + self._timeout
        while (left := end - time.monotonic()) > 0:
            try:
                answer = self._link.receive(timeout=left)
            except TimeoutError:
                return None
            fields = answer.header.fields
            if fields.get(HeaderFields.reply_serial, -1) != serial:
                continue
            if fields.get(HeaderFields.signature) != "ii" or answer.body[1] <= answer.body[0]:
                return None
            start = int(answer.body[0])
            stop = min(int(answer.body[1]), start + most)
            asked = _call(ref, "Text", "GetText", "ii", (start, stop))
            return str(self.ask([asked], "s")[0] or "")
        return None

    def cell(self, table: Ref, x: int, y: int) -> Ref | None:
        """What a table that lists no cells shows at this point of the window."""
        row = self.ask(
            [_call(table, "Component", "GetAccessibleAtPoint", "iiu", (x, y, 1))], "(so)"
        )
        return None if row[0] is None or row[0][1] == _NOTHING else Ref(*row[0])

    def spots(self, table: Ref, cells: Sequence[Ref]) -> list[tuple[int, int] | None]:
        """Row and column of each cell, from 0."""
        asked = [Properties(DBusAddress(c.path, c.bus, _CELL)).get("Position") for c in cells]
        rows = self.ask(asked, "v")
        return [None if r is None or r[0] != "(ii)" else (int(r[1][0]), int(r[1][1])) for r in rows]

    def grid(self, table: Ref, spots: Sequence[tuple[int, int]]) -> list[Ref | None]:
        rows = self.ask([_call(table, "Table", "GetAccessibleAt", "ii", s) for s in spots], "(so)")
        return [None if r is None or r[1] == _NOTHING else Ref(*r) for r in rows]

    def values(self, refs: Sequence[Ref]) -> list[float | None]:
        """Where a slider or a number field stands."""
        asked = (Properties(DBusAddress(r.path, r.bus, _VALUE)) for r in refs)
        rows = self.ask([p.get("CurrentValue") for p in asked], "v")
        return [float(r[1]) if r is not None and r[0] == "d" else None for r in rows]

    def actions(self, refs: Sequence[Ref]) -> list[list[str]]:
        """The names of what each can do. Chromium, Electron and LibreOffice list their actions
        without names and tell a name only when it is asked for by number."""
        rows = self.ask([_call(r, "Action", "GetActions") for r in refs], "a(sss)")
        names = [[str(a[0]).lower() for a in row or []] for row in rows]
        bare = [
            (i, n) for i, row in enumerate(names) if row and not any(row) for n in range(len(row))
        ]
        bare = [(i, n) for i, n in bare if n < 3]
        told = self.ask([_call(refs[i], "Action", "GetName", "i", (n,)) for i, n in bare], "s")
        for (i, n), name in zip(bare, told, strict=True):
            names[i][n] = str(name or "").lower()
        return names

    # What acts. Each is one question to one object that was just looked at.

    def press(self, ref: Ref, index: int, seconds: float) -> tuple[str, Any]:
        return self.one(_call(ref, "Action", "DoAction", "i", (index,)), seconds)


@dataclass(frozen=True)
class Heard:
    """One thing that an app told about itself."""

    path: str
    kind: str  # "ChildrenChanged", "StateChanged", ...
    detail: str


_KINDS = (
    "object:children-changed", "object:state-changed", "object:property-change",
    "object:text-changed", "object:value-changed", "object:selection-changed",
    "object:bounds-changed", "object:visible-data-changed",
)  # fmt: skip
_REGISTRY = DBusAddress(
    "/org/a11y/atspi/registry", "org.a11y.atspi.Registry", "org.a11y.atspi.Registry"
)


class Ear:
    """What one app says by itself, on a connection of its own: nobody has to ask again and again.
    Apps speak only while somebody has registered, and only the chosen app is listened to."""

    def __init__(self) -> None:
        self._link = Bundle._open()
        self._rule: MatchRule | None = None
        self.bus = ""
        for kind in _KINDS:
            self._tell(new_method_call(_REGISTRY, "RegisterEvent", "s", (kind,)))

    def _tell(self, message: Any) -> None:
        self._link.send_and_get_reply(message, timeout=1.0)

    def listen(self, bus: str) -> None:
        if bus == self.bus:
            return
        if self._rule is not None:
            self._tell(message_bus.RemoveMatch(self._rule))
        self._rule = MatchRule(type="signal", sender=bus, interface="org.a11y.atspi.Event.Object")
        self._tell(message_bus.AddMatch(self._rule))
        self.bus = bus

    def hear(self, seconds: float) -> list[Heard]:
        """What was said until now; waits at most this long for the first word."""
        found: list[Heard] = []
        while len(found) < 5000:
            try:
                told = self._link.receive(timeout=0 if found else seconds)
            except TimeoutError:
                break
            fields = told.header.fields
            if told.header.message_type is not MessageType.signal:
                continue
            if fields.get(HeaderFields.sender) != self.bus:
                continue
            detail = str(told.body[0]) if told.body else ""
            found.append(Heard(fields[HeaderFields.path], fields[HeaderFields.member], detail))
        return found

    def close(self) -> None:
        self._link.close()
