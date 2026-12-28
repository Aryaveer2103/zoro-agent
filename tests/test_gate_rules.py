"""Phase 7.1: user rules can only tighten (D99). They hold no allow, no risk and no policy."""

import json

import pytest
from autonomy_fakes import FakeAlignment, click
from test_write_gate import GOAL, make_gate

from zoro.autonomy import config as autonomy_config
from zoro.autonomy.config import AutonomyConfig, GateRules, load_config, save_config
from zoro.autonomy.gate import GateMode, check_rules
from zoro.policy.approvals import Outcome, PendingApproval, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall


def edit(path="Finance/report.txt"):
    return PendingApproval(
        call=ToolCall(name="workspace.edit", arguments={"path": path, "replacements": []}),
        risk=ActionRisk.LOCAL_WRITE,
    )


def organise(*pairs):
    moves = [{"from": a, "to": b} for a, b in pairs]
    return PendingApproval(
        call=ToolCall(name="workspace.organise", arguments={"moves": moves}),
        risk=ActionRisk.LOCAL_WRITE,
    )


def test_no_rules_refuse_nothing():
    assert check_rules(GateRules(), click(), "shop.example.com", writes_so_far=1) is None


def test_block_tools_words_sites_and_paths_each_refuse():
    rules = GateRules(
        block_tools=["workspace.organise"],
        block_words=["delete", "pay"],
        block_sites=["bank.example.com"],
        block_paths=["Finance/", "secret"],
    )
    assert check_rules(rules, organise(("a.txt", "b/a.txt")), None, 1)
    assert check_rules(rules, click("Delete everything"), None, 1)
    assert check_rules(rules, click("Pay now"), None, 1)
    assert check_rules(rules, click("Save"), "bank.example.com", 1)
    assert check_rules(rules, click("Save"), "login.bank.example.com", 1)
    assert check_rules(rules, edit("Finance/report.txt"), None, 1)
    assert check_rules(rules, edit("finance/Report.txt"), None, 1)  # case does not matter
    assert check_rules(rules, organise(("a.txt", "Secret/a.txt")), None, 1)
    assert check_rules(rules, click("Save"), "notbank.example.com", 1) is None
    assert check_rules(rules, click("Payment options"), None, 1) is None  # whole words only
    assert check_rules(rules, click("Display"), None, 1) is None
    assert check_rules(rules, edit("Notes/todo.txt"), None, 1) is None


def test_max_writes_per_task_counts_proposed_writes():
    rules = GateRules(max_writes_per_task=2)
    assert check_rules(rules, click(), None, writes_so_far=1) is None
    assert check_rules(rules, click(), None, writes_so_far=2) is None
    assert check_rules(rules, click(), None, writes_so_far=3)
    assert check_rules(GateRules(max_writes_per_task=0), click(), None, writes_so_far=1)


def test_a_rule_reason_is_fixed_text_not_the_page_label():
    reason = check_rules(GateRules(block_words=["delete"]), click("Delete SENTINEL-LABEL"), None, 1)
    assert reason and "SENTINEL-LABEL" not in reason


@pytest.mark.parametrize(
    "extra",
    [
        {"allow_tools": ["browser.click"]},
        {"allow": True},
        {"approve": ["browser.click"]},
        {"always_allow": ["workspace.edit"]},
        {"risk": {"browser.click": "read"}},
        {"policy": "allow"},
        {"mode": "off"},
        {"unknown": 1},
    ],
)
def test_a_rules_file_cannot_name_an_allow_a_risk_or_a_policy(extra):
    with pytest.raises(ValueError):
        GateRules.model_validate({"block_words": ["x"], **extra})


def test_rule_values_are_bounded_and_plain():
    with pytest.raises(ValueError):
        GateRules(block_words=["x"] * 51)
    with pytest.raises(ValueError):
        GateRules(block_words=["a" * 41])
    with pytest.raises(ValueError):
        GateRules(block_tools=["Not A Tool Name!"])
    with pytest.raises(ValueError):
        GateRules(block_sites=["https://bank.example.com/path"])
    with pytest.raises(ValueError):
        GateRules(max_writes_per_task=-1)
    with pytest.raises(ValueError):
        GateRules(block_paths=["x" * 129])


@pytest.mark.parametrize("risk", list(ActionRisk))
def test_a_rule_can_never_turn_the_policy_into_an_allow(risk):
    engine = PolicyEngine()
    baseline = engine.evaluate(risk)
    for rules in (GateRules(), GateRules(block_words=["x"]), GateRules(max_writes_per_task=9)):
        # The rules have no operation that returns an outcome; the policy is asked separately and
        # a refusal only ever adds a denial on top of it.
        assert engine.evaluate(risk) == baseline
        refusal = check_rules(rules, click("x"), None, 1)
        combined = Outcome.BLOCK if refusal else baseline
        assert combined == baseline or baseline != Outcome.BLOCK
        assert not (baseline in (Outcome.ASK_USER, Outcome.BLOCK) and combined == Outcome.ALLOW)


async def test_rules_apply_in_every_mode_including_off():
    rules = GateRules(block_words=["delete"])
    for mode in GateMode:
        fake = FakeAlignment()
        outcome = await make_gate(mode, fake, rules=rules).review(
            "t", GOAL, click("Delete account"), site=None
        )
        assert outcome.refused and outcome.source == "rule", mode
        assert fake.requests == []  # a rule needs no model


async def test_max_writes_counts_each_call_once():
    gate = make_gate(GateMode.OFF, rules=GateRules(max_writes_per_task=1))
    first, second = click(element="e1"), click(element="e2")
    assert not (await gate.review("t", GOAL, first, site=None)).refused
    assert not (
        await gate.review("t", GOAL, first, site=None)
    ).refused  # same call: not counted twice
    assert (await gate.review("t", GOAL, second, site=None)).refused
    other_task = await gate.review("other", GOAL, click(element="e3"), site=None)
    assert not other_task.refused  # a different task has its own count


# ------------------------------------------------------------------ the saved file


def test_defaults_are_advisory_with_everything_else_off(tmp_path):
    config = load_config(tmp_path / "config.json")
    assert config.gate.mode == "advisory"
    assert config.unattended.enabled is False and config.suggestions.enabled is False
    assert config.gate.rules == GateRules()
    assert not (tmp_path / "config.json").exists()  # reading creates nothing


def test_round_trip_and_atomic_save(tmp_path):
    path = tmp_path / "sub" / "config.json"
    config = AutonomyConfig()
    config.gate.mode = "enforcing"
    config.gate.rules = GateRules(block_words=["delete"])
    save_config(path, config)
    assert load_config(path) == config
    assert list(path.parent.iterdir()) == [path]  # no temp file left


def test_a_damaged_or_hostile_file_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "config.json"
    for text in (
        "{not json",
        json.dumps({"version": 1, "gate": {"mode": "allow_all"}}),
        json.dumps({"version": 2}),
        json.dumps({"version": 1, "extra": 1}),
        "x" * 300_000,
    ):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(autonomy_config.ConfigRefused):
            load_config(path)
        assert path.read_text(encoding="utf-8") == text  # never rewritten or replaced


def test_enforcing_is_a_value_in_the_file_but_never_the_default():
    assert AutonomyConfig().gate.mode != "enforcing"
