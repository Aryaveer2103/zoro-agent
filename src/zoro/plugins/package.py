"""Reading a plugin folder. Nothing in it runs here, and nothing in it decides anything."""

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, field_validator

from zoro.contracts import Model
from zoro.mcp.store import McpServer
from zoro.memory import scan
from zoro.memory.skills import SkillPlan, step_line

MANIFEST = "zoro-plugin.json"
MAX_FILES = 400
MAX_BYTES = 20 * 1024 * 1024
MAX_SKILL_BYTES = 64 * 1024
RUNNERS = {"python3": "/usr/bin/python3", "node": "/opt/node/bin/node"}


class PluginError(ValueError):
    """Plain words for the person."""


class Program(Model):
    """One MCP server that comes with the plugin."""

    command: tuple[str, ...] = Field(min_length=2, max_length=16)
    hosts: tuple[str, ...] = Field(default=(), max_length=8)
    secrets: tuple[str, ...] = Field(default=(), max_length=8)
    folder: Literal["none", "read", "write"] = "none"

    @field_validator("command")
    @classmethod
    def known(cls, command: tuple[str, ...]) -> tuple[str, ...]:
        if any(not arg.isprintable() for arg in command):
            raise ValueError("program arguments must be printable on one line")
        script = Path(command[1])
        if command[0] not in RUNNERS:
            raise ValueError("a program starts with python3 or node")
        if script.is_absolute() or ".." in script.parts or command[1].startswith("-"):
            raise ValueError("the script is a file inside the plugin")
        return command


class Manifest(Model):
    format: Literal[1]
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    name: str = Field(min_length=1, max_length=60)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+([-+][A-Za-z0-9.-]{1,30})?$")
    description: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=100)
    license: str = Field(min_length=1, max_length=60)
    skills: tuple[str, ...] = Field(default=(), max_length=20)
    program: Program | None = None

    @field_validator("name", "description", "author", "license")
    @classmethod
    def plain(cls, text: str) -> str:
        if not text.isprintable():
            raise ValueError("only plain text on one line")
        return text


class SkillFile(Model):
    """The skill format: a name, a description and a checked plan. Data only."""

    format: Literal[1]
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=300)
    plan: SkillPlan


@dataclass(frozen=True)
class Plugin:
    root: Path
    manifest: Manifest
    skills: tuple[SkillFile, ...]
    files: tuple[str, ...]
    digest: str

    def summary(self) -> list[str]:
        """What the person is told before anything is installed."""
        m = self.manifest
        lines = [f"ID: {m.id}", f"{m.name} {m.version} by {m.author} ({m.license})", m.description]
        for skill in self.skills:
            lines.append(f"Skill: {skill.name}. {skill.description}".rstrip())
            lines += [f"  {step_line(i, s)}" for i, s in enumerate(skill.plan.steps, start=1)]
        if m.program is not None:
            p = m.program
            lines.append(f"Program: {' '.join(p.command)}, only inside its own sandbox")
            lines.append(f"  can reach: {', '.join(p.hosts) or 'no internet'}")
            if p.folder != "none":
                lines.append(f"  asks for one folder you choose ({p.folder})")
            if p.secrets:
                lines.append(f"  asks you for: {', '.join(p.secrets)}")
        if any(not line.isprintable() for line in lines):
            raise PluginError("The plugin contains text that cannot be displayed")
        return [*lines, f"{len(self.files)} files, SHA-256 {self.digest[:16]}"]


def _why(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(part) for part in first["loc"])
    return f"{where}: {str(first['msg']).removeprefix('Value error, ')}"


def _files(root: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    total = 0
    for folder, names, files in os.walk(root, followlinks=False):
        names[:] = sorted(n for n in names if n not in (".git", "__pycache__"))
        for name in (*names, *sorted(files)):
            path = Path(folder) / name
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                continue
            if not stat.S_ISREG(mode):
                raise PluginError(f"{path.relative_to(root)} is a link or a special file")
            total += path.stat().st_size
            if len(found) >= MAX_FILES or total > MAX_BYTES:
                raise PluginError("The plugin is too large (at most 400 files and 20 MB)")
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


def read(root: Path) -> tuple[Plugin, dict[str, bytes]]:
    """The checked plugin and the exact bytes that were checked: those are installed, so a file
    changed in between is never used."""
    try:
        if root.is_symlink() or not root.is_dir():
            raise PluginError("Choose the plugin's own folder")
        files = _files(root)
    except OSError:
        raise PluginError("The plugin folder cannot be read") from None
    if MANIFEST not in files:
        raise PluginError(f"There is no {MANIFEST} in that folder")
    try:
        manifest = Manifest.model_validate_json(files[MANIFEST])
    except ValidationError as exc:
        raise PluginError(f"{MANIFEST} cannot be used ({_why(exc)})") from None
    if not manifest.skills and manifest.program is None:
        raise PluginError("The plugin has neither a skill nor a program")
    skills = []
    for name in manifest.skills:
        raw = files.get(name)
        if raw is None or len(raw) > MAX_SKILL_BYTES:
            raise PluginError(f"The skill file {name} is missing or too large")
        try:
            skill = SkillFile.model_validate_json(raw)
        except ValidationError as exc:
            raise PluginError(f"{name} cannot be used ({_why(exc)})") from None
        texts = [skill.name, skill.description, *(s.note for s in skill.plan.steps)]
        texts += [p.description for p in skill.plan.params]
        if any(scan.injection_reason(text) is not None for text in texts):
            raise PluginError(f"{name} has text that tries to give me orders")
        skills.append(skill)
    if manifest.program is not None:
        if manifest.program.command[1] not in files:
            raise PluginError(f"The program {manifest.program.command[1]} is missing")
        try:
            server_of(manifest, "")
        except ValidationError as exc:
            raise PluginError(f"{MANIFEST} cannot be used ({_why(exc)})") from None
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(f"{len(name)}:{name}:{len(files[name])}:".encode() + files[name])
    plugin = Plugin(root, manifest, tuple(skills), tuple(sorted(files)), digest.hexdigest())
    return plugin, files


def server_of(manifest: Manifest, folder: str) -> McpServer:
    from zoro.mcp.sandbox import HOME, runtime

    assert manifest.program is not None
    runner, script, *rest = manifest.program.command
    executable = RUNNERS[runner]
    if runner == "node" and runtime().node is None:
        executable = "/usr/bin/node"
    return McpServer(
        name=manifest.id,
        source=f"plugin:{manifest.id}@{manifest.version}",
        argv=(executable, f"{HOME}/plugin/{script}", *rest),
        hosts=manifest.program.hosts,
        secrets=manifest.program.secrets,
        folder=folder,
        folder_write=manifest.program.folder == "write",
    )
