"""`zoro background on|off|status`: the same switch as in the Routines screen (D182)."""

import argparse
import asyncio
from typing import Any

from zoro.autonomy.config import data_dir
from zoro.autonomy.service import AutonomyService
from zoro.background import state, unit


def _no_model() -> Any:
    raise RuntimeError("This command uses no model")


async def _switch(wanted: str) -> str:
    folder = data_dir()
    if folder is None:
        return "There is no data folder for Zoro"
    where = state.folder(folder.parent)
    if wanted == "status":
        waits = state.load(where)
        words = "on" if await unit.running() else "off"
        due = "a routine is planned" if waits.next_job is not None else "no routine is planned"
        return f"The background service is {words}. It waits for {len(waits.waits)} things; {due}."
    service = await AutonomyService.open(folder, _no_model)
    try:
        if wanted == "on" and (problem := await unit.on(where)) is not None:
            return problem
        if wanted == "off":
            await unit.off()
        service.config.unattended.background = wanted == "on"
        await service.save()
        from zoro.background.job import plan

        await plan(service, where)
    finally:
        await service.close()
    return f"The background service is {wanted}."


def main(arguments: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="zoro background",
        description="Wait for timers, downloads and routines, also with the window closed. Off by "
        "default. It uses systemd for your user only, no root.",
    )
    parser.add_argument("wanted", choices=["on", "off", "status"])
    print(asyncio.run(_switch(parser.parse_args(arguments).wanted)))
