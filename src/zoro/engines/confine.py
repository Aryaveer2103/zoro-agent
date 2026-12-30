"""The box an agent program runs in (D174).

The program's own tools are switched off, but Zoro does not rely on that. Even a program that
ignores every switch can only: read the system's program files, write into folders that vanish with
the job, renew its own sign-in, reach its vendor's own hosts, and ask Zoro for a tool.

- The person's home, other programs, the desktop, D-Bus and Zoro's own files do not exist inside.
- There is no network. Zoro's gate opens connections to the vendor's hosts by name, port 443 only.
- Of the program's settings folder only the sign-in file is there. It must be the real folder: the
  program renews its sign-in by replacing that file, and a lost renewal would sign the person out.
  Zoro never opens that file. Everything else is covered. What cannot be covered (a link, a socket)
  means that the program is not started.
- The kernel tells Zoro at once when a name appears in that folder or a covered file is replaced
  from outside, which takes its cover away. Zoro then stops the program. Something new also
  switches the engine off until the person has looked at it (orders.py), because it could give
  orders to the person's own later sessions.

Linux with Bubblewrap only. Without it an engine is not offered."""

import asyncio
import contextlib
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from zoro.background.folders import Folders
from zoro.engines import orders
from zoro.engines.base import EngineError

BWRAP = "/usr/bin/bwrap"
PYTHON = "/usr/bin/python3"
PORT = 3128
_MAX_LINKS = 32
_ETC = (
    "ssl",
    "ca-certificates",
    "pki",
    "crypto-policies",
    "ld.so.cache",
    "localtime",
    "nsswitch.conf",
)


@dataclass(frozen=True)
class Box:
    """What one engine needs inside."""

    program: Path  # The real program file.
    settings: Path  # The program's own settings folder; made visible with `keep` only.
    keep: tuple[str, ...]  # Its sign-in file.
    hosts: tuple[str, ...]
    env: dict[str, str]
    home_files: tuple[str, ...] = ()  # In the home, shown as an empty JSON document.
    # What the program makes in its settings folder by itself. Zoro makes it first, empty, so that
    # it can be covered too: then anything new there is a surprise.
    folders: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    # Names of its locks while it renews its own sign-in (D189). It must be able to take them away.
    locks: re.Pattern[str] | None = None
    # A folder that only Zoro uses for this program (D225). Nothing in it can reach the person's
    # own sessions, so nothing is watched: all but the sign-in is thrown away before each use.
    private: bool = False
    home: Path | None = None  # The home inside the box, when it is not the person's.
    at: str = ""  # Where in that home the settings folder appears.
    given: tuple[tuple[str, str], ...] = ()  # Files of Zoro's in that home: name and content.

    @property
    def inside(self) -> Path:
        return self.home / self.at if self.home is not None else self.settings

    def own(self, name: str) -> bool:
        return name in self.keep or (self.locks is not None and bool(self.locks.fullmatch(name)))


def available() -> str | None:
    """Why this computer cannot confine an engine, or None."""
    if os.name != "posix" or not Path("/proc/self/ns/net").exists():
        return "Using your subscription's own program works only on Linux for now"
    if not os.access(BWRAP, os.X_OK) or not os.access(PYTHON, os.X_OK):
        return "Install bubblewrap and python3 first. Zoro runs the program only inside a sandbox"
    return None


def _system() -> list[str]:
    """What every box starts from: the system's programs, read only, and no person's files."""
    out = [BWRAP, "--unshare-all", "--die-with-parent", "--clearenv"]
    out += ["--unshare-user", "--disable-userns", "--cap-drop", "ALL", "--hostname", "zoro"]
    out += ["--ro-bind", "/usr", "/usr"]
    for name in ("bin", "sbin", "lib", "lib64"):
        path = Path("/", name)
        if path.is_symlink():
            out += ["--symlink", os.readlink(path), str(path)]
        elif path.is_dir():
            out += ["--ro-bind", str(path), str(path)]
    for name in _ETC:
        out += ["--ro-bind-try", f"/etc/{name}", f"/etc/{name}"]
    return out + ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]


