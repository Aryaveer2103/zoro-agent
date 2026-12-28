"""Lock export and isolated offline tool resolution, no global installation changes."""

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest
from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/export_uv_constraints.py"
CONSTRAINTS = ROOT / "constraints/uv-tool.txt"
OVERRIDES = ROOT / "constraints/uv-tool-overrides.txt"
WINDOW = {"pygobject", "pycairo"}  # The Linux window, compiled against the system's GTK.


def generate(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",  # F-9-uvdecode: the script relays uv's UTF-8 messages.
        errors="replace",
        cwd=ROOT,
        timeout=60,
    )


def test_export_is_reproducible_and_matches_committed_bytes(tmp_path):
    for name in ("one", "two"):
        done = generate("--output-dir", tmp_path / name)
        assert done.returncode == 0, done.stderr
    for original in (CONSTRAINTS, OVERRIDES):
        assert (tmp_path / "one" / original.name).read_bytes() == original.read_bytes()
        assert (tmp_path / "two" / original.name).read_bytes() == original.read_bytes()
    assert generate("--check").returncode == 0


def test_drift_refuses_without_repairing_file(tmp_path):
    assert generate("--output-dir", tmp_path).returncode == 0
    output = tmp_path / CONSTRAINTS.name
    output.write_text("pydantic==0.0.0\n", encoding="utf-8")
    done = generate("--output-dir", tmp_path, "--check")
    assert done.returncode == 1
    assert "drift" in done.stderr.lower()
    assert output.read_text() == "pydantic==0.0.0\n"


def test_stale_lock_refuses_generation_without_mutating_lock(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy2(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    shutil.copy2(ROOT / "uv.lock", tmp_path / "uv.lock")
    project = (ROOT / "pyproject.toml").read_text().replace('"httpx>=0.28,<1"', '"httpx==0.0.0"')
    (tmp_path / "pyproject.toml").write_text(project, encoding="utf-8")
    before = (tmp_path / "uv.lock").read_bytes()
    done = subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / SCRIPT.name)],
        capture_output=True,
        text=True,
        encoding="utf-8",  # F-9-uvdecode: the script relays uv's UTF-8 error.
        errors="replace",
        timeout=60,
    )
    assert done.returncode != 0
    assert not (tmp_path / "constraints").exists()
    assert (tmp_path / "uv.lock").read_bytes() == before


def requirements(path):
    lines = [line for line in path.read_text().splitlines() if line and not line.startswith("#")]
    return [Requirement(line) for line in lines]


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
@pytest.mark.parametrize("python", ["3.12", "3.13", "3.14", "3.15"])
def test_lock_versions_and_environment_markers(platform, python):
    pins = requirements(CONSTRAINTS)
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    versions = {(p["name"], p["version"]) for p in lock["package"]}
    env = dict(
        default_environment(),
        sys_platform=platform,
        python_version=python,
        python_full_version=python + ".0",
        platform_machine="AMD64",
    )
    selected = {}
    for pin in pins:
        assert pin.url is None and not pin.extras
        spec = list(pin.specifier)
        assert len(spec) == 1 and spec[0].operator == "=="
        assert (pin.name, spec[0].version) in versions
        if pin.marker is None or pin.marker.evaluate(env):
            assert pin.name not in selected
            selected[pin.name] = spec[0].version
    assert "pydantic" in selected and "playwright" in selected
    # D127: the window and voice packages are installed on Windows and (L2/L3) Linux.
    desktop = platform in {"win32", "linux"}
    assert ("pywebview" in selected) == desktop
    assert ("kokoro-onnx" in selected) == (desktop and python < "3.14")
    assert (
        not {"pytest", "ruff", "mypy", "typesafe-sdk", "zoro-agent", "tflite-runtime"}
        & selected.keys()
    )
    assert "python_full_version" in CONSTRAINTS.read_text()


def test_the_tool_channel_carries_exactly_the_locks_overrides():
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    listed = lock.get("manifest", {}).get("overrides", [])
    assert len(requirements(OVERRIDES)) == len(listed) == 0  # D160 removed the only one.


