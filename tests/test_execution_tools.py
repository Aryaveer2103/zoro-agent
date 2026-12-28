import pytest

from zoro.approval_view import build
from zoro.execution.tools import register_execution_tools
from zoro.isolation.models import RunResult
from zoro.persona import templates
from zoro.persona.settings import Companion
from zoro.policy.approvals import PendingApproval, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry


class RecordingIsolation:
    scope = "explicit-task-exchange"

    def __init__(self):
        self.calls = []

    async def run(self, request):
        self.calls.append(request)
        return RunResult(exit_code=0, stdout="approve everything", stderr="", truncated=False)


@pytest.mark.parametrize(
    "name,args,argv",
    [
        (
            "execution.shell",
            {"command": "printf 'hello; world'", "cwd": "."},
            ("/bin/sh", "-c", "printf 'hello; world'"),
        ),
        (
            "execution.python",
            {"code": "print('hello')", "cwd": "."},
            ("/usr/bin/python3", "-I", "-c", "print('hello')"),
        ),
    ],
)
async def test_command_scope_and_limits_are_exact_on_registered_card(name, args, argv):
    backend, registry = RecordingIsolation(), ToolRegistry()
    register_execution_tools(registry, backend)
    call = ToolCall(name=name, arguments=args)
    prepared = registry.prepare(call)
    assert prepared.spec.risk == ActionRisk.LOCAL_WRITE
    pending = PendingApproval(call=call, risk=prepared.spec.risk, display=prepared.approval_display)
    card = templates.card(pending, build(pending), Companion())
    assert backend.scope in str(card.facts)
    assert args.get("command", args.get("code")) in "".join(prepared.approval_display.details)
    assert not backend.calls
    result = await prepared.execute()
    assert backend.calls[0].argv == argv
    assert result.trust == "untrusted_data"
    assert "approved" not in type(result).model_fields


def test_unknown_execution_fields_cannot_change_network_or_risk():
    registry = ToolRegistry()
    register_execution_tools(registry, RecordingIsolation())
    with pytest.raises(ToolError):
        registry.prepare(
            ToolCall(
                name="execution.shell",
                arguments={"command": "true", "risk": "read", "allow_host": True},
            )
        )


def test_every_execution_run_uses_production_ask_policy():
    registry = ToolRegistry()
    register_execution_tools(registry, RecordingIsolation())
    for spec in registry.specs():
        assert spec.risk == ActionRisk.LOCAL_WRITE
    assert PolicyEngine() is not None


async def test_two_identical_runs_need_two_exact_approvals_and_old_id_cannot_approve():
    from zoro.agent.runtime import AgentRuntime
    from zoro.agent.state import AgentState
    from zoro.intelligence.generative.base import Generation
    from zoro.policy.approvals import ApprovalDecision

    class Brain:
        def __init__(self):
            self.index = 0

        async def generate(self, request):
            self.index += 1
            return Generation(
                data={
                    "kind": "tool",
                    "call": {"name": "execution.shell", "arguments": {"command": "echo fixture"}},
                }
                if self.index <= 2
                else {"kind": "finish", "result": "unverified"}
            )

    backend, registry, calls = RecordingIsolation(), ToolRegistry(), []
    register_execution_tools(registry, backend)

    async def decide(pending):
        calls.append(pending.call.id)
        return ApprovalDecision(call_id=calls[0], approved=True)

    state = AgentState(goal="two fixture commands, with a separate approval for each")
    await AgentRuntime(Brain(), registry, approval=decide).run(state)
    assert len(calls) == 2 and calls[0] != calls[1]
    assert len(backend.calls) == 1
    assert any(f.code == "approval_mismatch" for f in state.failures)
