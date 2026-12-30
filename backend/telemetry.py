"""Explicit event allowlist. Never instrument HTTP bodies or raw LangChain callbacks."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from ._startup import dependency_imports
from .cloud import Usage
from .delegation import request_id

NODE_LABELS = {
    "interpret": "解析本轮需求",
    "plan": "制定查询计划",
    "retrieve": "检索候选",
    "verify": "核验可租状态",
    "commute": "核对通勤",
    "rank": "整理推荐依据",
    "rules": "检索有效条款",
    "compare": "核对对比项",
    "memory": "处理偏好",
    "slots": "定位待约房源",
    "replan": "补查其他候选",
}
TOOL_NAMES = frozenset({"check_units", "estimate_routes", "list_viewing_slots"})
current_run: ContextVar[RunTrace | None] = ContextVar("current_run", default=None)
booking_steps: ContextVar[list | None] = ContextVar("booking_steps", default=None)

BOOKING_ENDPOINTS = (
    (r"/sessions/[^/]+/slots/[^/]+", "时段核验"),
    (r"/sessions/[^/]+/calendar", "本人日历"),
    (r"/sessions/[^/]+/drafts", "确认卡预览"),
    (r"/(?:booking-drafts/[^/]+|sessions/[^/]+/drafts)/confirm", "确认申请"),
    (r"/(?:booking-drafts/[^/]+|sessions/[^/]+/drafts)/dismiss", "放弃草稿"),
    (r"/booking-operations/[^/]+", "查询操作"),
    (r"/sessions/[^/]+/bookings/[^/]+/withdraw", "撤回待确认申请"),
    (r"/sessions/[^/]+/bookings/[^/]+", "本人订单状态"),
)


@contextmanager
def booking_step(label: str):
    # Labels are constants at the call sites. Never attach provider arguments.
    steps = booking_steps.get()
    start = time.perf_counter()
    try:
        yield
    finally:
        if steps is not None:
            steps.append({"name": label, "ms": round((time.perf_counter() - start) * 1000, 2)})


def _ids(values):
    return [
        value for value in values if isinstance(value, str) and re.fullmatch(r"(?:[UR]\d{2,6}|[1-9][0-9]{0,18})", value)
    ][:30]


@dataclass
class RunTrace:
    run_id: str
    usage: Usage
    start: float = field(default_factory=time.perf_counter)
    steps: list[dict] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    plan: list[str] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    retrieval: dict = field(default_factory=dict)
    transport: str = "inprocess"
    replans: int = 0
    agents: list[dict] = field(default_factory=list)
    stages: dict[str, float] = field(default_factory=dict)
    callbacks: list[dict] = field(default_factory=list)
    cache_scope: str = field(default="", repr=False)
    # Only the equality check and public unit IDs leave this transient object.
    route_plan: tuple[str, str, str] | None = field(default=None, repr=False)
    route_clock: float | None = field(default=None, repr=False)
    route_hits: dict[str, list[str]] = field(default_factory=lambda: {"session": [], "redis": []})
    prices: dict[str, int] = field(default_factory=dict, repr=False)
    evidence: dict = field(default_factory=dict)

    def outcome(self, result: dict):
        """Record only public IDs, rule versions and an independent price check."""
        action = result["action"].split("/")[0]
        if action.startswith("search"):
            action = "search"
        if action not in {
            "search",
            "compare",
            "explain",
            "rules",
            "guidance",
            "directions",
            "memory",
            "status",
            "slots",
        }:
            action = "other"
        shown = result.get("units", [])[:3] if action == "search" else []
        self.evidence = {
            "kind": "clarify" if result.get("clarify") else action,
            "shownIds": _ids([u.get("unitId") for u in shown]),
            "comparisonIds": _ids([u.get("unitId") for u in result.get("comparison", [])])[:2],
            "rules": [
                {"id": r["id"], "version": r["version"]}
                for r in result.get("citations", [])
                if re.fullmatch(r"R[0-9]{2,6}", str(r.get("id"))) and type(r.get("version")) is int
            ][:4],
            "pricesMatch": all(
                u.get("unitId") in self.prices
                and self.prices[u["unitId"]] == u.get("monthlyRentFen")
                for u in shown
            )
            if shown
            else None,
        }

    def issue(self, code: str):
        if code not in self.degraded and re.fullmatch("[a-z_]{1,40}", code):
            self.degraded.append(code)

    def index(self, trace: dict):
        self.retrieval = {
            k: _ids(trace.get(k, [])) for k in ("vectorIds", "keywordIds", "fusedIds", "rankedIds")
        }
        self.retrieval.update(
            {
                k: trace[k]
                for k in (
                    "vectorBackend",
                    "keywordBackend",
                    "reranker",
                    "indexVersion",
                    "candidateCache",
                    "queryCache",
                    "scoreCache",
                )
                if isinstance(trace.get(k), str)
                and re.fullmatch(r"[\w./-]{1,64}", trace[k], re.ASCII)
            }
        )
        generation = trace.get("collection")
        if (
            isinstance(generation, str)
            and 1 <= len(generation) <= 19
            and generation.isascii()
            and generation.isdecimal()
            and 0 < int(generation) < 2**63
            and generation == str(int(generation))
        ):
            self.retrieval["generation"] = int(generation)
        if re.fullmatch(r"er_(?:dev|test)_units_[0-9a-f]{16}", str(trace.get("collection"))):
            self.retrieval["collection"] = trace["collection"]
        if re.fullmatch("[0-9a-f-]{36}", request_id.get()):
            self.retrieval["requestId"] = request_id.get()
        for name in ("esReturned", "keywordMatches", "removed", "stale"):
            if type(trace.get(name)) is int and 0 <= trace[name] <= 512:
                self.retrieval[name] = trace[name]
        self.retrieval["timingsMs"] = {
            k: float(v)
            for k, v in trace.get("timingsMs", {}).items()
            if k in {"total", "catalog", "rerank", "fusion", "hybrid", "vector", "keyword", "queryEmbedding", "queryWait", "scoreWait", "vectorQueue", "joint", "milvus", "pgvector", "pgvectorShadow", "beforeRerankCheck"}
        }
        for code in trace.get("degraded", []):
            self.issue(code)
        if (stage := trace.get("timeoutStage")) in ("vector_search", "vector", "embedding", "rerank"):
            self.issue(stage + "_timeout")

    def failure_reason(self, status):
        """No user phrases, model arguments or callback bodies enter the failed event."""
        if status == 403:
            allowed = {
                "duplicate_argument",
                "invalid_call_count",
                "invalid_call_scope",
                "invalid_choice_count",
                "unexpected_argument",
                "invalid_argument",
                "malformed_arguments",
                "invalid_call_envelope",
                "incomplete_plan",
                "incomplete_comparison",
            }
            return next(
                (code for code in reversed(self.degraded) if code in allowed), "request_rejected"
            )
        return {401: "login_expired", 409: "request_conflict", 429: "rate_limit"}.get(
            status, "request_rejected"
        )

    def public(self, status="completed") -> dict:
        # Keep the timeout visible even if keyword fallback succeeds.
        if any(
            row.get("status") in ("connect_timeout", "request_timeout", "http_408", "http_504")
            for row in self.usage.records
        ):
            self.issue("provider_timeout")
        return dict(
            runId=self.run_id,
            status=status,
            steps=self.steps,
            tools=self.tools,
            plan=self.plan,
            degraded=self.degraded,
            usage=self.usage.summary(),
            ms=round((time.perf_counter() - self.start) * 1000, 2),
            transport=self.transport,
            retrieval=self.retrieval,
            evidence=self.evidence,
            routeReuse={k: _ids(self.route_hits[k]) for k in ("session", "redis")},
            rejected=self.rejected,
            replans=self.replans,
            **({"agents": self.agents} if self.agents else {}),
            **({"stages": dict(self.stages)} if self.stages else {}),
            **({"callbacks": self.callbacks} if self.callbacks else {}),
        )


def issue(code: str):
    if run := current_run.get():
        run.issue(code)


class LoopDelay:
    """Peak lateness of a lightweight per-turn timer, in ms.

    This is scheduling delay observed locally. It is not an attribution to
    the provider or an additive stage duration. No separate task or payload
    is retained after cancellation.
    """

    INTERVAL = 0.25

    def __init__(self, stages, clock=None):
        self.loop = clock or asyncio.get_running_loop()
        self.stages = stages
        self.stages["loopLagMaxMs"] = 0.0
        self.due = self.loop.time() + self.INTERVAL
        self.handle = self.loop.call_at(self.due, self._tick)

    def observe(self):
        if self.handle is None:
            return
        lag = round((self.loop.time() - self.due) * 1000, 2)
        self.stages["loopLagMaxMs"] = max(lag, self.stages["loopLagMaxMs"])

    def _tick(self):
        if self.handle is None:
            return
        self.observe()
        # A late timer must not schedule a burst of make-up observations.
        self.due = self.loop.time() + self.INTERVAL
        self.handle = self.loop.call_at(self.due, self._tick)

    def close(self):
        if self.handle is not None:
            self.observe()
            self.handle.cancel()
            self.handle = None


class TraceSink:
    def __init__(self, path: Path, client=None):
        self.path = path
        self.client = client
        self.failures = 0
        self.queue = asyncio.Queue(maxsize=128)
        self.worker = None

    async def start(self):
        if (
            not self.client
            and os.getenv("RENT_LANGFUSE") == "1"
            and all(os.getenv(k) for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"))
        ):
            try:
                with dependency_imports():
                    from langfuse import Langfuse
                    from opentelemetry.sdk.resources import Resource
                    from opentelemetry.sdk.trace import TracerProvider

                    # Dedicated provider deliberately excludes FastAPI/HTTP instrumentations.
                    self.client = Langfuse(
                        timeout=2,
                        environment="local",
                        tracer_provider=TracerProvider(
                            resource=Resource({"service.name": "rentagent"})
                        ),
                    )
            except Exception:  # noqa: BLE001 - a corrupt or incompatible optional SDK must not block startup
                self.failures += 1
        if self.client:
            self.worker = asyncio.create_task(self._consume())

    def record(self, summary: dict, usage: Usage):
        # summary is constructed only from RunTrace. No state, token, station, or user text.
        record = {
            **summary,
            "time": round(time.time(), 3),
            "models": [
                {
                    key: row[key]
                    for key in (
                        "model",
                        "kind",
                        "status",
                        "input_tokens",
                        "output_tokens",
                        "ms",
                    )
                }
                for row in usage.records
            ],
        }
        path = self.path.with_name("booking-traces.jsonl") if summary.get("booking") else self.path
        try:
            path.parent.mkdir(exist_ok=True, parents=True)
            if path.exists() and path.stat().st_size > 8_000_000:
                path.replace(path.with_suffix(".previous.jsonl"))
            with path.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            self.failures += 1
        if self.worker:
            try:
                self.queue.put_nowait(record)
            except asyncio.QueueFull:
                self.failures += 1

    async def _consume(self):
        while True:
            record = await self.queue.get()
            try:
                await asyncio.to_thread(self._export, record)
            except Exception:  # noqa: BLE001 - isolate SDK exporter and transport failures from all runs
                self.failures += 1
            finally:
                self.queue.task_done()

    def _export(self, record):
        booking = record.get("booking")
        root = self.client.start_observation(
            name="rentagent.booking" if booking else "rentagent.turn",
            as_type="span" if booking else "agent",
            trace_context={"trace_id": record["runId"]},
            metadata={
                k: record[k]
                for k in (
                    "ms",
                    "status",
                    "degraded",
                    "usage",
                    "rejected",
                    "evidence",
                    "routeReuse",
                    "transport",
                    "httpStatus",
                )
                if k in record
            },
        )
        try:
            for step in record["steps"]:
                root.start_observation(name=step["name"], metadata={"ms": step["ms"]}).end()
            for tool in record["tools"]:
                root.start_observation(name=tool["name"], as_type="tool", metadata=tool).end()
            if record["retrieval"]:
                root.start_observation(
                    name="retrieval", as_type="retriever", metadata=record["retrieval"]
                ).end()
            for model in record["models"]:
                root.start_observation(
                    name=model["kind"],
                    model=model["model"],
                    as_type="embedding" if model["kind"].startswith("embed_") else "generation",
                    usage_details={
                        "input": model["input_tokens"],
                        "output": model["output_tokens"],
                    },
                    metadata={
                        "elapsedMs": model["ms"],
                        "result": model["status"],
                    },
                ).end()
            self.client.create_score(
                trace_id=record["runId"],
                name="booking_http_ok" if booking else "run_completed",
                data_type="BOOLEAN",
                value=int(record["status"] == "completed"),
            )
        finally:
            root.end()

    async def close(self):
        if self.worker:
            try:
                await asyncio.wait_for(self.queue.join(), 3)
                await asyncio.wait_for(asyncio.to_thread(self.client.flush), 3)
            except Exception:  # noqa: BLE001 - the optional exporter must not block worker shutdown
                self.failures += 1
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
