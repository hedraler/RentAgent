"""No business data or classifier in the preference replacement check."""

import asyncio
import json
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend import cloud
from backend.agents import dialogue, model, supervisor
from backend.agents.policy import Denied, Settings, TurnBudget, Unavailable
from tests.model_fixtures import call

OLD = {"lifestyle": "下班后在家画画", "priority": "采光比省钱重要"}
SOURCE = "只在周三去公司。请接着帮我比较这两间。"
VOTE = {"lifestyle": "只在周三去公司", "priority": ""}


@pytest.fixture(autouse=True)
def stream(monkeypatch):
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")


def turn(**change):
    config = Settings(flow="supervised", response="stream")
    budget = TurnBudget(config, time.monotonic() + 24, lambda _: None, calls=1)
    plan = model.Plan(
        **{
            "jobs": ["advisor"],
            "maps": "declined",
            "delivery": "develop",
            "areaLimits": [],
            "sessionUpdate": "both",
            "lifestyle": "只在周三去公司",
            "priority": "请接着帮我比较这两间",
            **change,
        }
    )
    return budget, plan


def resolve(budget, proposal, vote=VOTE, old=OLD, source=SOURCE):
    sent = []
    prior = proposal.model_dump()

    async def assess(ledger, text):
        assert budget is ledger and text == dialogue.tenant_span(source)
        sent.append(text)
        if isinstance(vote, BaseException):
            raise vote
        return model.decode(call("verify_notes", vote), ["verify_notes"])

    state = {"notes": dict(old), "natural": True}
    inputs = {"text": source}
    updated = asyncio.run(
        supervisor.review_notes(
            SimpleNamespace(assess_notes=assess), budget, inputs, state, proposal
        )
    )
    assert state["notes"] == old and proposal.model_dump() == prior
    assert all(
        getattr(proposal, field) == getattr(updated, field)
        for field in (
            "jobs",
            "delivery",
            "maps",
            "areaLimits",
            "requiredAmenities",
            "requiredFacing",
            "missing",
        )
    )
    return dialogue.personal(inputs, state, updated), updated.sessionUpdate, len(sent)


@pytest.mark.parametrize("source", [SOURCE, SOURCE + "！", "......" + SOURCE + "?"])
def test_decision_rejects_an_instruction_as_a_new_preference(source):
    assert resolve(*turn(), source=source) == ({**OLD, "lifestyle": VOTE["lifestyle"]}, "life", 1)


def test_unchanged_input_with_a_different_model_vote_is_not_reinterpreted():
    assert resolve(*turn(), vote=dict(lifestyle="", priority="")) == (OLD, "keep", 1)
    source = "平时不出远门，采光不再重要，预算更要紧。"
    vote = dict(lifestyle="平时不出远门", priority="预算更要紧")
    assert resolve(*turn(priority="预算更要紧", lifestyle="平时不出远门"), vote, source=source) == (
        vote,
        "both",
        1,
    )
    # Even a valid quote cannot expand the original planner's scope.
    assert resolve(*turn(sessionUpdate="priority", priority="预算更要紧"), vote, source=source) == (
        {**OLD, "priority": "预算更要紧"},
        "priority",
        1,
    )


@pytest.mark.parametrize("original", ["", "每周五天到办公室", "【隐私】"])
def test_missing_or_unsourced_span_can_be_reextracted_originally_authorized_field_only(original):
    assert resolve(*turn(sessionUpdate="life", lifestyle=original), old={}) == (
        {"lifestyle": VOTE["lifestyle"]},
        "life",
        1,
    )
    assert resolve(
        *turn(sessionUpdate="life", lifestyle=original),
        dict(lifestyle="不存在的细节", priority=""),
        old={},
    ) == ({}, "keep", 1)


@pytest.mark.parametrize("action", ["keep", "dropLife", "dropPriority", "dropBoth"])
def test_never_reinstate_deleted_or_extend_unselected_notes(action):
    notes = {
        "keep": OLD,
        "dropLife": {"priority": OLD["priority"]},
        "dropPriority": {"lifestyle": OLD["lifestyle"]},
        "dropBoth": {},
    }
    assert resolve(*turn(sessionUpdate=action)) == (notes[action], action, 0)


