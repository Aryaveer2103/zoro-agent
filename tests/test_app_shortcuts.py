"""Steps in an app as a learned shortcut (D208): found again by role, name and place, nothing typed
is kept, each result is checked, and the first difference goes to the model."""

from dataclasses import replace

import pytest
from desktop_fakes import FakeDesktop, node
from test_desktop import desktop

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.memory import app_steps, shortcuts
from zoro.memory.errors import MemoryRefused
from zoro.memory.replay import ReplayRuntime, SkillReplayProvider, replay_config
from zoro.memory.skills import Replay, canonical, draft_from_run
from zoro.policy.approvals import ApprovalDecision

SAID = "Put {} into the name field of the test window"


class Steps:
    """A model that does the same work each time, with this session's IDs."""

    def __init__(self, *moves):
        self.moves, self.calls = list(moves), 0

    async def generate(self, request):
        self.calls += 1
        seen = [o["data"] for o in request.context["observations"] if o.get("data")]
        listed = [e for d in seen for e in d.get("elements") or []]
        move = self.moves.pop(0)
        data = move(lambda n: next(e["id"] for e in reversed(listed) if e["name"] == n))
        return Generation(data=data, usage=Usage(provider="fake"))


def look(_):
    return {"kind": "tool", "call": {"name": "desktop.observe", "arguments": {}}}


def act(*steps):
    def make(find):
        ready = [{**s, "element_id": find(s["on"])} for s in steps]
        ready = [{k: v for k, v in s.items() if k != "on"} for s in ready]
        return {"kind": "tool", "call": {"name": "desktop.steps", "arguments": {"steps": ready}}}

    return make


def end(_):
    return {"kind": "finish", "result": "Done.", "evidence_call_ids": []}


