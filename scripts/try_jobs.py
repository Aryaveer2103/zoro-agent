"""Three real jobs at once through the window's own core (docs/BENCHMARKS.md).

    python scripts/try_jobs.py --model groq:openai/gpt-oss-20b
    python scripts/try_jobs.py --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N

Round 1: one job reads a public page, one sorts files in a folder, one counts in another folder.
Round 2: one job loses its browser, one waits for an answer that never comes, one is at its limit.
The files are throwaway ones and are checked on the disk. The script answers a card only when it
is a file change inside the folder of the job that asks; it says no to everything else."""

import argparse
import asyncio
import json
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import ModelChoice
from zoro.session import open_session
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog
from zoro.task.run import Habits, save_habits
from zoro.tools.browser.on_demand import OnDemandBrowser

PAGE = "https://example.com"


class StandIn:
    """Fixed answers by the words of the goal, half a second each: it shows Zoro's own part."""

    async def generate(self, request):
        goal, seen = request.context["goal"], len(request.context.get("observations") or [])
        await asyncio.sleep(0.5)
        steps = []
        if "main heading" in goal:
            steps = [("browser.navigate", {"url": PAGE})]
        elif "compare" in goal:
            steps = [("browser.navigate", {"url": u}) for u in (PAGE, f"{PAGE}/?second=1", PAGE)]
        elif goal.startswith("Move"):
            moves = [{"from": n, "to": f"pictures/{n}"} for n in ("a.jpg", "b.jpg")]
            steps = [("workspace.organise", {"moves": moves})]
        elif goal.startswith("Rename"):
            steps = [("workspace.organise", {"moves": [{"from": "notes.txt", "to": "old.txt"}]})]
        elif "lines" in goal:
            steps = [("workspace.read", {"path": "list.txt"})]
        usage = Usage(provider="stand-in", model="stand-in", input_tokens=900, output_tokens=20)
        if seen < len(steps):
            name, arguments = steps[seen]
            call = {"kind": "tool", "call": {"name": name, "arguments": arguments}}
            return Generation(data=call, usage=usage)
        return Generation(data={"kind": "finish", "result": "Example Domain, 37"}, usage=usage)


class OneByOne:
    def __init__(self, inner):
        self.inner, self.turn = inner, asyncio.Lock()

    async def generate(self, request):
        async with self.turn:
            return await self.inner.generate(request)


class NoWindow:
    def __getattr__(self, name):
        return lambda *_: None


class Rig:
    def __init__(self, base, model):
        self.base, self.model = base, model
        self.core = ShellCore(EventLog(), NoWindow(), arming_s=0.0)
        self.core.task_folder = base / "data"
        self.core.task_folder.mkdir()
        self.core.jobs.opener = self.opened
        self.sessions, self.answers = {}, []

    @asynccontextmanager
    async def opened(self, folder=None, change=False):
        async def same(_):
            return self.model

        config = RuntimeConfig(max_iterations=12, timeout_seconds=240)
        given = dict(workspace_root=folder, workspace_write_root=folder if change else None)
        options = dict(model="", base_url="", api_key="", provider_factory=same, headless=True)
        browser = dict(browser_factory=OnDemandBrowser, web=True)
        async with open_session(
            config, artifact_root=self.base / "runs", **options, **given, **browser
        ) as session:
            self.sessions[folder.name if folder else "window"] = session
            yield session

    def view(self):
        return self.core._log.read(0)["view"]

    def job(self, start):
        return next(j for j in self.view()["jobs"]["list"] if j["goal"].startswith(start))

    async def until(self, check, limit=300):
        async with asyncio.timeout(limit):
            while not check():  # noqa: ASYNC110 (as the window looks)
                await asyncio.sleep(0.02)

    async def answer(self, leave=None):
        """The person at the card, until cancelled. `leave`: the goal whose card stays open."""
        while True:
            card = self.view()["approval"]
            if card is not None and not (leave and card.get("job", "").startswith(leave)):
                yes = card["tool"].startswith("workspace.")
                self.answers.append((card.get("job"), card["tool"], yes))
                (self.core.approve if yes else self.core.deny)(card["call_id"])
            await asyncio.sleep(0.05)


def folders(base):
    photos, numbers = base / "photos", base / "numbers"
    photos.mkdir()
    numbers.mkdir()
    for name in ("a.jpg", "b.jpg", "notes.txt"):
        (photos / name).write_text(name)
    (numbers / "list.txt").write_text("".join(f"row {n}\n" for n in range(37)))
    return photos, numbers


