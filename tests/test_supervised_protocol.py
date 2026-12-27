"""Enforce strict model output and a single, narrowly scoped transient read retry."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi import HTTPException

from backend.agents.model import decode
from backend.agents.policy import Denied
from backend.agents.supervisor import projection
from backend.cloud import Usage
from backend.enjoy import BASE, EnjoyRent
from backend.telemetry import RunTrace, current_run


def test_search_context_excludes_user_descriptions_and_secrets():
    data = dict(
        text="杭州找房",
        filters={"budget": 4231},
        displayed=[{"name": "不应转发", "unitId": "secret"}],
    )
    view = projection(data, {}, role="search")
    assert view["当前条件"] == {"budget": 4231}
    assert "不应转发" not in str(view) and "secret" not in str(view)


@pytest.mark.parametrize(
    "arguments,kind",
    [
        ('{"ranking":"match","quiet":false,"district":"sensitive"}', "unexpected_argument"),
        ('{"order":"sensitive"}', "invalid_argument"),
        ('{"ranking":"match","ranking":"sensitive"}', "duplicate_argument"),
    ],
)
def test_no_repair_or_echo_of_invalid_tool_arguments(arguments, kind):
    state = RunTrace("test", Usage("test"))
    ctx = current_run.set(state)
    try:
        call = dict(
            type="function", id="test", function=dict(name="search_homes", arguments=arguments)
        )
        with pytest.raises(Denied):
            decode(dict(choices=[dict(message=dict(tool_calls=[call]))]), ["search_homes", "ask"])
        assert kind in state.degraded
        assert "sensitive" not in json.dumps(state.public("failed"))
    finally:
        current_run.reset(ctx)


@pytest.mark.parametrize(
    "status,route,expected",
    [
        (503, "/units/check", 2),
        (502, "/units/check", 2),
        (504, "/units/check", 2),
        (403, "/units/check", 1),
        (401, "/units/check", 1),
        (409, "/units/check", 1),
        (429, "/units/check", 1),
        (503, "/bookings", 1),
        (503, "/preview", 1),
        (503, "/bookings/id", 1),
        (503, "/units/check/other", 1),
    ],
)
def test_only_verified_batch_retries_once(status, route, expected):
    async def run():
        requests = []

        def reply(req):
            requests.append((req.url.path, req.content, req.headers["X-Er-Agent-Callback"]))
            return httpx.Response(status, json={"message": "controlled"})

        async with httpx.AsyncClient(
            base_url="http://test", transport=httpx.MockTransport(reply)
        ) as client:
            adapter = EnjoyRent(client, "temporary", delegated=True)
            adapter.check_retry_until = time.monotonic() + 10
            with pytest.raises(HTTPException):
                await adapter.request(BASE + route, [11, 13])
            assert len(requests) == expected
            assert len(set(requests)) == 1
            if expected == 2:
                with pytest.raises(HTTPException):
                    await adapter.request(BASE + route, [11])
                assert len(requests) == 3

    asyncio.run(run())


def test_recovered_read_uses_second_response_and_records_both_calls():
    async def run():
        responses = iter(
            [
                httpx.Response(503),
                httpx.Response(
                    200, json={"code": 0, "data": [{"unitId": 11, "availability": "OFFLINE"}]}
                ),
            ]
        )
        ctx = RunTrace("test", Usage("test"))
        token = current_run.set(ctx)
        try:
            async with httpx.AsyncClient(
                base_url="http://test", transport=httpx.MockTransport(lambda r: next(responses))
            ) as client:
                adapter = EnjoyRent(client, "temporary", delegated=True)
                adapter.check_retry_until = time.monotonic() + 6
                rows = await adapter.check(["11"])
                assert rows["11"]["availability"] == "OFFLINE"
                assert [a["status"] for a in ctx.callbacks] == [503, 200]
        finally:
            current_run.reset(token)

    asyncio.run(run())
