"""Exercise provider, tool and cache boundaries with isolated transports."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from backend import cloud
from backend.cache import TransientCache
from backend.catalog import client_session, read_tool
from backend.telemetry import TOOL_NAMES, RunTrace, current_run
from backend.tools import StdioPool, execute


def test_compose_secret_is_opt_in_and_does_not_load_extra_fields(monkeypatch, tmp_path):
    path = tmp_path / "secret.test"
    monkeypatch.setenv("RENT_MODEL_SECRET", str(path))
    with pytest.raises(cloud.CloudError, match="unexpected_model_secret"):
        cloud.load_model_secret()
    monkeypatch.setenv("RENT_PARSER", "qwen")
    monkeypatch.setenv("RENT_VECTORS", "cloud")
    with pytest.raises(cloud.CloudError, match="invalid_model_secret"):
        cloud.load_model_secret()
    path.write_text("DASHSCOPE_API_KEY=dummy\nRENT_SOURCE=another\n", encoding="utf8")
    with pytest.raises(cloud.CloudError, match="invalid_model_secret"):
        cloud.load_model_secret()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    path.write_text("DASHSCOPE_API_KEY=dummy\n", encoding="utf8")
    cloud.load_model_secret()
    assert cloud.os.environ["DASHSCOPE_API_KEY"] == "dummy"
    assert cloud.os.environ["RENT_SOURCE"] == "demo"


def test_missing_key_and_unknown_model_never_send(monkeypatch):
    monkeypatch.setenv("RENT_PARSER", "qwen")
    with cloud.collect_usage() as usage:
        with pytest.raises(cloud.CloudError, match="key_missing"):
            asyncio.run(cloud.chat([]))
        monkeypatch.setenv("QWEN_MODEL", "other")
        with pytest.raises(cloud.CloudError, match="unsupported_model"):
            asyncio.run(cloud.chat([]))
        assert usage.summary() == {"calls": 0, "inputTokens": 0, "outputTokens": 0}


def stub_provider(monkeypatch, *responses):
    monkeypatch.setenv("RENT_PARSER", "qwen")
    replies = iter(responses)
    real = httpx.AsyncClient

    def reply(request):
        assert request.url.host == "dashscope.aliyuncs.com"
        assert request.headers.get("Authorization") == "Bearer synthetic-canary"
        return next(replies)

    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic-canary")
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(reply), **kw)
    )


def test_nested_usage_is_metadata_only(monkeypatch):
    good = {
        "usage": {"prompt_tokens": 31, "completion_tokens": 6},
        "choices": [{"message": {"content": "{}"}}],
    }
    stub_provider(monkeypatch, httpx.Response(200, json=good))
    with cloud.collect_usage("test") as parent, cloud.collect_usage("child") as usage:
        reply = asyncio.run(cloud.chat([{"role": "user", "content": "synthetic-text"}]))
    assert reply["content"] == "{}"
    assert usage.summary() == parent.summary() == {"calls": 1, "inputTokens": 31, "outputTokens": 6}
    assert set(usage.records[0]) == {
        "kind",
        "model",
        "input_tokens",
        "output_tokens",
        "ms",
        "status",
    }
    assert "synthetic" not in str(usage.records)


@pytest.mark.parametrize(
    "status,body",
    [
        (200, {"usage": {"prompt_tokens": 1}, "choices": []}),
        (401, {"message": "synthetic-canary"}),
        (429, {"message": "synthetic-canary"}),
        (503, {"message": "synthetic-canary"}),
        (200, ["do not expose synthetic-canary"]),
    ],
)
def test_provider_error_is_redacted_and_not_retried(monkeypatch, status, body):
    stub_provider(monkeypatch, httpx.Response(status, json=body))
    with cloud.collect_usage() as usage, pytest.raises(cloud.CloudError) as err:
        asyncio.run(cloud.chat([]))
    assert "synthetic" not in str(err.value) + str(usage.records)
    # The provider can report tokens even when its chat answer is invalid.
    tokens = 1 if isinstance(body, dict) and "usage" in body else 0
    assert usage.summary() == {"calls": 1, "inputTokens": tokens, "outputTokens": 0}


@pytest.mark.parametrize(
    "name,params",
    [
        ("book_now", {"ids": ["U102"]}),
        ("estimate_routes", {"ids": ["U102"]}),
        ("check_units", {"ids": ["U107"]}),
        ("check_units", {"ids": ["U102"], "owner": "other"}),
    ],
)
def test_model_cannot_change_approved_tool_or_arguments(monkeypatch, name, params):
    monkeypatch.setenv("RENT_PARSER", "qwen")
    fn = {"function": {"name": name, "arguments": json.dumps(params)}}
    monkeypatch.setattr(cloud, "chat", AsyncMock(return_value={"tool_calls": [fn]}))
    dispatcher = AsyncMock(return_value={"U102": {"unitId": "U102", "availability": "MISSING"}})
    trace = RunTrace("test", cloud.Usage("test"))
    token = current_run.set(trace)
    try:
        asyncio.run(execute("check_units", {"ids": ["U102"]}, dispatch=dispatcher, use_model=True))
    finally:
        current_run.reset(token)
    dispatcher.assert_awaited_once_with("check_units", ids=["U102"])
    assert trace.degraded == ["tool_policy_fallback"]
    assert trace.tools[0]["source"] == "policy"


def test_bounded_steps_and_result_scope():
    dispatcher = AsyncMock(return_value={"U101": {}})
    trace = RunTrace("test", cloud.Usage("test"))
    token = current_run.set(trace)
    try:
        for _ in range(6):
            with pytest.raises(ConnectionError, match="invalid tool result"):
                asyncio.run(execute("check_units", {"ids": ["U102"]}, dispatch=dispatcher))
        with pytest.raises(ConnectionError, match="tool limit"):
            asyncio.run(execute("check_units", {"ids": ["U102"]}, dispatch=dispatcher))
        assert dispatcher.await_count == 6
    finally:
        current_run.reset(token)


def test_cache_lost_and_recovered():
    async def check():
        cache = TransientCache(None)
        cache.redis = AsyncMock()
        cache.redis.ping.side_effect = TimeoutError()
        await cache.start()
        assert not cache.available and await cache.allow("demo", 1)
        assert not await cache.allow("demo", 1)
        key = cache.key("routes", "U102", "new-destination")
        assert "new-destination" not in key
        assert await cache.get(key) is None
        cache.redis.get.assert_not_awaited()
        cache._retry_at = 0
        cache.redis.get.return_value = '{"minutes": 35}'
        assert await cache.get(key) == {"minutes": 35} and cache.available
        await cache.close()

    asyncio.run(check())


def test_real_stdio_session_restart_and_readonly_registry(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "never-forward")

    async def check():
        pool = StdioPool()
        token = client_session.set(pool)
        try:
            await pool.start()
            assert pool.names == TOOL_NAMES and pool.starts == 1
            with pytest.raises(ValueError, match="unknown tool"):
                await pool.invoke("create_booking", {})
            assert (await read_tool("check_units", ids=["U102"]))["U102"][
                "monthlyRentFen"
            ] == 310000
            first = pool.session
            pool.ready.clear()
            pool.restart.set()
            await asyncio.wait_for(pool.ready.wait(), 20)
            assert pool.starts == 2 and pool.session is not first
            assert await read_tool("estimate_routes", ids=["U102"], station="江陵路") == {
                "U102": 30
            }
        finally:
            await pool.close()
            client_session.reset(token)
        assert not pool.ready.is_set()

    asyncio.run(check())


@pytest.mark.parametrize(
    "error, expected, calls",
    [(httpx.ConnectTimeout, "connect_timeout", 1), (httpx.ReadTimeout, "request_timeout", 1)],
)
def test_precise_timeout_telemetry(monkeypatch, error, expected, calls):
    original = httpx.AsyncClient

    def fail(request):
        raise error("synthetic-sensitive-provider-text", request=request)

    monkeypatch.setenv("RENT_PARSER", "qwen")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dummy")
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(fail))
    )
    with cloud.collect_usage("timeouts") as usage, pytest.raises(cloud.CloudError):
        asyncio.run(cloud.chat([]))
    assert [r["status"] for r in usage.records] == [expected] * calls
    trace = RunTrace("timeouts", usage)
    for _ in range(2):
        assert trace.public()["degraded"] == ["provider_timeout"]
    assert "synthetic-sensitive-provider-text" not in str(trace.public())
    assert "synthetic-sensitive-provider-text" not in str(usage.records)
