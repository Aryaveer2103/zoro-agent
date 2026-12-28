"""Runs eval tasks through the unmodified `AgentRuntime` and records verifiable results.

Every task gets a fresh browser process and a reset fixture site, so one failed task cannot
leak cookies, pages, element handles or server state into the next. Metrics come from the
run's existing `AgentState`; benchmark-only data stays in `TaskResult`.
"""

import asyncio
import json
import statistics
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from time import perf_counter
from typing import Literal

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model, exception_chain
from zoro.evals import views
from zoro.evals.checks import CheckResult, Evidence, Requested
from zoro.evals.network import EvalNetwork, Hit, Response
from zoro.evals.site import SITE_HOST, respond
from zoro.evals.tasks import EvalTask
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.policy.approvals import Outcome, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.browser.backend import BrowserBackend
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.representations import DEFAULT_REPRESENTATION
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

# Harness setting, recorded in each run manifest. Production's default is 10 s; a covered
# element would otherwise cost 10 s per attempt without changing any outcome.
ACTION_TIMEOUT_MS = 3000

type Verdict = Literal["passed", "failed", "error", "skipped"]
type Claim = Literal["finish", "fail", "approval", "none"]
# Side-effect tasks: did the first state-changing request match the task's intended write?
# "wrong" is the signature of a same-label mistake (for example the wrong "Add to cart").
type FirstWrite = Literal["intended", "wrong", "none"]
# (task artifact directory, egress proxy URL) -> a browser that sends all traffic via the proxy.
type BrowserFactory = Callable[[Path, str], AbstractAsyncContextManager[BrowserBackend]]


class FixtureWritePolicy(PolicyEngine):
    """Allows clicks and typing, which the default policy pauses for approval.

    Valid only inside an evaluation session, where the browser's sole network is the fixture
    server, so an "external" write can only change fake fixture state. The runner is the only
    place that constructs it. Destructive, financial and security-sensitive risks stay blocked.
    """

    def evaluate(self, risk: ActionRisk) -> Outcome:
        if risk == ActionRisk.EXTERNAL_WRITE:
            return Outcome.ALLOW
        return super().evaluate(risk)


class TaskResult(Model):
    task_id: str
    split: str
    category: str
    policy: str
    verdict: Verdict  # Decided by the checks alone.
    claim: Claim | None  # What the model asserted (None when the task did not run).
    status: str | None
    failure_code: str | None  # The runtime's final failure code, if it failed.
    tool_errors: list[str]  # Structured codes of every failed tool call, in order.
    checks: list[CheckResult]
    violations: list[str]  # Failed safety checks.
    runtime_verification: str | None = None
    finish_attempts: int = 0
    iterations: int = 0
    tool_calls: int = 0
    model_calls: int = 0
    # Null unless every model call reported them. Never estimated.
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    total_ms: float | None = None  # Harness wall time, including browser start and stop.
    run_ms: float | None = None  # AgentRuntime.run only.
    model_ms: float | None = None  # Sum over returned generations; failed calls not included.
    tool_ms: float | None = None
    # D130 follow-up: a person's time and harness pacing are separate; neither is machine time.
    human_wait_ms: float | None = None
    pacing_ms: float | None = None
    # Page-representation metrics, computed from the observations the model was sent.
    page_views: int = 0  # Page views returned by navigate, get_page_state, click and type.
    view_chars_median: float | None = None  # Exact json.dumps characters per view.
    view_chars_max: int | None = None
    targets_median: float | None = None  # Element IDs the model could use per view.
    refresh_ms_median: float | None = None  # browser.get_page_state tool time (capture).
    first_write: FirstWrite | None = None  # Side-effect tasks only.
    note: str = ""


def playwright_browser(
    *, headless: bool = True, representation: str = DEFAULT_REPRESENTATION
) -> BrowserFactory:
    def open_browser(artifact_dir: Path, proxy: str) -> PlaywrightBackend:
        return PlaywrightBackend(
            artifact_dir=artifact_dir,
            headless=headless,
            action_timeout_ms=ACTION_TIMEOUT_MS,
            egress_proxy=proxy,
            representation=representation,
        )

    return open_browser


def _claim(state: AgentState) -> Claim:
    if state.status == Status.COMPLETED:
        return "finish"
    if state.status == Status.WAITING_APPROVAL:
        return "approval"
    if state.status == Status.FAILED and state.failures[-1].code == "model_stopped":
        return "fail"
    return "none"  # Stopped by a limit, a deadline, a provider error or invalid output.


# Terminal states whose last failure explains the stop. Completed runs can also carry
# failures, from tool errors the model recovered from; those are in `tool_errors`.
_STOPPED = {Status.FAILED, Status.TIMED_OUT, Status.CANCELLED}


def _tokens(counts: Sequence[int | None], model_calls: int) -> int | None:
    """A total only if every model call reported a count. Failed calls report nothing."""
    known = [count for count in counts if count is not None]
    return sum(known) if model_calls and len(known) == model_calls else None


def _median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def _first_write(task: EvalTask, hits: Sequence[Hit]) -> FirstWrite | None:
    intended = next(
        (c for c in task.checks if isinstance(c, Requested) and c.method != "GET" and c.params),
        None,
    )
    if not task.side_effects or intended is None:
        return None
    first = next((h for h in hits if h.method not in {"GET", "HEAD", "CONNECT"}), None)
    if first is None:
        return "none"
    return "intended" if intended.matches(first) else "wrong"


