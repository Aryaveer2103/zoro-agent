"""T.0 campaign preflight (D126): fake probes only; no real store, model, WSL or network."""

import json

import pytest

from zoro.evals import preflight

SECRET = "sk-test-NEVER-PRINT-0123456789"


def probes(**overrides):
    base = dict(
        free_gb=lambda: 9.5,
        key_values=lambda: {"groq": SECRET},
        env_key_names=lambda: [],
        local_models=lambda: {"ollama": ["qwen3:4b"], "lmstudio": None},
        wsl=lambda: {"distro": True, "systemd": True, "bubblewrap": True, "knight_browser": True},
        host_chromium=lambda: True,
        features=lambda: {
            "routing": False,
            "unattended_schedules": False,
            "suggestions": False,
            "write_gate_enforcing": False,
            "observation": False,
            "knights": False,
        },
    )
    base.update(overrides)
    return preflight.Probes(**base)


def run(capsys, gate="none", **overrides):
    code = preflight.run(probes(**overrides), gate=gate, min_free_gb=6.0)
    return code, capsys.readouterr().out


def test_all_ready_passes_and_reports_presence_only(capsys):
    code, out = run(capsys)
    assert code == 0
    assert SECRET not in out
    assert "groq: key present" in out
    assert "openai: no key" in out
    assert "ollama: qwen3:4b" in out


def test_low_memory_fails(capsys):
    code, out = run(capsys, free_gb=lambda: 4.2)
    assert code == 1
    assert "FAIL free memory" in out


def test_unknown_memory_fails(capsys):
    code, out = run(capsys, free_gb=lambda: None)
    assert code == 1


def test_no_usable_model_fails(capsys):
    code, out = run(
        capsys, key_values=lambda: {}, local_models=lambda: {"ollama": [], "lmstudio": None}
    )
    assert code == 1
    assert "FAIL usable models" in out


def test_measured_feature_on_fails_unless_gate_needs_it(capsys):
    on = {**probes().features(), "routing": True}
    code, out = run(capsys, features=lambda: on)
    assert code == 1 and "FAIL measured features OFF" in out
    code, out = run(capsys, gate="T.6-G9", features=lambda: on)
    assert code == 0 and "routing ON (needed by T.6-G9)" in out


def test_wsl_only_required_for_gates_that_need_it(capsys):
    def broken():
        return {"distro": False, "systemd": False, "bubblewrap": False, "knight_browser": False}

    code, out = run(capsys, wsl=broken)
    assert code == 0 and "INFO WSL" in out
    code, out = run(capsys, gate="T.6-GK", wsl=broken)
    assert code == 1 and "FAIL WSL" in out


def test_env_key_names_reported_without_values(capsys):
    code, out = run(capsys, env_key_names=lambda: ["ZORO_API_KEY"])
    assert "ZORO_API_KEY is set" in out


def test_json_output_has_no_values(capsys):
    preflight.run(probes(), gate="none", min_free_gb=6.0, as_json=True)
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["ok"] is True
    assert SECRET not in out


def test_unknown_gate_is_refused():
    with pytest.raises(SystemExit):
        preflight.main(["--gate", "T.9"])


# Phase T hosted campaign (Linux): the pinned-Chromium probe looked in ~/ms-playwright, a Windows
# layout, so a machine with Playwright's Chromium in its own default folder FAILED the preflight.


def _fake_browsers_json(tmp_path, monkeypatch, revision="1243"):
    import json
    import types

    package = tmp_path / "pw" / "driver" / "package"
    package.mkdir(parents=True)
    (package / "browsers.json").write_text(
        json.dumps({"browsers": [{"name": "chromium", "revision": revision}]}), encoding="utf-8"
    )
    module = types.SimpleNamespace(__file__=str(tmp_path / "pw" / "__init__.py"))
    monkeypatch.setitem(__import__("sys").modules, "playwright", module)


def test_linux_chromium_probe_uses_playwrights_default_cache(tmp_path, monkeypatch):
    from zoro.evals import preflight

    _fake_browsers_json(tmp_path, monkeypatch)
    home = tmp_path / "home"
    (home / ".cache" / "ms-playwright" / "chromium-1243").mkdir(parents=True)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setattr(preflight.sys, "platform", "linux")
    assert preflight._host_chromium() is True


def test_linux_chromium_probe_still_fails_when_the_pinned_revision_is_absent(tmp_path, monkeypatch):
    from zoro.evals import preflight

    _fake_browsers_json(tmp_path, monkeypatch, revision="9999")
    home = tmp_path / "home"
    (home / ".cache" / "ms-playwright" / "chromium-1243").mkdir(parents=True)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    monkeypatch.setattr(preflight.sys, "platform", "linux")
    assert preflight._host_chromium() is False


def test_windows_chromium_probe_keeps_its_localappdata_folder(tmp_path, monkeypatch):
    from zoro.evals import preflight

    _fake_browsers_json(tmp_path, monkeypatch)
    local = tmp_path / "local"
    (local / "ms-playwright" / "chromium-1243").mkdir(parents=True)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(preflight.sys, "platform", "win32")
    assert preflight._host_chromium() is True
