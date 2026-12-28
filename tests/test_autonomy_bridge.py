"""Phase 7 (D98): the `autonomy` bridge function validates everything and can approve nothing."""

import json

import pytest
from test_memory_bridge import ID, Asker, api, build

from zoro.autonomy.requests import ACTIONS, parse


def test_every_action_is_a_strict_model_and_none_can_name_a_permission():
    for name, model in ACTIONS.items():
        fields = set(model.model_fields)
        assert not fields & {"approve", "approved", "allow", "risk", "policy", "grant", "call_id"}
        assert model.model_config["extra"] == "forbid", name


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("state",),
        (1, {}),
        ("state", "x"),
        ("not.an.action", {}),
        ("state", {"extra": 1}),
        ("gate.set", {"mode": "allow_all"}),
        ("gate.set", {"mode": "off", "approve": True}),
        ("gate.rules", {"rules": {"allow": ["x"]}}),
        ("unfinished.resume", {"id": "ABC"}),
        ("unfinished.resume", {"id": "a" * 31}),
        ("unfinished.resolve", {"id": ID, "step": "a1", "choice": "yes"}),
        ("queue.open", {"id": 5}),
        ("unattended.set", {"on": "true"}),
        ("unattended.set", {"on": 1}),
        ("schedule.create", {"name": "x"}),
        (
            "schedule.create",
            {
                "name": "n",
                "goal": "g",
                "scope": {"name": "s", "tools": ["Bad Tool"]},
                "kind": "interval",
                "every_s": 3600,
            },
        ),
        (
            "schedule.create",
            {
                "name": "n",
                "goal": "g",
                "scope": {"name": "s", "tools": []},
                "kind": "interval",
                "every_s": 5,
            },
        ),
        ("observe.start", {"folders": [], "apps": []}),
        ("observe.start", {"folders": ["C:\\"], "apps": []}),
        ("observe.start", {"folders": ["relative"], "apps": []}),
        ("observe.start", {"folders": ["C:\\Work"], "apps": ["Excel"]}),
    ],
)
def test_a_malformed_autonomy_call_is_rejected_before_it_reaches_the_core(args):
    asker = Asker()
    window, _, log = build(asker)
    assert api(window, "autonomy")(*args) == {"ok": False, "error": "That request was not valid"}
    assert asker.calls == []
    assert "rejected" in [e["kind"] for e in log.read(0)["events"]]


def test_a_valid_call_goes_to_the_core_and_nothing_else_is_called():
    asker = Asker({"ok": True, "data": {"mode": "off"}})
    window, recorder, _ = build(asker)
    assert api(window, "autonomy")("gate.set", {"mode": "off"}) == {
        "ok": True,
        "data": {"mode": "off"},
    }
    assert asker.calls == [("autonomy_request", "gate.set", {"mode": "off"})]
    assert recorder.calls == []  # no approve, deny, take over, resume, quit or cancel


def test_rejections_never_echo_what_was_typed():
    window, _, log = build(Asker())
    api(window, "autonomy")("schedule.create", {"name": "n", "goal": "password hunter2xyz " * 100})
    api(window, "autonomy")("observe.start", {"folders": ["hunter2xyz"], "apps": []})
    assert "hunter2xyz" not in json.dumps(log.read(0)["events"])


def test_without_a_channel_the_window_says_so():
    window, _, _ = build(None)
    assert api(window, "autonomy")("state", {}) == {
        "ok": False,
        "error": "This window cannot reach it",
    }


def test_parse_returns_plain_data_and_fills_defaults():
    action, params = parse("gate.rules", {"rules": {"block_words": ["delete"]}})
    assert action == "gate.rules" and params["rules"]["max_writes_per_task"] is None
    action, params = parse(
        "schedule.create",
        {
            "name": "n",
            "goal": "g",
            "scope": {"name": "s", "tools": ["echo"]},
            "kind": "daily",
            "at": "09:30",
        },
    )
    assert params["days"] == [0, 1, 2, 3, 4, 5, 6] and params["missed"] == "skip"
    with pytest.raises(ValueError):
        parse("schedule.create", {"name": "n"} | {"huge": "x" * 70_000})
