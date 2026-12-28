import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState, Status
from zoro.intelligence.generative.base import Generation
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

pytestmark = pytest.mark.browser


def _page(body):
    return f"<!doctype html><html><head><title>t</title></head><body>{body}</body></html>".encode()


EXTRA_PAGES = {
    # A large hidden navigation menu precedes the visible content (common on real sites).
    "/menu": _page(
        "<nav>"
        + "".join(f"<a hidden href='/m{i}'>menu {i}</a>" for i in range(600))
        + "</nav><main><a href='/deep'>Deep content link</a></main>"
    ),
    "/shadow": _page(
        "<main><div id=host></div></main><script>document.getElementById('host')"
        ".attachShadow({mode:'open'}).innerHTML='<button>Inside shadow</button>'</script>"
    ),
    "/covered": _page(
        "<main><button>Covered</button></main>"
        "<div style='position:fixed;inset:0;background:white'>Cookie wall</div>"
    ),
}


@pytest.fixture
async def local_page():
    html = Path(__file__).with_name("fixtures").joinpath("page.html").read_bytes()

    async def respond(reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        path = headers.split(b" ")[1].decode()
        if path == "/slow":
            await asyncio.sleep(2)
        content = EXTRA_PAGES.get(path, html)
        if headers.startswith(b"POST "):
            size = next(
                int(line.split(b":")[1])
                for line in headers.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
            payload = json.loads(await reader.readexactly(size))
            context = json.loads(payload["messages"][1]["content"])
            observations = context["observations"]
            decision = (
                {"kind": "finish", "result": observations[-1]["data"]["title"]}
                if observations
                else {
                    "kind": "tool",
                    "call": {
                        "name": "browser.navigate",
                        "arguments": {
                            "url": f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                        },
                    },
                }
            )
            if "tools" in payload:
                assert payload["tool_choice"] == "required"
                name = "browser_navigate" if decision["kind"] == "tool" else "finish"
                arguments = (
                    decision["call"]["arguments"]
                    if decision["kind"] == "tool"
                    else {"result": decision["result"]}
                )
                message = {
                    "tool_calls": [
                        {
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            }
                        }
                    ]
                }
            else:
                message = {"content": json.dumps(decision)}
            content = json.dumps({"choices": [{"message": message}]}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: "
            + str(len(content)).encode()
            + b"\r\nConnection: close\r\n\r\n"
            + content
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(respond, "127.0.0.1", 0)
    async with server:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"


async def test_real_browser_snapshot_actions_and_artifacts(local_page, tmp_path):
    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(local_page,)
    ) as browser:
        state = await browser.navigate(local_page)
        assert state.title == "Zoro learning garden"
        assert "soil" in state.text
        assert "Hidden template secret" not in state.text
        assert len(state.model_dump_json()) < 10000
        assert all(len(element.role) <= 64 for element in state.elements)
        assert all(element.name != "Hidden button" for element in state.elements)
        textbox = next(element for element in state.elements if element.role == "textbox")
        assert textbox.name == "Plant name"
        await browser.type(textbox.id, "Basil")
        state = await browser.get_page_state()
        # D131: an unchanged node keeps its ID; an ID that was never shown is stale.
        assert next(e for e in state.elements if e.role == "textbox").id == textbox.id
        with pytest.raises(ToolError, match="stale"):
            await browser.click("s99e1")
        button = next(element for element in state.elements if element.role == "button")
        await browser.click(button.id)
        assert "Saved locally" in await browser.extract_text()
        screenshot = await browser.screenshot()
        assert (await asyncio.to_thread(Path(screenshot).read_bytes)).startswith(b"\x89PNG")
        await browser.navigate(local_page + "/second")
        with pytest.raises(ToolError):
            await browser.click(button.id)
        with pytest.raises(ToolError):
            await browser.navigate("file:///etc/passwd")


async def test_default_browser_rejects_loopback_before_request(local_page, tmp_path):
    async with PlaywrightBackend(artifact_dir=tmp_path) as browser:
        with pytest.raises(ToolError) as blocked:
            await browser.navigate(local_page)
    assert blocked.value.code == "network_trust_blocked"


async def test_snapshot_finds_visible_elements_after_many_hidden_candidates(local_page, tmp_path):
    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(local_page,)
    ) as browser:
        state = await browser.navigate(local_page + "/menu")
        assert [element.name for element in state.elements] == ["Deep content link"]
        assert not state.elements_truncated
        await browser.click(state.elements[0].id)  # The ID is bound to the summarized node.


async def test_snapshot_includes_open_shadow_dom(local_page, tmp_path):
    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(local_page,)
    ) as browser:
        state = await browser.navigate(local_page + "/shadow")
        assert [(e.role, e.name) for e in state.elements] == [("button", "Inside shadow")]


async def test_unactionable_element_reports_structured_error(local_page, tmp_path):
    async with PlaywrightBackend(
        artifact_dir=tmp_path, action_timeout_ms=300, trusted_destinations=(local_page,)
    ) as browser:
        state = await browser.navigate(local_page + "/covered")
        with pytest.raises(ToolError) as error:
            await browser.click(state.elements[0].id)
    assert error.value.code == "action_timeout"


async def test_navigation_failures_report_structured_errors(local_page, tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    async with PlaywrightBackend(
        artifact_dir=tmp_path,
        navigation_timeout_ms=6000,
        trusted_destinations=(local_page, f"http://127.0.0.1:{closed_port}"),
    ) as browser:
        with pytest.raises(ToolError) as refused:
            await browser.navigate(f"http://127.0.0.1:{closed_port}/")
        assert browser._gate.failed_count == 1
        browser.navigation_timeout_ms = 300
        browser._page.set_default_navigation_timeout(300)
        with pytest.raises(ToolError) as slow:
            await browser.navigate(local_page + "/slow")
    assert refused.value.code == "navigation_failed"
    assert "connection failed" in str(refused.value)
    assert slow.value.code == "navigation_timeout"


async def test_runtime_with_real_browser_and_evidence_based_test_model(local_page, tmp_path):
    class FixtureModel:
        async def generate(self, request):
            if not request.context["observations"]:
                return Generation(
                    data={
                        "kind": "tool",
                        "call": {
                            "name": "browser.navigate",
                            "arguments": {"url": local_page},
                        },
                    }
                )
            observation = request.context["observations"][-1]
            return Generation(data={"kind": "finish", "result": observation["data"]["title"]})

    async with PlaywrightBackend(
        artifact_dir=tmp_path, trusted_destinations=(local_page,)
    ) as browser:
        registry = ToolRegistry()
        register_browser_tools(registry, browser)
        state = await AgentRuntime(FixtureModel(), registry).run(AgentState(goal="Read the title"))
    assert state.status == Status.COMPLETED
    assert state.final_result == "Zoro learning garden"
    assert state.tool_calls[0].status == "succeeded"


async def test_cli_with_local_http_model_and_real_browser(local_page, tmp_path):
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "zoro.cli",
        "Read the local page title",
        "--model",
        "fixture-model",
        "--base-url",
        local_page + "/v1",
        "--artifacts",
        str(tmp_path),
        "--trust-destination",
        local_page,
        env={**os.environ, "ZORO_API_KEY": ""},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    assert process.returncode == 0, stderr.decode()
    assert "Zoro learning garden" in stdout.decode()
    saved = next(tmp_path.glob("*/state.json"))
    state = json.loads(await asyncio.to_thread(saved.read_text, encoding="utf-8"))
    assert state["status"] == "completed"
    assert state["model_calls"] == 2
    assert '"event": "tool_finished"' in stderr.decode()