def yes(asked):
    async def approve(pending):
        asked.append(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    return approve


CONFIG = RuntimeConfig(fewer_tools=False)


async def once(registry, name, *, on="Add one"):
    write = {"on": "Name", "action": "set_text", "text": name}
    model = Steps(look, act(write, {"on": on, "action": "invoke"}), end)
    state = AgentState(goal=SAID.format(name))
    return await AgentRuntime(model, registry, config=CONFIG, approval=yes([])).run(state)


async def learned(registry):
    return shortcuts.draft(await once(registry, "Priya Rao")).plan


async def again(registry, plan, value, model=None):
    asked, told = [], []
    ready = Replay("s1", "Name", 1, plan, {"text_1": value})
    names = [s.name for s in registry.specs()]
    provider = SkillReplayProvider(ready, names, hand_over=model is not None)
    config = replay_config(ready, CONFIG)
    config = config.model_copy(update={"fewer_tools": False})
    rest = AgentRuntime(model or Steps(), registry, config=CONFIG, approval=yes(asked))
    runtime = ReplayRuntime(
        provider, registry, config=config, approval=yes(asked), rest=rest, tell=told.append
    )
    state = await runtime.run(AgentState(goal=SAID.format(value)))
    return state, asked, told


async def test_the_steps_are_kept_without_ids_and_without_what_was_typed():
    async with desktop() as (_, registry, _):
        state = await once(registry, "Priya Rao")
        assert state.status == Status.COMPLETED, state.failures
        made = shortcuts.draft(state)
    kept = canonical(made.plan)
    assert "Priya" not in kept and "Rao" not in kept and "d1e" not in kept
    assert made.plan.phrases == ["Put {text_1} into the name field of the test window"]
    assert [s.args["action"] for s in made.plan.steps] == ["set_text", "invoke"]
    assert "write into edit “Name”: {text_1}" in made.summary[0]


async def test_three_runs_with_other_texts_are_one_kind():
    async with desktop() as (_, registry, _):
        plans = [shortcuts.draft(await once(registry, n)).plan for n in ("Ada", "Tom", "Mei Li")]
        other = shortcuts.draft(await once(registry, "Ada", on="Drawn")).plan
    assert len({shortcuts.kind_of(p) for p in plans}) == 1
    assert shortcuts.kind_of(other) != shortcuts.kind_of(plans[0])


async def test_it_runs_in_a_new_session_without_a_model_and_with_one_card():
    async with desktop() as (_, registry, _):
        plan = await learned(registry)
    fake = FakeDesktop()
    fake.trees[10] = [
        replace(n, runtime_id=(*n.runtime_id, 7)) for n in fake.trees[10]
    ]  # Other identities than in the session it was learned in.
    async with desktop(fake) as (_, registry, fake):
        state, asked, told = await again(registry, plan, "Mei {Li}")
    assert state.status == Status.COMPLETED and told == []
    assert [(a, v) for _, _, a, v in fake.performed] == [("value", "Mei {Li}"), ("invoke", None)]
    assert len(asked) == 1  # The same card as before, for exactly these steps.


async def test_a_missing_control_or_a_second_one_goes_to_the_model_before_anything_is_done():
    async with desktop() as (_, registry, _):
        plan = await learned(registry)
    for change in ("gone", "twice"):
        fake = FakeDesktop()
        button = next(n for n in fake.trees[10] if n.name == "Add one")
        if change == "gone":
            fake.remove(button.runtime_id)
        else:
            fake.trees[10] = [*fake.trees[10], replace(button, runtime_id=(42, 99))]
        async with desktop(fake) as (_, registry, fake):
            model = Steps(end)
            state, asked, told = await again(registry, plan, "Tom", model)
        assert fake.performed == [] and asked == [] and model.calls == 1
        assert len(told) == 1 and "Add one" in told[0], told
        assert state.observations[-1].tool == "shortcut.steps"


async def test_two_equal_buttons_are_told_apart_by_their_place():
    fake = FakeDesktop()
    button = next(n for n in fake.trees[10] if n.name == "Add one")
    low = replace(button, runtime_id=(42, 99), rect=(600, 450, 690, 480))
    fake.trees[10] = [*fake.trees[10], low]
    async with desktop(fake) as (_, registry, _):
        plan = await learned(registry)  # The model of this test takes the last one.
        assert plan.steps[1].args["place"] == "bottom right"
        fake.performed.clear()
        await again(registry, plan, "Tom")
    assert fake.performed[-1][1] == (42, 99)


async def test_a_step_that_stops_leaves_the_rest_to_the_model():
    async with desktop() as (_, registry, _):
        plan = await learned(registry)
    fake = FakeDesktop()

    def effect(kind, *_):
        if kind == "value":
            fake.remove(next(n for n in fake.trees[10] if n.name == "Add one").runtime_id)

    fake.effect = effect
    async with desktop(fake) as (_, registry, fake):
        model = Steps(end)
        state, _, told = await again(registry, plan, "Tom", model)
    assert [a for _, _, a, _ in fake.performed] == ["value"] and model.calls == 1
    left = state.observations[-1].data
    assert len(left["done"]) == 1 and len(left["not_done"]) == 1 and told


async def test_no_open_window_of_that_app_is_a_difference():
    async with desktop() as (_, registry, _):
        plan = await learned(registry)
    fake = FakeDesktop()
    fake.windows_list = [w for w in fake.windows_list if w.hwnd != 10]
    async with desktop(fake) as (_, registry, fake):
        state, _, told = await again(registry, plan, "Tom", Steps(end))
    assert "no open window" in told[0] and fake.performed == []


async def test_what_was_typed_may_not_be_the_name_of_a_control():
    async with desktop() as (_, registry, _):
        with pytest.raises(MemoryRefused, match="part of a button"):
            shortcuts.draft(await once(registry, "one"))


@pytest.mark.parametrize(
    "keys, kept, typed",
    [
        ("{CTRL+END}{ENTER}Oat milk", "<CTRL+END><ENTER>{text_1}", ["Oat milk"]),
        ("{F2}", "<F2>", []),
        ("a{{b}}{TAB}c", "{text_1}<TAB>{text_2}", ["a{b}", "c"]),
    ],
)
def test_keys_keep_shortcuts_and_drop_text(keys, kept, typed):
    seen = []

    def gap(text):
        seen.append(text)
        return "{text_" + str(len(seen)) + "}"

    assert app_steps.keys_with_gaps(keys, gap) == kept and seen == typed
    values = {f"text_{n}": v for n, v in enumerate(typed, 1)}
    assert app_steps.keys_from(kept, values) == keys


async def test_plans_saved_before_keep_their_hash():
    """A new field must not make every older shortcut look changed."""
    from zoro.memory.skills import SkillPlan

    old = (
        '{"params":[],"phrases":[],"steps":[{"after":{"filled":false,"url":"https://a.example/"},'
        '"args":{"url":"https://a.example/"},"expect_url":null,"note":"","target":null,'
        '"tool":"browser.navigate"}]}'
    )
    assert canonical(SkillPlan.model_validate_json(old)) == old


async def test_a_card_that_opens_a_dialog_is_checked_for_it():
    fake = FakeDesktop()
    dialog = replace(fake.windows_list[0], hwnd=20, title="Really add?")

    def effect(kind, *_):
        if kind == "invoke" and dialog not in fake.windows_list and fake.opens:
            fake.windows_list = [*fake.windows_list, dialog]
            fake.trees[20] = [node((9, 1), "window", "Really add?", (0, 0, 90, 90), depth=0)]

    fake.effect, fake.opens = effect, True
    async with desktop(fake) as (_, registry, _):
        plan = draft_from_run(await once(registry, "Tom")).plan
    assert plan.steps[-1].after.opens == "Really add?"
    other = FakeDesktop()
    async with desktop(other) as (_, registry, _):
        _, _, told = await again(registry, plan, "Ada", Steps(end))
    assert "did not open" in told[0]
