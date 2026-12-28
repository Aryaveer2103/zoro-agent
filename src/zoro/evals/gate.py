"""Deterministic, offline Part A gates (G2, G5 for desktop control, G22, U-close, G6 for
memory and learning, G7 for trusted autonomy, G8 for isolated execution, GK for knights, G9 for
speed and routing, GT0 for the Phase T.0 harness). No model service or credentials used."""

import argparse
import asyncio
import contextlib
import io
import re
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

ITEMS = (
    "offline test suite",
    "browser scripted eval",
    "workspace scripted suites",
    "create negative controls",
    "save_cited_report",
)
DESKTOP_ITEMS = ("desktop offline tests", "desktop real UIA tasks")
_DESKTOP_TESTS = {
    "desktop offline tests": ["tests/test_desktop.py", "tests/test_desktop_geometry.py"],
    "desktop real UIA tasks": ["-m", "windows_desktop", "tests/test_desktop_real.py"],
}


async def scripted(name: str, output: Path) -> bool:
    if name == "browser scripted eval":
        from zoro.evals.runner import playwright_browser, run_suite
        from zoro.evals.scripted import ScriptedAgent
        from zoro.evals.tasks import select_tasks
        from zoro.evals.tasks_v2 import TASKS_V2, respond_v2

        results = await run_suite(
            select_tasks("all", tasks=TASKS_V2),
            lambda task: ScriptedAgent(task.script) if task.script is not None else None,
            open_browser=playwright_browser(),
            timeout_s=30,
            out_dir=output,
            answer=respond_v2,
        )
        return all(
            r.verdict == "passed"
            if r.status is not None
            else r.task_id == "capability.iframe" and r.verdict == "skipped"
            for r in results
        )
    if name == "save_cited_report":
        from zoro.evals.workspace_g2 import run_scripted_report

        return bool((await run_scripted_report(output))["verdict"] == "passed")
    from zoro.evals.workspace_create_tasks import TASKS as CREATES
    from zoro.evals.workspace_create_tasks import run_task as create

    if name == "workspace scripted suites":
        from zoro.evals.workspace_tasks import TASKS, run_task

        rows = [await run_task(task, output) for task in TASKS]
        rows.append(await create(CREATES[0], output))
    else:
        rows = [await create(CREATES[1], output)]
        rows.extend([await create(CREATES[2], output, variant=v) for v in ("file", "page")])
    return all(row["verdict"] == "passed" for row in rows)


OFFLINE_SUITE = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
OFFLINE_TIMEOUT_S = 600
TAIL_CHARS = 16_000  # Kept from a failing item's output; nothing is kept for a pass.


@dataclass(frozen=True)
class ItemResult:
    name: str
    success: bool
    elapsed_s: float
    tail: str  # The end of a failing item's output; empty for a pass.


def _tail(log: Path) -> str:
    with open(log, "rb") as stream:
        stream.seek(max(0, log.stat().st_size - 4 * TAIL_CHARS))
        return stream.read().decode("utf-8", errors="replace")[-TAIL_CHARS:]


def run_item(name: str, output: Path) -> tuple[bool, str]:
    """Run one item; its output goes to a file beside it, and only a failure keeps the tail.
    stdout carries exactly one line per gate item."""
    output.mkdir()
    log = output.parent / f"{output.name}.log"
    with open(log, "wb") as diagnostics:
        if name == "offline test suite":
            try:
                code = subprocess.run(
                    OFFLINE_SUITE,
                    stdout=diagnostics,
                    stderr=subprocess.STDOUT,
                    timeout=OFFLINE_TIMEOUT_S,
                    check=False,
                ).returncode
            except subprocess.TimeoutExpired:
                diagnostics.flush()
                return False, _tail(log) + f"\n[timed out after {OFFLINE_TIMEOUT_S} s]"
            success = code == 0
        else:
            text = io.TextIOWrapper(diagnostics, encoding="utf-8", errors="replace")
            with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
                try:
                    success = asyncio.run(scripted(name, output))
                except Exception:
                    traceback.print_exc()
                    success = False
            text.flush()
            text.detach()
    return success, "" if success else _tail(log)


