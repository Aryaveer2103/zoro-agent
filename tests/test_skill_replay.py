"""Phase 6.3: a replay goes through the unchanged runtime, registry and policy.

The replay "model" only proposes the saved steps. Every target is re-resolved from a fresh
observation, stale, missing, ambiguous or changed targets stop the run, every write asks again
under the current policy, and nothing from the original run can be used as authority.
"""

import json

import pytest
import pytest_asyncio
from replay_fakes import CART, DONE, FakeBrowser

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.evals.scripted import Click, Done, Go, ScriptedAgent, Type
from zoro.memory import skills
from zoro.memory.replay import SkillReplayProvider, replay_config, replay_goal
from zoro.memory.service import MemoryService
from zoro.policy.approvals import ApprovalDecision
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry


@pytest_asyncio.fixture
async def mem(tmp_path):
    service = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    yield service
    await service.close()


def registry_for(browser):
    registry = ToolRegistry()
    register_browser_tools(registry, browser)
    return registry


async def approving(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=True)


class Approvals:
    """An approval callback that records every card the runtime asked for."""

    def __init__(self, answer=True, only=None):
        self.asked = []
        self.answer = answer
        self.only = only  # If set: answer with these (old) call IDs instead of the pending one.

    async def __call__(self, pending):
        self.asked.append((pending.call.name, pending.call.id, pending.risk.value))
        call_id = self.only if self.only is not None else pending.call.id
        return ApprovalDecision(call_id=call_id, approved=self.answer)


async def source_run():
    """A real first run: the first time Zoro orders the gift, a person approves each write."""
    browser = FakeBrowser()
    agent = ScriptedAgent(
        [
            Go(CART),
            Click("Add to cart"),
            Type("Gift note", "for Priya"),
            Click("Send order"),
            Done("ordered"),
        ]
    )
    approvals = Approvals()
    state = AgentState(goal="order a gift")
    await AgentRuntime(agent, registry_for(browser), approval=approvals).run(state)
    assert state.status == Status.COMPLETED and len(approvals.asked) == 3
    return state, approvals


async def saved_skill(mem, **extra):
    state, _ = await source_run()
    made = await mem.save_skill(skills.draft_from_run(state), "Order a gift", "", **extra)
    return made, state


async def replay(mem, skill_id, browser, approval, params=None, **kw):
    ready = await mem.skill_for_replay(
        skill_id, params if params is not None else {"text_1": "for Meera"}, **kw
    )
    registry = registry_for(browser)
    provider = SkillReplayProvider(ready, [spec.name for spec in registry.specs()])
    state = AgentState(goal=replay_goal(ready))
    runtime = AgentRuntime(
        provider, registry, config=replay_config(ready, RuntimeConfig()), approval=approval
    )
    await runtime.run(state)
    return state


# ------------------------------------------------------------------ the happy path


async def test_a_replay_does_the_saved_steps_on_the_live_page_and_every_write_asks(mem):
    made, source = await saved_skill(mem)
    browser, approvals = FakeBrowser(), Approvals()
    state = await replay(mem, made["id"], browser, approvals)
    assert state.status == Status.COMPLETED
    assert browser.acted() == [
        ("click", "Add to cart"),
        ("type", "Gift note", "for Meera"),
        ("click", "Send order"),
    ]
    assert browser.url == DONE
    assert [name for name, _, _ in approvals.asked] == [
        "browser.click",
        "browser.type",
        "browser.click",
    ]
    assert {risk for _, _, risk in approvals.asked} == {
        "external_write"
    }  # the registry's, not the skill's
    assert state.completion.verification == "evidence_bound"


async def test_a_replay_uses_no_hosted_model_call(mem):
    made, _ = await saved_skill(mem)
    state = await replay(mem, made["id"], FakeBrowser(), Approvals())
    assert sum(u.model_calls for u in state.usage) == 0
    assert all(u.provider == "skill-replay" and u.cost_usd == 0 for u in state.usage)
    assert state.model_calls == len(state.usage)  # the runtime still counts its decision turns


