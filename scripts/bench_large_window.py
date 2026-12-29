"""How long Zoro needs to read and use a large app window (docs/BENCHMARKS.md, Linux).

    python scripts/bench_large_window.py --runs 20 [--small]

It starts a private desktop of its own (headless Sway with its own accessibility bus) and a
throwaway window with about 1,500 controls, 400 of them in view, or with --small one with 35.
Your real desktop is not touched.
`observe` is one reading of the window, as the model gets it. The other rows are one approved
action each, with all checks before it, until its effect in the window was read back: each press
and click makes the app count, and a run without the new number in the result fails."""

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parents[1]
SOURCE = os.environ.get("ZORO_BENCH_SOURCE") or str(ROOT / "src")

APP = """
import gi, sys
ROWS = int(sys.argv[1])
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Large"); window.connect("destroy", Gtk.main_quit)
outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); window.add(outer)
bar = Gtk.Box(); outer.pack_start(bar, False, False, 0)
field = Gtk.Entry(); field.get_accessible().set_name("Field")
bar.pack_start(field, False, False, 0)
press = Gtk.Button(label="Press"); bar.pack_start(press, False, False, 0)
count = Gtk.Label(label="Count 0"); seen = [0]
def more(*_):
    seen[0] += 1; count.set_text(f"Count {seen[0]}")
press.connect("clicked", more)
drawn = Gtk.EventBox(); drawn.add(Gtk.Label(label="Drawn"))
drawn.get_accessible().set_name("Drawn")
drawn.connect("button-press-event", more)
bar.pack_start(drawn, False, False, 0); bar.pack_start(count, False, False, 0)
scroll = Gtk.ScrolledWindow(); outer.pack_start(scroll, True, True, 0)
grid = Gtk.Grid(); scroll.add(grid)
for row in range(ROWS):
    for column in range(15):
        label = f"r{row} c{column}"
        kind = (Gtk.Button, Gtk.CheckButton, Gtk.Label)[column % 3]
        grid.attach(kind(label=label), column, row, 1, 1)
window.show_all(); Gtk.main()
"""


def inside(folder, runs, small):
    assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1", "Only in the private desktop"
    script = Path(folder, "large.py")
    script.write_text(APP)
    # Not a child of this program: Zoro never controls its own windows.
    rows = "2" if small else "100"
    subprocess.run(["setsid", "--fork", sys.executable, str(script), rows], check=True)
    time.sleep(2.5)
    asyncio.run(measure(Path(os.path.realpath(sys.executable)).name, runs))


async def measure(process, runs):
    from zoro.desktop.apps import AllowList
    from zoro.desktop.service import DesktopController

    allow = AllowList.parse({"apps": [{"name": "Large", "process": process}]})
    rows = {}
    async with DesktopController(allow) as desk:

        async def timed(name, work):
            began = time.perf_counter()
            answer = await work
            rows.setdefault(name, []).append((time.perf_counter() - began) * 1000)
            return answer

        def counted(answer):
            seen = answer.now.changed if answer.now is not None else []
            assert any(e.name.startswith("Count ") for e in seen), "The result shows no effect"

        async def named(name):
            return next(e.id for e in (await desk.observe()).elements if e.name == name)

        for _ in range(runs):
            shot = await timed("observe", desk.observe())
            press = desk.act(desk.binding(await named("Press")), "invoke")
            counted(await timed("press a button", press))
            fill = desk.act(desk.binding(await named("Field")), "set_text", "Ada")
            await timed("fill a field", fill)
            keys = desk.act(desk.binding(await named("Field")), "send_keys", "hello{END}")
            await timed("type 5 letters and a key", keys)
            click = desk.act(desk.binding(await named("Drawn")), "invoke")
            counted(await timed("click", click))
    print(json.dumps({name: round(statistics.median(v)) for name, v in rows.items()}))
    print(json.dumps({"slowest": {name: round(max(v)) for name, v in rows.items()}}))
    print(json.dumps({"elements": len(shot.elements), "nodes": shot.nodes_seen}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--small", action="store_true", help="a window with 35 controls")
    parser.add_argument("--inside", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return inside(args.inside, args.runs, args.small)
    sys.path.insert(0, str(ROOT / "tests"))
    import private_desktop

    if private_desktop.MISSING:
        raise SystemExit(f"This needs {', '.join(private_desktop.MISSING)}")
    with tempfile.TemporaryDirectory(prefix="zoro-bench-") as folder:
        command = [sys.executable, __file__, "--inside", folder, "--runs", str(args.runs)]
        command += ["--small"] * args.small
        paths = {"PYTHONPATH": os.pathsep.join([SOURCE, str(ROOT / "tests")])}
        done = private_desktop.run(Path(folder), command, timeout=300, extra=paths)
    rows = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if not rows:
        raise SystemExit(f"exit {done.returncode}\n{done.stderr[-3000:]}")
    print("\n".join(rows))
    return None


if __name__ == "__main__":
    main()
