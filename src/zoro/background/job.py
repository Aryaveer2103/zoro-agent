"""One look at what is due, then the end (D182): `python -m zoro.background.job`.

The waiting service starts it when a routine's time came or a watched folder changed. Everything
heavy (a model, a browser) is loaded here, only if a routine needs it, and is gone when it ends.
The schedules, the ledger (at most once) and the read-only rules are those of the window."""

import asyncio
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from zoro.autonomy.config import data_dir
from zoro.autonomy.health import Health
from zoro.autonomy.reports import Report, Reports
from zoro.autonomy.scheduler import Scheduler
from zoro.autonomy.service import AutonomyService
from zoro.autonomy.triggers import TriggerPoller
from zoro.autonomy.unattended import Opener, runner
from zoro.background import state
from zoro.notify import Notice, notify


async def plan(service: AutonomyService, where: Path, slot: Any = None) -> None:
    """Write down for the waiting service when to look again, and which folders to watch."""
    unattended = service.config.unattended
    if not (unattended.enabled and unattended.background):
        return await asyncio.to_thread(state.plan, where, None, ())
    scheduler = Scheduler(
        service.schedules,
        service.ledger,
        _never,
        clock=service.clock,
        enabled=lambda: True,
        can_start=lambda: False,
    )
    slot = await scheduler.next_slot()
    doc = await service.schedules.load()
    folders = {
        s.trigger.path
        for s in doc.schedules
        if s.enabled and s.kind == "trigger" and s.trigger is not None
    }
    due = slot.timestamp() if slot is not None else None
    await asyncio.to_thread(state.plan, where, due, tuple(sorted(folders)))


async def _never(_: Any) -> str:
    raise RuntimeError("Planning never runs anything")


async def look(service: AutonomyService, opener: Opener, where: Path) -> list[Report]:
    told: list[Report] = []
    unattended = service.config.unattended
    if unattended.enabled and unattended.background:

        def tell(report: Report) -> None:
            Reports(service.directory).add(report)
            told.append(report)

        scheduler = Scheduler(
            service.schedules,
            service.ledger,
            runner(service, opener, told.append),
            clock=service.clock,
            enabled=lambda: True,
            can_start=lambda: True,
            health=Health(service.directory, service.clock, tell),
        )
        poller = TriggerPoller(
            scheduler,
            service.schedules,
            enabled=lambda: True,
            now=service.clock,
            remember=service.directory / "folders.json",
        )
        await poller.poll_once()
        await scheduler.tick()
    await plan(service, where)
    return told


def _opener(service: AutonomyService, artifacts: Path) -> Opener:
    from zoro import powers
    from zoro.agent.runtime import RuntimeConfig
    from zoro.intelligence.generative.hub import ModelHub
    from zoro.intelligence.generative.registry import ModelChoice
    from zoro.session import open_session
    from zoro.shell.start import load_companion, start_hub
    from zoro.tools.browser.on_demand import OnDemandBrowser

    chosen = service.config.unattended.model or load_companion()[0].model
    on = powers.load(powers.data_folder())

    async def provider(client: Any) -> Any:
        hub = ModelHub(client, rate_limit_wait_s=30)
        await start_hub(hub, ModelChoice.parse(chosen) if chosen else None)
        return hub

    def open_one(config: RuntimeConfig, folder: Path | None) -> AbstractAsyncContextManager[Any]:
        return open_session(
            config,
            model="",
            base_url="",
            api_key="",
            provider_factory=provider,
            artifact_root=artifacts,
            headless=True,
            browser_factory=OnDemandBrowser,
            workspace_root=folder,
            web=on.web,
            documents=on.documents,
        )

    return open_one


async def main() -> int:
    folder = data_dir()
    if folder is None:
        return 0

    def no_model() -> Any:
        raise RuntimeError("A routine has no write check: it cannot write")

    service = await AutonomyService.open(folder, no_model)
    try:
        if service.problem is not None:
            await asyncio.to_thread(state.plan, state.folder(folder.parent), None, ())
            return 1  # Nothing is due until the settings can be read again.
        opener = _opener(service, folder.parent / "artifacts" / "routines")
        told = await look(service, opener, state.folder(folder.parent))
    finally:
        await service.close()
    if any(r.status != "unchanged" for r in told):
        waiting = any(r.waiting for r in told)
        await notify(Notice.WAITING if waiting else Notice.ROUTINE)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
