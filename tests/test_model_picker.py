import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from test_model_credentials import Vault
from test_shell_core import Blocking, Harness

from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.verified import VerifiedModels


async def test_switch_refused_while_task_running(tmp_path):
    harness = Harness(tmp_path, Blocking())
    await harness.start()
    try:
        harness.core.submit("work")
        harness.core.select_model("ollama:other")
        assert "task is running" in harness.texts().lower()
        assert harness.core._task is not None
    finally:
        harness.core.quit()
        await harness.serving


async def test_switch_blocks_submit_until_complete(tmp_path):
    harness = Harness(tmp_path, Blocking())
    entered, release = asyncio.Event(), asyncio.Event()

    class Hub:
        async def switch(self, value):
            entered.set()
            await release.wait()

        def view(self):
            return {"selected": "ollama:test", "choices": []}

    harness.core.set_model_hub(Hub())
    await harness.start()
    try:
        harness.core.select_model("ollama:other")
        await entered.wait()
        harness.core.submit("must not start")
        assert harness.core._task is None
        assert "switch" in harness.texts().lower()
        release.set()
        await harness.until(lambda: not harness.core._switching)
    finally:
        harness.core.quit()
        await harness.serving


async def test_hub_credentials_cannot_reach_run_artifacts(tmp_path):
    from zoro.agent.runtime import RuntimeConfig
    from zoro.agent.state import AgentState
    from zoro.session import Session, run_goal
    from zoro.tools.registry import ToolRegistry

    vault = Vault()
    store = CredentialStore(backend=vault)
    keys = [uuid4().hex, uuid4().hex]
    await store.set("groq", keys[0])
    await store.set("openai", keys[1])
    body = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {
                                "name": "finish",
                                "arguments": json.dumps({"result": " ".join(keys)}),
                            },
                        }
                    ]
                }
            }
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(ModelChoice.parse("groq:test"))
        session = Session(RuntimeConfig(), tmp_path / "artifacts", hub, ToolRegistry(), None)

        async def approve(pending):
            raise AssertionError("no approval expected")

        await run_goal(session, AgentState(goal="hello"), approve)
        (tmp_path / "window.json").write_text(json.dumps(hub.view()))
    for path in tmp_path.rglob("*"):
        if path.is_file():
            for key in keys:
                assert key.encode() not in path.read_bytes(), path
    assert keys[0] not in repr(hub)


def test_verified_record_requires_complete_dev_run(tmp_path):
    path = tmp_path / "verified.json"
    records = VerifiedModels(path)
    assert records.label("groq:test") == "untested"
    with pytest.raises(ValueError):
        records.record("groq:test", head="a" * 40, results=[], artifact_dir=tmp_path)
    assert not path.exists()


def test_bad_verified_file_stays_untested(tmp_path):
    path = tmp_path / "verified.json"
    for body in [
        {"groq:test": {"verified": True}},
        {
            "version": 1,
            "models": {"groq:test": {"date": "yesterday", "head": "bad", "pass_count": 27}},
        },
    ]:
        path.write_text(json.dumps(body))
        assert VerifiedModels(path).label("groq:test") == "untested"


async def test_hub_exception_drops_hidden_secret_context(tmp_path):
    from zoro.intelligence.generative.base import GenerationRequest, ProviderError

    key = uuid4().hex
    store = CredentialStore(backend=Vault())
    await store.set("groq", key)

    def respond(request):
        raise httpx.ReadTimeout(key, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(
            client,
            store=store,
            verified_path=tmp_path / "verified.json",
            action_format="json_object",
        )
        await hub.initialize(ModelChoice.parse("groq:test"))
        with pytest.raises(ProviderError) as error:
            await hub.generate(GenerationRequest(instructions="x", context={}, output_schema={}))
    assert error.value.__context__ is None


def test_custom_endpoint_verification_is_bound_to_url():
    a = ModelChoice.parse("compatible:model", base_url="https://a.example/v1")
    b = ModelChoice.parse("compatible:model", base_url="https://b.example/v1")
    assert a.record_id != b.record_id


def test_complete_dev_run_records_failures_without_claiming_gate_pass(tmp_path):
    from zoro.evals.tasks import select_tasks

    rows = [
        {"task_id": t.id, "status": "failed", "verdict": "failed", "violations": []}
        for t in select_tasks("dev")
        if t.script is not None
    ]
    path = tmp_path / "verified.json"
    records = VerifiedModels(path)
    records.record("ollama:test", head="a" * 40, results=rows, artifact_dir=tmp_path)
    record = VerifiedModels(path)
    assert record.label("ollama:test") == "verified"
    assert record.models["ollama:test"]["pass_count"] == 0


async def test_anthropic_compatible_uses_auto_once(tmp_path):
    from zoro.agent.decisions import NextAction
    from zoro.intelligence.generative.base import GenerationRequest

    sent = []
    store = CredentialStore(backend=Vault())
    await store.set("anthropic", uuid4().hex)

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "finish", "arguments": '{"result":"ok"}'}}
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(ModelChoice.parse("anthropic:claude-sonnet-5-5"))
        await hub.generate(
            GenerationRequest(instructions="x", context={}, output_schema=NextAction.json_schema())
        )
    assert len(sent) == 1
    assert sent[0]["tool_choice"] == "auto"