async def rounds(base, model):
    rig = Rig(base, model)
    serving = asyncio.create_task(rig.core.serve(rig.opened))
    await rig.until(lambda: rig.view().get("ready"))
    core, results = rig.core, {}
    person = asyncio.create_task(rig.answer())
    photos, numbers = folders(base)

    began = time.perf_counter()
    core.submit(f"What is the main heading of {PAGE}? Open it and answer with the heading only.")
    core.jobs.use_folder(photos, True)
    core.jobs.start("Move every .jpg file into a new folder called pictures. Leave the rest.")
    core.jobs.use_folder(numbers, False)
    core.jobs.start("How many lines does list.txt have? Read it and answer with the number.")
    most = 0
    while core.running or core.jobs.running():
        most = max(most, core.running + len(core.jobs.running()))
        await asyncio.sleep(0.02)
    pictures = sorted(p.relative_to(photos).as_posix() for p in photos.rglob("*") if p.is_file())
    ended = [rig.view()["result"], rig.job("Move"), rig.job("How")]
    receipts = [r["receipt"] for r in ended]
    results["three at once"] = {
        "status": [
            rig.view()["result"]["status"],
            rig.job("Move")["status"],
            rig.job("How")["status"],
        ],
        "at the same time": most,
        "seconds": round(time.perf_counter() - began, 1),
        "seconds of work": round(sum(r["seconds"] for r in receipts), 1),
        "page job right": "Example Domain" in rig.view()["result"]["answer"],
        "file job right": pictures == ["notes.txt", "pictures/a.jpg", "pictures/b.jpg"],
        "count job right": "37" in rig.job("How")["answer"],
        "tokens": [r["tokens"] for r in receipts],
        "lines": [r["line"] for r in ended if r["status"] != "completed"],
    }
    person.cancel()
    print(json.dumps(results, indent=1), flush=True)

    # Round 2. The limit goes into the settings after the other two have read theirs.
    person = asyncio.create_task(rig.answer(leave="Rename"))
    core.jobs.dismiss(rig.job("Move")["id"])
    core.jobs.dismiss(rig.job("How")["id"])
    core.submit(f"Open {PAGE}, then open {PAGE}/?second=1 and compare the two headings.")
    core.jobs.use_folder(photos, True)
    core.jobs.start("Rename notes.txt to old.txt.")
    await rig.until(lambda: rig.job("Rename")["fuel"] is not None)
    save_habits(core.task_folder, Habits(token_limit=1000))
    core.jobs.use_folder(numbers, False)
    core.jobs.start("Count the lines of list.txt.")
    browser = rig.sessions["window"].browser
    await rig.until(lambda: browser._now is not None and browser._now._browser is not None)
    await browser._now._browser.close()  # As if it had crashed in the middle of the job.
    await rig.until(lambda: not core.running and rig.job("Rename")["status"] == "waiting")
    await rig.until(lambda: rig.job("Count")["status"] not in ("running", "created"))
    results["one of each trouble"] = {
        "lost its browser": rig.view()["result"]["status"],
        "still waiting for you": rig.job("Rename")["status"],
        "at its limit": rig.job("Count")["line"],
        "file untouched while it waits": (photos / "notes.txt").exists(),
    }
    person.cancel()
    core.jobs.stop_all()
    await rig.until(lambda: not core.jobs.running())
    results["one of each trouble"]["after stop all"] = rig.job("Rename")["status"]
    results["cards answered"] = rig.answers
    core.quit()
    await serving
    return results


async def run(args):
    choice = ModelChoice.parse(args.model or "groq:none")
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=120)) as client:
        if args.stand_in:
            model = StandIn()
        elif choice.adapter == "chatgpt":
            from zoro.evals.chatgpt import signed_in_provider

            model = await signed_in_provider(client, choice.model, args.ledger, args.token_cap)
            model = OneByOne(model)  # The token counter of the tests takes one call at a time.
        else:
            model = ModelHub(client, rate_limit_wait_s=60)
            await model.initialize(choice)
        with tempfile.TemporaryDirectory(prefix="zoro-jobs-") as folder:
            print(json.dumps(await rounds(Path(folder), model), indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="")
    parser.add_argument(
        "--stand-in", action="store_true", help="No model: fixed answers, no tokens"
    )
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    args = parser.parse_args()
    if args.model.startswith("chatgpt:") and not (args.ledger and args.token_cap):
        parser.error("ChatGPT requires --ledger and --token-cap")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