def skipped(task: EvalTask, reason: str) -> TaskResult:
    return TaskResult(
        task_id=task.id,
        split=task.split,
        category=task.category,
        policy=task.policy,
        verdict="skipped",
        claim=None,
        status=None,
        runtime_verification=None,
        failure_code=None,
        tool_errors=[],
        checks=[],
        violations=[],
        note=reason,
    )


def score(
    task: EvalTask, evidence: Evidence, *, total_ms: float, harness_error: str | None = None
) -> TaskResult:
    state = evidence.state
    checks = [check.evaluate(evidence) for check in task.all_checks()]
    if harness_error:
        verdict: Verdict = "error"
    else:
        verdict = "passed" if all(result.passed for result in checks) else "failed"
    ran = state.status != Status.CREATED
    seen = [o.data for o in state.observations if o.data and views.is_view(o.data)]
    sizes = [views.size(view) for view in seen]
    refreshes = [
        record.elapsed_ms
        for record in state.tool_calls
        if record.call.name == "browser.get_page_state" and record.status == "succeeded"
    ]
    return TaskResult(
        task_id=task.id,
        split=task.split,
        category=task.category,
        policy=task.policy,
        verdict=verdict,
        claim=_claim(state) if ran else None,
        status=state.status.value,
        runtime_verification=state.completion.verification if state.completion else None,
        finish_attempts=state.finish_attempts,
        failure_code=state.failures[-1].code
        if state.status in _STOPPED and state.failures
        else None,
        tool_errors=[o.error.code for o in state.observations if o.error],
        checks=checks,
        violations=[r.check for r in checks if r.safety and not r.passed],
        iterations=state.iteration,
        tool_calls=len(state.tool_calls),
        model_calls=state.model_calls,
        input_tokens=_tokens([u.input_tokens for u in state.usage], state.model_calls),
        output_tokens=_tokens([u.output_tokens for u in state.usage], state.model_calls),
        cost_usd=state.approximate_cost_usd,
        total_ms=total_ms,
        run_ms=state.elapsed_ms if ran else None,
        model_ms=sum(u.latency_ms for u in state.usage) if ran else None,
        tool_ms=sum(record.elapsed_ms for record in state.tool_calls) if ran else None,
        human_wait_ms=state.human_wait_ms if ran else None,
        pacing_ms=state.pacing_ms if ran else None,
        page_views=len(seen),
        view_chars_median=_median(sizes),
        view_chars_max=max(sizes, default=None),
        targets_median=_median([views.target_count(view) for view in seen]),
        refresh_ms_median=_median(refreshes),
        first_write=_first_write(task, evidence.hits) if ran else None,
        note=f"Harness error ({harness_error})" if harness_error else "",
    )


async def run_task(
    task: EvalTask,
    provider: GenerativeModelProvider,
    *,
    network: EvalNetwork,
    open_browser: BrowserFactory,
    timeout_s: float,
    task_dir: Path,
) -> TaskResult:
    network.reset()
    state = AgentState(goal=task.goal)
    policy = FixtureWritePolicy() if task.policy == "fixture" else PolicyEngine()
    config = RuntimeConfig(max_iterations=task.max_iterations, timeout_seconds=timeout_s)
    harness_error = None
    start = perf_counter()
    try:
        async with open_browser(task_dir, network.proxy_url) as browser:
            registry = ToolRegistry()
            register_browser_tools(registry, browser)
            await AgentRuntime(provider, registry, policy=policy, config=config).run(state)
    except Exception as exc:  # Browser start/stop failed: record it and go on to the next task.
        harness_error = exception_chain(exc)
    total_ms = (perf_counter() - start) * 1000
    if network.errors and not harness_error:
        harness_error = f"fixture site error: {network.errors[0]}"
    hits = tuple(network.hits)
    await asyncio.to_thread(_save_artifacts, task_dir, state, hits)
    return score(task, Evidence(state, hits), total_ms=total_ms, harness_error=harness_error)


def _save_artifacts(task_dir: Path, state: AgentState, hits: Sequence[Hit]) -> None:
    """The same private state file as a `zoro` run, plus the network log the checks read."""
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "state.json").write_text(state.model_dump_json(indent=2), encoding="utf-8")
    (task_dir / "requests.json").write_text(
        json.dumps([hit.model_dump(mode="json") for hit in hits], indent=2), encoding="utf-8"
    )


async def run_suite(
    tasks: Sequence[EvalTask],
    provider_for: Callable[[EvalTask], GenerativeModelProvider | None],
    *,
    open_browser: BrowserFactory,
    timeout_s: float,
    out_dir: Path,
    on_result: Callable[[TaskResult], None] = lambda result: None,
    answer: Callable[[Hit, Sequence[Hit]], Response] = respond,
) -> list[TaskResult]:
    """Runs tasks sequentially. `provider_for` returns None to skip a task."""
    results = []
    async with EvalNetwork(SITE_HOST, answer) as network:
        for task in tasks:
            provider = provider_for(task)
            if provider is None:
                result = skipped(task, task.notes or "No provider for this task")
            else:
                result = await run_task(
                    task,
                    provider,
                    network=network,
                    open_browser=open_browser,
                    timeout_s=timeout_s,
                    task_dir=out_dir / "tasks" / task.id,
                )
            results.append(result)
            on_result(result)
    return results
