"""A child process running a knights task with the Phase 7 action journal, killed by the parent.

    python tests/pk_crash_probe.py <journal dir> <effects file> <mode>

mode `after_effect`: the knight's approved write lands (one line in the effects file), then the
knight blocks in its next model call and the probe writes READY. mode `in_flight`: the write's
intent is durable and the effect has started but not finished when READY is written. Either way
the parent kills this process; nothing here exits cleanly. The person's click is simulated by the
fixture answering the broker with source="click".
"""

import asyncio
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from knight_fakes import Brain, TextArgs, TextResult, display, finish, register_fake_templates, tool

from zoro.autonomy.journal import ActionJournal
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import Coordinator, parse_plan
from zoro.knights.limits import KnightSettings
from zoro.knights.runtime import KnightResources
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry


async def main(directory: Path, effects: Path, mode: str) -> None:
    ready = effects.with_suffix(".ready")
    forever = asyncio.Event()
    register_fake_templates()

    async def write(args: TextArgs) -> TextResult:
        if mode == "in_flight":
            ready.write_text("READY")
            await forever.wait()
        with effects.open("a", encoding="utf-8") as handle:
            handle.write(args.text + "\n")
        return TextResult(text="written")

    async def factory(ctx):
        registry = ToolRegistry()
        registry.register(
            Tool(
                "fake.write",
                "fixture write",
                TextArgs,
                TextResult,
                ActionRisk.LOCAL_WRITE,
                write,
                lambda a: display("fake.write", a),
            )
        )
        brain = Brain(tool("fake.write", text="one effect"), finish("done"))
        original = brain.generate

        async def generate(request):
            if brain.calls == 1 and mode == "after_effect":
                ready.write_text("READY")
                await forever.wait()
            return await original(request)

        brain.generate = generate  # type: ignore[method-assign]
        return KnightResources(registry=registry, model=brain, stack=AsyncExitStack())

    journal = ActionJournal(directory)
    broker = ApprovalBroker()

    async def person() -> None:
        while True:
            for ticket in broker.open_tickets():
                broker.answer(ticket.ticket_id, True, source="click")
            await broker.changed()

    clicker = asyncio.create_task(person())
    coord = Coordinator(
        "crash fixture",
        settings=KnightSettings(enabled=True),
        factory=factory,
        allowed_tools=("fake.write",),
        broker=broker,
        journal=journal,
    )
    await coord.run(
        parse_plan(
            {
                "subgoals": [
                    {
                        "subgoal_id": "a",
                        "goal": "write once",
                        "tools": ["fake.write"],
                        "provider": "fake",
                        "model": "fake-brain",
                    }
                ]
            }
        )
    )
    clicker.cancel()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))
