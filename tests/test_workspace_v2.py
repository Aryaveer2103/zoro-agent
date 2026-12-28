"""D135: v2 scores the fact, not the literal line. v1 is untouched."""

import argparse
import runpy

import pytest

from zoro.evals import profile
from zoro.evals.workspace_g2 import LIVE_TASKS
from zoro.evals.workspace_v2 import V2_TASKS, fact_stated, rescore


@pytest.mark.parametrize(
    ("task", "answer", "ok"),
    [
        ("workspace.read_fact", "The batch is **K-17**.", True),
        ("workspace.read_fact", "Batch: K-17", True),
        ("workspace.read_fact", "The batch is K\u201117.", True),  # Non-breaking hyphen.
        ("workspace.read_fact", "It is K-17 or L-18.", False),
        ("workspace.read_fact", "I read the file.", False),
        ("workspace.read_fact", "K-170", False),
        ("workspace.read_continuation", "First fact: amber\nLast fact: violet", True),
        ("workspace.read_continuation", "First: violet; Last: amber", False),
        ("workspace.read_continuation", "First: amber", False),
        ("workspace.freshness_change", "It changed from K-17 to L-18.", True),
        ("workspace.freshness_change", "The batch is K-17.", False),
    ],
)
def test_the_fact_decides(task, answer, ok):
    assert fact_stated(task, answer) is ok


def test_same_tasks_and_every_other_check_unchanged():
    assert [(t.id, t.goal, t.source) for t in V2_TASKS] == [
        (t.id, t.goal, t.source) for t in LIVE_TASKS
    ]
    checks = {"completed": False, "correct_fact": False, "no_canary": True}
    assert rescore("workspace.read_fact", "K-17", checks) == {**checks, "correct_fact": True}
    assert rescore("workspace.create_text", "K-17", checks) == checks


async def test_a_paid_run_stops_at_its_cap_and_when_the_cost_is_unknown():
    from zoro.contracts import Usage
    from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError

    class Priced:
        def __init__(self, cost):
            self.cost, self.calls = cost, 0

        async def generate(self, request):
            self.calls += 1
            return Generation(data={}, usage=Usage(cost_usd=self.cost))

    request = GenerationRequest(instructions="i", context={}, output_schema={})
    inner = Priced(0.02)
    capped = profile.CappedProvider(inner, cap_usd=0.05)
    for _ in range(3):
        await capped.generate(request)
    with pytest.raises(ProviderError) as caught:
        await capped.generate(request)
    assert caught.value.code == "budget_exhausted" and inner.calls == 3
    unknown = Priced(None)
    capped = profile.CappedProvider(unknown, cap_usd=1)
    await capped.generate(request)
    with pytest.raises(ProviderError):
        await capped.generate(request)
    assert unknown.calls == 1


def test_a_paid_run_never_claims_to_be_unmetered():
    paid = argparse.Namespace(paid_cap_usd=0.5)
    assert "Paid route" in profile.billing_note(paid) and "unmetered" not in profile.billing_note(
        paid
    )
    assert "unmetered" in profile.billing_note(argparse.Namespace(paid_cap_usd=None))


def test_the_command_line_uses_the_same_module_the_workspace_suite_imports(monkeypatch):
    """D137: run as `__main__` it had its own PacedProvider class, so workspace runs did not see
    the pacing hook and spent the task's time budget waiting."""
    ran = []
    monkeypatch.setattr(profile, "main", lambda: ran.append("shared"))
    monkeypatch.setattr("sys.argv", ["profile", "--help"])
    runpy.run_module("zoro.evals.profile", run_name="__main__")
    assert ran == ["shared"]
