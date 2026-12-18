"""Billable operations have one gateway, a durable reservation and content-free receipts.

Unit of account: 1/10,000,000 CNY. Rates are the mainland China list prices
for short, non-thinking requests. No cache/batch discounts or free quota assumed.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://dashscope.aliyuncs.com"
CHAT = BASE + "/compatible-mode/v1/chat/completions"
EMBED = BASE + "/compatible-mode/v1/embeddings"
RERANK = BASE + "/api/v1/services/rerank/text-rerank/text-rerank"
RATES = {"qwen-plus": (8, 20), "text-embedding-v4": (5, 0), "qwen3-rerank": (5, 0)}
SCALE = 10_000_000
HARD_LIMIT = 10 * SCALE
_SCHEMA = """CREATE TABLE IF NOT EXISTS usage(
  id TEXT PRIMARY KEY, run_id TEXT, started REAL, model TEXT, kind TEXT,
  reserved INTEGER, cost INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  status TEXT, ms REAL)"""


class CloudError(RuntimeError):
    """Only the allowlisted category, never provider text or request headers, leaves this layer."""


class BudgetExceeded(CloudError):
    pass


def load_model_secret():
    """Optional read-only Compose secret. Never load unrelated project settings."""
    path = os.getenv("RENT_MODEL_SECRET")
    if not path:
        return
    from dotenv import dotenv_values

    if os.getenv("RENT_PARSER") != "qwen" or os.getenv("RENT_VECTORS") != "cloud":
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


def ledger_path() -> Path:
    return Path(os.getenv("RENT_LEDGER") or ROOT / "runtime" / "api-usage.sqlite3")


@contextmanager
def _ledger():
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        yield db


def budget_limit() -> int:
    value = Decimal(os.getenv("RENT_BUDGET_CNY", "10"))
    return min(HARD_LIMIT, max(0, int(value * SCALE)))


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


def _reserve(model: str, kind: str, reserve: int) -> dict:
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
    with _ledger() as db:
        spent = db.execute("SELECT COALESCE(SUM(reserved+cost),0) FROM usage").fetchone()[0]
        if reserve <= 0 or spent + reserve > budget_limit():
            raise BudgetExceeded("budget_exhausted")
        db.execute(
            "INSERT INTO usage VALUES(:id,:run_id,:started,:model,:kind,:reserved,:cost,"
            ":input_tokens,:output_tokens,:status,:ms)",
            row,
        )
    for scope in _scopes.get():
        scope.records.append(row)
    return row


def _settle(row: dict) -> None:
    with _ledger() as db:
        db.execute(
            """UPDATE usage SET reserved=:reserved,cost=:cost,input_tokens=:input_tokens,
                      output_tokens=:output_tokens,status=:status,ms=:ms WHERE id=:id""",
            row,
        )


def charge_map(upper: int) -> None:
    """Charge the configured upper bound even when the map request later fails."""
    if type(upper) is not int or not 0 < upper <= SCALE:
        raise CloudError("invalid_map_price")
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


def _estimate(payload: dict) -> int:
    # UTF-8 bytes provide a conservative upper bound for ordinary text tokenization.
    # Include API templates and count query tokens once per candidate for pair scoring.
    model = payload["model"]
    in_price, out_price = RATES[model]
    upper = len(json.dumps(payload, ensure_ascii=False).encode("utf8")) + 2048
    if model == "qwen3-rerank":
        data = payload["input"]
        upper += len(data["documents"]) * (len(data["query"].encode("utf8")) + 128)
    if upper > 100_000:
        raise CloudError("payload_limit")
    return upper * in_price + payload.get("max_tokens", 0) * out_price


def _account(row: dict, usage: dict) -> None:
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    total = usage.get("total_tokens")
    if row["model"] != "qwen-plus":
        prompt = total if total is not None else prompt
        completion = 0
    if (
        not isinstance(prompt, int)
        or not isinstance(completion, int)
        or prompt <= 0
        or completion < 0
    ):
        return  # A missing usage receipt stays reserved even across restarts.
    if (
        row["model"] == "qwen-plus"
        and "completion_tokens" not in usage
        and "output_tokens" not in usage
    ):
        return
    inp, out = RATES[row["model"]]
    row.update(
        input_tokens=prompt,
        output_tokens=completion,
        cost=inp * prompt + out * completion,
        reserved=0,
    )


async def _request(url: str, payload: dict, kind: str) -> dict:
    key = os.getenv("DASHSCOPE_API_KEY")
    if not key:
        raise CloudError("key_missing")
    reserve = _estimate(payload)
    for attempt in range(2):
        row = _reserve(payload["model"], kind, reserve)
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(14, connect=5), trust_env=False
            ) as client:
                response = await client.post(
                    url, headers={"Authorization": "Bearer " + key}, json=payload
                )
            row["status"] = f"http_{response.status_code}"
            if response.status_code == 429 or response.status_code >= 500:
                if not attempt:
                    continue
            if response.status_code != 200:
                raise CloudError(row["status"])
            body = response.json()
            if not isinstance(body, dict) or not isinstance(body.get("usage", {}), dict):
                raise ValueError
            _account(row, body.get("usage", {}))
            row["status"] = "ok" if not row["reserved"] else "usage_missing"
            return body
        except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
            row["status"] = (
                "connect_timeout" if isinstance(exc, httpx.ConnectTimeout) else "connect_error"
            )
            if attempt:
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
            if not attempt and row["status"] in {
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


async def embed(texts: list[str], *, kind: str = "document") -> list[list[float]]:
    if not 1 <= len(texts) <= 10 or kind not in {"query", "document"}:
        raise ValueError("embedding_batch")
    result = await _request(
        EMBED,
        {
            "model": "text-embedding-v4",
            "input": texts,
            "dimensions": 1024,
            "encoding_format": "float",
        },
        "embed_" + kind,
    )
    try:
        rows = sorted(result["data"], key=lambda r: r["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError
        vectors = [r["embedding"] for r in rows]
        if not all(len(v) == 1024 and all(math.isfinite(x) for x in v) for v in vectors):
            raise ValueError
        return vectors
    except (KeyError, ValueError, TypeError):
        raise CloudError("invalid_vectors") from None


async def rerank(query: str, documents: list[str]) -> list[tuple[int, float]]:
    if not 1 <= len(documents) <= 30 or not query.strip():
        raise ValueError("rerank_batch")
    result = await _request(
        RERANK,
        {
            "model": "qwen3-rerank",
            "input": {"query": query, "documents": documents},
            "parameters": {"top_n": len(documents), "return_documents": False},
        },
        "rerank",
    )
    try:
        pairs = [(r["index"], float(r["relevance_score"])) for r in result["output"]["results"]]
        if sorted(i for i, _ in pairs) != list(range(len(documents))) or not all(
            math.isfinite(s) for _, s in pairs
        ):
            raise ValueError
        return sorted(pairs, key=lambda x: -x[1])
    except (KeyError, TypeError, ValueError):
        raise CloudError("invalid_ranking") from None
