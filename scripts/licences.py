"""Write the package table of docs/LICENSES.md from uv.lock and the packages' own metadata.

    .venv/bin/python scripts/licences.py [--check]

Run it with every extra installed. A package that is only for Windows is not installed on Linux; its
licence is in OTHER, read from its page on PyPI."""

import argparse
import importlib.metadata as metadata
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/LICENSES.md"
START, END = "<!-- packages: scripts/licences.py -->", "<!-- end of packages -->"
OTHER = {  # Not installed here, or the metadata does not name the licence.
    "clr-loader": "MIT",
    "colorama": "BSD-3-Clause",
    "comtypes": "MIT",
    "espeakng-loader": "MIT; contains eSpeak NG, GPL-3.0-or-later",
    "hatchling": "MIT",
    "httpx2-jsfetch": "BSD-3-Clause",
    "jaraco-classes": "MIT",
    "kokoro-onnx": "MIT",
    "meson": "Apache-2.0",
    "meson-python": "MIT",
    "ninja": "Apache-2.0",
    "packaging": "Apache-2.0 OR BSD-2-Clause",
    "pathspec": "MPL-2.0",
    "phonemizer": "GPL-3.0-or-later",
    "pluggy": "MIT",
    "pygobject": "LGPL-2.1-or-later",
    "pyproject-metadata": "MIT",
    "pythonnet": "MIT",
    "pywin32-ctypes": "BSD-3-Clause",
    "setuptools": "MIT",
    "tenacity": "Apache-2.0",
    "tokenizers": "Apache-2.0",
    "trove-classifiers": "Apache-2.0",
    "typesafe-sdk": "MIT",
}
SAME = {
    "Apache 2.0": "Apache-2.0",
    "MIT License": "MIT",
    "3-Clause BSD License": "BSD-3-Clause",
    "BSD 3-Clause License": "BSD-3-Clause",
    "LicenseRef-NVIDIA-Proprietary": "NVIDIA's own licence (extra `nvidia` only)",
}


def packages() -> dict[str, str]:
    """Every package that an installation with all extras can have, on any system, and what builds
    them."""
    lock = {p["name"]: p for p in tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))["package"]}
    found: dict[str, str] = {}
    todo = ["zoro-agent"]
    while todo:
        name = todo.pop()
        package = lock[name]
        if name in found:
            continue
        found[name] = package["version"]
        extras = [d for group in package.get("optional-dependencies", {}).values() for d in group]
        extras += package.get("dev-dependencies", {}).get("build", [])
        wanted = package.get("dependencies", []) + (extras if name == "zoro-agent" else [])
        for dependency in wanted:
            todo.append(dependency["name"])
            for extra in dependency.get("extra", []):
                todo += [
                    d["name"] for d in lock[dependency["name"]]["optional-dependencies"][extra]
                ]
    del found["zoro-agent"]
    return dict(sorted(found.items()))


def licence(name: str) -> str:
    if name in OTHER:
        return OTHER[name]
    about = metadata.metadata(name)
    text = (about.get("License-Expression") or about.get("License") or "").strip().split("\n")[0]
    if not text or len(text) > 80:
        raise SystemExit(f"{name}: read its licence and add it to OTHER")
    return SAME.get(text, text)


def table() -> str:
    rows = [f"| {name} | {version} | {licence(name)} |" for name, version in packages().items()]
    return "\n".join(["| Package | Version | Licence |", "| --- | --- | --- |", *rows])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    page = PAGE.read_text("utf-8")
    pattern = re.compile(re.escape(START) + ".*" + re.escape(END), re.DOTALL)
    wanted = pattern.sub(lambda _: f"{START}\n{table()}\n{END}", page)
    if args.check:
        return 0 if wanted == page else 1
    PAGE.write_text(wanted, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
