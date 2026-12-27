"""Provider stalls, cancellation and invalid authorization in the delegated pgvector path."""

import asyncio

import pytest
from fastapi import HTTPException

from backend.contracts import InventoryFilters
from tests.test_pg_vectors import setup_engine


async def query(engine, api):
    return await engine.candidates(
        api, "整租", InventoryFilters(mode="WHOLE"), set(), None, lambda *_: True
    )


@pytest.mark.parametrize("stage", ["embedding", "rerank"])
def test_stalled_provider_and_all_waiters_finish_before_outer_deadline(stage):
    engine, api, _ = setup_engine()
    engine.timeout = 0.12
    slow = engine.embedder.embed if stage == "embedding" else engine.ranker.rerank
    original = slow.return_value

    async def stalled(*a, **kw):
        await asyncio.Event().wait()

    slow.side_effect = stalled

    async def burst():
        result = await asyncio.wait_for(
            asyncio.gather(*(query(engine, api) for _ in range(4))), 1.5
        )
        for r in result:
            assert r["ids"] == ["1", "2"]
            assert r["trace"]["timeoutStage"] == stage and r["note"]
            assert r["proofs"]["1"] == ("62", 6, 400000)
        assert api.check.await_count == 4
        assert not engine._slots.locked()
        assert not any(lock.locked() for lock in engine._tag_locks + engine._score_locks)
        slow.side_effect = None
        slow.return_value = original
        recovered = await query(engine, api)
        assert recovered["trace"]["reranker"] == "cloud/qwen3-rerank"
        assert recovered["trace"]["degraded"] == []

    asyncio.run(burst())


def test_cancel_preempts_waiters_and_does_not_detach_billable_work():
    engine, api, _ = setup_engine()

    async def exercise():
        started = asyncio.Event()
        done = asyncio.Event()

        async def block(*a, **kw):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                done.set()

        engine.embedder.embed.side_effect = block
        task = asyncio.create_task(query(engine, api))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert done.is_set()
        assert not engine._slots.locked()
        assert not any(lock.locked() for lock in engine._tag_locks)
        api.check.assert_not_called()
        engine.embedder.embed.side_effect = None
        assert (await query(engine, api))["trace"]["queryCache"] == "miss"

    asyncio.run(exercise())


@pytest.mark.parametrize("status", [401, 403])
def test_warm_caches_never_override_revoked_user(status):
    engine, api, _ = setup_engine()

    async def exercise():
        assert (await query(engine, api))["ids"]
        api.vector_candidates.side_effect = HTTPException(status)
        with pytest.raises(HTTPException) as e:
            await query(engine, api)
        assert e.value.status_code == status
        assert api.check.await_count == engine.ranker.rerank.await_count == 1

    asyncio.run(exercise())
