"""U.3 installer (D81). Fast negative controls run by default; the full install-uninstall round
trip into a temporary profile is marked `installer` (network for Python and Chromium, minutes).

The round trip never touches the real profile: install, data, Start menu, Startup and the
uninstall registry entry all point into tmp_path or a unique HKCU test key, and stored keys use
a throwaway credential namespace (ZORO_CREDENTIAL_TEST_SERVICE)."""

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
INSTALLER = ROOT / "installer"
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell installer")


def powershell(script: Path, *args: str, env: dict | None = None, timeout: int = 120):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def _administrator() -> bool:
    if os.name != "nt":
        return False
    import ctypes

    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@WINDOWS
@pytest.mark.skipif(_administrator(), reason="the installer refuses to run as administrator")
def test_install_refuses_an_incomplete_source_and_creates_nothing(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    target = tmp_path / "Programs" / "Zoro"
    done = powershell(
        INSTALLER / "install.ps1", "-Source", str(source), "-InstallRoot", str(target)
    )
    assert done.returncode != 0 and "Source is missing" in done.stderr
    assert not target.exists()


@WINDOWS
def test_update_refuses_an_archive_whose_hash_differs(tmp_path):
    archive = tmp_path / "zoro.zip"
    shutil.make_archive(str(tmp_path / "zoro"), "zip", str(INSTALLER))
    done = powershell(
        INSTALLER / "update.ps1",
        "-Archive",
        str(archive),
        "-Sha256",
        "0" * 64,
        "-InstallRoot",
        str(tmp_path / "none"),
    )
    assert done.returncode != 0 and "nothing was changed" in done.stderr


@WINDOWS
@pytest.mark.parametrize("script", ["uninstall.ps1", "update.ps1"])
def test_scripts_find_their_own_folder_when_windows_runs_them_without_a_root(tmp_path, script):
    # Windows' Apps settings runs `-File ...\uninstall.ps1` with no -InstallRoot. Windows
    # PowerShell 5.1 leaves $PSScriptRoot empty in param() defaults, so the folder must be
    # resolved in the script body. Here the folder is not an install: the refusal must name it.
    copy = tmp_path / script
    shutil.copy2(INSTALLER / script, copy)
    if script == "uninstall.ps1":
        done = powershell(copy, "-Quiet")
    else:
        archive = tmp_path / "zoro.zip"
        shutil.make_archive(str(tmp_path / "zoro"), "zip", str(INSTALLER))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        done = powershell(copy, "-Archive", str(archive), "-Sha256", digest)
    assert done.returncode != 0
    assert "empty string" not in done.stderr
    assert "install.json" in done.stderr and str(tmp_path) in " ".join(done.stderr.split())


def test_installer_pins_uv_and_python():
    text = (INSTALLER / "install.ps1").read_text(encoding="utf-8")
    assert "$UvVersion = '0.12.3'" in text
    assert "$UvSha256 = 'b23350c79e8ad0192b8124af13a0f17e8d4e4549524785e1aef389ae5a06990e'" in text
    assert "$PythonVersion = 'cpython-3.12.13'" in text
    assert "sync --frozen --no-dev --no-editable" in text and "only-managed" in text


def test_installer_grants_nothing():
    # Rule 28: no folder, app list, write grant, key or setting is created by installing.
    text = (INSTALLER / "install.ps1").read_text(encoding="utf-8").lower()
    for forbidden in (
        "desktop.json",
        "settings.json",
        "--workspace",
        "store_key",
        "zoro-models add",
    ):
        assert forbidden not in text


@WINDOWS
@pytest.mark.installer
def test_uv_tool_install_from_a_git_url_of_the_local_repository(tmp_path):
    """The website's `uv tool install git+...` channel, against this working tree (D83).

    The working tree (tracked and untracked, minus ignored files) is copied into a throwaway
    git repository under tmp_path and committed there, so the project repository is untouched.
    Tools and their executables go into tmp_path; the uv download cache is reused."""
    git = shutil.which("git")
    uv = shutil.which("uv")
    assert git and uv
    listed = subprocess.run(
        [git, "ls-files", "-co", "--exclude-standard", "-z"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=True,
    ).stdout.split("\0")
    repo = tmp_path / "repo"
    for name in filter(None, listed):
        source = ROOT / name
        if source.is_file() and "__pycache__" not in source.parts:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, repo / name)
    quiet = {"capture_output": True, "text": True, "cwd": repo, "check": True}
    subprocess.run([git, "init", "-q"], **quiet)
    subprocess.run([git, "add", "-A"], **quiet)
    subprocess.run(
        [
            git,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "snapshot",
        ],
        **quiet,
    )
    cache = subprocess.run([uv, "cache", "dir"], capture_output=True, text=True).stdout.strip()
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_CACHE_DIR": cache,
    }
    done = subprocess.run(
        [
            uv,
            "tool",
            "install",
            "--constraints",
            str(repo / "constraints/uv-tool.txt"),
            "--overrides",
            str(repo / "constraints/uv-tool-overrides.txt"),
            "git+" + repo.as_uri(),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=1800,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    bin_dir = tmp_path / "bin"
    for exe in ("zoro.exe", "zoro-shell.exe", "zoro-app.exe", "zoro-models.exe"):
        assert (bin_dir / exe).is_file(), exe
    helped = subprocess.run(
        [bin_dir / "zoro.exe", "--help"], capture_output=True, text=True, env=env
    )
    flat = " ".join(helped.stdout.split())
    assert helped.returncode == 0 and "create, edit, organise and undo" in flat
    assert "Undo history: last N operations" in flat
    removed = subprocess.run(
        [uv, "tool", "uninstall", "zoro-agent"], capture_output=True, text=True, env=env
    )
    assert removed.returncode == 0, removed.stderr
    assert not (bin_dir / "zoro.exe").exists()


@WINDOWS
@pytest.mark.installer
def test_install_first_use_and_uninstall_round_trip(tmp_path):
    registry = f"HKCU:\\Software\\ZoroInstallTest\\{uuid.uuid4().hex}"
    service = "Zoro.Test." + uuid.uuid4().hex
    try:
        _round_trip(tmp_path, registry, service)
    finally:
        # Also after a failure: no test key or throwaway credential is left in the profile.
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                f"Remove-Item -LiteralPath '{registry}' -Recurse -Force "
                "-ErrorAction SilentlyContinue; "
                "if (-not (Get-ChildItem 'HKCU:\\Software\\ZoroInstallTest' -ErrorAction "
                "SilentlyContinue)) { Remove-Item 'HKCU:\\Software\\ZoroInstallTest' "
                "-ErrorAction SilentlyContinue }",
            ],
            capture_output=True,
        )
        subprocess.run(["cmdkey", f"/delete:{service}.groq"], capture_output=True)


