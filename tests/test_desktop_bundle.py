"""D184: many accessibility questions in one go, to an app that may answer in any way."""

import itertools

import pytest

pytest.importorskip("jeepney", reason="the accessibility bus is Linux only")
from jeepney import DBusAddress, HeaderFields, new_error, new_method_return  # noqa: E402

from zoro.desktop.backend import DesktopError  # noqa: E402
from zoro.desktop.bundle import MOST_AT_ONCE, Bundle, Ref  # noqa: E402


class Link:
    """A bus connection to one app. `answer(question)` gives (signature, body), None or an error."""

    def __init__(self, answer, backwards=False):
        self.outgoing_serial, self.answer = itertools.count(1), answer
        self.waiting, self.most, self.backwards, self.closed = [], 0, backwards, False

    def send(self, message, serial):
        if self.closed:
            raise ConnectionResetError
        message.header.serial = serial
        self.waiting.append(message)
        self.most = max(self.most, len(self.waiting))

    def receive(self, timeout):
        while self.waiting:
            question = self.waiting.pop(-1 if self.backwards else 0)
            said = self.answer(question)
            if isinstance(said, Exception):
                raise said
            if said == "error":
                return new_error(question, "org.x.Gone")
            if said is not None:
                return new_method_return(question, *said)
        raise TimeoutError

    def close(self):
        self.closed = True


@pytest.fixture
def bundle(monkeypatch):
    def make(*links):
        rest = iter(links)
        monkeypatch.setattr(Bundle, "_open", staticmethod(lambda: next(rest)))
        return Bundle(0.2)

    return make


REFS = [Ref(":1.5", f"/a/{n}") for n in range(600)]


def path(question):
    return question.header.fields[HeaderFields.path]


@pytest.mark.parametrize("backwards", [False, True])
def test_every_answer_finds_its_question(bundle, backwards):
    link = Link(lambda q: ("au", ([int(path(q)[3:]), 1],)), backwards)
    assert bundle(link).states(REFS) == [n + (1 << 32) for n in range(600)]
    assert link.most == MOST_AT_ONCE


def test_a_control_that_is_gone_or_answers_in_another_shape_is_left_out(bundle):
    odd = {"/a/1": "error", "/a/2": ("s", ("no",)), "/a/3": ("a(so)", ([("x", "/y")],))}
    link = Link(lambda q: odd.get(path(q), ("au", ([7, 0],))))
    assert bundle(link).states(REFS[:5]) == [7, None, None, None, 7]


def test_an_app_that_does_not_answer_is_an_error_and_never_an_empty_window(bundle):
    slow = bundle(Link(lambda q: None if path(q) == "/a/1" else ("au", ([7, 0],))))
    with pytest.raises(DesktopError) as caught:
        slow.states(REFS[:3])
    assert caught.value.code == "desktop_no_accessibility"


def test_a_late_answer_is_not_taken_for_the_next_question(bundle):
    link = Link(lambda q: None)
    asked = bundle(link)
    with pytest.raises(DesktopError):
        asked.states(REFS[:1])
    late = new_method_return(asked_before(), "au", ([99, 0],))
    link.answer = lambda q: ("au", ([5, 0],))
    receive, first = link.receive, [late]
    link.receive = lambda timeout: first.pop() if first else receive(timeout)
    assert asked.states(REFS[:1]) == [5]


def asked_before():
    from jeepney import new_method_call

    message = new_method_call(DBusAddress("/a/0", ":1.5", "x.Y"), "GetState")
    message.header.serial = 1
    return message


def test_a_lost_bus_is_opened_again_for_the_next_reading(bundle):
    first, second = Link(lambda q: ConnectionResetError()), Link(lambda q: ("au", ([3, 0],)))
    asked = bundle(first, second)
    with pytest.raises(DesktopError):
        asked.states(REFS[:1])
    assert asked.states(REFS[:1]) == [3] and first.closed


def test_a_name_of_another_type_is_no_name(bundle):
    def answer(question):
        member = question.header.fields[HeaderFields.member]
        name = ("i", 5) if path(question) == "/a/1" else ("s", "Save")
        return {"GetRole": ("u", (43,)), "GetInterfaces": ("as", (["org.a11y.atspi.Action"],))}.get(
            member, ("v", (name,))
        )

    assert bundle(Link(answer)).details(REFS[:2]) == [
        (43, "Save", ["Action"]),
        (43, "", ["Action"]),
    ]
