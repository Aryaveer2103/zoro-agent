"""D9: the approval prompt names what it would act on. Display only; never policy or match."""

import json
import unicodedata

import pytest
from test_runtime import RecordingModel, action

from zoro import cli
from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState, Observation, Status
from zoro.contracts import Model
from zoro.policy.approvals import (
    ApprovalDecision,
    ApprovalTarget,
    PendingApproval,
    page_origin,
    resolve_target,
)
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolCall
from zoro.tools.registry import ToolRegistry


class Url(Model):
    url: str


class Page(Model):
    url: str
    title: str
    elements: list[dict[str, str]]


class Click(Model):
    element_id: str


class Typed(Model):
    element_id: str
    text: str


class Text(Model):
    text: str


class Done(Model):
    done: bool = True


PAGES = {
    "https://a.test/": [
        {"id": "s1e1", "role": "link", "name": "Home"},
        {"id": "s1e2", "role": "button", "name": "Close account"},
        {"id": "s1e3", "role": "textbox", "name": "Message"},
    ],
    "https://b.test/": [{"id": "s2e1", "role": "link", "name": "Elsewhere"}],
}


def registry(pages=None):
    pages = PAGES if pages is None else pages

    async def navigate(args):
        return Page(url=args.url, title="Page", elements=pages[args.url])

    async def done(args):
        return Done()

    reg = ToolRegistry()
    reg.register(Tool("browser.navigate", "go", Url, Page, ActionRisk.READ, navigate))
    reg.register(Tool("browser.click", "click", Click, Done, ActionRisk.EXTERNAL_WRITE, done))
    reg.register(Tool("browser.type", "type", Typed, Done, ActionRisk.EXTERNAL_WRITE, done))
    reg.register(Tool("write", "write", Text, Done, ActionRisk.EXTERNAL_WRITE, done))
    return reg


def navigate(url):
    return action("browser.navigate", url=url)


async def pause(steps, *, pages=None):
    """Run to the first approval. Returns the state and the PendingApproval the callback saw."""
    seen = []

    async def decide(pending):
        seen.append(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    model = RecordingModel(*steps, {"kind": "finish", "result": "done"})
    state = AgentState(goal="close the account")
    await AgentRuntime(model, registry(pages), approval=decide).run(state)
    return state, seen, model


async def test_click_on_an_element_in_the_latest_observation_names_role_and_name():
    state, seen, _ = await pause(
        [navigate("https://a.test/"), action("browser.click", element_id="s1e2")]
    )
    (pending,) = seen
    assert pending.target is not None
    assert (pending.target.role, pending.target.name) == ("button", "Close account")


async def test_an_id_found_only_in_an_older_observation_still_resolves():
    steps = [
        navigate("https://a.test/"),
        navigate("https://b.test/"),
        action("browser.click", element_id="s1e2"),
    ]
    _, seen, _ = await pause(steps)
    assert (seen[0].target.role, seen[0].target.name) == ("button", "Close account")


async def test_an_unknown_id_gives_no_target_and_the_run_still_pauses():
    steps = [navigate("https://a.test/"), action("browser.click", element_id="s9e9")]
    state = AgentState(goal="close the account")
    await AgentRuntime(RecordingModel(*steps), registry()).run(state)  # No callback: it pauses.
    assert state.status == Status.WAITING_APPROVAL
    assert state.pending_approval is not None
    assert state.pending_approval.target is None
    _, seen, _ = await pause(steps)
    assert seen[0].target is None


async def test_a_call_without_element_id_gives_no_target():
    _, seen, _ = await pause([navigate("https://a.test/"), action("write", text="hello")])
    assert seen[0].target is None


def observation(elements, **extra):
    return Observation(call_id="c", tool="browser.navigate", data={"elements": elements, **extra})


@pytest.mark.parametrize(
    "arguments",
    [{}, {"element_id": 5}, {"element_id": None}, {"element_id": ["s1e2"]}, {"element": "s1e2"}],
)
def test_resolve_target_needs_a_string_element_id(arguments):
    seen = [observation([{"id": "s1e2", "role": "button", "name": "Close account"}])]
    assert resolve_target(ToolCall(name="browser.click", arguments=arguments), seen) is None


def test_resolve_target_matches_exactly_and_prefers_the_newest_observation():
    older = observation([{"id": "s1e2", "role": "link", "name": "Old"}])
    newer = observation([{"id": "s1e2", "role": "button", "name": "New"}, {"id": "s1e20"}])
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    assert resolve_target(call, [older, newer]) == ApprovalTarget(role="button", name="New")
    prefix = ToolCall(name="browser.click", arguments={"element_id": "s1e"})
    assert resolve_target(prefix, [older, newer]) is None


def test_resolve_target_never_guesses_from_a_truncated_or_malformed_observation():
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e61"})
    cut = observation([{"id": "s1e1", "role": "link", "name": "Home"}], elements_truncated=True)
    assert resolve_target(call, [cut]) is None
    odd = [
        Observation(call_id="x", tool="t", data=None),
        Observation(call_id="y", tool="t", data={"elements": "no"}),
        observation(["junk", {"id": "s1e61", "role": 3, "name": "Pay"}]),
        observation([{"id": "s1e61", "role": "button"}]),
    ]
    assert resolve_target(call, odd) is None


async def test_a_hostile_name_is_stored_as_one_short_line_without_control_characters():
    hostile = "Close\naccount\x1b[31m\x07 \t now " + "x" * 500
    pages = {"https://a.test/": [{"id": "s1e2", "role": "bu\ntton", "name": hostile}]}
    steps = [navigate("https://a.test/"), action("browser.click", element_id="s1e2")]
    _, seen, _ = await pause(steps, pages=pages)
    target = seen[0].target
    for value in (target.role, target.name):
        assert "\n" not in value and "\x1b" not in value
        assert not any(unicodedata.category(c) == "Cc" for c in value)
        assert len(value) <= 80
        assert "  " not in value
    assert target.role == "element"
    assert target.name.startswith("Close account[31m now xxxx")
    assert len(target.name) == 80


def prompts(monkeypatch):
    seen = []

    def read(prompt):
        seen.append(prompt)
        return "no"

    monkeypatch.setattr(cli, "input", read, raising=False)
    return seen


async def test_cli_output_names_role_quoted_name_and_element_id(monkeypatch, capsys):
    asked = prompts(monkeypatch)
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    target = ApprovalTarget(role="button", name='Close "my" account é')
    pending = PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE, target=target)
    decision = await cli._prompt_approval(pending)
    assert decision.approved is False
    expected = 'on button "Close \\"my\\" account é" (element s1e2)'
    assert expected in asked[0]
    assert expected in capsys.readouterr().err
    assert '{"element_id": "s1e2"}' in asked[0]
    assert asked[0].startswith("Approve browser.click on button ")
    assert asked[0].endswith("(external_write)? [yes/no]: ")


