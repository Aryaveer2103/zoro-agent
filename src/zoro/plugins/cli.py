"""`zoro plugin`: check, add, list and remove plugins."""

import argparse
import asyncio
import getpass
import shutil
import sys
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from zoro.contracts import Model
from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.mcp import install
from zoro.mcp.cli import store as server_store
from zoro.mcp.client import private_home
from zoro.mcp.store import McpStore, StoreError
from zoro.memory.errors import MemoryRefused
from zoro.memory.service import MemoryService, default_path
from zoro.memory.skills import SkillDraft, step_line, tools_of
from zoro.plugins import package
from zoro.plugins.package import Plugin, PluginError
from zoro.storage import FormatRefused, read_document, write_document
from zoro.tools.base import ToolError

MAX_PLUGINS = 32


class Installed(Model):
    id: str = Field(max_length=16)
    name: str = Field(max_length=60)
    version: str = Field(max_length=60)
    digest: str = Field(max_length=64)
    program: bool
    skills: tuple[str, ...] = ()  # IDs in the skills list.


class PluginStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[Installed]:
        if not self.path.exists():
            return []
        try:
            rows = read_document(self.path)["plugins"]
            return [
                Installed.model_validate({**row, "skills": tuple(row["skills"])}) for row in rows
            ]
        except (FormatRefused, OSError, ValueError, KeyError, TypeError):
            raise PluginError("The list of plugins cannot be used; it was not changed") from None

    def save(self, plugins: list[Installed]) -> None:
        write_document(self.path, {"plugins": [p.model_dump(mode="json") for p in plugins]})


def _copy(home: Path, files: dict[str, bytes]) -> None:
    target = home / "plugin"
    if target.is_symlink() or target.exists():
        raise PluginError("Files of an earlier plugin with this name are still there")
    for name, content in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(content)


async def add(
    plugin: Plugin,
    files: dict[str, bytes],
    *,
    plugins: PluginStore,
    servers: McpStore,
    keys: Any,
    memory: MemoryService | None,
    folder: Path | None = None,
) -> Installed:
    """Installs exactly what `package.read` returned and the person saw. All or nothing."""
    m = plugin.manifest
    present = await asyncio.to_thread(plugins.load)
    if any(p.id == m.id for p in present) or len(present) >= MAX_PLUGINS:
        raise PluginError(f"{m.id} is installed already, or there are too many plugins")
    if plugin.skills and memory is None:
        raise PluginError("Skills need the memory feature, which is off")
    wants = m.program.folder if m.program is not None else "none"
    if (wants == "none") != (folder is None):
        raise PluginError(
            "This plugin takes no folder" if folder else "This plugin needs --folder PATH"
        )
    saved: list[str] = []
    home = servers.path.parent / "mcp" / m.id
    started = False
    try:
        if m.program is not None:
            if any(s.name == m.id for s in await asyncio.to_thread(servers.load)):
                raise PluginError(f"A server called {m.id} exists already")
            started = True
            await asyncio.to_thread(private_home, servers.path.parent / "mcp", m.id)
            await asyncio.to_thread(_copy, home, files)
            draft = package.server_of(m, "")
            await install.add(
                servers,
                keys,
                name=draft.name,
                source=draft.source,
                argv=draft.argv,
                hosts=draft.hosts,
                secret_names=draft.secrets,
                folder=folder,
                folder_write=draft.folder_write,
            )
        for skill in plugin.skills:
            assert memory is not None
            lines = tuple(step_line(i, s, limit=None) for i, s in enumerate(skill.plan.steps, 1))
            kept = SkillDraft(
                name=skill.name,
                description=skill.description,
                plan=skill.plan,
                source_run_id=f"plugin:{m.id}",
                tools=tuple(tools_of(skill.plan)),
                summary=lines,
            )
            row = await memory.save_skill(kept, name=skill.name, description=skill.description)
            saved.append(row["id"])
        entry = Installed(
            id=m.id,
            name=m.name,
            version=m.version,
            digest=plugin.digest,
            program=m.program is not None,
            skills=tuple(saved),
        )
        await asyncio.to_thread(plugins.save, [*present, entry])
        return entry
    except BaseException:
        for skill_id in saved:
            assert memory is not None
            await memory.delete_skill(skill_id)
        if started:
            if any(s.name == m.id for s in await asyncio.to_thread(servers.load)):
                await install.remove(servers, m.id)
            elif not home.is_symlink():
                await asyncio.to_thread(shutil.rmtree, home, True)
        raise


