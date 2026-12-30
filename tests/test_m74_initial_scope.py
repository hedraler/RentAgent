"""A missing initial amenity vote can be elicited, never fabricated."""

import asyncio
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.agents import model, scheduler
from backend.agents.dialogue import tenant_span
from backend.agents.grounding import admissible
from backend.agents.language import payload, valid_payload
from backend.agents.policy import Denied, Settings, TurnBudget, Unavailable
from backend.agents.response_evidence import build, writer_projection
from backend.contracts import InventoryFilters
from tests.model_fixtures import call
from tests.test_m74_communication import comparison


def run(overrides=None, initial=None, patch=None, params=None, fail=False):
    base = dict(
        jobs=["search"], maps="unused", delivery="overview", areaLimits=[], sessionUpdate="keep"
    )
    budget = TurnBudget(
        Settings(flow="supervised", response="stream"),
        time.monotonic() + 20,
        lambda _: None,
        calls=2,
    )
    verification = []

    async def assess_amenities(local, text):
        assert local is budget and not local.retried
        assert text == tenant_span(turn["inputs"]["text"]) and "13800138000" not in text
        verification.append(text)
        if fail:
            raise Unavailable("timeout")
        values = {"requiredAmenities": ["采光"], **(overrides or {})}
        return model.decode(call("verify_amenities", values), ["verify_amenities"])

    request = model.Call(
        "search_homes", model.Search(**(patch or {"city": "杭州", "must": ["采光"]})), "first"
    )
    turn = {
        "session": {"natural": True, "version": 0, "listVersion": 0},
        "inputs": {
            "text": "只接受有书面记载的条件，电话13800138000。",
            "filters": InventoryFilters().model_dump(),
            "preferences": {},
            "explicit_selection": False,
            "displayed": [],
        },
        "plan": model.Plan(**{**base, **(initial or {})}),
        "calls": {"search": request},
        "model": SimpleNamespace(assess_amenities=assess_amenities),
        "budget": budget,
    }
    for section, edits in (params or {}).items():
        if isinstance(turn[section], dict):
            turn[section].update(edits)
        else:
            for key, value in edits.items():
                setattr(turn[section], key, value)
    previous = deepcopy((turn["inputs"], turn["session"], turn["plan"], turn["calls"]))
    try:
        revised = asyncio.run(scheduler._reconcile(turn, request))
    except Denied:
        assert len(verification) == 1
        raise
    finally:
        assert previous == (turn["inputs"], turn["session"], turn["plan"], turn["calls"])
        assert not budget.tools and not budget.retried
    assert revised["calls"]["search"] == request
    assert revised["plan"].delivery == "overview"
    return len(verification), revised["plan"].requiredAmenities


def test_fresh_independent_proof_before_reading():
    assert run() == (1, ["采光"])
    assert run(fail=True) == (1, [])


@pytest.mark.parametrize(
    "change",
    [
        {"maps": "requested"},
        {"jobs": ["advisor"]},
        {"requiredFacing": "南"},
        {"areaLimits": [40]},
        {"requiredAmenities": ["电梯"]},
        {"requiredAmenities": ["采光", "书桌"]},
        {"requiredAmenities": []},
        {"requiredAmenities": ["采光", "采光"]},
        {"sessionUpdate": "dropBoth"},
        {"priority": "安静"},
    ],
)
def test_unrelated_vote_cannot_authorize_a_restriction(change):
    if set(change) == {"requiredAmenities"}:
        assert run(overrides=change) == (1, [])
    else:
        # An unrelated parameter is now outside the tool schema altogether.
        with pytest.raises(Denied):
            run(overrides=change)


@pytest.mark.parametrize(
    "original",
    [
        {"requiredAmenities": []},
        {"maps": "requested"},
        {"requiredFacing": "南"},
        {"areaLimits": [40]},
        {"jobs": ["search", "advisor"]},
    ],
)
def test_never_reverse_an_explicit_decision_or_add_an_unrelated_task(original):
    assert run(initial=original) == (0, [])


@pytest.mark.parametrize(
    "state",
    [
        {"session": {"version": 1}},
        {"session": {"listVersion": 1}},
        {"session": {"pendingRoute": {"housing": {}}}},
        {"inputs": {"preferences": {"quiet": {}}}},
        {"inputs": {"displayed": [{}]}},
        {"session": {"notes": {"priority": "之前的偏好"}}},
        {"budget": {"calls": 5}},
        {"budget": {"response_calls": 1}},
    ],
)
def test_initial_review_is_unavailable_in_context(state):
    assert run(params=state) == (0, [])


