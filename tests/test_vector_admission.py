"""A slow vector slot is distinguishable from an unavailable index."""

import asyncio

from backend.cloud import Usage
from backend.telemetry import RunTrace
from tests.test_pg_vectors import setup_engine
from tests.test_retrieval_deadline import query


def test_fair_wait_during_a_short_burst():
    async def run():
        engine, api, _ = setup_engine()
        engine._slots = asyncio.Semaphore(1)
        await engine._slots.acquire()
        job = asyncio.create_task(query(engine, api))
        await asyncio.sleep(0.36)
        engine._slots.release()
        result = await asyncio.wait_for(job, 2)
        trace = result["trace"]
        assert trace["degraded"] == []
        assert trace["timingsMs"]["vectorQueue"] >= 300
        assert trace["vectorBackend"].startswith("pgvector/")
        state = RunTrace("test", Usage("test"))
        state.index(trace)
        assert state.retrieval["timingsMs"]["vectorQueue"] >= 300
        assert not engine._slots.locked()
        assert api.vector_candidates.await_count == api.check.await_count == 1

    asyncio.run(run())


def test_busy_vector_stage_preserves_live_authorization_and_its_own_deadline():
    async def run():
        engine, api, _ = setup_engine()
        engine._slots = asyncio.Semaphore(1)
        await engine._slots.acquire()
        result = await asyncio.wait_for(query(engine, api), 1.55)
        assert result["ids"] == ["1", "2"]
        trace = result["trace"]
        assert trace["degraded"] == ["vector_queue"]
        assert trace["timeoutStage"] == "vector_queue"
        assert "排队" in result["note"]
        assert engine._slots.locked()
        assert api.check.await_count == 1
        assert api.vector_candidates.await_count == api.vector_context.await_count == 0
        engine.embedder.embed.assert_not_awaited()
        engine._slots.release()
        assert (await query(engine, api))["trace"]["degraded"] == []
        assert not engine._slots.locked()

    asyncio.run(run())


def test_disconnect_cannot_release_another_turns_permit():
    async def run():
        engine, api, _ = setup_engine()
        engine._slots = asyncio.Semaphore(1)
        await engine._slots.acquire()
        job = asyncio.create_task(query(engine, api))
        await asyncio.sleep(0.035)
        job.cancel()
        result = await asyncio.gather(job, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert engine._slots.locked()
        api.check.assert_not_awaited()
        api.vector_context.assert_not_awaited()
        engine._slots.release()
        assert not engine._slots.locked()

    asyncio.run(run())
