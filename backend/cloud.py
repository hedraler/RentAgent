"""Billable operations have one gateway, a durable reservation and content-free receipts.

Unit of account: 1/10,000,000 CNY. Rates are the mainland China list prices
for short, non-thinking requests. No cache/batch discounts or free quota assumed.
"""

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

from . import budget
from .budget import HARD_LIMIT as HARD_LIMIT
from .budget import (
    SCALE,
    CloudError,
    budget_limit,
)
from .budget import BudgetExceeded as BudgetExceeded
from .budget import ledger as _ledger
from .budget import ledger_path as ledger_path

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://dashscope.aliyuncs.com"
CHAT = BASE + "/compatible-mode/v1/chat/completions"
EMBED = BASE + "/compatible-mode/v1/embeddings"
RERANK = BASE + "/api/v1/services/rerank/text-rerank/text-rerank"
RATES = {"qwen-plus": (8, 20), "text-embedding-v4": (5, 0), "qwen3-rerank": (5, 0)}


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
            "costCny": sum(row["cost"] for row in self.records) / SCALE,
            "unsettledCny": sum(row["reserved"] for row in self.records) / SCALE,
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


def ledger_summary() -> dict:
    with _ledger() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM usage ORDER BY started")]
    return {
        **Usage("all", rows).summary(),
        "limitCny": budget_limit() / SCALE,
        "byModel": {
            name: Usage(name, [r for r in rows if r["model"] == name]).summary()
            for name in sorted(set(RATES) | {row["model"] for row in rows})
        },
    }


def _reserve(model: str, kind: str, reserve: int, grant=None) -> dict:
    row = dict(
        id=uuid4().hex,
        run_id=_scopes.get()[-1].run_id if _scopes.get() else uuid4().hex,
        started=time.time(),
        model=model,
        kind=kind,
        reserved=reserve,
        cost=0,
        input_tokens=0,
        output_tokens=0,
        status="pending",
        ms=0.0,
    )
    if grant:
        row["grant"] = grant
    budget.reserve(row)
    for scope in _scopes.get():
        scope.records.append(row)
    return row


def _settle(row: dict) -> None:
    budget.settle(row)


def charge_map(upper: int) -> None:
    """Charge the configured upper bound even when the map request later fails."""
    if type(upper) is not int or not 0 < upper <= SCALE:
        raise CloudError("invalid_map_price")
    if not _mocked() or os.getenv("AMAP_WEB_SERVICE_KEY") != "test-map-placeholder":
        raise CloudError("map_not_authorized")
    row = _reserve("amap-transit", "route_map", upper)
    row.update(status="upper_bound", cost=upper, reserved=0)
    _settle(row)


def collect_map_receipts(run_id: str) -> None:
    """Join charges made by the local stdio worker to this request's usage."""
    scopes = _scopes.get()
    if not scopes:
        return
    with _ledger() as db:
        receipts = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM usage WHERE kind='route_map' AND run_id=? ORDER BY started",
                (run_id,),
            )
        ]
    for scope in scopes:
        seen = {r["id"] for r in scope.records}
        scope.records.extend(r for r in receipts if r["id"] not in seen)


def _mocked() -> bool:
    # A test ledger is incapable of carrying real credentials.
    return (
        os.environ.get("PYTEST_CURRENT_TEST") is not None
        and ledger_path() != budget.LIVE.resolve()
        and os.environ.get("DASHSCOPE_API_KEY")
        in {"synthetic-canary", "dummy", "local-test", "not-passed", "synthetic-budget"}
    )