def test_first_valid_quote_and_identical_restatement_need_no_extra_call():
    for old in ({}, {"lifestyle": VOTE["lifestyle"]}):
        assert resolve(*turn(sessionUpdate="life"), old=old) == (
            {"lifestyle": VOTE["lifestyle"]},
            "life",
            0,
        )


@pytest.mark.parametrize("state", ["complex", "timeout", "calls", "tools", "expression"])
def test_never_consume_a_remaining_specialist_call_or_confirm_without_a_vote(state):
    budget, proposal = turn()
    if state == "complex":
        proposal.jobs = ["search", "route", "advisor"]
    if state == "timeout":
        budget.deadline = time.monotonic() + 3
    if state == "calls":
        budget.calls = 5
    if state == "tools":
        budget.tools = 1
    if state == "expression":
        budget.response_calls = 1
    assert resolve(budget, proposal) == (OLD, "keep", 0)


def test_no_retry_or_writes_after_a_closed_protocol_failure():
    with pytest.raises(Denied):
        resolve(*turn(), vote={"priority": "", "lifestyle": "", "jobs": ["search"]})
    with pytest.raises(Unavailable):
        resolve(*turn(), vote=Unavailable("http_429"))
    with pytest.raises(asyncio.CancelledError):
        resolve(*turn(), vote=asyncio.CancelledError())


def test_narrow_transport_only_budgeted_and_never_logged(monkeypatch):
    budget, proposal = turn()
    bodies = []

    async def request(url, payload, kind, **kw):
        assert url == cloud.CHAT and kind == "platform_chat" and model.valid_payload(payload)
        assert json.loads(payload["messages"][1]["content"]) == {"本轮原话": SOURCE}
        assert not any(x in str(payload) for x in OLD.values())
        bodies.append(payload)
        return call("verify_notes", VOTE)

    monkeypatch.setattr(cloud, "_request", request)

    async def go():
        client = model.Qwen()
        try:
            p = await supervisor.review_notes(
                client, budget, {"text": SOURCE}, {"notes": OLD, "natural": True}, proposal
            )
            assert p.sessionUpdate == "life" and not p.priority
        finally:
            await client.close()

    asyncio.run(go())
    assert len(bodies) == 1 and budget.calls == 2 and budget.tools == 0
    assert budget.ledger[-1]["selection"] == "verify_notes"
    assert VOTE["lifestyle"] not in str(budget.ledger) and "priority" not in str(budget.ledger)


@pytest.mark.parametrize(
    "change",
    [
        "model",
        "limit",
        "system",
        "extra",
        "nested",
        "menu",
        "credential",
        "history",
        "duplicates",
        "masked",
    ],
)
def test_private_vote_request_rejects_unbound_data_or_modified_protocol(change):
    p = deepcopy(model.notes_payload(SOURCE))
    assert model.valid_payload(p)
    for role in ("supervisor", "search", "route", "advisor", "booking"):
        assert "verify_notes" not in model.choices(role)
    if change == "model":
        p["model"] = "qwen-flash"
    elif change == "limit":
        p["max_tokens"] += 1
    elif change == "system":
        p["messages"][0]["content"] += "继续预约"
    elif change == "extra":
        p["stream"] = True
    elif change == "nested":
        p["messages"][1]["content"] = json.dumps({"本轮原话": SOURCE, "id": 1})
    elif change == "menu":
        p["tools"].append(model.function("plan"))
    elif change == "credential":
        # Generate a dummy header for the negative case, never embed a credential.
        dummy = "x" * 24
        p["messages"][1]["content"] = json.dumps(
            {"本轮原话": f"Bearer {dummy}"}, ensure_ascii=False, separators=(",", ":")
        )
    elif change == "history":
        p["messages"].append({"role": "user", "content": SOURCE})
    elif change == "duplicates":
        p["messages"][1]["content"] = '{"本轮原话":"x","本轮原话":"y"}'
    elif change == "masked":
        p["messages"][1]["content"] = '{"本轮原话":"手机号13800000000"}'
    assert not model.valid_payload(p)


def test_off_when_controlled(monkeypatch):
    p = model.notes_payload(SOURCE)
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "controlled")
    assert not model.valid_payload(p)
    with pytest.raises(Denied):
        model.notes_payload(SOURCE)
