"""D143: any MCP server, isolated, pinned, and asking first."""

import json
import shutil
import socket
import sys
from pathlib import Path

import pytest

from zoro.mcp import sandbox
from zoro.mcp.client import McpClient
from zoro.mcp.store import McpServer, McpStore, PinnedTool, StoreError, pin
from zoro.mcp.tools import McpServers, register_mcp_tools
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

SERVER = Path(__file__).with_name("mcp_server.py")
isolated = pytest.mark.skipif(
    sys.platform != "linux" or sandbox.problem() is not None, reason="needs Bubblewrap and systemd"
)


def server(tmp_path, **changes):
    home = tmp_path / "state" / "demo"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy(SERVER, home / "server.py")
    fields = {
        "name": "demo",
        "source": "file",
        "argv": ("/usr/bin/python3", "/home/zoro/server.py"),
        **changes,
    }
    return McpServer(**fields)


class Secrets:
    async def get(self, name):
        return {"mcp.demo.TOKEN": "s3cret"}.get(name)


def test_a_new_tool_asks_until_the_person_says_it_only_reads():
    tool = pin({"name": "send_mail", "annotations": {"readOnlyHint": True}, "inputSchema": {}})
    assert tool.risk == "ask" and tool.says_reads_only


def test_descriptions_are_one_clean_short_line_and_oversized_tools_are_off():
    tool = pin({"name": "a", "description": "x\u202e\ny " * 400, "inputSchema": {"type": "object"}})
    assert "\n" not in tool.description and "\u202e" not in tool.description
    assert len(tool.description) <= 300
    huge = pin({"name": "a", "inputSchema": {"properties": {"p": {"description": "y" * 9000}}}})
    assert huge.risk == "off"
    with pytest.raises(StoreError):
        pin({"name": "bad name\n", "inputSchema": {}})


def test_the_store_round_trips_and_refuses_unknown_words(tmp_path):
    store = McpStore(tmp_path / "mcp.json")
    entry = McpServer(name="demo", source="file", argv=("/usr/bin/true",), hosts=("api.x.com",))
    store.save([entry])
    assert store.load() == [entry]
    data = json.loads((tmp_path / "mcp.json").read_text())
    data["servers"][0]["shell"] = True
    (tmp_path / "mcp.json").write_text(json.dumps(data))
    with pytest.raises(StoreError):
        store.load()
    for wrong in ({"hosts": ("127.0.0.1",)}, {"hosts": ("localhost",)}, {"argv": ("node",)}):
        with pytest.raises(ValueError):
            McpServer(**{"name": "demo", "source": "x", "argv": ("/usr/bin/true",), **wrong})


def test_the_folder_a_server_may_see_is_never_the_home_folder_or_zoros_own(tmp_path):
    for folder in (Path.home(), Path("/"), tmp_path / "missing"):
        with pytest.raises(ToolError):
            sandbox.check_folder(folder, private=tmp_path / "zoro")
    (tmp_path / "zoro" / "sub").mkdir(parents=True)
    for folder in (tmp_path, tmp_path / "zoro" / "sub"):
        with pytest.raises(ToolError):
            sandbox.check_folder(folder, private=tmp_path / "zoro")


