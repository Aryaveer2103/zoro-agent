"""One Bubblewrap sandbox per MCP server (D143).

Inside: a read-only /usr, a private home that only this server has, and nothing else of the
computer: no home folder, no session bus, no display, no other processes. No network at all, or
only the exact HTTPS hosts the person named, through the same broker as isolated tasks. A systemd
scope bounds memory, processes and CPU. Without all of that, no server starts.
"""

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from zoro.isolation import guest
from zoro.isolation.backend import linux_readiness
from zoro.tools.base import ToolError

HOME = "/home/zoro"
SLOTS = 8
INSTALL_TUNNEL = 256 * 1024 * 1024


@cache
def problem() -> str | None:
    """Why no server can run here, or None."""
    return linux_readiness()


@dataclass(frozen=True)
class Runtime:
    """A language runtime outside /usr, mounted read-only."""

    node: Path | None = None  # The folder that holds bin/node.
    uv: Path | None = None  # The program itself.


@cache
def runtime() -> Runtime:
    def outside_usr(program: str) -> Path | None:
        found = shutil.which(program)
        if found is None:
            return None
        real = Path(os.path.realpath(found))
        return None if real.is_relative_to("/usr") else real

    node, home = outside_usr("node"), Path.home().resolve()
    prefix = node.parent.parent if node is not None and node.parent.name == "bin" else None
    if prefix is not None and (home == prefix or home.is_relative_to(prefix)):
        prefix = None  # ~/bin/node: mounting its prefix would hand over the home folder.
    return Runtime(prefix, outside_usr("uv"))


def check_folder(folder: Path, *, private: Path) -> Path:
    """A folder a server may be given: never the home folder, a parent of it, or Zoro's data."""
    real = folder.expanduser().resolve()
    home, data = Path.home().resolve(), private.resolve()
    hidden = real.is_relative_to(home) and any(
        part.startswith(".") for part in real.relative_to(home).parts
    )
    if (
        hidden
        or not real.is_dir()
        or real == Path(real.anchor)  # A whole drive.
        or home.is_relative_to(real)
        or data.is_relative_to(real)
        or real.is_relative_to(data)
    ):
        raise ToolError(
            "mcp_folder_refused",
            "Choose an existing folder that is not your home folder, a hidden one or Zoro's own",
        )
    return real


@dataclass
class Launch:
    argv: list[str]
    first_line: bytes
    broker: guest.Broker | None
    control: Path

    def close(self) -> None:
        if self.broker is not None:
            self.broker.close()
        shutil.rmtree(self.control, ignore_errors=True)


def prepare(
    argv: tuple[str, ...],
    home: Path,
    *,
    hosts: tuple[str, ...] = (),
    environment: dict[str, str] | None = None,
    folder: Path | None = None,
    folder_write: bool = False,
    install: bool = False,
) -> Launch:
    """The command that starts `argv` in its sandbox. Blocking; run it on a thread."""
    why = problem()
    if why is not None:
        raise ToolError("mcp_unavailable", f"MCP servers need isolation: {why}")
    if home.is_symlink() or not home.is_dir():
        raise ToolError("mcp_unavailable", "The server's private folder is missing")
    control = Path(tempfile.mkdtemp(prefix="zoro-mcp-", dir=os.environ["XDG_RUNTIME_DIR"]))
    broker = None
    try:
        box = [
            "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns",
            "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--uid", "65534", "--gid", "65534", "--hostname", "zoro", "--clearenv",
            "--setenv", "HOME", HOME, "--setenv", "LANG", "C.UTF-8",
            "--setenv", "PATH", "/opt/node/bin:/usr/bin:/bin",
            "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local",
            "--symlink", "usr/bin", "/bin", "--symlink", "usr/bin", "/sbin",
            "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--proc", "/proc", "--dev", "/dev", "--size", str(256 * 1024 * 1024),
            "--tmpfs", "/tmp", "--dir", "/run", "--dir", "/etc",
            "--bind", str(home), HOME,
            "--ro-bind", guest.__file__, "/run/launcher.py",
            "--ro-bind", guest.__file__, "/run/zoro/launcher.py",
            "--ro-bind", str(Path(__file__).with_name("host.py")), "/run/host.py",
        ]  # fmt: skip
        found = runtime()
        if found.node is not None:
            box += ["--ro-bind", str(found.node), "/opt/node"]
        if install and found.uv is not None:
            box += ["--ro-bind", str(found.uv), "/opt/uv"]
        certificates = "/etc/ssl/certs/ca-certificates.crt"
        if Path(certificates).is_file():
            box += ["--ro-bind", certificates, certificates]
        for name in ("/etc/ld.so.cache", "/etc/alternatives"):
            if Path(name).exists():
                box += ["--ro-bind", name, name]
        if folder is not None:
            box += ["--bind" if folder_write else "--ro-bind", str(folder), "/files"]
        if hosts:
            limit = INSTALL_TUNNEL if install else guest.MAX_TUNNEL
            path = control / "egress.sock"
            broker = guest.Broker(str(path), hosts, slots=SLOTS, limit=limit)
            box += ["--ro-bind", str(path), "/run/egress.sock"]
        box += [
            "--chdir",
            HOME,
            "--remount-ro",
            "/",
            "--",
            "/usr/bin/python3",
            "-I",
            "/run/host.py",
        ]
        scope = [
            "/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
            "-p", "MemoryMax=1G", "-p", "MemorySwapMax=0", "-p", "TasksMax=128",
            "-p", "CPUQuota=200%", "--",
        ]  # fmt: skip
        setup = {
            "argv": argv,
            "environment": environment or {},
            "network": bool(hosts),
            "slots": SLOTS,
        }
        return Launch([*scope, *box], json.dumps(setup).encode() + b"\n", broker, control)
    except BaseException:
        if broker is not None:
            broker.close()
        shutil.rmtree(control, ignore_errors=True)
        raise


def host_environment() -> dict[str, str]:
    """What systemd-run itself needs. The sandbox starts from an empty environment."""
    keep = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"} | {
        name: os.environ[name] for name in keep if name in os.environ
    }
