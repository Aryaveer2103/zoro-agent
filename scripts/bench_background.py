"""What the background service costs while nothing happens (docs/BENCHMARKS.md, Linux).

    python scripts/bench_background.py --minutes 60

It starts the real service with a throwaway folder: one timer, one watched folder and one routine
that are all far away. Then it reads the kernel's own counters. A model can only be asked by a
program that the service starts, so 0 started programs means 0 model calls. At the end it kills
the service without warning and starts it again: a timer that ended meanwhile must be told once."""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from zoro.background import state


def _stat(pid: int) -> list[str]:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()


def _memory(pid: int) -> float:
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith("Pss:"):
            return int(line.split()[1]) / 1024
    raise RuntimeError("The kernel did not say the memory")


def _start(where: Path, told: Path) -> "subprocess.Popen[bytes]":
    """The service, with a `say` that writes to a file instead of showing a notification."""
    code = (
        "import sys; from pathlib import Path; from zoro.background import waiting as w;"
        "log = Path(sys.argv[2]);"
        "note = lambda what: log.open('a').write(what + '\\n');"
        "s = w.Service(Path(sys.argv[1]), tell=note, start_job=lambda: note('job'),"
        " busy=lambda: False);"
        "w.run(s)"
    )
    return subprocess.Popen([sys.executable, "-c", code, str(where), str(told)])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=float, default=60)
    seconds = parser.parse_args().minutes * 60
    ticks = os.sysconf("SC_CLK_TCK")
    with tempfile.TemporaryDirectory(prefix="zoro-bench-") as name:
        where, told, inbox = Path(name, "background"), Path(name, "told"), Path(name, "inbox")
        inbox.mkdir()
        later = time.time() + seconds + 86400
        state.add(where, "timer", at=later)
        state.plan(where, later, (str(inbox),))
        service = _start(where, told)
        try:
            time.sleep(3)
            first, began = _stat(service.pid), time.monotonic()
            most = _memory(service.pid)
            while (left := seconds - (time.monotonic() - began)) > 0:
                time.sleep(min(60, left))
                most = max(most, _memory(service.pid))
            last, took = _stat(service.pid), time.monotonic() - began
            used = sum(int(last[n]) - int(first[n]) for n in (11, 12)) / ticks
            children = sum(int(last[n]) for n in (13, 14))
            idle = told.read_text().split() if told.exists() else []
            # A crash: the timer ends while nothing runs.
            state.add(where, "timer", at=time.time() + 1)
            service.send_signal(signal.SIGKILL)
            service.wait()
            time.sleep(2)
            service = _start(where, told)
            time.sleep(3)
            after = told.read_text().split() if told.exists() else []
        finally:
            service.terminate()
            service.wait()
    result = {
        "minutes": round(took / 60, 1),
        "memory_mb_pss_highest": round(most, 1),
        "cpu_percent_of_one_core": round(used / took * 100, 4),
        "programs_started": children + len(idle),
        "model_calls": idle.count("job"),
        "told_after_a_crash": after,
    }
    print(json.dumps(result, indent=2))
    good = most < 60 and used / took < 0.001 and not idle and not children and after == ["timer"]
    print("TARGETS MET" if good else "TARGETS MISSED")
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
