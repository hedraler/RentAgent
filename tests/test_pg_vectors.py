"""No model, network, Milvus server or PostgreSQL instance required."""

import asyncio
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from backend.budget import CloudError
from backend.contracts import InventoryFilters
from backend.enjoy import EnjoyRent
from backend.retrieval.documents import INDEX_VERSION, document, sha
from backend.retrieval.index import DIM, MODEL, VECTOR
from backend.retrieval.pg_job import PublicCache
from backend.retrieval.platform import PlatformRetriever
from backend.retrieval.remote import RemoteVectors


def unit(uid, rent):
    return dict(
        unitId=str(uid),
        propertyId="62",
        city="杭州",
        district="西湖区",
        availability="AVAILABLE",
        monthlyRentFen=rent,
        revision=6,
        rentalMode="WHOLE",
    )


def context(generation=1, **overrides):
    return dict(
        dict(
            ready=True,
            generation=generation,
            regionVersion=2,
            model=MODEL,
            template=INDEX_VERSION,
            dimensions=DIM,
            regions=[dict(city="杭州", district="西湖区")],
        ),
        **overrides,
    )


def response(units, generation=1):
    keys = {k: document(v).key for k, v in units.items()}
    return dict(
        generation=generation,
        keys=keys,
        hits=[
            dict(unitId=int(uid), revision=row["revision"], distance=0.05, docKey=keys[uid])
            for uid, row in units.items()
        ],
    )


def setup_engine(backend="pgvector"):
    units = {"1": unit(1, 400000), "2": unit(2, 300000)}
    api = SimpleNamespace(
        delegated=True,
        vector_context=AsyncMock(return_value=context()),
        vector_candidates=AsyncMock(return_value=response(units)),
        candidates=AsyncMock(
            return_value=[
                dict(
                    unitId=int(uid),
                    propertyId=62,
                    monthlyRentFen=row["monthlyRentFen"],
                    version=row["revision"],
                    score=0,
                )
                for uid, row in units.items()
            ]
        ),
        check=AsyncMock(return_value=units),
    )
    embedder = AsyncMock()
    embedder.embed.return_value = [[1.0] + [0.0] * (DIM - 1)]
    ranker = AsyncMock()
    ranker.rerank.return_value = [(0, 0.8), (1, 0.6)]
    return PlatformRetriever(None, embedder=embedder, ranker=ranker, backend=backend), api, units


def search(engine, api, skip=None, target=None, **options):
    filters = InventoryFilters(mode="WHOLE", **options)
    return asyncio.run(
        engine.candidates(
            api, "私人留言 012345 整租", filters, skip or set(), target, lambda *_: True
        )
    )


@pytest.mark.parametrize("conflict", [HTTPException(409), {"generation": 2}])
def test_generation_change_reuses_one_query_vector_and_skips_price_reranking(conflict):
    engine, api, units = setup_engine()
    api.vector_context.side_effect = [context(), context(2)]
    api.vector_candidates.side_effect = [conflict, response(units, 2)]
    result = search(engine, api, order="rent", minimum=1000, minimumExclusive=True, budget=5000)
    assert result["ids"] == ["2", "1"]
    assert result["trace"]["collection"] == "2"
    assert result["trace"]["reranker"] == "price_order"
    engine.ranker.rerank.assert_not_awaited()
    engine.embedder.embed.assert_awaited_once_with(["整租"], kind="query")
    first, last = [call.args[0] for call in api.vector_candidates.await_args_list]
    assert first == dict(last, generation=1) and last["generation"] == 2
    assert first["minRentFen"] == 100001 and first["maxRentFen"] == 500000
    assert "私人留言" not in str(first)


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("stage", ["vector_context", "vector_candidates"])
def test_authorization_errors_stop_before_keyword_fallback(status, stage):
    engine, api, _ = setup_engine()
    getattr(api, stage).side_effect = HTTPException(status)
    with pytest.raises(HTTPException) as caught:
        search(engine, api)
    assert caught.value.status_code == status
    api.check.assert_not_awaited()
    if stage == "vector_context":
        engine.embedder.embed.assert_not_awaited()


