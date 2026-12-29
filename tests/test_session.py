"""D15: one resource session for many goals; one approval view for the CLI and the shell."""

import json

import httpx
import pytest

from zoro import approval_view, cli
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.policy.approvals import ApprovalDecision, ApprovalTarget, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.session import open_session, run_goal
from zoro.tools.base import ApprovalDisplay, ToolCall
from zoro.tools.browser.page_state import PageState

CREATE = ToolCall(name="workspace.create", arguments={"path": "a.txt", "content": "x"})
CONSEQUENCE = "Creates one new local file; never replaces an existing file."


class Browser:
    opened = 0

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.open = False
        self.clicks = []

    async def __aenter__(self):
        Browser.opened += 1
        self.open = True
        return self

    async def __aexit__(self, *exc_info):
        self.open = False

    async def click(self, element_id):
        self.clicks.append(element_id)
        return PageState(url="http://local", title="t", text="done")


def scripted_client(monkeypatch, contents):
    sent = []
    client_type = httpx.AsyncClient

    def respond(request):
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": contents.pop(0)}}]})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(**kwargs, transport=httpx.MockTransport(respond)),
    )
    return sent


@pytest.mark.parametrize(
    "display",
    [
        None,
        ApprovalDisplay(fields=(), consequence=CONSEQUENCE),
        ApprovalDisplay(fields=(("Path", "a"), ("Bytes", "1"), ("Preview", "x")), consequence="x"),
        ApprovalDisplay(
            fields=(("Bytes", "1"), ("Path", "a"), ("Preview", "x")), consequence=CONSEQUENCE
        ),
    ],
)
def test_shared_view_refuses_an_invalid_create_display(display):
    with pytest.raises(ValueError):
        approval_view.build(
            PendingApproval(call=CREATE, risk=ActionRisk.LOCAL_WRITE, display=display)
        )


def test_shared_view_of_a_valid_create_display_matches_the_cli_lines():
    fields = (("Path", "a.txt"), ("Bytes", "1"), ("Preview", "x‮"))
    pending = PendingApproval(
        call=CREATE,
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(fields=fields, consequence=CONSEQUENCE),
    )
    view = approval_view.build(pending)
    assert view.call_id == CREATE.id and view.tool == "workspace.create"
    assert view.risk == "local_write" and view.consequence == CONSEQUENCE
    assert view.fields == (("Path", '"a.txt"'), ("Bytes", '"1"'), ("Preview", '"x\\u202e"'))
    detail = (
        '"workspace.create" Path: "a.txt"; Bytes: "1"; Preview: "x\\u202e" '
        f"(risk: local_write; {CONSEQUENCE})"
    )
    assert view.notice == f"Approval required: {detail}."
    assert view.prompt == f"Approve {detail}? [yes/no]: "


def test_shared_view_without_display_names_the_d9_target_and_arguments():
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    target = ApprovalTarget(role="button", name='Close "my" account', origin="https://a.test")
    view = approval_view.build(
        PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE, target=target)
    )
    subject = 'button "Close \\"my\\" account" (element s1e2)'
    assert view.fields == (
        ("Target", subject),
        ("Site", "https://a.test"),
        ("Arguments", '{"element_id": "s1e2"}'),
    )
    assert view.consequence == "it may change the page or send something to this website"
    assert view.prompt == (
        f"Approve browser.click on {subject} at https://a.test "
        '{"element_id": "s1e2"} (external_write)? [yes/no]: '
    )
    # A target whose page origin is unknown says so; it is never guessed or left out.
    no_origin = approval_view.build(
        PendingApproval(
            call=call,
            risk=ActionRisk.EXTERNAL_WRITE,
            target=target.model_copy(update={"origin": None}),
        )
    )
    assert no_origin.fields[1] == ("Site", "site unknown")
    assert f"{subject} at site unknown " in no_origin.prompt
    unknown = approval_view.build(PendingApproval(call=call, risk=ActionRisk.LOCAL_WRITE))
    assert unknown.fields[0] == ("Target", "target unknown")
    assert unknown.consequence == "it may change files on this computer"


