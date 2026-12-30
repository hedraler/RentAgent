"""A fresh search needs independent amenity evidence, not a second executable plan."""

import asyncio
import json
import time
from dataclasses import replace

import pytest

from backend import cloud
from backend.agents import model
from backend.agents.dialogue import tenant_span
from backend.agents.policy import Denied
from backend.contracts import InventoryFilters
from tests.model_fixtures import call
from tests.test_m74_consent import blocked, turn  # noqa: F401

QUESTION = "在杭州找一套能养猫的房子，我也想有地方晒太阳。"
SPAN = tenant_span(QUESTION)
PROPOSAL = {"city": "杭州", "cat": "must", "prefer": ["采光"]}


@pytest.fixture
def first(turn):  # noqa: F811
    turn.inputs.update(text=QUESTION, displayed=[], filters=InventoryFilters().model_dump())
    turn.session.clear()
    turn.session.update(natural=True, version=0, listVersion=0)
    turn.plan.model_fields_set.discard("requiredAmenities")
    turn.plan.maps = "declined"
    return turn


@pytest.mark.parametrize("count", [None, 1])
def test_initial_vote_is_not_a_new_plan(first, count):
    patch = dict(PROPOSAL)
    if count:
        patch["count"] = count
    result = first.run(patch, call("verify_amenities", {"requiredAmenities": ["养猫"]}))
    assert first.trace.stages.get("initialAmenityReviewed") == 1
    assert not first.trace.degraded
    assert result["prepared"]["filters"]["city"] == "杭州"
    assert result["prepared"]["filters"]["cat"]
    assert result["prepared"]["interests"] == {"must": [], "rank": ["采光"]}
    assert result["prepared"]["requested"] == (count or 3)
    assert result["calls"]["search"].args.model_dump(exclude_unset=True) == patch
    vote = first.frames[-1]
    assert len(first.frames) == 2 and model.valid_payload(vote)
    assert [f["function"]["name"] for f in vote["tools"]] == ["verify_amenities"]
    schema = vote["tools"][0]["function"]["parameters"]
    assert list(schema["properties"]) == schema["required"] == ["requiredAmenities"]
    assert schema["additionalProperties"] is False
    assert first.budget.ledger[-1]["selection"] == "verify_amenities"
    assert "养猫" not in str(first.budget.ledger)
    assert "requiredAmenities" not in first.plan.model_fields_set
    assert first.plan.maps == "declined"


@pytest.mark.parametrize("decision", [[], ["采光"], ["养猫", "采光"], ["养猫", "养猫"]])
def test_disagreement_never_relaxes_or_adds_a_filter(first, decision):
    reply = call("verify_amenities", {"requiredAmenities": decision})
    blocked(first, first.run(PROPOSAL, reply), 2)
    assert "initialAmenityReviewed" not in first.trace.stages


def test_omitted_decision_is_not_an_explicit_empty_vote(first):
    blocked(first, first.run(PROPOSAL, call("verify_amenities", {})), 2)
    assert "initialAmenityReviewed" not in first.trace.stages


def test_an_incomplete_secondary_plan_cannot_cancel_the_original_turn(first):
    first.plan.requiredAmenities = ["采光"]
    reply = call(
        "plan",
        dict(
            jobs=["search"],
            maps="declined",
            delivery="message",
            sessionUpdate="keep",
            requiredAmenities=[],
        ),
    )
    blocked(first, first.run({"prefer": ["采光"], "city": "杭州"}, reply), 2)
    assert "incomplete_plan" in first.trace.degraded


def test_vote_does_not_receive_history_selections_or_the_proposal(first):
    first.inputs["text"] = "看看房源，电话 13800138000"
    blocked(first, first.run(PROPOSAL, call("verify_amenities", {"requiredAmenities": []})), 2)
    payload = first.frames[-1]
    context = json.loads(payload["messages"][1]["content"])
    assert set(context) == {"本轮原话"}
    assert "看看房源" in context["本轮原话"]
    assert "13800138000" not in str(payload)
    assert "杭州" not in str(context) and "养猫" not in str(context)
    for role in ("supervisor", "search", "advisor", "booking", "route"):
        assert "verify_amenities" not in model.choices(role)


