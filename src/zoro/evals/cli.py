"""zoro-eval: run the local browser task suite; write JSON results and a text summary.

The default scripted provider makes no external model API calls. `--provider compatible`
uses the same OpenAI-compatible adapter as `zoro`, configured only by explicit flags or
ZORO_* variables.
"""

import argparse
import asyncio
import math
import os
import platform
import subprocess
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import uuid4

import httpx

from zoro.evals import measure
from zoro.evals.report import RunManifest, render, summarize
from zoro.evals.runner import ACTION_TIMEOUT_MS, TaskResult, playwright_browser, run_suite
from zoro.evals.scripted import ScriptedAgent
from zoro.evals.tasks import CATEGORIES, EvalTask, select_tasks, suite_fingerprint
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.tools.browser.representations import DEFAULT_REPRESENTATION, REPRESENTATIONS

_DEFAULT_TIMEOUT = {"scripted": 30.0, "compatible": 180.0}


def _git_revision() -> tuple[str | None, bool | None]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, timeout=5, check=True
        ).stdout
        return commit, bool(status.strip())
    except (OSError, subprocess.SubprocessError):
        return None, None


def _version(package: str) -> str:
    try:
        return version(package)
    except PackageNotFoundError:
        return "unknown"


def _list(tasks: list[EvalTask]) -> None:
    for task in tasks:
        baseline = "scripted" if task.script else "no baseline"
        print(f"{task.id:<32}{task.split:<9}{task.category:<12}{task.policy:<9}{baseline}")


def _manifest(args: argparse.Namespace, tasks: list[EvalTask], deadline_s: float) -> RunManifest:
    started = datetime.now(UTC)
    commit, dirty = _git_revision()
    selection = f"tasks={','.join(args.task)}" if args.task else f"split={args.split}"
    if args.category:
        selection += f" categories={','.join(args.category)}"
    return RunManifest(
        run_id=f"{started:%Y%m%dT%H%M%SZ}-{args.provider}-{args.representation}-{uuid4().hex[:6]}",
        started_at=started.isoformat(),
        provider=args.provider,
        model=args.model if args.provider == "compatible" else None,
        representation=args.representation,
        suite_fingerprint=suite_fingerprint(),
        selection=selection,
        task_ids=[task.id for task in tasks],
        runtime_timeout_s=deadline_s,
        action_timeout_ms=ACTION_TIMEOUT_MS,
        git_commit=commit,
        git_dirty=dirty,
        versions={
            "zoro-agent": _version("zoro-agent"),
            "playwright": _version("playwright"),
            "python": platform.python_version(),
        },
    )


async def _run(
    args: argparse.Namespace, tasks: list[EvalTask], deadline_s: float, out_dir: Path
) -> list[TaskResult]:
    async with AsyncExitStack() as stack:
        provider_for: Callable[[EvalTask], GenerativeModelProvider | None]
        if args.provider == "compatible":
            client = await stack.enter_async_context(
                httpx.AsyncClient(timeout=httpx.Timeout(min(30.0, deadline_s), read=deadline_s))
            )
            shared = CompatibleProvider(
                client,
                base_url=args.base_url,
                model=args.model,
                api_key=os.getenv("ZORO_API_KEY", ""),
                input_usd_per_million=args.input_usd_per_million,
                output_usd_per_million=args.output_usd_per_million,
            )

            def provider_for(task: EvalTask) -> GenerativeModelProvider | None:
                return shared
        else:

            def provider_for(task: EvalTask) -> GenerativeModelProvider | None:
                return ScriptedAgent(task.script) if task.script else None

        # One JSON line per task as it finishes, so an interrupted run keeps what it measured.
        sink = stack.enter_context((out_dir / "results.jsonl").open("w", encoding="utf-8"))
        done = 0

        def record(result: TaskResult) -> None:
            nonlocal done
            done += 1
            sink.write(result.model_dump_json() + "\n")
            sink.flush()
            seconds = f"{result.total_ms / 1000:.1f} s" if result.total_ms is not None else ""
            print(
                f"[{done}/{len(tasks)}] {result.task_id:<32} {result.verdict:<8} {seconds}",
                file=sys.stderr,
            )

        return await run_suite(
            tasks,
            provider_for,
            open_browser=playwright_browser(
                headless=not args.headed, representation=args.representation
            ),
            timeout_s=deadline_s,
            out_dir=out_dir,
            on_result=record,
        )


