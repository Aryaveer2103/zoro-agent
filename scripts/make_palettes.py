"""Writes src/zoro/shell/ui/palettes.css from the schemes in zoro.shell.palette.

Run: python scripts/make_palettes.py [--check]
"""

import sys
from pathlib import Path

from zoro.shell.palette import SCHEMES, scheme

OUT = Path(__file__).parents[1] / "src/zoro/shell/ui/palettes.css"


def css() -> str:
    parts = ["/* Made by scripts/make_palettes.py. Change the schemes in zoro/shell/palette.py. */"]
    for name in SCHEMES:
        for dark in (True, False):
            tone = "" if dark else '[data-scheme="light"]'
            sample = f'{":root" + tone + " " if tone else ""}[data-sample="{name}"]'
            chosen = f':root[data-palette="{name}"]{tone}, {sample}'
            body = " ".join(f"--{k}: {v};" for k, v in scheme(name, dark).items())
            parts.append(f"{chosen} {{ {body} }}")
    return "\n".join(parts) + "\n"


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(0 if OUT.read_text(encoding="utf-8") == css() else "run make_palettes.py")
    OUT.write_text(css(), encoding="utf-8")
    print(f"{len(SCHEMES)} schemes, {OUT.stat().st_size} bytes")