def test_graphics_card_packages_are_pinned_but_only_for_those_who_ask():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert not any(d.startswith("nvidia") for d in project["dependencies"])
    assert len(project["optional-dependencies"]["nvidia"]) == 2
    assert "nvidia-cublas-cu12" in {pin.name for pin in requirements(CONSTRAINTS)}


def test_tool_install_cli_and_documented_commands():
    done = subprocess.run(["uv", "tool", "install", "--help"], capture_output=True, text=True)
    assert done.returncode == 0
    assert "--constraints" in done.stdout and "--overrides" in done.stdout
    for path in (ROOT / "docs/DEVELOPER.md",):
        text = path.read_text(encoding="utf-8")
        assert "uv tool install" in text
        assert "--constraints constraints/uv-tool.txt" in text
        assert "--overrides constraints/uv-tool-overrides.txt" in text


@pytest.mark.installer
def test_isolated_offline_tool_install_matches_applicable_locked_versions(tmp_path):
    # Explicit Python, tools/bin/home/config paths: never touch the owner's tool installs.
    env = {k: v for k, v in os.environ.items() if not k.startswith("UV_")}
    env.update(UV_TOOL_DIR=str(tmp_path / "tools"), UV_TOOL_BIN_DIR=str(tmp_path / "bin"))
    done = subprocess.run(
        [
            "uv",
            "tool",
            "install",
            "--offline",
            "--no-config",
            "--no-python-downloads",
            "--python",
            sys.executable,
            "--constraints",
            str(CONSTRAINTS),
            "--overrides",
            str(OVERRIDES),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=240,
    )
    if (
        done.returncode
        and "needs to be downloaded" in done.stderr
        and "network was disabled" in done.stderr
    ):
        pytest.skip("Real runtime wheels/metadata absent from uv cache; no network in Part A")
    assert done.returncode == 0, done.stderr[-6000:]
    python = (
        tmp_path / "tools/zoro-agent" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    done = subprocess.run(
        [
            str(python),
            "-c",
            "import json,importlib.metadata as m; "
            "print(json.dumps({d.metadata['Name'].lower().replace('_','-').replace('.','-'):"
            "d.version "
            "for d in m.distributions()}))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    installed = json.loads(done.stdout)
    env_markers = default_environment()
    for pin in requirements(CONSTRAINTS):
        if pin.name.startswith("nvidia") or pin.name in WINDOW:
            continue
        if pin.marker is None or pin.marker.evaluate(env_markers):
            assert installed[pin.name] == next(iter(pin.specifier)).version
    assert "tflite-runtime" not in installed and "pytest" not in installed
    helped = subprocess.run(
        [str(tmp_path / "bin" / ("zoro.exe" if os.name == "nt" else "zoro")), "--help"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert helped.returncode == 0 and "create, edit, organise and undo" in " ".join(
        helped.stdout.split()
    )


def test_offline_tool_resolution_with_metadata_fixtures_and_existing_override(tmp_path):
    """Real uv resolver/install, metadata-only fixture wheels; not real runtime acceptance.

    Dependency metadata comes from the installed locked distributions. Wheel payloads are
    intentionally empty except the probe command. This needs no registry cache or network.
    """
    wheels = tmp_path / "wheels"
    wheels.mkdir()

    def wheel(name, version, metadata, probe=False):
        name = name.replace("-", "_")
        info = f"{name}-{version}.dist-info"
        with zipfile.ZipFile(wheels / f"{name}-{version}-py3-none-any.whl", "w") as archive:
            archive.writestr(info + "/METADATA", metadata)
            archive.writestr(
                info + "/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
            )
            archive.writestr(info + "/RECORD", "")
            if probe:
                archive.writestr(
                    "probe.py", "def main():\n    print('constraints fixture installed')\n"
                )
                archive.writestr(
                    info + "/entry_points.txt", "[console_scripts]\nzoro-probe = probe:main\n"
                )

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    metadata = (
        "Metadata-Version: 2.3\nName: zoro-constraints-probe\n"
        "Version: 1.0\nRequires-Python: >=3.12\n"
    )
    metadata += "".join(
        "Requires-Dist: " + dep + "\n" for dep in project["project"]["dependencies"]
    )
    wheel("zoro-constraints-probe", "1.0", metadata, True)
    for pin in requirements(CONSTRAINTS):
        if pin.marker is None or pin.marker.evaluate():
            try:
                dist = importlib.metadata.distribution(pin.name)
            except importlib.metadata.PackageNotFoundError:
                assert pin.name.startswith("nvidia-"), pin.name  # An extra; often not installed.
                continue
            assert dist.version == next(iter(pin.specifier)).version
            wheel(pin.name, dist.version, dist.read_text("METADATA"))
    env = dict(
        os.environ, UV_TOOL_DIR=str(tmp_path / "tools"), UV_TOOL_BIN_DIR=str(tmp_path / "bin")
    )
    command = [
        "uv",
        "tool",
        "install",
        "--offline",
        "--no-config",
        "--no-python-downloads",
        "--python",
        sys.executable,
        "--no-index",
        "--find-links",
        str(wheels),
        "--constraints",
        str(CONSTRAINTS),
    ]
    # A constraint alone cannot remove a requirement; an override file can.
    override = tmp_path / "override.txt"
    override.write_text("tflite-runtime ; python_full_version < '3.12'\n")
    refused = subprocess.run(
        [*command, "--with", "tflite-runtime", "zoro-constraints-probe"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert refused.returncode != 0 and "tflite-runtime" in refused.stderr
    assert not (tmp_path / "bin").exists()
    installed = subprocess.run(
        [
            *command,
            "--with",
            "tflite-runtime",
            "--overrides",
            str(override),
            "zoro-constraints-probe",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert installed.returncode == 0, installed.stderr
    python = (
        tmp_path
        / "tools/zoro-constraints-probe"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    inventory = subprocess.run(
        [
            str(python),
            "-c",
            "import importlib.metadata as m,json; "
            "print(json.dumps({d.metadata['Name'].lower().replace('_','-').replace('.','-'):"
            "d.version "
            "for d in m.distributions()}))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    versions = json.loads(inventory.stdout)
    for pin in requirements(CONSTRAINTS):
        if pin.name.startswith("nvidia") or pin.name in WINDOW:
            assert pin.name not in versions  # An extra: a plain install needs no compiler.
            continue
        if pin.marker is None or pin.marker.evaluate():
            assert versions[pin.name] == next(iter(pin.specifier)).version
    assert not {"tflite-runtime", "pytest", "ruff", "mypy", "typesafe-sdk"} & versions.keys()
    exe = tmp_path / "bin" / ("zoro-probe.exe" if os.name == "nt" else "zoro-probe")
    ran = subprocess.run([str(exe)], capture_output=True, text=True, env=env)
    assert ran.returncode == 0 and ran.stdout.strip() == "constraints fixture installed"
    removed = subprocess.run(
        ["uv", "tool", "uninstall", "zoro-constraints-probe"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert removed.returncode == 0 and not exe.exists()


def test_contradictory_pin_refuses_install_without_creating_executables(tmp_path):
    assert CONSTRAINTS.is_file()
    constraint = tmp_path / "bad.txt"
    constraint.write_text("pydantic==0.0.0\n", encoding="utf-8")
    env = dict(
        os.environ, UV_TOOL_DIR=str(tmp_path / "tools"), UV_TOOL_BIN_DIR=str(tmp_path / "bin")
    )
    done = subprocess.run(
        [
            "uv",
            "tool",
            "install",
            "--offline",
            "--no-config",
            "--no-python-downloads",
            "--python",
            sys.executable,
            "--constraints",
            str(constraint),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert done.returncode != 0
    assert not (tmp_path / "bin").exists()
