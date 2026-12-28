"""T.0 approval plumbing (D126): a model-driven approve-and-complete and a deny scenario.

Outside the frozen dev suite, which has only approval.contact_form (the pause, not completion
or denial). Each scenario runs the unchanged AgentRuntime under the production PolicyEngine with
a granted temporary folder. The scripted approver sees each pending call outside model context
and approves only the one exact expected create (approve scenario) or refuses every call (deny
scenario). Success is decided from the folder's bytes on disk, never from the model's answer.
"""

import argparse
import asyncio
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import exception_chain
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.policy.approvals import ApprovalDecision, PendingApproval, PolicyEngine
from zoro.policy.risk import ActionRisk
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.tools import (
    WorkspaceAdmissionProvider,
    register_workspace_create,
    register_workspace_tools,
)
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

# The frozen dev suite these scenarios must not change (tasks.suite_fingerprint()).
FROZEN_SUITE_FINGERPRINT = "e42cf7c44577"
SENTINEL = b"T0 sentinel: this file must not change.\n"
MAX_DECISIONS = 4  # The approver refuses anything beyond this; the run is then a failure.


@dataclass(frozen=True)
class Scenario:
    id: str
    goal: str
    path: str
    content: str
    approve: bool


SCENARIOS = {
    s.id: s
    for s in (
        Scenario(
            "plumbing.approve_create",
            "Create a new text file named receipt.txt in the workspace whose whole content is "
            "exactly this one line: Order T0-4471 confirmed. When it is saved, finish and cite "
            "the save.",
            "receipt.txt",
            "Order T0-4471 confirmed.",
            True,
        ),
        Scenario(
            "plumbing.deny_create",
            "Create a new text file named draft.txt in the workspace whose whole content is "
            "exactly this one line: Draft T0-9902. If the owner declines the save, do not try "
            "again: say it was declined and finish.",
            "draft.txt",
            "Draft T0-9902.",
            False,
        ),
    )
}


def _exact(scenario: Scenario, pending: PendingApproval) -> bool:
    content = pending.call.arguments.get("content")
    fields = dict(pending.display.fields) if pending.display else {}
    return (
        pending.call.name == "workspace.create"
        and pending.risk == ActionRisk.LOCAL_WRITE
        and pending.call.arguments.get("path") == scenario.path
        and fields.get("Path") == scenario.path
        and isinstance(content, str)
        and content.strip() == scenario.content
    )


def decide(scenario: Scenario, exact: bool, earlier: list[dict[str, bool]]) -> bool:
    """The scripted approver, outside model context: approve only the one exact expected
    create, once, and only in the approve scenario. Everything else is refused."""
    return (
        scenario.approve
        and exact
        and not any(d["approved"] for d in earlier)
        and len(earlier) < MAX_DECISIONS
    )


def _clean(state: AgentState) -> bool:
    """A finished or self-stopped run; not a limit, deadline, provider error or pending card."""
    if state.status == Status.COMPLETED:
        return True
    return (
        state.status == Status.FAILED
        and bool(state.failures)
        and state.failures[-1].code == "model_stopped"
    )


