"""`zoro mcp`: add, look at, judge and remove MCP servers."""

import argparse
import asyncio
import getpass
import sys
from pathlib import Path

from pydantic import ValidationError

from zoro import platform
from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.mcp import install
from zoro.mcp.store import McpServer, McpStore, StoreError
from zoro.product import DATA_FOLDER
from zoro.tools.base import ToolError


def store() -> McpStore:
    data = platform.local_data()
    if data is None:
        raise StoreError("There is no folder for Zoro's data")
    return McpStore(Path(data) / DATA_FOLDER / "mcp.json")


def show(server: McpServer) -> None:
    reach = ", ".join(server.hosts) or "no internet"
    print(
        f"{server.name}  {server.source}  (can reach: {reach}; folder: {server.folder or 'none'})"
    )
    for tool in server.tools:
        claim = "  [says it only reads]" if tool.says_reads_only else ""
        print(f"  {tool.risk:<4} {tool.name}: {tool.description[:90]}{claim}")


async def _main(args: argparse.Namespace) -> None:
    keys, mine = CredentialStore(), store()
    if args.command == "add":
        given = []
        try:
            for name in args.secret:
                value = getpass.getpass(f"{name} (not shown): ")
                await keys.set(f"mcp.{args.name}.{name}", value)
                given.append(name)
            server = await install.add(
                mine,
                keys,
                name=args.name,
                source=args.source if args.source != "program" else "program",
                argv=tuple(args.program or ()),
                hosts=tuple(args.host),
                secret_names=tuple(args.secret),
                folder=args.folder,
                folder_write=args.write,
            )
        except BaseException:
            for name in given:
                await keys.remove(f"mcp.{args.name}.{name}")
            raise
        show(server)
        print("Every tool asks you before each use. To let one run without asking because it only")
        print(f"reads:  zoro mcp risk {args.name} TOOL read")
    elif args.command == "list":
        servers = mine.load()
        for server in servers:
            show(server)
        if not servers:
            print("No MCP servers. Add one:  zoro mcp add NAME npm:PACKAGE")
    elif args.command == "risk":
        await install.set_risk(mine, args.name, args.tool, args.risk)
        print(f"{args.tool}: {args.risk}")
    elif args.command == "refresh":
        servers = mine.load()
        found = next((s for s in servers if s.name == args.name), None)
        if found is None:
            raise StoreError(f"There is no server called {args.name}")
        tools = await install.discover(found, mine.path.parent / "mcp", keys)
        found = found.model_copy(update={"tools": tools})
        mine.save([found if s.name == args.name else s for s in servers])
        show(found)
    else:
        for name in await install.remove(mine, args.name):
            await keys.remove(name)
        print(f"{args.name} is removed")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro mcp", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Fetch a server, start it once and pin its tools")
    add.add_argument("name")
    add.add_argument("source", help="npm:PACKAGE[@VERSION], pypi:PACKAGE[==VERSION] or program")
    add.add_argument("program", nargs="*", help="With `program`: an absolute path in /usr")
    add.add_argument("--host", action="append", default=[], help="An HTTPS host it may reach")
    add.add_argument(
        "--secret", action="append", default=[], help="Asked for, kept in the key store"
    )
    add.add_argument("--folder", type=Path, help="One folder it may read, as /files")
    add.add_argument("--write", action="store_true", help="It may also change that folder")
    commands.add_parser("list", help="Show servers and tools")
    risk = commands.add_parser("risk", help="Decide how one tool may run")
    risk.add_argument("name")
    risk.add_argument("tool")
    risk.add_argument("risk", choices=["read", "ask", "off"])
    for word, text in (
        ("refresh", "Look again at what a server offers"),
        ("remove", "Delete a server, its files and its secrets"),
    ):
        commands.add_parser(word, help=text).add_argument("name")
    args = parser.parse_args(argv)
    try:
        asyncio.run(_main(args))
    except (StoreError, ToolError, CredentialError) as exc:
        print(f"zoro mcp: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except ValueError as exc:  # A model's own checks: say what is wrong, never the value.
        errors = exc.errors() if isinstance(exc, ValidationError) else []
        words = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors)
        print(f"zoro mcp: {words or 'invalid value'}", file=sys.stderr)
        raise SystemExit(1) from None
