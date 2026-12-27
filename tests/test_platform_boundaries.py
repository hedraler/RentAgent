"""Offline boundary checks for the delegated retrieval path."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.cloud import CloudError
from backend.contracts import InventoryFilters
from backend.enjoy import EnjoyRent, live, region_changes
from backend.graph import rank
from backend.retrieval.platform import PlatformRetriever, search_terms


def query(exception, size=0):
    platform = AsyncMock()
    platform.candidates.return_value = [
        {"unitId": i + 1, "version": 1, "score": 0} for i in range(size)
    ]
    platform.check.return_value = {}
    engine = PlatformRetriever(None, embedder=None, ranker=None)
    engine._recall = AsyncMock(side_effect=exception)
    filters = InventoryFilters(city="杭州", mode="WHOLE", budget=500)
    result = asyncio.run(engine.candidates(platform, "整租", filters, set(), None, None))
    assert platform.check.await_count == (size + 19) // 20
    return result


@pytest.mark.parametrize("size", [0, 1, 21, 199])
def test_only_complete_restricted_candidate_set_can_report_empty(size):
    result = query(CloudError("cloud_disabled"), size)
    assert result["limited_empty"] and result["ids"] == []
    assert result["trace"]["removed"] == size
    assert result["trace"]["degraded"] == ["query_embedding"]
    context = live.set(object())
    try:
        state = dict(
            text="整租",
            filters={"budget": 500},
            candidates=[],
            remaining=[],
            units=[],
            action="search",
            note=result["note"],
            limited_empty=True,
        )
        answer = rank(state)["answer"]
        assert "未启用云端" in answer and "没有同时符合" in answer and "不限预算" in answer
        assert "未启用云端" in rank(dict(state, action="search_more"))["answer"]
        assert "取消养猫" in rank(dict(state, filters={"cat": True}))["answer"]
    finally:
        live.reset(context)


@pytest.mark.parametrize(
    "reason,size",
    [
        ("http_503", 0),
        ("milvus_unavailable", 1),
        ("cloud_disabled", 200),
    ],
)
def test_indeterminate_results_are_not_described_as_no_match(reason, size):
    with pytest.raises(HTTPException) as error:
        query(CloudError(reason), size)
    assert error.value.status_code == 503


def test_unexpected_errors_propagate_before_any_restricted_response():
    error = RuntimeError("unexpected")
    with pytest.raises(RuntimeError) as raised:
        query(error)
    assert raised.value is error


def test_fixed_descriptors_only():
    assert (
        search_terms("北路 199 号，私密备注 123456，地铁", InventoryFilters(mode="WHOLE")) == "整租"
    )
    assert search_terms(("地铁", "私密备注"), InventoryFilters(mode="WHOLE")) == "整租 地铁"


def test_new_district_verified_without_inventory_scan_or_vector_writes():
    api = EnjoyRent(None, "fixture", delegated=True)
    api.candidates = AsyncMock(return_value=[{"unitId": 1}])
    query = "找宁波市鄞州区的整租"
    regions = asyncio.run(api.current_regions(query, {}, {}))
    api.candidates.assert_awaited_once_with("", {"city": "宁波", "district": "鄞州区"}, limit=1)
    assert region_changes(query, regions, {}) == {"city": "宁波", "district": "鄞州区"}
    api.candidates.reset_mock()
    for phrase in (
        "宁波市鄞州区",
        "杭州和宁波海曙区",
        "不考虑宁波海曙区",
        "宁波东湖小区",
        "杭州整租",
    ):
        assert asyncio.run(api.current_regions(phrase, regions, {})) == regions
    api.candidates.assert_not_awaited()


def test_unrecognized_district_does_not_widen_the_query():
    from backend.constraints import ClarificationRequired

    api = EnjoyRent(None, "fixture", delegated=True)
    api.candidates = AsyncMock(return_value=[])
    text = "宁波虚构区整租"
    regions = asyncio.run(api.current_regions(text, {}, {}))
    assert not regions
    with pytest.raises(ClarificationRequired):
        region_changes(text, regions, {})
