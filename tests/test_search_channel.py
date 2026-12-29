"""The supervisor can prepare a signed gateway, never a user request."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend import delegation, graph
from backend.agents import scheduler
from backend.enjoy import live
from backend.telemetry import current_run
from backend.tool_rpc import BASE, _read_stage
from tests.test_tool_prepare import channel_pool


@contextmanager
def turn(pool, *, delegated=True, cloud=True):
    run = SimpleNamespace(stages={})
    bindings = [
        (live, SimpleNamespace(delegated=delegated, rpc=pool)),
        (graph.retriever, SimpleNamespace(cloud_only=cloud)),
        (current_run, run),
        (delegation.request_id, str(uuid4())),
    ]
    tokens = [(var, var.set(value)) for var, value in bindings]
    try:
        yield run
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def observed(pool):
    started = asyncio.Event()
    done = asyncio.Event()
    original = pool._prime_search

    async def capture():
        started.set()
        try:
            return await original()
        finally:
            done.set()

    pool._prime_search = capture
    return started, done


def test_signed_probe_is_isolated_and_does_not_advance_rotation():
    async def scenario():
        async with channel_pool([]) as (pool, probes):
            seen = []

            async def listing(stats):
                seen.append(
                    (
                        live.get(),
                        graph.retriever.get(None),
                        current_run.get(),
                        delegation.request_id.get(),
                    )
                )
                return {25600}

            pool._directory.allowed = AsyncMock(side_effect=listing)
            started, done = observed(pool)
            with turn(pool) as run:
                async with scheduler._search_channel(["search", "advisor"]):
                    await done.wait()
                assert started.is_set()
                assert run.stages.keys() == {"searchReadyMs"}
                assert run.stages["searchReadyMs"] >= 0
                assert seen == [(None, None, None, "-")]
                assert pool._cursor == 0 and pool._stats["prime_ready"] == 1
                assert (await pool._select()).index == 0
                assert len(probes) == 1 and pool._directory.allowed.await_count == 2
                assert not pool._slots.locked() and not pool._lock.locked()

    asyncio.run(asyncio.wait_for(scenario(), 12))


@pytest.mark.parametrize(
    ("role", "delegated", "cloud", "static"),
    [
        ("advisor", True, True, False),
        ("route", True, True, False),
        ("booking", True, True, False),
        ("search", False, True, False),
        ("search", True, False, False),
        ("search", True, True, True),
    ],
)
def test_no_probe_for_unrelated_or_unregistered_turns(role, delegated, cloud, static):
    async def scenario():
        async with channel_pool([], direct=static) as (pool, probes):
            with turn(pool, delegated=delegated, cloud=cloud) as run:
                async with scheduler._search_channel([role]):
                    pass
                assert not run.stages and not probes and not pool._stats
                if not static:
                    pool._directory.allowed.assert_not_awaited()

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_optional_transport_absent():
    async def scenario():
        for stage in (turn(None), turn(None, delegated=False)):
            with stage as run:
                async with scheduler._search_channel(["search"]):
                    assert not run.stages

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_membership_withdrawal_between_proposal_and_tool_keeps_denial():
    async def scenario():
        async with channel_pool([{25610}, set()]) as (pool, probes):
            _, done = observed(pool)
            async with pool.search_proposal():
                await done.wait()
            assert len(probes) == 1
            with pytest.raises(HTTPException) as exc:
                await pool.request(BASE + "vector-context", None, "demo", str(uuid4()))
            assert exc.value.status_code == 503
            assert pool._directory.allowed.await_count == 2
            assert not any(p.ready_until for p in pool._pool)
            assert not pool._stats["context"]

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_new_member_needs_a_new_proof():
    async def scenario():
        async with channel_pool([{25610}, {25600}]) as (pool, probes):
            _, done = observed(pool)
            async with pool.search_proposal():
                await done.wait()
            assert pool._cursor == 0
            assert (await pool._select()).index == 0
            assert [i for i, _ in probes] == [1, 0]
            assert len({nonce for _, nonce in probes}) == 2
            assert not pool._pool[1].ready_until

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_bad_identity_cannot_authorize_a_tool_or_create_a_success_stamp():
    async def scenario():
        async with channel_pool([{25600}, {25600}], bad=True) as (pool, probes):
            _, done = observed(pool)
            with turn(pool) as run:
                async with pool.search_proposal():
                    await done.wait()
                assert "searchReadyMs" not in run.stages
                assert pool._stats["prime_unavailable"] == pool._stats["identity_denied"] == 1
                assert not any(peer.ready_until for peer in pool._pool)
                with pytest.raises(HTTPException) as exc:
                    await pool.request(BASE + "vector-context", None, "demo", str(uuid4()))
                assert exc.value.status_code == 503
                assert not pool._stats["context"] and probes
                assert run.stages.keys() == {"contextSelectMs"}

    asyncio.run(asyncio.wait_for(scenario(), 12))


@pytest.mark.parametrize("reason", ["return", "exception", "cancel"])
def test_slow_probe_is_joined_on_all_proposal_exits(reason):
    async def scenario():
        async with channel_pool([]) as (pool, probes):
            entered = asyncio.Event()
            cleaned = asyncio.Event()
            hold = asyncio.Event()

            async def blocked(stats):
                try:
                    entered.set()
                    await hold.wait()
                finally:
                    cleaned.set()

            pool._directory.allowed = AsyncMock(side_effect=blocked)

            async def attempt():
                async with pool.search_proposal():
                    await entered.wait()
                    if reason == "exception":
                        raise ValueError("invalid argument")
                    if reason == "cancel":
                        await hold.wait()

            with turn(pool) as run:
                if reason == "cancel":
                    task = asyncio.create_task(attempt())
                    await entered.wait()
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                elif reason == "exception":
                    with pytest.raises(ValueError):
                        await attempt()
                else:
                    await attempt()
                assert cleaned.is_set() and not probes and not run.stages
                assert not pool._lock.locked() and pool._stats["prime_cancelled"] == 1

    asyncio.run(asyncio.wait_for(scenario(), 12))


@pytest.mark.parametrize("resource", ["lock", "slots"])
def test_probe_never_queues_behind_business_selection_or_takes_a_slot(resource):
    async def scenario():
        async with channel_pool([]) as (pool, probes):
            gate = pool._lock if resource == "lock" else pool._slots
            held = 0
            for _ in range(1 if resource == "lock" else 12):
                await gate.acquire()
                held += 1
            try:
                assert await pool._prime_search() is False
                assert gate.locked() and not probes and pool._stats["prime_busy"] == 1
                pool._directory.allowed.assert_not_awaited()
            finally:
                for _ in range(held):
                    gate.release()

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_search_proposal_reaches_worker_in_parallel_and_a_question_does_not_dispatch():
    async def scenario():
        async with channel_pool([{25610}]) as (pool, probes):
            _, done = observed(pool)
            roles = []

            async def propose(state, role):
                roles.append(role)
                await done.wait()
                return SimpleNamespace(name="ask", args=SimpleNamespace(missing="scope"))

            s = dict(
                plan=SimpleNamespace(jobs=["search", "advisor"]),
                budget=SimpleNamespace(notify=lambda value: None),
            )
            with (
                turn(pool),
                patch.object(scheduler, "propose", propose),
                patch.object(scheduler.supervisor, "question", return_value="clarify"),
            ):
                assert await scheduler.prepare(s) == {"result": "clarify"}
            assert sorted(roles) == ["advisor", "search"] and len(probes) == 1

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_cancelled_read_gets_a_clock_without_a_fabricated_result():
    async def scenario():
        async with channel_pool([{25600}]) as (pool, _):
            entered = asyncio.Event()
            stopped = asyncio.Event()

            async def blocked(call, **kwargs):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()

            with turn(pool) as run, patch.object(pool._pool[0].stub, "Read", blocked):
                task = asyncio.create_task(
                    pool.request(BASE + "vector-context", None, "demo", str(uuid4()))
                )
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert set(run.stages) == {"contextSelectMs", "contextReadMs"}
                assert all(type(v) is float and v >= 0 for v in run.stages.values())
                assert stopped.is_set() and pool._stats["cancelled"] == 1
                assert not pool._stats["ok"] and not pool._slots.locked()

    asyncio.run(asyncio.wait_for(scenario(), 12))


def test_stage_names_come_from_fixed_operations_only():
    with turn(None) as run:
        for name in ("confirm", "lookup", "anything"):
            with _read_stage(name, "Read"):
                pass
        assert not run.stages
        for _ in range(2):
            with _read_stage("recall", "Select"), _read_stage("recall", "Read"):
                pass
        assert run.stages.keys() == {"recallSelectMs", "recallReadMs"}