async def test_nothing_from_the_original_run_is_reused(mem):
    made, source = await saved_skill(mem)
    old_ids = {r.call.id for r in source.tool_calls}
    state = await replay(mem, made["id"], FakeBrowser(), Approvals())
    new_ids = {r.call.id for r in state.tool_calls}
    assert new_ids and not new_ids & old_ids
    stored = json.dumps(await mem.get_skill(made["id"]))
    assert not any(old in stored for old in old_ids)


async def test_the_element_ids_used_are_the_ones_in_the_current_snapshot(mem):
    made, _ = await saved_skill(mem)
    browser = FakeBrowser()
    state = await replay(mem, made["id"], browser, Approvals())
    used = [
        r.call.arguments["element_id"] for r in state.tool_calls if "element_id" in r.call.arguments
    ]
    assert used and all(i.startswith("s") and "e" in i for i in used)
    assert len(set(used)) == len(used)  # a fresh snapshot, so fresh IDs, every time


async def test_it_observes_again_before_a_step_when_the_last_result_was_not_a_page(mem):
    state, _ = await source_run()
    # A procedure that reads text between two clicks must re-observe the page before the click.
    page = state.observations[0].data
    from memory_fixtures import Step, make_state, view

    steps = [
        Step("browser.navigate", {"url": CART}, data=view(CART, ("e1", "button", "Add to cart"))),
        Step("browser.extract_text", {}, data={"text": "x", "total_chars": 1, "next_offset": None}),
        Step(
            "browser.click", {"element_id": "e1"}, data=view(CART, ("e1", "button", "Add to cart"))
        ),
    ]
    draft = skills.draft_from_run(make_state("read then click", steps))
    assert page is not None
    made = await mem.save_skill(draft, "Read then click", "")
    browser = FakeBrowser()
    done = await replay(mem, made["id"], browser, Approvals(), params={})
    assert done.status == Status.COMPLETED
    tools = [r.call.name for r in done.tool_calls]
    assert tools == [
        "browser.navigate",
        "browser.extract_text",
        "browser.get_page_state",
        "browser.click",
    ]


# ------------------------------------------------------------------ writes still ask


async def test_a_denied_write_runs_nothing_and_ends_the_replay(mem):
    made, _ = await saved_skill(mem)
    browser, approvals = FakeBrowser(), Approvals(answer=False)
    state = await replay(mem, made["id"], browser, approvals)
    assert browser.acted() == []  # no write ran
    assert state.status == Status.FAILED
    assert "declined" in state.failures[-1].message or "approval" in state.failures[-1].message
    assert len(approvals.asked) == 1  # it did not go on to the next write


async def test_an_old_approval_for_the_original_runs_call_does_not_approve_anything(mem):
    made, source = await saved_skill(mem)
    old_id = source.tool_calls[1].call.id
    browser = FakeBrowser()
    state = await replay(mem, made["id"], browser, Approvals(only=old_id))
    assert browser.acted() == []
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "approval_mismatch"


async def test_a_skill_cannot_make_a_write_free_the_registry_decides_the_risk(mem):
    made, _ = await saved_skill(mem)
    registry = registry_for(FakeBrowser())
    risks = {spec.name: spec.risk.value for spec in registry.specs()}
    assert risks["browser.click"] == risks["browser.type"] == "external_write"
    stored = await mem.get_skill(made["id"])
    assert "risk" not in json.dumps(stored["plan"])


# ------------------------------------------------------------------ targets are re-checked


