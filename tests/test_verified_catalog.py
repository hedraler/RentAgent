"""Reference-only retrieval against controlled public data. No providers or platform writes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend import facility_facts, graph
from backend.agents.search import shortlist
from backend.contracts import InventoryFilters
from backend.retrieval import platform, rank
from backend.retrieval.platform import PlatformRetriever
from tests.test_platform_final_check import inventory, start


def forbidden(*args, **kwargs):
    raise AssertionError("unreviewed search path")


def engine(**kw):
    return PlatformRetriever(
        **dict(dict(projection=None, embedder=None, ranker=None, backend="catalog"), **kw)
    )


@pytest.fixture(autouse=True)
def reviewed(monkeypatch):
    monkeypatch.setenv("RENT_EVIDENCE_PROTOCOL", "references-v1")
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.delenv("MS_NACOS_ADDRESS", raising=False)
    monkeypatch.setattr(graph.Retriever, "contract_search", forbidden)
    monkeypatch.setattr(graph, "redacted", forbidden)
    monkeypatch.setattr(graph, "layout_counts", forbidden)
    monkeypatch.setattr(facility_facts, "_legacy_declaration", forbidden)
    monkeypatch.setattr(platform, "search_terms", forbidden)
    monkeypatch.setattr(PlatformRetriever, "_recall", forbidden)
    for name in ("local_rerank", "grams", "local_vector", "keyword_search"):
        monkeypatch.setattr(rank, name, forbidden)


def request(**fields):
    state = start(**fields)
    state["filters"] = InventoryFilters.model_validate(state["filters"]).model_dump()
    state["text"] = object()  # Stripping, splitting or concatenating it would fail.
    state["descriptors"] = object()
    return state


def run(state):
    return asyncio.run(graph.retrieve(state, priority=shortlist(state)))


def test_catalog_is_explicit_and_incompatible_providers_fail_closed(monkeypatch):
    reader = engine()
    assert reader.info()["engine"] == "catalog"
    assert reader.info()["keyword"] == "off"
    assert reader.info()["retrievalCache"]["mode"] == "bypass"
    for invalid in ("embedder", "projection", "ranker"):
        with pytest.raises(ValueError):
            engine(**{invalid: object()})
    with pytest.raises(ValueError):
        engine(pgvector_percent=5)
    monkeypatch.delenv("RENT_EVIDENCE_PROTOCOL")
    with pytest.raises(ValueError):
        engine()


@pytest.mark.parametrize("delegated", [True, False])
def test_descriptions_and_scores_cannot_override_reviewed_fields(delegated):
    with inventory(6) as (api, rows, trace):
        graph.retriever.set(engine() if delegated else SimpleNamespace(contract_search=forbidden))
        api.delegated = delegated
        api.inventory = AsyncMock(return_value=rows)
        for uid, u in rows.items():
            allowed = uid in ("5", "6")
            u.update(
                publicDescription="禁止养猫，不带阳台" if allowed else "允许养猫，自带阳台",
                petPolicy="NO_CATS" if allowed else "CAT_ALLOWED",
                attributes=dict(petPolicy="CAT_ALLOWED" if allowed else "NO_CATS", balcony=allowed),
            )
        rows["6"]["attributes"]["desk"] = True
        state = request(cat=True, balcony=True)
        state["interests"] = {"rank": ["书桌"], "must": []}
        result = run(state)
        assert result["candidates"] == ["6", "5"]
        assert result["proofs"]["6"] == ("106", 4, 299400)
        assert not result["note"] and not result["partial"]
        assert trace.retrieval["keywordIds"] == trace.retrieval["vectorIds"] == []
        assert trace.retrieval["reranker"] == "reviewed_fields" and not trace.degraded
        if delegated:
            api.inventory.assert_not_awaited()
            args = api.candidates.await_args
            assert args.args[0] == "" and args.args[1]["sort"] == "latest"
            assert args.kwargs == {"limit": 200}
        else:
            api.candidates.assert_not_awaited()
        state.update(result)
        assert [u["unitId"] for u in asyncio.run(graph.verify(state))["verified"]] == ["6", "5"]


@pytest.mark.parametrize("parallel", [True, False])
def test_global_price_and_stable_ties_after_every_batch(parallel, monkeypatch):
    with inventory(45) as (api, rows, trace):
        api.vector_bucket = 3
        monkeypatch.setenv("RENT_VERIFY_PARALLEL", str(parallel).lower())
        reader = engine()
        reader.configure()
        graph.retriever.set(reader)
        hits = api.candidates.return_value
        rows["2"]["monthlyRentFen"] = hits[1]["monthlyRentFen"] = rows["44"]["monthlyRentFen"]
        hits[43]["score"] = 10000
        hits.reverse()
        state = request(order="rent", budget=2999, budgetExclusive=True)
        state.update(action="search_more", seen_ids=["45"])
        result = run(state)
        assert [len(c.args[0]) for c in api.check.await_args_list] == [20, 20, 5]
        assert api.candidates.await_args.args[1]["maxRentFen"] == 299899
        assert result["candidates"][:3] == ["2", "44", "43"]
        assert not {"1", "45"}.intersection(result["candidates"])
        assert len(result["proofs"]) == 43
        assert trace.retrieval["esReturned"] == 45
        assert trace.retrieval["timingsMs"]["catalog"] >= 0
        state["target"] = "8"
        assert run(state)["candidates"] == ["8"]


@pytest.mark.parametrize(
    "field",
    ["propertyId", "revision", "monthlyRentFen", "unitId", "availability", "missing", "duplicate"],
)
def test_unproven_candidates_are_never_turned_into_a_successful_empty_page(field):
    with inventory() as (api, rows, _):
        graph.retriever.set(engine())
        if field == "missing":
            rows.pop("2")
        elif field == "duplicate":
            api.candidates.return_value.append(api.candidates.return_value[0])
        else:
            rows["2"][field] = "RENTED" if field == "availability" else 999
        with pytest.raises(HTTPException) as exc:
            run(request())
        assert exc.value.status_code == 503


def test_full_page_is_not_proof_of_exhaustion():
    with inventory(200) as (api, _, _):
        graph.retriever.set(engine())
        with pytest.raises(HTTPException) as exc:
            run(request())
        assert exc.value.status_code == 503
        api.check.assert_not_awaited()


@pytest.mark.parametrize("state", ["RENTED", "OFFLINE"])
@pytest.mark.parametrize("phase", ["before_rank", "before_display", "contract"])
def test_authoritative_exclusion_preserves_independently_verified_peers(state, phase):
    with inventory(3) as (api, rows, trace):
        graph.retriever.set(engine())
        query = request(order="rent")
        if phase == "contract":
            api.inventory = AsyncMock(return_value=rows)
            api.delegated = False
        if phase == "before_rank":
            rows["2"] = {"unitId": "2", "availability": state}
        query.update(run(query))
        if phase == "before_rank":
            assert query["candidates"] == ["3", "1"]
            assert trace.retrieval["esReturned"] == 3 and trace.retrieval["removed"] == 1
        else:
            rows["2"] = {"unitId": "2", "availability": state}
        checked = asyncio.run(graph.verify(query))
        assert [u["unitId"] for u in checked["verified"]] == ["3", "1"]
        assert not checked.get("partial") and not trace.degraded and "2" not in trace.prices
        if phase != "before_rank":
            assert trace.rejected["2"] == "unavailable"


@pytest.mark.parametrize(
    "row",
    [
        {"unitId": "2", "availability": "RENTED"},
        {"unitId": "1", "availability": "UNKNOWN"},
        {"unitId": "1", "availability": "OFFLINE", "monthlyRentFen": 5},
        {},
    ],
)
def test_uncertain_final_result_is_not_a_valid_exclusion(row):
    with inventory() as (_, rows, trace):
        graph.retriever.set(engine())
        state = request()
        state.update(run(state))
        rows["1"] = row
        result = asyncio.run(graph.verify(state))
        assert not result["verified"] and result["partial"]
        assert "catalog_changed" in trace.degraded


def test_rechecked_price_change_aborts_display():
    with inventory() as (_, rows, trace):
        graph.retriever.set(engine())
        state = request()
        state.update(run(state))
        rows["3"]["monthlyRentFen"] += 1
        result = asyncio.run(graph.verify(state))
        assert not result["verified"] and result["partial"]
        assert "catalog_changed" in trace.degraded


def test_unauthorized_read_is_not_retried_or_sent_to_another_backend():
    with inventory() as (api, _, _):
        reader = engine()
        graph.retriever.set(reader)
        api.candidates.side_effect = HTTPException(403, "revoked")
        with pytest.raises(HTTPException) as exc:
            run(request())
        assert exc.value.status_code == 403
        assert api.candidates.await_count == 1
        api.check.assert_not_awaited()
        api.delegated = False
        with pytest.raises(HTTPException) as exc:
            asyncio.run(reader.regions_for(api))
        assert exc.value.status_code == 403
        assert api.candidates.await_count == 1


def test_empty_and_logically_impossible_filters_are_distinct_from_failures():
    with inventory(0) as (api, _, trace):
        graph.retriever.set(engine())
        assert not run(request(minimum=2000, budget=1000))["candidates"]
        api.candidates.assert_not_awaited()
        result = run(request())
        api.candidates.assert_awaited_once()
        assert result["candidates"] == [] and not result["partial"] and not trace.degraded
        assert trace.retrieval["esReturned"] == 0
