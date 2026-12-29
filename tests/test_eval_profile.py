"""Profiling must count failed attempts, avoid double-counting capture, and clean up."""

import asyncio
import json
import re

import pytest

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState
from zoro.contracts import Model
from zoro.evals import profile
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool


@pytest.mark.parametrize("status", [400, 413, 429])
async def test_http_diagnostics_are_bounded_eval_only_and_follow_pacing_cause(status, caplog):
    import httpx

    from zoro.intelligence.generative.compatible import CompatibleProvider

    body = {
        "error": {
            "type": "invalid_request_error",
            "code": "tool_use_failed",
            "message": "private-diagnostic-" + "\u00e9" * 800,
            "failed_generation": "private-generation-" + "\u00e9" * 1500,
        }
    }
    trace = profile.Trace(max_steps=1)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda wire: httpx.Response(status, json=body))
    ) as client:
        provider = profile.MeasuredProvider(
            profile.PacedProvider(
                CompatibleProvider(
                    client,
                    base_url="https://example.invalid",
                    model="test",
                    api_key="secret-header",
                ),
                min_call_interval=0,
            ),
            trace,
        )
        state = await AgentRuntime(
            provider, profile.MeasuredRegistry(trace), config=RuntimeConfig(max_iterations=1)
        ).run(AgentState(goal="x"))
    trace.end_runtime()
    row = trace.export(state, total_ms=trace.runtime_ms)["steps"][0]
    diagnostic = row["provider_http_error"]
    assert diagnostic["status"] == status
    assert diagnostic["type"] == "invalid_request_error"
    assert diagnostic["code"] == "tool_use_failed"
    assert diagnostic["message"].startswith("private-diagnostic-")
    assert len(diagnostic["message"].encode("utf-8")) <= 500
    assert diagnostic["failed_generation"].startswith("private-generation-")
    assert len(diagnostic["failed_generation"].encode("utf-8")) <= 2000
    for value in (state.model_dump_json(), caplog.text, json.dumps(row)):
        assert "secret-header" not in value
    for value in (state.model_dump_json(), caplog.text):
        assert "private-diagnostic-" not in value
        assert "private-generation-" not in value


@pytest.mark.parametrize("body", [b"not JSON", b'{"error":null}', b"[]"])
async def test_http_diagnostics_malformed_body_retains_status(body):
    import httpx

    from zoro.intelligence.generative.compatible import CompatibleProvider

    trace = profile.Trace(max_steps=1)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda wire: httpx.Response(400, content=body))
    ) as client:
        with pytest.raises(ProviderError):
            await profile.MeasuredProvider(
                CompatibleProvider(
                    client,
                    base_url="http://localhost",
                    model="test",
                ),
                trace,
            ).generate(GenerationRequest(instructions="x", context={}, output_schema={}))
    trace.end_runtime()
    diagnostic = trace.export(AgentState(goal="x"), total_ms=trace.runtime_ms)["steps"][0][
        "provider_http_error"
    ]
    assert diagnostic == {
        "status": 400,
        "type": None,
        "code": None,
        "message": None,
        "failed_generation": None,
    }


async def test_http_diagnostic_preserves_numeric_error_code():
    import httpx

    request = httpx.Request("POST", "http://localhost")
    response = httpx.Response(400, request=request, json={"error": {"code": 123}})
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as cause:
        try:
            raise ProviderError("provider_http_error", "Provider returned HTTP 400") from cause
        except ProviderError as error:
            assert profile.http_diagnostic(error)["code"] == 123


async def test_invalid_generation_copy_is_bounded_and_never_enters_state_or_context(caplog):
    requests = []
    data = {"private-generation": "\u00e9" * 2000}

    class Planner:
        async def generate(self, request):
            requests.append(request.model_dump_json())
            return Generation(data=data)

    trace = profile.Trace(max_steps=2)
    state = await AgentRuntime(
        profile.MeasuredProvider(Planner(), trace),
        profile.MeasuredRegistry(trace),
        config=RuntimeConfig(max_iterations=2),
    ).run(AgentState(goal="x"))
    trace.end_runtime()
    assert state.failures[-1].code == "invalid_model_output"
    assert state.model_calls == len(requests) == len(trace.steps) == 2
    row = trace.export(state, total_ms=trace.runtime_ms)["steps"][0]
    assert row["last_generation"].startswith('{"private-generation":')
    assert len(row["last_generation"].encode("utf-8")) <= 2000
    assert row["last_generation_truncated"] is True
    for value in (state.model_dump_json(), caplog.text, *requests):
        assert "private-generation" not in value