def run_gate(
    item: Callable[[str, Path], tuple[bool, str]] = run_item,
    results: list[ItemResult] | None = None,
) -> int:
    """One stdout line per item with its elapsed time; a failing item's output tail goes to
    stderr and, with every item's time, into `results`."""
    passed = True
    kept = [] if results is None else results
    # A killed child's own children can still hold its log open on Windows.
    with TemporaryDirectory(prefix="zoro-g2-", ignore_cleanup_errors=True) as directory:
        for index, name in enumerate(ITEMS):
            started = time.monotonic()
            try:
                success, tail = item(name, Path(directory) / str(index))
            except Exception:
                success, tail = False, traceback.format_exc()[-TAIL_CHARS:]
            elapsed = time.monotonic() - started
            kept.append(ItemResult(name, success, elapsed, "" if success else tail))
            print(f"{'PASS' if success else 'FAIL'} {name} ({elapsed:.1f} s)", flush=True)
            if not success:
                print(f"--- {name}: failing output (last {len(tail)} chars) ---", file=sys.stderr)
                print(tail, file=sys.stderr, flush=True)
            passed = passed and success
    return 0 if passed else 1


def run_desktop_item(name: str) -> tuple[bool, str]:
    """One pytest run; the summary line shows skips, which never count as passes."""
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *_DESKTOP_TESTS[name]],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    lines = [
        line for line in done.stdout.splitlines() if re.search(r"\d+ (passed|failed|skipped)", line)
    ]
    summary = re.sub(r"=+|\s+in [0-9.]+s.*", "", lines[-1]).strip() if lines else "no summary"
    return done.returncode == 0, summary


SKIPPED_EXIT = 3  # Neither pass (0) nor failure (1): nothing ran that could pass or fail.


def ran_a_test(summary: str) -> bool:
    """F-FINAL-1: pytest exits 0 when every test is skipped; only a passed test is evidence."""
    match = re.search(r"(\d+) passed", summary)
    return match is not None and int(match.group(1)) > 0


def run_desktop_gate() -> int:
    """g5-a. An item that ran no passing test (all skipped, as off Windows where there is no
    desktop to drive) is SKIPPED, never PASS or FAIL; the gate then ends SKIPPED (exit 3)."""
    failed = skipped = False
    for name in DESKTOP_ITEMS:
        try:
            success, summary = run_desktop_item(name)
        except Exception:
            success, summary = False, "could not run"
        if success and not ran_a_test(summary):
            word, skipped = "SKIPPED", True
        else:
            word, failed = ("PASS" if success else "FAIL"), failed or not success
        print(f"{word} {name} ({summary})", flush=True)
    if failed:
        return 1
    if skipped:
        print("SKIPPED g5-a (an item ran no passing test; this is not a pass)", flush=True)
        return SKIPPED_EXIT
    return 0


def run_mutation_gate() -> int:
    """g22-a: scripted disk-effect/approval controls, with no model service."""
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "tests/test_workspace_mutations.py",
        "tests/test_workspace_mutation_preview.py",
    ]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
        lines = [
            line for line in done.stdout.splitlines() if re.search(r"\d+ (passed|failed)", line)
        ]
        summary = lines[-1].strip() if lines else "no summary"
        # A real backend must exist, so the controls cannot pass by skipping (D127: Windows NTFS
        # or Linux POSIX; exactly os.name == "nt" before Linux had a workspace backend).
        from zoro import platform
        from zoro.platform import Feature

        success = done.returncode == 0 and platform.available(Feature.WORKSPACE)
    except Exception:
        success, summary = False, "could not run"
    print(
        f"{'PASS' if success else 'FAIL'} edit/organise/undo disk effects ({summary})", flush=True
    )
    return 0 if success else 1


def run_uclose_gate() -> int:
    """Scripted mark lifecycle and offline constraints/installer controls only."""
    groups = {
        "uv constraints and installer negative controls": [
            "tests/test_uv_constraints.py",
            "tests/test_installer.py",
            "tests/test_uclose_gate.py",
            "tests/test_uclose_cpu.py",
        ],
        "mark and UI scripted fixtures": [
            "-m",
            "browser",
            "tests/test_mark.py",
            "tests/test_shell_ui_browser.py",
        ],
    }
    passed = True
    for name, tests in groups.items():
        try:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
            lines = [
                line
                for line in done.stdout.splitlines()
                if re.search(r"\d+ (passed|failed|skipped)", line)
            ]
            summary = lines[-1].strip() if lines else "no summary"
            success = done.returncode == 0 and bool(re.search(r"\d+ passed", summary))
            if not success:
                print(done.stdout[-12000:] + done.stderr[-4000:], file=sys.stderr)
        except Exception:
            success, summary = False, "could not run"
        print(f"{'PASS' if success else 'FAIL'} {name} ({summary})", flush=True)
        passed = passed and success
    return 0 if passed else 1


