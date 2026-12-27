"""Model-driven test cases. Responses here are fixtures, never live model scores."""

import json
import sqlite3
from datetime import timedelta

import pytest

from backend import cloud, graph
from backend.agents.commute_conditions import now
from backend.agents.model import decode
from backend.agents.policy import Denied
from tests.model_fixtures import body, call, send
from tests.model_fixtures import maps as maps
from tests.model_fixtures import tenant as tenant

SEARCH = (
    "search_homes",
    dict(city="杭州", district="滨江区", mode="WHOLE", budget=3400, quiet="prefer"),
)
ADVICE = ("compare_homes", dict(positions=[1, 2], priority="rent"))
LIFT = ("inspect_home", dict(position=1, features=["lift"]))


def setup_cards(t):
    t.script.set(search=SEARCH)
    v = t.run("杭州滨江区整租月租3400内，环境安静更好")
    assert v["filters"]["budget"] == 3400 and v["filters"]["quiet"]
    assert not v["filters"]["quietRequired"] and len(v["units"]) >= 3
    return v


def route(**patch):
    return (
        "resolve_destination",
        dict(
            scope="results",
            consent=True,
            name="杭州东站",
            day=(now().date() + timedelta(days=1)).isoformat(),
            departure="08:00",
            metro=False,
            limit=1800,
        )
        | patch,
    )


def context(t):
    with sqlite3.connect(t.db) as db:
        v = json.loads(db.execute("SELECT state FROM sessions WHERE id=?", (t.sid,)).fetchone()[0])
    return v.get("assistantContext", {})


@pytest.mark.parametrize(
    "line",
    [
        "麻烦帮我确认一下第一套房子有没有电梯",
        "麻烦帮我确认一下第一套房子有没有电梯？",
        "第一套。",
        "换一批，改个时间，取消预约，预算降至一千，再查地图",
        "看一下" * 100,
    ],
)
def test_pending_trip_does_not_override_decision(tenant, maps, line):
    v = setup_cards(tenant)
    tenant.script.set(search=("search_homes", {}), route=route(departure=""))
    tenant.run("仍然这个范围，明天到杭州东站，公共交通")
    assert "pendingRoute" in context(tenant) and not maps.calls
    tenant.script.set(advisor=LIFT)
    final = tenant.run(line)
    assert "电梯" in final["messages"][-1]["text"]
    assert final["listVersion"] == v["listVersion"]
    assert [f[0] for f in tenant.script.frames] == ["supervisor", "advisor"]
    assert not maps.calls and not tenant.platform.posts


def test_same_message_different_functions_and_model_ask(tenant):
    setup_cards(tenant)
    for choice, expected in [
        (ADVICE, "compare"),
        (LIFT, "explain"),
        (("ask", {"missing": "reference"}), "guidance"),
    ]:
        tenant.script.set(advisor=choice)
        v = tenant.run("继续看看")
        assert v["lastAction"] == expected
        assert tenant.script.frames[1][1] == {"compare_homes", "inspect_home", "read_rules", "ask"}
    tenant.script.set(search=("next_batch", {}))
    v = tenant.run("继续看看")
    assert v["lastAction"] == "search_more"
    assert tenant.script.frames[1][1] == {"next_batch", "search_homes", "ask"}


def test_implicit_preference_requirement_and_removal(tenant):
    tenant.script.set(search=("search_homes", dict(prefer=["采光"])))
    tenant.run("我希望房间白天不用开灯也够亮")
    assert context(tenant)["interests"] == dict(rank=["采光"], must=[])
    tenant.script.set(search=("search_homes", dict(must=["电梯"])))
    v = tenant.run("没电梯的就不要给我看了")
    assert context(tenant)["interests"]["must"] == ["电梯"] and not v["units"]
    tenant.script.set(search=("search_homes", dict(remove=["电梯"])))
    assert tenant.run("楼层低的话走楼梯也行，放宽吧")["units"]


def test_delta_replay_and_new_pair(tenant):
    v = setup_cards(tenant)
    tenant.script.set(search=("search_homes", dict(budgetDelta=200)), advisor=ADVICE)
    request = body(v, "上限再加两百，顺便帮我对照前两套")
    updated = send(tenant, request)[-1]["view"]
    assert updated["filters"]["budget"] == 3600
    assert len(updated["messages"][-1]["comparison"]) == 2
    count = len(tenant.script.frames)
    send(tenant, request)
    assert len(tenant.script.frames) == count and tenant.get()["filters"]["budget"] == 3600


@pytest.mark.parametrize(
    "args",
    [
        dict(budgetDelta=200),
        dict(minimum=3000, budget=2999),
        dict(minArea=80, maxArea=40),
        dict(minimum=3000, budget=3000, budgetExclusive=True),
    ],
)
def test_invalid_intervals_no_read(tenant, args):
    tenant.script.set(search=("search_homes", args))
    v = tenant.run("调整一下")
    assert v["listVersion"] == 0 and v["lastAction"] == "guidance"


