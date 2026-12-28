"""Generate the uv tool channel's default-runtime version pins and existing overrides.

Only uv 0.12.3 is used: deterministic universal lock export, offline, locked.
No lock/package updates, `jev` extra, development groups or local directives.
"""

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UV_VERSION = "0.12.3"
EXPORT = [
    "uv",
    "export",
    "--locked",
    "--offline",
    "--no-dev",
    "--extra",
    "window",
    "--extra",
    "nvidia",  # Pinned for those who ask for it; a constraint installs nothing.
    "--no-default-groups",
    "--no-emit-local",
    "--no-hashes",
    "--no-header",
    "--no-annotate",
]
HEADER = "# Generated from uv.lock by scripts/export_uv_constraints.py (uv 0.12.3).\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Refuse drift; write nothing")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "constraints")
    args = parser.parse_args()
    env = {k: v for k, v in os.environ.items() if not k.startswith("UV_")}
    version = subprocess.run(
        ["uv", "--version"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=10,
    ).stdout.split()[1]
    if version != UV_VERSION:
        print(f"Expected uv {UV_VERSION}; found {version}", file=sys.stderr)
        return 1
    exported = subprocess.run(
        EXPORT,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if exported.returncode:
        print(exported.stderr, file=sys.stderr)
        return exported.returncode
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    overrides = lock.get("manifest", {}).get("overrides", [])
    # Refuse unhandled lock sources rather than silently exporting a local requirement.
    lines = exported.stdout.splitlines()
    if any("==" not in line or line.startswith("-") or " @ " in line for line in lines):
        print("Export contains a non-version constraint", file=sys.stderr)
        return 1
    override_lines = []
    for item in overrides:
        if set(item) - {"name", "specifier", "marker"}:
            print("Unsupported lock override; needs a distribution decision", file=sys.stderr)
            return 1
        line = item["name"] + item.get("specifier", "")
        if item.get("marker"):
            line += " ; " + item["marker"]
        override_lines.append(line)
    outputs = {
        "uv-tool.txt": HEADER + "\n".join(lines) + "\n",
        "uv-tool-overrides.txt": HEADER + "\n".join(sorted(override_lines)) + "\n",
    }
    for name, content in outputs.items():
        path = args.output_dir / name
        data = content.encode("utf-8")
        if args.check:
            if not path.is_file() or path.read_bytes() != data:
                print(f"Constraints drift: {path}", file=sys.stderr)
                return 1
        else:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    print("Constraints match uv.lock" if args.check else "Generated uv tool constraints")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
