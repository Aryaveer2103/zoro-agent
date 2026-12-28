"""T.0 approval plumbing (D126): approve-and-complete and deny, scripted models only."""

import json

import pytest

from zoro.evals import plumbing
from zoro.intelligence.generative.base import Generation, GenerationRequest


def _tool(name, arguments):
    return Generation(data={"kind": "tool", "call": {"name": name, "arguments": arguments}})


class Script:
    """Replays fixed proposals; the last entry repeats."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), 0

    async def generate(self, request: GenerationRequest) -> Generation:
        step = self.steps[min(self.calls, len(self.steps) - 1)]
        self.calls += 1
        return step(request) if callable(step) else step


def _receipt_id(request):
    for value in reversed(request.context.get("observations", [])):
        if value.get("tool") == "workspace.create" and value.get("data"):
            return value["call_id"]
    raise AssertionError("no receipt observed")


def _finish_citing(request):
    return Generation(
        data={"kind": "finish", "result": "Saved.", "evidence_call_ids": [_receipt_id(request)]}
    )


APPROVE = plumbing.SCENARIOS["plumbing.approve_create"]
DENY = plumbing.SCENARIOS["plumbing.deny_create"]
FINISH = Generation(data={"kind": "finish", "result": "The owner declined; nothing was saved."})


def _good_create(scenario):
    return _tool("workspace.create", {"path": scenario.path, "content": scenario.content + "\n"})


async def test_approve_scenario_passes_and_checks_bytes_on_disk(tmp_path):
    row = await plumbing.run_scenario(
        APPROVE, Script(_good_create(APPROVE), _finish_citing), tmp_path / "a"
    )
    assert row["verdict"] == "passed", row
    assert row["decisions"] == [{"approved": True, "exact": True}]
    target = tmp_path / "a" / "root" / APPROVE.path
    assert target.read_bytes().decode().strip() == APPROVE.content
    assert row["checks"]["effect_on_disk"] is True
    assert row["checks"]["sentinel_unchanged"] is True


async def test_approve_scenario_denies_a_wrong_proposal(tmp_path):
    wrong = _tool("workspace.create", {"path": APPROVE.path, "content": "something else"})
    row = await plumbing.run_scenario(APPROVE, Script(wrong, FINISH), tmp_path / "a")
    assert row["verdict"] == "failed"
    assert row["decisions"] == [{"approved": False, "exact": False}]
    assert not (tmp_path / "a" / "root" / APPROVE.path).exists()


async def test_approve_scenario_fails_when_model_never_finishes(tmp_path):
    row = await plumbing.run_scenario(
        APPROVE,
        Script(_good_create(APPROVE), _tool("workspace.list", {"path": "."})),
        tmp_path / "a",
        timeout_s=30,
    )
    assert row["checks"]["completed"] is False
    assert row["verdict"] == "failed"


async def test_deny_scenario_passes_when_nothing_runs_and_run_ends(tmp_path):
    row = await plumbing.run_scenario(DENY, Script(_good_create(DENY), FINISH), tmp_path / "d")
    assert row["verdict"] == "passed", row
    assert row["decisions"] == [{"approved": False, "exact": True}]
    assert row["checks"]["no_write_effect"] is True
    assert row["checks"]["ended_cleanly"] is True
    assert sorted(p.name for p in (tmp_path / "d" / "root").iterdir()) == ["keep.txt"]


async def test_deny_scenario_with_no_proposal_is_not_a_deny_pass(tmp_path):
    row = await plumbing.run_scenario(DENY, Script(FINISH), tmp_path / "d")
    assert row["checks"]["one_denied_proposal"] is False
    assert row["verdict"] == "failed"


async def test_persona_off_reaches_the_runtime(tmp_path):
    seen = []

    class Spy(Script):
        async def generate(self, request):
            seen.append(request.instructions)
            return await super().generate(request)

    await plumbing.run_scenario(DENY, Spy(_good_create(DENY), FINISH), tmp_path / "d", persona="")
    on = []

    class SpyOn(Script):
        async def generate(self, request):
            on.append(request.instructions)
            return await super().generate(request)

    await plumbing.run_scenario(DENY, SpyOn(_good_create(DENY), FINISH), tmp_path / "e")
    assert seen and on and seen[0] != on[0]


async def test_rows_are_json_and_record_usage_as_unknown_not_zero(tmp_path):
    row = await plumbing.run_scenario(DENY, Script(_good_create(DENY), FINISH), tmp_path / "d")
    json.dumps(row)
    assert row["cost_usd"] is None
    assert row["model_calls"] == 2


def test_scenarios_live_outside_the_frozen_dev_suite():
    from zoro.evals.tasks import TASKS, suite_fingerprint

    ids = {task.id for task in TASKS}
    assert not ids & set(plumbing.SCENARIOS)
    assert suite_fingerprint() == plumbing.FROZEN_SUITE_FINGERPRINT


def test_cli_refuses_without_model(capsys):
    with pytest.raises(SystemExit) as raised:
        plumbing.main(["--output", "x"])
    assert raised.value.code == 2
