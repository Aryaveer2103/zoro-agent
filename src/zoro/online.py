"""Whether there is a network at all. Only the standard library: the background service uses it."""

import contextlib
import sys
from collections.abc import Callable

# What a model provider reports when nothing answered.
LOST = frozenset({"provider_unavailable", "provider_timeout"})
LONGEST_S = 900.0


def lost(code: str) -> bool:
    """Whether a task ended because its model could not be reached, not for any other reason."""
    return code in LOST or (code.startswith(("provider_", "engine_")) and not online())


def online() -> bool:
    """A route to somewhere. Where the system does not tell (not Linux): yes."""
    if sys.platform != "linux":
        return True
    for table in ("/proc/net/route", "/proc/net/ipv6_route"):
        with contextlib.suppress(OSError), open(table, encoding="ascii") as file:
            for line in file:
                parts = line.split()
                # Some links, such as PPP, have no gateway. 0x200: a route that refuses.
                if len(parts) >= 8 and parts[1] == parts[7] == "00000000" and parts[0] != "lo":
                    if not int(parts[3], 16) & 0x200:
                        return True
                if len(parts) == 10 and parts[0] == "0" * 32 and parts[9] != "lo":
                    return True
    return False


async def back(
    tell: Callable[[str], None], *, longest: float = LONGEST_S, every: float = 2.0
) -> bool:
    """D211: the network is gone while a model is asked. Wait for it, in sight of the person, who
    can stop the task at any time. False: there is a network (so that was not it), or it did not
    come back in time."""
    import asyncio  # Only here: the background service stays small.

    if online():
        return False
    tell("No network. Your task and its finished steps are kept; I go on when it is back")
    waited = 0.0
    while waited < longest:
        await asyncio.sleep(every)
        waited += every
        if online():
            await asyncio.sleep(every)  # Names are found again a moment later.
            tell("The network is back, so I go on")
            return True
    return False
