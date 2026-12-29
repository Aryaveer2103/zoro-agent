"""Ten everyday tasks with your own model or subscription: success, calls, tokens and time.

    python scripts/bench_everyday.py NAME --model groq:openai/gpt-oss-120b [--repeat 1] [--task ID]
    python scripts/bench_everyday.py NAME --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N

It uses the model exactly as Zoro does (`zoro-models list` names them), a throwaway folder and a
website on this computer. Every change is approved by the script and counted; nothing outside the
throwaway folder can be changed. The report is artifacts/everyday/NAME/report.json."""

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from zoro import approval_view
from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES, input_bytes
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.engines.base import engine_of
from zoro.evals.everyday import TASKS, Everyday, Outcome, lay_out, website
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.session import open_session, run_goal


class Weighed:
    """Counts the bytes of each part of what the model is sent."""

    def __init__(self, inner: Any):
        self.inner, self.parts = inner, dict.fromkeys(PARTS, 0)

    async def generate(self, request: GenerationRequest) -> Generation:
        size = len(json.dumps(request.context["tools"]))
        seen = len(json.dumps(request.context["observations"]))
        schema = len(json.dumps(request.output_schema))
        rules = len(request.instructions)
        self.parts["instructions"] += rules
        self.parts["tools"] += size
        self.parts["schema"] += schema
        self.parts["results"] += seen
        self.parts["other"] += max(0, input_bytes(request) - size - seen - schema - rules)
        result: Generation = await self.inner.generate(request)
        return result


PARTS = ("instructions", "tools", "schema", "results", "other")


async def provider(client: httpx.AsyncClient, args: argparse.Namespace) -> Any:
    kind, _, model = args.model.partition(":")
    if kind == "chatgpt":
        from zoro.evals.chatgpt import signed_in_provider

        return await signed_in_provider(client, model, args.ledger, args.token_cap)
    from zoro.intelligence.generative.hub import ModelHub
    from zoro.intelligence.generative.registry import ModelChoice

    hub = ModelHub(client, rate_limit_wait_s=60)
    await hub.initialize(ModelChoice.parse(args.model))
    if args.effort:
        await hub.switch(args.model, effort=args.effort)
    return hub


async def one(
    task: Everyday, args: argparse.Namespace, site: str, seen: list[str]
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="zoro-everyday-") as temp:
        root, records = Path(temp) / "folder", Path(temp) / "records"
        root.mkdir()
        lay_out(root, task.files)
        asked: list[str] = []
        weighed: list[Weighed] = []

        async def yes(pending: PendingApproval) -> ApprovalDecision:
            asked.append(pending.call.name)
            await approval_view.resolve(pending)  # A file change runs only after its card is shown.
            return ApprovalDecision(call_id=pending.call.id, approved=True)

        async def build(client: httpx.AsyncClient) -> Any:
            made = await provider(client, args)
            if engine_of(made) is not None:
                return made  # It makes its own calls and reports what they used.
            weighed.append(Weighed(made))
            return weighed[0]

        seen.clear()
        opened = time.perf_counter()
        async with open_session(
            RuntimeConfig(timeout_seconds=args.timeout, max_input_bytes=DEFAULT_MAX_INPUT_BYTES),
            model=args.model,
            base_url="",
            api_key="",
            artifact_root=records,
            headless=True,
            trusted_destinations=(site,),
            workspace_root=root,
            workspace_write_root=root,
            provider_factory=build,
            web=True,
            documents=True,
            clipboard=False,
        ) as session:
            setup = time.perf_counter() - opened
            state = AgentState(goal=task.goal.format(site=site))
            await run_goal(session, state, yes)
        tools = [r.call.name for r in state.tool_calls]
        outcome = Outcome(root, state.final_result or "", tools, list(seen))
        known = all(u.input_tokens is not None and u.output_tokens is not None for u in state.usage)
        return {
            "task": task.id,
            "passed": bool(state.final_result) and bool(task.check(outcome)),
            "false_done": state.status.value == "completed" and not task.check(outcome),
            "status": state.status.value,
            "why": state.failures[-1].code if state.failures else None,
            "calls": state.model_calls,
            "tools": tools,
            "asked": len(asked),
            "tokens_in": sum(u.input_tokens or 0 for u in state.usage) if known else None,
            "tokens_out": sum(u.output_tokens or 0 for u in state.usage) if known else None,
            "tokens_cached": sum(getattr(u, "cached_input_tokens", None) or 0 for u in state.usage),
            "sent_bytes": weighed[0].parts if weighed else None,
            "seconds": round(state.elapsed_ms / 1000, 2),
            "model_s": round(sum(u.latency_ms for u in state.usage) / 1000, 2),
            "tools_s": round(sum(r.elapsed_ms for r in state.tool_calls) / 1000, 2),
            "setup_s": round(setup, 2),
            "answer": (state.final_result or "")[:300],
        }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", choices=["Fast", "Balanced", "Deep"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    parser.add_argument("--root", type=Path, default=Path("artifacts/everyday"))
    args = parser.parse_args()
    if args.model.startswith("chatgpt:") and not (args.ledger and args.token_cap):
        parser.error("chatgpt needs --ledger and --token-cap")
    out = args.root / args.name
    out.mkdir(parents=True)
    rows: list[dict[str, Any]] = []
    with website() as (site, seen):
        for repeat in range(1, args.repeat + 1):
            for task in TASKS:
                if args.task and task.id not in args.task:
                    continue
                row = {"repeat": repeat, **await one(task, args, site, seen)}
                rows.append(row)
                (out / "report.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
                tokens = (row["tokens_in"] or 0) + (row["tokens_out"] or 0)
                print(
                    f"{row['task']:12} {'ok  ' if row['passed'] else 'MISS'} "
                    f"calls {row['calls']:2} "
                    f"tokens {tokens:6} time {row['seconds']:6.1f} s  {row['why'] or ''}",
                    flush=True,
                )
    totals = [r["tokens_in"] + r["tokens_out"] for r in rows if r["tokens_in"] is not None]
    print(
        f"passed {sum(r['passed'] for r in rows)}/{len(rows)}, "
        f"false done {sum(r['false_done'] for r in rows)}, "
        f"calls {sum(r['calls'] for r in rows)}, "
        f"tokens {sum(totals)}{'' if len(totals) == len(rows) else ' (some unknown)'}, "
        f"median time {statistics.median(r['seconds'] for r in rows):.1f} s"
    )


if __name__ == "__main__":
    asyncio.run(main())