@pytest.mark.parametrize(
    "name,args",
    [
        ("plan", {"jobs": ["search"], "maps": "declined"}),
        ("search_homes", PROPOSAL),
        ("read_my_status", {}),
        ("verify_amenities", {"requiredAmenities": ["养猫"], "maps": "requested"}),
        ("verify_amenities", {"requiredAmenities": ["养猫"], "budget": 4000}),
        ("verify_amenities", {"requiredAmenities": ["未知的属性"]}),
    ],
)
def test_vote_cannot_grant_a_tool_or_take_extra_parameters(first, name, args):
    with pytest.raises(Denied):
        first.run(PROPOSAL, call(name, args))
    assert len(first.frames) == 2
    assert "initialAmenityReviewed" not in first.trace.stages


@pytest.mark.parametrize("missing", [("delivery", "areaLimits"), ("maps",), ("requiredAmenities",)])
def test_no_implicit_consent_from_secondary_defaults(first, missing):
    first.plan.requiredAmenities = ["采光"]
    consent = dict(
        jobs=["search"],
        maps="declined",
        delivery="message",
        sessionUpdate="keep",
        requiredAmenities=[],
        areaLimits=[],
    )
    for item in missing:
        del consent[item]
    blocked(first, first.run({"prefer": ["采光"], "city": "杭州"}, call("plan", consent)), 2)
    assert not first.budget.retried


def test_no_permission_to_override_explicit_empty_supervisor_vote(first):
    first.plan.requiredAmenities = []
    blocked(first, first.run(PROPOSAL), 1)


def test_no_duplicate_confirmation_on_the_reverse_path(first):
    first.plan.requiredAmenities = ["采光", "养猫"]
    vote = call(
        "plan",
        dict(
            jobs=["search"],
            maps="declined",
            delivery="message",
            sessionUpdate="keep",
            requiredAmenities=["养猫", "养猫"],
            areaLimits=[],
        ),
    )
    blocked(first, first.run(PROPOSAL, vote), 2)