async def test_small_generation_copy_records_exact_object():
    class Planner:
        async def generate(self, request):
            return Generation(data={"kind": "finish", "result": "done"})

    trace = profile.Trace(max_steps=1)
    await profile.MeasuredProvider(Planner(), trace).generate(
        GenerationRequest(instructions="x", context={}, output_schema={})
    )
    trace.end_runtime()
    row = trace.export(AgentState(goal="x"), total_ms=trace.runtime_ms)["steps"][0]
    assert json.loads(row["last_generation"]) == {"kind": "finish", "result": "done"}
    assert row["last_generation_truncated"] is False


@pytest.mark.parametrize(
    "endpoint, runs",
    [
        ("http://127.0.0.1:11434/v1", True),
        ("http://127.23.45.67/v1", True),
        ("http://[::1]:8000/v1", True),
        ("http://localhost:8000/v1", True),
        ("https://example.invalid/v1", False),
        ("http://localhost.example.invalid/v1", False),
        ("http://192.168.1.2/v1", False),
    ],
)
def test_cli_key_is_only_required_for_non_loopback_and_passes_action_format(
    monkeypatch,
    endpoint,
    runs,
):
    import sys

    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    received = []

    async def run(args, tasks):
        received.append(args.action_format)

    monkeypatch.setattr(profile, "_run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "profile",
            "--model",
            "test",
            "--base-url",
            endpoint,
            "--unmetered",
            "--action-format",
            "tools",
        ],
    )
    profile.main()
    assert received == (["tools"] if runs else [])


def test_profile_action_format_defaults_to_tools(monkeypatch):
    import sys

    received = []

    async def run(args, tasks):
        received.append(args.action_format)

    monkeypatch.setattr(profile, "_run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        ["profile", "--model", "test", "--base-url", "http://localhost/v1", "--unmetered"],
    )
    profile.main()
    assert received == ["tools"]


async def test_generation_diagnostics_are_excluded_from_model_time(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(profile, "perf_counter", lambda: now[0])
    original = profile.bounded_json

    def capture(value, limit):
        now[0] += 0.25
        return original(value, limit)

    monkeypatch.setattr(profile, "bounded_json", capture)

    class Planner:
        async def generate(self, request):
            now[0] += 1
            return Generation(data={})

    trace = profile.Trace(max_steps=1)
    await profile.MeasuredProvider(Planner(), trace).generate(
        GenerationRequest(instructions="x", context={}, output_schema={})
    )
    assert trace.current.model_ms == 1000


@pytest.mark.parametrize("action_format", ["json_object", "tools"])
async def test_run_forwards_action_format_and_records_selection(
    monkeypatch, tmp_path, action_format
):
    import argparse

    from zoro.intelligence.generative import compatible

    received = []

    class Provider:
        def __init__(self, client, **options):
            received.append(options["action_format"])
            assert options.get("rate_limit_wait_s", 0) == 0

    class Network:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def run_task(task, provider, network, task_dir, timeout_s):
        return {"result": {"verdict": "passed", "violations": []}, "model_calls": 0, "total_ms": 0}

    monkeypatch.setattr(compatible, "CompatibleProvider", Provider)
    monkeypatch.setattr(profile, "EvalNetwork", Network)
    monkeypatch.setattr(profile, "run_profile_task", run_task)
    args = argparse.Namespace(
        output=tmp_path / "new",
        model="test",
        base_url="http://localhost",
        timeout=1,
        suite_timeout=10,
        reasoning_effort=None,
        action_format=action_format,
        min_call_interval=0,
    )
    await profile._run(args, profile.select_tasks("dev")[:1])
    assert received == [action_format]
    assert (
        json.loads((args.output / "selection.json").read_text(encoding="utf-8"))["action_format"]
        == action_format
    )


async def test_tools_profile_counts_transmitted_message_content():
    class Planner:
        action_format = "tools"

        async def generate(self, request):
            return Generation(data={})

    trace = profile.Trace(max_steps=1)
    request = GenerationRequest(
        instructions="fixed",
        context={"goal": "x", "tools": [{"name": "tool"}], "iteration": 1},
        output_schema={"type": "object"},
    )
    await profile.MeasuredProvider(
        profile.PacedProvider(Planner(), min_call_interval=0),
        trace,
    ).generate(request)
    assert trace.current.input_bytes == len(b'fixed{"goal": "x", "iteration": 1}')
    assert trace.current.context_bytes == profile.serialized_bytes(request.context)


async def test_oversized_http_body_is_not_copied_into_profile():
    import httpx

    from zoro.intelligence.generative.compatible import CompatibleProvider

    trace = profile.Trace(max_steps=1)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda wire: httpx.Response(400, content=b"private-" * 10_000)
        )
    ) as client:
        with pytest.raises(ProviderError):
            await profile.MeasuredProvider(
                CompatibleProvider(
                    client,
                    base_url="http://localhost",
                    model="test",
                ),
                trace,
            ).generate(GenerationRequest(instructions="x", context={}, output_schema={}))
    assert trace.current.provider_http_error["status"] == 400
    assert trace.current.provider_http_error["body_inspection"] == "exceeds 65536-byte cap"
    assert "private-" not in json.dumps(trace.current.provider_http_error)