def test_tenant_attribution_requires_an_actual_source():
    sentence = "你明确书桌优先。"
    assert not admissible(comparison(租客本轮="请比较。"), sentence)
    assert admissible(comparison(租客本轮="书桌优先。"), sentence)


def test_commute_only_uses_same_pair_without_inventing_map_permission():
    homes = [
        dict(
            unitId=str(i),
            propertyId=str(i),
            revision=1,
            area=area,
            monthlyRentFen=money,
            rentalMode="WHOLE",
            name="样本",
            availability="AVAILABLE",
            publicDescription="",
        )
        for i, area, money in [(1, 40, 320000), (2, 46, 340000)]
    ]
    inputs = dict(text="按相同条件对比这两套。", displayed=homes, filters={"budget": 3600})
    s = {
        "inputs": inputs,
        "session": {},
        "plan": model.Plan(jobs=["route", "advisor"], maps="requested"),
    }
    outcome = dict(
        action="compare",
        exclusive="commute",
        comparison=homes,
        displayed=homes,
        transient=dict(
            examined=2,
            verified=2,
            kind="summary",
            items=[
                {"unitId": "1", "seconds": 2120, "status": "OK"},
                {"unitId": "2", "seconds": 1500, "status": "OK"},
            ],
        ),
        commuteState={"limit": 3000},
        comparisonGoal="facts",
        notes={},
    )
    content = build(s, outcome).content
    assert content["任务结果"]["仅比单项"] == "通勤估时"
    assert content["通勤核验"]["比较中估时较短"] == "第二套"
    assert all(not row for row in content["可租房源核验"].values())
    assert not content.get("差值") and "筛选现值" not in content
    for review in (False, True):
        body = payload(
            content if review else writer_projection(content),
            review=review,
            candidate="第二套通勤估时更短。" if review else "",
        )
        assert valid_payload(body, "platform_verify" if review else "platform_response")
        assert not any(
            x in body["messages"][1]["content"] for x in ("2120", "1500", "3200", "3400", "3600")
        )
    del outcome["transient"]
    del outcome["commuteState"]
    assert not build(s, outcome).content.get("通勤核验")
    assert model.Advice(positions=[1, 2], exclusive="commute").exclusive == "commute"


@pytest.mark.parametrize(
    "field,key,actual,irrelevant",
    [
        ("area", "面积㎡", "面积更大", "月租元"),
        ("rent", "月租元", "月租更低", "面积㎡"),
    ],
)
def test_search_and_one_dimension_comparison_share_a_batch_not_unrelated_measurements(
    field, key, actual, irrelevant
):
    homes = [
        dict(
            unitId=str(i),
            propertyId=str(i),
            revision=1,
            area=area,
            monthlyRentFen=money,
            rentalMode="WHOLE",
            name="合成房源",
            availability="AVAILABLE",
            publicDescription="",
        )
        for i, area, money in [(1, 40, 320000), (2, 46, 340000), (3, 53, 370000)]
    ]
    turn = {
        "inputs": {"text": "找房并对照新列表前两套。", "filters": {}, "displayed": []},
        "session": {},
        "plan": model.Plan(jobs=["search", "advisor"], maps="unused"),
    }
    result = dict(
        action="search_compare",
        units=homes,
        comparison=homes[:2],
        exclusive=field,
        comparisonGoal="facts",
        requestedFacts=[field],
        notes={},
    )
    ledger = build(turn, result)
    assert len(ledger.rows) == 3
    info = ledger.content
    assert info["任务结果"]["本批展示"] == 3
    assert info["任务结果"]["仅比单项"] == key
    assert info["任务结果"]["差值对象"] == ["第一套", "第二套"]
    assert actual in info["差值"] and len(info["差值"]) == 2
    assert set(info["可租房源核验"]) == {"第一套", "第二套"}
    for review in (True, False):
        body = payload(
            info if review else writer_projection(info), review=review, candidate="找到三套。"
        )
        assert irrelevant not in body["messages"][1]["content"]
        assert valid_payload(body, "platform_verify" if review else "platform_response")
    assert not admissible(ledger, "第一套月租3200元。" if field == "area" else "第二套面积46㎡。")
