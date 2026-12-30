"""D127 L2: one shell per user session on Linux, and its control socket.

The singleton is a Unix stream socket `$XDG_RUNTIME_DIR/zoro/shell.sock`. The directory is
created 0700 and must be a real directory owned by this user with no group/other access; the
socket is created 0600. Every connection's peer is checked with SO_PEERCRED (same uid, else
dropped), and the client checks the server's uid the same way.

The socket carries only fixed words and nothing else: `toggle` (show/hide the window),
`quick` (show/hide the small bar),
`voice` (start/stop push-to-talk) and `stop` (cancel the running task and be quiet). No task text,
no argument, no approval: approval stays a keyboard/click on the exact card in the window, and voice
never approves. A second start (second_start.py, D228) uses three more: `version` (which one runs),
`show` (bring up the window) and `replace` (quit for a newer version, only when no task runs).
`ping` only answers `pong` (how a second start finds the first). Anything else is
answered `refused` and dropped.
This replaces the Windows global hotkey, which Wayland does not allow; a compositor bind runs
`zoro-shell --toggle`, `--quick`, `--voice` or `--stop`.
"""

import contextlib
import errno
import os
import re
import socket
import stat
import struct
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

COMMANDS = frozenset({"toggle", "quick", "voice", "stop", "version", "show", "replace"})
_ANSWER = re.compile(r"[a-z0-9.-]{1,40}")
_MAX_LINE = 16
_ACCEPT_POLL_S = 0.5
_CLIENT_TIMEOUT_S = 3.0


class InstanceRefused(Exception):
    """The control socket's place is not private to this user; nothing is started."""


class Occupied(InstanceRefused):
    """A program of this user holds the socket, but takes no more connections."""


_AF_UNIX: int = getattr(socket, "AF_UNIX", 1)  # Linux only; Windows uses the named mutex.


def _uid() -> int:
    if sys.platform == "win32":
        raise InstanceRefused("The Unix control socket is Linux-only")
    return os.getuid()


def control_directory() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.path.isabs(runtime):
        raise InstanceRefused("XDG_RUNTIME_DIR is not set to an absolute folder")
    return Path(runtime) / "zoro"


def socket_path() -> Path:
    return control_directory() / "shell.sock"


def _private_directory(directory: Path) -> None:
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        info = os.lstat(directory)
    except OSError as exc:
        raise InstanceRefused(f"Cannot prepare {directory}") from exc
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != _uid()
        or info.st_mode & 0o077
    ):
        raise InstanceRefused(f"{directory} must be a private folder owned by you (mode 0700)")


@contextlib.contextmanager
def _one_at_a_time(directory: Path) -> Iterator[None]:
    """Two starts, or a start and a quit, in the same moment must not take each other's socket."""
    if sys.platform == "win32":
        raise InstanceRefused("The Unix control socket is Linux-only")
    import fcntl

    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        handle = os.open(directory / "shell.lock", flags, 0o600)
    except OSError as exc:
        raise InstanceRefused(f"Cannot prepare {directory}") from exc
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def _peer_uid(connection: socket.socket) -> int:
    return _peer(connection)[1]


def _peer(connection: socket.socket) -> tuple[int, int]:
    """The process and the user at the other end, as the kernel knows them."""
    so_peercred = getattr(socket, "SO_PEERCRED", 17)
    data = connection.getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
    pid, uid, _gid = struct.unpack("3i", data)
    return int(pid), int(uid)