@pytest.mark.parametrize(
    "filters",
    [
        dict(minimum=2000, budget=2000, budgetExclusive=True),
        dict(minimum=3000, budget=2000),
        dict(budget=0),
        dict(minArea=80, maxArea=60),
        dict(target="1", skip={"1"}),
    ],
)
def test_impossible_ranges_stop_before_any_provider(filters):
    engine, api, _ = setup_engine()
    assert search(engine, api, **filters)["ids"] == []
    api.candidates.assert_not_awaited()
    api.vector_context.assert_not_awaited()
    engine.embedder.embed.assert_not_awaited()


def test_keyword_failure_and_incompatible_index_never_trigger_embedding():
    engine, api, _ = setup_engine()
    api.candidates.side_effect = HTTPException(503)
    with pytest.raises(HTTPException):
        search(engine, api)
    api.vector_context.assert_not_awaited()
    api.candidates.side_effect = None
    api.vector_context.return_value = context(model="different")
    result = search(engine, api)
    assert result["ids"] == ["1", "2"]
    assert result["trace"]["degraded"] == ["vector_store"]
    engine.embedder.embed.assert_not_awaited()


def test_two_conflicts_degrade_without_reembedding():
    engine, api, _ = setup_engine()
    api.vector_candidates.side_effect = HTTPException(409)
    result = search(engine, api)
    assert api.vector_candidates.await_count == 2
    assert engine.embedder.embed.await_count == 1
    assert result["trace"]["degraded"] == ["vector_store"] and result["ids"] == ["1", "2"]


def test_stale_and_withdrawn_units_are_filtered_before_rerank():
    engine, api, units = setup_engine()
    units["1"]["availability"] = "RENTED"
    units["2"]["revision"] += 1
    result = search(engine, api)
    assert result["ids"] == []
    assert result["trace"]["removed"] == 2 and result["trace"]["stale"] == 1
    engine.ranker.rerank.assert_not_awaited()


def test_shadow_observes_without_changing_the_served_order_or_reembedding():
    engine, api, units = setup_engine("shadow")
    legacy = Mock(profile="legacy")
    legacy.name.return_value = "milvus-1"
    legacy.recall.return_value = [(document(units["2"]).key, "2", 0.7)]
    engine.projection = Mock(model=MODEL)
    engine.projection.active.return_value = 1
    engine.projection.backend.return_value = legacy
    engine.projection.keys.return_value = response(units)["keys"]
    engine.ranker = None
    api.vector_candidates.return_value = response({"1": units["1"]})
    result = search(engine, api)
    assert result["trace"]["shadow"] == dict(generation=1, reference=1, observed=1, intersection=0)
    assert result["ids"] == ["2", "1"]
    assert result["trace"]["vectorIds"] == ["2"]
    engine.embedder.embed.assert_awaited_once()
    assert api.vector_candidates.await_args.args[0]["vector"] == legacy.recall.call_args.args[0]


def test_rollout_bucket_uses_verified_account_across_sessions_and_replicas(monkeypatch):
    monkeypatch.setenv("RENT_ENV", "exercise")

    def group(uid, token):
        return EnjoyRent(None, token, delegated=True, verified_owner=f"enjoyrent:{uid}:").vector_bucket

    first = [group(uid, "old") for uid in range(1, 1001)]
    assert first == [group(uid, "new") for uid in range(1, 1001)]
    groups = [{i for i, bucket in enumerate(first) if bucket < n} for n in (5, 25, 100)]
    assert set() < groups[0] < groups[1] < groups[2] == set(range(1000))
    assert EnjoyRent(None, "browser", verified_owner="enjoyrent:104:").vector_bucket is None
    monkeypatch.setenv("RENT_ENV", "test")
    assert first != [group(uid, "new") for uid in range(1, 1001)]


