"""Tests for the integrated retriever. No live Redis, providers or user data."""

import asyncio
import time
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.retrieval.index import DIM
from backend.retrieval.platform import platform_document
from backend.retrieval.shared_cache import PublicComputations, valid
from tests.test_pg_vectors import context, response, search, setup_engine


def engine_for(monkeypatch, mode="l1"):
    engine, api, units = setup_engine()
    api.vector_bucket = 2
    api.allow_joint_read = True
    api.vector_context.return_value = context(jointRead=True)
    monkeypatch.setenv("RENT_RETRIEVAL_CACHE", mode)
    monkeypatch.setenv("RENT_VERIFY_PARALLEL", "true")
    engine.configure()
    return engine, api, units


def test_joint_validates_values_and_generation_and_fresh_inventory(monkeypatch):
    engine, api, units = engine_for(monkeypatch)
    assert len(search(engine, api)["ids"]) == 2
    first = next(iter(engine._tag_cache))
    api.vector_candidates.return_value = dict(response(units), keywords=api.candidates.return_value)
    assert "joint" in search(engine, api)["trace"]["timingsMs"]
    assert api.check.await_count == 2 and engine.ranker.rerank.await_count == 1
    engine._tag_cache[first] = (time.perf_counter() + 10, (float("nan"),) * DIM)
    api.vector_candidates.return_value = response(units)
    assert "keyword" in search(engine, api)["trace"]["timingsMs"]
    assert engine.cache_stats()["embedding_l1_invalid"] == 1
    engine._remote._until = 0
    api.vector_context.return_value = context(2, jointRead=True)
    api.vector_candidates.return_value = response(units, 2)
    assert search(engine, api)["trace"]["collection"] == "2"
    assert engine.embedder.embed.await_count == 3 and engine.ranker.rerank.await_count == 2
    api.vector_candidates.return_value = dict(
        response(units, 2), keywords=api.candidates.return_value
    )
    units["1"]["availability"] = "RENTED"
    assert search(engine, api)["ids"] == ["2"]
    units["2"]["monthlyRentFen"] += 1
    assert search(engine, api)["ids"] == []
    api.check.side_effect = HTTPException(403)
    with pytest.raises(HTTPException) as denied:
        search(engine, api)
    assert denied.value.status_code == 403
    assert engine.cache_stats()["active"] == 0


@pytest.mark.parametrize("mode,bucket", [("off", 2), ("l1", None), ("l1", True), ("l1", 101)])
def test_disabled_or_unverified_inputs_bypass_cache(monkeypatch, mode, bucket):
    engine, api, _ = engine_for(monkeypatch, mode)
    api.vector_bucket = bucket
    for _ in range(2):
        assert search(engine, api)["ids"] == ["1", "2"]
    assert engine.embedder.embed.await_count == engine.ranker.rerank.await_count == 2
    assert not engine._tag_cache and not engine._score_cache
    assert engine.cache_stats()["rerank_l1_bypass"] == 2


def test_fixed_terms_and_ordered_public_documents(monkeypatch):
    engine, api, units = engine_for(monkeypatch)
    docs = [platform_document(u) for u in units.values()]

    async def exercise():
        def scores(ordered):
            return engine._scores("整租", ordered, {"collection": "1"}, platform=api)

        await scores(docs)
        await scores(docs)
        assert engine.ranker.rerank.await_count == 1
        await scores(docs[::-1])
        await scores([docs[0], platform_document(dict(units["2"], revision=7))])
        assert engine.ranker.rerank.await_count == 3
        with pytest.raises(ValueError):
            await engine._query_vector(
                "private raw conversation", {"timingsMs": {}}, generation=1, platform=api
            )
        assert engine.embedder.embed.await_count == 0
        old = engine._digest("embedding", 1, "整租")
        engine._computations.revision = "different"
        assert engine._digest("embedding", 1, "整租") != old
        assert all(len(k) == 64 for k in engine._score_cache)

    asyncio.run(exercise())


