"""D127 L1b: which workspace tests run where.

`REAL_WORKSPACE` marks tests of the shared workspace contract on a real filesystem: they run on
Windows (NTFS backend) and on Linux (POSIX backend). `WINDOWS_ONLY(twin)` marks a test of a
Win32 mechanism (junctions, share modes, ACLs, 8.3 names, Win32 handle internals); each names
its Linux twin, which runs on Linux instead (never a bare skip)."""

import os
import sys

import pytest

LINUX = sys.platform.startswith("linux")

REAL_WORKSPACE = pytest.mark.skipif(
    os.name != "nt" and not LINUX, reason="real workspace backend (Windows NTFS or Linux POSIX)"
)


def WINDOWS_ONLY(twin: str) -> pytest.MarkDecorator:  # noqa: N802 - reads as a marker
    return pytest.mark.skipif(os.name != "nt", reason=f"Win32 mechanism; Linux twin: {twin}")
