import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from workspace_platform import REAL_WORKSPACE

from zoro.agent.context import input_bytes
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability, WorkspaceConfigurationError
from zoro.tools.workspace.contracts import WorkspaceListArgs, WorkspaceReadArgs
from zoro.tools.workspace.tools import WorkspaceAdmissionProvider, register_workspace_tools


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "a", "offset": True},
        {"path": "a", "offset": "1"},
        {"path": "a", "root": "C:/"},
        {"path": "é" * 65},
        {"path": "a", "expected_version": "G" * 64},
    ],
)
def test_strict_workspace_arguments(arguments):
    with pytest.raises(ValidationError):
        WorkspaceReadArgs.model_validate(arguments)


def test_list_has_no_model_configurable_limits():
    with pytest.raises(ValidationError):
        WorkspaceListArgs.model_validate({"path": ".", "limit": 1000})


async def test_other_platform_rejects_grant_before_io(monkeypatch):
    # D127: the platform seam reads sys.platform (it replaced the os.name check).
    path = Path("unused")
    monkeypatch.setattr("sys.platform", "darwin")
    with pytest.raises(WorkspaceConfigurationError, match="unavailable on this platform"):
        await WorkspaceCapability.open(path)


async def test_admission_rejects_oversized_actual_prefix_without_delegating():
    calls = []

    class Provider:
        async def generate(self, request):
            calls.append(request)
            return Generation(data={})

    wrapped = WorkspaceAdmissionProvider(Provider())
    with pytest.raises(ProviderError, match="12,000"):
        await wrapped.generate(
            GenerationRequest(
                instructions="x" * 8000,
                context={"iteration": 1, "observations": []},
                output_schema={},
            )
        )
    assert not calls


async def test_admission_delegates_the_same_request_and_rechecks_new_runs():
    calls = []

    class Provider:
        async def generate(self, request):
            calls.append(request)
            return Generation(data={})

    wrapped = WorkspaceAdmissionProvider(Provider())
    request = GenerationRequest(
        instructions="stable", context={"iteration": 1, "observations": []}, output_schema={}
    )
    await wrapped.generate(request)
    assert calls == [request] and calls[0] is request
    with pytest.raises(ProviderError):
        await wrapped.generate(
            GenerationRequest(
                instructions="x" * 8000,
                context={"iteration": 1, "observations": []},
                output_schema={},
            )
        )
    assert len(calls) == 1


@REAL_WORKSPACE
async def test_closed_capability_is_not_reopened_and_risk_is_registered(tmp_path):
    capability = await WorkspaceCapability.open(tmp_path)
    registry = ToolRegistry()
    register_workspace_tools(registry, capability)
    assert [s.name for s in registry.specs()] == [
        "workspace.read",
        "workspace.list",
        *(["workspace.find"] if sys.platform == "linux" else []),
    ]
    assert all(s.risk.value == "read" for s in registry.specs())
    await capability.aclose()
    with pytest.raises(ToolError) as error:
        await registry.prepare(ToolCall(name="workspace.list")).execute()
    assert error.value.code == "workspace_unavailable"


LIMIT = 7939  # 8,000 before D134 made the citation feedback 61 bytes longer.


async def test_admission_uses_config_and_serialized_evidence_reserve():
    class Provider:
        async def generate(self, request):
            return Generation(data={})

    default = WorkspaceAdmissionProvider(Provider(), RuntimeConfig())
    larger = WorkspaceAdmissionProvider(
        Provider(), RuntimeConfig(max_input_bytes=30000, max_iterations=100)
    )
    assert larger.evidence_reserve_bytes > default.evidence_reserve_bytes
    assert default.prefix_limit_bytes - default.evidence_reserve_bytes == LIMIT
    request = GenerationRequest(instructions="", context={"iteration": 1}, output_schema={})
    request.instructions = "x" * (LIMIT - input_bytes(request))
    await default.generate(request)
    request.instructions += "x"
    with pytest.raises(ProviderError):
        await default.generate(request)
    await larger.generate(request)
    small = WorkspaceAdmissionProvider(Provider(), RuntimeConfig(max_input_bytes=12000))
    with pytest.raises(ProviderError):
        await small.generate(request)


async def test_evidence_reserve_matches_actual_runtime_feedback_serialization():
    requests = []

    class Provider:
        async def generate(self, request):
            requests.append(request)
            return Generation(data={"kind": "finish", "result": "x", "evidence_call_ids": ["x"]})

    provider = Provider()
    await AgentRuntime(provider, ToolRegistry(), config=RuntimeConfig(max_iterations=100)).run(
        AgentState(goal="x")
    )
    feedback = requests[1].context["finish_feedback"]
    expected = len(json.dumps(["f" * 32] * 100).encode()) - len(b"[]")
    expected += len(json.dumps(feedback).encode()) - len(b"null")
    admission = WorkspaceAdmissionProvider(provider, RuntimeConfig(max_iterations=100))
    assert admission.evidence_reserve_bytes == expected


def test_workspace_invalid_arguments_name_fields_without_values():
    class Capability:
        async def read(self, args, call_id):
            raise AssertionError("must not execute")

        list = read

    registry = ToolRegistry()
    register_workspace_tools(registry, Capability())
    with pytest.raises(ToolError) as error:
        registry.prepare(
            ToolCall(
                name="workspace.read",
                arguments={
                    "path": "a",
                    "offset": "PRIVATE_CANARY",
                    "expected_version": "SECRET_CANARY",
                },
            )
        )
    assert error.value.code == "invalid_arguments"
    assert str(error.value) == "Invalid fields: offset, expected_version"
    assert "CANARY" not in str(error.value)


def test_file_tool_instructions_distinguish_versions_from_receipts_and_end_of_file():
    from zoro.tools.workspace.tools import register_workspace_create

    class Offline:
        async def read(self, args, call_id):
            raise AssertionError("the catalog must not open a file")

        list = read

    registry = ToolRegistry()
    register_workspace_tools(registry, Offline())
    register_workspace_create(registry, Offline())
    wording = {item.name: item.description for item in registry.specs()}
    assert "expected_version" in wording["workspace.read"]
    assert "null" in wording["workspace.read"] and "next_offset" in wording["workspace.read"]
    assert "content_sha256" in wording["workspace.create"]
    assert "receipt" in wording["workspace.create"] and "version" in wording["workspace.create"]
