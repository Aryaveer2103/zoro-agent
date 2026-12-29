"""Only the tools a task needs are described (D175); nothing else about them changes."""

import json

import pytest

from zoro.agent.offer import FEW, MORE, OfferedRegistry, groups_for
from zoro.contracts import Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

NAMES = (
    "workspace.read workspace.list workspace.create workspace.edit workspace.organise "
    "workspace.undo web.search web.read browser.navigate browser.get_page_state browser.click "
    "browser.type browser.tab documents.read clipboard.read weather.today"
).split()


class Nothing(Model):
    pass


async def nothing(_: Nothing) -> Nothing:
    return Nothing()


def registry(names=NAMES):
    made = ToolRegistry()
    for name in names:
        risk = ActionRisk.READ if "read" in name else ActionRisk.EXTERNAL_WRITE
        made.register(Tool(name, name, Nothing, Nothing, risk, nothing))
    return made


def shown(goal):
    return {s.name for s in OfferedRegistry(registry(), goal).specs()}


@pytest.mark.parametrize(
    ("goal", "needs"),
    [
        ("What is in my folder?", {"workspace.list"}),
        ("Sort these files by type", {"workspace.list", "workspace.organise"}),
        ("Mark 'Buy milk' as done in todo.txt", {"workspace.read", "workspace.edit"}),
        ("Open http://x.test/a and say when it starts", {"browser.navigate"}),
        ("Go to http://x.test, search for lamp", {"browser.navigate", "browser.type"}),
        ("Is http://x.test/t in time for notes/m.txt?", {"browser.navigate", "workspace.read"}),
        ("Who won the match?", {"web.search"}),
        ("मेरा नोट पढ़ो", {"workspace.read", "web.search"}),
        ("What does weather say?", {"weather.today"}),
    ],
)
def test_the_words_of_a_task_choose_what_is_described_first(goal, needs):
    offered = shown(goal)
    assert needs <= offered and MORE in offered
    assert len(offered) < len(NAMES)


async def test_more_opens_a_group_and_gives_no_permission():
    offered = OfferedRegistry(registry(), "What is in my folder?")
    assert "browser.click" not in {s.name for s in offered.specs()}
    call = ToolCall(name=MORE, arguments={"groups": ["browser", "browser_act"]})
    done = await offered.prepare(call).execute()
    assert "browser.click" in done.now_available and offered.changes == 1
    spec = next(s for s in offered.specs() if s.name == "browser.click")
    assert spec.risk is ActionRisk.EXTERNAL_WRITE
    assert offered.prepare(ToolCall(name="browser.click")).spec.risk is ActionRisk.EXTERNAL_WRITE


async def test_an_unknown_group_is_named_and_a_tool_not_described_still_works():
    offered = OfferedRegistry(registry(), "What is in my folder?")
    with pytest.raises(ToolError, match="Choose from"):
        await offered.prepare(ToolCall(name=MORE, arguments={"groups": ["magic"]})).execute()
    assert offered.prepare(ToolCall(name="clipboard.read")).spec.name == "clipboard.read"
    with pytest.raises(ToolError, match="Unknown tool"):
        offered.prepare(ToolCall(name="nothing.at_all"))


def test_a_small_set_is_shown_whole():
    few = OfferedRegistry(registry(NAMES[:FEW]), "hello")
    assert [s.name for s in few.specs()] == NAMES[:FEW]


def test_no_words_means_reading_files_and_the_web():
    assert groups_for("bonjour") == {"files", "web"}


def test_it_is_much_smaller():
    whole = len(json.dumps([s.model_dump(mode="json") for s in registry().specs()]))
    offered = OfferedRegistry(registry(), "What is in my folder?").specs()
    assert len(json.dumps([s.model_dump(mode="json") for s in offered])) < whole / 2
