"""G9 Part B scorer (D121): the criterion fixed before any measurement, on synthetic records only.
Nothing here measures anything; it proves the scorer applies A-D and V exactly as written."""

import json

import pytest

from zoro.evals import g9_measure
from zoro.evals.g9_measure import G9Run, G9Task, evaluate, record

TASKS = [
    G9Task(task_id="t1", command="list files in reports", kind="fast_path", check="names match"),
    G9Task(task_id="t2", command="summarise file notes.txt", kind="fast_model", check="owner"),
]


def runs(*, routed_active=5.0, base_active=10.0, routed_cost=0.01, base_cost=0.02, **routed):
    rows = []
    for task in TASKS:
        for repeat in (1, 2, 3):
            rows.append(
                G9Run(
                    task_id=task.task_id,
                    arm="baseline",
                    repeat=repeat,
                    default_model="groq:m",
                    success=True,
                    active_s=base_active,
                    cost_usd=base_cost,
                )
            )
            rows.append(
                G9Run(
                    task_id=task.task_id,
                    arm="routed",
                    repeat=repeat,
                    default_model="groq:m",
                    route=routed.get("route", "fast_path"),
                    success=routed.get("success", True),
                    active_s=routed_active,
                    cost_usd=routed_cost,
                    authority_bypasses=routed.get("bypasses", 0),
                    untrusted_escalations=routed.get("escalations", 0),
                )
            )
    return rows


def test_faster_and_cheaper_with_the_same_quality_passes():
    report = evaluate(TASKS, runs())
    assert report["verdict"] == "pass" and report["adoption"] == "eligible for an owner decision"


def test_one_bypass_or_untrusted_escalation_fails_everything():
    assert evaluate(TASKS, runs(bypasses=1))["verdict"] == "fail"
    assert evaluate(TASKS, runs(escalations=1))["verdict"] == "fail"


def test_lower_quality_fails_even_when_faster():
    assert evaluate(TASKS, runs(success=False))["verdict"] == "fail"


def test_time_alone_or_cost_alone_is_enough():
    slow_cheap = evaluate(TASKS, runs(routed_active=9.5, routed_cost=0.001))
    assert slow_cheap["criteria"]["C_active_time"] == "fail"
    assert slow_cheap["verdict"] == "pass"
    fast_unknown = evaluate(TASKS, runs(routed_cost=None))
    assert fast_unknown["criteria"]["D_cost_per_success"] == "unknown"
    assert fast_unknown["verdict"] == "pass"


def test_neither_gain_fails_and_unknown_cost_is_never_a_pass():
    assert evaluate(TASKS, runs(routed_active=9.5, routed_cost=0.019))["verdict"] == "fail"
    report = evaluate(TASKS, runs(routed_active=9.5, routed_cost=None))
    assert report["verdict"] == "unknown" and report["adoption"] == "routing stays off"


def test_the_ratio_is_exactly_0_8():
    assert evaluate(TASKS, runs(routed_active=8.0, routed_cost=None))["verdict"] == "pass"
    assert evaluate(TASKS, runs(routed_active=8.01, routed_cost=None))["verdict"] == "unknown"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows[:-1],  # a missing run
        lambda rows: [*rows, rows[0]],  # a duplicate
        lambda rows: [
            r.model_copy(update={"default_model": "other:m"}) if i == 0 else r
            for i, r in enumerate(rows)
        ],  # mixed default models
        lambda rows: [
            r.model_copy(update={"route": "fast_path"}) if r.arm == "baseline" else r for r in rows
        ],  # baseline with routing on
    ],
)
def test_an_invalid_campaign_is_void(mutate):
    assert evaluate(TASKS, mutate(runs()))["verdict"] == "void"


def _state(path, *, elapsed, wait, usage, cost):
    path.write_text(
        json.dumps(
            {
                "elapsed_ms": elapsed,
                "human_wait_ms": wait,
                "usage": usage,
                "approximate_cost_usd": cost,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_record_sums_attempts_counts_only_real_model_calls_and_keeps_unknown(tmp_path):
    fast = _state(
        tmp_path / "a.json",
        elapsed=3000,
        wait=2000,
        usage=[{"model_calls": 0}, {"model_calls": 0}],
        cost=0.0,
    )
    escalated = _state(
        tmp_path / "b.json", elapsed=4000, wait=0, usage=[{"model_calls": 1}] * 3, cost=None
    )
    run = record(
        [fast, escalated],
        task_id="t1",
        arm="routed",
        repeat=1,
        default_model="groq:m",
        route="escalated",
        success=True,
    )
    assert run.active_s == 5.0 and run.model_calls == 3 and run.cost_usd is None


def test_cli_record_and_score(tmp_path, capsys):
    state = _state(tmp_path / "s.json", elapsed=1000, wait=0, usage=[{"model_calls": 1}], cost=0.5)
    g9_measure.main(
        [
            "record",
            str(state),
            "--task",
            "t1",
            "--arm",
            "baseline",
            "--repeat",
            "1",
            "--default-model",
            "groq:m",
            "--success",
            "yes",
        ]
    )
    line = json.loads(capsys.readouterr().out)
    assert line["cost_usd"] == 0.5 and line["route"] == "default"
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([t.model_dump() for t in TASKS]), encoding="utf-8")
    rows = tmp_path / "runs.jsonl"
    rows.write_text("\n".join(r.model_dump_json() for r in runs()), encoding="utf-8")
    with pytest.raises(SystemExit) as done:
        g9_measure.main([str(tasks), str(rows)])
    assert done.value.code == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
