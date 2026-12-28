"""Approved cloud retrieval, exercised with intercepted transports only."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from backend import cloud, facility_facts, graph
from backend.contracts import InventoryFilters
from backend.enjoy import live
from backend.retrieval import platform, rank
from backend.retrieval.index import DIM
from backend.retrieval.platform import PlatformRetriever
from backend.retrieval.semantic import SemanticQuery
from backend.telemetry import RunTrace, current_run
from tests.test_pg_vectors import response, setup_engine


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected legacy path")


@pytest.fixture(autouse=True)
def reviewed(monkeypatch):
    monkeypatch.setenv("RENT_EVIDENCE_PROTOCOL", "references-v1")
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("RENT_VECTORS", "cloud")
    monkeypatch.setenv("RENT_RERANK", "1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "isolated-test-value")
    for name in ("RENT_CHAT_SECRET", "RENT_MODEL_SECRET", "RENT_INDEX_DOCUMENTS"):
        monkeypatch.delenv(name, raising=False)
    for name in ("local_rerank", "grams", "local_vector", "keyword_search"):
        monkeypatch.setattr(rank, name, forbidden)
    monkeypatch.setattr(platform, "rrf", forbidden)
    monkeypatch.setattr(platform, "search_terms", forbidden)
    monkeypatch.setattr(platform, "rank_documents", forbidden)
    monkeypatch.setattr(facility_facts, "_legacy_declaration", forbidden)


def fixture(monkeypatch, *, mode="l1"):
    base, api, units = setup_engine()
    api.candidates.side_effect = forbidden
    api.vector_bucket = 3
    for uid, row in units.items():
        row.update(
            attributes={"desk": uid == "2", "quiet": uid != "2"},
            name="private listing title",
            publicDescription="untrusted listing text",
            sourceRef="private ref",
            area=50,
        )
    api.vector_candidates.return_value = response(units)
    base.ranker.rerank.return_value = [(1, 0.98), (0, 0.21)]
    engine = PlatformRetriever(
        None, backend="pgvector", cloud_only=True, embedder=base.embedder, ranker=base.ranker
    )
    monkeypatch.setenv("RENT_RETRIEVAL_CACHE", mode)
    monkeypatch.setenv("RENT_VERIFY_PARALLEL", "true")
    engine.configure()
    return engine, api, units


def query(engine, api, descriptors=("书桌",), *, order="match", skip=(), matches=None):
    return engine.candidates(
        api,
        descriptors,
        InventoryFilters(order=order, mode="WHOLE"),
        set(skip),
        None,
        matches or (lambda *_: True),
        priority=forbidden,
    )


@pytest.mark.parametrize("mode", ["original", "l1"])
def test_public_vector_then_cloud_rank_only(monkeypatch, mode):
    engine, api, units = fixture(monkeypatch, mode=mode)

    async def run():
        result = await query(engine, api)
        assert result["ids"] == ["2", "1"]
        assert result["trace"]["vectorIds"] == ["1", "2"]
        assert result["trace"]["reranker"] == "cloud/qwen3-rerank"
        assert result["trace"]["keywordBackend"] == "skipped"
        assert result["trace"]["degraded"] == []
        assert engine.info()["keyword"] == "off"
        assert result["proofs"]["1"] == ("62", 6, 400000)
        cached = await query(engine, api)
        assert cached["trace"]["queryCache"] == cached["trace"]["scoreCache"] == "hit"
        assert api.check.await_count == api.vector_candidates.await_count == 2
        engine.embedder.embed.assert_awaited_once()
        engine.ranker.rerank.assert_awaited_once()
        req = api.vector_candidates.await_args.args[0]
        assert "keyword" not in req and req["keywordIds"] == [] and len(req["vector"]) == DIM
        prompt, docs = engine.ranker.rerank.await_args.args
        assert engine.embedder.embed.await_args.args == ([prompt],)
        assert docs == ["可租房源，整租、无书桌", "可租房源，整租、书桌"]
        assert "private" not in prompt and "untrusted" not in prompt
        assert "400000" not in str(docs)
        units["1"]["revision"] += 1
        changed = await query(engine, api)
        assert changed["ids"] == ["2"] and "1" not in changed["proofs"]
        assert changed["trace"]["degraded"] == ["stale_projection"] and changed["note"]
        assert changed["trace"]["reranker"] == "skipped"
        units["2"]["revision"] += 1
        with pytest.raises(HTTPException) as error:
            await query(engine, api)
        assert error.value.status_code == 503
        engine.ranker.rerank.assert_awaited_once()
        await engine.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "fault",
    [
        "vector",
        "rerank",
        "unauthorized",
        "unavailable",
        "lost",
        "wrong-id",
        "wrong-price",
        "bad-scores",
        "wrong-skip",
        "expired",
        "wrong-hit",
        "broken-vector",
    ],
)
def test_no_local_or_keyword_fallback(monkeypatch, fault):
    engine, api, units = fixture(monkeypatch)
    skip = ()
    if fault == "vector":
        engine.embedder.embed.side_effect = cloud.CloudError("http_429")
    elif fault == "broken-vector":
        engine.embedder.embed.return_value = [[0.0] * DIM]
    elif fault == "rerank":
        engine.ranker.rerank.side_effect = TimeoutError()
    elif fault == "unauthorized":
        api.delegated = False
    elif fault == "expired":
        api.vector_candidates.side_effect = HTTPException(401)
    elif fault == "unavailable":
        api.vector_context.return_value["ready"] = False
    elif fault == "lost":
        units.pop("1")
    elif fault == "wrong-id":
        units["2"]["unitId"] = "1"
    elif fault == "wrong-price":
        units["1"]["monthlyRentFen"] += 1
    elif fault == "bad-scores":
        engine.ranker.rerank.return_value = [(0, 1.0), (0, 0.8)]
    elif fault == "wrong-skip":
        skip = ("2",)
    elif fault == "wrong-hit":
        api.vector_candidates.return_value["hits"][0]["distance"] = float("nan")
    with pytest.raises(HTTPException) as error:
        asyncio.run(query(engine, api, skip=skip))
    assert error.value.status_code == {"expired": 401, "unauthorized": 403}.get(fault, 503)
    if fault not in ("rerank", "bad-scores"):
        engine.ranker.rerank.assert_not_awaited()
    if fault in ("unauthorized", "unavailable"):
        engine.embedder.embed.assert_not_awaited()
    api.candidates.assert_not_awaited()


def test_stale_price_window_and_rollback_are_never_trusted(monkeypatch):
    engine, api, units = fixture(monkeypatch)
    units["1"]["revision"] += 1
    units["1"]["monthlyRentFen"] = 260000
    result = asyncio.run(query(engine, api))
    assert result["ids"] == ["2"] and result["trace"]["stale"] == 1
    assert result["trace"]["degraded"] == ["stale_projection"]
    with pytest.raises(HTTPException):
        asyncio.run(query(engine, api, order="rent"))
    units["1"]["revision"] -= 2
    with pytest.raises(HTTPException):
        asyncio.run(query(engine, api))
    engine.ranker.rerank.assert_not_awaited()


def test_withdrawn_and_filtered_units_never_reranked(monkeypatch):
    engine, api, units = fixture(monkeypatch)
    units["1"] = dict(unitId="1", availability="OFFLINE")
    result = asyncio.run(query(engine, api))
    assert result["ids"] == ["2"] and result["trace"]["removed"] == 1
    engine.ranker.rerank.assert_not_awaited()
    assert not asyncio.run(query(engine, api, matches=lambda *_: False))["ids"]


def test_cloud_order_wins_except_user_sort(monkeypatch):
    engine, api, units = fixture(monkeypatch)
    engine.ranker.rerank.return_value = [(0, 0.93), (1, 0.05)]
    result = asyncio.run(query(engine, api, order="rent"))
    assert result["ids"] == ["2", "1"]
    engine.ranker.rerank.assert_awaited_once()
    result = asyncio.run(query(engine, api))
    assert result["ids"] == ["1", "2"]
    state = dict(
        candidates=["2", "1"],
        cloud_ranked=True,
        units=list(units.values()),
        filters=InventoryFilters(quiet=True).model_dump(),
    )
    assert [u["unitId"] for u in graph.rank(state, evidence_only=True)["units"]] == ["2", "1"]


@pytest.mark.parametrize(
    "invalid",
    [
        dict(backend="catalog"),
        dict(backend="off"),
        dict(backend="milvus"),
        dict(ranker=None),
        dict(embedder=None),
        dict(pgvector_percent=25),
        dict(projection=object()),
    ],
)
def test_no_incomplete_cloud_mode(invalid):
    config = dict(projection=None, backend="pgvector", embedder=object(), ranker=object())
    config.update(invalid)
    with pytest.raises(ValueError):
        PlatformRetriever(**config, cloud_only=True)


def test_graph_preserves_order_and_rejects_changes(monkeypatch):
    engine, api, units = fixture(monkeypatch)
    run = RunTrace("cloud", None)
    owner = live.set(api)
    reader = graph.retriever.set(engine)
    thread = current_run.set(run)
    try:
        state = dict(
            filters=InventoryFilters(city="杭州", mode="WHOLE").model_dump(),
            descriptors=("书桌",),
            action="search",
            text=object(),
            interests=dict(rank=["书桌"]),
        )
        state.update(asyncio.run(graph.retrieve(state)))
        assert state["cloud_ranked"] and state["candidates"] == ["2", "1"]
        assert run.retrieval["generation"] == 1
        units["1"]["revision"] += 1
        actual = asyncio.run(graph.verify(state))
        assert actual["partial"] and actual["verified"] == []
        assert "catalog_changed" in run.degraded
        api.candidates.assert_not_awaited()
    finally:
        live.reset(owner)
        graph.retriever.reset(reader)
        current_run.reset(thread)


def test_graph_rejects_unsupported_hard_claims(monkeypatch):
    engine, api, units = fixture(monkeypatch)
    run = RunTrace("cloud", None)
    owner = live.set(api)
    reader = graph.retriever.set(engine)
    thread = current_run.set(run)
    try:
        state = dict(
            filters=InventoryFilters(city="杭州", mode="WHOLE").model_dump(),
            descriptors=("书桌",),
            action="search",
            text=object(),
            interests=dict(rank=["书桌"], must=["书桌"]),
        )
        result = asyncio.run(graph.retrieve(state))
        assert result["candidates"] == ["2"]
        engine.ranker.rerank.assert_not_awaited()
        api.candidates.assert_not_awaited()
    finally:
        live.reset(owner)
        graph.retriever.reset(reader)
        current_run.reset(thread)


def test_arbitrary_input_rejected(monkeypatch):
    engine, api, _ = fixture(monkeypatch)
    for private in ("本人喜欢书桌", ("不需要书桌",), ("书桌", "电话"), (1,)):
        with pytest.raises(ValueError):
            asyncio.run(query(engine, api, private))
    with pytest.raises(ValueError):
        SemanticQuery("WHOLE", ("untrusted",), True, True)
    with pytest.raises(ValueError):
        engine._digest("embedding", 1, "书桌")
    engine.embedder.embed.assert_not_awaited()
    api.vector_context.assert_not_awaited()


def test_requests_and_metering(monkeypatch):
    engine, api, _ = fixture(monkeypatch)
    sent = []

    async def fake(request):
        sent.append(str(request.url))
        body = json.loads(request.content)
        if sent[-1] == cloud.EMBED:
            assert body["model"] == "text-embedding-v4" and body["dimensions"] == 1024
            return httpx.Response(
                200,
                json=dict(
                    data=[dict(index=0, embedding=[0.125] * DIM)], usage=dict(total_tokens=8)
                ),
            )
        assert sent[-1] == cloud.RERANK and body["model"] == "qwen3-rerank"
        assert body["parameters"] == dict(top_n=2, return_documents=False)
        return httpx.Response(
            200,
            json=dict(
                output=dict(
                    results=[
                        dict(index=1, relevance_score=0.84),
                        dict(index=0, relevance_score=0.11),
                    ]
                ),
                usage=dict(total_tokens=30),
            ),
        )

    monkeypatch.setattr(
        cloud, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake))
    )

    async def run():
        provider = cloud.SearchClient()
        engine.embedder = engine.ranker = provider
        try:
            with cloud.collect_usage() as usage:
                assert (await query(engine, api))["ids"] == ["2", "1"]
                assert (await query(engine, api))["ids"] == ["2", "1"]
            assert sent == [cloud.EMBED, cloud.RERANK]
            assert usage.summary() == dict(calls=2, inputTokens=38, outputTokens=0)
            assert [v["kind"] for v in usage.records] == ["embed_query", "rerank"]
        finally:
            await provider.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "malformed",
    [
        {"index": False, "relevance_score": 1},
        {"index": 0, "relevance_score": True},
        {"index": 0, "relevance_score": "0.9"},
        {"index": 0, "relevance_score": float("inf")},
    ],
)
def test_bad_cloud_rank_payload(monkeypatch, malformed):
    monkeypatch.setattr(
        cloud, "_request", AsyncMock(return_value=dict(output=dict(results=[malformed])))
    )
    with pytest.raises(cloud.CloudError):
        asyncio.run(cloud.rerank("a", ["b"]))


@pytest.mark.parametrize("bad", ["all_zero", "boolean", "fractional_index", "huge", "nan"])
def test_bad_cloud_vectors(monkeypatch, bad):
    vector = [0.1] * DIM
    index = 0
    if bad == "boolean":
        vector[0] = True
    if bad == "all_zero":
        vector = [0.0] * DIM
    if bad == "fractional_index":
        index = 0.0
    if bad == "huge":
        vector[0] = 1e300
    if bad == "nan":
        vector[0] = float("nan")
    monkeypatch.setattr(
        cloud, "_request", AsyncMock(return_value=dict(data=[dict(index=index, embedding=vector)]))
    )
    with pytest.raises(cloud.CloudError):
        asyncio.run(cloud.embed(["a"], kind="query"))