def _rounded(units):
    # Never assume that a sub-cent charge is free. Round up each individual call.
    quantum = SCALE // 100
    return ((units + quantum - 1) // quantum) * quantum


def _estimate(payload: dict) -> int:
    model = payload["model"]
    if model == "text-embedding-v4":
        texts = payload["input"]
        if not 1 <= len(texts) <= 10 or payload.get("dimensions") != 1024:
            raise CloudError("payload_limit")
        ceiling = len(texts) * 8192
    elif model == "qwen3-rerank":
        docs = payload["input"]["documents"]
        if not 1 <= len(docs) <= 30:
            raise CloudError("payload_limit")
        texts = [payload["input"]["query"], *docs]
        # The query is billed once for EACH document. Use the API maxima,
        # independent of local tokenizers or any estimate from character length.
        ceiling = min(120_000, (4000 + 4000) * len(docs))
    elif model == "qwen-plus" and _mocked():
        return 100_000 * 8 + 1024 * 20
    else:
        raise CloudError("model_not_authorized")
    if not all(isinstance(t, str) and 0 < len(t.encode("utf8")) <= 2400 for t in texts):
        raise CloudError("payload_limit")
    return _rounded(ceiling * RATES[model][0])


def fingerprint(payload):
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _gate():
    """Short-lived grants contain only reviewed synthetic payload hashes and no credentials."""
    try:
        gate = json.loads((budget.LIVE.parent / "approved-search.json").read_text("utf8"))
        if (
            gate["budget"] == budget.BUDGET_ID
            and gate["region"] == "cn-beijing"
            and gate["rates"] == {"text-embedding-v4": 5, "qwen3-rerank": 5}
            and 0 < gate["expires"] - time.time() <= 1800
            and gate["safetyTestsPassed"] is True
            and gate["baselinePending"] == 7_900_000
            and re.fullmatch("[0-9a-f]{32}", gate["id"])
            and isinstance(gate["inputs"][os.environ["RENT_ENV"]], list)
        ):
            return gate
    except (OSError, TypeError, KeyError, ValueError):
        pass
    raise CloudError("cloud_gate_closed")


def grant_status():
    try:
        _gate()
        return "reviewed-inputs-only"
    except CloudError:
        return "closed"


def _authorize(url, payload, kind=None):
    if _mocked():
        return None
    if ledger_path() != budget.LIVE.resolve() or os.getenv("RENT_BUDGET_ID") != budget.BUDGET_ID:
        raise CloudError("ledger_scope")
    budget.check()
    env = os.getenv("RENT_ENV")
    if env not in {"dev", "test"} or os.getenv("RENT_PHASE") not in {"5", "6"}:
        raise CloudError("execution_scope")
    if (url, payload["model"]) not in {(EMBED, "text-embedding-v4"), (RERANK, "qwen3-rerank")}:
        raise CloudError("unapproved_api")
    gate = _gate()
    digest = fingerprint([kind, payload])
    if digest not in gate["inputs"][env]:
        raise CloudError("unreviewed_input")
    return fingerprint([env, gate["id"], digest])


def _secret():
    # Read a single allowed key only AFTER the input was approved. No dotenv overrides.
    key = os.getenv("DASHSCOPE_API_KEY")
    if not key and os.getenv("RENT_SOURCE") == "enjoyrent":
        from dotenv import dotenv_values

        try:
            key = dotenv_values(os.getenv("RENT_MODEL_SECRET") or ROOT / ".env", interpolate=False).get("DASHSCOPE_API_KEY")
        except (ValueError, OSError):
            raise CloudError("invalid_model_secret") from None
    if not key or not re.fullmatch("[a-zA-Z0-9._-]{4,512}", key):
        raise CloudError("key_missing")
    return key


def _account(row: dict, usage: dict) -> None:
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    total = usage.get("total_tokens")
    if row["model"] != "qwen-plus":
        prompt = total if total is not None else prompt
        completion = 0
    if type(prompt) is not int or type(completion) is not int or prompt <= 0 or completion < 0:
        return  # A missing usage receipt stays reserved even across restarts.
    if (
        row["model"] == "qwen-plus"
        and "completion_tokens" not in usage
        and "output_tokens" not in usage
    ):
        return
    inp, out = RATES[row["model"]]
    if not _mocked() and not row.get("receipt"):
        return
    raw = inp * prompt + out * completion
    row.update(
        input_tokens=prompt,
        output_tokens=completion,
        cost=raw if _mocked() else _rounded(raw),
        reserved=0,
    )


async def _request(url: str, payload: dict, kind: str) -> dict:
    if not os.getenv("DASHSCOPE_API_KEY") and os.getenv("RENT_SOURCE") != "enjoyrent":
        raise CloudError("key_missing")
    grant = _authorize(url, payload, kind)
    key = _secret()
    reserve = _estimate(payload)
    # Actual provider attempts are always explicit. Legacy retry tests use MockTransport.
    attempts = 2 if _mocked() else 1
    for attempt in range(attempts):
        row = _reserve(payload["model"], kind, reserve, grant)
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(14, connect=5), trust_env=False
            ) as client:
                if _authorize(url, payload, kind) != grant:
                    raise CloudError("grant_changed")
                budget.dispatch(row["id"])
                response = await client.post(
                    url, headers={"Authorization": "Bearer " + key}, json=payload
                )
            row["status"] = f"http_{response.status_code}"
            if response.status_code == 429 or response.status_code >= 500:
                if attempt + 1 < attempts:
                    continue
            if response.status_code != 200:
                raise CloudError(row["status"])
            body = response.json()
            if not isinstance(body, dict) or not isinstance(body.get("usage", {}), dict):
                raise ValueError
            request_id = (
                body.get("request_id") or body.get("id") or response.headers.get("x-request-id")
            )
            if isinstance(request_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{8,100}", request_id):
                row["receipt"] = request_id
            _account(row, body.get("usage", {}))
            row["status"] = "ok" if not row["reserved"] else "usage_missing"
            return body
        except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
            row["status"] = (
                "connect_timeout" if isinstance(exc, httpx.ConnectTimeout) else "connect_error"
            )
            if attempt + 1 >= attempts:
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
            _settle(row)
            if attempt + 1 < attempts and row["status"] in {
                "connect_error",
                "connect_timeout",
                "http_429",
                "http_500",
                "http_502",
                "http_503",
                "http_504",
            }:
                await asyncio.sleep(0.35)
    raise CloudError("retry_exhausted")


async def chat(
    messages: list[dict],
    *,
    tools: list[dict] | None = None,
    kind: str = "parse",
    max_tokens: int = 320,
) -> dict:
    model = os.getenv("QWEN_MODEL", "qwen-plus")
    if model != "qwen-plus" or not 1 <= max_tokens <= 1024:
        raise CloudError("unpriced_model_or_output")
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
    """Store numbers only for a reviewed recall replay outside the running platform."""
    directory = os.getenv("RENT_REPLAY_CAPTURE")
    if not directory or _mocked() or os.getenv("RENT_ENV") not in {"dev", "test"}:
        return
    digest = fingerprint([kind, payload])
    try:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (digest + ".json")
        with path.open("x", encoding="utf8") as f:
            json.dump({"kind": kind, "values": output}, f, allow_nan=False)
    except OSError:
        # Replay capture cannot change the financial outcome or trigger another attempt.
        return


def embedding_payload(texts):
    return {
        "model": "text-embedding-v4",
        "input": texts,
        "dimensions": 1024,
        "encoding_format": "float",
    }


async def embed(texts: list[str], *, kind: str = "document") -> list[list[float]]:
    if not 1 <= len(texts) <= 10 or kind not in {"query", "document"}:
        raise ValueError("embedding_batch")
    result = await _request(EMBED, embedding_payload(texts), "embed_" + kind)
    try:
        rows = sorted(result["data"], key=lambda r: r["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError
        vectors = [r["embedding"] for r in rows]
        if not all(len(v) == 1024 and all(math.isfinite(x) for x in v) for v in vectors):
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


async def rerank(query: str, documents: list[str]) -> list[tuple[int, float]]:
    if not 1 <= len(documents) <= 30 or not query.strip():
        raise ValueError("rerank_batch")
    result = await _request(RERANK, rerank_payload(query, documents), "rerank")
    try:
        pairs = [(r["index"], float(r["relevance_score"])) for r in result["output"]["results"]]
        if sorted(i for i, _ in pairs) != list(range(len(documents))) or not all(
            math.isfinite(s) for _, s in pairs
        ):
            raise ValueError
        pairs = sorted(pairs, key=lambda x: -x[1])
        _save_sample("rerank", rerank_payload(query, documents), pairs)
        return pairs
    except (KeyError, TypeError, ValueError):
        raise CloudError("invalid_ranking") from None
