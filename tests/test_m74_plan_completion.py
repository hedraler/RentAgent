"""One protocol correction at most. No guess, no authority from incomplete output."""

import asyncio
import copy
import time

import pytest

from backend import cloud
from backend.agents import model, supervisor
from backend.agents.policy import Denied, Settings, TurnBudget
from backend.telemetry import RunTrace, current_run
from tests.model_fixtures import call

FULL = {
    "jobs": ["search"],
    "maps": "declined",
    "delivery": "message",
    "sessionUpdate": "keep",
    "areaLimits": [],
}


def omit(*keys, **extra):
    return call("plan", {k: v for k, v in {**FULL, **extra}.items() if k not in keys})


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")
    monkeypatch.setattr(cloud, "_client", object)
    trace = RunTrace("offline", cloud.Usage("offline"))
    token = current_run.set(trace)
    budget = TurnBudget(
        Settings(flow="supervised", response="stream"), time.monotonic() + 22, lambda _: None
    )
    frames = []

    def invoke(*answers, retry=True):
        upstream = iter(answers)

        async def decide(url, payload, kind, **kwargs):
            assert (url, kind) == (cloud.CHAT, "platform_chat")
            assert model.valid_payload(payload)
            frames.append(copy.deepcopy(payload))
            response = next(upstream, None)
            assert response is not None
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(cloud, "_request", decide)
        return asyncio.run(
            model.Qwen().choose(
                budget,
                "supervisor",
                supervisor.CONTINUITY,
                {"本轮": "请再看看。"},
                ["plan"],
                retry=retry,
            )
        )

    try:
        yield invoke, frames, budget, trace
    finally:
        current_run.reset(token)
        assert budget.tools == budget.response_calls == 0
        assert len(frames) <= 2


@pytest.mark.parametrize("field", ["areaLimits", "delivery", "sessionUpdate"])
@pytest.mark.parametrize("jobs", [["search"], ["advisor"]])
def test_only_a_fresh_complete_decision_can_authorize_the_planning_step(plan, field, jobs):
    invoke, frames, budget, trace = plan
    choice = invoke(omit(field, jobs=jobs), omit(jobs=jobs))
    assert choice.name == "plan" and choice.args.model_dump(exclude_unset=True) == {
        **FULL,
        "jobs": jobs,
    }
    assert budget.retried and budget.calls == len(frames) == 2
    assert [r["status"] for r in budget.ledger] == ["blocked", "ok"]
    assert trace.stages["planRechecked"] == 1
    assert frames[0]["messages"][1:] == frames[1]["messages"][1:]
    assert frames[0]["tools"] == frames[1]["tools"] and len(frames[1]["messages"]) == 2
    assert frames[0]["messages"][0] != frames[1]["messages"][0]


@pytest.mark.parametrize("field", ["areaLimits", "delivery", "sessionUpdate"])
@pytest.mark.parametrize("gap", ["reference", "amount", "scope"])
def test_no_tool_clarification_can_resubmit_one_missing_protocol_field(plan, field, gap):
    invoke, frames, budget, trace = plan
    clarify = dict(jobs=["clarify"], maps="unused", missing=gap)
    choice = invoke(omit(field, **clarify), omit(**clarify))
    assert choice.args.model_dump(exclude_unset=True) == {**FULL, **clarify}
    assert budget.retried and budget.calls == len(frames) == 2
    assert trace.stages["planRechecked"] == 1


@pytest.mark.parametrize(
    "substitute",
    [
        {"jobs": ["search"]},
        {"maps": "requested"},
        {"sessionUpdate": "life"},
        {"areaLimits": [30]},
        {"requiredAmenities": ["采光"]},
        {"missing": "amount"},
        {"priority": "希望安静"},
    ],
)
def test_read_only_clarification_cannot_become_an_action(plan, substitute):
    invoke, frames, budget, _ = plan
    clarify = dict(jobs=["clarify"], maps="unused", missing="reference")
    field = "sessionUpdate" if "sessionUpdate" in substitute else "areaLimits"
    with pytest.raises(Denied):
        invoke(omit(field, **clarify), omit(**{**clarify, **substitute}))
    assert not budget.tools
    assert len(frames) == 2
    assert frames[0]["messages"][1:] == frames[1]["messages"][1:]
    assert frames[0]["tools"] == frames[1]["tools"] and len(frames[1]["messages"]) == 2
    assert frames[0]["messages"][0] != frames[1]["messages"][0]


@pytest.mark.parametrize(
    "bad",
    [
        omit("jobs"),
        omit("maps"),
        omit("delivery", "sessionUpdate"),
        omit(delivery=None),
        omit(sessionUpdate=None),
        omit(areaLimits=None),
        omit("areaLimits", jobs=["route"], maps="requested"),
        omit("areaLimits", jobs=["booking"]),
        omit("areaLimits", jobs=["confirm"]),
        omit("areaLimits", jobs=["memory"]),
        omit("areaLimits", jobs=["advisor", "search"]),
        omit("areaLimits", jobs=["search"], maps="requested"),
        omit("areaLimits", unknown=True),
        omit("areaLimits", requiredAmenities=["bad"]),
        call("read_my_status"),
    ],
)
def test_no_second_vote_on_invalid_or_sensitive_proposals(plan, bad):
    invoke, frames, budget, _ = plan
    with pytest.raises(Denied):
        invoke(bad)
    assert not budget.retried and len(frames) == 1


@pytest.mark.parametrize(
    "second",
    [
        omit("areaLimits"),
        omit("delivery"),
        omit(jobs=["advisor"]),
        omit(maps="unused"),
        omit(maps="requested", jobs=["route"]),
        omit(requiredAmenities=["采光"]),
        omit(priority="private"),
        omit(sessionUpdate="dropBoth"),
        omit(delivery="overview"),
        call("read_my_status"),
    ],
)
def test_never_combine_conflicting_partial_declarations(plan, second):
    invoke, frames, budget, trace = plan
    with pytest.raises(Denied):
        invoke(omit("areaLimits"), second)
    assert budget.retried and budget.calls == len(frames) == 2
    assert "planRechecked" not in trace.stages


@pytest.mark.parametrize(
    "condition", ["disabled", "exhausted", "late", "already", "read", "writing"]
)
def test_no_plan_recheck_after_use_or_outside_the_initial_budget(plan, condition):
    invoke, frames, budget, _ = plan
    if condition == "exhausted":
        budget.calls = 4
    if condition == "late":
        budget.deadline = time.monotonic() + 3
    if condition == "already":
        budget.retried = True
    if condition == "read":
        budget.tools = 1
    if condition == "writing":
        budget.response_calls = 1
    try:
        with pytest.raises(Denied):
            invoke(omit("delivery"), retry=condition != "disabled")
        assert len(frames) == 1
    finally:
        budget.tools = budget.response_calls = 0
