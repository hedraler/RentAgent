"""No inventory, persistence or HTTP. Exercise the real pre-read proposal and binding path."""

import asyncio
import json
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend import cloud
from backend.agents import model, scheduler
from backend.agents.policy import Denied, Settings, TurnBudget
from backend.contracts import InventoryFilters
from backend.telemetry import RunTrace, current_run
from tests.model_fixtures import call


@pytest.fixture
def turn(monkeypatch):
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")
    monkeypatch.setattr(cloud, "_client", object)
    frames = []
    trace = RunTrace("offline", cloud.Usage("offline"))
    token = current_run.set(trace)
    inputs = dict(
        text="我说的是采光，不是价格。",
        filters=InventoryFilters(
            budget=3500, minimum=2200, budgetExclusive=True, city="杭州", quiet=True, minArea=30
        ).model_dump(),
        explicit_selection=False,
        displayed=[{"unitId": "private-previous-id"}],
        seen_ids=[],
    )
    session = dict(
        natural=True,
        afterGuidance=True,
        interests={"must": ["电梯"], "rank": ["电梯", "书桌"]},
        dialogue=[["租客", "都不太喜欢。"], ["上次回复", "想改善哪方面？"]],
    )
    budget = TurnBudget(
        Settings(flow="supervised", response="stream"),
        time.monotonic() + 20,
        lambda _: None,
        calls=1,
    )
    plan = model.Plan(jobs=["search"], requiredAmenities=[], maps="unused")

    def run(proposal, vote=None):
        answers = [call("search_homes", proposal), vote]
        answers[0]["choices"][0]["message"]["tool_calls"][0]["id"] = "original"

        async def upstream(url, payload, kind, **kwargs):
            assert (url, kind) == (cloud.CHAT, "platform_chat")
            assert model.valid_payload(payload)
            frames.append(payload)
            answer = answers.pop(0)
            assert answer is not None, "unexpected second vote"
            if isinstance(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr(cloud, "_request", upstream)
        before = deepcopy((inputs, session, plan))
        state = dict(inputs=inputs, session=session, plan=plan, model=model.Qwen(), budget=budget)
        try:
            return asyncio.run(scheduler.prepare(state))
        finally:
            assert before == (inputs, session, plan)
            assert budget.tools == budget.response_calls == 0
            assert budget.calls <= 6 and not budget.retried

    try:
        yield SimpleNamespace(
            run=run,
            frames=frames,
            inputs=inputs,
            session=session,
            plan=plan,
            budget=budget,
            trace=trace,
        )
    finally:
        current_run.reset(token)


def test_correction_of_dislike_needs_an_independent_preference_vote(turn):
    result = turn.run({"must": ["采光"]}, call("search_homes", {"prefer": ["采光"]}))
    assert "prepared" in result, (result, turn.trace.degraded)
    homes = result["prepared"]
    assert homes["filters"] == turn.inputs["filters"]
    assert homes["interests"] == {"must": ["电梯"], "rank": ["书桌", "采光", "电梯"]}
    assert result["calls"]["search"].id == "original"
    assert result["calls"]["search"].args.model_dump(exclude_unset=True) == {"prefer": ["采光"]}
    assert [t.goal for t in result["schedule"]] == ["search_homes"]
    assert [event["role"] for event in turn.budget.ledger] == ["search", "search"]
    assert not turn.trace.degraded and turn.trace.stages["amenityReconciled"] == 1
    messages = turn.frames[1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert json.loads(messages[1]["content"]) == {"本轮": "我说的是采光,不是价格。"}


def blocked(turn, result, attempts):
    assert set(result) == {"result"}
    assert result["result"]["action"] == "guidance" and result["result"]["pending"] == "amenities"
    assert "amenity_conflict" in turn.trace.degraded
    assert "amenityReconciled" not in turn.trace.stages
    assert len(turn.frames) == attempts


def test_only_current_masked_span_goes_to_reviewer(turn):
    turn.inputs["text"] = "更重视采光，联系 13800138000"
    turn.session.update(notes={"priority": "不重发的历史原话"}, draft=True)
    result = turn.run({"must": ["采光"]}, call("search_homes", {"prefer": ["采光"]}))
    assert "prepared" in result
    first, second = turn.frames
    assert first["messages"][0] != second["messages"][0]
    assert [m["role"] for m in second["messages"]] == ["system", "user"]
    assert {t["function"]["name"] for t in second["tools"]} == model.choices("search")
    raw = json.loads(second["messages"][1]["content"])
    assert set(raw) == {"本轮"} and "更重视采光" in raw["本轮"] and "13800138000" not in str(raw)
    assert "更重视采光" not in str(turn.trace.agents)


def test_agreed_must_and_other_soft_items_are_retained(turn):
    turn.plan.requiredAmenities = ["阳台"]
    turn.inputs["text"] = "只看有阳台的，屋里能亮一些、周围有绿地更好。"
    result = turn.run(
        {"must": ["采光", "阳台"], "prefer": ["绿地"]},
        call("search_homes", {"must": ["阳台"], "prefer": ["绿地", "采光"]}),
    )
    assert result["prepared"]["filters"] == {**turn.inputs["filters"], "balcony": True}
    assert result["prepared"]["interests"] == {
        "must": ["阳台", "电梯"],
        "rank": ["书桌", "采光", "阳台", "电梯", "绿地"],
    }


@pytest.mark.parametrize(
    "field,hard,soft",
    [
        ("quiet", "quietRequired", "quiet"),
        ("bathroom", "bathroom", "preferBath"),
        ("cat", "cat", "preferCat"),
    ],
)
def test_separate_preference_fields_also_need_a_new_explicit_vote(turn, field, hard, soft):
    turn.inputs["text"] = "按刚才的关注点优先看看。"
    turn.inputs["filters"]["quiet"] = False
    result = turn.run({field: "must"}, call("search_homes", {field: "prefer"}))
    assert result["prepared"]["filters"] == {**turn.inputs["filters"], soft: True, hard: False}
    assert len(turn.frames) == 2


@pytest.mark.parametrize(
    "vote",
    [
        call("search_homes", {}),
        call("search_homes", {"must": ["采光"]}),
        call("search_homes", {"prefer": ["电梯"]}),
        call("search_homes", {"prefer": ["采光", "地铁"]}),
        call("search_homes", {"prefer": ["采光", "采光"]}),
        call("search_homes", {"prefer": ["采光"], "cat": "must"}),
        call("search_homes", {"prefer": ["采光"], "quiet": "clear"}),
        call("search_homes", {"prefer": ["采光"], "budget": 3500}),
        call("search_homes", {"prefer": ["采光"], "budgetDelta": 200}),
        call("search_homes", {"prefer": ["采光"], "reset": True}),
        call("search_homes", {"prefer": ["采光"], "clear": ["preferences"]}),
        call("search_homes", {"prefer": ["采光"], "remove": ["书桌"]}),
        call("search_homes", {"prefer": ["采光"], "district": "上城区"}),
        call("search_homes", {"prefer": ["采光"], "count": 2}),
        call("search_homes", {"prefer": ["采光"], "order": "rent"}),
        call("search_homes", {"prefer": ["采光"], "minArea": 60}),
        call("search_homes", {"prefer": ["采光"], "facing": "南"}),
        call("ask", {"missing": "conditions"}),
        call("next_batch"),
        cloud.CloudError("connect_error"),
        TimeoutError(),
    ],
)
def test_second_vote_cannot_drift_or_execute_a_different_tool(turn, vote):
    blocked(turn, turn.run({"must": ["采光"]}, vote), 2)


@pytest.mark.parametrize(
    "reviewed",
    [
        {"must": ["阳台"], "prefer": ["绿地"]},
        {"must": ["阳台"], "prefer": ["采光"]},
        {"prefer": ["阳台", "采光", "绿地"]},
        {"must": ["采光"], "prefer": ["阳台", "绿地"]},
    ],
)
def test_no_partial_acceptance_of_a_disputed_proposal(turn, reviewed):
    turn.plan.requiredAmenities = ["阳台"]
    first = {"must": ["阳台", "采光"], "prefer": ["绿地"]}
    blocked(turn, turn.run(first, call("search_homes", reviewed)), 2)


@pytest.mark.parametrize(
    "proposal",
    [
        {"must": ["采光"], "prefer": ["采光"]},
        {"must": ["采光", "采光"]},
        {"must": ["采光"], "prefer": ["电梯"]},
        {"must": ["采光"], "remove": ["电梯"]},
        {"must": ["采光"], "clear": ["budget"]},
        {"must": ["采光"], "reset": True},
        {"must": ["采光"], "budgetDelta": 200},
        {"must": ["采光"], "district": "上城区"},
        {"must": ["采光"], "quiet": "clear"},
    ],
)
def test_no_new_review_for_ambiguous_or_unrelated_edits(turn, proposal):
    blocked(turn, turn.run(proposal), 1)


@pytest.mark.parametrize(
    "existing,proposal",
    [
        ({"balcony": True}, {"must": ["阳台"]}),
        ({"cat": True}, {"cat": "must"}),
        ({"bathroom": True}, {"bathroom": "must"}),
        ({"quietRequired": True}, {"quiet": "must"}),
        ({}, {"must": ["电梯"]}),
    ],
)
def test_no_second_vote_to_weaken_existing_hard_filters(turn, existing, proposal):
    turn.inputs["filters"].update(existing)
    blocked(turn, turn.run(proposal), 1)


@pytest.mark.parametrize("direction", ["supervisor", "search"])
def test_retained_or_pending_hard_requirements_are_protected_in_both_directions(turn, direction):
    turn.session["pendingRoute"] = {"housing": {"interests": {"must": ["采光"]}}}
    if direction == "supervisor":
        turn.plan.requiredAmenities = ["采光"]
        blocked(turn, turn.run({"prefer": ["采光"]}), 1)
    else:
        blocked(turn, turn.run({"must": ["采光"]}), 1)


@pytest.mark.parametrize("calls,seconds", [(4, 20), (5, 20), (1, 5)])
def test_reserve_planning_slots_and_time_for_remaining_work(turn, calls, seconds):
    turn.budget.calls = calls
    turn.budget.deadline = time.monotonic() + seconds
    blocked(turn, turn.run({"must": ["采光"]}), 1)
    assert turn.budget.calls == calls + 1


@pytest.mark.parametrize("selected,natural", [(True, True), (False, False)])
def test_explicit_card_selection_and_controlled_mode_never_start_a_second_vote(
    turn, selected, natural
):
    turn.inputs["explicit_selection"] = selected
    turn.session["natural"] = natural
    result = turn.run({"must": ["采光"]})
    assert len(turn.frames) == 1
    if selected:
        assert result["result"]["pending"] == "scope"
    else:
        assert "采光" in result["prepared"]["interests"]["must"]


@pytest.mark.parametrize(
    "vote",
    [
        call("create_booking"),
        call("plan", {"jobs": ["search"]}),
        call("search_homes", {"prefer": ["采光"], "maps": "requested"}),
    ],
)
def test_out_of_scope_decision_is_denied_by_normal_adapter(turn, vote):
    with pytest.raises(Denied):
        turn.run({"must": ["采光"]}, vote)
    assert len(turn.frames) == 2 and turn.budget.ledger[-1]["status"] == "blocked"


def test_cancelled_vote_propagates_without_a_read_or_retry(turn):
    with pytest.raises(asyncio.CancelledError):
        turn.run({"must": ["采光"]}, asyncio.CancelledError())
    assert len(turn.frames) == 2 and turn.budget.ledger[-1]["status"] == "cancelled"


def test_already_agreed_hard_conditions_need_no_extra_vote(turn):
    turn.plan.requiredAmenities = ["采光"]
    result = turn.run({"must": ["采光"]})
    assert result["prepared"]["interests"]["must"] == ["采光", "电梯"]
    assert len(turn.frames) == 1 and turn.budget.calls == 2


def test_original_supervisor_recheck_preserves_the_search_contract(turn):
    turn.plan.requiredAmenities = ["采光"]
    first = {"prefer": ["采光"], "budget": 3500, "budgetExclusive": True}
    plan = dict(
        jobs=["search"],
        requiredAmenities=[],
        maps="unused",
        delivery="message",
        sessionUpdate="keep",
        areaLimits=[],
    )
    result = turn.run(first, call("plan", plan))
    assert result["prepared"]["filters"] == turn.inputs["filters"]
    assert result["calls"]["search"].args.model_dump(exclude_unset=True) == first
    assert [a["role"] for a in turn.budget.ledger] == ["search", "supervisor"]
    assert turn.trace.stages["amenityReconciled"] == 1


@pytest.mark.parametrize(
    "edits",
    [
        {"reset": True},
        {"clear": ["preferences"]},
        {"remove": ["电梯"]},
        {"cat": "clear"},
    ],
)
def test_supervisor_recheck_must_not_bypass_a_saved_requirement(turn, edits):
    turn.plan.requiredAmenities = ["采光"]
    turn.inputs["filters"]["cat"] = True
    first = {"prefer": ["采光"], **edits}
    plan = dict(
        jobs=["search"],
        requiredAmenities=[],
        maps="unused",
        delivery="message",
        sessionUpdate="keep",
        areaLimits=[],
    )
    result = turn.run(first, call("plan", plan))
    blocked(turn, result, 1)


@pytest.mark.parametrize("response_calls,tools", [(1, 0), (0, 1)])
def test_no_new_proposals_after_a_read_or_response_begins(turn, response_calls, tools):
    turn.budget.response_calls, turn.budget.tools = response_calls, tools
    state = dict(inputs=turn.inputs, session=turn.session, plan=turn.plan, budget=turn.budget)
    proposal = model.Call("search_homes", model.Search(must=["采光"]), "proposal")
    assert asyncio.run(scheduler._reconcile(state, proposal)) is state
    assert turn.budget.calls == 1


@pytest.mark.parametrize("filters", [{"order": "route"}, {"minutes": 45}, {"station": "测试站"}])
def test_rechecking_a_preference_cannot_drop_prior_transit_filters(turn, filters):
    turn.inputs["filters"].update(filters)
    result = turn.run({"must": ["采光"]}, call("search_homes", {"prefer": ["采光"]}))
    blocked(turn, result, 1)
