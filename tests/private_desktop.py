"""A private, headless Linux desktop: its own compositor, D-Bus session, runtime folder and home.

Nothing here can reach the person's real session: the environment is built from nothing."""

import os
import shutil
import signal
import subprocess
import sys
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
if [ -n "$ZORO_TEST_HYPRLAND" ]; then
  unset SWAYSOCK
  "$ZORO_TEST_HYPRLAND" "$ZORO_TEST_SHIM" "$XDG_RUNTIME_DIR/$W" "$XDG_RUNTIME_DIR/shim-0" & SHIM=$!
  for _ in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/shim-0" ] && break; sleep 0.05; done
  WAYLAND_DISPLAY=shim-0 Hyprland --config "$1/hyprland.lua" >"$1/hyprland.log" 2>&1 & INNER=$!
  trap 'kill $INNER $SHIM $COMPOSITOR 2>/dev/null' EXIT
  H=
  for _ in $(seq 200); do
    N=$(ls "$XDG_RUNTIME_DIR" | grep -E '^wayland-[0-9]+$' | grep -vx "$W" | head -1)
    H=$(ls "$XDG_RUNTIME_DIR/hypr" 2>/dev/null | head -1)
    [ -n "$N" ] && [ -S "$XDG_RUNTIME_DIR/hypr/$H/.socket.sock" ] && break; sleep 0.05
  done
  [ -n "$N" ] && [ -n "$H" ] || { echo "Hyprland did not start" >&2; exit 50; }
  export WAYLAND_DISPLAY=$N HYPRLAND_INSTANCE_SIGNATURE=$H; sleep 0.5
fi
wtype -s 300000 -k Shift_L & sleep 0.2  # A keyboard: without one no window can have the focus.
shift; "$@"
"""
# No gaps, borders or motion: the app fills the screen, as it does in the private Sway.
_HYPRLAND = """
hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1 })
hl.config({
  general = { gaps_in = 0, gaps_out = 0, border_size = 0 },
  decoration = { rounding = 0, blur = { enabled = false }, shadow = { enabled = false } },
  misc = { disable_hyprland_logo = true, disable_splash_rendering = true,
    disable_watchdog_warning = true },
  animations = { enabled = false },
})
"""


def hyprland_missing() -> str | None:
    """Why Hyprland cannot be tested here, or None. Unlike Sway it always needs a graphics card."""
    if shutil.which("Hyprland") is None:
        return "needs Hyprland"
    return None if _render_nodes() else "needs a graphics card that Mesa can use"


def _render_nodes() -> list[str]:
    found = []
    for node in sorted(Path("/dev/dri").glob("renderD*")):
        driver = Path("/sys/class/drm") / node.name / "device/driver"
        if driver.resolve().name != "nvidia" and os.access(node, os.R_OK | os.W_OK):
            found.append(str(node))
    return found


def run(
    folder: Path,
    command: list[str],
    *,
    timeout: float = 60,
    extra: dict[str, str] | None = None,
    floating: bool = False,
    hyprland: bool = False,
    size: tuple[int, int] = (1280, 800),
    scale: int = 1,
) -> subprocess.CompletedProcess:
    # A Unix socket path has about 100 characters, so the runtime folder is a short one.
    runtime = Path(tempfile.mkdtemp(prefix="zd-"))
    home = folder / "home"
    home.mkdir()
    (folder / "sway.conf").write_text(
        f"xwayland disable\noutput HEADLESS-1 resolution {size[0]}x{size[1]}\n"
        + ("" if hyprland else f"output HEADLESS-1 scale {scale}\n")
        + "default_border none\n"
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
    if hyprland:
        (folder / "hyprland.lua").write_text(_HYPRLAND.replace("scale = 1", f"scale = {scale}"))
        environment |= {
            "ZORO_TEST_HYPRLAND": sys.executable,
            "ZORO_TEST_SHIM": str(Path(__file__).with_name("hyprland_shim.py")),
            "WLR_RENDERER": "gles2",
            "WLR_RENDER_DRM_DEVICE": _render_nodes()[0],
            "HYPRLAND_NO_SD_NOTIFY": "1",
            "HYPRLAND_NO_SD_VARS": "1",
            "HYPRLAND_NO_CRASHREPORTER": "1",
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