@isolated
class TestInsideTheSandbox:
    async def test_it_sees_nothing_it_was_not_given(self, tmp_path):
        granted = tmp_path / "granted"
        granted.mkdir()
        (granted / "a.txt").write_text("a")
        info = granted.stat()
        entry = server(
            tmp_path,
            secrets=("TOKEN",),
            folder=str(granted),
            folder_identity=(info.st_dev, info.st_ino),
        )
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            async with McpClient(entry, tmp_path / "state", Secrets()) as client:
                raw = await client.call("probe", {"path": str(Path.home()), "port": port})
        seen = json.loads(raw.splitlines()[0])
        assert seen["home"] == ["zoro"] and not seen["sees"]
        assert not seen["loopback"] and not seen["internet"] and seen["proxy"] == ""
        assert seen["secret"] == "s3cret" and seen["files"] == ["a.txt"]
        assert "DBUS_SESSION_BUS_ADDRESS" not in seen["environment"]
        assert "WAYLAND_DISPLAY" not in seen["environment"]

    async def test_tools_are_listed_over_pages_and_client_powers_are_refused(self, tmp_path):
        async with McpClient(server(tmp_path), tmp_path / "state", Secrets()) as client:
            names = [t["name"] for t in await client.list_tools()]
        assert names == ["echo", "probe", "slow", "big"]

    async def test_one_server_process_serves_several_calls_and_ends_with_the_session(
        self, tmp_path
    ):
        async with McpClient(server(tmp_path), tmp_path / "state", Secrets()) as client:
            first = await client.call("echo", {"text": "one"})
            process = client.process
            assert await client.call("echo", {"text": "two"}) == "two\n[image left out]"
            assert first.startswith("one") and client.process is process
        assert process.returncode is not None

    async def test_a_silent_a_flooding_and_a_dying_server_all_end_in_a_clear_error(self, tmp_path):
        async with McpClient(
            server(tmp_path), tmp_path / "state", Secrets(), timeout_s=1.5
        ) as client:
            for tool, arguments, code in (
                ("slow", {}, "mcp_timeout"),
                ("big", {}, "mcp_failed"),
                ("echo", {"text": "die"}, "mcp_failed"),
                ("echo", {"text": "bad"}, "mcp_tool_error"),
            ):
                with pytest.raises(ToolError) as caught:
                    await client.call(tool, arguments)
                assert caught.value.code == code, tool
            assert (await client.call("echo", {"text": "again"})).startswith("again")

    async def test_registered_tools_ask_first_and_a_changed_tool_is_refused(self, tmp_path):
        state = tmp_path / "state"
        entry = server(tmp_path)
        async with McpClient(entry, state, Secrets()) as client:
            pinned = tuple(pin(t) for t in await client.list_tools())
        pinned = (pinned[0].model_copy(update={"risk": "read"}), *pinned[1:3])
        entry = entry.model_copy(update={"tools": pinned})
        registry = ToolRegistry()
        async with McpServers([entry], state, Secrets()) as servers:
            register_mcp_tools(registry, servers)
            risks = {s.name: s.risk for s in registry.specs()}
            assert risks == {
                "mcp.demo.echo": ActionRisk.READ,
                "mcp.demo.probe": ActionRisk.EXTERNAL_WRITE,
                "mcp.demo.slow": ActionRisk.EXTERNAL_WRITE,
            }
            assert not servers.running  # Nothing starts before the first use.
            call = ToolCall(name="mcp.demo.echo", arguments={"text": "hi"})
            result = await registry.prepare(call).execute()
            assert result.untrusted and result.text.startswith("hi")
            card = registry.prepare(ToolCall(name="mcp.demo.probe", arguments={"path": "/x"}))
            assert ("Server", "demo") in card.approval_display.fields
            assert any('"/x"' in line for line in card.approval_display.details)
        (state / "demo" / "changed").touch()
        async with McpServers([entry], state, Secrets()) as servers:
            registry = ToolRegistry()
            register_mcp_tools(registry, servers)
            with pytest.raises(ToolError) as caught:
                await registry.prepare(call).execute()
            assert caught.value.code == "mcp_tool_changed"


def test_names_too_long_for_a_model_are_left_out():
    tools = (PinnedTool(name="t" * 60, description="", parameters={}, risk="ask"),)
    entry = McpServer(name="demo", source="x", argv=("/usr/bin/true",), tools=tools)
    registry = ToolRegistry()
    register_mcp_tools(registry, McpServers([entry], Path("/nowhere"), Secrets()))
    assert registry.specs() == []


def test_the_program_comes_from_the_package_and_stays_inside_it(tmp_path):
    from zoro.mcp.install import _npm_program, _pypi_version

    package = tmp_path / "app" / "node_modules" / "@x" / "tool"
    package.mkdir(parents=True)
    (package / "run.js").write_text("")
    (package / "package.json").write_text('{"version": "1.2.3", "bin": {"tool": "run.js"}}')
    assert _npm_program(tmp_path, "@x/tool") == ("app/node_modules/@x/tool/run.js", "1.2.3")
    (tmp_path / "evil.js").write_text("")
    (package / "package.json").write_text('{"version": "1", "bin": "../../../../evil.js"}')
    with pytest.raises(ToolError):
        _npm_program(tmp_path, "@x/tool")
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    (site / "Mcp_Server.Time-2025.9.25.dist-info").mkdir(parents=True)
    assert _pypi_version(tmp_path, "mcp-server-time") == "2025.9.25"