def command(box: Box, sockets: Path, work: Path, argv: Sequence[str]) -> list[str]:
    home = box.home or Path.home()
    empty = sockets / "empty.json"
    out = [*_system(), "--new-session", "--tmpfs", str(home)]
    out += ["--dir", "/zoro", "--bind", str(work), "/zoro/work"]
    for name in ("net.sock", "tools.sock", "tools.json", "guest.py"):
        out += ["--ro-bind", str(sockets / name), f"/zoro/{name}"]
    out += ["--ro-bind", str(sockets / "passwd"), "/etc/passwd"]
    if not box.program.is_relative_to("/usr"):
        out += ["--ro-bind", str(box.program), str(box.program)]
    out += ["--bind", str(box.settings), str(box.inside)]
    if box.private:
        for name in box.folders:
            out += ["--tmpfs", str(box.inside / name)]
    else:
        out += _covers(box, empty)
    for name in box.home_files:
        out += ["--ro-bind", str(empty), str(home / name)]
    for number, (name, _) in enumerate(box.given):
        out += ["--ro-bind", str(sockets / f"given{number}"), str(home / name)]
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "TMPDIR": "/tmp",
        "HTTPS_PROXY": f"http://127.0.0.1:{PORT}",
        "HTTP_PROXY": f"http://127.0.0.1:{PORT}",
        "NO_PROXY": "",
        **box.env,
    }
    for name, value in env.items():
        out += ["--setenv", name, value]
    out += ["--chdir", "/zoro/work", "--"]
    return [*out, PYTHON, "-I", "/zoro/guest.py", "run", str(PORT), *argv]


def _covers(box: Box, empty: Path) -> list[str]:
    out = []
    for entry in sorted(box.settings.iterdir()):
        if box.own(entry.name):
            continue
        if entry.is_dir():
            out += ["--tmpfs", str(entry)]
        elif entry.is_file():
            out += ["--ro-bind", str(empty), str(entry)]
    return out


# Keeps the terminal open when it did not work, so that the reason can be read.
_WAIT = 'if "$@"; then exit 0; fi; echo; echo "Not signed in. Press Enter to close."; read -r _'


def sign_in(box: Box, argv: Sequence[str]) -> list[str]:
    """The vendor's own sign-in in a terminal, for a private folder: no home, no desktop and no
    keyring, so that the program keeps its sign-in in the one file that a job can use too. The
    network is open: the program must reach its vendor's sign-in, wherever that is."""
    with _Hold(box.settings, alone=True):
        _clean(box)
    home = box.home or Path.home()
    out = [*_system(), "--share-net", "--tmpfs", str(home)]
    for name in ("/etc/resolv.conf", "/etc/hosts"):
        if Path(name).exists():
            out += ["--ro-bind", str(Path(name).resolve()), name]
    if not box.program.is_relative_to("/usr"):
        out += ["--ro-bind", str(box.program), str(box.program)]
    out += ["--bind", str(box.settings), str(box.inside)]
    env = {"HOME": str(home), "PATH": "/usr/bin", "LANG": "C.UTF-8", "TERM": "xterm-256color"}
    for name, value in {**env, **box.env}.items():
        out += ["--setenv", name, value]
    return [*out, "--chdir", str(home), "--", "/usr/bin/sh", "-c", _WAIT, "sign-in", *argv]


class _Hold:
    """Who uses a private folder: many jobs at once, or one that cleans it."""

    def __init__(self, folder: Path, alone: bool):
        self._path, self._alone = folder.with_name(folder.name + ".lock"), alone
        self._file: IO[str] | None = None

    def __enter__(self) -> "_Hold":
        if sys.platform == "win32":
            raise OSError("Linux only")
        import fcntl

        self._path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self._file = file = self._path.open("w")
        try:
            how = fcntl.LOCK_EX if self._alone else fcntl.LOCK_SH
            fcntl.flock(file, how | (fcntl.LOCK_NB if self._alone else 0))
        except OSError:
            file.close()
            raise EngineError("engine_busy", "Wait until its running task has ended") from None
        return self

    def __exit__(self, *_: object) -> None:
        if self._file is not None:
            self._file.close()


