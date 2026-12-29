"""How much faster a learned shortcut is than the model that taught it (D179).

    python scripts/bench_shortcut.py NAME --model claude-code:claude-haiku-5-5
    python scripts/bench_shortcut.py NAME --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N

The same search in the small shop of `bench_everyday.py`, for three different things. The model does
each once; what Zoro kept of them becomes a shortcut; then it runs for three other things. Every
change is approved at once by the script, so the times hold no thinking of a person. The report is
artifacts/shortcuts/NAME/report.json."""

import argparse
import asyncio
import dataclasses
import json
import statistics
import tempfile
from pathlib import Path
from typing import Any

import httpx
from bench_everyday import provider

from zoro import approval_view
from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.evals.everyday import website
from zoro.memory import shortcuts
from zoro.memory.replay import SkillReplayProvider, replay_config
from zoro.memory.service import MemoryService
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.session import open_session, run_goal

GOAL = "Go to {site}/shop, search for {thing}, and show me what they have."


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", choices=["Fast", "Balanced", "Deep"])
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int, default=50_000)
    args = parser.parse_args()
    asked = 0

    async def yes(pending: PendingApproval) -> ApprovalDecision:
        nonlocal asked
        asked += 1
        await approval_view.resolve(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    def row(state: AgentState, why: list[str]) -> dict[str, Any]:
        done = [u for u in state.usage if u.provider != "skill-replay"]
        return {
            "status": state.status.value,
            "seconds": round(state.elapsed_ms / 1000, 3),
            "model_calls": len(done),
            "tokens": sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in done),
            "tools": [r.call.name for r in state.tool_calls],
            "handed_over": why,
            "answer": (state.final_result or "")[:200],
        }

    async def build(client: httpx.AsyncClient) -> Any:
        return await provider(client, args)

    rows: dict[str, list[dict[str, Any]]] = {"model": [], "shortcut": []}
    with website() as (site, _), tempfile.TemporaryDirectory(prefix="zoro-shortcut-") as temp:
        memory = await MemoryService.open(Path(temp) / "memory.db")
        async with open_session(
            RuntimeConfig(timeout_seconds=180, max_input_bytes=DEFAULT_MAX_INPUT_BYTES),
            model=args.model,
            base_url="",
            api_key="",
            artifact_root=Path(temp) / "records",
            headless=True,
            trusted_destinations=(site,),
            provider_factory=build,
            web=True,
            clipboard=False,
        ) as session:
            session = dataclasses.replace(session, memory=memory)
            for thing in ("lamp", "desk", "clip"):
                state = AgentState(goal=GOAL.format(site=site, thing=thing))
                await run_goal(session, state, yes)
                rows["model"].append(row(state, []))
            kind = memory.kind
            print(f"the same steps {kind.times if kind else 0} times in a row")
            if kind is not None:
                await memory.save_skill(kind.draft, "search the shop", "")
            for thing in ("floor", "lamp", "desk"):
                found = shortcuts.match(
                    GOAL.format(site=site, thing=thing), await memory.phrases(None)
                )
                if found is None:
                    print("no sentence matched")
                    continue
                ready = await memory.skill_for_replay(found[0].skill_id, found[1], None)
                names = [s.name for s in session.registry.specs()]
                steps = SkillReplayProvider(ready, names, hand_over=True)
                why: list[str] = []
                first = (steps, replay_config(ready, session.config), why.append)
                state = AgentState(goal=GOAL.format(site=site, thing=thing))
                await run_goal(dataclasses.replace(session, first=first), state, yes)
                rows["shortcut"].append(row(state, why))
        await memory.close()
    middle = {k: statistics.median(r["seconds"] for r in v) for k, v in rows.items() if v}
    out = Path("artifacts/shortcuts") / args.name
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps({"rows": rows, "median_s": middle}, indent=1))
    for kind_name, listed in rows.items():
        for r in listed:
            print(
                f"{kind_name:9} {r['status']:10} {r['seconds']:7.2f} s  model calls "
                f"{r['model_calls']}  tokens {r['tokens']:6}  {r['handed_over'] or ''}"
            )
    print("median", middle, "approvals", asked)


if __name__ == "__main__":
    asyncio.run(main())
