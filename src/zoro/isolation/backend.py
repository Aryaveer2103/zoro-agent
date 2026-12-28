"""Windows controller for one bounded WSL2/Bubblewrap task at a time.

The only commands Windows launches are fixed WSL control commands. Workload argv is
serialized as data to a resource-limited service, never appended to a host shell.
"""

import asyncio
import base64
import contextlib
import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from zoro import platform
from zoro.isolation.models import Limits, RunRequest, RunResult
from zoro.isolation.paths import refuse_trusted_overlap
from zoro.platform import Feature, PlatformUnavailable, System
from zoro.tools.base import ToolError

# Fixed trusted bootstrap, executed without importing anything from drvfs. Expected hashes
# come from the controller command, not from workload argv/stdin. systemd owns /run lifetime.
BOOTSTRAP = r"""
import base64,hashlib,io,json,os,pathlib,re,runpy,sys
envelope=json.loads(sys.stdin.buffer.readline(524289))
runtime=envelope['runtime']
if not re.fullmatch(r'/run/zoro-p8-[a-f0-9]{32}',runtime):
    raise SystemExit('isolation_runtime_refused')
root=pathlib.Path(runtime)
if root.is_symlink() or root.stat().st_uid != 0:
    raise SystemExit('isolation_runtime_refused')
for name,expected in zip(('launcher.py','mcp_client.py'),sys.argv[1:],strict=True):
    data=base64.b64decode(envelope.pop(name),validate=True)
    if len(data)>131072 or hashlib.sha256(data).hexdigest()!=expected:
        raise SystemExit('isolation_runtime_hash_refused')
    target=root/name
    with target.open('xb') as f:
        f.write(data)
    target.chmod(0o500)
    if target.stat().st_uid!=0 or hashlib.sha256(target.read_bytes()).hexdigest()!=expected:
        raise SystemExit('isolation_runtime_hash_refused')
sys.argv=[str(root/'launcher.py')]
sys.stdin=io.TextIOWrapper(io.BytesIO(json.dumps(envelope).encode()+b'\n'))
runpy.run_path(sys.argv[0],run_name='__main__')
"""


def linux_path(path: Path) -> str:
    text = str(path.absolute())
    if not re.fullmatch(r"[A-Za-z]:\\[^\x00-\x1f]*", text):
        raise ToolError("isolation_scope_blocked", "A local Windows exchange path is required")
    return "/mnt/" + text[0].lower() + "/" + text[3:].replace("\\", "/")


