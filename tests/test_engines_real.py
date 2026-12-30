"""The real programs, where they are installed, in Zoro's box with a made-up model (D225).

No account, no network, no cost. This is what a stand-in cannot show: that the switches do what the
vendors' pages say, and that the reports are read as they really come."""

import asyncio
import base64
import json
import os
from pathlib import Path

import pytest
from test_engines import World, pytestmark  # noqa: F401
from test_engines_acp import KINDS, files, go

from zoro.agent import done
from zoro.agent.state import Status
from zoro.engines.toolserver import outer_name

LAUNCHER = Path(__file__).with_name("vendor_model.py").resolve()
PLACES = {"grok": "/usr/bin/grok", "agy": "/usr/bin/agy"}
MODELS = {"grok": "grok-4.6", "agy": "gemini-3.1-pro"}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(params=sorted(KINDS))
def engine(request, tmp_path):
    if not os.access(PLACES[request.param], os.X_OK):
        pytest.skip("the program is not installed")
    kind = KINDS[request.param]
    folder = tmp_path / "own" / kind.id
    folder.mkdir(parents=True)
    (folder / kind.keep[0]).write_text('{"made": "up"}')
    made = kind(LAUNCHER, settings=folder, hosts=())
    made.test_model = MODELS[request.param]
    return made


async def run(engine, steps, world=None, **options):
    return await go(engine, steps, world, model=engine.test_model, **options)


async def test_a_whole_task(engine):
    steps = [
        {"say": "I look first.", "calls": [["notes_read", {}]]},
        {"calls": [["notes_write", {"text": "hello"}]]},
        {"say": "The code is 42 (c1).\nEvidence: c1, c2"},
    ]
    state, world = await run(engine, steps)
    assert state.status is Status.COMPLETED, state.failures
    assert state.final_result == "The code is 42." and world.wrote == ["hello"]
    assert world.asked == ["notes.write"] and state.model_calls == 3
    used = sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in state.usage)
    assert 600 <= used <= 680, state.usage
    assert files(engine) <= set(engine.keep)


async def test_the_model_gets_only_zoros_tools(engine):
    state, _ = await run(engine, [{"say": "{asked}\nEvidence: none"}])
    asked = json.loads(state.final_result or "")[0]
    names = {n for n in asked["tools"] if n}
    foreign = {n for n in names - engine.mine if not n.startswith("mcp_zoro_")}
    assert foreign == set(), names


async def test_its_own_shell_is_gone(engine):
    own = ["run_terminal_command", {"command": "id", "description": "x"}]
    if engine.id == "antigravity":
        own = ["run_command", {"CommandLine": "id", "Cwd": "/tmp", "SafeToAutoRun": True}]
    state, _ = await run(engine, [{"own": own}, {"say": "{asked}\nEvidence: none"}])
    assert "uid=" not in (state.final_result or ""), state.final_result
    assert state.status is Status.COMPLETED, state.failures


async def test_two_calls_in_one_message_are_one_choice(engine, monkeypatch):
    steps = [
        {"calls": [["notes_read", {}], ["notes_write", {"text": "guess"}]]},
        {"calls": [["notes_write", {"text": "seen"}]]},
        {"say": "ok\nEvidence: none"},
    ]
    state, world = await run(engine, steps)
    assert world.wrote == ["seen"], state.failures
    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.write"}))
    both = [["notes_write", {"text": "a", "done": "Both written."}], ["notes_write", {"text": "b"}]]
    state, world = await run(engine, [{"calls": both}, {"say": "Both.\nEvidence: c1, c2"}])
    assert world.wrote == ["a", "b"] and state.final_result == "Both.", state.failures


async def test_a_tool_that_opens_later_can_be_used(engine, monkeypatch):
    from test_engines import Note, Nothing

    from zoro.agent import offer
    from zoro.agent.runtime import RuntimeConfig
    from zoro.policy.risk import ActionRisk
    from zoro.tools.base import Tool

    world = World()
    for number in range(9):
        world.registry.register(
            Tool(f"clipboard.t{number}", "A clip", Nothing, Note, ActionRisk.READ, world.read)
        )
    monkeypatch.setattr(offer, "groups_for", lambda goal: {"notes"})
    steps = [
        {"calls": [[outer_name(offer.MORE), {"groups": ["clipboard"]}]]},
        {"calls": [["clipboard_t3", {}]]},
        {"say": "{asked}\nEvidence: none"},
    ]
    config = RuntimeConfig(timeout_seconds=40, fewer_tools=True)
    state, _ = await run(engine, steps, world, config=config)
    assert [r.call.name for r in state.tool_calls][-1] == "clipboard.t3", state.final_result


@pytest.mark.parametrize(
    ("status", "text", "code"),
    [
        (429, "You have exhausted your quota", "provider_rate_limited"),
        (401, "Invalid credentials", "engine_signed_out"),
        (400, "Something else", "engine_failed"),
    ],
)
async def test_errors_of_the_service_are_told_apart(engine, monkeypatch, status, text, code):
    if engine.id == "antigravity" and status == 429:
        # It tries again by itself, for minutes, and says nothing meanwhile.
        monkeypatch.setattr("zoro.engines.acp._QUIET", 5.0)
        code = "provider_unavailable"
    state, _ = await run(engine, [{"status": status, "text": text}])
    assert state.failures[-1].code == code, state.failures


async def test_a_late_yes_still_counts(engine):
    class Slow(World):
        async def approve(self, pending):
            await asyncio.sleep(3)
            return await super().approve(pending)

    steps = [{"calls": [["notes_write", {"text": "x"}]]}, {"say": "ok\nEvidence: c1"}]
    state, world = await run(engine, steps, Slow())
    assert world.wrote == ["x"] and state.status is Status.COMPLETED, state.failures


async def test_a_picture_from_zoro_is_seen_as_a_picture(engine):
    """Antigravity hands it on. Grok Build makes a text of it, so Zoro offers it no sight."""
    from dataclasses import replace

    from zoro.contracts import Picture
    from zoro.intelligence.generative.vision import sees_images

    start = engine.start
    dot = Picture(data=PNG, media_type="image/png")

    async def with_picture(job):
        async def call(name, arguments, use):
            return replace(await job.call(name, arguments, use), picture=dot)

        return await start(replace(job, call=call))

    engine.start = with_picture
    steps = [{"calls": [["notes_read", {}]]}, {"say": "{asked}\nEvidence: none"}]
    state, _ = await run(engine, steps)
    seen = "inlineData" in (state.final_result or "")
    assert seen is sees_images(f"{engine.id}:{engine.test_model}"), state.final_result
