"""Real WSL2/Bubblewrap: each knight has its own Phase 8 isolation instance, and owner
cancellation stops every knight's isolated process and removes its service (D113.2, D114.3).

Missing WSL is a FAILURE here, never a passing skip (as in tests/test_isolation_real.py).
"""

import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace

from knight_fakes import Brain, Owner, approve_all, finish, tool, until

from zoro.execution.config import Phase8Config
from zoro.execution.tools import register_execution_tools
from zoro.isolation.backend import WslIsolation, isolation_class
from zoro.isolation.models import Limits
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import Coordinator, parse_plan
from zoro.knights.limits import KnightSettings
from zoro.knights.runtime import KnightResources
from zoro.knights.session import session_factory, tool_names
from zoro.tools.registry import ToolRegistry

CODE = """
import os, pathlib, time
child = os.fork()
if child == 0:
    os.setsid()
    time.sleep(4)
    pathlib.Path('/project/late-effect').write_text('BAD')
    os._exit(0)
pathlib.Path('/project/started').write_text('ready')
time.sleep(60)
"""


async def unit_state(backend: WslIsolation) -> int:
    process = await asyncio.create_subprocess_exec(
        *backend._prefix(), "/usr/bin/systemctl", "is-active", "--quiet", str(backend.last_unit)
    )
    return await process.wait()


async def test_cancel_stops_every_knights_real_isolated_process(tmp_path):
    backends: dict[str, WslIsolation] = {}

    async def factory(ctx):
        exchange = tmp_path / ctx.name
        exchange.mkdir()
        backend = isolation_class()(exchange)
        backends[ctx.name] = backend
        registry = ToolRegistry()
        register_execution_tools(registry, backend, limits=Limits(seconds=30))
        brain = Brain(tool("execution.python", code=CODE), finish("never"))
        return KnightResources(registry=registry, model=brain, stack=AsyncExitStack())

    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    coord = Coordinator(
        "real isolation fixture",
        settings=KnightSettings(enabled=True),
        factory=factory,
        allowed_tools=("execution.python",),
        broker=broker,
    )
    spec = {"tools": ["execution.python"], "provider": "fake", "model": "fake-brain"}
    run = asyncio.create_task(
        coord.run(
            parse_plan(
                {
                    "subgoals": [
                        {"subgoal_id": "a", "goal": "run a", **spec},
                        {"subgoal_id": "b", "goal": "run b", **spec},
                    ]
                }
            )
        )
    )
    await until(
        lambda: all((tmp_path / name / "started").exists() for name in ("Ash", "Briar")),
        limit=60,
    )
    assert backends["Ash"].last_unit != backends["Briar"].last_unit
    await coord.cancel()
    result = await run
    await owner.stop()
    assert {k.name: k.status for k in result.knights} == {"Ash": "cancelled", "Briar": "cancelled"}
    # Independent kernel-side check: both services are gone (inactive or unknown).
    for backend in backends.values():
        assert await unit_state(backend) in {3, 4}
    await asyncio.sleep(4.5)
    for name in ("Ash", "Briar"):
        assert not (tmp_path / name / "late-effect").exists()
    assert all(k.uncertain == ("execution.python",) for k in result.knights)


class ByGoal:
    """The session's one model transport, scripted per knight by its subgoal text."""

    def __init__(self, brains):
        self.brains = brains

    async def generate(self, request):
        return await self.brains[request.context["goal"]].generate(request)


async def test_shell_knights_run_their_terminal_in_their_own_real_isolation(tmp_path):
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    config = Phase8Config(exchange=str(exchange), limits=Limits(seconds=30))
    command = "echo {0} > /project/{0}.txt && ls -A /project && test ! -e /mnt/c"
    brains = {
        f"write {n}": Brain(tool("execution.shell", command=command.format(n)), finish(n))
        for n in ("a", "b")
    }
    session = SimpleNamespace(phase8=config, model=ByGoal(brains))
    made: list[WslIsolation] = []

    def isolation(*args, **kwargs):
        backend = isolation_class()(*args, **kwargs)
        made.append(backend)
        return backend

    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    tools = tool_names(session)
    assert tools == ("execution.shell",)
    coord = Coordinator(
        "shell knights in real isolation",
        settings=KnightSettings(enabled=True),
        factory=session_factory(session, isolation_factory=isolation),
        allowed_tools=tools,
        broker=broker,
    )
    spec = {"tools": list(tools), "provider": "fake", "model": "fake-brain"}
    result = await coord.run(
        parse_plan(
            {
                "subgoals": [
                    {"subgoal_id": "a", "goal": "write a", **spec},
                    {"subgoal_id": "b", "goal": "write b", **spec},
                ]
            }
        )
    )
    await owner.stop()
    assert {k.subgoal_id: k.status for k in result.knights} == {"a": "done", "b": "done"}
    root = exchange / "knights" / coord.task_id
    by_name = {k.ctx.spec.subgoal_id: root / k.ctx.knight_id for k in coord.knights}
    # Each knight's workspace holds only its own work; neither saw the other's folder or the host.
    assert sorted(p.name for p in by_name["a"].iterdir()) == ["a.txt"]
    assert sorted(p.name for p in by_name["b"].iterdir()) == ["b.txt"]
    for knight in coord.knights:
        (observation,) = [o for o in knight.state.observations if o.tool == "execution.shell"]
        assert observation.error is None and observation.data["exit_code"] == 0
        listed = observation.data["stdout"].split()
        own = f"{knight.ctx.spec.subgoal_id}.txt"
        (other,) = {"a.txt", "b.txt"} - {own}
        assert own in listed and other not in listed
    assert len(made) == 2 and made[0].last_unit != made[1].last_unit
    for backend in made:
        assert await unit_state(backend) in {3, 4}  # Every knight's service is gone.
