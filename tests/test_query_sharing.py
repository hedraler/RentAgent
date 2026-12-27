"""Only identical public tags can coalesce. Visibility and final checks remain request scoped."""

import asyncio

from backend.cloud import Usage
from backend.contracts import InventoryFilters
from backend.graph import live, verify
from backend.telemetry import RunTrace, current_run
from tests.test_pg_vectors import search, setup_engine


def test_simultaneous_identical_tag_single_flight():
    engine, api, units = setup_engine()

    async def exercise():
        async def one(n):
            return await engine.candidates(
                api, "整租 " + str(n), InventoryFilters(mode="WHOLE"), set(), None, lambda *_: True
            )

        results = await asyncio.gather(*(one(n) for n in range(4)))
        assert sorted(r["trace"]["queryCache"] for r in results) == ["hit"] * 3 + ["miss"]
        assert (
            engine.embedder.embed.await_count == 1
            and api.check.await_count == 4
            and api.candidates.await_count == 4
        )
        assert engine.info()["projection"]["status"] == "last_verified"
        engine._remote._until = 0
        assert (
            not engine.info()["contextFresh"]
            and engine.info()["projection"]["status"] == "last_verified"
        )
        assert api.vector_context.await_count == 1

    asyncio.run(exercise())


def test_final_price_changed_between_rerank_and_verify():
    engine, api, units = setup_engine()
    initial = search(engine, api)
    units["1"]["monthlyRentFen"] += 1
    ctx = live.set(api)
    trace = current_run.set(RunTrace("test", Usage("test")))
    try:
        v = asyncio.run(verify(dict(remaining=["1"], filters={}, proofs=initial["proofs"])))
        assert v["verified"] == []
    finally:
        current_run.reset(trace)
        live.reset(ctx)


def test_failed_embedding_not_shared():
    engine, api, units = setup_engine()
    engine.embedder.embed.side_effect = [TimeoutError(), [[1.0] + [0.0] * 1023]]
    assert "query_embedding" in search(engine, api)["trace"]["degraded"]
    assert search(engine, api)["trace"]["vectorIds"] == ["1", "2"]
    assert engine.embedder.embed.await_count == 2


def test_live_entrance_is_not_part_of_the_search_index_but_revision_and_price_still_are():
    from backend.retrieval.documents import document
    from backend.retrieval.platform import platform_document

    source = dict(
        unitId="9",
        propertyId="4",
        revision=2,
        monthlyRentFen=321000,
        availability="AVAILABLE",
        city="杭州",
        district="滨江区",
    )
    current = dict(source, publicPlaceId="hz-4-v2")
    assert document(source).key == platform_document(current).key
    assert current["publicPlaceId"] == "hz-4-v2"
    assert document(source).key != platform_document(dict(current, revision=3)).key
    assert document(source).key != platform_document(dict(current, monthlyRentFen=322000)).key


def test_public_score_single_flight_always_checks_visibility():
    engine, api, units = setup_engine()

    async def run():
        async def one(n):
            return await engine.candidates(
                api, "整租 " + str(n), InventoryFilters(mode="WHOLE"), set(), None, lambda *_: True
            )

        results = await asyncio.gather(*(one(i) for i in range(4)))
        assert sorted(x["trace"]["scoreCache"] for x in results) == ["hit"] * 3 + ["miss"]
        assert engine.ranker.rerank.await_count == 1
        assert api.check.await_count == 4
        assert api.vector_candidates.await_count == 4
        assert api.candidates.await_count == 4
        assert all(len(k) == 64 and isinstance(v[1], tuple) for k, v in engine._score_cache.items())
        units["1"]["availability"] = "RENTED"
        assert (await one(0))["ids"] == ["2"]
        assert api.check.await_count == 5

    asyncio.run(run())


def test_new_version_or_expiry_recomputes_public_scores():
    from tests.test_pg_vectors import response

    engine, api, units = setup_engine()
    assert search(engine, api)["trace"]["scoreCache"] == "miss"
    assert search(engine, api)["trace"]["scoreCache"] == "hit"
    units["1"]["revision"] += 1
    api.vector_candidates.return_value = response(units)
    assert search(engine, api)["trace"]["scoreCache"] == "miss"
    assert engine.ranker.rerank.await_count == 2
    for key, (_, scores) in engine._score_cache.items():
        engine._score_cache[key] = (0, scores)
    assert search(engine, api)["trace"]["scoreCache"] == "miss"
    assert engine.ranker.rerank.await_count == 3


def test_invalid_or_timed_out_scores_are_never_shared():
    engine, api, units = setup_engine()
    engine.ranker.rerank.side_effect = [
        TimeoutError(),
        [(1, float("nan")), (0, 0.5)],
        [(1, 1), (1, 2)],
        [(1, 1), (0, 0)],
    ]
    for _ in range(3):
        assert search(engine, api)["trace"]["degraded"] == ["rerank"]
        assert not engine._score_cache
    assert search(engine, api)["ids"] == ["2", "1"]
    assert engine.ranker.rerank.await_count == 4
    assert search(engine, api)["trace"]["scoreCache"] == "hit"