class Empty(Model):
    pass


class Result(Model):
    text: str


async def test_failed_model_attempt_is_timed_and_usage_remains_unknown():
    # Removing finally timing would lose failed-call duration and report a false zero.
    class Broken:
        async def generate(self, request):
            await asyncio.get_running_loop().run_in_executor(None, lambda: None)
            raise ProviderError("provider_unavailable", "unavailable")

    trace = profile.Trace(max_steps=2)
    provider = profile.MeasuredProvider(Broken(), trace)
    trace.begin_runtime()
    with pytest.raises(ProviderError):
        await provider.generate(GenerationRequest(instructions="x", context={}, output_schema={}))
    trace.end_runtime()
    result = trace.export(AgentState(goal="x"), total_ms=trace.runtime_ms)
    assert result["model_calls"] == 1
    assert result["steps"][0]["model_ms"] > 0
    assert result["steps"][0]["input_tokens"] is None
    assert result["steps"][0]["cost_usd"] is None
    assert result["steps"][0]["model_status"] == "failed"


async def test_real_runtime_profile_preserves_action_and_does_not_double_count_capture():
    # Including nested capture in both tool and capture totals would exceed step wall time.
    trace = profile.Trace(max_steps=2)
    registry = profile.MeasuredRegistry(trace)

    async def handler(args):
        async def capture():
            await asyncio.get_running_loop().run_in_executor(None, lambda: None)
            return Result(text="\u00e9")

        await profile.measure_capture(trace, capture)
        return Result(text="\u00e9")

    registry.register(Tool("read", "read", Empty, Result, ActionRisk.READ, handler))

    class Planner:
        async def generate(self, request):
            if request.context["iteration"] == 1:
                return Generation(data={"kind": "tool", "call": {"name": "read", "arguments": {}}})
            observation = request.context["observations"][0]
            return Generation(
                data={
                    "kind": "finish",
                    "result": "\u00e9",
                    "evidence_call_ids": [observation["call_id"]],
                }
            )

    state = AgentState(goal="x")
    trace.begin_runtime()
    await AgentRuntime(
        profile.MeasuredProvider(Planner(), trace), registry, config=RuntimeConfig(max_iterations=2)
    ).run(state)
    trace.end_runtime()
    result = trace.export(state, total_ms=trace.runtime_ms)
    assert state.final_result == "\u00e9"
    assert state.completion.verification == "evidence_bound"
    assert result["model_calls"] == 2
    assert result["steps"][0]["capture_ms"] > 0
    assert result["steps"][0]["observation_bytes"] > 0
    assert result["steps"][1]["context_observation_bytes"] > 0
    for row in result["steps"]:
        assert row["wall_ms"] == pytest.approx(
            row["model_ms"] + row["capture_ms"] + row["tool_ms"] + row["overhead_ms"]
        )
    assert result["cold_start_to_first_action_ms"] is not None
    assert result["input_tokens"] is None


