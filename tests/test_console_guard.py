"""D38: one shared console-handler guard, set before any third-party import (Fortran runtime)."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from zoro.voice import console

ROOT = Path(__file__).resolve().parents[1]
VARIABLE = "FOR_DISABLE_CONSOLE_CTRL_HANDLER"
GUARDED = [
    "src/zoro/voice/loader.py",
    "src/zoro/voice/evaluate.py",
    "tests/measure_voice.py",
    "tests/make_voice_fixtures.py",
    "tests/test_voice_real.py",
]


def test_the_guard_sets_the_variable(monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)
    console.disable_console_ctrl_handler()
    assert os.environ[VARIABLE] == "1"


def test_the_guard_overrides_another_value(monkeypatch):
    monkeypatch.setenv(VARIABLE, "0")
    console.disable_console_ctrl_handler()
    assert os.environ[VARIABLE] == "1"


def test_the_guard_module_imports_nothing_third_party():
    tree = ast.parse((ROOT / "src/zoro/voice/console.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert all(name.split(".")[0] in sys.stdlib_module_names for name in names), names


def _is_guard_call(node):
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "disable_console_ctrl_handler"
    )


@pytest.mark.parametrize("path", GUARDED)
def test_each_entry_point_calls_the_guard_before_any_third_party_import(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    called = False
    for node in tree.body:  # Module-level statements, in order.
        if _is_guard_call(node):
            called = True
            continue
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        if called:
            continue
        for name in names:
            assert name.split(".")[0] in sys.stdlib_module_names or name == "zoro.voice.console", (
                f"{path}: import {name} comes before the guard call"
            )
    assert called, f"{path} never calls disable_console_ctrl_handler() at module level"


@pytest.mark.parametrize("module", ["zoro.voice.loader", "zoro.voice.evaluate"])
def test_importing_the_module_sets_the_variable(module):
    env = {k: v for k, v in os.environ.items() if k != VARIABLE}
    code = f"import os, {module}; print(os.environ.get({VARIABLE!r}))"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env
    )
    assert out.stdout.strip() == "1"


def test_no_other_place_sets_the_variable():
    allowed = {"src/zoro/voice/console.py", "tests/test_console_guard.py"}
    found = []
    for folder in ("src", "tests"):
        for file in (ROOT / folder).rglob("*.py"):
            relative = file.relative_to(ROOT).as_posix()
            if relative not in allowed and VARIABLE in file.read_text(encoding="utf-8"):
                found.append(relative)
    assert found == []
