"""A private, headless Linux desktop: its own compositor, D-Bus session, runtime folder and home.

Nothing here can reach the person's real session: the environment is built from nothing."""

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

NEEDED = ("sway", "dbus-run-session", "wtype", "setsid")
MISSING = [name for name in NEEDED if shutil.which(name) is None]
_SCRIPT = """
sway -c "$1/sway.conf" >"$1/sway.log" 2>&1 & COMPOSITOR=$!
trap 'kill $COMPOSITOR 2>/dev/null' EXIT
for _ in $(seq 100); do
  W=$(ls "$XDG_RUNTIME_DIR" 2>/dev/null | grep -E '^wayland-[0-9]+$' | head -1)
  S=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.*.sock 2>/dev/null | head -1)
  [ -n "$W" ] && [ -n "$S" ] && break; sleep 0.05
done
export WAYLAND_DISPLAY=$W SWAYSOCK=$S ZORO_TEST_PRIVATE_DESKTOP=1
wtype -s 300000 -k Shift_L & sleep 0.2  # A keyboard: without one no window can have the focus.
shift; "$@"
"""


def run(
    folder: Path,
    command: list[str],
    *,
    timeout: float = 60,
    extra: dict[str, str] | None = None,
    floating: bool = False,
) -> subprocess.CompletedProcess:
    # A Unix socket path has about 100 characters, so the runtime folder is a short one.
    runtime = Path(tempfile.mkdtemp(prefix="zd-"))
    home = folder / "home"
    home.mkdir()
    (folder / "sway.conf").write_text(
        "xwayland disable\noutput HEADLESS-1 resolution 1280x800\ndefault_border none\n"
        'seat seat0 fallback true\nfor_window [title=".*"] floating '
        + ("enable\n" if floating else "disable\n")
    )
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(runtime),
        "LANG": "C.UTF-8",
        "WLR_BACKENDS": "headless",
        "WLR_RENDERER": "pixman",
        "WLR_LIBINPUT_NO_DEVICES": "1",
        "GDK_BACKEND": "wayland",
        "GSETTINGS_BACKEND": "memory",
        # The default broker needs systemd, which a private session does not have.
        "ATSPI_DBUS_IMPLEMENTATION": "dbus-daemon",
        "PYTHONPATH": os.pathsep.join(
            [str(Path(__file__).parents[1] / "src"), str(Path(__file__).parent)]
        ),
        **(extra or {}),
    }
    # Files, not pipes: a throwaway app that outlives the command would hold a pipe open.
    with open(folder / "out.txt", "w+b") as out, open(folder / "err.txt", "w+b") as err:
        process = subprocess.Popen(
            ["dbus-run-session", "--", "bash", "-c", _SCRIPT, "private", str(folder), *command],
            env=environment,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            process.wait(timeout)
        except subprocess.TimeoutExpired:
            pass  # Reported through the return code: the caller sees what was written so far.
        finally:
            _stop_everything(runtime, process)
            shutil.rmtree(runtime, ignore_errors=True)
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", "replace"))
    return subprocess.CompletedProcess(command, process.returncode, *texts)


def _stop_everything(runtime: Path, process: subprocess.Popen) -> None:
    """Stop only processes whose environment names this private runtime folder."""
    marker = f"XDG_RUNTIME_DIR={runtime}\0".encode()
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            try:
                if marker in (entry / "environ").read_bytes() + b"\0":
                    os.kill(int(entry.name), signal.SIGTERM)
            except OSError:
                continue
    if process.poll() is None:
        process.kill()
        process.wait()