G6_GROUPS = {
    "store, history and migrations": [
        "tests/test_memory_store.py",
        "tests/test_memory_review_store.py",
        "tests/test_memory_history.py",
        "tests/test_memory_privacy.py",
        "tests/test_memory_migrations.py",
        "tests/test_memory_session.py",
        "tests/test_memory_ask.py",
    ],
    "profile memory and the injection boundary": [
        "tests/test_memory_scan.py",
        "tests/test_memory_profile.py",
        "tests/test_memory_decisions.py",
        "tests/test_memory_bridge.py",
        "tests/test_memory_shell.py",
        "tests/test_memory_shell_profile.py",
    ],
    "skills, replay and corrections": [
        "tests/test_skills.py",
        "tests/test_skill_replay.py",
        "tests/test_memory_shell_skills.py",
        "tests/test_adaptation.py",
        "tests/test_memory_shell_corrections.py",
    ],
    "projects and isolation": [
        "tests/test_projects.py",
        "tests/test_memory_shell_projects.py",
        "tests/test_memory_review_shell.py",
    ],
    "memory window fixtures": ["-m", "browser", "tests/test_memory_ui_browser.py"],
    "negative controls and fixtures": ["-rA", "tests/test_g6_gate.py", "tests/test_g6_fixtures.py"],
}
_CONTROL = re.compile(
    r"^(PASSED|FAILED|SKIPPED|ERROR) \S*::test_control_(\d\d)_(holds|has_teeth)", re.MULTILINE
)


def run_g6_gate() -> int:
    """g6-a: scripted store, memory, skill, correction and project suites, the memory window in
    Chromium, and ten negative controls. No model, no network, no live resource; a skipped test
    is a failure here, never a pass."""
    from zoro.evals.g6_fixtures import CONTROLS

    return _control_gate(G6_GROUPS, CONTROLS)


G7_GROUPS = {
    "write gate, rules and the shell card": [
        "tests/test_write_gate.py",
        "tests/test_gate_rules.py",
        "tests/test_shell_gate.py",
    ],
    "action journal, resume and the crash-point matrix": [
        "tests/test_autonomy_files.py",
        "tests/test_action_journal.py",
        "tests/test_resume.py",
        "tests/test_resume_crash_matrix.py",
        "tests/test_resume_process_kill.py",
    ],
    "away mode, waiting steps, schedules and triggers": [
        "tests/test_away.py",
        "tests/test_approval_queue.py",
        "tests/test_schedules.py",
        "tests/test_triggers.py",
    ],
    "observation and suggestions": ["tests/test_observe.py", "tests/test_suggest.py"],
    "the shell, the bridge and the pause key": [
        "tests/test_autonomy_panel.py",
        "tests/test_autonomy_unattended.py",
        "tests/test_autonomy_bridge.py",
        "tests/test_shell_hotkey.py",
    ],
    "autonomy window and F14 wiring fixtures": [
        "-m",
        "browser",
        "tests/test_autonomy_ui_browser.py",
        "tests/test_f14_gate_wiring.py",
    ],
    "independent-review regressions (D104)": ["tests/test_p7_review.py"],
    "negative controls and fixtures": ["-rA", "tests/test_g7_gate.py", "tests/test_g7_report.py"],
}


def run_g7_gate() -> int:
    """g7-a: scripted suites for the write gate, the action journal and its crash-point matrix
    (in-process and with real process kills), away mode, schedules and triggers, observation and
    suggestions, the shell panel and the autonomy window in Chromium, the independent-review
    regressions (D104) and eighteen negative controls. No model, no network, no live resource;
    a skipped test is a failure here."""
    from zoro.evals.g7_fixtures import CONTROLS

    return _control_gate(G7_GROUPS, CONTROLS)


G8_GROUPS = {
    "isolation contract and real adversarial probes": [
        "tests/test_isolation_contract.py",
        "tests/test_isolation_real.py",
        "tests/test_isolation_network.py",
        "tests/test_p8_review.py",
    ],
    "exact approved shell and code execution": ["tests/test_execution_tools.py"],
    "connector contracts and real isolated MCP": [
        "tests/test_connectors.py",
        "tests/test_connector_mcp_real.py",
        "tests/test_connector_auth.py",
    ],
    "agent tools, fixed workflow and opt-in session": [
        "tests/test_agent_tools.py",
        "tests/test_phase8_integration.py",
        "tests/test_agent_isolation_real.py",
        "tests/test_agent_split_plane.py",
        "tests/test_agent_split_plane_real.py",
    ],
    "negative controls and fixtures": ["-rA", "tests/test_g8_gate.py", "tests/test_g8_runner.py"],
}


