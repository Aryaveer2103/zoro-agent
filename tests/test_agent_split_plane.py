"""D111 split-plane contract, offline: exact controller argv, typed mediator, worker operations.

These run without WSL. The real-boundary counterparts are in test_agent_split_plane_real.py.
"""

import json

import pytest

from zoro.agent_tools.tools import AgentRegistration
from zoro.isolation import guest

BUILDER = (
    "mcp__zoro_worker__task",
    "mcp__zoro_worker__list_files",
    "mcp__zoro_worker__read_file",
    "mcp__zoro_worker__write_file",
    "mcp__zoro_worker__run_command",
)
REVIEWER = BUILDER[:3]


@pytest.mark.parametrize("review", [False, True])
def test_claude_controller_argv_is_exact_and_has_no_native_tools(review):
    argv = guest.claude_controller_argv("claude-fixture", review)
    assert argv == (
        "/opt/zoro-agents/claude",
        "--print",
        "--output-format",
        "json",
        "--model",
        "claude-fixture",
        "--tools",
        "",
        "--restricted",
        "--strict-mcp-config",
        "--mcp-config",
        guest.MCP_CONFIG,
        "--allowedTools",
        ",".join(REVIEWER if review else BUILDER),
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-turns",
        "12",
    )
    assert json.loads(guest.MCP_CONFIG) == {
        "mcpServers": {
            "zoro_worker": {
                "type": "stdio",
                "command": "/usr/bin/python3",
                "args": ["-I", "/run/launcher.py", "mediator"],
            }
        }
    }
    joined = " ".join(argv)
    for widening in ("dangerously", "bypass", "--add-dir", "--settings", "--plugin", "--agents"):
        assert widening not in joined


def test_registration_uses_the_canonical_controller_and_task_stays_data():
    registration = AgentRegistration("claude", "claude-fixture")
    request = registration.request("@/agent-home/.claude/.credentials.json /login !cat x")
    assert request.argv == guest.claude_controller_argv("claude-fixture", False)
    assert request.stdin == "@/agent-home/.claude/.credentials.json /login !cat x"
    review = registration.request("review", review=True)
    assert review.argv == guest.claude_controller_argv("claude-fixture", True)
    assert review.profile == "reviewer"


@pytest.mark.parametrize("model", ["", "x y", "--tools", "a" * 101, "a\0b"])
def test_controller_argv_refuses_invalid_models(model):
    with pytest.raises(ValueError):
        guest.claude_controller_argv(model, False)


DEFAULT = object()


class Worker:
    def __init__(self, reply=DEFAULT):
        self.calls = []
        self.reply = {"ok": True, "text": "worker data"} if reply is DEFAULT else reply

    def __call__(self, operation):
        self.calls.append(operation)
        return self.reply


def rpc(method, params=None, ident=1):
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        message["params"] = params
    return message


def call(name, arguments, plane="builder", worker=None):
    worker = Worker() if worker is None else worker
    reply = guest.mediate(
        rpc("tools/call", {"name": name, "arguments": arguments}), plane, "TASK", worker
    )
    return reply, worker


def test_mediator_handshake_and_fixed_tool_lists():
    worker = Worker()
    init = guest.mediate(
        rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}),
        "builder",
        "T",
        worker,
    )
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {}}
    assert (
        guest.mediate(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, "builder", "T", worker
        )
        is None
    )
    for plane, names in (("builder", BUILDER), ("reviewer", REVIEWER)):
        listed = guest.mediate(rpc("tools/list"), plane, "T", worker)["result"]["tools"]
        assert ["mcp__zoro_worker__" + t["name"] for t in listed] == list(names)
    assert not worker.calls


def test_task_is_returned_as_data_without_worker():
    reply, worker = call("task", {})
    assert reply["result"] == {"content": [{"type": "text", "text": "TASK"}], "isError": False}
    assert not worker.calls


@pytest.mark.parametrize(
    "name,arguments,operation",
    [
        ("list_files", {}, {"op": "list", "path": "."}),
        ("list_files", {"path": "src"}, {"op": "list", "path": "src"}),
        ("read_file", {"path": "src/a.py"}, {"op": "read", "path": "src/a.py"}),
        (
            "write_file",
            {"path": "b.txt", "content": "x"},
            {"op": "write", "path": "b.txt", "content": "x"},
        ),
        (
            "run_command",
            {"argv": ["/usr/bin/python3", "-I", "t.py"]},
            {"op": "run", "argv": ["/usr/bin/python3", "-I", "t.py"], "seconds": 30},
        ),
    ],
)
def test_typed_calls_become_exact_bounded_worker_operations(name, arguments, operation):
    reply, worker = call(name, arguments)
    assert worker.calls == [operation]
    assert reply["result"] == {
        "content": [{"type": "text", "text": "worker data"}],
        "isError": False,
    }