class WslIsolation:
    def __init__(
        self, exchange: Path, *, distro: str = "Ubuntu", trusted_paths: tuple[Path, ...] = ()
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", distro):
            raise ValueError("Invalid trusted WSL distribution name")
        self.exchange = exchange.absolute()
        self.distro = distro
        self._trusted_paths = trusted_paths
        self._busy = False
        self._poisoned = False
        self.last_unit: str | None = None
        self._validate_exchange()

    @property
    def scope(self) -> str:
        return str(self.exchange) + " -> /project"

    def _validate_exchange(self) -> None:
        root = self.exchange
        refuse_trusted_overlap(root, self._launcher().parent, *self._trusted_paths)
        if root.parent == root or not root.is_dir():
            raise ToolError("isolation_scope_blocked", "An existing per-task exchange is required")
        # Refuse lexical parents containing links too; Path.resolve() would hide those.
        for parent in (root, *root.parents):
            info = parent.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ToolError("isolation_scope_blocked", "Linked exchange ancestry refused")
        pending = [(root, 0)]
        count, total = 0, 0
        while pending:
            folder, depth = pending.pop()
            if depth > 32:
                raise ToolError("isolation_scope_blocked", "Exchange depth exceeds 32")
            with os.scandir(folder) as entries:
                for entry in entries:
                    count += 1
                    info = entry.stat(follow_symlinks=False)
                    total += info.st_size
                    if (
                        count > 2000
                        or total > 64 * 1024 * 1024
                        or entry.name.casefold() == ".git"
                        or stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & 0x400
                        or info.st_nlink > 1
                        and stat.S_ISREG(info.st_mode)
                        or stat.S_ISREG(info.st_mode)
                        and not self._single_link(Path(entry.path))
                        or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                    ):
                        raise ToolError(
                            "isolation_scope_blocked", "Exchange contains forbidden entries"
                        )
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((Path(entry.path), depth + 1))

    @staticmethod
    def _single_link(path: Path) -> bool:
        if os.name != "nt":
            return path.lstat().st_nlink == 1
        # Windows DirEntry.stat() can omit the real hardlink count. Reuse the existing
        # no-follow Win32 metadata handle; this is admission, never an isolation substitute.
        from zoro.tools.workspace import windows

        handle = windows.open_handle(str(path), access=0x80, share=7)
        try:
            info = windows._info(handle)
            return info.links == 1 and not info.attributes & 0x400
        finally:
            handle.close()

    def _prefix(self) -> list[str]:
        if platform.current() is not System.WINDOWS:
            refusal = PlatformUnavailable(
                Feature.ISOLATION, reason="the WSL2 backend runs on Windows only"
            )
            raise ToolError("isolation_unavailable", str(refusal)) from refusal
        return [
            str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/wsl.exe"),
            "--distribution",
            self.distro,
            "--user",
            "root",
            "--exec",
        ]

    # D127 L1c: the host facts of a launch, extracted so BwrapIsolation can supply Linux ones.
    # On Windows each returns exactly what run()/_stop() used inline before.
    _launch_failed = "WSL2 isolation unavailable"

    def _command(
        self, prefix: list[str], unit: str, limits: Limits, sources: dict[str, bytes]
    ) -> list[str]:
        return [
            *prefix,
            "/usr/bin/env",
            "-i",
            "PATH=/usr/bin:/bin",
            "/usr/bin/systemd-run",
            "--quiet",
            "--wait",
            "--pipe",
            "--collect",
            "--service-type=exec",
            "--unit=" + unit,
            "-p",
            "RuntimeDirectory=" + unit.removesuffix(".service"),
            "-p",
            f"MemoryMax={limits.memory_mb * 1024 * 1024}",
            "-p",
            "MemorySwapMax=0",
            "-p",
            "MemoryAccounting=yes",
            "-p",
            "OOMPolicy=kill",
            "-p",
            f"CPUQuota={limits.cpu_percent}%",
            "-p",
            f"TasksMax={limits.tasks}",
            "-p",
            f"RuntimeMaxSec={limits.seconds}",
            "-p",
            "TimeoutStopSec=2",
            "-p",
            "KillMode=control-group",
            "-p",
            "SendSIGKILL=yes",
            "-p",
            "LimitCORE=0",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
            "-p",
            "SystemCallArchitectures=native",
            "-p",
            "LimitFSIZE=16777216",
            "/usr/bin/env",
            "-i",
            "PATH=/usr/bin:/bin",
            "/usr/bin/python3",
            "-I",
            "-c",
            BOOTSTRAP,
            *(hashlib.sha256(data).hexdigest() for data in sources.values()),
        ]

    def _spawn_options(self) -> dict[str, Any]:
        return {}

    def _envelope_paths(self, unit: str) -> dict[str, str]:
        return {
            "exchange": linux_path(self.exchange),
            "runtime": "/run/" + unit.removesuffix(".service"),
        }

    def _systemctl(self, *arguments: str) -> list[str]:
        return [*self._prefix(), "/usr/bin/systemctl", *arguments]

    def _launcher(self) -> Path:
        return Path(__file__).with_name("guest.py")

    async def _stop(self, unit: str) -> None:
        process = await asyncio.create_subprocess_exec(
            *self._systemctl("stop", unit),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(10):
                await process.wait()
        except BaseException:
            process.kill()
            await process.wait()
            raise
        # A collected/missing unit is inactive. is-active returns 3 or 4 for these states.
        check = await asyncio.create_subprocess_exec(
            *self._systemctl("is-active", "--quiet", unit),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(10):
                code = await check.wait()
        except BaseException:
            check.kill()
            await check.wait()
            raise
        if code not in {3, 4}:
            raise ToolError("isolation_teardown_failed", "Cannot verify task cgroup teardown")

    async def run(self, request: RunRequest) -> RunResult:
        # Revalidation rejects constructed/copied objects that bypass Pydantic validation.
        request = RunRequest.model_validate_json(request.model_dump_json())
        self._validate_agent_request(request)
        if self._busy or self._poisoned:
            raise ToolError("isolation_unavailable", "Isolation busy or teardown previously failed")
        self._busy = True
        process: asyncio.subprocess.Process | None = None
        unit = "zoro-p8-" + uuid4().hex + ".service"
        self.last_unit = unit
        launched = False
        try:
            await asyncio.to_thread(self._validate_exchange)
            prefix = self._prefix()
            sources = await asyncio.to_thread(self._runtime_sources)
            limits = request.limits
            command = self._command(prefix, unit, limits, sources)
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=65536,
                    **self._spawn_options(),
                )
            except OSError as exc:
                raise ToolError("isolation_unavailable", self._launch_failed) from exc
            launched = True
            payload = request.model_dump(mode="json")
            payload.update(self._envelope_paths(unit))
            payload.update(
                {name: base64.b64encode(data).decode("ascii") for name, data in sources.items()}
            )
            import json

            assert (
                process.stdin is not None
                and process.stdout is not None
                and process.stderr is not None
            )
            process.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
            await process.stdin.drain()
            process.stdin.close()
            exceeded = asyncio.Event()

            async def read(stream: asyncio.StreamReader) -> bytes:
                kept = bytearray()
                while chunk := await stream.read(8192):
                    remaining = limits.output_bytes - len(kept)
                    kept.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        exceeded.set()
                        # Keep draining without retaining bytes until teardown closes the
                        # pipe. Stopping reads can deadlock asyncio's process.wait().
                return bytes(kept)

            out = asyncio.create_task(read(process.stdout))
            err = asyncio.create_task(read(process.stderr))
            wait = asyncio.create_task(process.wait())
            overflow = asyncio.create_task(exceeded.wait())
            timed_out = False
            try:
                async with asyncio.timeout(limits.seconds + 10):
                    await asyncio.wait((wait, overflow), return_when=asyncio.FIRST_COMPLETED)
                    if exceeded.is_set():
                        await self._stop(unit)
                    await wait
                    stdout, stderr = await asyncio.gather(out, err)
            except TimeoutError:
                timed_out = True
                await self._stop(unit)
                if process.returncode is None:
                    process.kill()
                await process.wait()
                stdout, stderr = await asyncio.gather(out, err)
            except asyncio.CancelledError:
                # Stop the cgroup while readers still drain. Cancelling readers first can
                # leave a full pipe transport preventing process.wait() from completing.
                cleanup = asyncio.create_task(self._stop(unit))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                raise
            finally:
                for task in (out, err, wait, overflow):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(out, err, wait, overflow, return_exceptions=True)
            return RunResult(
                exit_code=process.returncode or 0,
                stdout=self._decode(stdout, limits.output_bytes),
                stderr=self._decode(stderr, limits.output_bytes),
                truncated=exceeded.is_set(),
                timed_out=timed_out,
            )
        finally:
            if launched:
                # Shield cleanup from the cancellation that brought us here. A second cancel
                # must not permit another workload while cleanup is still pending.
                cleanup = asyncio.create_task(self._stop(unit))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    try:
                        await cleanup
                    except BaseException:
                        self._poisoned = True
                    raise
                except BaseException:
                    self._poisoned = True
                    raise
                finally:
                    if process is not None:
                        await self._reap(process)
                    try:
                        await asyncio.to_thread(self._remove_guard, unit)
                    except OSError as exc:
                        self._poisoned = True
                        raise ToolError(
                            "isolation_teardown_failed", "Exchange guard cleanup failed"
                        ) from exc
            self._busy = False

    @staticmethod
    def _validate_agent_request(request: RunRequest) -> None:
        if request.profile == "agent" or request.agent_provider is not None:
            if (
                request.agent_provider is None
                or request.profile not in {"agent", "reviewer"}
                or request.argv[0] != "/opt/zoro-agents/" + request.agent_provider
            ):
                raise ToolError(
                    "agent_profile_blocked", "Agent profile requires its matching trusted CLI"
                )

    def _runtime_sources(self) -> dict[str, bytes]:
        sources = {
            "launcher.py": self._launcher().read_bytes(),
            "mcp_client.py": Path(__file__).with_name("mcp_client.py").read_bytes(),
        }
        if any(len(data) > 131072 for data in sources.values()):
            raise ToolError("isolation_unavailable", "Trusted runtime exceeds delivery bound")
        return sources

    async def _reap(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()

        async def discard(stream: asyncio.StreamReader | None) -> None:
            if stream is not None:
                while await stream.read(8192):
                    pass

        try:
            async with asyncio.timeout(5):
                await asyncio.gather(
                    process.wait(), discard(process.stdout), discard(process.stderr)
                )
        except TimeoutError as exc:
            self._poisoned = True
            raise ToolError(
                "isolation_teardown_failed", "WSL controller pipes did not close"
            ) from exc

    @staticmethod
    def _decode(raw: bytes, limit: int) -> str:
        return (
            raw.decode("utf-8", errors="replace")
            .encode("utf-8")[:limit]
            .decode("utf-8", errors="ignore")
        )

    def _remove_guard(self, unit: str) -> None:
        guard = self.exchange / ".git"
        if guard.exists():
            if guard.is_symlink() or getattr(guard.lstat(), "st_file_attributes", 0) & 0x400:
                raise OSError("Linked guard")
            marker = guard / ".zoro-owner"
            if marker.is_file() and marker.read_text() == unit.removesuffix(".service"):
                marker.unlink()
                guard.rmdir()  # Exact owned paths only. Never recursively delete task output.
            elif not marker.exists():
                raise OSError("Unowned exchange guard")


# D127 L1c: the Linux bootstrap. Identical to BOOTSTRAP except the runtime directory: a per-user
# systemd RuntimeDirectory (/run/user/<uid>/zoro-p8-<hex>), owned by the invoking user with no
# group/other access, instead of root's /run/zoro-p8-<hex>.
LINUX_BOOTSTRAP = BOOTSTRAP.replace(
    r"""if not re.fullmatch(r'/run/zoro-p8-[a-f0-9]{32}',runtime):
    raise SystemExit('isolation_runtime_refused')
root=pathlib.Path(runtime)
if root.is_symlink() or root.stat().st_uid != 0:
    raise SystemExit('isolation_runtime_refused')""",
    r"""if not re.fullmatch(r'/run/user/[0-9]+/zoro-p8-[a-f0-9]{32}',runtime):
    raise SystemExit('isolation_runtime_refused')
root=pathlib.Path(runtime)
if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
    raise SystemExit('isolation_runtime_refused')""",
).replace("if target.stat().st_uid!=0 or", "if target.stat().st_uid!=os.getuid() or")
assert LINUX_BOOTSTRAP.count("os.getuid()") == 2  # Both ownership checks were rewritten.

_TOOLS = ("/usr/bin/bwrap", "/usr/bin/systemd-run", "/usr/bin/systemctl", "/usr/bin/python3")
_PROBE = (
    "/usr/bin/bwrap",
    "--unshare-all",
    "--unshare-user",
    "--unshare-cgroup",
    "--disable-userns",
    "--die-with-parent",
    "--new-session",
    "--cap-drop",
    "ALL",
    "--uid",
    "65534",
    "--gid",
    "65534",
    "--clearenv",
    "--ro-bind",
    "/usr",
    "/usr",
    "--symlink",
    "usr/bin",
    "/bin",
    "--symlink",
    "usr/lib",
    "/lib",
    "--symlink",
    "usr/lib64",
    "/lib64",
    "--proc",
    "/proc",
    "--dev",
    "/dev",
    "/usr/bin/true",
)


def _root_owned_tool(path: str) -> bool:
    try:
        info = os.stat(path)  # The tool itself; /usr/bin is a real directory on the host.
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def linux_readiness() -> str | None:
    """None when unprivileged Bubblewrap isolation can run here; otherwise the reason it cannot.
    Every check refuses; nothing is ever run without the sandbox."""
    import subprocess

    if sys.platform == "win32" or platform.current() is not System.LINUX:
        return "the Bubblewrap backend runs on Linux only"
    for tool in _TOOLS:
        if not _root_owned_tool(os.path.realpath(tool)):
            return f"{tool} is missing or not a root-owned, non-writable program"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    uid = os.getuid()
    try:
        info = os.lstat(runtime) if runtime else None
    except OSError:
        info = None
    if (
        info is None
        or runtime != f"/run/user/{uid}"
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != uid
        or info.st_mode & 0o077
    ):
        return "XDG_RUNTIME_DIR must be the private /run/user/<uid> of this user"
    controllers = Path(
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers"
    )
    try:
        delegated = set(controllers.read_text().split())
    except OSError:
        delegated = set()
    if not {"cpu", "memory", "pids"} <= delegated:
        return "the systemd user manager lacks delegated cpu, memory and pids controllers"
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            if not any(line.startswith("Seccomp:") for line in status):
                return "the kernel does not support seccomp"
    except OSError:
        return "the kernel's seccomp support cannot be established"
    for argv in (["/usr/bin/systemctl", "--user", "show-environment"], list(_PROBE)):
        try:
            done = subprocess.run(
                argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            done = None
        if done is None or done.returncode != 0:
            if argv[0].endswith("systemctl"):
                return "the systemd user manager is not reachable"
            return "Bubblewrap cannot create user namespaces here (on Ubuntu: see the user guide)"
    return None


class BwrapIsolation(WslIsolation):
    """D127 L1c: the same controller and guest contract, launched directly on Linux.

    `systemd-run --user` starts one transient unit per task with the same resource properties as
    the WSL unit; its bootstrap verifies and installs guest.py, which runs every workload inside
    the unchanged Bubblewrap sandbox (uid 65534, all namespaces unshared, loopback only unless the
    broker grants hosts, read-only /usr, only the exchange at /project, seccomp in the workload).
    Coding agents and the knight browser are Windows-only and refuse typed. Readiness is checked
    when the controller is built (on a worker thread); without it every run refuses."""

    _launch_failed = "Bubblewrap isolation unavailable"

    def __init__(
        self,
        exchange: Path,
        *,
        distro: str = "Ubuntu",  # Accepted for the shared factory signature; unused on Linux.
        trusted_paths: tuple[Path, ...] = (),
        readiness: Any = linux_readiness,
    ) -> None:
        super().__init__(exchange, distro=distro, trusted_paths=trusted_paths)
        self._problem: str | None = readiness()

    @property
    def scope(self) -> str:
        return str(self.exchange) + " -> /project"

    def _prefix(self) -> list[str]:
        if platform.current() is not System.LINUX or self._problem is not None:
            refusal = PlatformUnavailable(
                Feature.ISOLATION, reason=self._problem or "the Bubblewrap backend is Linux-only"
            )
            raise ToolError("isolation_unavailable", str(refusal)) from refusal
        return []

    @staticmethod
    def _validate_agent_request(request: RunRequest) -> None:
        if request.profile in {"agent", "browser"} or request.agent_provider is not None:
            raise ToolError(
                "agent_profile_blocked",
                "Coding agents and the knight browser run only in the Windows WSL2 backend",
            )

    def _runtime_parent(self) -> str:
        if sys.platform == "win32":
            raise ToolError("isolation_unavailable", "the Bubblewrap backend is Linux-only")
        return f"/run/user/{os.getuid()}"

    def _command(
        self, prefix: list[str], unit: str, limits: Limits, sources: dict[str, bytes]
    ) -> list[str]:
        windows = super()._command([], unit, limits, sources)
        # The same unit properties, as a user unit, with a private runtime directory and the
        # Linux bootstrap. systemd-run needs the session bus, so no `env -i` in front of it.
        start = windows.index("/usr/bin/systemd-run")
        command = [*prefix, "/usr/bin/systemd-run", "--user", *windows[start + 1 :]]
        command[command.index("-c") + 1] = LINUX_BOOTSTRAP
        at = command.index("RuntimeDirectory=" + unit.removesuffix(".service"))
        command[at + 1 : at + 1] = ["-p", "RuntimeDirectoryMode=0700"]
        return command

    def _spawn_options(self) -> dict[str, Any]:
        keep = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        env.update({name: os.environ[name] for name in keep if name in os.environ})
        return {"env": env}

    def _envelope_paths(self, unit: str) -> dict[str, str]:
        return {
            "exchange": str(self.exchange),
            "runtime": self._runtime_parent() + "/" + unit.removesuffix(".service"),
            "host": "linux",
        }

    def _systemctl(self, *arguments: str) -> list[str]:
        self._prefix()
        return ["/usr/bin/systemctl", "--user", *arguments]


def isolation_class() -> type[WslIsolation]:
    """D127: the platform's isolation controller (Windows: WslIsolation, unchanged)."""
    return BwrapIsolation if platform.current() is System.LINUX else WslIsolation