def signed_in(box: Box) -> bool:
    """Only whether the file is there. Zoro never opens it."""
    return any(_is_real(box.settings / name) for name in box.keep)


def _is_real(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 2


def _clean(box: Box) -> None:
    """Throws away all but a real sign-in file. The folder is Zoro's own."""
    box.settings.mkdir(parents=True, mode=0o700, exist_ok=True)
    box.settings.chmod(0o700)
    for entry in list(box.settings.iterdir()):
        if entry.name in box.keep and _is_real(entry):
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


Mark = tuple[int, int]


def _marks(box: Box) -> dict[str, Mark]:
    """Which file or folder each covered name is."""
    found = {}
    for entry in os.scandir(box.settings):
        if not box.own(entry.name):
            with contextlib.suppress(FileNotFoundError):  # Gone again since the listing.
                info = entry.stat(follow_symlinks=False)
                found[entry.name] = (info.st_dev, info.st_ino)
    return found


def _empty_lock(folder: Path, name: str) -> bool:
    """A lock beside a file that is there, with nothing in it. The person's own session of the
    same program makes one each time it writes its history (D191); it cannot hold any orders."""
    if not name.endswith(".lock") or not (folder / name.removesuffix(".lock")).is_file():
        return False
    lock = folder / name
    try:
        info = lock.lstat()
        if stat.S_ISDIR(info.st_mode):
            return not any(lock.iterdir())
        return stat.S_ISREG(info.st_mode) and info.st_size == 0
    except FileNotFoundError:
        return True  # Taken away again.
    except OSError:
        return False


def _prepare(box: Box) -> None:
    if box.private:
        with contextlib.suppress(EngineError), _Hold(box.settings, alone=True):
            _clean(box)  # Not while another job uses it.
        for name in box.folders:
            (box.settings / name).mkdir(mode=0o700, exist_ok=True)
        return
    for entry in sorted(box.settings.iterdir()):
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise EngineError(
                "engine_settings",
                f"{entry.name[:80]!r} in the program's settings folder is a link or a special "
                "file. Zoro cannot hide it from the program, so it was not started. Put the real "
                "file there to use this program",
            )
    for name in box.folders:
        (box.settings / name).mkdir(mode=0o700, exist_ok=True)
    for name in box.files:
        with contextlib.suppress(FileExistsError), (box.settings / name).open("x") as file:
            file.write("{}")


class Watch:
    """Tells at once when the settings folder changes in a way that the covers do not allow for."""

    def __init__(self, box: Box, folders: Folders):
        self._box = box
        self.left: list[str] = []  # New names.
        self.moved = False  # A cover fell off.
        self.alarm: Callable[[], None] = lambda: None
        self._folders = folders  # The kernel's own messages (background/folders.py).
        self._folders.watch({str(box.settings)})
        self._before = _marks(box)
        asyncio.get_running_loop().add_reader(self._folders.fd, self._look)

    def _look(self) -> None:
        if self._folders.changed():
            self._compare(at_end=False)

    def _compare(self, at_end: bool) -> None:
        now = _marks(self._box)
        passing = () if at_end else self._box.files  # Its half-written copies come and go.
        for name in sorted(set(now) - set(self._before) - set(self.left)):
            own = name.startswith(self._box.keep) or name in {f"{f}.lock" for f in self._box.files}
            if own or any(name.startswith(f"{f}.") for f in passing):
                continue
            if not _empty_lock(self._box.settings, name):
                self.left.append(name)
        self.moved = self.moved or any(
            now.get(n) != mark and not _empty_lock(self._box.settings, n)
            for n, mark in self._before.items()
        )
        if self.left or self.moved:
            self.alarm()

    def close(self) -> None:
        asyncio.get_running_loop().remove_reader(self._folders.fd)
        self._folders.close()
        self.alarm = lambda: None
        self._compare(at_end=True)


class _Unwatched:
    """For a private folder: there is nothing of the person's in it to protect."""

    def __init__(self) -> None:
        self.left: list[str] = []
        self.moved = False
        self.alarm: Callable[[], None] = lambda: None

    def close(self) -> None:
        pass


class Gate:
    """CONNECT to the vendor's hosts, nothing else."""

    def __init__(self, hosts: Sequence[str]):
        self.hosts = frozenset(hosts)
        self.refused: list[str] = []
        self._open: set[asyncio.Task[None]] = set()

    def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self._open.add(task)
        task.add_done_callback(self._open.discard)

    async def close(self) -> None:
        for task in list(self._open):
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        far: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(30):
                head = await reader.readuntil(b"\r\n\r\n")
            host = self._target(head)
            if host is None or len(self._open) > _MAX_LINKS:
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            async with asyncio.timeout(30):
                near, far = await asyncio.open_connection(host, 443, family=socket.AF_UNSPEC)
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_copy(reader, far), _copy(near, writer))
        except (OSError, TimeoutError, ValueError, EOFError, asyncio.LimitOverrunError):
            pass
        finally:
            for end in (writer, far):
                if end is not None:
                    end.close()

    def _target(self, head: bytes) -> str | None:
        parts = head.split(b"\r\n", 1)[0].decode("ascii", "replace").split(" ")
        if len(parts) == 3 and parts[0] == "CONNECT":
            host, _, port = parts[1].rpartition(":")
            if port == "443" and host.casefold() in self.hosts:
                return host.casefold()
        if len(self.refused) < 100:
            self.refused.append(" ".join(parts[:2])[:120])
        return None


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        writer.close()


