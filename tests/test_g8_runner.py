import subprocess

import pytest

from zoro.evals import gate
from zoro.evals.g8_fixtures import CONTROLS


def output(missing=None):
    return (
        "\n".join(
            f"PASSED tests/test_g8_gate.py::test_control_{n:02d}_{kind}"
            for n in range(1, len(CONTROLS) + 1)
            for kind in ("holds", "has_teeth")
            if (n, kind) != missing
        )
        + "\n25 passed"
    )


def test_g8_runs_all_groups_and_prints_every_control(monkeypatch, capsys):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        text = output() if "tests/test_g8_gate.py" in command else "20 passed"
        return subprocess.CompletedProcess(command, 0, text, "")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.run_g8_gate() == 0
    assert len(commands) == len(gate.G8_GROUPS)
    assert "tests/test_isolation_real.py" in str(commands)
    assert "tests/test_connector_mcp_real.py" in str(commands)
    assert capsys.readouterr().out.count("PASS control") == len(CONTROLS)


@pytest.mark.parametrize(
    "summary,code",
    [
        ("1 passed, 1 skipped", 0),
        ("no tests ran", 5),
        ("1 failed", 1),
        (output((1, "has_teeth")), 0),
    ],
)
def test_g8_refuses_skips_absent_teeth_empty_suite_and_errors(monkeypatch, summary, code):
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, code, summary, ""),
    )
    assert gate.run_g8_gate() == 1
