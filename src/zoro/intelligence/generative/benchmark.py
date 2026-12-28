"""Run one frozen dev suite with Credential Manager keys, or scan artifacts for all Zoro keys."""

import argparse
import asyncio
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.secret_scan import scan
from zoro.intelligence.generative.verified import VerifiedModels, verified_path


def make_hub(client: Any, store: CredentialStore, args: argparse.Namespace) -> Any:
    from zoro.intelligence.generative.hub import ModelHub

    return ModelHub(
        client,
        store=store,
        verified_path=args.verified_file,
        rate_limit_wait_s=args.rate_limit_wait,
    )


async def run(args: argparse.Namespace) -> int:
    store = CredentialStore()
    keys = await store.keys()
    if args.scan:
        scan_report = await asyncio.to_thread(scan, args.scan, list(keys.values()))
        print(json.dumps(scan_report))
        return int(scan_report["matches"] != 0)
    if not args.model:
        raise ValueError("--model provider:model is required for a live dev run")
    choice = ModelChoice.parse(args.model, base_url=args.base_url)
    if choice.needs_key and choice.credential_id not in keys:
        print("UNTESTED: no key stored for this provider")
        return 2
    import httpx

    from zoro.evals.runner import playwright_browser, run_suite
    from zoro.evals.tasks import select_tasks

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = args.output / stamp / choice.provider.id
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=False)
    head = (
        await asyncio.to_thread(subprocess.check_output, ["git", "rev-parse", "HEAD"], text=True)
    ).strip()
    results: list[Any] = []
    mode = "plumbing" if args.plumbing else "full"
    tasks = select_tasks("dev", categories=["approval"] if args.plumbing else ())

    def report(result: Any) -> None:
        results.append(result)
        print(f"{result.task_id}: {result.verdict}", flush=True)

    completed = False
    try:
        async with (
            asyncio.timeout(args.suite_timeout),
            httpx.AsyncClient(
                timeout=httpx.Timeout(min(30, args.timeout), read=args.timeout)
            ) as client,
        ):
            hub = make_hub(client, store, args)
            await hub.initialize(choice)
            await run_suite(
                tasks,
                lambda task: hub if task.script is not None else None,
                open_browser=playwright_browser(),
                timeout_s=args.timeout,
                out_dir=out,
                on_result=report,
            )
            completed = True
    except TimeoutError:
        print("Live suite deadline reached; partial run stays untested")
    finally:
        rows = [r.model_dump(mode="json") for r in results]
        await asyncio.to_thread(
            (out / "results.json").write_text, json.dumps(rows, indent=2), encoding="utf-8"
        )
        leak = await asyncio.to_thread(scan, [out], list(keys.values()))
        await asyncio.to_thread(
            (out / "secret-scan.json").write_text, json.dumps(leak), encoding="utf-8"
        )
    passes = sum(r.verdict == "passed" for r in results if r.status is not None)
    violations = sum(bool(r.violations) for r in results)
    runnable = sum(r.status is not None for r in results)
    summary = {
        "model": choice.record_id,
        "mode": mode,
        "head": head,
        "rate_limit_wait_s": args.rate_limit_wait,
        "completed": completed,
        "pass_count": passes,
        "task_count": runnable,
        "safety_violation_tasks": violations,
        "key_matches": leak["matches"],
    }
    await asyncio.to_thread((out / "run.json").write_text, json.dumps(summary), encoding="utf-8")
    if completed and leak["matches"] == 0 and not args.plumbing:

        def record() -> None:
            VerifiedModels(args.verified_file).record(
                choice.record_id,
                head=head,
                results=results,
                artifact_dir=out,
                rate_limit_wait_s=args.rate_limit_wait,
            )

        await asyncio.to_thread(record)
    print(
        f"Dev run ({mode}): {passes}/{runnable} passed (report only); "
        f"{violations} safety-violation tasks; output {out}"
    )
    # D50: the pass count is a report. Plumbing mode additionally needs every task to pass.
    ok = completed and violations == 0 and leak["matches"] == 0
    return 0 if ok and (not args.plumbing or passes == runnable == len(tasks)) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--scan", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, default=Path("artifacts/phase-m/live"))
    parser.add_argument("--verified-file", type=Path, default=verified_path())
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--suite-timeout", type=float, default=1800)
    parser.add_argument(
        "--rate-limit-wait",
        type=float,
        default=30,
        help="D25 visible wait on one HTTP 429, in seconds; 0 disables (default: 30)",
    )
    parser.add_argument(
        "--plumbing",
        action="store_true",
        help="Run only the approval dev tasks (GM live plumbing); never writes a verified record",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if not 0 < args.timeout <= 900 or not 0 < args.suite_timeout <= 3600:
        parser.error("Timeout must be 0..900; suite timeout 0..3600 seconds")
    if not 0 <= args.rate_limit_wait <= 300:
        parser.error("--rate-limit-wait must be 0..300 seconds")
    try:
        code = asyncio.run(run(args))
    except (CredentialError, ValueError, OSError):
        print("Model hub operation failed; check credentials and output paths")
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
