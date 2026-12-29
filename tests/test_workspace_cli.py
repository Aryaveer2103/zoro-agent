import json
import os
import sys

import httpx
import pytest

from zoro import cli
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState


def _descriptors_under(root):
    return [
        fd
        for fd in os.listdir("/proc/self/fd")
        if os.path.realpath(f"/proc/self/fd/{fd}").startswith(str(root))
    ]


@pytest.mark.parametrize("enabled", [False, True])
async def test_cli_only_registers_workspace_with_explicit_grant(tmp_path, monkeypatch, enabled):
    import asyncio

    root = tmp_path / "root"
    await asyncio.to_thread(root.mkdir)
    await asyncio.to_thread((root / "fact.txt").write_bytes, b"observed fact")
    requests = []

    class Browser:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][1]["content"])
        requests.append(context)
        assert "reasoning_effort" not in body
        if enabled and len(requests) == 1:
            data = {
                "kind": "tool",
                "call": {"name": "workspace.read", "arguments": {"path": "fact.txt"}},
            }
        else:
            data = {
                "kind": "finish",
                "result": "observed fact" if enabled else "OK",
                "evidence_call_ids": [o["call_id"] for o in context["observations"]],
            }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(data)}}]})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(cli, "PlaywrightBackend", Browser)
    monkeypatch.setattr(
        cli.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(**kwargs, transport=httpx.MockTransport(respond)),
    )
    state = AgentState(goal="Read a fact")
    code = await cli._execute(
        state,
        RuntimeConfig(fewer_tools=False),  # Which tools exist, not which are described first.
        model="mock",
        base_url="http://local/v1",
        artifact_root=tmp_path / "runs",
        headed=False,
        workspace_root=root if enabled else None,
        action_format="json_object",
    )
    assert code == 0
    names = [tool["name"] for tool in requests[0]["tools"]]
    assert len(names) == 11 + (4 if sys.platform == "linux" else 3) * enabled
    assert ("workspace.read" in names) is enabled
    if enabled:
        assert state.completion.verification == "evidence_bound"
        if os.name == "nt":
            from zoro.tools.workspace import windows

            handle = await asyncio.to_thread(windows.open_handle, str(root), 0x80000000, 0)
            await asyncio.to_thread(handle.close)
        else:  # D127: no exclusive open on Linux; no descriptor may remain on the root.
            assert not await asyncio.to_thread(_descriptors_under, root)


async def test_cli_unsupported_platform_is_a_clear_configuration_error(
    tmp_path, monkeypatch, capsys
):
    # D127: unsupported platforms are detected by the seam (it replaced capability's os.name).
    monkeypatch.setattr("sys.platform", "darwin")
    state = AgentState(goal="Read a fact")
    code = await cli._execute(
        state,
        RuntimeConfig(),
        model="mock",
        base_url="http://local/v1",
        artifact_root=tmp_path / "runs",
        headed=False,
        workspace_root=tmp_path,
    )
    assert code == 2 and state.failures[-1].code == "workspace_configuration_error"
    assert "unavailable on this platform" in capsys.readouterr().err