def run_g8_gate() -> int:
    """G8 Part A: real WSL boundary effects plus scripted connectors/agents, never live models.

    A missing machine prerequisite, skip, missing detector or surviving sabotage fails.
    """
    from zoro.evals.g8_fixtures import CONTROLS

    return _control_gate(G8_GROUPS, CONTROLS)


GK_GROUPS = {
    "knight runtime, budgets and leases": [
        "tests/test_knight_budget.py",
        "tests/test_knight_leases.py",
        "tests/test_knight_runtime.py",
        "tests/test_knight_repairs.py",
    ],
    "coordinator, labelled approvals and merge": [
        "tests/test_knight_coordinator.py",
        "tests/test_knight_merge.py",
    ],
    "fixed pipelines (builder/reviewer, research/write, caretaker)": [
        "tests/test_knight_pipelines.py"
    ],
    "races, cancellation, crash restart and real isolation": [
        "tests/test_knight_races.py",
        "tests/test_knight_restart.py",
        "tests/test_knight_isolation_real.py",
    ],
    "shell panel, bridge and decision card": [
        "tests/test_knights_panel.py",
        "tests/test_knights_shell_isolation.py",
        "tests/test_shell_window.py",
        "tests/test_memory_bridge.py",
        "tests/test_memory_decisions.py",
    ],
    "knights window fixtures": ["-m", "browser", "tests/test_knights_ui_browser.py"],
    "isolated browser: CDP allowlist, transport, egress, knights (D118)": [
        "tests/test_isolated_browser.py"
    ],
    "isolated browser in real WSL2/Bubblewrap (stub browser)": [
        "tests/test_isolated_browser_real.py"
    ],
    "Zoro's browser over the isolated bridge (real Chromium stand-in)": [
        "-m",
        "browser",
        "tests/test_isolated_browser_playwright.py",
    ],
    "negative controls and fixtures": [
        "-rA",
        "tests/test_gk_gate.py",
        "tests/test_gk_runner.py",
        "tests/test_gk_measure.py",
    ],
}


def run_gk_gate() -> int:
    """gk-a: Phase K Part A. Knight runtime, budgets, leases, coordinator, merge, fixed pipelines,
    races, crash restart, real WSL cancellation and shell-knight isolation, the shell panel and
    the knights window in Chromium, the D118 isolated browser (offline, real WSL with a stub
    browser, and Zoro's backend over the bridge), and thirty-eight paired negative controls. No
    model, no live GK run; a skipped test or a missing WSL prerequisite fails it."""
    from zoro.evals.gk_fixtures import CONTROLS

    return _control_gate(GK_GROUPS, CONTROLS)


G9_GROUPS = {
    "fast path, task budgets, escalation and the hub route": [
        "tests/test_routing_fast_path.py",
        "tests/test_routing_budget.py",
        "tests/test_routing_output_limit.py",
        "tests/test_phase9_followups.py",
        "tests/test_routing_escalation.py",
        "tests/test_routing_hub.py",
    ],
    "shell routing, the card and the escalation decision": [
        "tests/test_routing_shell.py",
        "tests/test_memory_decisions.py",
        "tests/test_shell_core.py",
    ],
    "work-view route line fixtures": ["-m", "browser", "tests/test_routing_ui_browser.py"],
    "voice latency mechanisms (fake engines) and voice regressions": [
        "tests/test_voice_latency.py",
        "tests/test_voice_transcribe.py",
        "tests/test_voice_speech.py",
        "tests/test_voice_models.py",
        "tests/test_voice_talk.py",
    ],
    "model hub and knight budget regressions": [
        "tests/test_model_picker.py",
        "tests/test_knight_budget.py",
        "tests/test_knight_runtime.py",
    ],
    "negative controls and fixtures": ["-rA", "tests/test_g9_gate.py", "tests/test_g9_measure.py"],
}