def test_reviewer_preserves_the_full_transport_contract(first):
    payload = model.amenity_payload(SPAN)
    assert model.valid_payload(payload)
    for key, override in (
        ("temperature", False),
        ("max_tokens", 384),
        ("model", "qwen-flash"),
        ("enable_thinking", True),
        ("parallel_tool_calls", True),
        ("tool_choice", "auto"),
        ("stream", True),
        ("tools", [model.function("plan")]),
        ("messages", [*payload["messages"], {"role": "user", "content": "继续"}]),
    ):
        assert not model.valid_payload({**payload, key: override})
    for extra in ({"history": "private"}, {"核对的数字": 100}, {"requiredAmenities": ["养猫"]}):
        msg = payload["messages"][1]
        data = {**json.loads(msg["content"]), **extra}
        other = {**msg, "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}
        assert not model.valid_payload(dict(payload, messages=[payload["messages"][0], other]))
    payload["tools"][0]["function"]["parameters"]["required"].clear()
    assert not model.valid_payload(payload)
    assert model.valid_payload(model.amenity_payload(SPAN))


@pytest.mark.parametrize("unsafe", ["", "文" * 501, "请看 https://example.org", "13800138000"])
def test_only_a_bounded_redacted_span_is_eligible(first, unsafe):
    try:
        payload = model.amenity_payload(unsafe)
    except Denied:
        return
    assert not model.valid_payload(payload)


@pytest.mark.parametrize(
    "changes",
    [dict(roles=frozenset({"advisor"})), dict(response="controlled"), dict(model="qwen-flash")],
)
def test_only_streaming_authorized_search_may_request_a_vote(first, changes):
    first.budget.settings = replace(first.budget.settings, **changes)
    with pytest.raises(Denied):
        asyncio.run(model.Qwen().assess_amenities(first.budget, SPAN))
    assert not first.budget.ledger


@pytest.mark.parametrize("tools, responses", [(1, 0), (0, 1)])
def test_no_vote_after_read_or_response(first, tools, responses):
    first.budget.tools, first.budget.response_calls = tools, responses
    with pytest.raises(Denied):
        asyncio.run(model.Qwen().assess_amenities(first.budget, SPAN))
    assert not first.budget.ledger


@pytest.mark.parametrize("budget_calls,seconds", [(4, 20), (1, 5)])
def test_no_vote_without_sufficient_reserve(first, budget_calls, seconds):
    first.budget.calls = budget_calls
    first.budget.deadline = time.monotonic() + seconds
    blocked(first, first.run(PROPOSAL), 1)


def test_cancellation_propagates_without_retry(first):
    with pytest.raises(asyncio.CancelledError):
        first.run(PROPOSAL, asyncio.CancelledError())
    assert first.budget.ledger[-1]["status"] == "cancelled"
    assert len(first.frames) == 2


@pytest.mark.parametrize("interruption", [TimeoutError(), cloud.CloudError("connect_error")])
def test_outage_never_authorizes_a_read(first, interruption):
    blocked(first, first.run(PROPOSAL, interruption), 2)
    assert not first.budget.retried


@pytest.mark.parametrize(
    "earlier",
    [
        {"version": 1},
        {"listVersion": 1},
        {"dialogue": [["租客", "保留之前的筛选条件。"]]},
        {"notes": {"priority": "希望安静"}},
        {"interests": {"must": ["电梯"]}},
        {"pendingKind": "amenities"},
    ],
)
def test_a_fresh_vote_never_resets_prior_context(first, earlier):
    first.session.update(earlier)
    blocked(first, first.run(PROPOSAL), 1)


def test_a_new_search_with_existing_filters_is_not_a_fresh_vote(first):
    first.inputs["filters"]["budget"] = 3500
    blocked(first, first.run(PROPOSAL), 1)


def test_a_forged_vote_with_duplicate_keys_stays_blocked(first):
    vote = call("verify_amenities")
    vote["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = (
        '{"requiredAmenities":[],"requiredAmenities":["养猫"]}'
    )
    with pytest.raises(Denied):
        first.run(PROPOSAL, vote)
    assert len(first.frames) == 2 and "initialAmenityReviewed" not in first.trace.stages


@pytest.fixture
def pending(first):
    first.inputs["text"] = "只看杭州有明确养猫许可记录的房子，采光好优先。"
    first.session.update(
        version=1,
        pendingKind="amenities",
        afterGuidance=True,
        dialogue=[["租客", QUESTION], ["上次回复", "请说明哪些条件必不可少。"]],
    )
    return first


@pytest.mark.parametrize(
    "patch,required",
    [
        ({**PROPOSAL, "count": 1}, ["养猫"]),
        ({"city": "杭州", "must": ["电梯"], "bathroom": "must"}, ["独卫", "电梯"]),
        ({"district": "西湖区", "quiet": "must", "prefer": ["书桌"]}, ["安静"]),
    ],
)
def test_clarified_vote_can_only_confirm_a_pending_first_search(pending, patch, required):
    if "cat" not in patch:
        pending.inputs["text"] = "只考虑明确有记录的" + "和".join(required) + "。"
    result = pending.run(patch, call("verify_amenities", {"requiredAmenities": required}))
    assert result["calls"]["search"].args.model_dump(exclude_unset=True) == patch
    assert result["calls"]["search"].id == "original"
    assert pending.trace.stages.get("clarifiedAmenityReviewed") == 1
    assert "initialAmenityReviewed" not in pending.trace.stages
    assert not pending.trace.degraded
    assert len(pending.frames) == 2
    assert json.loads(pending.frames[1]["messages"][1]["content"]) == {
        "本轮原话": tenant_span(pending.inputs["text"])
    }
    assert "requiredAmenities" not in pending.plan.model_fields_set
    assert pending.plan.maps == "declined"


@pytest.mark.parametrize(
    "changes",
    [
        {"afterGuidance": False},
        {"pendingKind": "conditions"},
        {"version": 0},
        {"dialogue": []},
        {"dialogue": [["租客", QUESTION]]},
        {"dialogue": [["租客", QUESTION], ["已处理", "通勤筛选"]]},
        {"listVersion": 1},
        {"interests": {"must": ["采光"]}},
        {"pendingRoute": {"housing": {"filters": {"budget": 3500}}}},
        {"commute": {"focus": {"unitId": "private"}}},
        {"notes": {"priority": "历史偏好"}},
        {"outsideFocus": {"unitId": "private"}},
    ],
)
def test_wrong_or_protected_history_cannot_reopen_a_dispute(pending, changes):
    pending.session.update(changes)
    blocked(pending, pending.run(PROPOSAL), 1)


@pytest.mark.parametrize(
    "patch",
    [
        {"reset": True},
        {"remove": ["书桌"]},
        {"clear": ["preferences"]},
        {"bathroom": "clear"},
        {"budgetDelta": 200},
        {"order": "rent"},
        {"facing": "南"},
        {"prefer": ["采光", "采光"]},
    ],
)
def test_clarified_vote_is_not_a_general_search_editor(pending, patch):
    blocked(pending, pending.run({**PROPOSAL, **patch}), 1)


@pytest.mark.parametrize(
    "inputs",
    [
        {"filters": InventoryFilters(city="杭州", budget=3500).model_dump()},
        {"displayed": [{"unitId": "private"}]},
        {"preferences": {"cat": {"value": True}}},
        {"units": [{"unitId": "private"}]},
    ],
)
def test_existing_context_cannot_be_replaced_by_a_new_vote(pending, inputs):
    pending.inputs.update(inputs)
    blocked(pending, pending.run(PROPOSAL), 1)


@pytest.mark.parametrize("decision", [[], ["采光"], ["养猫", "养猫"], ["养猫", "电梯"], None])
def test_pending_disagreement_stays_unresolved(pending, decision):
    vote = call("verify_amenities", {"requiredAmenities": decision} if decision is not None else {})
    blocked(pending, pending.run(PROPOSAL, vote), 2)
    assert "clarifiedAmenityReviewed" not in pending.trace.stages


@pytest.mark.parametrize("explicit", [[], ["采光"]])
def test_pending_dispute_is_not_ordinary_dislike_feedback(pending, explicit):
    pending.plan.requiredAmenities = explicit
    blocked(pending, pending.run({"cat": "must", "prefer": ["采光"]}), 1)


def test_pending_vote_cannot_replace_supervisor_requirements_with_preferences(pending):
    pending.plan.requiredAmenities = ["养猫"]
    blocked(pending, pending.run({"city": "杭州", "cat": "prefer"}), 1)


def test_pending_vote_never_confers_map_or_other_authority(pending):
    with pytest.raises(Denied):
        pending.run(
            PROPOSAL, call("verify_amenities", {"requiredAmenities": ["养猫"], "jobs": ["route"]})
        )
    assert len(pending.frames) == 2


@pytest.mark.parametrize("calls,seconds", [(4, 20), (1, 5)])
def test_pending_vote_respects_remaining_budget(pending, calls, seconds):
    pending.budget.calls = calls
    pending.budget.deadline = time.monotonic() + seconds
    blocked(pending, pending.run(PROPOSAL), 1)


def test_pending_vote_does_not_retry_a_failed_decision(pending):
    blocked(pending, pending.run(PROPOSAL, TimeoutError()), 2)
    assert not pending.budget.retried


def test_pending_vote_propagates_cancellation(pending):
    with pytest.raises(asyncio.CancelledError):
        pending.run(PROPOSAL, asyncio.CancelledError())
    assert pending.budget.ledger[-1]["status"] == "cancelled"


@pytest.mark.parametrize(
    "field", ["draft", "receipt", "lastPosition", "pendingAmount", "pairActive"]
)
def test_pending_confirmation_does_not_resume_a_different_operation(pending, field):
    pending.session[field] = True
    blocked(pending, pending.run(PROPOSAL), 1)


@pytest.mark.parametrize(
    "jobs, maps",
    [
        (["search", "advisor"], "unused"),
        (["search"], "requested"),
        (["search", "route"], "requested"),
    ],
)
def test_no_cross_role_grants_during_amenity_confirmation(pending, jobs, maps):
    from backend.agents.scheduler import _reconcile

    pending.plan.jobs = jobs
    pending.plan.maps = maps
    state = dict(
        inputs=pending.inputs, session=pending.session, plan=pending.plan, budget=pending.budget
    )
    proposal = model.Call("search_homes", model.Search(**PROPOSAL), "a")
    assert asyncio.run(_reconcile(state, proposal)) is state
    assert not pending.frames and not pending.budget.ledger


def test_non_amenity_feedback_keeps_its_existing_prompt(pending):
    from backend.agents.supervisor import projection

    pending.session.update(pendingKind="conditions")
    supervisor = projection(pending.inputs, pending.session)
    worker = projection(pending.inputs, pending.session, "search", pending.plan)
    assert "澄清中的个人取舍" in worker
    assert "待确认的检索条件" not in supervisor and "待确认的检索条件" not in worker


def test_selected_card_is_not_an_answer_to_a_housing_question(pending):
    from backend.agents.supervisor import projection

    pending.inputs["explicit_selection"] = True
    assert "待确认的检索条件" not in projection(pending.inputs, pending.session)
    assert "待确认的检索条件" not in projection(
        pending.inputs, pending.session, "search", pending.plan
    )
    result = pending.run(PROPOSAL)
    assert result["result"]["pending"] == "scope"
    assert len(pending.frames) == 1 and not pending.budget.tools
