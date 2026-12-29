"""Records that a running job still needs stay while it runs (review of alpha.4, D188)."""

from contextlib import asynccontextmanager

import pytest
from autonomy_fakes import World, create
from test_autonomy_panel import Rig
from test_shell_core import FakeBrowser

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.session import Session
from zoro.tools.registry import ToolRegistry


class Model:
    async def generate(self, request):
        writes = "write" in request.context["goal"] and not request.context.get("observations")
        return Generation(
            data=create("note.txt") if writes else {"kind": "finish", "result": "ok"},
            usage=Usage(provider="x", model="m", input_tokens=1, output_tokens=1),
        )


@pytest.fixture
async def shell(tmp_path):
    rig = Rig(tmp_path, Model())
    (tmp_path / "data").mkdir()
    rig.h.core.task_folder = tmp_path / "data"
    rig.job_world = World()

    @asynccontextmanager
    async def opener(folder, change):
        registry = ToolRegistry()
        registry.register(rig.job_world.create_tool())
        yield Session(RuntimeConfig(), tmp_path, rig.h.session.model, registry, FakeBrowser())

    rig.h.core.jobs.opener = opener
    await rig.start()
    yield rig
    await rig.stop()


async def busy(rig):
    """A job waits for its card while the window's own task ends."""
    rig.h.core.jobs.start("write it")
    await rig.h.pending()
    rig.h.core.submit("just answer")
    await rig.h.finished()
    for _ in range(5):
        await rig.ask("state")
    await rig.h.core.autonomy.refresh()
    rig.h.core.refresh()


async def test_a_running_job_is_not_listed_as_unfinished(shell):
    await busy(shell)
    assert shell.view()["unfinished"] == []


async def test_no_card_for_records_opens_while_a_job_works(shell):
    shell.h.core.jobs.start("write it")
    card = await shell.h.pending()
    shell.h.core.deny(card["call_id"])
    shell.h.core.jobs.start("write it")
    refused = await shell.ask("data.wipe")
    assert refused["ok"] is False and "between tasks" in refused["error"]


async def test_a_wipe_card_from_before_is_closed_when_a_job_starts(shell):
    assert (await shell.ask("data.wipe")).get("decision")
    shell.h.core.jobs.start("write it")
    await shell.h.pending()
    assert shell.card() is None
