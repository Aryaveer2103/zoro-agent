"""Phase 7.2 / G7: the same matrix with a REAL process kill (os._exit) at every boundary.

A child process makes two files and is killed at one named boundary. This process then restarts
from the files on disk alone, as a new run of Zoro would."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from autonomy_fakes import DiskWorld
from crash_matrix import Outcome, restart, violations
from test_resume_crash_matrix import BOUNDARIES

PROBE = Path(__file__).with_name("p7_crash_probe.py")


@pytest.mark.parametrize("boundary", BOUNDARIES)
async def test_a_killed_process_is_recovered_from_disk_alone(tmp_path, boundary):
    directory, world_dir = tmp_path / "actions", tmp_path / "world"
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(PROBE), str(directory), str(world_dir), boundary, "1"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=PROBE.parent,
        env={**os.environ, "PYTHONPATH": str(PROBE.parent)},
        check=False,
    )
    assert done.returncode in (0, 137), done.stderr[-2000:]
    world = DiskWorld(world_dir, clobber=True)  # no tool-side guard: only the journal protects
    outcome = Outcome(boundary, False)
    await restart(directory, world, outcome, "truthful")
    assert violations(world, outcome) == [], (boundary, done.returncode)
