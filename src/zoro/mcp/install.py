"""Adding an MCP server: fetch it, start it once, pin what it offers (D143).

The package is fetched inside the server's own sandbox, which may reach only the package registry
at that moment. Install scripts never run (npm) and only ready-made packages are taken (PyPI).
"""

import asyncio
import getpass
import json
import re
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from zoro.intelligence.generative.credentials import CredentialStore
from zoro.isolation.ending import end_box
from zoro.mcp import sandbox
from zoro.mcp.client import McpClient, Secrets, private_home
from zoro.mcp.store import McpServer, McpStore, PinnedTool, StoreError, ToolRisk, pin
from zoro.tools.base import ToolError

MIN_FREE_BYTES = 3 * 1024**3
_NPM = re.compile(r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*(@[0-9][A-Za-z0-9.+-]*)?")
_PYPI = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(==[0-9][A-Za-z0-9.+!-]*)?")
_NODE = ("/opt/node/bin/node", "/usr/bin/node")


async def _run(argv: tuple[str, ...], home: Path, hosts: tuple[str, ...]) -> None:
    launch = await asyncio.to_thread(
        lambda: sandbox.prepare(
            argv, home, hosts=hosts, install=True, environment={"npm_config_cache": "/tmp/npm"}
        )
    )
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *launch.argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=sandbox.host_environment(),
            start_new_session=True,
        )
        async with asyncio.timeout(300):
            _, err = await process.communicate(launch.first_line)
    except TimeoutError:
        raise ToolError("mcp_install_failed", "Fetching the server took too long") from None
    finally:
        if process is not None and process.returncode is None:
            end_box(process)
            await process.wait()
        await asyncio.to_thread(launch.close)
    if process.returncode != 0:
        words = " ".join(err.decode("utf-8", "replace").split())[-300:]
        raise ToolError("mcp_install_failed", f"The server could not be fetched: {words}")


def _npm_program(home: Path, package: str) -> tuple[str, str]:
    """(program inside the sandbox, installed version), from the package's own description."""
    folder = home / "app" / "node_modules" / package
    try:
        told = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        programs = told.get("bin")
        short = package.rsplit("/", 1)[-1]
        if isinstance(programs, dict):
            chosen = programs.get(short) or next(iter(programs.values()))
        else:
            chosen = programs
        program = (folder / chosen).resolve()
        if not program.is_relative_to(folder.resolve()) or not program.is_file():
            raise ValueError
        return program.relative_to(home.resolve()).as_posix(), str(told["version"])
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        raise ToolError("mcp_install_failed", "That package has no program to run") from None


def _pypi_version(home: Path, package: str) -> str:
    def plain(name: str) -> str:
        return re.sub(r"[-_.]+", "_", name).lower()

    for info in (home / "venv" / "lib").glob("python3*/site-packages/*.dist-info"):
        name, _, version = info.name.removesuffix(".dist-info").rpartition("-")
        if plain(name) == plain(package):
            return version
    raise ToolError("mcp_install_failed", "The installed version cannot be read")


async def fetch(name: str, source: str, state: Path) -> tuple[str, tuple[str, ...]]:
    """Install `npm:package` or `pypi:package`; returns the exact source and the program."""
    kind, _, wanted = source.partition(":")
    if kind not in ("npm", "pypi") or not (_NPM if kind == "npm" else _PYPI).fullmatch(wanted):
        raise StoreError("Name the server as npm:package, npm:package@1.2.3 or pypi:package==1.2.3")
    home = await asyncio.to_thread(private_home, state, name)
    if (await asyncio.to_thread(shutil.disk_usage, home)).free < MIN_FREE_BYTES:
        raise ToolError("mcp_install_failed", "Less than 3 GB of disk space is free")
    found = await asyncio.to_thread(sandbox.runtime)
    inside = sandbox.HOME
    if kind == "npm":
        node = _NODE[0] if found.node is not None else _NODE[1]
        if found.node is None and shutil.which("npm", path="/usr/bin") is None:
            raise ToolError("mcp_install_failed", "This server needs Node.js, which is missing")
        npm = node.removesuffix("node") + "npm"
        await _run(
            (
                npm, "install", "--prefix", f"{inside}/app", "--ignore-scripts", "--no-audit",
                "--no-fund", "--no-update-notifier", "--maxsockets", "4", "--loglevel", "error",
                wanted,
            ),
            home,
            ("registry.npmjs.org",),
        )  # fmt: skip
        package = "@" + wanted[1:].split("@")[0] if wanted[0] == "@" else wanted.split("@")[0]
        program, version = await asyncio.to_thread(_npm_program, home, package)
        return f"npm:{package}@{version}", (node, f"{inside}/{program}")
    if found.uv is None and shutil.which("uv", path="/usr/bin") is None:
        raise ToolError("mcp_install_failed", "This server needs uv, which is missing")
    uv = "/opt/uv" if found.uv is not None else "/usr/bin/uv"
    hosts = ("pypi.org", "files.pythonhosted.org")
    common = ("--no-cache", "--no-python-downloads")
    environment = f"{inside}/venv"
    await _run(
        (uv, "venv", *common, "--clear", "--python", "/usr/bin/python3", environment), home, hosts
    )
    await _run(
        (uv, "pip", "install", *common, "--only-binary", ":all:", "--python",
         f"{environment}/bin/python", wanted),
        home,
        hosts,
    )  # fmt: skip
    package = wanted.split("==")[0]
    program = f"venv/bin/{package}"
    if not await asyncio.to_thread((home / program).exists):
        raise ToolError("mcp_install_failed", f"The package has no program called {package}")
    version = await asyncio.to_thread(_pypi_version, home, package)
    return f"pypi:{package}=={version}", (f"{inside}/{program}",)