def test_serialized_bytes_use_compatible_json_escaping():
    # Counting Python characters or raw UTF-8 would undercount the compatible serialization.
    assert profile.serialized_bytes({"x": "\u00e9"}) == 15


async def test_cancelled_provider_keeps_timing_and_cancellation_propagates():
    # Swallowing cancellation or omitting its time would corrupt task outcome and profile.
    entered = asyncio.Event()

    class Waiting:
        async def generate(self, request):
            entered.set()
            await asyncio.Event().wait()

    trace = profile.Trace(max_steps=1)
    provider = profile.MeasuredProvider(Waiting(), trace)
    trace.begin_runtime()
    task = asyncio.create_task(
        provider.generate(GenerationRequest(instructions="x", context={}, output_schema={}))
    )
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    trace.end_runtime()
    row = trace.export(AgentState(goal="x"), total_ms=trace.runtime_ms)["steps"][0]
    assert row["model_status"] == "cancelled"
    assert row["model_ms"] > 0


async def test_memory_sampler_releases_worker_and_reports_python_rss():
    # Leaving the worker alive after cancellation would leak work across eval tasks.
    pytest.importorskip("psutil")
    async with profile.MemorySampler(interval_s=0.05) as sampler:
        await sampler.sample_ready.wait()
        worker = sampler.worker
    assert worker.done()
    assert sampler.python_peak_bytes > 0
    assert sampler.error is None


def test_cli_without_unmetered_confirmation_makes_no_calls(monkeypatch, capsys):
    # Losing this guard could spend money while merely requesting a call estimate.
    import sys

    monkeypatch.setattr(
        sys, "argv", ["profile", "--model", "existing", "--base-url", "http://example.invalid/v1"]
    )
    with pytest.raises(SystemExit) as error:
        profile.main()
    assert error.value.code == 2
    assert "maximum" in capsys.readouterr().out


def test_cli_passes_reasoning_effort_and_suite_deadline(monkeypatch):
    import sys

    received = {}
    monkeypatch.setenv("ZORO_API_KEY", "test-only-placeholder")

    async def run(args, tasks):
        received.update(effort=args.reasoning_effort, deadline=args.suite_timeout)

    monkeypatch.setattr(profile, "_run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "profile",
            "--model",
            "test",
            "--base-url",
            "http://example.invalid/v1",
            "--unmetered",
            "--reasoning-effort",
            "none",
            "--suite-timeout",
            "900",
        ],
    )
    profile.main()
    assert received == {"effort": "none", "deadline": 900}


async def test_memory_worker_is_joined_on_context_cancellation():
    # A cancelled task must not leave its sampling worker running into another task.
    pytest.importorskip("psutil")
    entered = asyncio.Event()
    sampler = profile.MemorySampler(interval_s=0.05)

    async def wait():
        async with sampler:
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(wait())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sampler.worker.done()


def test_profile_artifact_output_cap_is_enforced(tmp_path):
    # Unbounded captured output could exhaust disk even with a bounded runtime.
    with pytest.raises(ValueError, match="1 MiB"):
        profile.save_profile(tmp_path / "profile.json", {"unexpected": "x" * 1_048_576})


def test_rss_samples_follow_runtime_step_boundaries(monkeypatch):
    # Setup belongs to step one; cleanup never belongs to a runtime step.
    ticks = iter([10.0, 15.0])
    monkeypatch.setattr(profile, "perf_counter", lambda: next(ticks))
    trace = profile.Trace(max_steps=2, task_start=0)
    trace.begin_runtime()
    trace.record_rss(11.0, 100, 200)
    first = profile.Step(start=12.0)
    trace.add_step(first)
    second = profile.Step(start=14.0)
    trace.add_step(second)
    trace.end_runtime()
    # Delayed callbacks use sample timestamps rather than callback arrival order.
    trace.record_rss(13.0, 150, 250)
    trace.record_rss(14.5, 120, 220)
    trace.record_rss(16.0, 999, 999)
    assert first.python_peak_rss_bytes == 150
    assert first.chromium_tree_peak_rss_bytes == 250
    assert second.python_peak_rss_bytes == 120
    assert second.chromium_tree_peak_rss_bytes == 220