def test_flights_cancel_independently_and_release_after_error():
    async def exercise():
        c = PublicComputations("l1")
        data = OrderedDict()
        start, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def load():
            calls.append(1)
            start.set()
            await finish.wait()
            return (0.4, 0.8)

        def call(key, provider):
            return c.get("rerank", key, 2, data, provider, {}, shared=True)

        tasks = [asyncio.create_task(call("d", load)) for _ in range(8)]
        await start.wait()
        tasks[0].cancel()
        tasks[3].cancel()
        finish.set()
        vals = await asyncio.gather(*tasks, return_exceptions=True)
        assert len(calls) == 1 and not c.pending and vals.count((0.4, 0.8)) == 6
        assert c.metrics["rerank_l1_hit"] == 0 and c.metrics["rerank_l1_join"] == 7
        assert await call("d", load) == (0.4, 0.8) and c.metrics["rerank_l1_hit"] == 1
        finish.clear()
        start.clear()
        abandoned = asyncio.create_task(call("e", load))
        await start.wait()
        abandoned.cancel()
        with pytest.raises(asyncio.CancelledError):
            await abandoned
        assert not c.pending and "e" not in data
        with pytest.raises(TimeoutError):
            await call("e", AsyncMock(side_effect=TimeoutError()))
        assert not c.pending and "e" not in data
        finish.set()
        assert await call("e", load) == (0.4, 0.8)
        for i in range(100):
            await call(str(i), load)
        assert len(data) == 96 and c.metrics["rerank_l1_evicted"] == 6
        data["99"] = (time.perf_counter() - 2, (1, 2))
        assert await call("99", load) == (0.4, 0.8) and c.metrics["rerank_l1_expired"] == 1
        await c.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "bad", [(float("nan"),), (None,), [True], (float("inf"),), (10**500,), [0.0], [], None]
)
def test_bad_vectors_are_not_reused(bad):
    assert not valid("embedding", bad, 1)


def test_batches_overlap_but_merge_in_order_and_stop_early(monkeypatch):
    engine, api, _ = engine_for(monkeypatch)

    async def exercise():
        entered, done = [], []
        gate = asyncio.Event()

        async def check(ids):
            entered.append(ids[0])
            if len(entered) == 2:
                gate.set()
            await asyncio.wait_for(gate.wait(), 0.5)
            if ids[0] == 0:
                await asyncio.sleep(0.02)
            done.append(ids[0])
            return dict.fromkeys(ids, True)

        api.check = check
        accepted = []
        async for batch, fresh in engine._batches(api, list(range(70)), accepted):
            assert list(fresh) == batch
            accepted.extend(batch)
            if len(accepted) >= 30:
                break
        assert entered == [0, 20] and done == [20, 0] and accepted == list(range(40))
        # The first batch might now be sufficient. A later read would be speculative.
        entered.clear()
        accepted = list(range(10))
        async for batch, _ in engine._batches(api, list(range(60)), accepted):
            accepted.extend(batch)
            break
        assert entered == [0]

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [True, False])
def test_failed_or_cancelled_pair_drains_both_checks(monkeypatch, cancel):
    engine, api, _ = engine_for(monkeypatch)

    async def exercise():
        started = set()
        stopped = set()
        gate = asyncio.Event()

        async def check(ids):
            started.add(ids[0])
            if len(started) == 2:
                gate.set()
            try:
                await gate.wait()
                if not cancel and ids[0] == 20:
                    raise HTTPException(403)
                await asyncio.Event().wait()
            finally:
                stopped.add(ids[0])

        source = SimpleNamespace(delegated=True, vector_bucket=3, check=check)

        async def run():
            async for _ in engine._batches(source, list(range(46)), []):
                pytest.fail("no partial results")

        work = asyncio.create_task(run())
        await asyncio.wait_for(gate.wait(), 1)
        if cancel:
            work.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else HTTPException):
            await work
        assert stopped == started == {0, 20}
        assert engine._checks._value == 8

    asyncio.run(exercise())