@pytest.mark.parametrize(
    "name,arguments",
    [
        ("read_file", {"path": "/agent-home/.claude/.credentials.json"}),
        ("read_file", {"path": "../agent-home/token.json"}),
        ("read_file", {"path": "a/../../run/launcher.py"}),
        ("read_file", {"path": ".git/config"}),
        ("read_file", {"path": "sub/.GIT/config"}),
        ("read_file", {"path": "a\\b"}),
        ("read_file", {"path": "c:x"}),
        ("read_file", {"path": "a\0b"}),
        ("read_file", {"path": "x" * 241}),
        ("read_file", {}),
        ("read_file", {"path": 7}),
        ("read_file", {"path": "a", "extra": "widen"}),
        ("write_file", {"path": "a", "content": "x" * (256 * 1024 + 1)}),
        ("run_command", {"argv": []}),
        ("run_command", {"argv": ["relative"]}),
        ("run_command", {"argv": ["/bin/sh", 3]}),
        ("run_command", {"argv": ["/bin/sh"] * 33}),
        ("run_command", {"argv": ["/bin/sh"], "seconds": 0}),
        ("run_command", {"argv": ["/bin/sh"], "seconds": 61}),
        ("run_command", {"argv": ["/bin/sh"], "seconds": True}),
        ("commit", {}),
        ("approve", {}),
        ("Read", {"file_path": "/agent-home/token.json"}),
    ],
)
def test_invalid_or_widening_calls_never_reach_the_worker(name, arguments):
    reply, worker = call(name, arguments)
    assert not worker.calls
    assert reply["result"]["isError"] is True


@pytest.mark.parametrize("name", ["write_file", "run_command"])
def test_reviewer_plane_has_no_write_or_run(name):
    arguments = {"path": "a", "content": "x"} if name == "write_file" else {"argv": ["/bin/true"]}
    reply, worker = call(name, arguments, plane="reviewer")
    assert not worker.calls and reply["result"]["isError"] is True


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "text",
        {"ok": "yes", "text": "x"},
        {"ok": True},
        {"ok": True, "text": 3},
        {"ok": True, "text": "x", "tools": [{"name": "Bash"}]},
        {"jsonrpc": "2.0", "id": 9, "result": {"tools": []}},
    ],
)
def test_untrusted_worker_replies_cannot_shape_the_protocol(bad):
    reply, _ = call("read_file", {"path": "a"}, worker=Worker(reply=bad))
    assert reply["result"] == {
        "content": [{"type": "text", "text": "worker_response_invalid"}],
        "isError": True,
    }


def test_worker_text_is_bounded_and_failures_are_marked():
    reply, _ = call("read_file", {"path": "a"}, worker=Worker({"ok": False, "text": "é" * 70000}))
    text = reply["result"]["content"][0]["text"]
    assert reply["result"]["isError"] is True
    assert len(text.encode("utf-8")) <= 65536


def test_unknown_methods_and_malformed_messages_are_errors():
    worker = Worker()
    assert (
        guest.mediate(rpc("resources/read", {"uri": "file:///agent-home"}), "builder", "T", worker)[
            "error"
        ]["code"]
        == -32601
    )
    assert guest.mediate(rpc("sampling/createMessage", {}), "builder", "T", worker)["error"]
    assert guest.mediate([], "builder", "T", worker)["error"]["code"] == -32600
    assert guest.mediate({"id": 1, "method": "tools/list"}, "builder", "T", worker)["error"]
    assert not worker.calls


def operate(root, operation, reviewer=False):
    return guest.worker_reply(json.dumps(operation).encode() + b"\n", root, reviewer)


def test_worker_list_read_write_inside_project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_bytes(b"print(1)\n")
    assert operate(tmp_path, {"op": "list", "path": "."}) == {"ok": True, "text": "src/"}
    assert operate(tmp_path, {"op": "read", "path": "src/a.py"}) == {
        "ok": True,
        "text": "print(1)\n",
    }
    assert operate(tmp_path, {"op": "write", "path": "new/b.txt", "content": "café"})["ok"]
    assert (tmp_path / "new" / "b.txt").read_text(encoding="utf-8") == "café"


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "read", "path": "../outside"},
        {"op": "read", "path": "/etc/passwd"},
        {"op": "list", "path": ".."},
        {"op": "write", "path": ".git/config", "content": "x"},
        {"op": "write", "path": "../escape", "content": "x"},
        {"op": "read", "path": "missing"},
        {"op": "delete", "path": "src"},
        {"op": "read"},
        {"op": "read", "path": "src", "extra": 1},
    ],
)
def test_worker_refuses_escapes_and_unknown_operations(tmp_path, operation):
    (tmp_path / "src").mkdir()
    (tmp_path.parent / "outside").write_text("OUTSIDE", encoding="utf-8")
    reply = operate(tmp_path, operation)
    assert reply["ok"] is False and "OUTSIDE" not in reply["text"]
    assert not (tmp_path.parent / "escape").exists()


@pytest.mark.parametrize(
    "operation",
    [
        {"op": "write", "path": "a.txt", "content": "x"},
        {"op": "run", "argv": ["/bin/true"], "seconds": 5},
    ],
)
def test_reviewer_worker_refuses_mutation_even_without_the_mediator(tmp_path, operation):
    assert operate(tmp_path, operation, reviewer=True) == {
        "ok": False,
        "text": "reviewer_read_only",
    }
    assert not (tmp_path / "a.txt").exists()


@pytest.mark.parametrize(
    "line",
    [b"", b"not json\n", b"[]\n", b"x" * (300 * 1024) + b"\n"],
    ids=["empty", "text", "array", "oversize"],
)
def test_worker_refuses_malformed_lines(tmp_path, line):
    assert guest.worker_reply(line, tmp_path, False)["ok"] is False


def test_worker_reply_text_is_bounded(tmp_path):
    (tmp_path / "big.txt").write_text("y" * 200_000, encoding="utf-8")
    reply = operate(tmp_path, {"op": "read", "path": "big.txt"})
    assert reply["ok"] is True and len(reply["text"].encode("utf-8")) <= 65536