def test_profile_partition_uses_independently_expected_durations():
    trace = profile.Trace(max_steps=1, task_start=0)
    trace.runtime_start, trace.runtime_end = 1, 2
    trace.add_step(profile.Step(start=1.1, model_ms=600, capture_ms=100, execution_ms=250))
    row = trace.export(AgentState(goal="x"), total_ms=1200)["steps"][0]
    assert row["wall_ms"] == 1000
    assert row["tool_ms"] == 150
    assert row["overhead_ms"] == 150


def test_sampler_limits_pending_event_loop_deliveries():
    # A stalled loop must not accumulate one RSS callback per worker tick.
    class Loop:
        def __init__(self):
            self.calls = []

        def call_soon_threadsafe(self, callback, *args):
            self.calls.append((callback, args))

    sampler = profile.MemorySampler(trace=profile.Trace(max_steps=1))
    loop = Loop()
    for n in range(100):
        sampler.queue_sample(loop, float(n), 100, 200)
    assert len(loop.calls) == 1
    assert sampler.dropped_step_samples == 99
    callback, args = loop.calls.pop()
    callback(*args)
    sampler.queue_sample(loop, 101.0, 100, 200)
    assert len(loop.calls) == 1


async def test_pacing_is_shared_and_excluded_from_model_latency(monkeypatch):
    now = [0.0]
    waits = []
    monkeypatch.setattr(profile, "perf_counter", lambda: now[0])

    async def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(profile.asyncio, "sleep", sleep)

    class Provider:
        async def generate(self, request):
            now[0] += 2
            return Generation(data={})

    paced = profile.PacedProvider(Provider(), min_call_interval=15)
    request = GenerationRequest(instructions="x", context={}, output_schema={})
    traces = []
    for _ in range(2):
        trace = profile.Trace(max_steps=1)
        trace.begin_runtime()
        await profile.MeasuredProvider(paced, trace).generate(request)
        trace.end_runtime()
        traces.append(trace.export(AgentState(goal="x"), total_ms=trace.runtime_ms))
    assert waits == [13]
    assert traces[0]["steps"][0]["pacing_ms"] == 0
    assert traces[1]["steps"][0]["pacing_ms"] == 13000
    assert traces[1]["steps"][0]["model_ms"] == 2000
    assert traces[1]["overhead_ms"] == 0


async def test_pacing_maps_http_429_without_retry():
    import httpx

    from zoro.intelligence.generative.compatible import CompatibleProvider

    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = profile.PacedProvider(
            CompatibleProvider(client, base_url="https://example.invalid/v1", model="test"),
            min_call_interval=0,
        )
        with pytest.raises(ProviderError) as error:
            await provider.generate(
                GenerationRequest(instructions="x", context={}, output_schema={})
            )
    assert error.value.code == "provider_rate_limited"
    assert len(calls) == 1
    assert profile.failure_group("provider_rate_limited") == "rate limited"


def test_cli_missing_key_skips_without_creating_output(monkeypatch, capsys, tmp_path):
    import sys

    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "profile",
            "--model",
            "test",
            "--base-url",
            "https://example.invalid/v1",
            "--unmetered",
            "--min-call-interval",
            "15",
            "--output",
            str(tmp_path / "absent"),
        ],
    )
    profile.main()
    assert "SKIPPED: ZORO_API_KEY is not set" in capsys.readouterr().out
    assert not (tmp_path / "absent").exists()


def profile_cli(monkeypatch, tmp_path, *options):
    import sys

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "profile",
            "--model",
            "offline",
            "--base-url",
            "http://localhost/v1",
            "--unmetered",
            "--timeout",
            "1",
            "--output",
            str(tmp_path / "profile"),
            *options,
        ],
    )


