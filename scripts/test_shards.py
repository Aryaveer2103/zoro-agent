"""Run the test files in parallel shards: the same tests as one pytest run, in less time.

    python scripts/test_shards.py [-n WORKERS] [-m MARKER] [FILES...]

Each shard is its own pytest process with its own temporary folder. A slow file is split between
shards by test. Files that measure time run alone at the end, so load cannot change their result.
Durations from the last run (in the temporary folder, not the repository) balance the shards."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMES = Path(tempfile.gettempdir()) / "zoro-test-times.json"
# Real-clock limits or heavy process use: running them beside others would make them less reliable.
ALONE = {
    "test_memory_regex_cost.py",
    "test_pacing_accounting.py",
    "test_phase_t_timeouts.py",
}
# One latency comparison in an otherwise ordinary file.
ALONE_TESTS = ["tests/test_journal_retention.py::test_begin_latency_flat_at_10_and_1000_operations"]
STUCK_S = 150  # A test that takes longer shows where every thread is and ends its group.
GROUP_S = 480  # Also when it hangs before, between or after its tests.
SLOW_S = 6.0  # A file slower than this is split by test.
COUNT = re.compile(r"(\d+) (passed|failed|skipped|deselected|error|errors|xfailed)")


def run(files: list[str], marker: str | None, index: int) -> tuple[int, str, float]:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(
        prefix=f"zoro-shard{index}-", ignore_cleanup_errors=True
    ) as temp:
        command = [sys.executable, "-u", "-m", "pytest", "-q", "--tb=short"]
        command += ["-p", "no:cacheprovider"]
        command += ["--basetemp", str(Path(temp) / "t"), "--durations=0", "--durations-min=0.2"]
        command += ["-o", f"faulthandler_timeout={STUCK_S}"]
        command += ["-o", "faulthandler_exit_on_timeout=true"]
        command += (["-m", marker] if marker else []) + files
        if files != alone_tests(files):
            command += [f"--deselect={test}" for test in ALONE_TESTS]
        code, output = ended(command, Path(temp) / "output.txt")
    print(f"group {index} ended after {time.monotonic() - started:.0f} s, code {code}", flush=True)
    return code, output, time.monotonic() - started


def ended(command: list[str], told: Path) -> tuple[int, str]:
    """A file and no pipe: a program that a test left behind would keep a pipe open for ever."""
    with told.open("wb") as file:
        process = subprocess.Popen(
            command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT
        )
        try:
            code, note = process.wait(GROUP_S), ""
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                kill = ["taskkill", "/F", "/T", "/PID", str(process.pid)]
                subprocess.run(kill, capture_output=True, check=False)
            process.kill()
            process.wait()
            code, note = 1, f"\nThe group did not end within {GROUP_S} s"
    text = told.read_text(encoding="utf-8", errors="replace") + note
    # A test name of two million characters in the log once stopped GitHub's Windows machine.
    return code, "\n".join(line[:2000] for line in text.splitlines())


def alone_tests(files: list[str]) -> list[str]:
    return [f for f in files if Path(f.split("::")[0]).name in ALONE or f in ALONE_TESTS]


def split(name: str, marker: str | None, parts: int) -> list[list[str]]:
    command = [sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider"]
    command += (["-m", marker] if marker else []) + [name]
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    tests = [line for line in done.stdout.splitlines() if line.startswith("tests/")]
    if any(len(test) > 1000 for test in tests):  # A command line has no room for such a name.
        return [[name]]
    return [tests[i::parts] for i in range(parts) if tests[i::parts]] or [[name]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=8)
    parser.add_argument("-m", dest="marker")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args()
    files = args.files or sorted(str(p.relative_to(ROOT)) for p in ROOT.glob("tests/test_*.py"))
    times: dict[str, float] = json.loads(TIMES.read_text()) if TIMES.exists() else {}
    shards: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(args.n)]
    alone = [f for f in files if Path(f).name in ALONE]
    key = args.marker or ""
    jobs_to_place: list[tuple[float, list[str]]] = []
    for name in (f for f in files if f not in alone):
        seconds = times.get(key + name, 1.0)
        parts = min(args.n, int(seconds // SLOW_S) + 1)
        groups = split(name, args.marker, parts) if parts > 1 else [[name]]
        jobs_to_place += [(seconds / len(groups), group) for group in groups]
    for seconds, group in sorted(jobs_to_place, key=lambda j: -j[0]):
        shards.sort(key=lambda s: s[0])
        shards[0] = (shards[0][0] + seconds, [*shards[0][1], *group])
    started = time.monotonic()
    with ThreadPoolExecutor(args.n) as pool:
        jobs = [
            pool.submit(run, names, args.marker, i) for i, (_, names) in enumerate(shards) if names
        ]
        results = [job.result() for job in jobs]
    alone += [t for t in ALONE_TESTS if t.split("::")[0] in files]
    if alone:
        results.append(run(alone, args.marker, args.n))
    totals: dict[str, int] = {}
    failed = False
    for code, output, seconds in results:
        tail = output.strip().splitlines()[-1] if output.strip() else ""
        for number, kind in COUNT.findall(tail):
            totals[kind] = totals.get(kind, 0) + int(number)
        for line in output.splitlines():
            match = re.match(r"\s*([\d.]+)s \w+\s+(tests/\S+?\.py)", line)
            if match:
                slot = key + match[2] + "#new"
                times[slot] = times.get(slot, 0) + float(match[1])
        if code not in (0, 5):  # 5: nothing collected for this marker.
            failed = True
            # Without that part it broke off: the last lines tell where.
            last = "\n".join(output.splitlines()[-200:])
            print(output[output.find("=== FAILURES") :] if "=== FAILURES" in output else last)
        print(f"shard: {tail.strip(' =')} [{seconds:.0f}s]")
    for slot in [k for k in times if k.endswith("#new")]:
        times[slot.removesuffix("#new")] = 0.3 + times.pop(slot)
    TIMES.write_text(json.dumps(times))
    print("TOTAL", totals, f"{time.monotonic() - started:.0f}s", "FAILED" if failed else "OK")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
