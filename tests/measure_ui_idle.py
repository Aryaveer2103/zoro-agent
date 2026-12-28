"""Idle CPU of the shell page with the companion in view and the page focused (worst idle case).

    uv run --with psutil python tests/measure_ui_idle.py [ui_dir ...] [--seconds 30]

Chromium (Playwright) stands in for WebView2: the same engine, but here the page's focus can
be guaranteed, which a script cannot do for the real WebView2 window. Each UI directory gets
the stand-in bridge from tests/ui_harness.py and an idle view; the CPU of every Chromium
process is summed over the window.
"""

import argparse
import json
import time
from pathlib import Path

import psutil
from playwright.sync_api import sync_playwright
from ui_harness import STUB, UI, base_view


def chromium_cpu(me: psutil.Process) -> float:
    total = 0.0
    for child in me.children(recursive=True):
        try:
            if "chrome" in child.name().casefold() or "headless" in child.name().casefold():
                total += sum(child.cpu_times()[:2])
        except psutil.Error:
            continue
    return total


def measure(ui: Path, seconds: float, headless: bool) -> dict:
    me = psutil.Process()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        page = browser.new_page(viewport={"width": 960, "height": 680})
        page.add_init_script(STUB)
        page.goto((ui / "index.html").resolve().as_uri())
        page.wait_for_timeout(500)
        page.evaluate("v => window.__zoro.setView(v)", base_view())
        page.bring_to_front()
        page.click("body", position={"x": 900, "y": 300})
        time.sleep(3.0)
        focused = page.evaluate("() => document.hasFocus()")
        before, wall = chromium_cpu(me), time.perf_counter()
        time.sleep(seconds)
        used, wall = chromium_cpu(me) - before, time.perf_counter() - wall
        animations = page.evaluate("() => document.getAnimations().length")
        browser.close()
    return {
        "ui": str(ui),
        "seconds": round(wall, 1),
        "page_focused": focused,
        "chromium_cpu_percent": round(100 * used / wall, 2),
        "running_animations_at_end": animations,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ui", nargs="*", type=Path, default=[UI])
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    print(json.dumps([measure(ui, args.seconds, not args.headed) for ui in args.ui], indent=2))


if __name__ == "__main__":
    main()