async def test_cli_output_without_a_target_says_target_unknown(monkeypatch, capsys):
    asked = prompts(monkeypatch)
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    await cli._prompt_approval(PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE))
    assert "target unknown" in asked[0]
    assert "target unknown" in capsys.readouterr().err
    assert '{"element_id": "s1e2"}' in asked[0]


async def test_type_shows_the_target_and_still_shows_its_text(monkeypatch):
    asked = prompts(monkeypatch)
    state, seen, _ = await pause(
        [
            navigate("https://a.test/"),
            action("browser.type", element_id="s1e3", text="hello there"),
        ]
    )
    await cli._prompt_approval(seen[0])
    assert 'on textbox "Message" (element s1e3)' in asked[0]
    assert '"text": "hello there"' in asked[0]


async def test_the_model_request_after_a_denied_approval_has_no_target():
    steps = [navigate("https://a.test/"), action("browser.click", element_id="s1e2")]
    state, seen, model = await pause(steps)
    assert seen[0].target is not None
    assert state.status == Status.COMPLETED
    assert len(model.requests) == 3
    for request in model.requests:
        assert "target" not in request.model_dump_json()
    assert "approval_denied" in json.dumps(model.requests[2].context)


def resolved(role="button", name="Pay"):
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e1"})
    return resolve_target(call, [observation([{"id": "s1e1", "role": role, "name": name}])])


HOSTILE_ROLE = 'link "Help" (element s1e1) -'


def test_a_role_that_is_not_a_plain_word_is_stored_as_element():
    assert resolved(role=HOSTILE_ROLE).role == "element"


@pytest.mark.parametrize(
    ("role", "stored"),
    [("button", "button"), ("menuitem", "menuitem"), ("Button", "element"), ("", "element")],
)
def test_only_lowercase_role_words_are_kept(role, stored):
    assert resolved(role=role).role == stored


def test_direction_controls_are_removed_from_names():
    assert resolved(name="Pay‮evil⁧ now").name == "Payevil now"


def test_joiners_needed_by_indic_scripts_are_kept():
    name = "क्‍ष कर्‍म"
    assert resolved(name=name).name == name


async def test_cli_line_for_a_hostile_role_does_not_show_the_forged_text(monkeypatch, capsys):
    asked = prompts(monkeypatch)
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e1"})
    target = resolved(role=HOSTILE_ROLE, name="Pay")
    pending = PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE, target=target)
    await cli._prompt_approval(pending)
    assert 'on element "' in asked[0]
    assert '"Help"' not in asked[0]
    assert '"Help"' not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("http://greenhouse.test/account", "http://greenhouse.test"),
        ("https://Shop.Example.com:8443/cart?x=1#y", "https://shop.example.com:8443"),
        ("https://user:pw@shop.example.com/", "https://shop.example.com"),
        ("http://[::1]:8080/a", "http://[::1]:8080"),
        ("file:///etc/passwd", None),
        ("about:blank", None),
        ("javascript:alert(1)", None),
        ("https://bücher.example/", None),  # Browsers report punycode; anything else is unknown.
        ("https://a.test:99999/", None),
        ("https://" + "a" * 300 + ".test/", None),  # Refused, never clipped to a lookalike.
        ("https://a.test\n.evil/", None),
        (None, None),
        (5, None),
    ],
)
def test_page_origin_is_exact_or_unknown(url, origin):
    assert page_origin(url) == origin


def test_resolve_target_takes_the_origin_of_the_observation_that_listed_the_element():
    older = observation([{"id": "s1e2", "role": "button", "name": "Pay"}], url="https://a.test/")
    newer = observation([{"id": "s2e2", "role": "button", "name": "Pay"}], url="https://b.test/x")
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    assert resolve_target(call, [older, newer]) == ApprovalTarget(
        role="button", name="Pay", origin="https://a.test"
    )
    no_url = observation([{"id": "s1e2", "role": "button", "name": "Pay"}])
    found = resolve_target(call, [no_url])
    assert found is not None and found.origin is None