def _private_folder() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = runtime if runtime and Path(runtime).is_dir() else None
    return Path(tempfile.mkdtemp(prefix="zoro-engine-", dir=base))


@dataclass
class Inside:
    root: Path  # Private folder with the sockets.
    work: Path  # The throwaway folder; the only place of the computer that can be written.
    gate: Gate
    watch: Watch | _Unwatched


@asynccontextmanager
async def boxed(box: Box, tools_json: str) -> AsyncIterator[Inside]:
    problem = available()
    if problem is not None:
        raise EngineError("engine_unavailable", problem)
    if sys.platform == "win32":
        raise OSError("Linux only")
    if not box.settings.is_dir():
        raise EngineError("engine_signed_out", "Sign in with the program itself first")
    await asyncio.to_thread(_prepare, box)
    hold = _Hold(box.settings, alone=False) if box.private else contextlib.nullcontext()
    try:
        with hold:
            async with _inside(box, tools_json) as inside:
                yield inside
    finally:
        if box.private:
            await asyncio.to_thread(_prepare, box)


@asynccontextmanager
async def _inside(box: Box, tools_json: str) -> AsyncIterator[Inside]:
    if sys.platform == "win32":
        raise OSError("Linux only")
    root = await asyncio.to_thread(_private_folder)
    gate = Gate(box.hosts)
    inside = Inside(
        root, root / "work", gate, _Unwatched() if box.private else Watch(box, Folders())
    )
    server = None
    try:
        inside.work.mkdir()
        shutil.copyfile(Path(__file__).with_name("guest.py"), root / "guest.py")
        (root / "empty.json").write_text("{}")
        (root / "tools.json").write_text(tools_json)
        for number, (_, content) in enumerate(box.given):
            (root / f"given{number}").write_text(content)
        home = box.home or Path.home()
        user = f"user:x:{os.getuid()}:{os.getgid()}::{home}:/usr/bin/sh\n"
        (root / "passwd").write_text(user)
        server = await asyncio.start_unix_server(gate.handle, root / "net.sock")
        yield inside
    finally:
        if server is not None:
            server.close()
        await gate.close()
        with contextlib.suppress(OSError):
            await asyncio.to_thread(shutil.rmtree, root)
        inside.watch.close()
        if inside.watch.left:
            await asyncio.to_thread(orders.remember, box.settings, inside.watch.left)
