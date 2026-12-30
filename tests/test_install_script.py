"""install.sh and `zoro update` / `zoro uninstall`, in throwaway folders and without a network."""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from zoro import installed, product

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "install.sh"
TEXT = SCRIPT.read_text(encoding="utf-8")
linux = pytest.mark.skipif(
    not sys.platform.startswith("linux") or os.getuid() == 0, reason="a Linux user's installer"
)


def run(home, *args, **extra):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **extra}
    return subprocess.run(
        ["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60
    )


def fake_install(home):
    """What a finished installation looks like, with the person's own files around it."""
    root = home / ".local/share/zoro-agent"
    version = root / "versions/1"
    for folder in (version / "venv/bin", root / "uv", root / "browsers", root / "python"):
        folder.mkdir(parents=True)
    (root / "current").symlink_to(version)
    (root / "install.sh").write_text("x")
    bin_folder = home / ".local/bin"
    bin_folder.mkdir()
    (bin_folder / "zoro").write_text("#!/bin/sh\n# Made by the zoro-agent installer\n")
    (bin_folder / "zoro-shell").write_text("#!/bin/sh\necho mine\n")  # Not from the installer.
    data = home / ".local/share/Zoro"
    data.mkdir()
    (data / "settings.json").write_text("{}")
    return root, bin_folder, data


@linux
def test_uninstall_removes_only_what_the_installer_made(tmp_path):
    root, bin_folder, data = fake_install(tmp_path)
    done = run(tmp_path, "--uninstall")
    assert done.returncode == 0, done.stderr
    assert not root.exists() and not (bin_folder / "zoro").exists()
    assert (bin_folder / "zoro-shell").read_text().endswith("mine\n")
    assert (data / "settings.json").exists() and "Your data is still in" in done.stdout


@linux
def test_uninstall_keeps_files_it_did_not_make(tmp_path):
    root, _, _ = fake_install(tmp_path)
    (root / "my-notes.txt").write_text("keep")
    done = run(tmp_path, "--uninstall")
    assert done.returncode == 0 and "Other files were left" in done.stdout
    assert [p.name for p in root.iterdir()] == ["my-notes.txt"]


@linux
def test_uninstall_refuses_a_folder_that_is_not_an_installation(tmp_path):
    (tmp_path / "precious").mkdir()
    (tmp_path / "precious/versions").mkdir()
    done = run(tmp_path, "--uninstall", ZORO_INSTALL_DIR=str(tmp_path / "precious"))
    assert done.returncode == 1 and (tmp_path / "precious/versions").exists()


@linux
def test_an_incomplete_source_leaves_nothing_changed(tmp_path):
    (tmp_path / "source").mkdir()
    fake_uv = tmp_path / ".local/share/zoro-agent/uv/uv"
    fake_uv.parent.mkdir(parents=True)
    fake_uv.write_text("#!/bin/sh\necho uv 0.12.3\n")
    fake_uv.chmod(0o755)
    done = run(tmp_path, "--from", str(tmp_path / "source"))
    assert done.returncode == 1 and "has no pyproject.toml" in done.stderr
    assert not (fake_uv.parents[1] / "current").exists()
    assert not (tmp_path / ".local/bin/zoro").exists()


def test_every_removal_stops_on_an_empty_name_and_nothing_asks_for_root():
    removals = re.findall(r"^\s*(?:if .*then )?rm .*$", TEXT, re.M)
    assert len(removals) >= 6
    for line in removals:
        for name in re.findall(r"\$\{?(\w+)[^\"/ ]*", line.split("rm ", 1)[1].split(";")[0]):
            assert f"${{{name}:?}}" in line, line
    assert not re.search(r"^\s*sudo ", TEXT, re.M)  # It only prints the command.


def test_downloads_are_pinned_or_checked_and_names_match_the_product():
    assert re.search(r'^UV_SHA256="[0-9a-f]{64}"$', TEXT, re.M)
    assert "--proto '=https'" in TEXT and "sync --quiet --frozen" in TEXT
    assert f'NAME="{product.NAME}"' in TEXT and f'REPOSITORY="{product.REPOSITORY}"' in TEXT
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"].replace("a", "-alpha.") == product.VERSION
    commands = set(re.search(r'^COMMANDS="([^"]+)"', TEXT, re.M).group(1).split())
    assert commands <= set(project["scripts"])


def test_the_running_script_is_replaced_and_never_read_again():
    assert TEXT.rstrip().splitlines()[-1] == 'main "$@"; exit'
    assert 'cp "$new/app/install.sh" "$ROOT/install.sh.new"' in TEXT
    assert not re.search(r'cp .* "\$ROOT/install\.sh"$', TEXT, re.M)


def test_every_build_tool_is_in_the_lock_file():
    locked = {p["name"] for p in tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))["package"]}
    assert {"hatchling", "setuptools", "meson-python", "meson", "ninja"} <= locked
    assert "--only-group build" in TEXT and TEXT.count("--no-build-isolation") == 2