def _measure(args: argparse.Namespace) -> None:
    if not 1 <= args.repeat <= 1000:
        raise SystemExit("--repeat must be between 1 and 1000")
    started = datetime.now(UTC)
    out_dir: Path = args.output / f"{started:%Y%m%dT%H%M%SZ}-measure-{uuid4().hex[:6]}"
    out_dir.mkdir(parents=True)
    results = asyncio.run(
        measure.measure(REPRESENTATIONS, repeats=args.repeat, artifact_dir=out_dir)
    )
    text = measure.render(results)
    (out_dir / "measurements.jsonl").write_text(
        "".join(r.model_dump_json() + "\n" for r in results), encoding="utf-8"
    )
    (out_dir / "measurements.txt").write_text(text, encoding="utf-8")
    print(text)
    print(f"Results: {out_dir.resolve()}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="zoro-eval",
        description="Run Zoro's local browser task suite. The default provider makes no "
        "external model API calls. Exit status: 0 finished, 1 harness error, 2 bad configuration.",
    )
    parser.add_argument("--split", choices=["dev", "heldout", "all"], default="dev")
    parser.add_argument(
        "--task", action="append", default=[], metavar="ID", help="run one task (any split)"
    )
    parser.add_argument("--category", action="append", default=[], choices=CATEGORIES)
    parser.add_argument("--provider", choices=["scripted", "compatible"], default="scripted")
    parser.add_argument(
        "--representation",
        choices=REPRESENTATIONS,
        default=DEFAULT_REPRESENTATION,
        help="how pages are shown to the model (default: %(default)s)",
    )
    parser.add_argument("--model", default=os.getenv("ZORO_MODEL", ""))
    parser.add_argument(
        "--base-url", default=os.getenv("ZORO_BASE_URL", "http://localhost:11434/v1")
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help="per-task run deadline in seconds (default: 30 scripted, 180 compatible)",
    )
    parser.add_argument("--input-usd-per-million", type=float, metavar="USD")
    parser.add_argument("--output-usd-per-million", type=float, metavar="USD")
    parser.add_argument("--output", type=Path, default=Path("artifacts/evals"))
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--list", action="store_true", help="list the selected tasks and exit")
    parser.add_argument(
        "--measure-representations",
        action="store_true",
        help="measure every representation on fixture pages (no tasks, no model) and exit",
    )
    parser.add_argument("--repeat", type=int, default=10, help="captures per page when measuring")
    args = parser.parse_args()
    if args.measure_representations:
        _measure(args)
        return

    try:
        tasks = select_tasks(args.split, args.task, args.category)
    except ValueError as exc:
        parser.error(str(exc))
    if not tasks:
        parser.error("No tasks match this selection")
    if args.list:
        _list(tasks)
        return
    if args.provider == "compatible" and not args.model.strip():
        parser.error("Set ZORO_MODEL or pass --model; no model is silently chosen")
    timeout = args.timeout if args.timeout is not None else _DEFAULT_TIMEOUT[args.provider]
    if not 0 < timeout < math.inf:
        parser.error("--timeout must be finite and positive")
    for price in (args.input_usd_per_million, args.output_usd_per_million):
        if price is not None and not 0 <= price < math.inf:
            parser.error("Prices must be finite and nonnegative")
    manifest = _manifest(args, tasks, timeout)
    out_dir: Path = args.output / manifest.run_id
    out_dir.mkdir(parents=True)
    manifest_path = out_dir / "run.json"
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    try:
        results = asyncio.run(_run(args, tasks, timeout, out_dir))
    except KeyboardInterrupt:
        print(f"Interrupted; finished tasks are in {out_dir / 'results.jsonl'}", file=sys.stderr)
        raise SystemExit(130) from None
    manifest.finished_at = datetime.now(UTC).isoformat()
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    summary = summarize(results)
    (out_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    text = render(manifest, summary, results)
    (out_dir / "summary.txt").write_text(text, encoding="utf-8")
    print(text)
    print(f"Results: {out_dir.resolve()}", file=sys.stderr)
    raise SystemExit(1 if summary.errors else 0)


if __name__ == "__main__":
    main()