async def remove(
    plugin_id: str, *, plugins: PluginStore, servers: McpStore, keys: Any, memory: Any
) -> Installed:
    present = await asyncio.to_thread(plugins.load)
    entry = next((p for p in present if p.id == plugin_id), None)
    if entry is None:
        raise PluginError(f"There is no plugin called {plugin_id}")
    if entry.program and any(s.name == entry.id for s in await asyncio.to_thread(servers.load)):
        for name in await install.remove(servers, entry.id):
            await keys.remove(name)
    if memory is not None:
        for skill_id in entry.skills:
            await memory.delete_skill(skill_id)
    await asyncio.to_thread(plugins.save, [p for p in present if p.id != plugin_id])
    return entry


async def _main(args: argparse.Namespace) -> None:
    servers, keys = server_store(), CredentialStore()
    plugins = PluginStore(servers.path.with_name("plugins.json"))
    if args.command == "list":
        for row in await asyncio.to_thread(plugins.load):
            parts = [f"{len(row.skills)} skills"] + (["one program"] if row.program else [])
            print(f"{row.id}  {row.name} {row.version}  ({', '.join(parts)})")
        return
    if args.command in ("check", "add"):
        plugin, files = await asyncio.to_thread(package.read, args.path)
        print("\n".join(plugin.summary()))
        if args.command == "check":
            return
        answer = await asyncio.to_thread(input, "Install this plugin? Type yes: ")
        if answer.strip().casefold() != "yes":
            print("Nothing was installed")
            return
    path = default_path()
    memory = await MemoryService.open(path) if path is not None else None
    try:
        if args.command == "remove":
            entry = await remove(
                args.id, plugins=plugins, servers=servers, keys=keys, memory=memory
            )
            print(f"{entry.name} is removed")
            return
        names = plugin.manifest.program.secrets if plugin.manifest.program is not None else ()
        given = []
        try:
            for name in names:
                value = await asyncio.to_thread(getpass.getpass, f"{name} (not shown): ")
                await keys.set(f"mcp.{plugin.manifest.id}.{name}", value)
                given.append(name)
            entry = await add(
                plugin,
                files,
                plugins=plugins,
                servers=servers,
                keys=keys,
                memory=memory,
                folder=args.folder,
            )
        except BaseException:
            for name in given:
                await keys.remove(f"mcp.{plugin.manifest.id}.{name}")
            raise
        print(f"{entry.name} is installed. Every action of its program asks you first.")
    finally:
        if memory is not None:
            await memory.close()


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro plugin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for word, text in (("check", "Show what a plugin is"), ("add", "Install a plugin")):
        command = commands.add_parser(word, help=text)
        command.add_argument("path", type=Path, help="The plugin's folder")
        if word == "add":
            command.add_argument("--folder", type=Path, help="The one folder its program may use")
    commands.add_parser("list", help="Show installed plugins")
    commands.add_parser("remove", help="Remove a plugin and everything it added").add_argument("id")
    args = parser.parse_args(argv)
    try:
        asyncio.run(_main(args))
    except ValidationError:
        print("zoro plugin: the plugin cannot be used", file=sys.stderr)
        raise SystemExit(1) from None
    except (PluginError, StoreError, ToolError, MemoryRefused, CredentialError) as exc:
        print(f"zoro plugin: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
