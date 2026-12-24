"""External quota and offline safety regressions. No real network or credentials."""

import asyncio
import multiprocessing
import os
import socket
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import cloud


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    connect = socket.socket.connect

    def deny(sock, address):
        # asyncio creates a loopback socket pair on Windows.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return connect(sock, address)
        raise AssertionError("socket connection in budget drill")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic-provider")
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("RENT_VECTORS", "cloud")
    monkeypatch.setenv("RENT_RERANK", "1")


def isolated_worker(env, ready, result):
    os.environ.update(
        RENT_ENV=env,
        RENT_VECTORS="offline",
        RENT_SOURCE="enjoyrent",
        DASHSCOPE_API_KEY="synthetic",
        RENT_MODEL_SECRET="",
    )
    ready.wait(timeout=30)
    with cloud.collect_usage() as usage:
        try:
            asyncio.run(cloud.embed(["整租"], kind="query"))
        except cloud.CloudError as exc:
            result.put((env, str(exc), len(usage.records)))


def test_cross_process_offline_isolation():
    ctx = multiprocessing.get_context("spawn")
    ready, result = ctx.Barrier(2), ctx.Queue()
    workers = [
        ctx.Process(target=isolated_worker, args=(env, ready, result)) for env in ("test", "dev")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(45)
        assert worker.exitcode == 0
    assert sorted(result.get(timeout=3) for _ in workers) == [
        ("dev", "cloud_disabled", 0),
        ("test", "cloud_disabled", 0),
    ]


@pytest.mark.parametrize("env", ["dev", "test"])
def test_offline_zero_sends_both_environments(monkeypatch, env):
    monkeypatch.setenv("RENT_ENV", env)
    monkeypatch.setenv("RENT_VECTORS", "offline")
    with cloud.collect_usage() as usage:
        with pytest.raises(cloud.CloudError, match="cloud_disabled"):
            asyncio.run(cloud.embed(["整租"], kind="query"))
        assert not usage.records


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_provider_rejection_never_persists_or_retries(status, tmp_path, monkeypatch):
    calls = []

    def respond(request):
        calls.append(request.url.host)
        return httpx.Response(status, json={"message": "hidden"})

    monkeypatch.setattr(
        cloud, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond))
    )
    monkeypatch.setenv("RENT_RUNTIME", str(tmp_path))
    for env in ["dev", "test"]:
        monkeypatch.setenv("RENT_ENV", env)
        with (
            cloud.collect_usage() as usage,
            pytest.raises(cloud.CloudError, match=f"^http_{status}$"),
        ):
            asyncio.run(cloud.embed(["整租"], kind="query"))
        assert len(usage.records) == 1 and "hidden" not in str(usage.records)
    assert calls == ["dashscope.aliyuncs.com"] * 2 and not list(tmp_path.iterdir())


def test_no_replay_after_timeout_or_cancel(monkeypatch):
    async def run(error, status):
        async def fail(*args, **kw):
            raise error("synthetic")

        monkeypatch.setattr(httpx.AsyncClient, "post", fail)
        with (
            cloud.collect_usage() as usage,
            pytest.raises((cloud.CloudError, asyncio.CancelledError)),
        ):
            await cloud.embed(["整租"], kind="query")
        assert [row["status"] for row in usage.records] == [status]

    asyncio.run(run(httpx.ReadTimeout, "request_timeout"))
    asyncio.run(run(asyncio.CancelledError, "cancelled"))


def test_missing_usage_does_not_fabricate_tokens(monkeypatch):
    async def response(*args, **kw):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5] * 1024}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", response)
    with cloud.collect_usage() as usage:
        assert asyncio.run(cloud.embed(["地铁"], kind="query"))[0][0] == 0.5
    assert usage.records[0]["status"] == "usage_missing"
    assert usage.summary() == {"calls": 1, "inputTokens": 0, "outputTokens": 0}


def test_old_settings_cannot_enable_offline_requests(monkeypatch, tmp_path):
    monkeypatch.setenv("RENT_VECTORS", "offline")
    monkeypatch.setenv("RENT_BUDGET_CNY", "99")
    monkeypatch.setenv("RENT_LEDGER", str(tmp_path / "old.db"))
    with pytest.raises(cloud.CloudError, match="cloud_disabled"):
        asyncio.run(cloud.embed(["整租"], kind="query"))
    assert not list(tmp_path.iterdir())


def test_missing_key_or_wrong_scope_no_send(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    with cloud.collect_usage() as usage:
        with pytest.raises(cloud.CloudError, match="key_missing"):
            asyncio.run(cloud.embed(["整租"], kind="query"))
        with pytest.raises(cloud.CloudError, match="unsupported_api"):
            asyncio.run(cloud.chat([]))
        assert not usage.records


def test_payload_ceiling_all_rows_and_repeated_query():
    cloud._validate(cloud.RERANK, cloud.rerank_payload("地铁", ["a"] * 30), "rerank")
    with pytest.raises(cloud.CloudError, match="payload_limit"):
        cloud._validate(cloud.RERANK, cloud.rerank_payload("地铁", ["a"] * 31), "rerank")
    with pytest.raises(cloud.CloudError, match="payload_limit"):
        cloud._validate(cloud.EMBED, cloud.embedding_payload(["a"] * 11), "embed_query")
    with pytest.raises(cloud.CloudError, match="payload_limit"):
        asyncio.run(cloud.embed(["房" * 801], kind="query"))


def test_background_embedding_requires_explicit_worker_scope(monkeypatch):
    with pytest.raises(cloud.CloudError, match="document_grant_required"):
        asyncio.run(cloud.embed(["公开房源"]))
    monkeypatch.setenv("RENT_INDEX_DOCUMENTS", "1")
    assert cloud.documents_enabled()
    monkeypatch.setenv("RENT_ENV", "bench")
    assert not cloud.documents_enabled()


def test_http_and_sse_failure_does_not_disable_session_or_health(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_SOURCE", "demo")
    monkeypatch.setenv("RENT_VECTORS", "offline")
    from backend.app import PREFIX, create_app

    class Unavailable:
        async def astream(self, *args, **kwargs):
            raise cloud.CloudError("http_429")
            yield {}

    with TestClient(create_app(tmp_path / "sse.sqlite3", workflow=Unavailable())) as client:
        session = client.post(PREFIX + "/sessions", json={"profile": "甲"}).json()
        path = PREFIX + "/sessions/" + session["sessionId"]
        version = client.get(path).json()["version"]
        response = client.post(
            path + "/runs",
            json={"version": version, "text": "杭州找房", "clientMessageId": str(uuid4())},
        )
        assert response.status_code == 200 and "failed" in response.text
        assert "http_429" not in response.text
        assert client.get(path).json()["version"] == version
        assert client.get(PREFIX + "/health").status_code == 200