async def test_cli_prompt_uses_the_shared_view(monkeypatch):
    def refuse(pending):
        raise ValueError("refused by the shared view")

    monkeypatch.setattr(approval_view, "build", refuse)
    monkeypatch.setattr(cli, "input", lambda _: pytest.fail("must not ask"), raising=False)
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e1"})
    with pytest.raises(ValueError, match="shared view"):
        await cli._prompt_approval(PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE))


async def test_one_session_runs_two_goals_with_one_browser_and_writes_each_state(
    tmp_path, monkeypatch
):
    Browser.opened = 0
    finish = '{"kind":"finish","result":"%s"}'
    sent = scripted_client(monkeypatch, [finish % "one", finish % "two"])
    approvals = []

    async def approve(pending):
        approvals.append(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    async with open_session(
        RuntimeConfig(),
        model="m",
        base_url="http://local/v1",
        api_key="",
        artifact_root=tmp_path,
        headless=True,
        browser_factory=Browser,
        action_format="json_object",
    ) as session:
        states = [AgentState(goal="one"), AgentState(goal="two")]
        for state in states:
            await run_goal(session, state, approve)
        browser = session.browser
        assert browser.open
    assert not browser.open and Browser.opened == 1
    assert browser.kwargs["headless"] is True
    assert len(sent) == 2 and approvals == []
    for state, result in zip(states, ["one", "two"], strict=True):
        assert state.status == Status.COMPLETED and state.final_result == result
        saved = json.loads((tmp_path / state.task_id / "state.json").read_text(encoding="utf-8"))
        assert saved["final_result"] == result and saved["finished_at"]


async def test_session_routes_approval_to_the_given_callback(tmp_path, monkeypatch):
    scripted_client(
        monkeypatch,
        [
            '{"kind":"tool","call":{"name":"browser.click","arguments":{"element_id":"s1e1"}}}',
            '{"kind":"finish","result":"done"}',
        ],
    )
    seen = []

    async def deny(pending):
        seen.append(pending.call.name)
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    async with open_session(
        RuntimeConfig(),
        model="m",
        base_url="http://local/v1",
        api_key="",
        artifact_root=tmp_path,
        headless=False,
        browser_factory=Browser,
        action_format="json_object",
    ) as session:
        state = AgentState(goal="click")
        await run_goal(session, state, deny)
        assert session.browser.clicks == []
    assert seen == ["browser.click"] and state.status == Status.COMPLETED


@pytest.mark.parametrize("limit", [0, 30])
async def test_session_forwards_wait_limit_to_provider(tmp_path, limit):
    async with open_session(
        RuntimeConfig(),
        model="m",
        base_url="http://local",
        api_key="",
        artifact_root=tmp_path,
        headless=True,
        browser_factory=Browser,
        rate_limit_wait_s=limit,
    ) as session:
        assert session.model.rate_limit_wait_s == limit


async def test_cli_enables_rate_limit_retry(tmp_path, monkeypatch):
    import asyncio

    waits, sent = [], []
    client_type = httpx.AsyncClient

    async def sleep(seconds):
        waits.append(seconds)

    def respond(request):
        sent.append(request)
        if len(sent) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"kind":"finish","result":"done"}'}}]}
        )

    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(cli, "PlaywrightBackend", Browser)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(**kwargs, transport=httpx.MockTransport(respond)),
    )
    state = AgentState(goal="test")
    result = await cli._execute(
        state,
        RuntimeConfig(),
        model="test",
        base_url="http://local",
        artifact_root=tmp_path,
        headed=False,
        action_format="json_object",
    )
    assert result == 0 and state.status == Status.COMPLETED
    assert waits == [2] and len(sent) == 2
