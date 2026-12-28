"""U.3: the installed app's launcher (zoro-app). Chromium downloads on first use and runs only
if its executable matches the pinned SHA-256 (D81)."""

import hashlib
import subprocess

import pytest

from zoro import launch


def fake_installer(content: bytes, code: int = 0):
    calls = []

    def run(command, env, **kwargs):
        calls.append((command, env["PLAYWRIGHT_BROWSERS_PATH"]))
        if code == 0:
            target = launch.chrome_path(launch.Path(env["PLAYWRIGHT_BROWSERS_PATH"]))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return subprocess.CompletedProcess(command, code)

    return run, calls


def test_pins_name_the_locked_playwright_build():
    assert launch.CHROMIUM_REVISION == "1243"
    assert launch.PLAYWRIGHT_VERSION == "1.63.0"
    assert len(launch.CHROME_SHA256) == 64


def test_first_use_downloads_and_verifies(tmp_path, monkeypatch):
    content = b"chrome"
    monkeypatch.setattr(launch, "CHROME_SHA256", hashlib.sha256(content).hexdigest())
    run, calls = fake_installer(content)
    launch.ensure_browser(tmp_path, run=run)
    assert calls and calls[0][0][-3:] == ["playwright", "install", "chromium"]
    launch.ensure_browser(tmp_path, run=run)  # Present and verified: no second download.
    assert len(calls) == 1


def test_a_mismatched_download_is_refused(tmp_path):
    run, _ = fake_installer(b"not the pinned build")
    with pytest.raises(launch.LaunchRefused, match="does not match"):
        launch.ensure_browser(tmp_path, run=run)


def test_a_failed_download_is_refused(tmp_path):
    run, _ = fake_installer(b"", code=1)
    with pytest.raises(launch.LaunchRefused, match="could not be downloaded"):
        launch.ensure_browser(tmp_path, run=run)


def test_launcher_uses_zoros_data_folder(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(launch, "ensure_browser", lambda path, run=None: seen.setdefault("b", path))

    def shell_main():
        import os
        import sys

        seen["argv"] = list(sys.argv)
        seen["env"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]

    monkeypatch.setattr(launch, "_shell_main", shell_main)
    monkeypatch.setattr(launch.sys, "argv", ["zoro-app"])
    monkeypatch.setattr(launch.sys, "platform", "win32")  # The Windows launcher path (D127).
    launch.main()
    assert seen["b"] == tmp_path / "Zoro" / "browsers"
    assert seen["env"] == str(tmp_path / "Zoro" / "browsers")
    assert seen["argv"][1:3] == ["--artifacts", str(tmp_path / "Zoro" / "artifacts")]
