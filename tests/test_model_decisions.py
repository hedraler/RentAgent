"""These tests prove routing invariance under a fixed model, not semantic accuracy."""

import asyncio
import json
import time
from datetime import timedelta

import pytest

from backend.agents import scheduler
from backend.agents.commute_conditions import now
from backend.agents.model import Call, Inspect, Plan
from backend.agents.policy import Settings, TurnBudget
from backend.contracts import InventoryFilters
from tests.model_fixtures import body, send
from tests.model_fixtures import maps as maps
from tests.model_fixtures import tenant as tenant
from tests.test_model_tools import ADVICE, SEARCH, route, setup_cards


class Fixed:
    def __init__(self):
        self.calls = []

    async def choose(self, budget, role, instruction, context, names, *, after=None):
        self.calls.append((role, tuple(sorted(names))))
        if role == "supervisor":
            assert names == ["plan"]
            return Call("plan", Plan(jobs=["advisor"], maps="unused"), "provider_a")
        assert role == "advisor" and set(names) == {
            "ask",
            "read_rules",
            "inspect_home",
            "compare_homes",
        }
        return Call("inspect_home", Inspect(position=1, features=["lift"]), "provider_b")


@pytest.mark.parametrize(
    "size",
    [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19, 20, 21, 24, 28, 30, 32, 60, 150, 500],
)
@pytest.mark.parametrize(
    "content", ["？", "找房预约少换乘", "别再查地图取消比较", "通勤45分钟去地铁站加两百"]
)
def test_unchanged_decisions_across_surface_forms(size, content):
    async def run():
        model = Fixed()
        inputs = dict(
            text=(content * 500)[:size],
            filters=InventoryFilters().model_dump(),
            displayed=[dict(unitId="11"), dict(unitId="12")],
            explicit_selection=False,
        )
        state = dict(
            inputs=inputs,
            model=model,
            session=dict(pendingRoute=dict(metro=False, departure="08:00")),
            budget=TurnBudget(
                Settings(flow="supervised", maps=True), time.monotonic() + 5, lambda _: None
            ),
        )
        state.update(await scheduler.plan(state))
        plan = await scheduler.prepare(state)
        assert [(t.role, t.goal) for t in plan["schedule"]] == [("advisor", "inspect_home")]
        assert plan["calls"]["advisor"].args.position == 1
        assert len(model.calls) == 2

    asyncio.run(run())


def test_all_four_roles_and_no_booking_write(tenant, maps):
    tenant.script.set(
        search=SEARCH, route=route(), advisor=ADVICE, booking=("read_window", {"position": 2})
    )
    v = tenant.run("明天早八点出发，想半小时抵达杭州东站，找房对比并看看第二套何时能约")
    msg = v["messages"][-1]
    assert v["lastAction"] == "search_compare"
    assert msg["visit"]["unitId"] == msg["comparison"][1]["unitId"]
    assert not tenant.platform.posts and len(maps.calls) == 1
    assert set(x[0] for x in tenant.script.frames) == {
        "supervisor",
        "advisor",
        "search",
        "route",
        "booking",
    }


def test_unauthorized_tool_not_invoked_even_in_composite(tenant, maps):
    tenant.script.set(search=SEARCH, booking=("submit_booking", {}), route=route())
    old = tenant.get()
    events = send(tenant, body(old, "随便"))
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 403
    assert not maps.calls and not tenant.platform.posts and tenant.get() == old


def test_model_decision_avoids_ambiguous_selection(tenant):
    setup_cards(tenant)
    for indexes in ([1, 1], [1, 4], [0, 1]):
        tenant.script.set(advisor=("compare_homes", dict(positions=indexes)))
        assert tenant.run("继续")["lastAction"] == "guidance"
    assert not tenant.platform.posts


def test_no_rebind_after_list_changes(tenant):
    view = setup_cards(tenant)
    args = body(view, "它呢")
    args.pop("listVersion")
    tenant.script.frames.clear()
    assert tenant.client.post(tenant.path + "/runs", json=args).status_code == 409
    assert not tenant.script.frames


def test_unselected_subject_cannot_fall_through_to_rules(tenant):
    client = tenant.client
    endpoint = tenant.path.split("/sessions/")[0] + "/sessions"
    view = client.post(endpoint, headers=tenant.other, json={}).raise_for_status().json()
    res = client.post(
        endpoint + "/" + view["sessionId"] + "/runs",
        headers=tenant.other,
        json=body(view, "杭州租房"),
    )
    assert res.status_code == 403
    assert not tenant.script.frames and not tenant.platform.posts


def test_date_and_transfer_constraints(tenant, maps):
    tenant.script.set(search=SEARCH, route=route(day="tomorrow", maxTransfers=0))
    v = tenant.run("杭州东站")
    assert not v["units"] and maps.calls[0]["day"] == (now().date() + timedelta(days=1)).isoformat()
    assert maps.calls[0]["maxTransfers"] == 0


def test_receipt_changes_next_action(tenant, maps):
    setup_cards(tenant)
    for action in ["ask", "report_unknown", "estimate_commute"]:
        tenant.script.set(route=route(scope="one", position=1), follow=action)
        view = tenant.run("杭州东站")
        assert view["lastAction"] == ("directions" if action == "estimate_commute" else "guidance")
        follow = tenant.script.frames[-1]
        assert follow[1] == {"ask", "report_unknown", "choose_place", "estimate_commute"}
        assert json.loads(follow[2]["messages"][-1]["content"])["status"] == "unique"
    assert len(maps.calls) == 1


def test_catalog_resolves_only_structured_district(tenant):
    tenant.script.set(search=("search_homes", dict(city="杭州", district="滨江")))
    v = tenant.run("不相关的地名，不应覆盖模型提出的查询")
    assert v["filters"]["district"] == "滨江区" and v["units"]
    tenant.script.set(search=("search_homes", dict(district="合成")))
    assert tenant.run("杭州滨江区")["lastAction"] == "guidance"


def test_new_results_projected_without_old_card_count(tenant):
    tenant.script.set(search=SEARCH, advisor=ADVICE)
    v = tenant.run("查一批房并帮我对照一下头两套")
    assert v["lastAction"] == "search_compare"
    ctx = next(
        json.loads(p["messages"][1]["content"])
        for role, _, p in tenant.script.frames
        if role == "advisor" and len(p["messages"]) == 2
    )
    assert "可引用卡片数" not in ctx and "引用范围" in ctx
