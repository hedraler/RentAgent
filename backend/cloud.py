"""Fixed DashScope endpoints. Record call counts, token usage and latency without request content."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://dashscope.aliyuncs.com"
CHAT = BASE + "/compatible-mode/v1/chat/completions"
EMBED = BASE + "/compatible-mode/v1/embeddings"
RERANK = BASE + "/api/v1/services/rerank/text-rerank/text-rerank"


class CloudError(RuntimeError):
    """Only fixed reason codes may leave the client."""


def load_model_secret():
    """Optional read-only Compose secret. Never load unrelated project settings."""
    path = os.getenv("RENT_MODEL_SECRET")
    if not path:
        return
    from dotenv import dotenv_values

    if os.getenv("RENT_VECTORS") != "cloud":
        raise CloudError("unexpected_model_secret")
    try:
        values = dotenv_values(path, interpolate=False)
    except (OSError, ValueError):
        raise CloudError("invalid_model_secret") from None
    if set(values) != {"DASHSCOPE_API_KEY"} or not values.get("DASHSCOPE_API_KEY"):
        raise CloudError("invalid_model_secret")
    os.environ["DASHSCOPE_API_KEY"] = values["DASHSCOPE_API_KEY"]


@dataclass
class Usage:
    run_id: str
    records: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "calls": len(self.records),
            "inputTokens": sum(row["input_tokens"] for row in self.records),
            "outputTokens": sum(row["output_tokens"] for row in self.records),
        }


_scopes: ContextVar[tuple[Usage, ...]] = ContextVar("usage", default=())


@contextmanager
def collect_usage(run_id: str | None = None):
    parents = _scopes.get()
    current = Usage(run_id or (parents[-1].run_id if parents else uuid4().hex))
    token = _scopes.set((*parents, current))
    try:
        yield current
    finally:
        _scopes.reset(token)


def fingerprint(payload):
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _validate(url, payload, kind):
    """Keep chat, online searches and the separate document writer in their own scopes."""
    model = payload["model"]
    source = os.getenv("RENT_SOURCE", "demo")
    if source not in {"demo", "enjoyrent"}:
        raise CloudError("source_unavailable")
    if url == CHAT and kind in {"platform_chat", "platform_response", "platform_verify"}:
        if (
            source != "enjoyrent"
            or os.getenv("RENT_AGENT_FLOW") != "supervised"
            or os.getenv("RENT_PARSER", "local") != "local"
            or model not in {"qwen-plus", "qwen-flash"}
            or model != os.getenv("RENT_CHAT_MODEL", "qwen-plus")
        ):
            raise CloudError("platform_chat_disabled")
        if kind != "platform_chat":
            from .proof_mode import references_active

            if references_active():
                from .agents.reference_frames import valid_payload as valid_language
            else:
                from .agents.language import valid_payload as valid_language

            if (
                model != "qwen-plus"
                or os.getenv("RENT_AGENT_RESPONSE") != "stream"
                or not valid_language(payload, kind)
            ):
                raise CloudError("invalid_response_payload")
            return
        from .agents.model import valid_payload

        if not valid_payload(payload):
            raise CloudError("invalid_chat_payload")
        return
    if url == CHAT and model == "qwen-plus" and source == "demo":
        if os.getenv("RENT_PARSER") != "qwen":
            raise CloudError("parser_disabled")
        return
    if url == EMBED and model == "text-embedding-v4" and kind in {"embed_query", "embed_document"}:
        texts = payload["input"]
        if not 1 <= len(texts) <= 10 or payload.get("dimensions") != 1024:
            raise CloudError("payload_limit")
        if source == "enjoyrent" and kind == "embed_document" and not documents_enabled():
            raise CloudError("document_grant_required")
    elif url == RERANK and model == "qwen3-rerank" and kind == "rerank":
        if os.getenv("RENT_RERANK", "0") != "1":
            raise CloudError("rerank_disabled")
        docs = payload["input"]["documents"]
        if not 1 <= len(docs) <= 30:
            raise CloudError("payload_limit")
        texts = [payload["input"]["query"], *docs]
    else:
        raise CloudError("unsupported_api")
    if os.getenv("RENT_VECTORS") != "cloud":
        raise CloudError("cloud_disabled")
    if not all(isinstance(t, str) and 0 < len(t.encode("utf8")) <= 2400 for t in texts):
        raise CloudError("payload_limit")


def documents_enabled() -> bool:
    """Only an explicitly configured index worker may send public documents for embedding."""
    return (
        os.getenv("RENT_SOURCE") == "enjoyrent"
        and os.getenv("RENT_ENV") in {"dev", "test"}
        and os.getenv("RENT_VECTORS") == "cloud"
        and os.getenv("RENT_INDEX_DOCUMENTS") == "1"
    )


def _secret(*, platform_chat=False):
    key = os.getenv("DASHSCOPE_API_KEY")
    path = os.getenv("RENT_MODEL_SECRET")
    if platform_chat:
        path = os.getenv("RENT_CHAT_SECRET") or path
    if not key and path and os.getenv("RENT_SOURCE") == "enjoyrent":
        from dotenv import dotenv_values

        try:
            key = dotenv_values(path, interpolate=False).get("DASHSCOPE_API_KEY")
        except (OSError, ValueError):
            raise CloudError("invalid_model_secret") from None
    if not key or not re.fullmatch("[a-zA-Z0-9._-]{4,512}", key):
        raise CloudError("key_missing")
    return key


def _tokens(row: dict, usage: dict) -> None:
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    if row["model"] not in {"qwen-plus", "qwen-flash"}:
        prompt = usage.get("total_tokens", prompt)
        completion = 0
    if type(prompt) is int and prompt >= 0 and type(completion) is int and completion >= 0:
        row.update(input_tokens=prompt, output_tokens=completion)


def _client():
    return httpx.AsyncClient(
        timeout=httpx.Timeout(12, connect=4),
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=30),
        trust_env=False,
        follow_redirects=False,
    )


class SearchClient:
    """One upstream connection pool per Agent lifespan, separate from platform cookies and headers."""

    def __init__(self):
        self._http = _client()

    async def embed(self, texts, *, kind):
        if kind != "query":
            raise CloudError("unsupported_api")
        return await embed(texts, kind=kind, _http=self._http)

    async def rerank(self, query, documents):
        return await rerank(query, documents, _http=self._http)

    async def close(self):
        await self._http.aclose()


async def _request(url: str, payload: dict, kind: str, *, _http=None) -> dict:
    if kind == "platform_response":
        raise CloudError("stream_required")
    _validate(url, payload, kind)
    key = _secret(platform_chat=True) if kind in {"platform_chat", "platform_verify"} else _secret()
    row = dict(
        model=payload["model"], kind=kind, input_tokens=0, output_tokens=0, status="pending", ms=0.0
    )
    for scope in _scopes.get():
        scope.records.append(row)
    start = time.perf_counter()
    try:
        headers = {"Authorization": "Bearer " + key}
        if _http is None:
            async with _client() as client:
                response = await client.post(url, headers=headers, json=payload)
        else:
            response = await _http.post(url, headers=headers, json=payload)
        row["status"] = f"http_{response.status_code}"
        if response.status_code != 200:
            raise CloudError(row["status"])
        body = response.json()
        if not isinstance(body, dict) or not isinstance(body.get("usage", {}), dict):
            raise ValueError
        _tokens(row, body.get("usage", {}))
        row["status"] = "ok" if row["input_tokens"] else "usage_missing"
        return body
    except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
        row["status"] = (
            "connect_timeout" if isinstance(exc, httpx.ConnectTimeout) else "connect_error"
        )
        raise CloudError("connect_error") from None
    except (httpx.TimeoutException, TimeoutError):
        row["status"] = "request_timeout"
        raise CloudError("network_error") from None
    except httpx.HTTPError:
        row["status"] = "network_error"
        raise CloudError("network_error") from None
    except (ValueError, TypeError):
        row["status"] = "malformed_response"
        raise CloudError("malformed_response") from None
    except asyncio.CancelledError:
        row["status"] = "cancelled"
        raise
    finally:
        row["ms"] = round((time.perf_counter() - start) * 1000, 2)


async def chat(
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    kind: str = "parse",
    max_tokens: int = 320,
) -> dict:
    model = os.getenv("QWEN_MODEL", "qwen-plus")
    if model != "qwen-plus" or not 1 <= max_tokens <= 1024:
        raise CloudError("unsupported_model_or_output")
    payload = {
        "model": model,
        "enable_thinking": False,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0,
    }
    if tools:
        payload.update(tools=tools, tool_choice="auto", parallel_tool_calls=False)
    else:
        payload.update(response_format={"type": "json_object"})
    try:
        result = await _request(CHAT, payload, kind)
        msg = result["choices"][0]["message"]
        if not isinstance(msg, dict):
            raise TypeError
        return msg
    except (IndexError, KeyError, TypeError):
        raise CloudError("invalid_choice") from None


def _save_sample(kind, payload, output):
    """Allow only reviewed synthetic cases on the isolated lab runner."""
    directory = os.getenv("RENT_REPLAY_CAPTURE")
    if not directory or os.getenv("RENT_ENV") not in {"dev", "test"}:
        return
    digest = fingerprint([kind, payload])
    try:
        directory = Path(directory)
        # Only numeric responses for the active reviewed fixture are replayable.
        permit = directory / "capture.allow"
        if not permit.is_file() or not 0 <= time.time() - permit.stat().st_mtime < 900:
            return
        if digest.encode("ascii") not in permit.read_bytes().splitlines():
            return
        path = directory / (digest + ".json")
        with path.open("x", encoding="utf8") as f:
            json.dump({"kind": kind, "values": output}, f, allow_nan=False)
    except OSError:
        # A local replay failure cannot change a successful query or trigger another request.
        return


def embedding_payload(texts):
    return {
        "model": "text-embedding-v4",
        "input": texts,
        "dimensions": 1024,
        "encoding_format": "float",
    }


async def embed(texts: list[str], *, kind: str = "document", _http=None) -> list[list[float]]:
    if not 1 <= len(texts) <= 10 or kind not in {"query", "document"}:
        raise ValueError("embedding_batch")
    result = await _request(EMBED, embedding_payload(texts), "embed_" + kind, _http=_http)
    try:
        rows = sorted(result["data"], key=lambda r: r["index"])
        if any(type(r["index"]) is not int for r in rows) or [
            r["index"] for r in rows
        ] != list(range(len(texts))):
            raise ValueError
        vectors = [r["embedding"] for r in rows]
        if not all(
            isinstance(v, list) and len(v) == 1024 and any(v)
            and all(type(x) in (float, int) and abs(x) <= 65504 and math.isfinite(x) for x in v)
            for v in vectors
        ):
            raise ValueError
        if kind == "query":
            _save_sample("embed_query", embedding_payload(texts), vectors)
        return vectors
    except (KeyError, ValueError, TypeError):
        raise CloudError("invalid_vectors") from None


def rerank_payload(query, documents):
    return {
        "model": "qwen3-rerank",
        "input": {"query": query, "documents": documents},
        "parameters": {"top_n": len(documents), "return_documents": False},
    }


async def rerank(query: str, documents: list[str], *, _http=None) -> list[tuple[int, float]]:
    if not 1 <= len(documents) <= 30 or not query.strip():
        raise ValueError("rerank_batch")
    result = await _request(RERANK, rerank_payload(query, documents), "rerank", _http=_http)
    try:
        rows = result["output"]["results"]
        if not isinstance(rows, list) or any(
            type(r["index"]) is not int or type(r["relevance_score"]) not in (int, float)
            for r in rows
        ):
            raise ValueError
        pairs = [(r["index"], float(r["relevance_score"])) for r in rows]
        if sorted(i for i, _ in pairs) != list(range(len(documents))) or not all(
            math.isfinite(s) for _, s in pairs
        ):
            raise ValueError
        pairs = sorted(pairs, key=lambda x: -x[1])
        _save_sample("rerank", rerank_payload(query, documents), pairs)
        return pairs
    except (KeyError, TypeError, ValueError, OverflowError):
        raise CloudError("invalid_ranking") from None
