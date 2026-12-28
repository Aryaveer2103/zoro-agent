"""Canonical Windows overlap checks for writable exchanges and trusted runtime roots."""

import ntpath
import os
import sys
from pathlib import Path

from zoro.product import DATA_FOLDER
from zoro.tools.base import ToolError


def canonical(path: Path) -> str:
    # resolve catches aliases/junctions; admission separately refuses linked ancestry.
    return ntpath.normpath(str(path.resolve())).casefold()


def refuse_trusted_overlap(exchange: Path, *extra: Path) -> None:
    roots = [
        Path(__file__).parents[1],
        Path(__file__).parent,
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(sys.executable).parent,
        Path(os.environ.get("SystemRoot", r"C:\Windows")),
        Path.cwd() / "artifacts",
        *extra,
    ]
    from zoro.platform import local_data

    if local := local_data():  # D127: LOCALAPPDATA on Windows (unchanged); XDG data on Linux.
        roots.append(Path(local) / DATA_FOLDER)
    if autonomy := os.environ.get("ZORO_AUTONOMY_DIR"):
        roots.append(Path(autonomy))
    if memory := os.environ.get("ZORO_MEMORY_DB"):
        roots.append(Path(memory).parent)
    scope = canonical(exchange)
    for root in roots:
        trusted = canonical(root)
        if scope == trusted or scope.startswith(trusted + "\\") or trusted.startswith(scope + "\\"):
            raise ToolError("isolation_scope_blocked", "Trusted runtime/exchange overlap refused")
