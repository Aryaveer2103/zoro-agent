"""The new Part A gate must run both groups and cannot pass an all-skipped run."""

import subprocess

import pytest

from zoro.evals import gate


def test_uclose_gate_runs_offline_distribution_and_scripted_ui(monkeypatch, capsys):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "18 passed, 1 deselected in 1.0s", "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_uclose_gate() == 0
    assert len(commands) == 2
    assert "tests/test_uv_constraints.py" in commands[0]
    assert "tests/test_mark.py" in commands[1]
    assert "browser" in commands[1]
    assert capsys.readouterr().out.count("PASS") == 2


@pytest.mark.parametrize("code,output", [(1, "1 failed"), (0, "4 skipped"), (5, "no tests ran")])
def test_uclose_gate_refuses_failure_or_no_passes(monkeypatch, capsys, code, output):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, code, output, ""),
    )
    assert gate.run_uclose_gate() == 1
    assert capsys.readouterr().out.count("FAIL") == 2