@pytest.mark.parametrize(
    "change, why",
    [
        (lambda b: b.pages[CART].remove(("button", "Send order")), "Send order"),  # missing
        (
            lambda b: b.pages[CART].__setitem__(2, ("button", "Send order now")),
            "Send order",  # renamed
        ),
        (lambda b: b.pages[CART].__setitem__(2, ("link", "Send order")), "Send order"),  # role
        (lambda b: b.pages[CART].append(("button", "Send order")), "more than one"),  # ambiguous
    ],
)
async def test_a_missing_changed_or_ambiguous_target_stops_before_that_write(mem, change, why):
    made, _ = await saved_skill(mem)
    browser, approvals = FakeBrowser(), Approvals()
    change(browser)
    state = await replay(mem, made["id"], browser, approvals)
    assert state.status == Status.FAILED and state.failures[-1].code == "model_stopped"
    assert why in state.failures[-1].message
    assert ("click", "Send order") not in browser.acted()
    assert ("click", "Send order now") not in browser.acted()
    assert len(approvals.asked) <= 2  # the write whose target is gone was never even proposed


async def test_a_page_that_is_not_the_one_the_skill_was_saved_on_stops_the_replay(mem):
    made, _ = await saved_skill(mem)
    browser = FakeBrowser()
    browser.pages["https://shop.example.com/other"] = browser.pages[CART]
    browser.transitions[(CART, "Add to cart")] = "https://shop.example.com/other"
    state = await replay(mem, made["id"], browser, Approvals())
    assert state.status == Status.FAILED
    assert "page" in state.failures[-1].message
    assert ("click", "Send order") not in browser.acted()


async def test_a_step_that_fails_ends_the_replay_without_retrying(mem):
    made, _ = await saved_skill(mem)
    browser = FakeBrowser()
    original = browser.click

    async def failing(element_id):
        from zoro.tools.base import ToolError

        raise ToolError("element_not_actionable", "covered")

    browser.click = failing
    approvals = Approvals()
    state = await replay(mem, made["id"], browser, approvals)
    assert state.status == Status.FAILED
    assert "element_not_actionable" in state.failures[-1].message
    assert len(approvals.asked) == 1 and browser.acted() == []
    assert original is not failing


async def test_a_tool_this_session_does_not_have_stops_the_replay(mem):
    made, _ = await saved_skill(mem)
    ready = await mem.skill_for_replay(made["id"], {"text_1": "x"})
    browser = FakeBrowser()
    provider = SkillReplayProvider(ready, ["browser.navigate", "browser.get_page_state"])
    registry = registry_for(browser)
    state = AgentState(goal="x")
    await AgentRuntime(provider, registry, config=replay_config(ready, RuntimeConfig())).run(state)
    assert state.status == Status.FAILED and "browser.click" in state.failures[-1].message


# ------------------------------------------------------------------ parameters


async def test_parameters_are_filled_from_what_the_person_gives_this_time(mem):
    made, _ = await saved_skill(mem)
    browser = FakeBrowser()
    await replay(mem, made["id"], browser, Approvals(), params={"text_1": "a different note"})
    assert ("type", "Gift note", "a different note") in browser.acted()
    assert "a different note" not in json.dumps(await mem.get_skill(made["id"]))


# ------------------------------------------------------------------ edits and versions at replay


async def test_a_replay_uses_the_current_version_and_names_it(mem):
    made, _ = await saved_skill(mem)
    await mem.edit_skill(made["id"], defaults={"text_1": "Happy birthday"})
    ready = await mem.skill_for_replay(made["id"], {})
    assert ready.version == 2 and "v2" in replay_goal(ready)
    browser = FakeBrowser()
    await replay(mem, made["id"], browser, Approvals(), params={})
    assert ("type", "Gift note", "Happy birthday") in browser.acted()


async def test_replay_needs_a_script_that_ends_with_a_cited_finish(mem):
    made, _ = await saved_skill(mem)
    state = await replay(mem, made["id"], FakeBrowser(), Approvals())
    assert state.completion.evidence_call_ids
    assert set(state.completion.evidence_call_ids) <= {r.call.id for r in state.tool_calls}
    assert len(state.completion.evidence_call_ids) <= 8
