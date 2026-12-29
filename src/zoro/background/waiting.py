"""The background service (D180): `python -m zoro.background.waiting`.

It waits and nothing else: for a time, or for the kernel to say that something in a folder changed.
Only the standard library is loaded, no window, browser, voice, model or tool. When a routine is due
it starts Zoro's ordinary unattended run as another program, which ends again (job.py); when a
timer or a download is over it shows one of Zoro's fixed sentences. It never reads a file's
content, never calls a model and holds no key."""

import contextlib
import os
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from zoro.background import state
from zoro.background.folders import Folders

assert sys.platform != "win32", "The background service is for Linux"

_PARTIAL = (".crdownload", ".part", ".partial", ".download", ".opdownload", ".aria2", ".!ut")
SETTLE_S = 2.0  # A finished file is still this long after its last change.
LONGEST_S = 30.0  # While a clock time is waited for: a computer that slept notices soon.
NO_NETWORK_S = 60.0
MOST_PAUSE_S = 3600.0
MAX_ENTRIES = 5000


class Download:
    """Is the download finished? Names, sizes and times decide; no content is read.

    Browsers write to a name such as `x.crdownload` or `x.part` and rename it at the end. A program
    that writes the real name directly is finished when the file stayed the same for a moment."""

    def __init__(self, folder: str, since: float):
        self.folder, self.since = folder, since
        self.partial = False  # One was seen, so a download is really going on.
        self.quiet_since: float | None = None
        self._last: dict[str, tuple[int, int]] | None = None

    def look(self, now: float) -> str | None:
        """None: not yet. "done", or "stopped" when it ended without leaving a file."""
        files = self._files()
        if files is None:
            return None
        changed = files != self._last
        self._last = files
        if any(name.casefold().endswith(_PARTIAL) for name in files):
            self.partial, self.quiet_since = True, None
            return None
        new = [n for n, (size, made) in files.items() if size and made / 1e9 >= self.since - 1]
        if not new and not self.partial:
            self.quiet_since = None
            return None
        if changed or self.quiet_since is None:
            self.quiet_since = now
            return None
        if now - self.quiet_since < SETTLE_S:
            return None
        return "done" if new else "stopped"

    def _files(self) -> dict[str, tuple[int, int]] | None:
        found = {}
        try:
            with os.scandir(self.folder) as entries:
                for count, entry in enumerate(entries):
                    if count >= MAX_ENTRIES:
                        break
                    with contextlib.suppress(OSError):
                        if entry.is_file(follow_symlinks=False):
                            info = entry.stat(follow_symlinks=False)
                            newest = max(info.st_mtime_ns, info.st_ctime_ns)
                            found[entry.name] = (info.st_size, newest)
        except OSError:
            return None
        return found


def online() -> bool:
    """A route to somewhere. Without one a routine waits instead of failing."""
    for table in ("/proc/net/route", "/proc/net/ipv6_route"):
        with contextlib.suppress(OSError), open(table, encoding="ascii") as file:
            for line in file:
                parts = line.split()
                if len(parts) > 2 and parts[1] == "00000000" and parts[2] != "00000000":
                    return True
                if len(parts) == 10 and parts[0] == "0" * 32 and parts[9] != "lo":
                    return True
    return False


