"""Ends a Bubblewrap sandbox at any moment, also while it is still being set up."""

import asyncio
import contextlib
import os
import signal
import sys
from pathlib import Path


def end_box(process: asyncio.subprocess.Process) -> None:
    """`--die-with-parent` holds only once the sandbox's first process has asked for it. When its
    launcher dies earlier, that process waits for ever. So it is ended here as well (D201)."""
    if process.returncode is not None:
        return
    if sys.platform != "linux":  # Bubblewrap is only there.
        process.kill()
        return
    pid = process.pid
    with contextlib.suppress(OSError, ValueError):
        inside = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        for child in inside:
            with contextlib.suppress(OSError):
                os.kill(int(child), signal.SIGKILL)
    with contextlib.suppress(OSError):
        if os.getpgid(pid) == pid:  # Never the group of Zoro itself.
            os.killpg(pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        process.kill()
