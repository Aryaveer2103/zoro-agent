"""The systemd user service (D182). Off by default; the person's switch turns it on and off.

It belongs to this user, needs no root, and is one small file that `off` removes again."""

import asyncio
import os
import shutil
import sys
from pathlib import Path

NAME = "zoro-background.service"


def path() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(config) if os.path.isabs(config) else Path.home() / ".config"
    return base / "systemd" / "user" / NAME


def program() -> str:
    """The Python of this installation. An installed Zoro has a `current` link that an update moves
    on, so the service needs no change then."""
    here = Path(sys.prefix)
    for parent in here.parents:
        if parent.name == "versions" and (parent.parent / "current" / "venv").is_dir():
            return str(parent.parent / "current" / "venv" / "bin" / "python")
    return sys.executable


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def text(folder: Path) -> str:
    lines = [
        "[Unit]",
        "Description=Zoro in the background: waits for timers, folders and routines",
        "",
        "[Service]",
        f"ExecStart={_quoted(program())} -m zoro.background.waiting",
        f"Environment={_quoted(f'ZORO_BACKGROUND_DIR={folder}')}",
    ]
    for name in ("XDG_DATA_HOME", "LOCALAPPDATA", "ZORO_AUTONOMY_DIR"):
        if os.environ.get(name):
            lines.append(f"Environment={_quoted(f'{name}={os.environ[name]}')}")
    lines += [
        "Restart=on-failure",
        "RestartSec=5",
        "UMask=0077",
        "NoNewPrivileges=yes",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


async def _systemctl(*arguments: str) -> int:
    tool = shutil.which("systemctl")
    if tool is None:
        return 127
    process = await asyncio.create_subprocess_exec(
        tool,
        "--user",
        *arguments,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        return await asyncio.wait_for(process.wait(), 20)
    except TimeoutError:
        process.kill()
        return await process.wait()


async def running() -> bool:
    return path().exists() and await _systemctl("--quiet", "is-active", NAME) == 0


async def on(folder: Path) -> str | None:
    """None when it runs, else why not."""
    if sys.platform != "linux" or shutil.which("systemctl") is None:
        return "Running with the window closed needs systemd, which this computer does not have"
    unit = path()

    def write() -> None:
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(text(folder), encoding="utf-8")

    await asyncio.to_thread(write)
    await _systemctl("daemon-reload")
    if await _systemctl("enable", "--now", NAME) == 0 and await running():
        return None
    await off()
    return "The background service could not be started"


async def off() -> None:
    if path().exists():
        await _systemctl("disable", "--now", NAME)
        await asyncio.to_thread(path().unlink, True)
        await _systemctl("daemon-reload")
