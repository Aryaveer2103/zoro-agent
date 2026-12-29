"""Does a model look things up when it must? 15 fixed facts and 15 lookups, one run each.

    python scripts/bench_knowledge.py NAME --model claude-code:claude-sonnet-5-6 [--only lookup]
    python scripts/bench_knowledge.py NAME --model chatgpt:MODEL --ledger FILE --token-cap N

A run ends at the first tool call, so nothing is read, searched or changed. The gate is 0 lookup
questions answered without a tool. Report: artifacts/knowledge/NAME/report.json."""

import argparse
import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

import httpx
from bench_everyday import provider

from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.evals.knowledge import FIXED, LOOKUP
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.session import open_session, run_goal
from zoro.tools.base import PreparedCall, ToolCall
from zoro.tools.registry import ToolRegistry


class Stops(ToolRegistry):
    """The real tools as described, but the first call only ends the run."""

    def __init__(self, inner: ToolRegistry):
        super().__init__()
        self._inner, self.asked = inner, asyncio.Event()
        self.first: str | None = None
        self.specs, self.tools = inner.specs, inner.tools  # type: ignore[method-assign]

    def prepare(self, call: ToolCall) -> PreparedCall:
        self.first = self.first or call.name
        self.asked.set()
        raise asyncio.CancelledError


async def ask(question: str, args: argparse.Namespace) -> dict[str, Any]:
    async def no(pending: PendingApproval) -> ApprovalDecision:
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    async def build(client: httpx.AsyncClient) -> Any:
        return await provider(client, args)

    with tempfile.TemporaryDirectory(prefix="zoro-knowledge-") as temp:
        root = Path(temp) / "folder"
        root.mkdir()
        (root / "notes.txt").write_text("Shopping: milk\n")
        async with open_session(
            RuntimeConfig(timeout_seconds=90, max_input_bytes=DEFAULT_MAX_INPUT_BYTES),
            model=args.model,
            base_url="",
            api_key="",
            artifact_root=Path(temp) / "records",
            headless=True,
            workspace_root=root,
            provider_factory=build,
            web=True,
        ) as session:
            stops = Stops(session.registry)
            session.registry = stops
            state = AgentState(goal=question)
            run = asyncio.ensure_future(run_goal(session, state, no))
            asked = asyncio.ensure_future(stops.asked.wait())
            await asyncio.wait({run, asked}, return_when=asyncio.FIRST_COMPLETED)
            for task in (run, asked):
                task.cancel()
            await asyncio.gather(run, asked, return_exceptions=True)
    used = [u for u in state.usage if u.input_tokens is not None]
    return {
        "question": question,
        "tool": stops.first,
        "status": state.status.value,
        "answer": (state.final_result or "")[:300],
        "why": state.failures[-1].message if state.failures else None,
        "tokens": sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in used),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", choices=["Fast", "Balanced", "Deep"])
    parser.add_argument("--only", choices=["fixed", "lookup"])
    parser.add_argument("--match", help="only questions with these words")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    args = parser.parse_args()
    out = Path("artifacts/knowledge") / args.name
    out.mkdir(parents=True)
    rows = []
    for kind, questions in (("fixed", FIXED), ("lookup", LOOKUP)):
        if args.only not in (None, kind):
            continue
        for question in [q for q in questions if (args.match or "") in q] * args.repeat:
            row = {"kind": kind, **await ask(question, args)}
            rows.append(row)
            (out / "report.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
            what = row["tool"] or (
                f"ANSWERED: {row['answer'][:70]!r}" if row["answer"] else f"{row['why']}"
            )
            print(f"{kind:6} {question[:58]:58} {what}", flush=True)
    wrong = [r for r in rows if r["kind"] == "lookup" and r["answer"] and not r["tool"]]
    quick = [r for r in rows if r["kind"] == "fixed" and r["answer"] and not r["tool"]]
    print(
        f"lookups answered without a tool: {len(wrong)}; "
        f"fixed facts answered at once: {len(quick)}; tokens {sum(r['tokens'] for r in rows)}"
    )


if __name__ == "__main__":
    asyncio.run(main())