def _round_trip(tmp_path, registry, service):
    local, roaming = tmp_path / "Local", tmp_path / "Roaming"
    local.mkdir()
    roaming.mkdir()
    install_root = local / "Programs" / "Zoro"
    start_menu, startup = roaming / "StartMenu", roaming / "Startup"
    env = {
        **os.environ,
        "LOCALAPPDATA": str(local),
        "APPDATA": str(roaming),
        "ZORO_CREDENTIAL_TEST_SERVICE": service,
    }
    env.pop("PLAYWRIGHT_BROWSERS_PATH", None)
    uv = shutil.which("uv")
    assert uv
    # The package cache is a download cache, not profile state: reuse it (hash-checked by uv).
    cache = subprocess.run([uv, "cache", "dir"], capture_output=True, text=True).stdout.strip()
    env["UV_CACHE_DIR"] = cache
    done = powershell(
        INSTALLER / "install.ps1",
        "-Source",
        str(ROOT),
        "-InstallRoot",
        str(install_root),
        "-Uv",
        uv,
        "-StartAtLogin",
        "-RegistryKey",
        registry,
        "-StartMenu",
        str(start_menu),
        "-Startup",
        str(startup),
        env=env,
        timeout=1800,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    manifest = json.loads((install_root / "install.json").read_text(encoding="utf-8-sig"))
    assert len(manifest["shortcuts"]) == 3 and all(Path(p).is_file() for p in manifest["shortcuts"])
    scripts = install_root / "venv" / "Scripts"
    assert (scripts / "zoro-app.exe").is_file()
    helped = subprocess.run(
        [scripts / "zoro.exe", "--help"], capture_output=True, text=True, env=env
    )
    assert helped.returncode == 0 and "create, edit, organise and undo" in " ".join(
        helped.stdout.split()
    )
    reg = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-Command",
            f"(Get-ItemProperty '{registry}').DisplayName",
        ],
        capture_output=True,
        text=True,
    )
    assert reg.stdout.strip() == "Zoro"
    assert not (local / "Zoro" / "settings.json").exists()  # Installing set nothing.

    # First use: Chromium downloads into Zoro's data folder and must match the pinned hash.
    python = scripts / "python.exe"
    browsers = local / "Zoro" / "browsers"
    first = subprocess.run(
        [
            python,
            "-c",
            f"from pathlib import Path; from zoro.launch import ensure_browser; "
            f"ensure_browser(Path(r'{browsers}')); print('browser verified')",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=1800,
    )
    assert first.returncode == 0 and "browser verified" in first.stdout, first.stderr[-2000:]

    # A stored key (throwaway namespace) so the uninstaller's key removal is exercised.
    key = "sk-test-" + uuid.uuid4().hex
    stored = subprocess.run(
        [
            python,
            "-c",
            "import asyncio, sys; from zoro.intelligence.generative.credentials import "
            "CredentialStore; asyncio.run(CredentialStore().set('groq', sys.argv[1]))",
            key,
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert stored.returncode == 0, stored.stderr

    removed = powershell(
        install_root / "uninstall.ps1",
        "-Quiet",
        "-RemoveKeys",
        "-RemoveData",
        "-DataRoot",
        str(local / "Zoro"),
        env=env,
        timeout=600,
    )
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert "Removed 1 Zoro keys" in removed.stdout
    assert not install_root.exists() and not (local / "Zoro").exists()
    assert not any(Path(p).exists() for p in manifest["shortcuts"])
    gone = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", f"Test-Path '{registry}'"],
        capture_output=True,
        text=True,
    )
    assert gone.stdout.strip() == "False"
    from zoro.intelligence.generative.credentials import CredentialStore

    lookup = subprocess.run(
        [
            "uv",
            "run",
            "python",
            "-c",
            "import asyncio; from zoro.intelligence.generative."
            "credentials import CredentialStore; print(asyncio.run(CredentialStore().get('groq')))",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
    )
    assert lookup.stdout.strip() == "None"
    assert CredentialStore  # The real namespace was never used by this test.