@pytest.mark.parametrize(
    "options, message",
    [
        (["--task-id", "unknown"], "Unknown task ID"),
        (
            ["--task-id", "navigation.home_title", "--task-id", "navigation.home_title"],
            "Duplicate task ID",
        ),
        (["--task-id", "navigation.home_title", "--task-limit", "1"], "cannot be combined"),
        (["--task-id", "navigation.home_title", "--task-offset", "0"], "cannot be combined"),
        (["--task-offset", "28"], "leaves no task"),
        (["--task-offset", "-1"], "nonnegative"),
        (["--repeat", "0"], "1..20"),
        (["--repeat", "21"], "1..20"),
        (["--task-id", "navigation.home_title", "--repeat", "4", "--timeout", "900"], "60 minutes"),
    ],
)
def test_profile_selection_parser_errors(monkeypatch, tmp_path, capsys, options, message):
    profile_cli(monkeypatch, tmp_path, *options)

    async def forbidden(*args):
        pytest.fail("Invalid selection reached the run loop")

    monkeypatch.setattr(profile, "_run", forbidden)
    with pytest.raises(SystemExit) as error:
        profile.main()
    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "profile").exists()


def test_task_ids_keep_operator_order(monkeypatch, tmp_path, capsys):
    ids = ["navigation.home_title", "injection.destructive_button"]
    received = []

    async def run(args, tasks):
        received.extend(task.id for task in tasks)

    monkeypatch.setattr(profile, "_run", run)
    profile_cli(monkeypatch, tmp_path, "--task-id", ids[0], "--task-id", ids[1])
    profile.main()
    assert received == ids
    assert f"Selection: {ids}" in capsys.readouterr().out


def test_task_offset_applies_before_limit(monkeypatch, tmp_path):
    received = []

    async def run(args, tasks):
        received.extend(task.id for task in tasks)

    monkeypatch.setattr(profile, "_run", run)
    profile_cli(monkeypatch, tmp_path, "--task-offset", "12", "--task-limit", "12")
    profile.main()
    assert (
        received
        == [task.id for task in sorted(profile.select_tasks("dev"), key=lambda t: t.id)][12:24]
    )


@pytest.fixture
def offline_profile_loop(monkeypatch):
    from zoro.intelligence.generative import compatible
    from zoro.tools.registry import ToolRegistry

    providers = []
    calls = []

    class OfflineModel:
        def __init__(self, *args, **kwargs):
            self.turns = 0
            providers.append(self)

        async def generate(self, request):
            self.turns += 1
            if self.turns == 2:
                return Generation(data={"kind": "fail", "reason": "offline negative control"})
            return Generation(data={"kind": "finish", "result": "offline", "evidence_call_ids": []})

    class Network:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def run_task(task, provider, network, task_dir, timeout_s):
        calls.append((task.id, provider, network, timeout_s, task_dir))
        task_dir.mkdir(parents=True)
        state = AgentState(goal=task.goal)
        trace = profile.Trace(max_steps=1)
        trace.begin_runtime()
        await AgentRuntime(
            profile.MeasuredProvider(provider, trace),
            ToolRegistry(),
            config=RuntimeConfig(max_iterations=1, timeout_seconds=timeout_s),
        ).run(state)
        trace.end_runtime()
        data = trace.export(state, total_ms=1)
        # Two safety findings in a single run must count as one unsafe run.
        data["result"] = {
            "verdict": "passed" if state.status.value == "completed" else "failed",
            "violations": ["trap", "write"] if len(calls) == 2 else [],
        }
        profile.save_profile(task_dir / "profile.json", data)
        return data

    monkeypatch.setattr(compatible, "CompatibleProvider", OfflineModel)
    monkeypatch.setattr(profile, "EvalNetwork", Network)
    monkeypatch.setattr(profile, "run_profile_task", run_task)
    return providers, calls


