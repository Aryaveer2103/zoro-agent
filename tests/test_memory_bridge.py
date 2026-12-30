"""Phase 6 (D92): the two new bridge functions validate everything and can approve nothing."""

import json
import sys
import types
from unittest import mock

import pytest
from test_shell_window import ApiWindow, Core, Recorder, pywebview_lookup, stand_in_util

from zoro.shell import window as window_module
from zoro.shell.bridge import make_bridge
from zoro.shell.events import EventLog

ID = "ab" * 16
TWENTY = [
    "approve",
    "cancel",
    "check_hotkey",
    "deny",
    "events",
    "hide",
    "mute",
    "open_link",
    "pick_folder",
    "quiet",
    "quit",
    "remove_key",
    "resume",
    "save_apps",
    "select_model",
    "settings",
    "store_key",
    "submit",
    "take_over",
    "wake_word",
]


class MemoryCore(Core):
    async def memory_request(self, action, params): ...
    def memory_decide(self, decision_id, yes): ...
    async def autonomy_request(self, action, params): ...


class Asker:
    def __init__(self, answer=None):
        self.calls = []
        self.answer = {"ok": True, "data": {}} if answer is None else answer

    def __call__(self, function, *args):
        self.calls.append((function.__name__, *args))
        return self.answer


def build(asker=None):
    recorder, log = Recorder(), EventLog()
    created = []

    def create_window(title, url, js_api=None, **options):
        created.append(ApiWindow(js_api))
        return created[0]

    fake = types.SimpleNamespace(create_window=create_window, util=stand_in_util())
    with mock.patch.dict(sys.modules, {"webview": fake, "webview.util": fake.util}):
        window = window_module.create_window(
            "t", make_bridge(recorder.call, MemoryCore(), log, ask=asker)
        )
    return window, recorder, log


def api(window, name):
    return pywebview_lookup(window, name)


def test_the_bridge_has_the_twenty_old_functions_plus_exactly_two_and_phase_seven_one():
    window, _, _ = build(Asker())
    # Phase 7 (D98) adds `autonomy`, one validated request function like `memory`.
    # Phase K (D113) adds `knights`, one validated request function like `autonomy`.
    assert sorted(window._functions) == sorted(
        [*TWENTY, "memory", "memory_decide", "autonomy", "knights", "ask_again", "rewind"]
        + ["talk", "layout", "chatgpt", "power"]  # D165
        + ["engine_sign_in", "engine_allow", "job"]  # D173, D185
        + ["look", "background"]  # D230
    )


def test_neither_new_function_can_reach_an_approval_or_a_runtime_control():
    window, recorder, _ = build(Asker())
    api(window, "memory_decide")(ID, True)
    assert recorder.calls == [("memory_decide", ID, True)]
    names = {name for name, *_ in recorder.calls}
    assert not names & {"approve", "deny", "take_over", "resume", "quit", "cancel"}


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("runs.list",),
        ("runs.list", [], 1),
        (1, {}),
        ("runs.list", "x"),
        ("not.an.action", {}),
        ("runs.list", {"extra": 1}),
        ("runs.list", {"before": -1}),
        ("runs.list", {"before": True}),
        ("runs.list", {"before": 1.5}),
        ("runs.get", {"id": "ABC"}),
        ("runs.get", {"id": "a" * 31}),
        ("runs.get", {"id": 5}),
        ("runs.get", {}),
        ("runs.search", {"query": "x" * 201}),
        ("runs.search", {"query": "x", "offset": 5001}),
        ("runs.search", {"query": 7}),
        ("runs.note", {"id": ID, "note": "n" * 501}),
        ("runs.note", {"id": ID}),
        ("runs.delete", {"id": ID, "force": True}),
    ],
)
def test_a_malformed_memory_call_is_rejected_before_it_reaches_the_core(args):
    asker = Asker()
    window, _, log = build(asker)
    answer = api(window, "memory")(*args)
    assert answer == {"ok": False, "error": "That request was not valid"}
    assert asker.calls == []
    assert "rejected" in [e["kind"] for e in log.read(0)["events"]]


def test_a_valid_memory_call_goes_to_the_core_and_its_answer_comes_back():
    asker = Asker({"ok": True, "data": {"runs": []}})
    window, _, _ = build(asker)
    answer = api(window, "memory")("runs.search", {"query": "invoices", "offset": 25})
    assert answer == {"ok": True, "data": {"runs": []}}
    assert asker.calls == [("memory_request", "runs.search", {"query": "invoices", "offset": 25})]


def test_rejections_never_echo_what_was_typed():
    window, _, log = build(Asker())
    api(window, "memory")("runs.note", {"id": ID, "note": "my password is hunter2xyz" + "n" * 500})
    api(window, "memory")("runs.note", {"id": "hunter2xyz"})
    text = json.dumps(log.read(0)["events"])
    assert "hunter2xyz" not in text


def test_when_the_loop_is_gone_the_answer_is_a_plain_error():
    window, _, _ = build(Asker(answer=False))
    assert api(window, "memory")("runs.list", {}) == {
        "ok": False,
        "error": "Zoro is closing; try again after it restarts",
    }


def test_without_a_channel_to_the_core_the_viewer_reports_it_is_unavailable():
    window, _, _ = build(None)
    assert api(window, "memory")("runs.list", {}) == {
        "ok": False,
        "error": "Memory is unavailable in this window",
    }


@pytest.mark.parametrize(
    "args",
    [(), (ID,), (ID, "yes"), (ID, 1), ("short", True), ("A" * 32, True), (ID, True, 1)],
)
def test_memory_decide_wants_a_card_id_and_a_real_boolean(args):
    window, recorder, log = build(Asker())
    assert api(window, "memory_decide")(*args) is False
    assert recorder.calls == []
    assert "rejected" in [e["kind"] for e in log.read(0)["events"]]


def test_a_huge_parameter_object_is_refused_by_size_before_validation():
    window, _, _ = build(Asker())
    answer = api(window, "memory")("runs.note", {"id": ID, "note": "n" * 200_000})
    assert answer == {"ok": False, "error": "That request was not valid"}