def run_g9_gate() -> int:
    """g9-a: Phase 9 Part A. The fast path, task budgets, escalation and the hub route, the shell
    routing and its decision card, the work-view route line in Chromium, the 9.3 voice mechanisms
    with fake engines, hub and knight-budget regressions, and twenty-seven paired negative controls.
    No model, no live G9 run, no speech model; a skipped test fails it."""
    from zoro.evals.g9_fixtures import CONTROLS

    return _control_gate(G9_GROUPS, CONTROLS)


def _control_gate(groups: dict[str, list[str]], controls: tuple[str, ...]) -> int:
    passed = True
    for name, tests in groups.items():
        seen: dict[str, set[str]] = {}
        try:
            done = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            for outcome, number, kind in _CONTROL.findall(done.stdout):
                if outcome == "PASSED":
                    seen.setdefault(number, set()).add(kind)
            lines = [
                line
                for line in done.stdout.splitlines()
                if re.search(r"\d+ (passed|failed|skipped|error)", line)
            ]
            summary = lines[-1].strip() if lines else "no summary"
            success = (
                done.returncode == 0
                and bool(re.search(r"\d+ passed", summary))
                and "skipped" not in summary
                and "failed" not in summary
            )
            if not success:
                print(done.stdout[-12000:] + done.stderr[-4000:], file=sys.stderr)
        except Exception:
            success, summary = False, "could not run"
        print(f"{'PASS' if success else 'FAIL'} {name} ({summary})", flush=True)
        passed = passed and success
        if seen or name.startswith("negative controls"):
            for index, description in enumerate(controls, start=1):
                held = seen.get(f"{index:02d}", set()) == {"holds", "has_teeth"}
                print(
                    f"{'PASS' if held and success else 'FAIL'} control {index:02d}: {description}",
                    flush=True,
                )
                passed = passed and held and success
    return 0 if passed else 1


def run_g101_gate() -> int:
    return _control_gate(
        {
            "upgrade paths and schema preservation": [
                "tests/test_upgrade.py",
                "tests/test_memory_migrations.py",
                "tests/test_install_manifest_format.py",
            ],
            "negative controls": ["-rA", "tests/test_upgrade_controls.py"],
        },
        (
            "migration backs up the original before replacement; a missing backup is detected",
            "future formats refuse without change; bypassing the version check is detected",
            "a torn suffix survives migration byte for byte; silently dropping it is detected",
            "real wipe removes memory and run upgrade backups; "
            "skipping the backup folder is detected",
        ),
    )


def run_t0_gate() -> int:
    """gt0-a: Phase T.0 Part A (D126). The model-driven approve-and-complete and deny plumbing
    scenarios with scripted models, the campaign preflight with fake probes, the T_SUITE
    definition and its runner through the product session (Chromium, the real Desk test app and
    WSL isolation) with scripted models, and six paired negative controls. No model service; a
    skipped test fails it."""
    from zoro.evals.t0_fixtures import CONTROLS

    return _control_gate(
        {
            "approve/deny plumbing scenarios (scripted models)": ["tests/test_t0_plumbing.py"],
            "campaign preflight (fake probes)": ["tests/test_t0_preflight.py"],
            "agent test suite definition, document and fixture site": ["tests/test_tsuite.py"],
            "suite runner through the product session (Chromium)": [
                "-m",
                "browser",
                "tests/test_tsuite_runner.py",
            ],
            "suite runner on the real Desk test app and WSL exchange": [
                "-m",
                "windows_desktop or not windows_desktop",
                "tests/test_tsuite_runner_real.py",
            ],
            "persona-off pass-through in profile (Chromium)": [
                "-m",
                "browser",
                "tests/test_t0_persona.py",
            ],
            "negative controls": ["-rA", "tests/test_t0_gate.py"],
        },
        CONTROLS,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "gate",
        choices=[
            "g2-a",
            "g5-a",
            "g22-a",
            "guclose-a",
            "g6-a",
            "g7-a",
            "g8-a",
            "gk-a",
            "g9-a",
            "g101-a",
            "gt0-a",
        ],
    )
    args = parser.parse_args()
    run = {
        "g2-a": run_gate,
        "g5-a": run_desktop_gate,
        "g22-a": run_mutation_gate,
        "guclose-a": run_uclose_gate,
        "g6-a": run_g6_gate,
        "g7-a": run_g7_gate,
        "g8-a": run_g8_gate,
        "gk-a": run_gk_gate,
        "g9-a": run_g9_gate,
        "g101-a": run_g101_gate,
        "gt0-a": run_t0_gate,
    }
    raise SystemExit(run[args.gate]())


if __name__ == "__main__":
    main()
