"""The g7-a gate runner: every group runs, every control is printed, a skip is a failure."""

import subprocess

import pytest

from zoro.evals import gate
from zoro.evals.g7_fixtures import CONTROLS


def controls_output(missing=None, outcome="PASSED"):
    lines = []
    for number in range(1, len(CONTROLS) + 1):
        for kind in ("holds", "has_teeth"):
            result = outcome if number == missing else "PASSED"
            lines.append(f"{result} tests/test_g7_gate.py::test_control_{number:02d}_{kind}")
    return "\n".join(lines) + "\n35 passed in 9.0s"


def test_the_gate_is_registered_and_runs_all_eight_groups(monkeypatch, capsys):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        text = controls_output() if "tests/test_g7_gate.py" in command else "20 passed in 1.0s"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_g7_gate() == 0
    assert len(commands) == 8 == len(gate.G7_GROUPS)
    flat = [part for command in commands for part in command]
    for name in (
        "tests/test_write_gate.py",
        "tests/test_resume_crash_matrix.py",
        "tests/test_resume_process_kill.py",
        "tests/test_away.py",
        "tests/test_schedules.py",
        "tests/test_observe.py",
        "tests/test_autonomy_panel.py",
        "tests/test_autonomy_ui_browser.py",
        "tests/test_f14_gate_wiring.py",
        "tests/test_g7_gate.py",
        "tests/test_g7_report.py",
        "tests/test_p7_review.py",
    ):
        assert name in flat, name
    out = capsys.readouterr().out
    assert out.count("PASS") == 8 + 18 and "FAIL" not in out
    for index, description in enumerate(CONTROLS, start=1):
        assert f"PASS control {index:02d}: {description}" in out


@pytest.mark.parametrize(
    "code,output", [(1, "1 failed, 5 passed"), (0, "20 passed, 1 skipped"), (5, "no tests ran")]
)
def test_failures_skips_and_empty_runs_fail_the_gate(monkeypatch, code, output):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, code, output, ""),
    )
    assert gate.run_g7_gate() == 1


def test_a_control_without_both_halves_fails(monkeypatch, capsys):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, controls_output(missing=6, outcome="FAILED"), ""
        ),
    )
    assert gate.run_g7_gate() == 1
    out = capsys.readouterr().out
    assert "FAIL control 06" in out and "PASS control 05" in out


def test_the_gate_uses_no_live_marker():
    groups = " ".join(" ".join(tests) for tests in gate.G7_GROUPS.values())
    for banned in ("live", "windows_gui", "windows_audio", "voice_models", "installer"):
        assert banned not in groups
