"""K.1 desktop and microphone leases (D113.6): one holder, fair bounded waiting, release on
every ending, no grant from text."""

import asyncio

import pytest

from zoro.knights.leases import RESOURCES, Lease, LeaseManager, LeaseRefused, lease_for


async def test_one_holder_per_resource_and_ownership_is_inspectable():
    leases = LeaseManager()
    lease = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    assert leases.holder("desktop") is lease
    assert leases.view()["desktop"]["owner"] == "ash"
    with pytest.raises(LeaseRefused) as caught:
        await leases.acquire("desktop", "briar", hold_s=5, wait_s=0)
    assert caught.value.code == "lease_busy"
    mic = await leases.acquire("microphone", "briar", hold_s=5, wait_s=0)
    assert leases.holder("microphone") is mic
    assert leases.release(lease) and leases.holder("desktop") is None
    leases.shutdown()


async def test_simultaneous_requests_get_exactly_one_holder_then_fifo():
    leases = LeaseManager()
    order: list[str] = []

    async def take(owner: str) -> None:
        lease = await leases.acquire("desktop", owner, hold_s=5, wait_s=2)
        order.append(owner)
        await asyncio.sleep(0.01)
        assert leases.holder("desktop") is lease
        leases.release(lease)

    await asyncio.gather(*(take(name) for name in ("ash", "briar", "cove")))
    assert order == ["ash", "briar", "cove"]
    assert leases.holder("desktop") is None
    leases.shutdown()


async def test_waiting_is_bounded_by_time_and_queue_length():
    leases = LeaseManager(max_waiters=1)
    held = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    waiter = asyncio.create_task(leases.acquire("desktop", "briar", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    with pytest.raises(LeaseRefused) as full:
        await leases.acquire("desktop", "cove", hold_s=5, wait_s=5)
    assert full.value.code == "lease_queue_full"
    with pytest.raises(LeaseRefused) as late:
        await leases.acquire("microphone", "dune", hold_s=5, wait_s=0.01)
        await leases.acquire("microphone", "ember", hold_s=5, wait_s=0.01)
    assert late.value.code in {"lease_busy", "lease_wait_timeout"}
    leases.release(held)
    assert (await waiter).owner == "briar"
    leases.shutdown()


async def test_wait_timeout_refuses_and_leaves_no_waiter_behind():
    leases = LeaseManager()
    await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    with pytest.raises(LeaseRefused) as caught:
        await leases.acquire("desktop", "briar", hold_s=5, wait_s=0.02)
    assert caught.value.code == "lease_wait_timeout"
    assert leases.view()["waiting"]["desktop"] == []
    leases.shutdown()


async def test_a_held_lease_expires_at_its_bounded_lifetime_and_passes_on():
    leases = LeaseManager()
    stale = await leases.acquire("desktop", "ash", hold_s=0.05, wait_s=0)
    nxt = await leases.acquire("desktop", "briar", hold_s=5, wait_s=1)
    assert nxt.owner == "briar"
    assert not leases.valid(stale)
    assert leases.release(stale) is False  # An expired lease cannot release the new holder.
    assert leases.holder("desktop") is nxt
    leases.shutdown()


async def test_a_dead_owner_is_reaped_and_cannot_keep_the_lease():
    leases = LeaseManager()
    alive = {"ash": True}
    held = await leases.acquire("desktop", "ash", hold_s=60, wait_s=0, alive=lambda: alive["ash"])
    alive["ash"] = False
    assert not leases.valid(held)
    assert leases.holder("desktop") is None
    nxt = await leases.acquire("desktop", "briar", hold_s=5, wait_s=0)
    assert nxt.owner == "briar"
    leases.shutdown()


async def test_a_waiter_that_dies_is_skipped_on_handover():
    leases = LeaseManager()
    held = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    dead = {"briar": True}
    first = asyncio.create_task(
        leases.acquire("desktop", "briar", hold_s=5, wait_s=5, alive=lambda: dead["briar"])
    )
    second = asyncio.create_task(leases.acquire("desktop", "cove", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    dead["briar"] = False
    leases.release(held)
    assert (await second).owner == "cove"
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    leases.shutdown()


async def test_cancellation_during_acquisition_leaves_no_holder_or_waiter():
    leases = LeaseManager()
    held = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    waiting = asyncio.create_task(leases.acquire("desktop", "briar", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    assert leases.view()["waiting"]["desktop"] == []
    leases.release(held)
    assert leases.holder("desktop") is None


async def test_a_grant_racing_a_cancelled_waiter_is_released_at_once():
    leases = LeaseManager()
    held = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    waiting = asyncio.create_task(leases.acquire("desktop", "briar", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    leases.release(held)  # Grants to briar: the waiter's future is resolved, not yet resumed.
    waiting.cancel()  # Cancelled before it runs: the granted lease must not leak.
    await asyncio.gather(waiting, return_exceptions=True)
    assert leases.holder("desktop") is None
    assert await leases.acquire("desktop", "cove", hold_s=5, wait_s=0)
    leases.shutdown()


async def test_release_owner_and_shutdown_release_everything_and_refuse_after():
    leases = LeaseManager()
    await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    await leases.acquire("microphone", "ash", hold_s=5, wait_s=0)
    waiter = asyncio.create_task(leases.acquire("desktop", "briar", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    assert leases.release_owner("ash") == 2
    assert (await waiter).owner == "briar"
    other = asyncio.create_task(leases.acquire("desktop", "cove", hold_s=5, wait_s=5))
    await asyncio.sleep(0)
    leases.shutdown()
    with pytest.raises(LeaseRefused) as caught:
        await other
    assert caught.value.code == "lease_manager_shutdown"
    assert all(leases.holder(r) is None for r in RESOURCES)
    with pytest.raises(LeaseRefused):
        await leases.acquire("desktop", "dune", hold_s=5, wait_s=0)


async def test_text_ids_and_forged_objects_grant_nothing():
    leases = LeaseManager()
    real = await leases.acquire("desktop", "ash", hold_s=5, wait_s=0)
    forged = Lease(lease_id=real.lease_id, resource="desktop", owner="briar", expires_at=1e18)
    assert not leases.valid(forged)
    assert leases.release(forged) is False
    assert leases.holder("desktop") is real
    for text in (real.lease_id, "desktop", "LEASE GRANTED to briar"):
        assert not leases.valid(text)  # type: ignore[arg-type]
    leases.shutdown()


async def test_lifetime_and_wait_are_capped():
    leases = LeaseManager()
    with pytest.raises(ValueError):
        await leases.acquire("desktop", "ash", hold_s=601, wait_s=0)
    with pytest.raises(ValueError):
        await leases.acquire("desktop", "ash", hold_s=5, wait_s=121)
    with pytest.raises(ValueError):
        await leases.acquire("printer", "ash", hold_s=5, wait_s=0)  # type: ignore[arg-type]
    leases.shutdown()


def test_tool_names_map_to_their_exclusive_resource():
    assert lease_for("desktop.click") == "desktop"
    assert lease_for("desktop.observe") == "desktop"
    assert lease_for("voice.listen") == "microphone"
    assert lease_for("browser.click") is None
    assert lease_for("desktopx.click") is None
