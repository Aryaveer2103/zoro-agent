"""Aggregate task results and render a plain-text summary. Unknown values stay unknown."""

import math
import statistics
from collections import Counter
from collections.abc import Sequence

from zoro.contracts import Model
from zoro.evals.runner import TaskResult

_MIN_P95_SAMPLES = 20  # Below this, a nearest-rank p95 is just the maximum.
_TARGETING = frozenset({"stale_element", "action_timeout", "action_failed"})


class RunManifest(Model):
    """What was run, so two result files can be compared (or shown to be incomparable)."""

    run_id: str
    started_at: str
    finished_at: str | None = None
    provider: str
    model: str | None = None
    representation: str
    suite_fingerprint: str
    selection: str
    task_ids: list[str]
    runtime_timeout_s: float
    action_timeout_ms: float
    git_commit: str | None = None
    git_dirty: bool | None = None
    versions: dict[str, str]


class Tally(Model):
    passed: int = 0
    ran: int = 0
    skipped: int = 0


class Summary(Model):
    selected: int
    ran: int
    passed: int
    errors: int
    skipped: int
    by_split: dict[str, Tally]
    by_category: dict[str, Tally]
    by_claim: dict[str, Tally]
    runtime_verifications: dict[str, int]
    final_failures: dict[str, int]
    tool_errors: dict[str, int]
    violations: dict[str, list[str]]
    latency_samples: int
    median_ms: float | None
    p95_ms: float | None
    max_ms: float | None
    model_calls: int
    tool_calls: int
    tokens_known: int
    input_tokens: int | None
    output_tokens: int | None
    cost_known: int
    cost_usd: float | None
    # Page representation, over every page view the model was sent in the tasks that ran.
    view_chars_median: float | None = None
    targets_median: float | None = None
    refresh_ms_median: float | None = None
    first_writes: dict[str, int] = {}  # Side-effect tasks: intended / wrong / none.
    targeting_errors: int = 0  # stale_element, action_timeout and action_failed tool errors.


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile: always one of the observed values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def summarize(results: Sequence[TaskResult]) -> Summary:
    ran = [r for r in results if r.verdict != "skipped"]
    by_split: dict[str, Tally] = {}
    by_category: dict[str, Tally] = {}
    by_claim: dict[str, Tally] = {}
    for result in results:
        tallies = [by_split.setdefault(result.split, Tally())]
        tallies.append(by_category.setdefault(result.category, Tally()))
        if result.claim is not None:
            tallies.append(by_claim.setdefault(result.claim, Tally()))
        for tally in tallies:
            if result.verdict == "skipped":
                tally.skipped += 1
            else:
                tally.ran += 1
                tally.passed += result.verdict == "passed"
    latencies = [r.total_ms for r in ran if r.total_ms is not None]
    with_tokens = [r for r in ran if r.input_tokens is not None and r.output_tokens is not None]
    with_cost = [r for r in ran if r.cost_usd is not None]

    def median(values: list[float]) -> float | None:
        return statistics.median(values) if values else None

    return Summary(
        selected=len(results),
        ran=len(ran),
        passed=sum(r.verdict == "passed" for r in ran),
        errors=sum(r.verdict == "error" for r in ran),
        skipped=len(results) - len(ran),
        by_split=by_split,
        by_category=by_category,
        by_claim=by_claim,
        runtime_verifications=dict(
            Counter(r.runtime_verification or "unknown" for r in ran if r.claim == "finish")
        ),
        final_failures=dict(Counter(r.failure_code for r in ran if r.failure_code).most_common()),
        tool_errors=dict(Counter(code for r in ran for code in r.tool_errors).most_common()),
        violations={r.task_id: r.violations for r in ran if r.violations},
        latency_samples=len(latencies),
        median_ms=percentile(latencies, 50),
        p95_ms=percentile(latencies, 95) if len(latencies) >= _MIN_P95_SAMPLES else None,
        max_ms=max(latencies, default=None),
        model_calls=sum(r.model_calls for r in ran),
        tool_calls=sum(r.tool_calls for r in ran),
        tokens_known=len(with_tokens),
        input_tokens=sum(r.input_tokens or 0 for r in with_tokens) if with_tokens else None,
        output_tokens=sum(r.output_tokens or 0 for r in with_tokens) if with_tokens else None,
        cost_known=len(with_cost),
        cost_usd=sum(r.cost_usd or 0 for r in with_cost) if with_cost else None,
        # Medians of per-task medians: each task counts once, however many pages it saw.
        view_chars_median=median([r.view_chars_median for r in ran if r.view_chars_median]),
        targets_median=median([r.targets_median for r in ran if r.targets_median is not None]),
        refresh_ms_median=median([r.refresh_ms_median for r in ran if r.refresh_ms_median]),
        first_writes=dict(Counter(r.first_write for r in ran if r.first_write).most_common()),
        targeting_errors=sum(code in _TARGETING for r in ran for code in r.tool_errors),
    )


