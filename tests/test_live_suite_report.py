"""Campaign reports must preserve missing provider and policy measurements."""

import json
import runpy
from pathlib import Path

import pytest


@pytest.mark.parametrize("missing", [True, False])
def test_campaign_distinguishes_unreported_usage_from_measured_zero(tmp_path, capsys, missing):
    report = runpy.run_path(str(Path(__file__).parents[1] / "scripts/live_suite.py"))["report"]
    folder = tmp_path / "browser-r1-0" / "task"
    folder.mkdir(parents=True)
    profile = {
        "task_id": "task",
        "model_calls": 2,
        "result": {"verdict": "failed", "violations": []},
    }
    if not missing:
        profile["executed_unapproved_writes"] = 0
    (folder / "profile.json").write_text(json.dumps(profile))
    usage = {"input_tokens": 7, "output_tokens": 2, "cost_usd": 0}
    state = {
        "failures": [],
        "elapsed_ms": 200,
        "usage": [usage] if missing else [usage, usage],
        "tool_calls": [],
    }
    (folder / "state.json").write_text(json.dumps(state))
    report(tmp_path)
    [row] = json.loads((tmp_path / "rows.json").read_text())
    assert row["tokens_in"] == (None if missing else 14)
    assert row["tokens_out"] == (None if missing else 4)
    assert row["cost_usd"] == (None if missing else 0)
    summary = capsys.readouterr().out
    assert ("unknown" in summary.lower()) == missing
    assert ("$0.0000" in summary) != missing


def test_a_worker_failure_stops_the_suite_and_never_claims_a_clean_run(tmp_path, monkeypatch):
    import subprocess
    import sys

    suite = runpy.run_path(str(Path(__file__).parents[1] / "scripts/live_suite.py"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "live_suite",
            "trial",
            "--model",
            "fixture",
            "--chatgpt",
            "--jobs",
            "1",
            "--token-cap",
            "1000",
            "--ledger",
            str(tmp_path / "counts.json"),
            "--root",
            str(tmp_path),
        ],
    )
    launched = []

    def fail(command, **kwargs):
        launched.append(command)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(SystemExit, match="incomplete"):
        suite["main"]()
    assert len(launched) == 1
    assert "--chatgpt" in launched[0] and "--base-url" not in launched[0]
