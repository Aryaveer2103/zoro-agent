"""An app or program that answers oddly (review of alpha.4, D188)."""

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("jeepney", reason="the accessibility bus is Linux only")
gi = pytest.importorskip("gi")
from jeepney import HeaderFields, MessageType  # noqa: E402
from test_desktop_bundle import Link  # noqa: E402

from zoro.desktop.bundle import Bundle, Ref  # noqa: E402

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

from zoro.desktop.atspi import AtspiBackend, _Seen  # noqa: E402


@pytest.mark.parametrize("number", [40, 9999])
def test_one_control_of_an_unknown_role_does_not_hide_the_window(number):
    backend = object.__new__(AtspiBackend)
    backend._a = Atspi
    backend._bundle = SimpleNamespace(
        whole=lambda refs: [((number, "Save", ["Accessible"]), None) for _ in refs],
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


@pytest.mark.parametrize(
    "after, taken",
    [
        (["Title", "The Orangery", "3 pm"], True),  # An office program makes paragraphs of lines.
        (["The Orangery", "3 pm", "By bus"], True),
        (["The Orangery", "Old text", "3 pm"], False),
        (["The Orangery"], False),
    ],
)
def test_lines_that_became_paragraphs_count_as_the_text_that_was_set(after, taken):
    from zoro.desktop.bundle import Ref

    backend, box = object.__new__(AtspiBackend), Ref(":1.1", "/box")
    lines = {Ref(":1.1", f"/{n}"): text for n, text in enumerate(after)}

    class Asked:
        def texts(self, refs, most):
            return [lines.get(r, "")[:most] for r in refs]

        def children(self, refs, most):
            assert refs == [box]
            return [list(lines)]

    backend._bundle = Asked()
    field = next(iter(lines))
    assert backend._holds(field, "The Orangery\n3 pm", box) is taken
    assert backend._holds(field, after[0], box) is True