async def discover(server: McpServer, state: Path, secrets: Secrets) -> tuple[PinnedTool, ...]:
    """Start it once and pin what it offers. Risks the person chose survive only for tools whose
    description did not change."""
    async with McpClient(server, state, secrets) as client:
        offered = [pin(tool) for tool in await client.list_tools()]
    before = {tool.name: tool for tool in server.tools}
    return tuple(
        tool.model_copy(update={"risk": old.risk})
        if (old := before.get(tool.name)) is not None and old.digest == tool.digest
        else tool
        for tool in offered
    )


@asynccontextmanager
async def new_credentials(
    store: McpStore, keys: CredentialStore, name: str, names: tuple[str, ...]
) -> AsyncIterator[None]:
    """Check the ID and every slot before prompting. Never replace an abandoned slot."""
    McpServer(name=name, source="program", argv=("/usr/bin/true",), secrets=names)
    marker = store.path.with_suffix(".installing")
    marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        raise StoreError("An MCP installation is already in progress") from None
    try:
        async with _stage_credentials(store, keys, name, names):
            yield
    finally:
        marker.unlink()


@asynccontextmanager
async def _stage_credentials(
    store: McpStore, keys: CredentialStore, name: str, names: tuple[str, ...]
) -> AsyncIterator[None]:
    if any(item.name == name for item in await asyncio.to_thread(store.load)):
        raise StoreError(f"A server called {name} exists already")
    if len(set(names)) != len(names):
        raise StoreError("Each secret name must be unique")
    slots = {label: f"mcp.{name}.{label}" for label in names}
    for slot in slots.values():
        if await keys.get(slot) is not None:
            raise StoreError("This server already has a saved credential. Choose another name")
    added: list[str] = []
    try:
        for label, slot in slots.items():
            value = await asyncio.to_thread(getpass.getpass, f"{label} (not shown): ")
            if await keys.get(slot) is not None:
                raise StoreError("A credential appeared during installation. Choose another name")
            await keys.set(slot, value)
            added.append(slot)
        yield
    except BaseException:
        for slot in added:
            await keys.remove(slot)
        raise


async def add(
    store: McpStore,
    secrets: Secrets,
    *,
    name: str,
    source: str,
    argv: tuple[str, ...] = (),
    hosts: tuple[str, ...] = (),
    secret_names: tuple[str, ...] = (),
    folder: Path | None = None,
    folder_write: bool = False,
) -> McpServer:
    servers = await asyncio.to_thread(store.load)
    if any(s.name == name for s in servers):
        raise StoreError(f"A server called {name} exists already")
    state = store.path.parent / "mcp"
    # Everything the person typed is checked before anything is fetched.
    draft = McpServer(
        name=name,
        source=source,
        argv=argv or ("/usr/bin/true",),
        hosts=hosts,
        secrets=secret_names,
        folder=str(folder) if folder is not None else "",
        folder_write=folder_write,
    )
    if folder is not None:
        real = await asyncio.to_thread(sandbox.check_folder, folder, private=store.path.parent)
        info = await asyncio.to_thread(real.lstat)
        draft = draft.model_copy(
            update={"folder": str(real), "folder_identity": (info.st_dev, info.st_ino)}
        )
    if not argv:
        source, argv = await fetch(name, source, state)
        draft = draft.model_copy(update={"source": source, "argv": argv})
    server = draft.model_copy(update={"tools": await discover(draft, state, secrets)})
    await asyncio.to_thread(store.save, [*servers, server])
    return server


async def set_risk(store: McpStore, name: str, tool: str, risk: ToolRisk) -> None:
    servers = await asyncio.to_thread(store.load)
    server = next((s for s in servers if s.name == name), None)
    if server is None or not any(t.name == tool for t in server.tools):
        raise StoreError(f"There is no tool {tool} of a server {name}")
    tools = tuple(
        t.model_copy(update={"risk": risk}) if t.name == tool else t for t in server.tools
    )
    changed = server.model_copy(update={"tools": tools})
    await asyncio.to_thread(store.save, [changed if s.name == name else s for s in servers])


async def remove(store: McpStore, name: str) -> tuple[str, ...]:
    """Forget the server and delete its private folder; returns the secrets to forget too."""
    servers = await asyncio.to_thread(store.load)
    server = next((s for s in servers if s.name == name), None)
    if server is None:
        raise StoreError(f"There is no server called {name}")
    await asyncio.to_thread(store.save, [s for s in servers if s.name != name])
    home = store.path.parent / "mcp" / name
    if not home.is_symlink():
        await asyncio.to_thread(shutil.rmtree, home, True)
    return tuple(f"mcp.{name}.{secret}" for secret in server.secrets)