def window_open() -> bool:
    """The window runs routines itself while it is open. It answers `pong` on its own socket."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    try:
        with socket.socket(socket.AF_UNIX) as link:
            link.settimeout(1)
            link.connect(os.path.join(runtime, "zoro", "shell.sock"))
            link.sendall(b"ping\n")
            return link.recv(16).startswith(b"pong")
    except OSError:
        return False


class Service:
    def __init__(
        self,
        where: Path,
        *,
        tell: Callable[[str], None],
        start_job: Callable[[], object],
        clock: Callable[[], float] = time.time,
        has_network: Callable[[], bool] = online,
        busy: Callable[[], bool] = window_open,
    ):
        self._where, self._tell, self._start_job = where, tell, start_job
        self._clock, self._online, self._busy = clock, has_network, busy
        self._folders = Folders()
        self._downloads: dict[str, Download] = {}
        self._job_after = 0.0  # Not before this: no network, or a job has just been started.
        self._new_files = False
        self._tried: tuple[float | None, int] = (None, 0)  # The same slot, started so often.
        self.wakes = 0
        where.mkdir(mode=0o700, parents=True, exist_ok=True)

    @property
    def fd(self) -> int:
        return self._folders.fd

    def step(self) -> float | None:
        """Deal with what is due now. Returns how long to wait at most; None: until something
        changes."""
        self.wakes += 1
        now = self._clock()
        changed = self._folders.changed()
        known = state.load(self._where)
        wanted = {str(self._where), *known.folders}
        wanted |= {w.folder for w in known.waits if w.kind == "download"}
        self._folders.watch(wanted)
        waits: list[float] = []
        if self._folders.missing(wanted):
            waits.append(LONGEST_S)  # A folder that is not there (yet): look again.
        for wait in known.waits:
            if wait.kind == "timer":
                if wait.at <= now:
                    self._over(wait, "timer")
                else:
                    waits.append(min(LONGEST_S, wait.at - now))
            else:
                verdict = self._download(wait).look(now)
                if verdict is not None:
                    self._over(wait, verdict)
                elif self._downloads[wait.id].quiet_since is not None:
                    waits.append(SETTLE_S + 0.1)
        for gone in set(self._downloads) - {w.id for w in known.waits}:
            del self._downloads[gone]
        self._new_files |= any(f in changed for f in known.folders)
        due = known.next_job is not None and known.next_job <= now
        if known.next_job is not None and not due:
            waits.append(min(LONGEST_S, known.next_job - now))
        if due or self._new_files:
            if now < self._job_after:
                waits.append(self._job_after - now)
            elif not self._online() or self._busy():
                waits.append(LONGEST_S)
            else:
                self._new_files = False
                slot, times = self._tried
                times = times + 1 if due and slot == known.next_job else 0
                self._tried = (known.next_job if due else None, times)
                pause = min(MOST_PAUSE_S, NO_NETWORK_S * 2**times)  # It did not plan a next time.
                self._job_after = now + pause
                self._start_job()
                waits.append(pause)
        return max(0.05, min(waits)) if waits else None

    def _download(self, wait: state.Wait) -> Download:
        if wait.id not in self._downloads:
            self._downloads[wait.id] = Download(wait.folder, wait.made)
        return self._downloads[wait.id]

    def _over(self, wait: state.Wait, what: str) -> None:
        if state.remove(self._where, wait.id):  # Told once, also with the window open.
            self._tell(what)

    def close(self) -> None:
        self._folders.close()


def run(service: Service) -> None:
    """Until SIGTERM. One system call waits for a change or for the next time."""
    ears, mouth = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.set_wakeup_fd(mouth)
    stopped = False

    def stop(*_: object) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    poll = select.poll()
    poll.register(service.fd, select.POLLIN)
    poll.register(ears, select.POLLIN)
    while not stopped:
        try:
            longest = service.step()
        except (OSError, TimeoutError, ValueError) as exc:
            print(f"background: {type(exc).__name__}", file=sys.stderr, flush=True)
            longest = LONGEST_S
        poll.poll(None if longest is None else int(longest * 1000) + 1)
        with contextlib.suppress(BlockingIOError):
            os.read(ears, 512)
        with contextlib.suppress(ChildProcessError):  # Jobs that ended.
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass


def _other(module: str, *arguments: str) -> None:
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [sys.executable, "-m", module, *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            start_new_session=False,
        )


def main() -> None:
    where = state.folder()
    service = Service(
        where,
        tell=lambda what: _other("zoro.background.say", what),
        start_job=lambda: _other("zoro.background.job"),
    )
    try:
        run(service)
    finally:
        service.close()


if __name__ == "__main__":
    main()
