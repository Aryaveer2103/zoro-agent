"""How long Zoro needs to read and use a large app window (docs/BENCHMARKS.md, Linux).

    python scripts/bench_large_window.py --runs 10

It starts a private desktop of its own (headless Sway with its own accessibility bus) and a
throwaway window with about 1,500 controls, 400 of them in view. Your real desktop is not touched.
`observe` is one reading of the window, as the model gets it. The other rows are one approved
action each, with all checks that come before it."""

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
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Large"); window.connect("destroy", Gtk.main_quit)
outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); window.add(outer)
bar = Gtk.Box(); outer.pack_start(bar, False, False, 0)
field = Gtk.Entry(); field.get_accessible().set_name("Field")
bar.pack_start(field, False, False, 0)
bar.pack_start(Gtk.Button(label="Press"), False, False, 0)
drawn = Gtk.EventBox(); drawn.add(Gtk.Label(label="Drawn"))
drawn.get_accessible().set_name("Drawn")
bar.pack_start(drawn, False, False, 0)
scroll = Gtk.ScrolledWindow(); outer.pack_start(scroll, True, True, 0)
grid = Gtk.Grid(); scroll.add(grid)
for row in range(100):
    for column in range(15):
        label = f"r{row} c{column}"
        kind = (Gtk.Button, Gtk.CheckButton, Gtk.Label)[column % 3]
        grid.attach(kind(label=label), column, row, 1, 1)
window.show_all(); Gtk.main()
"""


def inside(folder, runs):
    assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1", "Only in the private desktop"
    script = Path(folder, "large.py")
    script.write_text(APP)
    # Not a child of this program: Zoro never controls its own windows.
    subprocess.run(["setsid", "--fork", sys.executable, str(script)], check=True)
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

        async def named(name):
            return next(e.id for e in (await desk.observe()).elements if e.name == name)

        for _ in range(runs):
            shot = await timed("observe", desk.observe())
            press = desk.act(desk.binding(await named("Press")), "invoke")
            await timed("press a button", press)
            fill = desk.act(desk.binding(await named("Field")), "set_text", "Ada")
            await timed("fill a field", fill)
            keys = desk.act(desk.binding(await named("Field")), "send_keys", "hello{END}")
            await timed("type 5 letters and a key", keys)
            await timed("click", desk.act(desk.binding(await named("Drawn")), "invoke"))
    print(json.dumps({name: round(statistics.median(v), 1) for name, v in rows.items()}))
    print(json.dumps({"elements": len(shot.elements), "nodes": shot.nodes_seen}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--inside", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return inside(args.inside, args.runs)
    sys.path.insert(0, str(ROOT / "tests"))
    import private_desktop

    if private_desktop.MISSING:
        raise SystemExit(f"This needs {', '.join(private_desktop.MISSING)}")
    with tempfile.TemporaryDirectory(prefix="zoro-bench-") as folder:
        command = [sys.executable, __file__, "--inside", folder, "--runs", str(args.runs)]
        paths = {"PYTHONPATH": os.pathsep.join([SOURCE, str(ROOT / "tests")])}
        done = private_desktop.run(Path(folder), command, timeout=300, extra=paths)
    rows = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if not rows:
        raise SystemExit(f"exit {done.returncode}\n{done.stderr[-3000:]}")
    print("\n".join(rows))
    return None


if __name__ == "__main__":
    main()