@linux
def test_a_version_that_runs_is_seen(tmp_path):
    program = tmp_path / "versions/1/sleep"
    program.parent.mkdir(parents=True)
    shutil.copy("/usr/bin/sleep", program)
    line = next(line for line in TEXT.splitlines() if line.startswith("in_use()"))
    with subprocess.Popen([program, "20"]) as running:
        code = f'{line}\nin_use "$(cat)" && echo yes || echo no'
        said = [
            subprocess.run(["bash", "-c", code], input=str(folder), capture_output=True, text=True)
            for folder in (program.parent, program.parent.parent / "2")
        ]
        running.kill()
    assert [s.stdout.strip() for s in said] == ["yes", "no"]


@linux
def test_the_program_finds_the_installer_that_made_it(tmp_path):
    root, _, _ = fake_install(tmp_path)
    assert installed.installer(str(root / "versions/1/venv")) == root / "install.sh"
    assert installed.installer(str(ROOT / ".venv")) is None
    with pytest.raises(SystemExit):
        installed.main("update", [])


def functions(code, tmp_path, **extra):
    """Runs lines with the installer's functions, on a terminal of their own."""
    source = tmp_path / "functions.sh"
    source.write_text(TEXT.rsplit("\nmain ", 1)[0] + "\n" + code, encoding="utf-8")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **extra}
    done = subprocess.run(
        ["script", "-qec", f"bash {source}", "/dev/null"],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    return done.stdout.replace("\r", "")


SETTINGS = "SYSTEM=yes WINDOW=yes VOICE=yes START=yes FIRST=yes\n"
SUDO = 'sudo() { echo RAN "$@"; }\nsystem_command() { echo sudo pacman -S --needed gtk3 nss; }\n'
needs_script = pytest.mark.skipif(shutil.which("script") is None, reason="needs script")


@linux
@needs_script
def test_missing_system_packages_are_named_and_installed_by_the_system_itself(tmp_path):
    missing = "system_complete() { return 1; }\n"
    said = functions(SETTINGS + SUDO + missing + "get_system_packages", tmp_path)
    assert "RAN pacman -S --needed gtk3 nss" in said
    assert said.index("asks for your password") < said.index("RAN")  # First said, then done.
    for quiet in (
        SETTINGS + SUDO + "system_complete() { return 0; }\nget_system_packages",
        SETTINGS + "SYSTEM=no\n" + SUDO + missing + "get_system_packages",
        SETTINGS + SUDO + missing + "has_terminal() { return 1; }\nget_system_packages",
        SETTINGS
        + SUDO
        + missing
        + "system_command() { echo '(install GTK)'; }\nget_system_packages",
    ):
        assert "RAN" not in functions(quiet, tmp_path)


@linux
@needs_script
def test_a_refused_password_does_not_end_the_installation(tmp_path):
    code = SETTINGS + SUDO + "sudo() { return 1; }\nsystem_complete() { return 1; }\n"
    assert "GOES ON" in functions(code + "get_system_packages\necho GOES ON", tmp_path)


@linux
@needs_script
def test_voice_files_come_last_and_may_fail(tmp_path):
    program = tmp_path / "current/venv/bin/zoro-voice-setup"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\nexit 1\n")
    program.chmod(0o755)
    code = SETTINGS + f"ROOT={tmp_path}\nBIN=/nowhere\nget_voice\nreport"
    assert "Get them with: zoro-voice-setup" in functions(code, tmp_path)
    assert TEXT.index('mv -T "$ROOT/current.new"') < TEXT.index("  get_voice\n")


@linux
@needs_script
@pytest.mark.parametrize(
    ("first", "display", "opens"), [("yes", "x", True), ("no", "x", False), ("yes", "", False)]
)
def test_the_window_opens_only_the_first_time_on_a_desktop(tmp_path, first, display, opens):
    window = tmp_path / "zoro-shell"
    window.write_text(f"#!/bin/sh\ntouch {tmp_path}/opened\n")
    window.chmod(0o755)
    code = SETTINGS + f"FIRST={first}\nBIN={tmp_path}\nopen_window\nwait"
    said = functions(code, tmp_path, WAYLAND_DISPLAY=display)
    assert ("opens now" in said) is opens and (tmp_path / "opened").exists() is opens
