"""`zoro-app`: the installed app's entry point (U.3, D81). No console window.

Before the shell starts, Playwright's Chromium is downloaded on first use into Zoro's data
folder and is used only if its executable matches the SHA-256 pinned for the locked Playwright
build. Artifacts go to Zoro's data folder too. Everything else is `zoro-shell`.
"""

import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro.product import DATA_FOLDER, NAME

PLAYWRIGHT_VERSION = "1.63.0"  # uv.lock
CHROMIUM_REVISION = "1243"  # Playwright 1.63.0's Chromium build
# chrome.exe of that build (4,508,160 bytes), hashed from Playwright's own download on this
# machine; the install round trip downloads it again into a clean folder and checks it.
CHROME_SHA256 = "9b07943f834485b43c9d54caea2951c78715f9f07070a80ab6658465ebd3e711"

Run = Callable[..., "subprocess.CompletedProcess[Any]"]


class LaunchRefused(Exception):
    pass


def chrome_path(browsers: Path) -> Path:
    return browsers / f"chromium-{CHROMIUM_REVISION}" / "chrome-win64" / "chrome.exe"


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_browser(browsers: Path, run: Run = subprocess.run) -> None:
    chrome = chrome_path(browsers)
    if not chrome.is_file():
        env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers)}
        done = run([sys.executable, "-m", "playwright", "install", "chromium"], env=env)
        if done.returncode != 0 or not chrome.is_file():
            raise LaunchRefused("The browser could not be downloaded; check the connection")
    if _digest(chrome) != CHROME_SHA256:
        raise LaunchRefused(
            f"The downloaded browser does not match the pinned build; delete {browsers} "
            "and start Zoro again"
        )


def _shell_main() -> None:
    from zoro.shell.app import main as shell

    shell()


def _tell(text: str) -> None:
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, NAME, 0x10)
    else:
        print(text, file=sys.stderr)


def main() -> None:
    from zoro import platform
    from zoro.platform import Feature, System

    if not platform.available(Feature.SHELL):  # D127: before any download or data folder.
        _tell(str(platform.refusal(Feature.SHELL)))
        raise SystemExit(1)
    if platform.current() is not System.WINDOWS:  # The pinned chrome-win64 installer launcher.
        _tell("zoro-app is the Windows installer's launcher; on Linux run zoro-shell")
        raise SystemExit(1)
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        _tell("LOCALAPPDATA is not set; Zoro cannot find its data folder")
        raise SystemExit(2)
    data = Path(local) / DATA_FOLDER
    browsers = Path(os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(data / "browsers")))
    try:
        ensure_browser(browsers)
    except LaunchRefused as exc:
        _tell(str(exc))
        raise SystemExit(2) from None
    sys.argv = [sys.argv[0], "--artifacts", str(data / "artifacts"), *sys.argv[1:]]
    _shell_main()


if __name__ == "__main__":
    main()
