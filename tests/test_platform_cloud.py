"""Exercise the integrated cloud path against an in-memory provider only."""

import asyncio
import json

import httpx
import pytest

from backend import cloud
from backend.telemetry import RunTrace, TraceSink


@pytest.fixture
def platform(monkeypatch, tmp_path):
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("RENT_VECTORS", "cloud")
    monkeypatch.setenv("RENT_RERANK", "1")
    path = tmp_path / "model.env"
    path.write_text("DASHSCOPE_API_KEY=synthetic-canary", encoding="ascii")
    monkeypatch.setenv("RENT_MODEL_SECRET", str(path))
    sent = []

    def respond(request):
        sent.append(request.url.path)
        assert request.url.host == "dashscope.aliyuncs.com"
        assert request.headers["authorization"] == "Bearer synthetic-canary"
        assert "cookie" not in request.headers
        body = json.loads(request.content)
        if body["model"] == "text-embedding-v4":
            assert body == cloud.embedding_payload(["整租 阳台"])
            return httpx.Response(
                200,
                json={
                    "data": [{"index": 0, "embedding": [0.25] * 1024}],
                    "usage": {"total_tokens": 7},
                },
            )
        assert body == cloud.rerank_payload("整租 阳台", ["公开甲", "公开乙"])
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 1, "relevance_score": 0.91},
                        {"index": 0, "relevance_score": 0.10},
                    ]
                },
                "usage": {"total_tokens": 24},
            },
        )

    monkeypatch.setattr(
        cloud, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond))
    )
    return sent


def test_platform_uses_scoped_provider_client_and_no_private_content(platform, tmp_path):
    async def run():
        provider = cloud.SearchClient()
        try:
            with cloud.collect_usage() as usage:
                vectors = await provider.embed(["整租 阳台"], kind="query")
                ranked = await provider.rerank("整租 阳台", ["公开甲", "公开乙"])
                assert len(vectors[0]) == 1024 and ranked[0][0] == 1
                assert usage.summary() == {"calls": 2, "inputTokens": 31, "outputTokens": 0}
                trace = RunTrace(usage.run_id, usage)
                trace.index({"timingsMs": {"pgvector": 12.3}})
                out = tmp_path / "trace.jsonl"
                TraceSink(out).record(trace.public(), usage)
                raw = out.read_text("utf8")
                assert all(
                    word not in raw for word in ["公开甲", "整租", "synthetic-canary", "Cny"]
                )
                record = json.loads(raw)
                assert record["retrieval"]["timingsMs"] == {"pgvector": 12.3}
                assert [row["status"] for row in record["models"]] == ["ok", "ok"]
        finally:
            await provider.close()
        assert provider._http.is_closed

    asyncio.run(run())
    assert len(platform) == 2
    assert not list(tmp_path.glob("*.sqlite3"))


def test_no_background_documents_chat_or_implicit_calls(platform, monkeypatch):
    with cloud.collect_usage() as usage:
        with pytest.raises(cloud.CloudError, match="document_grant_required"):
            asyncio.run(cloud.embed(["irrelevant"], kind="document"))
        with pytest.raises(cloud.CloudError, match="unsupported_api"):
            asyncio.run(cloud.chat([]))
        monkeypatch.setenv("RENT_RERANK", "0")
        with pytest.raises(cloud.CloudError, match="rerank_disabled"):
            asyncio.run(cloud.rerank("a", ["b"]))
        monkeypatch.setenv("RENT_VECTORS", "offline")
        with pytest.raises(cloud.CloudError, match="cloud_disabled"):
            asyncio.run(cloud.embed(["a"], kind="query"))
        assert not usage.records and not platform


def test_provider_limit_only_affects_one_attempt(platform, monkeypatch):
    count = 0

    def limited(request):
        nonlocal count
        count += 1
        if count == 1:
            return httpx.Response(429, json={"message": "sensitive"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 1024}]})

    monkeypatch.setattr(
        cloud, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(limited))
    )

    async def run():
        provider = cloud.SearchClient()
        try:
            with cloud.collect_usage() as usage:
                with pytest.raises(cloud.CloudError, match="^http_429$"):
                    await provider.embed(["整租"], kind="query")
                assert count == 1
                assert len((await provider.embed(["整租"], kind="query"))[0]) == 1024
                assert [r["status"] for r in usage.records] == ["http_429", "usage_missing"]
        finally:
            await provider.close()

    asyncio.run(run())


def test_demo_uses_local_reranking_with_cloud_offline(tmp_path, monkeypatch):
    from backend.app import create_app

    monkeypatch.setenv("RENT_SOURCE", "demo")
    monkeypatch.setenv("RENT_VECTORS", "offline")
    monkeypatch.delenv("RENT_RERANK", raising=False)
    index = create_app(path=tmp_path / "demo.db").state.index
    assert index.cloud is None
    assert index.rerank is True
    monkeypatch.setenv("RENT_RERANK", "0")
    assert create_app(path=tmp_path / "no-rank.db").state.index.rerank is False


def test_platform_closes_model_http_pool_on_failed_startup(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi.testclient import TestClient

    from backend import app

    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("RENT_PLATFORM_VECTORS", "pgvector")
    monkeypatch.setenv("RENT_VECTORS", "cloud")
    monkeypatch.setattr(app, "platform_url", lambda: "http://127.0.0.1:24100")
    mock = AsyncMock()
    monkeypatch.setattr(cloud, "SearchClient", lambda: mock)
    application = app.create_app(path=tmp_path / "no-start.db")

    def fail():
        raise RuntimeError("startup interrupted")

    monkeypatch.setattr(application.state.store, "initialize", fail)
    with pytest.raises(RuntimeError, match="startup interrupted"):
        with TestClient(application):
            pytest.fail("not expected to start")
    mock.close.assert_awaited_once()


def test_replay_requires_fresh_matching_fixture_and_never_writes_input(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("RENT_REPLAY_CAPTURE", str(tmp_path))
    payload = cloud.embedding_payload(["synthetic-public-label"])
    digest = cloud.fingerprint(["embed_query", payload])
    output = [[0.5, 0.25]]
    record = tmp_path / (digest + ".json")
    permit = tmp_path / "capture.allow"
    cloud._save_sample("embed_query", payload, output)
    assert not list(tmp_path.iterdir())
    permit.write_text("different", encoding="ascii")
    cloud._save_sample("embed_query", payload, output)
    assert not record.exists()
    permit.write_text(digest, encoding="ascii")
    old = time.time() - 901
    os.utime(permit, (old, old))
    cloud._save_sample("embed_query", payload, output)
    assert not record.exists()
    os.utime(permit)
    monkeypatch.setenv("RENT_ENV", "prod")
    cloud._save_sample("embed_query", payload, output)
    assert not record.exists()
    monkeypatch.setenv("RENT_ENV", "test")
    cloud._save_sample("embed_query", payload, output)
    assert json.loads(record.read_text("utf8")) == {"kind": "embed_query", "values": output}
    cloud._save_sample("embed_query", payload, [[0.0]])
    assert json.loads(record.read_text("utf8"))["values"] == output
