"""The in-process readiness probe cannot consume a user action or bypass discovery."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.tool_rpc import ToolChannel, _mac, pb


@asynccontextmanager
async def channel_pool(members, *, bad=False, direct=False):
    key = b"x" * 32
    directory = SimpleNamespace(allowed=AsyncMock(side_effect=members), close=AsyncMock())
    pool = ToolChannel(
        "exercise",
        ["127.0.0.1:25600", "127.0.0.1:25610"],
        key,
        directory=None if direct else directory,
    )
    probes = []

    def signer(peer):
        async def ready(value, **options):
            assert isinstance(value, pb.Challenge)
            assert options == {"timeout": 0.8, "wait_for_ready": False}
            probes.append((peer.index, value.nonce))
            proof = pb.ServiceProof(
                issuer=peer.identity,
                audience="erms/exercise/agent",
                nonce=value.nonce,
                sent_at_ms=time.time_ns() // 1000000,
            )
            proof.mac = _mac(b"y" * 32 if bad else key, "Ready", proof, value)
            return pb.Readiness(proof=proof)

        return ready

    try:
        for peer in pool._pool:
            peer.stub = SimpleNamespace(Ready=signer(peer), Read=AsyncMock(), Submit=AsyncMock())
        yield pool, probes
    finally:
        for peer in pool._pool:
            peer.stub.Read.assert_not_awaited()
            peer.stub.Submit.assert_not_awaited()
        await pool.close()
        if not direct:
            directory.close.assert_awaited_once()


def test_first_channel_reuses_verified_peer_but_still_checks_directory():
    async def scenario():
        async with channel_pool([{25610}, {25600, 25610}, {25610, 25600}]) as (pool, probes):
            await pool.prepare()
            assert pool._stats["prepared"] == 1 and pool._stats["ready"] == 1
            assert not pool._slots.locked() and not pool._lock.locked()
            assert (await pool._select()).index == 1 and len(probes) == 1
            assert (await pool._select()).index == 0 and len(probes) == 2
            assert pool._directory.allowed.await_count == 3

    asyncio.run(scenario())


def test_withdrawal_and_expiration_need_a_new_signed_probe():
    async def scenario():
        async with channel_pool([{25600}, set(), {25600}, {25600}]) as (pool, probes):
            await pool.prepare()
            with pytest.raises(HTTPException) as caught:
                await pool._select()
            assert caught.value.status_code == 503
            assert (await pool._select()).index == 0
            pool._pool[0].ready_until = 0
            assert (await pool._select()).index == 0
            assert len(probes) == len(set(probes)) == 3

    asyncio.run(scenario())


def test_signature_denial_stops_startup():
    async def scenario():
        async with channel_pool([{25610}], bad=True) as (pool, probes):
            with pytest.raises(HTTPException) as caught:
                await pool.prepare()
            assert caught.value.status_code == 503
            assert len(probes) == pool._stats["identity_denied"] == 1
            assert not pool._stats["prepared"] and not any(p.ready_until for p in pool._pool)

    asyncio.run(scenario())


def test_transient_empty_list_never_enables_static_fallback():
    async def scenario():
        async with channel_pool([set(), {25610}]) as (pool, probes):
            await pool.prepare()
            assert [n for n, _ in probes] == [1]
            assert pool._stats["no_ready_endpoint"] == 1 and pool._stats["prepared"] == 1

    asyncio.run(scenario())


def test_cancellation_releases_selection_and_never_dispatches():
    async def scenario():
        started = asyncio.Event()

        async def block(_):
            started.set()
            await asyncio.Event().wait()

        async with channel_pool(block) as (pool, probes):
            work = asyncio.create_task(pool.prepare())
            await asyncio.wait_for(started.wait(), 1)
            work.cancel()
            with pytest.raises(asyncio.CancelledError):
                await work
            assert not probes and not pool._lock.locked() and not pool._stats["prepared"]

    asyncio.run(scenario())


def test_preparation_is_bounded():
    async def scenario():
        async def unavailable(_):
            raise TimeoutError()

        async with channel_pool(unavailable) as (pool, probes):
            with pytest.raises(RuntimeError) as caught:
                await pool.prepare()
            assert isinstance(caught.value.__cause__, TimeoutError)
            assert not probes and not pool._lock.locked()

    asyncio.run(scenario())


def test_static_channels_do_not_start_discovery():
    async def scenario():
        async with channel_pool([], direct=True) as (pool, probes):
            await pool.prepare()
            assert not probes and not pool._stats

    asyncio.run(scenario())
