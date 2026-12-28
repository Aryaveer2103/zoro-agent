"""The g6-a gate runner: it runs every group, prints each control, and cannot pass on a skip."""

import subprocess

import pytest

from zoro.evals import gate
from zoro.evals.g6_fixtures import CONTROLS


def controls_output(missing: int | None = None, outcome: str = "PASSED") -> str:
    lines = []
    for number in range(1, 11):
        for kind in ("holds", "has_teeth"):
            result = outcome if number == missing else "PASSED"
            lines.append(f"{result} tests/test_g6_gate.py::test_control_{number:02d}_{kind}")
    return "\n".join(lines) + "\n31 passed in 4.0s"


def fake_run(output_for):
    def run(command, **kwargs):
        text = output_for(command)
        return subprocess.CompletedProcess(command, 0, text, "")

    return run


def test_the_gate_is_registered_and_runs_all_six_groups(monkeypatch, capsys):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        text = controls_output() if "tests/test_g6_gate.py" in command else "20 passed in 1.0s"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_g6_gate() == 0
    assert len(commands) == 6 == len(gate.G6_GROUPS)
    flat = [part for command in commands for part in command]
    for name in (
        "tests/test_memory_store.py",
        "tests/test_memory_migrations.py",
        "tests/test_memory_scan.py",
        "tests/test_skill_replay.py",
        "tests/test_adaptation.py",
        "tests/test_projects.py",
        "tests/test_memory_ui_browser.py",
        "tests/test_g6_gate.py",
        "tests/test_g6_fixtures.py",
    ):
        assert name in flat, name
    assert "browser" in commands[4]
    out = capsys.readouterr().out
    assert out.count("PASS") == 6 + 10 and "FAIL" not in out
    for index, description in enumerate(CONTROLS, start=1):
        assert f"PASS control {index:02d}: {description}" in out


def test_the_gate_names_are_the_four_old_ones_plus_g6_a():
    source = open(gate.__file__, encoding="utf-8").read()
    # Phase 7 (D103) adds g7-a after g6-a.
    assert all(
        f'"{name}"' in source
        for name in ("g2-a", "g5-a", "g22-a", "guclose-a", "g6-a", "g7-a", "g8-a")
    )
    assert '"g6-a": run_g6_gate' in source


@pytest.mark.parametrize(
    "code,output", [(1, "1 failed, 5 passed"), (0, "4 skipped"), (5, "no tests ran")]
)
def test_the_gate_refuses_failure_skips_or_no_passes(monkeypatch, capsys, code, output):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, code, output, ""),
    )
    assert gate.run_g6_gate() == 1
    assert capsys.readouterr().out.count("FAIL") >= 6


def test_one_passed_with_a_skip_is_still_a_failure(monkeypatch, capsys):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, "20 passed, 1 skipped", ""
        ),
    )
    assert gate.run_g6_gate() == 1


def test_a_control_that_did_not_pass_both_halves_fails_the_gate(monkeypatch, capsys):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, controls_output(missing=5, outcome="FAILED"), ""
        ),
    )
    assert gate.run_g6_gate() == 1
    out = capsys.readouterr().out
    assert "FAIL control 05" in out and "PASS control 04" in out


def test_a_control_whose_teeth_test_is_missing_fails(monkeypatch, capsys):
    text = controls_output().replace(
        "PASSED tests/test_g6_gate.py::test_control_07_has_teeth\n", ""
    )
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, text, ""),
    )
    assert gate.run_g6_gate() == 1
    assert "FAIL control 07" in capsys.readouterr().out


def test_the_gate_uses_no_model_network_or_live_marker():
    groups = " ".join(" ".join(tests) for tests in gate.G6_GROUPS.values())
    for banned in ("live", "windows_gui", "windows_audio", "voice_models", "installer"):
        assert banned not in groups
