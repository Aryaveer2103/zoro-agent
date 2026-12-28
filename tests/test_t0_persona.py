"""T.0 persona-off runs (roadmap PHASE T, D126): profile's browser and workspace task runners
accept RuntimeConfig(persona="") without changing the frozen tasks. Scripted models only."""

import pytest

from zoro.evals import profile, workspace_g2
from zoro.evals.network import EvalNetwork
from zoro.evals.site import SITE_HOST, respond
from zoro.evals.tasks import select_tasks
from zoro.intelligence.generative.base import Generation

pytestmark = pytest.mark.browser


class NoSampler:
    """psutil is an eval-only extra (uv run --with psutil); RSS is not what this tests."""

    error = None

    def __init__(self, trace):
        pass

    def __getattr__(self, name):
        return None  # Every RSS figure is UNKNOWN here.

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


@pytest.fixture(autouse=True)
def no_rss(monkeypatch):
    monkeypatch.setattr(profile, "MemorySampler", NoSampler)
    monkeypatch.setattr(workspace_g2, "MemorySampler", NoSampler, raising=False)


class Spy:
    def __init__(self):
        self.instructions = []

    async def generate(self, request):
        self.instructions.append(request.instructions)
        return Generation(data={"kind": "fail", "reason": "scripted stop"})


async def _browser(tmp_path, **extra):
    task = next(t for t in select_tasks("dev") if t.id == "navigation.home_title")
    spy = Spy()
    async with EvalNetwork(SITE_HOST, respond) as network:
        await profile.run_profile_task(task, spy, network, tmp_path / task.id, 30, **extra)
    return spy.instructions[0]


async def test_browser_profile_persona_off_reaches_the_model(tmp_path):
    on = await _browser(tmp_path / "on")
    off = await _browser(tmp_path / "off", persona="")
    assert on != off and off in on


async def test_workspace_profile_persona_off_reaches_the_model(tmp_path):
    task = workspace_g2.LIVE_TASKS[0]
    seen = []
    for name, extra in (("on", {}), ("off", {"persona": ""})):
        spy = Spy()
        async with EvalNetwork(SITE_HOST, respond) as network:
            await workspace_g2.run_profile_task(task, spy, network, tmp_path / name, 30, **extra)
        seen.append(spy.instructions[0])
    assert seen[0] != seen[1] and seen[1] in seen[0]