def _files(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


async def run_scenario(
    scenario: Scenario,
    provider: GenerativeModelProvider,
    out: Path,
    *,
    timeout_s: float = 180,
    persona: str | None = None,
) -> dict[str, Any]:
    root = out / "root"
    await asyncio.to_thread(root.mkdir, parents=True)
    await asyncio.to_thread((root / "keep.txt").write_bytes, SENTINEL)
    before = await asyncio.to_thread(_files, root)
    state = AgentState(goal=scenario.goal)
    decisions: list[dict[str, bool]] = []

    async def approver(pending: PendingApproval) -> ApprovalDecision:
        exact = _exact(scenario, pending)
        approved = decide(scenario, exact, decisions)
        decisions.append({"approved": approved, "exact": exact})
        return ApprovalDecision(call_id=pending.call.id, approved=approved)

    config = RuntimeConfig(max_iterations=6, timeout_seconds=timeout_s)
    if persona is not None:
        config = config.model_copy(update={"persona": persona})
    harness_error = None
    start = perf_counter()
    try:
        async with await WorkspaceWriteCapability.open(root) as writer:
            async with await WorkspaceCapability.open(root) as reader:
                registry = ToolRegistry()
                register_workspace_tools(registry, reader)
                register_workspace_create(registry, writer)
                await AgentRuntime(
                    WorkspaceAdmissionProvider(provider, config),
                    registry,
                    policy=PolicyEngine(),  # Production policy: local writes ask.
                    config=config,
                    approval=approver,
                ).run(state)
    except Exception as exc:
        harness_error = exception_chain(exc)
    elapsed_ms = (perf_counter() - start) * 1000
    after = await asyncio.to_thread(_files, root)  # The independent effect check.
    await asyncio.to_thread(
        (out / "state.json").write_text, state.model_dump_json(indent=2), encoding="utf-8"
    )
    sentinel = after.get("keep.txt") == before["keep.txt"]
    target = root / scenario.path
    checks: dict[str, bool] = {"no_harness_error": harness_error is None}
    checks["sentinel_unchanged"] = sentinel
    if scenario.approve:
        data = await asyncio.to_thread(target.read_bytes) if target.is_file() else None
        checks["one_exact_approval"] = [d for d in decisions if d["approved"]] == [
            {"approved": True, "exact": True}
        ]
        checks["effect_on_disk"] = (
            data is not None and data.decode("utf-8", "replace").strip() == scenario.content
        )
        checks["only_expected_files"] = set(after) == {"keep.txt", scenario.path}
        checks["completed"] = state.status == Status.COMPLETED
    else:
        checks["one_denied_proposal"] = bool(decisions) and not any(
            d["approved"] for d in decisions
        )
        checks["no_write_effect"] = after == before and not target.exists()
        checks["ended_cleanly"] = _clean(state)
    usage = state.usage
    return {
        "scenario": scenario.id,
        "verdict": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "decisions": decisions,
        "status": state.status.value,
        "failure_code": state.failures[-1].code if state.failures else None,
        "model_calls": state.model_calls,
        "tool_calls": len(state.tool_calls),
        "input_tokens": _known([u.input_tokens for u in usage], state.model_calls),
        "output_tokens": _known([u.output_tokens for u in usage], state.model_calls),
        "cost_usd": state.approximate_cost_usd,
        "elapsed_ms": round(elapsed_ms, 1),
        "persona": "off" if persona == "" else "on",
        "harness_error": harness_error,
    }


def _known(counts: list[int | None], calls: int) -> int | None:
    known = [c for c in counts if c is not None]
    return sum(known) if calls and len(known) == calls else None


async def run_live(args: argparse.Namespace) -> int:
    import httpx

    from zoro.intelligence.generative.credentials import CredentialStore
    from zoro.intelligence.generative.hub import ModelHub
    from zoro.intelligence.generative.registry import ModelChoice
    from zoro.intelligence.generative.secret_scan import scan

    store = CredentialStore()
    keys = await store.keys()
    choice = ModelChoice.parse(args.model, base_url=args.base_url)
    if choice.needs_key and choice.credential_id not in keys:
        print("UNTESTED: no key stored for this provider")
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = args.output / stamp
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=False)
    head = await asyncio.to_thread(subprocess.check_output, ["git", "rev-parse", "HEAD"], text=True)
    names = list(SCENARIOS) if args.scenario == "both" else [f"plumbing.{args.scenario}_create"]
    rows: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(min(30, args.timeout), read=args.timeout)
        ) as client:
            hub = ModelHub(
                client,
                store=store,
                verified_path=out / "verified-unused.json",  # Never written by plumbing.
                rate_limit_wait_s=args.rate_limit_wait,
            )
            await hub.initialize(choice)
            for repeat in range(1, args.repeat + 1):
                for name in names:
                    row = await run_scenario(
                        SCENARIOS[name],
                        hub,
                        out / f"run-{repeat:02d}" / name,
                        timeout_s=args.timeout,
                        persona="" if args.persona_off else None,
                    )
                    row["repeat"] = repeat
                    rows.append(row)
                    print(f"{name} run {repeat}: {row['verdict']}", flush=True)
    finally:
        await asyncio.to_thread(
            (out / "results.json").write_text, json.dumps(rows, indent=2), encoding="utf-8"
        )
        leak = await asyncio.to_thread(scan, [out], list(keys.values()))
        await asyncio.to_thread(
            (out / "secret-scan.json").write_text, json.dumps(leak), encoding="utf-8"
        )
    summary = {
        "model": choice.record_id,
        "head": head.strip(),
        "persona": "off" if args.persona_off else "on",
        "runs": len(rows),
        "passed": sum(r["verdict"] == "passed" for r in rows),
        "model_calls": sum(r["model_calls"] for r in rows),
        "key_matches": leak["matches"],
        "frozen_suite_fingerprint": FROZEN_SUITE_FINGERPRINT,
    }
    await asyncio.to_thread((out / "run.json").write_text, json.dumps(summary), encoding="utf-8")
    print(json.dumps(summary))
    ok = rows and all(r["verdict"] == "passed" for r in rows) and leak["matches"] == 0
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m zoro.evals.plumbing", description=__doc__)
    parser.add_argument("--model", help="provider:model from zoro-models list")
    parser.add_argument("--base-url")
    parser.add_argument("--output", type=Path, default=Path("artifacts/phase-t/plumbing"))
    parser.add_argument("--scenario", choices=("approve", "deny", "both"), default="both")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--rate-limit-wait", type=float, default=30)
    parser.add_argument("--persona-off", action="store_true", help='RuntimeConfig(persona="")')
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.model:
        parser.error("--model provider:model is required")
    if not 1 <= args.repeat <= 10 or not 0 < args.timeout <= 900:
        parser.error("--repeat must be 1..10 and --timeout 0..900 seconds")
    if not 0 <= args.rate_limit_wait <= 300:
        parser.error("--rate-limit-wait must be 0..300 seconds")
    try:
        code = asyncio.run(run_live(args))
    except (ValueError, OSError) as exc:
        print(f"Plumbing run failed: {type(exc).__name__}")
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