class UnixSingleInstance:
    def __init__(self, path: Path | None = None):
        self.path = path or socket_path()
        self._socket: socket.socket | None = None
        self._identity: tuple[int, int] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def acquire(self) -> bool:
        """True if this is the only shell; the socket is held until release()."""
        _private_directory(self.path.parent)
        with _one_at_a_time(self.path.parent):
            return self._acquire()

    def _acquire(self) -> bool:
        server = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
        try:
            try:
                self._bind(server)
            except OSError as exc:
                if exc.errno != errno.EADDRINUSE:
                    raise InstanceRefused(f"Cannot create {self.path}") from exc
                if self._held():
                    server.close()
                    return False
                self._remove_stale()
                self._bind(server)
            server.listen(64)
            server.settimeout(_ACCEPT_POLL_S)
        except BaseException:
            server.close()
            raise
        info = os.lstat(self.path)
        self._identity = (info.st_dev, info.st_ino)
        self._socket = server
        return True

    def _bind(self, server: socket.socket) -> None:
        previous = os.umask(0o177)  # The socket is born 0600.
        try:
            server.bind(str(self.path))
        finally:
            os.umask(previous)
        os.chmod(self.path, 0o600)

    def _held(self) -> bool:
        """Another shell has the socket, even if it is too busy to answer."""
        try:
            return holder(self.path) is not None
        except Occupied:
            return True

    def _remove_stale(self) -> None:
        """A socket left by a crashed shell of this user is removed; anything else refuses."""
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return  # An older version, which knows no lock, has just quit.
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != _uid():
            raise InstanceRefused(f"{self.path} is not this user's stale Zoro socket")
        self.path.unlink(missing_ok=True)

    def serve(self, handlers: dict[str, Callable[[], Any]]) -> None:
        """Answer the known words (only those with a handler) on a daemon thread. A handler may
        give the short answer itself; otherwise it is `ok`."""
        if self._socket is None:
            raise RuntimeError("acquire() first")
        unknown = set(handlers) - COMMANDS
        if unknown:
            raise ValueError(f"Unknown control commands: {sorted(unknown)}")
        self._thread = threading.Thread(
            target=self._accept, args=(self._socket, dict(handlers)), name="zoro-control"
        )
        self._thread.daemon = True
        self._thread.start()

    def _accept(self, server: socket.socket, handlers: dict[str, Callable[[], Any]]) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return  # Closed by release().
            with connection:
                try:
                    if _peer_uid(connection) != _uid():
                        continue  # Another user's process: no answer at all.
                    connection.settimeout(1.0)
                    word = connection.recv(_MAX_LINE + 1).strip().decode("ascii", "replace")
                    if word == "ping":
                        connection.sendall(b"pong\n")
                    elif word in handlers:
                        said = handlers[word]()
                        answer = said if isinstance(said, str) and _ANSWER.fullmatch(said) else "ok"
                        connection.sendall(answer.encode("ascii") + b"\n")
                    else:
                        connection.sendall(b"refused\n")
                except OSError:
                    continue

    def release(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2 * _ACCEPT_POLL_S)  # Before the lock: it may still answer.
        if self._socket is None:
            return
        with _one_at_a_time(self.path.parent):
            self._release()

    def _release(self) -> None:
        server, self._socket = self._socket, None
        if server is not None:
            server.close()
        identity, self._identity = self._identity, None
        if identity is not None:
            try:
                info = os.lstat(self.path)
                if (info.st_dev, info.st_ino) == identity:
                    os.unlink(self.path)  # Only the socket this shell created.
            except OSError:
                pass


def holder(path: Path) -> int | None:
    """The process of this user that listens on the socket; None when nobody does."""
    client = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(_CLIENT_TIMEOUT_S)
    try:
        client.connect(str(path))
        pid, uid = _peer(client)
    except (ConnectionRefusedError, FileNotFoundError):
        return None
    except OSError as exc:
        raise Occupied(f"{path} does not answer") from exc
    finally:
        client.close()
    if uid != _uid():
        raise InstanceRefused(f"{path} belongs to another user's program")
    return pid


def send(command: str, path: Path | None = None) -> str | None:
    """Send one control word to the running shell; its reply, or None when none answers.
    The server must run as this user (SO_PEERCRED), else nothing is sent."""
    path = path or socket_path()
    client = socket.socket(_AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(_CLIENT_TIMEOUT_S)
    try:
        client.connect(str(path))
        if _peer_uid(client) != _uid():
            return None
        client.sendall(command.encode("ascii") + b"\n")
        return client.recv(64).decode("ascii", "replace").strip() or None
    except OSError:
        return None
    finally:
        client.close()


if __name__ == "__main__":  # A key runs this file by itself: a whole Zoro start would be too slow.
    raise SystemExit(0 if sys.argv[1:2] and send(sys.argv[1]) == "ok" else 1)
