"""Failed SSE frames have closed reason codes and never expose rejected model payloads."""

import json

import pytest

from backend import cloud
from backend.cloud import Usage
from backend.telemetry import RunTrace
from tests.model_fixtures import body, call, send
from tests.model_fixtures import pilot as pilot


@pytest.mark.parametrize(
    "tool,text",
    [
        ("plan", "杭州滨江区整租，月租不超过 3200 元，最好安静。"),
        ("plan", "杭州整租，按月租升序"),
    ],
)
@pytest.mark.parametrize("kind", ["v1", "delta"])
@pytest.mark.parametrize(
    "arguments,reason",
    [
        ('{"jobs":["search"],"jobs":["hidden"]}', "duplicate_argument"),
        ('{"jobs":["search"],"other":"hidden"}', "unexpected_argument"),
        ('{"jobs":["hidden"]}', "invalid_argument"),
    ],
)
def test_invalid_plan_surfaces_a_fixed_reason_without_side_effects(
    kind, arguments, reason, pilot, monkeypatch, tool, text
):
    before = pilot.get()
    seen = []

    async def invalid(url, payload, purpose, **kwargs):
        seen.append(purpose)
        assert [item["function"]["name"] for item in payload["tools"]] == [tool]
        result = call(tool)
        invalid_args = arguments
        result["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = invalid_args
        return result

    monkeypatch.setattr(cloud, "_request", invalid)
    request = body(before, text)
    if kind == "delta":
        request.update(streamFormat="delta")
    events = send(pilot, request)
    end = events[-1]
    assert end["type"] == "failed" and end["data"]["httpStatus"] == 403
    assert end["data"]["reason"] == reason
    assert "hidden" not in json.dumps(events) and not pilot.platform.posts
    assert len(seen) == 1 and pilot.get() == before
    assert not any(e["type"] in {"candidates", "approval_required", "completed"} for e in events)


@pytest.mark.parametrize("kind", ["v1", "delta"])
@pytest.mark.parametrize(
    "wrong_tool,reason", [("assess", "invalid_call_scope"), ("plan", "invalid_argument")]
)
def test_ordered_assessment_rejects_conflicting_jobs_before_execution(
    pilot, monkeypatch, kind, wrong_tool, reason
):
    from tests.test_blueprint_contract import baseline

    before = baseline(pilot)
    seen = []

    async def conflict(url, payload, purpose, **kwargs):
        seen.append([item["function"]["name"] for item in payload["tools"]])
        args = {"jobs": ["more", "find"]} if wrong_tool == "plan" else {"decision": "more_find"}
        return call(wrong_tool, args)

    monkeypatch.setattr(cloud, "_request", conflict)
    request = body(before, "按月租重新排，低价优先")
    if kind == "delta":
        request["streamFormat"] = kind
    end = send(pilot, request)[-1]
    assert seen == [["plan"]]
    assert end["type"] == "failed" and end["data"]["reason"] == reason
    assert end["data"]["httpStatus"] == 403
    assert pilot.get() == before and not pilot.platform.posts


def test_untrusted_provider_text_cannot_be_a_reason_code():
    trace = RunTrace("demo", Usage("demo"))
    trace.issue("customer_value")
    assert trace.failure_reason(403) == "request_rejected"
    trace.issue("invalid_argument")
    assert trace.failure_reason(401) == "login_expired"
    assert trace.failure_reason(409) == "request_conflict"
    assert trace.failure_reason(429) == "rate_limit"
    assert trace.failure_reason(403) == "invalid_argument"
