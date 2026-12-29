"""An app or program that answers oddly (review of alpha.4, D188)."""

import time
from types import SimpleNamespace

import pytest
from jeepney import HeaderFields, MessageType
from test_desktop_bundle import Link

from zoro.desktop.bundle import Bundle, Ref

gi = pytest.importorskip("gi")
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

from zoro.desktop.atspi import AtspiBackend, _Seen  # noqa: E402


@pytest.mark.parametrize("number", [40, 9999])
def test_one_control_of_an_unknown_role_does_not_hide_the_window(number):
    backend = object.__new__(AtspiBackend)
    backend._a = Atspi
    backend._bundle = SimpleNamespace(
        details=lambda refs: [(number, "Save", ["Accessible"]) for _ in refs],
        extents=lambda refs: [None for _ in refs],
        actions=lambda refs: [[] for _ in refs],
    )
    seen = _Seen(Ref(":1.5", "/a/1"), (0,), 0, [])
    backend._read([seen], SimpleNamespace(rect=(0, 0, 10, 10), hwnd=1, pid=1))
    assert seen.node.name == "Save" and seen.node.password is (number == 40)


def test_a_flood_of_other_messages_cannot_hold_the_reading_for_ever(monkeypatch):
    """Any program on that bus may send messages to our connection."""

    class Flood(Link):
        count = 0

        def receive(self, timeout):
            self.count += 1
            time.sleep(0.0005)
            if self.count > 4000:
                raise AssertionError("still reading long after the time limit of 0.2 s")
            return SimpleNamespace(
                header=SimpleNamespace(
                    fields={HeaderFields.signature: "s"}, message_type=MessageType.signal
                ),
                body=("x",),
            )

    monkeypatch.setattr(Bundle, "_open", staticmethod(lambda: Flood(lambda q: None)))
    from zoro.desktop.backend import DesktopError

    with pytest.raises(DesktopError):
        Bundle(0.2).states([Ref(":1.5", "/a/1")])
