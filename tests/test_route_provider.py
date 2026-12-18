"""Map mode uses an actual MCP client/server pair, a stubbed HTTP transport and a private ledger."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from backend import catalog, cloud, graph, route_provider
from backend.cache import TransientCache
from backend.parse import Filters
from backend.telemetry import RunTrace, current_run
from backend.tools import StdioPool


@pytest.fixture
def enabled(monkeypatch, tmp_path):
    path = tmp_path / "places.json"
    path.write_text(
        json.dumps(
            {
                "verified": True,
                "citycode": "0571",
                "origins": {"P105": "120.11,30.22"},
                "stations": {"江陵路": "120.02,30.17"},
            }
        ),
        "utf8",
    )
    monkeypatch.setattr(route_provider, "PLACES", path)
    for key in (
        "RENT_AMAP_ACTIVE",
        "RENT_AMAP_PLACESET",
        "AMAP_WEB_SERVICE_KEY",
        "RENT_AMAP_MAX_CNY_PER_CALL",
    ):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "not-passed")
    monkeypatch.setenv("RENT_BUDGET_CNY", "0.025")
    route_provider.activate(
        {"AMAP_WEB_SERVICE_KEY": "test-map-placeholder", "RENT_AMAP_MAX_CNY_PER_CALL": "0.025"}
    )
    requests = []

    def response(request):
        requests.append(request.url.host)
        return httpx.Response(
            200, json={"status": "1", "route": {"transits": [{"cost": {"duration": "1741"}}]}}
        )

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(response))
    return path, requests


@pytest.mark.parametrize("price", ["", "0", "-0.1", "Infinity", "nan", "invalid", "1.01"])
def test_unpriced_map_never_sends(price):
    with pytest.raises(ValueError):
        route_provider.charge_units(price)
    assert route_provider.charge_units("0.00000001") == 1
    assert not route_provider.child_environment()


def test_obeys_service_scope_and_date(enabled):
    env = route_provider.child_environment()
    assert "DASHSCOPE_API_KEY" not in env and "RENT_MYSQL_URL" not in env
    assert set(env) == {
        "AMAP_WEB_SERVICE_KEY",
        "RENT_AMAP_PLACESET",
        "RENT_BUDGET_CNY",
        "RENT_LEDGER",
        "RENT_AMAP_ACTIVE",
        "RENT_AMAP_MAX_CNY_PER_CALL",
    }
    before = datetime(2026, 12, 15, 7, 30, tzinfo=catalog.SHANGHAI)
    after = before.replace(hour=9)
    assert route_provider.cache_scope("工作日08:00出发", before) != route_provider.cache_scope(
        "工作日08:00出发", after
    )


def test_join_usage_from_mcp_and_recheck_budget(enabled):
    async def run():
        async with create_connected_server_and_client_session(catalog.mcp) as session:
            pool = StdioPool()
            pool.session = session
            pool.ready.set()
            ct = catalog.client_session.set(pool)
            temp = graph.cache.set(TransientCache(None))

            async def turn(condition, memo=None):
                run_id = uuid4().hex
                with cloud.collect_usage(run_id) as usage:
                    trace = RunTrace(run_id, usage)
                    token = current_run.set(trace)
                    try:
                        filters = Filters(
                            station="江陵路", commuteMode="公交", minutes=35, condition=condition
                        )
                        trace.route_plan = (filters.station, condition, filters.commuteMode)
                        result = await graph.commute(
                            {
                                "verified": [
                                    catalog.public(catalog.UNITS[u]) for u in ("U105", "U106")
                                ],
                                "filters": filters.model_dump(),
                                "route_memo": memo or {},
                            }
                        )
                        cloud.collect_map_receipts(run_id)
                        return result, trace.public()
                    finally:
                        current_run.reset(token)

            try:
                first, trace = await turn("工作日08:30出发")
                assert trace["usage"]["costCny"] == 0.025 and trace["usage"]["calls"] == 1
                assert len(first["verified"]) == 2
                assert {u["minutes"] for u in first["verified"]} == {30}
                assert all("高德公交估算" in u["route"]["source"] for u in first["verified"])
                again, hit = await turn("工作日08:30出发", first["route_memo"])
                assert again["verified"] == first["verified"]
                assert (
                    hit["routeReuse"]["session"] == ["U105", "U106"] and hit["usage"]["calls"] == 0
                )
                arrival, unknown = await turn("工作日09:00前到达", first["route_memo"])
                assert not arrival["verified"] and "高德" in arrival["note"]
                assert not unknown["degraded"] and not unknown["tools"][0]["knownIds"]
                blocked, failure = await turn("工作日08:45出发", first["route_memo"])
                assert not blocked["verified"] and failure["degraded"] == ["route_unavailable"]
                assert enabled[1] == ["restapi.amap.com"]
            finally:
                graph.cache.reset(temp)
                catalog.client_session.reset(ct)

    asyncio.run(run())
    assert cloud.ledger_summary()["calls"] == 1
    assert cloud.ledger_summary()["byModel"]["amap-transit"]["costCny"] == 0.025


def test_rejects_unbound_and_mutated_input(enabled):
    import time

    for meta in (
        None,
        SimpleNamespace(rentagentRun="invalid"),
        SimpleNamespace(rentagentRun=uuid4().hex, rentagentClock=1),
    ):
        with pytest.raises(ConnectionError):
            asyncio.run(
                route_provider.from_mcp(["U105"], "江陵路", "工作日08:30出发", "公交", meta=meta)
            )
    enabled[0].write_text("{}", "utf8")
    with pytest.raises(ConnectionError):
        asyncio.run(
            route_provider.from_mcp(
                ["U105"],
                "江陵路",
                "工作日08:30出发",
                "公交",
                meta=SimpleNamespace(rentagentRun=uuid4().hex, rentagentClock=time.time()),
            )
        )
    assert enabled[1] == [] and cloud.ledger_summary()["calls"] == 0