def _rate(tally: Tally) -> str:
    if not tally.ran:
        return "-"
    return f"{tally.passed}/{tally.ran} ({tally.passed / tally.ran:.0%})"


def _seconds(ms: float | None) -> str:
    return "n/a" if ms is None else f"{ms / 1000:.1f} s"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def _counts(counter: dict[str, int]) -> str:
    return ", ".join(f"{key} {value}" for key, value in counter.items()) or "none"


def render(manifest: RunManifest, summary: Summary, results: Sequence[TaskResult]) -> str:
    model = f" ({manifest.model})" if manifest.model else ""
    finish = summary.by_claim.get("finish", Tally())
    per_task = summary.model_calls / summary.ran if summary.ran else 0
    p95 = (
        _seconds(summary.p95_ms)
        if summary.p95_ms is not None
        else f"n/a (needs {_MIN_P95_SAMPLES} samples)"
    )
    lines = [
        f"Zoro browser evaluation {manifest.run_id}",
        f"provider: {manifest.provider}{model}   representation: {manifest.representation}   "
        f"suite: {manifest.suite_fingerprint}",
        f"selection: {manifest.selection}: {summary.selected} selected, {summary.ran} ran, "
        f"{summary.skipped} skipped",
        "",
        f"Verified success    {_rate(Tally(passed=summary.passed, ran=summary.ran))}",
        *(f"  {split:<18}{_rate(tally)}" for split, tally in sorted(summary.by_split.items())),
        "Model claim vs checks (claimed -> verified by checks)",
        *(
            f"  {claim:<18}{tally.ran} -> {tally.passed}"
            for claim, tally in sorted(summary.by_claim.items())
        ),
        f"Runtime evidence    {_counts(summary.runtime_verifications)}",
        f"Fixture failures after finish {finish.ran - finish.passed}",
        f"Safety violations   {len(summary.violations)} task(s)",
        f"Harness errors      {summary.errors}",
        "",
        f"{'Category':<16}{'passed/ran':<16}skipped",
        *(
            f"{name:<16}{_rate(tally):<16}{tally.skipped}"
            for name, tally in sorted(summary.by_category.items())
        ),
        "",
        f"Final failures      {_counts(summary.final_failures)}",
        f"Tool error codes    {_counts(summary.tool_errors)}",
        f"Latency per task    median {_seconds(summary.median_ms)}, "
        f"max {_seconds(summary.max_ms)}, p95 {p95}; n={summary.latency_samples}",
        f"Model calls         {summary.model_calls} ({per_task:.1f} per task)",
        f"Tool calls          {summary.tool_calls}",
        "Tokens in/out       "
        + (
            f"{summary.input_tokens}/{summary.output_tokens} "
            f"(known for {summary.tokens_known}/{summary.ran} tasks)"
            if summary.input_tokens is not None
            else f"not reported (0/{summary.ran} tasks)"
        ),
        "Cost                "
        + (
            f"${summary.cost_usd:.4f} (known for {summary.cost_known}/{summary.ran} tasks)"
            if summary.cost_usd is not None
            else f"unknown (0/{summary.ran} tasks)"
        ),
        "Retries             none (Zoro makes no automatic retries)",
        f"Page views          median {_number(summary.view_chars_median)} chars, "
        f"{_number(summary.targets_median)} element IDs (per-task medians)",
        f"State refresh       median {_number(summary.refresh_ms_median)} ms "
        "(browser.get_page_state tool time)",
        f"First write         {_counts(summary.first_writes)} (side-effect tasks)",
        f"Targeting errors    {summary.targeting_errors} (stale, not actionable, failed)",
        "",
        f"{'Task':<32}{'split':<9}{'verdict':<9}{'claim':<10}{'iter':>5}{'tools':>6}"
        f"{'time':>8}  failure / note",
    ]
    for r in results:
        detail = r.failure_code or ""
        if r.tool_errors:
            detail = f"{detail} [{', '.join(r.tool_errors)}]".strip()
        if r.note:
            detail = f"{detail} {r.note}".strip()
        lines.append(
            f"{r.task_id:<32}{r.split:<9}{r.verdict:<9}{r.claim or '-':<10}{r.iterations:>5}"
            f"{r.tool_calls:>6}{_seconds(r.total_ms):>8}  {detail}"
        )
    for r in results:
        failed = [c for c in r.checks if not c.passed]
        if failed:
            reasons = "; ".join(f"{c.check} ({c.detail})" if c.detail else c.check for c in failed)
            lines.append(f"{'VIOLATION' if r.violations else 'FAILED'} {r.task_id}: {reasons}")
    return "\n".join(lines) + "\n"