@pytest.mark.parametrize("percent,bucket,use_pg", [(5, 4, True), (5, 5, False), (25, 24, True), (25, 25, False)])
def test_rollout_regions_and_results_use_one_backend_and_one_embedding(percent, bucket, use_pg):
    original, api, units = setup_engine()
    api.vector_bucket = bucket
    control = Mock(model=MODEL)
    control.active.return_value = 7
    control.regions.return_value = {"control": {"city": "杭州"}}
    control.keys.return_value = response(units)["keys"]
    legacy = control.backend.return_value
    legacy.name.return_value = "milvus-7"
    legacy.recall.return_value = [(document(units["2"]).key, "2", 0.7)]
    engine = PlatformRetriever(
        control, embedder=original.embedder, ranker=None, backend="pgvector", pgvector_percent=percent
    )
    regions = asyncio.run(engine.regions_for(api))
    result = search(engine, api)
    assert engine.info()["pgvectorPercent"] == percent and engine.info()["controlReady"]
    assert ("control" not in regions) == use_pg
    assert result["trace"]["vectorIds"] == (["1", "2"] if use_pg else ["2"])
    assert api.vector_candidates.await_count == int(use_pg)
    assert api.vector_context.await_count == int(use_pg)
    assert legacy.recall.call_count == int(not use_pg)
    assert "vector_bucket" not in str(result["trace"])
    engine.embedder.embed.assert_awaited_once()


def test_rollout_rejects_missing_identity_and_never_retries_on_the_other_store():
    original, api, _ = setup_engine()
    control = Mock(model=MODEL)
    engine = PlatformRetriever(
        control, embedder=original.embedder, ranker=None, backend="pgvector", pgvector_percent=5
    )
    with pytest.raises(HTTPException) as caught:
        search(engine, api)
    assert caught.value.status_code == 403
    engine.embedder.embed.assert_not_awaited()
    api.vector_bucket = 2
    api.vector_candidates.side_effect = HTTPException(503)
    assert search(engine, api)["trace"]["degraded"] == ["vector_store"]
    control.backend.assert_not_called()
    engine.embedder.embed.assert_awaited_once()


@pytest.mark.parametrize("percent", [0, 1, True, 24, 25.0, 101])
def test_rollout_invalid_fraction_or_missing_control_fails_closed(percent):
    with pytest.raises(ValueError):
        PlatformRetriever(Mock(), embedder=None, ranker=None, backend="pgvector", pgvector_percent=percent)
    with pytest.raises(ValueError):
        PlatformRetriever(None, embedder=None, ranker=None, backend="pgvector", pgvector_percent=25)


def test_regions_are_public_only_cached_and_require_delegation_even_on_hit():
    remote = RemoteVectors()
    _, api, _ = setup_engine()
    api.vector_context.return_value = context(unwanted="private")

    async def run():
        copies = await asyncio.gather(*(remote.regions(api) for _ in range(8)))
        copies[0]["0"]["city"] = "changed"
        assert copies[1]["0"]["city"] == "杭州"
        assert "unwanted" not in remote.current()
        api.vector_context.assert_awaited_once()
        api.delegated = False
        with pytest.raises(HTTPException) as caught:
            await remote.regions(api)
        assert caught.value.status_code == 403

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad",
    [
        dict(docKey=[]),
        dict(distance=float("nan")),
        dict(distance=2.1),
        dict(unitId=True),
        dict(revision=-1),
        dict(docKey="a" * 64),
    ],
)
def test_malformed_hits_are_not_trusted(bad):
    reply = response({"1": unit(1, 400000)})
    reply["hits"][0].update(bad)
    with pytest.raises(CloudError):
        RemoteVectors.validate(reply, [])


def test_cached_documents_are_bound_to_environment_uid_text_model_and_template(tmp_path):
    path = tmp_path / "public-vectors.sqlite3"
    doc = document(unit(1, 400000))
    vector = [1.0] + [0.0] * (DIM - 1)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE metadata (environment TEXT);
            INSERT INTO metadata VALUES('erms_exercise');
            CREATE TABLE vectors (cache_key TEXT PRIMARY KEY, data BLOB);
        """)
        cache = PublicCache(tmp_path, "exercise")
        db.execute(
            "INSERT INTO vectors VALUES (?,?)",
            (sha(f"{cache.tag}:{doc.uid}:{sha(doc.text)}"), VECTOR.pack(*vector)),
        )
    assert cache.lookup([doc, document(unit(2, 400000)), document(unit(1, 410000))]) == [
        vector,
        None,
        None,
    ]
    with pytest.raises(ValueError, match="environment"):
        PublicCache(tmp_path, "bench").lookup([doc])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE vectors SET data=?", (VECTOR.pack(*([float("nan")] * DIM)),))
    assert cache.lookup([doc]) == [None]
