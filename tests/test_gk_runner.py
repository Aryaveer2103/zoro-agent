"""gk-a's runner: every group runs, every control prints, and a skip, an empty suite, a failure or
a missing teeth test fails the gate (D116)."""

import subprocess

import pytest

from zoro.evals import gate
from zoro.evals.gk_fixtures import CONTROLS


def output(missing=None):
    return (
        "\n".join(
            f"PASSED tests/test_gk_gate.py::test_control_{n:02d}_{kind}"
            for n in range(1, len(CONTROLS) + 1)
            for kind in ("holds", "has_teeth")
            if (n, kind) != missing
        )
        + "\n42 passed"
    )


def test_gk_runs_all_groups_and_prints_every_control(monkeypatch, capsys):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        text = output() if "tests/test_gk_gate.py" in command else "20 passed"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_gk_gate() == 0
    assert len(commands) == len(gate.GK_GROUPS)
    assert "tests/test_knight_isolation_real.py" in str(commands)
    assert "tests/test_knights_ui_browser.py" in str(commands)
    assert capsys.readouterr().out.count("PASS control") == len(CONTROLS) == 38


@pytest.mark.parametrize(
    "summary,code",
    [
        ("1 passed, 1 skipped", 0),
        ("no tests ran", 5),
        ("1 failed", 1),
        (output((7, "has_teeth")), 0),
    ],
)
def test_gk_refuses_skips_absent_teeth_empty_suite_and_errors(monkeypatch, summary, code):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, code, summary, ""),
    )
    assert gate.run_gk_gate() == 1


def test_gk_is_a_gate_choice(monkeypatch):
    monkeypatch.setattr(gate.sys, "argv", ["gate", "gk-a"])
    monkeypatch.setattr(gate, "run_gk_gate", lambda: 7)
    with pytest.raises(SystemExit) as caught:
        gate.main()
    assert caught.value.code == 7
