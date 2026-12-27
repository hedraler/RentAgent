"""Verify the HK two-stage read and reject stale inventory at the last boundary."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend import graph
from backend.enjoy import live
from backend.retrieval.platform import PlatformRetriever
from backend.telemetry import RunTrace, current_run


@contextmanager
def inventory(size=4):
    rows = {
        str(i): dict(
            unitId=str(i),
            propertyId=str(100 + i),
            availability="AVAILABLE",
            rentalMode="WHOLE",
            city="杭州",
            district="西湖区",
            publicDescription="有独立厨房。" if i == size else "书桌。",
            revision=4,
            monthlyRentFen=300000 - i * 100,
            name=f"样本 {i}",
            petPolicy="CAT_ALLOWED" if i == size else "UNKNOWN",
            bath=None,
        )
        for i in range(1, size + 1)
    }
    hits = [
        dict(
            unitId=int(uid),
            propertyId=int(row["propertyId"]),
            version=4,
            monthlyRentFen=row["monthlyRentFen"],
            score=int(uid == "2"),
        )
        for uid, row in rows.items()
    ]
    platform = SimpleNamespace(
        delegated=True,
        candidates=AsyncMock(return_value=hits),
        check=AsyncMock(side_effect=lambda ids: {uid: rows[uid] for uid in ids if uid in rows}),
    )
    engine = PlatformRetriever(None, embedder=None, ranker=None, backend="off")
    trace = RunTrace("test", None)
    auth = live.set(platform)
    reader = graph.retriever.set(engine)
    run = current_run.set(trace)
    try:
        yield platform, rows, trace
    finally:
        live.reset(auth)
        graph.retriever.reset(reader)
        current_run.reset(run)


def start(**filters):
    return dict(
        text="杭州整租", action="search", filters={"city": "杭州", "mode": "WHOLE", **filters}
    )


async def finish(state):
    state.update(await graph.verify(state))
    state.update(graph.collect(state))
    if state["replan"]:
        state.update(await graph.verify(state))
        state.update(graph.collect(state))
    state.update(graph.rank(state))
    return state


@pytest.mark.parametrize("size", [1, 4, 5, 6, 10])
def test_two_checks_after_recall_and_order_by_rent(size):
    with inventory(size) as (api, _, trace):
        state = start(order="rent")
        state.update(asyncio.run(graph.retrieve(state)))
        api.check.assert_awaited_once_with([str(i) for i in range(1, size + 1)])
        expected = [str(i) for i in range(size, 0, -1)]
        assert state["units"] == state["verified"] == []
        assert state["candidates"] == expected
        result = asyncio.run(finish(state))
        assert [call.args[0] for call in api.check.await_args_list[1:]] == [
            expected[i : i + 5] for i in range(0, size, 5)
        ]
        assert [row["unitId"] for row in result["units"]] == expected
        assert result["remaining"] == [] and "未启用云端检索" in result["answer"]
        assert trace.retrieval["rankedIds"] == expected
        assert trace.retrieval["timingsMs"]["beforeRerankCheck"] >= 0
        assert (
            sum(len(tool["ids"]) for tool in trace.tools if tool["name"] == "check_units") == size
        )
        assert not result.get("pending_keywords")
        trace.outcome(result)
        assert trace.evidence["pricesMatch"] is True


@pytest.mark.parametrize(
    "changed",
    [
        {"availability": "RENTED"},
        {"availability": "OFFLINE"},
        {"revision": 5},
        {"monthlyRentFen": 398500},
        {"propertyId": "999"},
        {"unitId": "999"},
        {"rentalMode": "ROOM"},
        {"city": "北京"},
        None,
    ],
)
def test_replaced_repriced_or_withdrawn_between_nodes_is_never_public(changed):
    with inventory() as (api, rows, trace):
        state = start()
        state.update(asyncio.run(graph.retrieve(state)))
        if changed is None:
            del rows["2"]
        else:
            rows["2"].update(changed)
        result = asyncio.run(finish(state))
        assert api.check.await_count == 2
        assert len(result["units"]) == 3
        assert "2" not in trace.prices
        assert all(item["unitId"] != "2" for item in result["units"])
        assert "2" in trace.rejected
        assert "2" in trace.retrieval["rankedIds"]  # ranked earlier, rejected before display


def test_all_stale_is_explained_only_after_successful_check():
    with inventory() as (api, rows, _):
        state = start()
        rows.clear()
        state.update(asyncio.run(graph.retrieve(state)))
        result = asyncio.run(finish(state))
        assert api.check.await_count == 1 and result["limited_empty"]
        assert result["units"] == [] and "没有同时符合" in result["answer"]


@pytest.mark.parametrize("status", [401, 403, 503])
def test_check_errors_propagate_without_turning_into_an_empty_result(status):
    with inventory() as (api, _, trace):
        state = start()
        state.update(asyncio.run(graph.retrieve(state)))
        api.check.side_effect = HTTPException(status)
        with pytest.raises(HTTPException) as caught:
            asyncio.run(graph.verify(state))
        assert caught.value.status_code == status
        assert trace.prices == {} and not trace.tools


def test_soft_preference_and_exclusions_still_apply():
    with inventory() as (api, _, trace):
        state = dict(start(preferCat=True), action="search_more", seen_ids=["1"])
        state.update(asyncio.run(graph.retrieve(state)))
        result = asyncio.run(finish(state))
        assert [row["unitId"] for row in result["units"]] == ["4", "2", "3"]
        assert [call.args[0] for call in api.check.await_args_list] == [["2", "3", "4"]] * 2
        assert trace.retrieval["keywordIds"] == ["2"]


@pytest.mark.parametrize("case", ["large", "slots", "compare", "commute", "paid"])
def test_existing_two_stage_path_for_external_or_unbounded_work(case):
    with inventory(11 if case == "large" else 4) as (api, _, trace):
        state = start(station="西湖文化广场" if case == "commute" else None)
        if case in ("slots", "compare"):
            state["action"] = "search_" + case
        if case == "paid":
            engine = graph.retriever.get()
            engine.embedder = object()
            engine._recall = AsyncMock(return_value=([], {}))
        state.update(asyncio.run(graph.retrieve(state)))
        assert not state.get("pending_keywords")
        assert api.check.await_count == 1
        assert "beforeRerankCheck" in trace.retrieval["timingsMs"]
        asyncio.run(graph.verify(state))
        assert api.check.await_count == 2