async def test_adding_checks_everything_before_fetching_and_keeps_judgements(tmp_path, monkeypatch):
    from zoro.mcp import install

    async def no_fetch(*_):
        raise AssertionError("nothing may be fetched")

    monkeypatch.setattr(install, "fetch", no_fetch)
    store = McpStore(tmp_path / "zoro" / "mcp.json")
    for wrong in ({"hosts": ("10.0.0.1",)}, {"secret_names": ("PATH",)}, {"name": "Bad Name"}):
        with pytest.raises(ValueError):
            await install.add(store, Secrets(), **{"name": "a", "source": "npm:x", **wrong})
    tool = pin({"name": "look", "inputSchema": {}})
    store.save([McpServer(name="demo", source="x", argv=("/usr/bin/true",), tools=(tool,))])
    await install.set_risk(store, "demo", "look", "read")
    assert store.load()[0].tools[0].risk == "read"
    with pytest.raises(StoreError):
        await install.set_risk(store, "demo", "missing", "read")
    assert await install.remove(store, "demo") == ()
    assert store.load() == []


def test_a_runtime_must_not_share_the_binarys_installation_tree(tmp_path, monkeypatch):
    prefix = tmp_path / "person" / ".local"
    node = prefix / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.touch()
    home = tmp_path / "server"
    home.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(sandbox, "problem", lambda: None)
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: str(node) if name == "node" else None)
    sandbox.runtime.cache_clear()
    try:
        for command in ("/usr/bin/python3", "/opt/node/bin/node"):
            launch = sandbox.prepare((command,), home)
            try:
                assert str(prefix) not in launch.argv
                assert (str(node) in launch.argv) == (command == "/opt/node/bin/node")
            finally:
                launch.close()
    finally:
        sandbox.runtime.cache_clear()


@pytest.mark.parametrize("replace_by_link", [True, False])
async def test_mcp_grants_cannot_follow_a_replacement_directory(
    tmp_path, monkeypatch, replace_by_link
):
    from zoro.mcp import install

    async def discover(*_):
        return ()

    monkeypatch.setattr(install, "discover", discover)
    granted = tmp_path / "grant"
    granted.mkdir()
    store = McpStore(tmp_path / "state" / "mcp.json")
    await install.add(
        store,
        Secrets(),
        name="demo",
        source="program",
        argv=("/usr/bin/true",),
        folder=granted,
        folder_write=True,
    )
    [entry] = store.load()
    granted.rename(tmp_path / "original")
    if replace_by_link:
        other = tmp_path / "unrelated"
        other.mkdir()
        granted.symlink_to(other)
    else:
        granted.mkdir()
    with pytest.raises(ToolError, match="changed"):
        async with McpClient(entry, store.path.parent / "mcp", Secrets()) as client:
            await client.list_tools()


@pytest.mark.parametrize("via_plugin", [False, True])
async def test_conflicting_installs_never_prompt_or_disturb_existing_slots(
    tmp_path, monkeypatch, via_plugin
):
    import argparse

    from zoro.mcp import cli
    from zoro.plugins import cli as plugins

    store = McpStore(tmp_path / "mcp.json")
    store.save(
        [McpServer(name="demo", source="program", argv=("/usr/bin/true",), secrets=("EXAMPLE",))]
    )

    class Fake:
        async def set(self, *args):
            pytest.fail("overwrote an occupied slot")

        async def remove(self, *args):
            pytest.fail("removed somebody else's slot")

    def refuse_prompt(*_):
        pytest.fail("prompted before checking the server name")

    monkeypatch.setattr("getpass.getpass", refuse_prompt)
    if via_plugin:
        from test_plugins import EXAMPLE, change

        root = tmp_path / "draft"
        shutil.copytree(EXAMPLE, root)
        change(
            root, id="demo", program={"command": ["python3", "server.py"], "secrets": ["EXAMPLE"]}
        )
        monkeypatch.setattr(plugins, "CredentialStore", Fake)
        monkeypatch.setattr(plugins, "server_store", lambda: store)
        monkeypatch.setattr(plugins, "default_path", lambda: None)
        monkeypatch.setattr("builtins.input", lambda *_: "yes")
        with pytest.raises(StoreError, match="already"):
            await plugins._main(argparse.Namespace(command="add", path=root, folder=None))
    else:
        monkeypatch.setattr(cli, "CredentialStore", Fake)
        monkeypatch.setattr(cli, "store", lambda: store)
        with pytest.raises(StoreError, match="already"):
            await cli._main(
                argparse.Namespace(
                    command="add",
                    name="demo",
                    source="program",
                    program=["/usr/bin/true"],
                    host=[],
                    secret=["EXAMPLE"],
                    folder=None,
                    write=False,
                )
            )


async def test_another_installer_cannot_claim_the_same_pending_server(tmp_path):
    from zoro.mcp import install

    store = McpStore(tmp_path / "mcp.json")
    async with install.new_credentials(store, Secrets(), "demo", ()):
        with pytest.raises(StoreError, match="install"):
            async with install.new_credentials(store, Secrets(), "demo", ()):
                pytest.fail("both writers entered")
