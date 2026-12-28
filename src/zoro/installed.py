"""`zoro update` and `zoro uninstall`: hand over to the installer that made this installation."""

import os
import sys
from pathlib import Path


def installer(prefix: str | None = None) -> Path | None:
    """<folder>/install.sh, when this Python is <folder>/versions/<one>/venv."""
    parents = Path(prefix or sys.prefix).resolve().parents
    if len(parents) < 3 or parents[1].name != "versions":
        return None
    script = parents[2] / "install.sh"
    return script if script.is_file() and (parents[2] / "current").is_symlink() else None


def main(action: str, argv: list[str]) -> None:
    script = installer()
    if script is None:
        print(
            f"zoro {action}: this copy was not installed by install.sh. "
            "In a source folder, use git and uv sync",
            file=sys.stderr,
        )
        raise SystemExit(1)
    environment = {**os.environ, "ZORO_INSTALL_DIR": str(script.parent)}
    # The installer replaces this program: it may delete the folder this Python runs from.
    os.execve("/bin/bash", ["bash", str(script), f"--{action}", *argv], environment)
