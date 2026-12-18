"""Durable regression cases. Held-out evaluation data are deliberately not imported."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from backend import cloud
from backend.memory import prompt_context
from backend.parse import Filters, extract, local_changes


@pytest.mark.parametrize(
    ("text", "previous", "changes"),
    [
        ("月租两千零五十到两千八百五十元，从低到高排", {}, {"minimum": 2050, "budget": 2850}),
        ("之前说好的下限往上提150块", {"minimum": 2000, "budget": 2950}, {"minimum": 2150}),
        ("月租最多三千零八十，最好有独卫", {}, {"budget": 3080, "preferBath": True}),
        ("取消租金下限，最高三千二百五十", {"minimum": 2500}, {"minimum": None, "budget": 3250}),
        (
            "工作日早上七点四十从家出发，坐地铁到西湖文化广场站",
            {},
            {"condition": "工作日07:40出发", "station": "西湖文化广场"},
        ),
        (
            "工作日八点半前要到龙翔桥站，车程不超35分钟",
            {},
            {"condition": "工作日08:30前到达", "station": "龙翔桥", "minutes": 35},
        ),
        (
            "换到周六，出门时间不变",
            {"condition": "工作日07:30出发"},
            {"condition": "周末07:30出发"},
        ),
        (
            "我到江陵路站，出发时间改为下午两点一刻",
            {},
            {"condition": "工作日14:15出发", "station": "江陵路"},
        ),
        (
            "不用限制通勤时长了，依然选路上最快的",
            {"station": "龙翔桥", "minutes": 30},
            {"minutes": None, "order": "route"},
        ),
        (
            "租金上限取消，必须允许养猫",
            {"budget": 3200, "preferCat": True},
            {"budget": None, "cat": True, "preferCat": False},
        ),
    ],
)
def test_explicit_state_change(text, previous, changes):
    patch = local_changes(text, previous)
    assert Filters(**{**previous, **patch}) == Filters(**{**previous, **changes})


@pytest.mark.parametrize(
    ("text", "raw", "expected"),
    [
        (
            "租金3200以内，最好带独卫",
            {"budget": 9999, "bathroom": True},
            {"budget": 3200, "preferBath": True},
        ),
        (
            "现场环境希望安静",
            {"quiet": True, "quietRequired": True, "budget": 9999},
            {"quiet": True},
        ),
        ("去钱江路站", {"station": "凭空出现的地方", "district": "余杭区"}, {"station": "钱江路"}),
        ("允许养猫就更好", {"cat": True}, {"preferCat": True}),
        ("一定允许养猫", {"preferCat": True}, {"cat": True}),
        ("没独卫的就不用给我看了", {"bathroom": False}, {"bathroom": True}),
        ("安静是硬性要求，不能只算偏好", {"quiet": True}, {"quiet": True, "quietRequired": True}),
        (
            "合租的房间要带独卫，清静点更好",
            {"preferBath": True, "quiet": True},
            {"mode": "ROOM", "bathroom": True, "quiet": True},
        ),
        ("希望安静一点", {"quiet": True}, {"quiet": True}),
        ("希望卧室不被马路打扰", {"quiet": True, "station": None}, {"quiet": True}),
    ],
)
def test_checked_model_patch(monkeypatch, text, raw, expected):
    monkeypatch.setenv("RENT_PARSER", "qwen")
    monkeypatch.setattr(cloud, "chat", AsyncMock(return_value={"content": json.dumps(raw)}))
    previous = {"station": "江陵路", "district": "滨江区", "budget": 3500}
    result, source = asyncio.run(extract(text, {"filters": previous}))
    assert source == "qwen"
    assert Filters(**{**previous, **result}) == Filters(**{**previous, **expected})


@pytest.mark.parametrize("text", ["明天25:30出发", "九点六十分前到", "工作日23:91出发"])
def test_invalid_clock(text):
    with pytest.raises(ValueError):
        local_changes(text)


def test_context_is_a_bounded_snapshot():
    snapshot = {
        "filters": Filters(budget=3200, minimum=0, cat=True).model_dump(),
        "messages": [{"text": "hidden user conversation" * 500}] * 100,
        "actions": ["search"] * 200,
        "units": [{"unitId": f"U{i}", "publicDescription": "private"} for i in range(20)],
        "draft": {"unitId": "U123", "confirmationToken": "secret"},
    }
    context = prompt_context(snapshot)
    serialized = json.dumps(context, ensure_ascii=False)
    assert len(serialized.encode()) < 1024 and len(context["recentActions"]) == 3
    assert not any(canary in serialized for canary in ("secret", "hidden", "private"))
    assert context["filters"]["minimum"] == 0 and context["filters"]["budget"] == 3200
    assert context["selectedUnitId"] == "U123" and len(context["displayedUnitIds"]) == 3
