"""AMap contract checks using synthetic coordinates and HTTPX MockTransport only."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from backend import amap

NOW = datetime(2026, 12, 18, 0, 1, tzinfo=UTC)
FAKE = "test-only-no-credential"


@pytest.fixture
def config():
    return {
        "verified": True,
        "citycode": "0571",
        "origins": {"P101": "120.11,30.33", "P105": "120.21,30.21"},
        "stations": {"江陵路": "120.22,30.11"},
    }


@pytest.fixture
def places(tmp_path, config):
    path = tmp_path / "public.json"
    path.write_text(json.dumps(config), "utf8")
    return amap.load_places(path)


@pytest.mark.parametrize(
    ("condition", "date"),
    [
        ("工作日08:30出发", "2026-12-18T08:30:00+08:00"),
        ("工作日08:01出发", "2026-12-21T08:01:00+08:00"),
        ("工作日07:59出发", "2026-12-21T07:59:00+08:00"),
        ("周末00:00出发", "2026-12-19T00:00:00+08:00"),
    ],
)
def test_departure_in_shanghai(condition, date):
    assert amap.departure(condition, NOW).isoformat() == date
    assert amap.departure(condition, datetime(2026, 12, 18, 8, 1)).isoformat() == date


def test_example_and_duplicate_place_keys_are_rejected(tmp_path, config):
    with pytest.raises(ValueError):
        amap.load_places(Path(__file__).parents[1] / "fixtures/public-places.example.json")
    path = tmp_path / "duplicate.json"
    path.write_text(json.dumps(config).replace('"P101":', '"P101":"120.12,30.21","P101":'), "utf8")
    with pytest.raises(ValueError):
        amap.load_places(path)


@pytest.mark.parametrize(
    "override",
    [
        {"verified": 1},
        {"citycode": "330100"},
        {"origins": {"U101": "120.12,30.22"}},
        {"origins": {"P101": "30.2,120.1"}},
        {"origins": {"P101": "0.000000,0.000000"}},
        {"stations": {"江陵路": "120.1234567,30.21"}},
        {"stations": {"江陵路": "120.12,30.21&other=1"}},
        {"stations": {}},
        {"unexpected": "value"},
    ],
)
def test_reject_unreviewed_or_malformed_places(tmp_path, config, override):
    path = tmp_path / "public.json"
    path.write_text(json.dumps({**config, **override}), "utf8")
    with pytest.raises(ValueError):
        amap.load_places(path)


def plan(seconds, kind="地铁线路"):
    return {
        "cost": {"duration": seconds},
        "segments": [{"walking": {}}, {"bus": {"buslines": [{"type": kind}]}}],
    }


def reply(*plans):
    return httpx.Response(200, json={"status": "1", "route": {"transits": list(plans)}})


def run(places, handler, **overrides):
    options = {
        "ids": ["U101"],
        "station": "江陵路",
        "condition": "工作日08:30出发",
        "mode": "地铁",
        "places": places,
        "before_call": lambda: None,
        "key": FAKE,
        "now": NOW,
        "transport": httpx.MockTransport(handler),
    }
    return asyncio.run(amap.estimate(**{**options, **overrides}))


@pytest.mark.parametrize(
    "override",
    [
        {"station": "未经核对的站"},
        {"station": "120.12,30.21"},
        {"mode": "骑行"},
        {"condition": "工作日09:00前到达"},
        {"condition": "周末24:00出发"},
        {"condition": "工作日10:60出发"},
        {"condition": "08:30出发"},
        {"ids": ["U103", "U999"]},
    ],
)
def test_unsupported_queries_do_not_spend_budget(places, override):
    def fail(*_args):
        pytest.fail("unsupported query reached billing or transport")

    result = run(places, fail, before_call=fail, **override)
    assert result == dict.fromkeys(override.get("ids", ["U101"]))


def test_public_endpoints_only_and_one_reservation_per_distinct_origin(places, caplog):
    events = []
    caplog.set_level(logging.DEBUG)

    def handle(request):
        events.append("sent")
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == amap.ENDPOINT
        params = dict(request.url.params)
        assert params.pop("origin") in ("120.110000,30.330000", "120.210000,30.210000")
        assert params == {
            "city1": "0571",
            "city2": "0571",
            "strategy": "7",
            "key": FAKE,
            "show_fields": "cost",
            "destination": "120.220000,30.110000",
            "time": "8-30",
            "date": "2026-12-18",
        }
        return reply(plan("300", "普通公交线路"), plan("1920"), plan("1801"))

    result = run(
        places,
        handle,
        ids=["U105", "U106", "U101", "U102"],
        before_call=lambda: events.append("budget"),
    )
    assert result == {"U105": 31, "U106": 31, "U101": 31, "U102": None}
    assert events == ["budget", "sent"] * 2
    assert FAKE not in caplog.text and "120.220000" not in caplog.text


def test_transit_strategy_does_not_prove_subway_travel(places):
    bus = plan("900", "普通公交线路")
    bus["segments"][1]["bus"]["buslines"][0]["name"] = "地铁站接驳车"
    assert run(places, lambda _: reply(bus)) == {"U101": None}
    assert run(places, lambda _: reply()) == {"U101": None}

    def handle(request):
        assert request.url.params["strategy"] == "0"
        return reply(bus)

    assert run(places, handle, mode="公交") == {"U101": 15}


@pytest.mark.parametrize("duration", [True, 0, -2, "30分", "1.5", None, 86401])
def test_invalid_durations_are_never_treated_as_verified(places, duration):
    with pytest.raises(ConnectionError, match="^$"):
        run(places, lambda _: reply(plan(duration)))


@pytest.mark.parametrize(
    "failure", ["timeout", "redirect", "service", "malformed", "http", "budget"]
)
def test_failure_stops_without_retry_or_leaking_details(places, caplog, failure):
    events = []
    caplog.set_level(logging.DEBUG)

    def reserve():
        events.append("budget")
        if failure == "budget":
            raise ValueError(FAKE)

    def handle(request):
        events.append("sent")
        logging.getLogger("httpcore.http11").debug("redirect %s", request.url)
        if failure == "timeout":
            raise httpx.ReadTimeout(str(request.url))
        if failure == "redirect":
            return httpx.Response(302, headers={"location": str(request.url)})
        if failure == "service":
            return httpx.Response(200, json={"status": "0", "info": FAKE})
        if failure == "malformed":
            return httpx.Response(200, text=FAKE)
        return httpx.Response(503, text=FAKE)

    with pytest.raises(ConnectionError, match="^$") as caught:
        run(places, handle, ids=["U101", "U105"], before_call=reserve)
    assert caught.value.__context__ is None
    assert events == (["budget"] if failure == "budget" else ["budget", "sent"])
    assert FAKE not in caplog.text and "120.220000" not in caplog.text
