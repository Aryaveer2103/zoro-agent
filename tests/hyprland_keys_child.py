"""Runs inside a private Hyprland (test_hyprland_keys.py): sets the keys, presses them, reloads."""

import json
import subprocess
import time

from zoro.desktop.compositor import detect
from zoro.shell import hyprland_keys
from zoro.shell.unix_instance import UnixSingleInstance

SYMBOLS = "eval hl.config({ input = { resolve_binds_by_sym = true } })"  # wtype has its own layout.


def press(modifier: str, key: str) -> None:
    held = ["-M", modifier, "-M", "alt", "-s", "60", "-k", key, "-s", "60"]
    subprocess.run(["wtype", *held, "-m", "alt", "-m", modifier], check=True)
    time.sleep(0.6)


def main() -> None:
    heard: list[str] = []
    instance = UnixSingleInstance()
    assert instance.acquire()
    instance.serve({w: lambda w=w: heard.append(w) for w in ("voice", "toggle")})  # type: ignore[misc]
    here = detect()
    here._ask(SYMBOLS)
    here.bind(["CTRL", "ALT"], "V", "true", "Mine")
    keys, labels = hyprland_keys.start({"voice": "ctrl+alt+v", "toggle": "ctrl+alt+z"})
    assert keys is not None
    labels = dict(labels)
    press("ctrl", "v")
    press("logo", "v")
    press("ctrl", "z")
    first, heard[:] = list(heard), []
    here._ask("reload")
    time.sleep(0.7)
    here._ask(SYMBOLS)
    here.bind(["SUPER", "SHIFT"], "V", "true", "Mine")
    press("ctrl", "v")
    keys.close()
    left = [b["description"] for b in here.binds()]
    instance.release()
    told = {"labels": labels, "pressed": first, "after_reload": heard, "left": left}
    print(json.dumps(told))


if __name__ == "__main__":
    main()
