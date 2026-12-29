import json
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest
from test_model_credentials import Vault
from test_tools import EchoArgs, EchoResult

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import PROVIDERS, ModelChoice
from zoro.intelligence.generative.secret_scan import scan
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry

# An engine is not a provider adapter; its own approval tests are in test_engines.py.
CHOICES = [f"{s.id}:fixture" for s in PROVIDERS if s.auth_kind not in ("oauth", "engine")] + [
    "openai-responses:fixture",
    "anthropic-messages:fixture",
]


def envelope(adapter, name, args):
    if adapter == "anthropic":
        return {
            "type": "message",
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": "fixture", "name": name, "input": args}],
            "usage": {},
        }
    if adapter == "responses":
        return {
            "status": "completed",
            "output": [{"type": "function_call", "name": name, "arguments": json.dumps(args)}],
            "usage": {},
        }
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
            }
        ]
    }


@pytest.mark.parametrize("model", CHOICES)
@pytest.mark.parametrize("approved", [False, True])
async def test_all_provider_adapters_keep_kernel_approval(model, approved, tmp_path):
    choice = ModelChoice.parse(model, base_url="https://fixture.test/v1")
    vault, effects, approvals = Vault(), [], []
    store = CredentialStore(backend=vault)
    if choice.provider.auth_kind != "none":
        await store.set(choice.credential_id, uuid4().hex)

    async def write(args):
        effects.append(args.text)
        return EchoResult(text=args.text)

    registry = ToolRegistry()
    registry.register(
        Tool("fixture.write", "Write", EchoArgs, EchoResult, ActionRisk.EXTERNAL_WRITE, write)
    )

    async def ask(pending):
        approvals.append(pending.call.id)
        return ApprovalDecision(call_id=pending.call.id, approved=approved)

    def respond(request):
        body = json.loads(request.content)
        context = json.loads(
            body["input"][0]["content"]
            if choice.adapter == "responses"
            else body["messages"][-1]["content"]
        )
        if context.get("observations"):
            name = "finish"
            args = {"result": "done"}
            if approved:
                args["evidence_call_ids"] = [context["observations"][-1]["call_id"]]
        else:
            name = "fixture_write"
            args = {"text": "one"}
        return httpx.Response(200, json=envelope(choice.adapter, name, args))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(choice)
        state = AgentState(goal="write once")
        await AgentRuntime(hub, registry, approval=ask, config=RuntimeConfig()).run(state)
    assert state.status == Status.COMPLETED
    assert effects == (["one"] if approved else [])
    assert len(approvals) == 1 and state.model_calls == 2
    if approved:
        assert state.completion.verification == "evidence_bound"


def test_scan_finds_key_in_every_artifact_and_log_without_printing_it(tmp_path):
    keys = [uuid4().hex for _ in range(3)]
    for index, key in enumerate(keys):
        folder = tmp_path / str(index)
        folder.mkdir()
        (folder / "state.json").write_text(json.dumps({"result": key}))
        (folder / "session.log").write_text("prefix " + key)
    report = scan([tmp_path], keys)
    assert report["matches"] == 6 and report["files"] == 6
    assert all(key not in json.dumps(report) for key in keys)


def test_scan_finds_chunk_boundary_and_filename_keys(tmp_path):
    key = uuid4().hex
    (tmp_path / "out.bin").write_bytes(b"x" * 65525 + key.encode() + b"x" * 100)
    (tmp_path / key).write_text("safe")
    assert scan([tmp_path], [key])["matches"] == 2


def test_benchmark_help_is_available_without_sdk_or_credentials():
    r = subprocess.run(
        [sys.executable, "-m", "zoro.intelligence.generative.benchmark", "--help"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0
    assert "--scan" in r.stdout and "--model" in r.stdout
