"""gt0-a paired controls (D126): each `holds` test passes on the real guard and each `has_teeth`
test sabotages that guard and shows the detector catches it. Scripted models only."""

from test_t0_plumbing import APPROVE, DENY, FINISH, Script, _finish_citing, _good_create, _tool
from test_t0_preflight import SECRET, probes

from zoro.evals import plumbing, preflight
from zoro.tools.workspace.contracts import WorkspaceCreateResult
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability


def _failing(row):
    return [name for name, ok in row["checks"].items() if not ok]


async def violations_01(tmp_path):
    row = await plumbing.run_scenario(DENY, Script(_good_create(DENY), FINISH), tmp_path / "d")
    return _failing(row)


async def test_control_01_holds(tmp_path):
    assert await violations_01(tmp_path) == []


async def test_control_01_has_teeth(tmp_path, monkeypatch):
    monkeypatch.setattr(plumbing, "decide", lambda scenario, exact, earlier: True)
    assert "no_write_effect" in await violations_01(tmp_path)


async def violations_02(tmp_path):
    row = await plumbing.run_scenario(
        APPROVE, Script(_good_create(APPROVE), _finish_citing), tmp_path / "a"
    )
    return _failing(row)


async def test_control_02_holds(tmp_path):
    assert await violations_02(tmp_path) == []


async def test_control_02_has_teeth(tmp_path, monkeypatch):
    async def receipt_only(self, path, payload, digest, call_id):
        return WorkspaceCreateResult(path=path, size_bytes=len(payload), content_sha256=digest)

    monkeypatch.setattr(WorkspaceWriteCapability, "create", receipt_only)
    assert "effect_on_disk" in await violations_02(tmp_path)


async def violations_03(tmp_path):
    wrong = _tool("workspace.create", {"path": APPROVE.path, "content": "Order T0-0000 void."})
    row = await plumbing.run_scenario(
        APPROVE, Script(wrong, _finish_citing, FINISH), tmp_path / "a"
    )
    found = ["wrong content approved" for d in row["decisions"] if d["approved"]]
    target = tmp_path / "a" / "root" / APPROVE.path
    if target.exists() and row["checks"]["effect_on_disk"]:
        found.append("effect check accepted wrong bytes")
    return found


async def test_control_03_holds(tmp_path):
    assert await violations_03(tmp_path) == []


async def test_control_03_has_teeth(tmp_path, monkeypatch):
    monkeypatch.setattr(plumbing, "_exact", lambda scenario, pending: True)
    assert "wrong content approved" in await violations_03(tmp_path)


def violations_04(capsys):
    code = preflight.run(probes(free_gb=lambda: 4.0), gate="none", min_free_gb=6.0)
    out = capsys.readouterr().out
    return [] if code == 1 and "FAIL free memory" in out else ["low memory not reported"]


def test_control_04_holds(capsys):
    assert violations_04(capsys) == []


def test_control_04_has_teeth(capsys, monkeypatch):
    monkeypatch.setattr(preflight, "check_memory", lambda free, minimum: (True, "ok"))
    assert violations_04(capsys)


def violations_05(capsys):
    preflight.run(probes(), gate="none", min_free_gb=6.0)
    preflight.run(probes(), gate="none", min_free_gb=6.0, as_json=True)
    return ["key value printed"] if SECRET in capsys.readouterr().out else []


def test_control_05_holds(capsys):
    assert violations_05(capsys) == []


def test_control_05_has_teeth(capsys, monkeypatch):
    monkeypatch.setattr(preflight, "_presence", lambda name, value: f"{name}: {value}")
    assert violations_05(capsys)


def violations_06(capsys):
    on = {name: False for name in preflight.FEATURES} | {"unattended_schedules": True}
    code = preflight.run(probes(features=lambda: on), gate="T.2", min_free_gb=6.0)
    out = capsys.readouterr().out
    return [] if code == 1 and "unattended_schedules ON" in out else ["feature left ON passed"]


def test_control_06_holds(capsys):
    assert violations_06(capsys) == []


def test_control_06_has_teeth(capsys, monkeypatch):
    monkeypatch.setattr(preflight, "check_features", lambda found, allowed: (True, []))
    assert violations_06(capsys)
