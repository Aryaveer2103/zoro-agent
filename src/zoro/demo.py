"""`zoro demo` (D198): a real sort, its receipt and its undo, in a folder made for it.

No account, key or model: a fixed little program proposes the steps that a model would. Everything
else is the real thing, the same tools, approval, receipt and Rewind as in any task. The folder and
Zoro's notes about it are temporary and gone at the end."""

import argparse
import asyncio
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from zoro import approval_view
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import JsonObject
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.task.run import Habits, TaskRun, rewind_task

GOAL = "Sort my folder by file type"
_KINDS = {
    "Pictures": (".jpg", ".png"),
    "Documents": (".pdf", ".docx", ".txt"),
    "Music": (".mp3",),
    "Tables": (".csv", ".xlsx"),
}
FILES = (
    "beach.jpg", "birthday.png", "cat.jpg", "contract.pdf", "letter.docx", "notes.txt",
    "invoice March.pdf", "song.mp3", "budget.csv", "guests.xlsx",
)  # fmt: skip


def look(folder: Path) -> dict[str, bytes]:
    """What is really on the disk: every file with its bytes."""
    return {
        str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()
    }


def tree(folder: Path) -> str:
    rows = []
    for name in sorted(look(folder)):
        rows.append(f"    {name}")
    return "\n".join(rows)


class Sorter:
    """Stands where a model would: it reads the folder and proposes one move per file."""

    async def generate(self, request: GenerationRequest) -> Generation:
        told: Any = request.context.get("observations")
        seen: list[Any] = list(told or [])
        if not seen:
            return Generation(data=_call("workspace.list", {"path": "."}))
        if len(seen) == 1:
            entries = (seen[0].get("data") or {}).get("entries") or []
            names = [str(e.get("path", "")) for e in entries if isinstance(e, dict)]
            moves: list[JsonObject] = [
                {"from": name, "to": f"{kind}/{name}"}
                for name in names
                for kind, ends in _KINDS.items()
                if name.lower().endswith(ends)
            ]
            return Generation(data=_call("workspace.organise", {"moves": list(moves)}))
        if seen[-1].get("error"):
            return Generation(data={"kind": "fail", "reason": "The files were not moved"})
        proof = str(seen[-1].get("call_id"))
        return Generation(
            data={"kind": "finish", "result": "Sorted by type.", "evidence_call_ids": [proof]}
        )


def _call(name: str, arguments: JsonObject) -> JsonObject:
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


async def demo(
    ask: Callable[[str], bool], say: Callable[[str], None], place: Path | None = None
) -> Literal["undone", "declined", "failed"]:
    """`undone`: sorted, taken back, and byte for byte as it was before."""
    from zoro.session import open_session, run_goal
    from zoro.tools.browser.on_demand import OnDemandBrowser

    with tempfile.TemporaryDirectory(prefix="zoro-demo-", dir=place) as temporary:
        folder, data = Path(temporary, "Downloads"), Path(temporary, "zoro")
        await asyncio.to_thread(_fill, folder, data)
        before = await asyncio.to_thread(look, folder)
        say(f"A folder made for this demo, {folder}:\n{tree(folder)}\n\nTask: {GOAL}\n")
        state = AgentState(goal=GOAL)
        refused: list[bool] = []

        async def answer(pending: PendingApproval) -> ApprovalDecision:
            view = await approval_view.resolve(pending)
            say("Zoro asks before it changes anything. This is the whole plan:")
            say("\n".join(f"    {line}" for line in view.details))
            yes = await asyncio.to_thread(ask, "Do this? [yes/no] ")
            refused.append(not yes)
            return ApprovalDecision(call_id=pending.call.id, approved=yes)

        async def model(_: Any) -> Sorter:
            return Sorter()

        async with open_session(
            RuntimeConfig(max_iterations=5, timeout_seconds=60),
            model="demo",
            base_url="",
            api_key="",
            provider_factory=model,
            artifact_root=data / "runs",
            headless=True,
            browser_factory=OnDemandBrowser,  # Never needed, so never started.
            workspace_root=folder,
            workspace_write_root=folder,
        ) as session:
            task = TaskRun(session, state, data, habits=Habits())
            await run_goal(task.wrap(session), state, answer)
            receipt = await task.end()
        if state.status != Status.COMPLETED:
            same = bool(await asyncio.to_thread(look, folder) == before)
            why = state.failures[-1].message if state.failures else "you said no"
            say(f"\nNot sorted: {why}. " + ("Nothing was changed." if same else "Files CHANGED!"))
            return "declined" if same and any(refused) else "failed"
        say(f"\nDone. The folder now:\n{tree(folder)}\n\nThe receipt:")
        say("\n".join(f"    {line}" for line in receipt.lines()))
        await asyncio.to_thread(ask, "\nNow take it all back? [yes] ")
        back = await rewind_task(data, state.task_id)
        same = bool(await asyncio.to_thread(look, folder) == before)
        say(f"\nTaken back ({len(back.done)} step):\n{tree(folder)}")
        say(
            "\nEvery file is where it was, byte for byte."
            if same
            else "\nNOT the same as before. Please report this."
        )
        return "undone" if same else "failed"


def _fill(folder: Path, data: Path) -> None:
    folder.mkdir()
    data.mkdir(mode=0o700)
    for number, name in enumerate(FILES):
        (folder / name).write_bytes(f"{name}: made for zoro demo\n".encode() * (number + 1))


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro demo", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--yes", action="store_true", help="answer the questions yourself: yes")
    args = parser.parse_args(argv)

    def ask(words: str) -> bool:
        if args.yes:
            print(f"{words}yes")
            return True
        try:
            return input(words).strip().casefold() in ("y", "yes")
        except EOFError:
            return False

    ended = asyncio.run(demo(ask, print))
    if ended == "undone":
        print("That was real, only the folder was not yours. Next: zoro doctor")
    raise SystemExit(1 if ended == "failed" else 0)
