import pytest
from pydantic import Field

from zoro.contracts import Model
from zoro.policy.approvals import Outcome, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolCall, ToolError
from zoro.tools.browser.page_state import PageState
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry


class EchoArgs(Model):
    text: str = Field(min_length=1)


class EchoResult(Model):
    text: str


def echo_tool(risk=ActionRisk.READ):
    async def execute(args):
        return EchoResult(text=args.text)

    return Tool("echo", "Echo text", EchoArgs, EchoResult, risk, execute)


def test_registration_and_schema():
    registry = ToolRegistry()
    registry.register(echo_tool())
    assert registry.specs()[0].arguments["properties"]["text"]["type"] == "string"
    with pytest.raises(ValueError, match="already registered"):
        registry.register(echo_tool())


@pytest.mark.parametrize("arguments", [{}, {"text": 7}, {"text": "x", "extra": True}])
async def test_invalid_schema_never_executes(arguments):
    registry = ToolRegistry()
    registry.register(echo_tool())
    with pytest.raises(ToolError) as error:
        registry.prepare(ToolCall(name="echo", arguments=arguments))
    assert error.value.code == "invalid_arguments"


async def test_unknown_and_valid_tool_calls():
    registry = ToolRegistry()
    with pytest.raises(ToolError, match="Unknown tool"):
        registry.prepare(ToolCall(name="missing"))
    registry.register(echo_tool())
    call = registry.prepare(ToolCall(name="echo", arguments={"text": "hello"}))
    assert (await call.execute()).model_dump() == {"text": "hello"}


@pytest.mark.parametrize("risk", list(ActionRisk))
def test_policy_classifies_every_risk(risk):
    outcome = PolicyEngine().evaluate(risk)
    expected = {
        ActionRisk.READ: Outcome.ALLOW,
        ActionRisk.LOCAL_WRITE: Outcome.ASK_USER,
        ActionRisk.EXTERNAL_WRITE: Outcome.ASK_USER,
        ActionRisk.DESTRUCTIVE: Outcome.BLOCK,
        ActionRisk.FINANCIAL: Outcome.BLOCK,
        ActionRisk.SECURITY_SENSITIVE: Outcome.BLOCK,
    }
    assert outcome == expected[risk]


class WaitingBrowser:
    def __init__(self):
        self.waits = []

    async def wait_for_text(self, text, *, gone, timeout_s):
        self.waits.append((text, gone, timeout_s))
        return PageState(url="u", title="t", text=text)


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"text": ""},
        {"text": " \t\n"},
        {"text": "x", "script": "fetch('/write', {method: 'POST'})"},
        {"text": "x" * 201},
        {"text": "x", "until": "changes"},
        {"text": "x", "timeout_s": 0},
        {"text": "x", "timeout_s": 11},
        {"text": "x", "timeout_s": float("inf")},
        {"text": "x", "selector": "#id"},  # No selectors or scripts from the model.
    ],
)
def test_wait_arguments_are_bounded_and_validated_before_execution(arguments):
    browser = WaitingBrowser()
    registry = ToolRegistry()
    register_browser_tools(registry, browser)
    with pytest.raises(ToolError) as error:
        registry.prepare(ToolCall(name="browser.wait_for", arguments=arguments))
    assert error.value.code == "invalid_arguments" and browser.waits == []


async def test_wait_is_a_read_that_maps_until_to_the_backend():
    browser = WaitingBrowser()
    registry = ToolRegistry()
    register_browser_tools(registry, browser)
    call = registry.prepare(ToolCall(name="browser.wait_for", arguments={"text": "Ready"}))
    assert call.spec.risk == ActionRisk.READ
    assert (await call.execute()).text == "Ready"
    arguments = {"text": "Loading", "until": "disappears", "timeout_s": 2}
    await registry.prepare(ToolCall(name="browser.wait_for", arguments=arguments)).execute()
    assert browser.waits == [("Ready", False, 5), ("Loading", True, 2)]
