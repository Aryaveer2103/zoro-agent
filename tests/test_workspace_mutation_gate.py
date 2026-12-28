"""Separate Part A gate; existing G2/G5 selection and task definitions stay frozen."""

import subprocess

from zoro.evals import gate


def test_g22_runs_disk_effect_tests_without_model(monkeypatch, capsys):
    calls = []

    def run(command, **options):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "69 passed in 1.0s", "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_mutation_gate() == 0
    assert "PASS" in capsys.readouterr().out
    assert "tests/test_workspace_mutations.py" in calls[0]
    assert "tests/test_workspace_mutation_preview.py" in calls[0]
    assert len(calls) == 1


def test_g22_propagates_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 1, "1 failed", ""),
    )
    assert gate.run_mutation_gate() == 1
    assert "FAIL" in capsys.readouterr().out