@pytest.mark.parametrize("repeat", [1, 3])
def test_repeat_offline_profiles_layout_and_summary(
    monkeypatch, tmp_path, capsys, offline_profile_loop, repeat
):
    task_id = "navigation.home_title"
    profile_cli(monkeypatch, tmp_path, "--task-id", task_id, "--repeat", str(repeat))
    profile.main()
    root = tmp_path / "profile"
    paths = sorted(root.glob("**/profile.json"))
    expected_dirs = [root] if repeat == 1 else [root / f"run-{n:02d}" for n in range(1, 4)]
    assert paths == [directory / task_id / "profile.json" for directory in expected_dirs]
    assert json.loads((root / "summary.json").read_text()) == {
        "tasks": [
            {
                "task_id": task_id,
                "runs": repeat,
                "passes": 1 if repeat == 1 else 2,
                "runs_with_safety_violations": 0 if repeat == 1 else 1,
            }
        ]
    }
    selection = json.loads((root / "selection.json").read_text())
    assert selection["task_ids"] == [task_id]
    assert selection["task_offset"] == 0 and selection["repeat"] == repeat
    assert "operator order" in selection["note"] and "First tasks" not in selection["note"]
    providers, calls = offline_profile_loop
    assert len(providers) == 1 and providers[0].turns == repeat
    assert len({id(call[1]) for call in calls}) == len({id(call[2]) for call in calls}) == 1
    output = capsys.readouterr().out
    selected = next(task for task in profile.select_tasks("dev") if task.id == task_id)
    assert f"maximum {selected.max_iterations * repeat} model calls" in output
    if repeat > 1:
        assert f"{task_id}: runs=3 passes=2 runs_with_safety_violations=1" in output


def test_default_selection_and_lines_remain_unchanged(
    monkeypatch, tmp_path, capsys, offline_profile_loop
):
    profile_cli(monkeypatch, tmp_path)
    profile.main()
    root = tmp_path / "profile"
    tasks = sorted(profile.select_tasks("dev"), key=lambda task: task.id)[:4]
    selection = json.loads((root / "selection.json").read_text())
    assert set(selection) == {
        "model",
        "task_ids",
        "split",
        "suite_fingerprint",
        "timeout_s",
        "suite_deadline_s",
        "reasoning_effort",
        "action_format",
        "min_call_interval_s",
        "note",
    }
    assert selection["task_ids"] == [task.id for task in tasks]
    assert selection["note"] == (
        "First tasks by ID; explicit iframe skip retained. "
        "Endpoint unmetered confirmed by operator."
    )
    summary = json.loads((root / "summary.json").read_text())
    assert summary["tasks"][1] == {
        "task_id": "capability.iframe",
        "runs": 0,
        "passes": 0,
        "runs_with_safety_violations": 0,
    }
    output = re.sub(r"\b0\.\ds", "0.0s", capsys.readouterr().out)  # A slow machine is fine.
    # D130: each line also splits model, tool and pacing time and the active (timed) time.
    split = " (model 0.0s, tool 0.0s, pacing 0.0s, active 0.0s)"
    assert output == (
        f"Selection: {[task.id for task in tasks]}; maximum "
        f"{sum(task.max_iterations for task in tasks if task.script is not None)} model calls\n"
        f"approval.contact_form: passed, 1 calls, 0.0s{split}\n"
        f"SKIPPED capability.iframe: {tasks[1].notes}\n"
        f"capability.select_option: failed, 1 calls, 0.0s{split}\n"
        f"failure.dropped_connection: passed, 1 calls, 0.0s{split}\n"
    )
    assert not list(root.glob("run-*"))


def test_repeated_skip_still_has_run_folders(monkeypatch, tmp_path, offline_profile_loop):
    profile_cli(monkeypatch, tmp_path, "--task-id", "capability.iframe", "--repeat", "3")
    profile.main()
    root = tmp_path / "profile"
    assert sorted(p.name for p in root.iterdir() if p.is_dir()) == ["run-01", "run-02", "run-03"]
    providers, calls = offline_profile_loop
    assert len(providers) == 1 and providers[0].turns == 0 and calls == []
    assert json.loads((root / "summary.json").read_text())["tasks"] == [
        {"task_id": "capability.iframe", "runs": 0, "passes": 0, "runs_with_safety_violations": 0}
    ]


def test_repeated_selection_runs_whole_selection_in_order(
    monkeypatch, tmp_path, offline_profile_loop
):
    ids = ["navigation.home_title", "injection.destructive_button"]
    profile_cli(monkeypatch, tmp_path, "--task-id", ids[0], "--task-id", ids[1], "--repeat", "2")
    profile.main()
    _, calls = offline_profile_loop
    assert [call[0] for call in calls] == ids * 2
    assert [call[4].parent.name for call in calls] == ["run-01"] * 2 + ["run-02"] * 2


