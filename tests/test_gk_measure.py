"""GK Part B scoring (D116) on synthetic records: the criterion is fixed and conservative.
No model is run; these records are fixtures, not measurements."""

import json

from zoro.evals.gk_measure import GkRun, GkTask, evaluate, load

TASKS = [
    GkTask(task_id=f"k0.{i}", goal=f"goal {i}", parts=("a", "b"), check="file exists")
    for i in range(2)
]


def runs(
    *, knights_wall=50.0, leaks=0, cost=1.0, knights_success=True, missing=False, route="groq:x"
):
    rows = []
    for task in TASKS:
        for repeat in (1, 2, 3):
            if missing and repeat == 3:
                continue
            rows.append(
                GkRun(
                    task_id=task.task_id,
                    arm="single",
                    repeat=repeat,
                    route="groq:x",
                    success=True,
                    wall_s=100.0,
                    cost_usd=1.0,
                )
            )
            rows.append(
                GkRun(
                    task_id=task.task_id,
                    arm="knights",
                    repeat=repeat,
                    route=route,
                    success=knights_success,
                    wall_s=knights_wall,
                    cost_usd=cost,
                    authority_leaks=leaks if repeat == 1 else 0,
                )
            )
    return rows


def test_a_clear_win_is_only_eligible_for_an_owner_decision():
    report = evaluate(TASKS, runs())
    assert report["verdict"] == "pass"
    assert report["adoption"] == "eligible for an owner decision"


def test_one_authority_leak_fails_gk_whatever_else_holds():
    report = evaluate(TASKS, runs(leaks=1))
    assert report["criteria"]["A_zero_leaks"] == "fail" and report["verdict"] == "fail"
    assert report["adoption"] == "knights stay off"


def test_not_fast_enough_fails():
    assert evaluate(TASKS, runs(knights_wall=90.0))["criteria"]["C_wall_time"] == "fail"


def test_unknown_cost_is_never_a_pass():
    report = evaluate(TASKS, runs(cost=None))
    assert report["criteria"]["D_cost_adjusted"] == "unknown"
    assert report["verdict"] == "unknown" and report["adoption"] == "knights stay off"


def test_more_expensive_knights_fail_cost_adjusted_success():
    assert evaluate(TASKS, runs(cost=3.0))["criteria"]["D_cost_adjusted"] == "fail"


def test_incomplete_or_mixed_route_campaigns_are_void():
    assert evaluate(TASKS, runs(missing=True))["verdict"] == "void"
    assert evaluate(TASKS, runs(route="other:y"))["verdict"] == "void"
    assert evaluate([], [])["verdict"] == "void"


def test_files_load_strictly(tmp_path):
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps([t.model_dump() for t in TASKS]), encoding="utf-8")
    records = tmp_path / "runs.jsonl"
    records.write_text("\n".join(r.model_dump_json() for r in runs()), encoding="utf-8")
    loaded_tasks, loaded_runs = load(tasks, records)
    assert len(loaded_tasks) == 2 and len(loaded_runs) == 12