def test_search_route_compare_and_follow(tenant, maps):
    tenant.script.set(search=SEARCH, route=route(), advisor=ADVICE)
    v = tenant.run("明早八点出发，公共交通到杭州东站半小时内，找房并比较前两套")
    assert v["lastAction"] == "search_compare" and len(v["units"]) == 2
    assert set(v["messages"][-1]["comparisonIds"]) == {"11", "12"}
    assert len(maps.calls) == 1 and maps.calls[0]["limitSeconds"] == 1800
    assert not any(k in json.dumps(v) for k in ('"legs":', '"seconds":', "SYNTHPOI11"))
    tenant.script.set(route=("resolve_destination", dict(consent=True, scope="one", position=2)))
    v = tenant.run("第二套如何换乘")
    assert v["lastAction"] == "directions"
    tenant.script.set(
        route=("resolve_destination", dict(consent=True, scope="one", strategy="changes"))
    )
    v = tenant.run("宁肯慢点也不爱倒车")
    assert maps.calls[-1]["strategy"] == "changes" and maps.calls[-1]["origins"][0]["unitId"] == 12
    tenant.script.set(advisor=ADVICE, maps="declined")
    tenant.run("别用地图，比较之前两套")
    assert len(maps.calls) == 3 and not context(tenant).get("commute")


@pytest.mark.parametrize(
    "cause", ["declined", "no_consent", "fabrication", "past", "not_unique", "unknown", "arrival"]
)
def test_no_map_authorization_from_history(tenant, maps, cause):
    setup_cards(tenant)
    kwargs = {}
    if cause == "no_consent":
        kwargs["consent"] = False
    if cause == "fabrication":
        kwargs["name"] = "合成公园"
    if cause == "past":
        kwargs["day"] = "2001-01-01"
    if cause == "arrival":
        kwargs["arrivalOnly"] = True
    if cause == "not_unique":
        maps.status = "AMBIGUOUS"
    tenant.script.set(
        route=route(scope="one", position=1, **kwargs),
        maps="declined" if cause == "declined" else "requested",
        follow="report_unknown" if cause == "unknown" else "estimate_commute",
    )
    v = tenant.run("问问第一套到杭州东站怎么走")
    assert not maps.calls and v["lastAction"] == "guidance"


def test_read_only_booking_and_guidance(tenant):
    setup_cards(tenant)
    tenant.script.set(booking=("read_window", dict(position=2)))
    assert tenant.run("能不能约后面那间？")["lastAction"].startswith("slots/")
    tenant.script.set(booking=("read_my_status", {}))
    assert tenant.run("那份申请怎么样了？")["lastAction"] == "status"
    for role in ("memory", "confirm", "help"):
        tenant.script.set(jobs=[role])
        assert tenant.run("继续")["lastAction"] == "guidance"
    assert not tenant.platform.posts


def test_model_unavailable_never_uses_old_graph(tenant, monkeypatch):
    setup_cards(tenant)

    def unexpected(*args, **kwargs):
        raise AssertionError("legacy classifier invoked")

    for name in ("requires_list_version", "is_booking_status", "resolve_units", "tour_target"):
        monkeypatch.setattr(graph, name, unexpected)
    monkeypatch.setattr(graph.agent, "ainvoke", unexpected)
    tenant.script.set(search=cloud.CloudError("network_error"))
    v = tenant.run("杭州滨江找房")
    assert v["lastAction"] == "guidance" and v["listVersion"] == 1 and v["units"]

    async def down(*args, **kwargs):
        raise cloud.CloudError("network_error")

    monkeypatch.setattr(cloud, "_request", down)
    assert tenant.run("杭州滨江找房")["listVersion"] == 1


@pytest.mark.parametrize(
    "name,args",
    [
        ("create_booking", {}),
        ("read_window", {"position": 1, "unitId": "1"}),
        ("search_homes", {"budget": "3000"}),
        ("ask", {"url": "private"}),
        ("plan", {"jobs": ["find"]}),
    ],
)
def test_closed_schema(name, args):
    with pytest.raises(Denied):
        decode(call(name, args), [name])


def test_rule_and_history_privacy(tenant):
    setup_cards(tenant)
    tenant.script.set(advisor=("read_rules", {"topic": "withdrawal"}))
    v = tenant.run("取消的条件是？电话13812345678")
    assert "取消" in v["messages"][-1]["text"]
    for _, _, data in tenant.script.frames:
        raw = json.dumps(data["messages"], ensure_ascii=False)
        assert not any(
            k in raw for k in ["13812345678", "unitId", "publicPlaceId", "一号庭院", "local-one"]
        )