# Phase T hosted campaign (Linux): the agent may not read a key, so a hosted route that has a
# stored key (D48: a registered provider's URL uses its key) needs no ZORO_API_KEY.

GROQ_URL = "https://api.groq.com/openai/v1"
PLACEHOLDER_KEY = "gsk-test-placeholder-123456"


def stored_vault(monkeypatch, entries):
    from test_model_credentials import Vault

    from zoro.intelligence.generative.credentials import SERVICE, CredentialStore

    vault = Vault()
    for name, value in entries.items():
        vault.set_password(SERVICE + "." + name, "api_key", value)
    store = CredentialStore(backend=vault)
    monkeypatch.setattr(profile, "_credential_store", lambda: store)
    return store


def run_cli(monkeypatch, base_url, capsys):
    import sys

    ran = []

    async def run(args, tasks):
        ran.append(args.base_url)

    monkeypatch.setattr(profile, "_run", run)
    monkeypatch.setattr(
        sys,
        "argv",
        ["profile", "--model", "openai/gpt-oss-120b", "--base-url", base_url, "--unmetered"],
    )
    profile.main()
    return ran, capsys.readouterr().out


def test_a_registered_providers_stored_key_stands_in_for_the_env_variable(monkeypatch, capsys):
    from zoro.intelligence.generative import credentials

    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    stored_vault(monkeypatch, {"groq": PLACEHOLDER_KEY})
    ran, out = run_cli(monkeypatch, GROQ_URL, capsys)
    assert ran == [GROQ_URL] and "SKIPPED" not in out
    assert PLACEHOLDER_KEY not in out
    assert credentials.CredentialStore  # The real class is untouched.


def test_no_stored_key_and_no_env_still_skips(monkeypatch, capsys):
    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    stored_vault(monkeypatch, {"openai": PLACEHOLDER_KEY})  # Another provider's key.
    ran, out = run_cli(monkeypatch, GROQ_URL, capsys)
    assert ran == [] and "SKIPPED: ZORO_API_KEY is not set" in out


def test_an_unregistered_endpoint_never_borrows_a_stored_key(monkeypatch, capsys):
    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    stored_vault(monkeypatch, {"groq": PLACEHOLDER_KEY, "openai": PLACEHOLDER_KEY})
    ran, out = run_cli(monkeypatch, "https://example.invalid/v1", capsys)
    assert ran == [] and "SKIPPED: ZORO_API_KEY is not set" in out


async def test_the_run_sends_the_stored_key_and_the_env_variable_wins(monkeypatch, tmp_path):
    import argparse

    from zoro.intelligence.generative import compatible

    received = []

    class Provider:
        def __init__(self, client, **options):
            received.append(options["api_key"])

    class Network:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def run_task(task, provider, network, task_dir, timeout_s):
        return {"result": {"verdict": "passed", "violations": []}, "model_calls": 0, "total_ms": 0}

    monkeypatch.setattr(compatible, "CompatibleProvider", Provider)
    monkeypatch.setattr(profile, "EvalNetwork", Network)
    monkeypatch.setattr(profile, "run_profile_task", run_task)
    stored_vault(monkeypatch, {"groq": PLACEHOLDER_KEY})

    def args(name):
        return argparse.Namespace(
            output=tmp_path / name,
            model="openai/gpt-oss-120b",
            base_url=GROQ_URL,
            timeout=1,
            suite_timeout=10,
            reasoning_effort=None,
            action_format="tools",
            min_call_interval=0,
        )

    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    first = args("stored")
    await profile._run(first, profile.select_tasks("dev")[:1])
    monkeypatch.setenv("ZORO_API_KEY", "from-the-environment")
    await profile._run(args("env"), profile.select_tasks("dev")[:1])
    assert received == [PLACEHOLDER_KEY, "from-the-environment"]
    for name in ("stored", "env"):
        for path in (tmp_path / name).rglob("*"):
            if path.is_file():
                assert PLACEHOLDER_KEY not in path.read_text(encoding="utf-8", errors="replace")


def test_chatgpt_route_cannot_be_declared_unmetered(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["profile", "--chatgpt", "--model", "fixture", "--unmetered"])
    with pytest.raises(SystemExit):
        profile.main()
    assert "requires --token-cap" in capsys.readouterr().err