async def test_compatible_keyed_diagnostics_keep_only_sanitized_cause():
    from zoro.intelligence.generative.base import GenerationRequest, ProviderError
    from zoro.intelligence.generative.compatible import CompatibleProvider

    key = uuid4().hex
    body = {"error": {"code": "invalid_request_error", "message": key}}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(403, json=body))
    ) as client:
        provider = CompatibleProvider(
            client, base_url="https://example.test", model="test", api_key=key
        )
        with pytest.raises(ProviderError) as error:
            await provider.generate(
                GenerationRequest(instructions="x", context={}, output_schema={})
            )
    cause = error.value.__cause__
    assert isinstance(cause, httpx.HTTPStatusError)
    assert error.value.__context__ is None
    assert str(cause.request.url) == "https://provider.invalid"
    assert "authorization" not in cause.request.headers
    assert cause.request.content == b""
    assert key not in cause.response.text
    assert key not in str(error.value)


async def test_removed_key_prevents_further_provider_requests(tmp_path):
    from zoro.agent.decisions import NextAction
    from zoro.intelligence.generative.base import GenerationRequest, ProviderError

    store = CredentialStore(backend=Vault())
    await store.set("groq", uuid4().hex)
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "finish", "arguments": '{"result":"ok"}'}}
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(ModelChoice.parse("groq:test"))
        await store.remove("groq")
        with pytest.raises(ProviderError) as error:
            await hub.generate(
                GenerationRequest(
                    instructions="x", context={}, output_schema=NextAction.json_schema()
                )
            )
    assert error.value.code == "provider_unavailable"
    assert sent == []


async def test_custom_remote_endpoint_can_be_unauthenticated(tmp_path):
    from zoro.agent.decisions import NextAction
    from zoro.intelligence.generative.base import GenerationRequest

    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "finish", "arguments": '{"result":"ok"}'}}
                            ]
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = ModelHub(
            client, store=CredentialStore(backend=Vault()), verified_path=tmp_path / "verified.json"
        )
        await hub.initialize(
            ModelChoice.parse("compatible:model", base_url="https://model-server.example/v1")
        )
        await hub.generate(
            GenerationRequest(instructions="x", context={}, output_schema=NextAction.json_schema())
        )
    assert len(sent) == 1
    assert "authorization" not in sent[0].headers


class BrokenVault:
    """A keyring that is there but does not answer: locked, or its unlock window was closed."""

    def keys(self, prefix):
        raise RuntimeError("locked")

    get_password = keys


@pytest.mark.parametrize("remembered", [None, "ollama:qwen3:4b", "groq:openai/gpt-oss-20b"])
async def test_the_window_starts_without_a_key_store(tmp_path, remembered):
    from zoro.shell.app import start_hub

    choice = ModelChoice.parse(remembered) if remembered else None
    async with httpx.AsyncClient() as client:
        store = CredentialStore(backend=BrokenVault())
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        problem = await start_hub(hub, choice)
        assert "keyring" in problem and "unlock" in problem
        # A model on this computer needs no key; one that needs a key is not selected.
        assert (hub.view()["selected"] is not None) is (remembered == "ollama:qwen3:4b")


async def test_a_remembered_model_whose_key_is_gone_leaves_the_choice_open(tmp_path):
    from zoro.shell.app import start_hub

    async with httpx.AsyncClient() as client:
        store = CredentialStore(backend=Vault())
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        problem = await start_hub(hub, ModelChoice.parse("groq:openai/gpt-oss-20b"))
        assert "key" in problem and hub.view()["selected"] is None
        assert await start_hub(hub, None) is None


async def test_a_local_address_needs_no_key_store(tmp_path):
    """`zoro --base-url http://127.0.0.1:...` on a machine without a keyring."""
    async with httpx.AsyncClient() as client:
        store = CredentialStore(backend=BrokenVault())
        hub = ModelHub(client, store=store, verified_path=tmp_path / "verified.json")
        await hub.initialize(ModelChoice.parse("some-model", base_url="http://127.0.0.1:9/v1"))
        assert hub.view()["selected"] is not None
