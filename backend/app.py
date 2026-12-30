"""RentAgent API. Demo and authenticated EnjoyRent resources are explicitly separated."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from ._startup import dependency_imports

with dependency_imports():
    import anyio
    import httpx
    import pymysql
    from dotenv import load_dotenv
    from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request, Response
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse, StreamingResponse
    from fastapi.staticfiles import StaticFiles
    from pydantic import BaseModel, ConfigDict, Field, field_validator

    from . import cloud, contracts, delegation, graph, route_provider
    from .booking import install_booking
    from .booking.calendar_time import CalendarTime, calendar_time
    from .booking.recovery import recovery_worker
    from .cache import TransientCache
    from .catalog import ROOT, client_session, list_unit_changes
    from .enjoy import PROFILE, EnjoyRent, live, platform_url
    from .identity import PROFILES, active_profile, request_owner, require_active, set_device
    from .memory import install_preferences, prompt_context
    from .messages import append_turn, card
    from .parse import redacted
    from .retrieval import Retriever, active_rules
    from .retrieval.platform import PlatformRetriever
    from .retrieval.projection import Projection
    from .retrieval.standalone import Connection
    from .revision import app_fingerprint
    from .storage import DemoStore
    from .telemetry import (
        BOOKING_ENDPOINTS,
        NODE_LABELS,
        LoopDelay,
        RunTrace,
        TraceSink,
        booking_steps,
        current_run,
    )
    from .tools import StdioPool
    from .views import public_view

if os.getenv("RENT_SOURCE", "demo") == "demo":
    load_dotenv(ROOT / ".env", override=False)
    cloud.load_model_secret()
# LangGraph handles private state. Only the explicitly scrubbed TraceSink may
# export observations, even if this shell is also used by a LangSmith project.
os.environ.update(
    LANGSMITH_TRACING="false",
    LANGCHAIN_TRACING_V2="false",
    LANGCHAIN_TRACING="false",
    LANGSMITH_TRACING_V2="false",
)
PREFIX = "/api/agent/v1"
APP_SHA256 = app_fingerprint()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(Body):
    profile: Literal["甲", "乙"] | None = None


class Reference(Body):
    messageId: str = Field(min_length=1, max_length=80)
    unitId: str = Field(min_length=1, max_length=64)


class Stop(Body):
    clientMessageId: UUID
    runId: str = Field(pattern=r"^[0-9a-f]{32}$")


class StopCommand(Stop):
    """Gateway-compatible control command. Cannot carry text or alter any turn inputs."""

    command: Literal["stop"]


class Run(Body):
    text: str = Field(min_length=1, max_length=500)
    clientMessageId: UUID
    displayedIds: list[str] = Field(default_factory=list, max_length=2)
    cardRefs: list[Reference] = Field(default_factory=list, max_length=2)
    version: int | None = Field(default=None, ge=0, strict=True)
    listVersion: int | None = Field(default=None, ge=0, strict=True)
    streamFormat: Literal["v1", "compact", "delta", "live"] = "v1"
    readScope: Literal["housing"] | None = None

    @field_validator("text")
    @classmethod
    def non_empty(cls, value):
        if not value.strip():
            raise ValueError("内容不能为空")
        value = re.sub(r"(?i)\beyJ[\w-]+\.[\w-]+\.[\w-]+", "【凭据】", value)
        return re.sub(
            r"(?i)(?:confirmationToken|accessToken|refreshToken|ra_device)[\s\"'=：:]+[\w._-]+",
            "【凭据】",
            value.strip(),
        )


class QueueExpired(TimeoutError):
    """The workflow admission deadline elapsed before acquiring a slot."""


def guard_housing(snapshot, prefs):
    """No mixed history, journey, saved preference or booking in a housing-only turn.

    Execute inside the session claim transaction, before any planning request.
    An earlier unscoped turn cannot be reclassified by a new request.
    """
    memory = snapshot.get("assistantContext") or {}
    history = snapshot.get("messages") or []
    prior = ((snapshot.get("lastRun") or {}).get("stages") or {}).get("housingOnly")
    if (
        prefs
        or any(snapshot.get(k) for k in ("draft", "booking", "bookingOperation", "routeMemo"))
        or memory.get("commute")
        or memory.get("pendingRoute")
        or history
        and (type(prior) is not int or prior != 1)
        or any(
            msg.get(k)
            for msg in history
            for k in ("commute", "routeCard", "visit", "receipt", "preview")
        )
    ):
        raise HTTPException(409, "该会话含其他上下文，不能用于仅查房源的请求。")


class RunResponse(StreamingResponse):
    """Release a claim even on disconnect in ASGI's response.start, before the first yield."""

    def __init__(self, content, *, cleanup):
        super().__init__(
            content,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self.cleanup = cleanup

    async def stream_response(self, send):
        try:
            await super().stream_response(send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()
                if self.cleanup is not None:
                    await asyncio.to_thread(self.cleanup)


async def _before_commit(awaitable, stop):
    """Cancel a read or queue wait promptly, never interrupt an ambiguous commit."""
    if stop is None:
        return await awaitable
    operation = asyncio.create_task(awaitable)
    watcher = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((operation, watcher), return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            raise HTTPException(409, "已停止生成。")
        return await operation
    finally:
        for task in (operation, watcher):
            if not task.done():
                task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(operation, watcher, return_exceptions=True)


class Events:
    def __init__(self, run_id, kind="v1"):
        self.run_id = run_id
        self.kind = kind
        self.seq = 0

    def make(self, name: str, **data):
        self.seq += 1
        # v1's original top-level fields remain readable by the Windows client.
        packet = {
            **(data if self.kind == "v1" else {}),
            "runId": self.run_id,
            "seq": self.seq,
            "type": name,
            "data": data,
        }
        return f"event: {name}\nid: {self.seq}\ndata: {json.dumps(packet, ensure_ascii=False)}\n\n"


def booking_note(view):
    op = view.get("bookingOperation") or {}
    if op.get("status") in ("SUBMITTING", "VERIFYING"):
        return "上一笔申请正在核对中，请查看操作进度。"
    if view.get("booking"):
        return {
            "REQUESTED": "模拟看房申请已提交，待房东确认。",
            "ACCEPTED": "房东已接受模拟看房申请。",
            "CANCELLED": "模拟申请已取消。",
            "WITHDRAWN": "模拟申请已撤回。",
            "REJECTED": "房东已拒绝模拟看房申请。",
        }.get(view["booking"]["status"], "模拟申请状态已变更，请查看看房日历。")
    if view.get("draft"):
        return "当前只有待确认的草稿，尚未提交。"
    return ""


def calendar_note(view, bookings, text, now):
    """Only a match for this session's receipt can update the pinned booking."""
    units = graph.booking_unit_ids(text)
    if len(units) > 1:
        return "你提到了不同的房源，请指定一套，或打开看房日历分别核对。", None
    try:
        when = calendar_time(text, now)
    except (ValueError, OverflowError):
        return "请指定一个有效的日期和时间，例如「12月19日 14:00」，或打开看房日历核对。", None

    def matches(entry):
        return (not units or entry.get("unitId") in units) and when.matches(entry.get("slot", ""))

    draft = view.get("draft")
    pending = (view.get("bookingOperation") or {}).get("status") in ("SUBMITTING", "VERIFYING")
    if pending and (not draft or matches(draft)):
        return booking_note(view), None
    matches_found = [item for item in bookings if matches(item)]
    has_draft = bool(draft and matches(draft))
    if len(matches_found) + has_draft > 1:
        count = len(matches_found)
        extra = "，另有一份尚未提交的草稿" if has_draft else ""
        return f"查到 {count} 条模拟申请{extra}。请注明房源和时段，或打开看房日历分别核对。", None
    if has_draft:
        return f"{draft['unitId']} 只有待确认的草稿，尚未提交。", None
    current = view.get("booking") or {}
    key = "requestId" if current.get("requestId") else "id"
    item = matches_found[0] if matches_found else None
    same = item and current.get(key) and item.get(key) == current[key]
    if current and matches(current) and not same:
        return "暂时查不到原申请的最新状态，请在看房日历中核对。", None
    if item:
        label = f"{item['unitId']} {item['slot'][:16].replace('T', ' ')}"
        return f"{label}（北京时间）{booking_note({'booking': item})}", item if same else None
    if units or when != CalendarTime():
        return "你的看房日历中没有匹配该房源或时段的申请。", None
    return "你的看房日历中没有已提交的申请。", None


class ScopeMiddleware:
    def __init__(self, app, *, pool, source, sink):
        self.app, self.pool, self.source = app, pool, source
        self.sink = sink

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(PREFIX):
            return await self.app(scope, receive, send)
        if self.source not in {"demo", PROFILE} and scope["path"] != PREFIX + "/health":
            return await JSONResponse(
                {"detail": "正式数据源暂时无法核验，未使用任何模拟数据。"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
        request = Request(scope)
        if request.headers.get("x-rent-source", self.source) != self.source:
            return await JSONResponse(
                {"detail": "助手数据源不匹配，已停止请求。"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
        origin = request.headers.get("origin")
        try:
            bad_origin = bool(
                origin
                and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()
            )
        except ValueError:
            bad_origin = True
        if request.method != "GET" and (
            request.headers.get("sec-fetch-site") == "cross-site" or bad_origin
        ):
            return await JSONResponse(
                {"detail": "请从本站操作。"}, status_code=403, headers={"Cache-Control": "no-store"}
            )(scope, receive, send)
        profile = request.cookies.get("ra_profile")
        subject = PROFILES.get(profile, "无效") if profile is not None else None
        client = None
        trace_id = "-"
        started = time.monotonic()
        if self.source == PROFILE and scope["path"] != PREFIX + "/health":
            try:
                if request.app.state.contract_transport:
                    # Historical upstream contract tests have an injected in-memory HTTP stub.
                    client = EnjoyRent(
                        request.app.state.http, request.headers.get("authorization", "")
                    )
                    request.state.platform_owner = await client.authenticate()
                else:
                    owner, assertion, trace_id = delegation.verify(request)
                    client = EnjoyRent(
                        request.app.state.http, assertion, delegated=True, verified_owner=owner
                    )
                    client.rpc = getattr(request.app.state, "tool_rpc", None)
                    request.state.platform_owner = owner
            except HTTPException as exc:
                return await JSONResponse(
                    {"detail": exc.detail},
                    status_code=exc.status_code,
                    headers={"Cache-Control": "no-store"},
                )(scope, receive, send)
            subject = PROFILE
        trace_context = delegation.request_id.set(trace_id)
        platform_context = live.set(client)
        token = active_profile.set(subject)
        transport = client_session.set(self.pool)
        path = scope["path"][len(PREFIX) :]
        label = next(
            (name for pattern, name in BOOKING_ENDPOINTS if re.fullmatch(pattern, path)), None
        )
        trace = RunTrace(uuid4().hex, cloud.Usage("booking"), transport="http") if label else None
        steps = booking_steps.set(trace.steps) if trace else None
        http_status = 500

        async def safe_send(message):
            nonlocal http_status
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                http_status = message["status"]
                if trace:
                    headers.append((b"x-run-id", trace.run_id.encode("ascii")))
                if not any(name.lower() == b"cache-control" for name, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
            await send(message)

        try:
            await self.app(scope, receive, safe_send)
        finally:
            if trace_id != "-":
                delegation.logger.info(
                    "request=%s agentMs=%.2f status=%s callbacks=%d meCalls=0",
                    trace_id,
                    1000 * (time.monotonic() - started),
                    http_status,
                    client.calls,
                )
            delegation.request_id.reset(trace_context)
            live.reset(platform_context)
            client_session.reset(transport)
            active_profile.reset(token)
            if trace:
                booking_steps.reset(steps)
                report = trace.public("completed" if 200 <= http_status < 300 else "failed")
                report["steps"].insert(0, {"name": label, "ms": report["ms"]})
                self.sink.record(
                    {**report, "booking": True, "httpStatus": http_status}, trace.usage
                )


def create_app(
    path: Path | str | None = None,
    *,
    clock=None,
    trace_client=None,
    provider=None,
    workflow=None,
    platform_transport: httpx.AsyncBaseTransport | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    source = os.getenv("RENT_SOURCE", "demo")
    integrated = source == PROFILE
    root = Path(os.getenv("RENT_RUNTIME", str(ROOT / "runtime")))
    db_path = path or os.getenv("RENT_MYSQL_URL") or (root / "demo.sqlite3")
    if integrated:
        url = platform_url()
        if os.getenv("RENT_PARSER", "local") != "local" or os.getenv("RENT_AMAP_ACTIVE") == "1":
            raise ValueError(
                "站内模式禁止启用独立演示解析器与直连地图，请使用受控的聊天模型和平台通勤接口"
            )
        root = root / ("enjoyrent-" + hashlib.sha256(url.encode()).hexdigest()[:12])
        postgres = os.getenv("RENT_AGENT_POSTGRES_URL")
        if postgres is not None and not postgres.startswith("postgresql://"):
            raise ValueError("RENT_AGENT_POSTGRES_URL 必须为 PostgreSQL 连接。")
        db_path = path or postgres or (root / "assistant.sqlite3")
    if path is not None and "://" not in str(path):
        root = Path(path).parent
    mysql = str(db_path) if str(db_path).startswith("mysql") else None
    store = DemoStore(db_path)
    workflow = workflow or graph.agent
    offline_test = path is not None and not mysql
    mode = (
        "platform"
        if integrated
        else os.getenv("RENT_MCP", "inprocess" if offline_test else "stdio")
    )
    if mode not in ({"platform"} if integrated else {"inprocess", "stdio"}):
        raise ValueError("Invalid RENT_MCP transport")
    pool = StdioPool() if mode == "stdio" else None
    redis = TransientCache(None if integrated else os.getenv("RENT_REDIS_URL"))
    contract = isinstance(platform_transport, httpx.MockTransport) and path is not None
    use_cloud = not contract and os.getenv("RENT_VECTORS", "offline") == "cloud"
    # The standalone demo also has a local lexical reranker.
    rerank = (not integrated or use_cloud) and os.getenv(
        "RENT_RERANK", "0" if integrated else "1"
    ) == "1"
    if integrated:
        index = Retriever(scope=PROFILE) if contract else None
    else:
        index = Retriever(
            path=root / "index",
            cloud=cloud if use_cloud else None,
            mysql_url=mysql,
            milvus=os.getenv("RENT_MILVUS") == "1",
            rerank=rerank,
        )
    sink = TraceSink(root / "traces.jsonl", trace_client)
    from .agents.runtime import TurnPolicy

    policy = TurnPolicy.environment(integrated)
    slots = asyncio.Semaphore(policy.base.slots)
    # At most one extension per waiting stream, only after real progress.
    queued_streams: dict[asyncio.Timeout, float] = {}
    secure = os.getenv("RENT_SECURE_COOKIE") == "1"

    @asynccontextmanager
    async def lifespan(app):
        if store.dialect == "postgresql":
            await asyncio.to_thread(store.open_pool)
        try:
            async with services(app):
                yield
        finally:
            if store.dialect == "postgresql":
                await asyncio.to_thread(store.close_pool)

    @asynccontextmanager
    async def services(app):
        nonlocal index
        if integrated:
            async with AsyncExitStack() as cleanup:
                cleanup.push_async_callback(redis.close)
                provider = None
                app.state.chat = None
                if policy.base.describe()["enabled"]:
                    from .agents.model import Qwen

                    app.state.chat = Qwen()
                    cleanup.push_async_callback(app.state.chat.close)
                if not contract:
                    app.state.tool_rpc = None
                    if os.getenv("RENT_RPC_ENDPOINTS") or os.getenv("RENT_RPC_DISCOVERY"):
                        from .tool_rpc import ToolChannel

                        app.state.tool_rpc = ToolChannel.from_env()
                        cleanup.push_async_callback(app.state.tool_rpc.close)
                    backend = os.getenv("RENT_PLATFORM_VECTORS", "milvus")
                    if os.getenv("RENT_ENV") not in ("dev", "test", "exercise", "bench", "prod"):
                        raise ValueError("正式接入需要明确环境")
                    percent = int(os.getenv("RENT_PGVECTOR_PERCENT", "100"))
                    if percent not in (5, 25, 100) or (percent != 100 and backend != "pgvector"):
                        raise ValueError("仅 pgvector 支持灰度比例 5、25、100。")
                    projection = None
                    if backend in {"milvus", "shadow"} or percent < 100:
                        if os.getenv("RENT_MILVUS", "1") != "1":
                            raise ValueError("所选检索模式需要 Milvus Standalone")
                        projection = Projection(
                            os.getenv("RENT_INDEX_DIR", root / "index"), Connection.load()
                        )
                    search_policy = os.getenv("RENT_SEARCH_POLICY", "standard")
                    if search_policy not in ("standard", "approved-cloud-v1"):
                        raise ValueError("Invalid retrieval policy")
                    strict_search = search_policy == "approved-cloud-v1"
                    if strict_search and (
                        policy.base.flow != "supervised"
                        or not use_cloud
                        or not rerank
                        or backend != "pgvector"
                        or percent != 100
                        or os.getenv("RENT_INDEX_DOCUMENTS") == "1"
                    ):
                        raise ValueError("Incomplete online cloud search configuration")
                    if backend == "catalog" and (
                        policy.base.flow != "supervised"
                        or use_cloud
                        or os.getenv("RENT_RERANK", "0") != "0"
                    ):
                        raise ValueError("Catalog search requires offline supervised retrieval")
                    if use_cloud:
                        provider = cloud.SearchClient()
                        cleanup.push_async_callback(provider.close)
                    index = PlatformRetriever(
                        projection,
                        backend=backend,
                        pgvector_percent=percent,
                        cloud_only=strict_search,
                        embedder=provider,
                        ranker=provider if rerank else None,
                        concurrency=int(os.getenv("RENT_VECTOR_CONCURRENCY", "4")),
                    )
                    index.configure()
                    app.state.index = index
                cleanup.push_async_callback(index.close)
                await asyncio.to_thread(store.initialize)
                cleanup.push_async_callback(sink.close)
                await sink.start()
                async with httpx.AsyncClient(
                    base_url=url,
                    trust_env=False,
                    timeout=6,
                    follow_redirects=False,
                    transport=platform_transport,
                ) as client:
                    app.state.http = client
                    app.state.index_info = (
                        {"source": PROFILE, "refresh": "contract-fixture"}
                        if contract
                        else index.info()
                    )
                    if not contract and app.state.tool_rpc is not None:
                        await app.state.tool_rpc.prepare()
                    yield
            return
        if source != "demo":
            yield
            return
        stop = asyncio.Event()
        worker = None
        try:
            await asyncio.to_thread(store.initialize)
            await redis.start()
            await sink.start()
            if pool:
                await pool.start()
            changes = list_unit_changes()
            records = changes["items"]
            while changes["next"] is not None:
                changes = list_unit_changes(changes["next"])
                records.extend(changes["items"])
            app.state.index_info = await index.start(records)
            worker = asyncio.create_task(recovery_worker(app, stop))
            yield
        finally:
            stop.set()
            if worker:
                await asyncio.gather(worker, return_exceptions=True)
            if pool:
                await pool.close()
            await sink.close()
            await redis.close()
            await index.close()

    app = FastAPI(
        title="享租客 · AI 找房" if integrated else "RentAgent · 杭州模拟找房助手",
        version="1.0.0",
        lifespan=lifespan,
        description="登录享租客后使用，库存与预约由享租客核验。"
        if integrated
        else "房源和申请为模拟数据，路线默认使用样本。申请由用户在当前会话中确认。",
    )
    app.state.store, app.state.index, app.state.pool = store, index, pool
    app.state.cache, app.state.traces = redis, sink
    app.state.source = source
    app.state.contract_transport = contract
    app.add_middleware(ScopeMiddleware, pool=pool, source=source, sink=sink)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # FastAPI's default validation error echoes invalid inputs, including credentials.
        return JSONResponse({"detail": "请检查请求参数、会话版本和输入格式。"}, status_code=422)

    @app.exception_handler(sqlite3.DatabaseError)
    @app.exception_handler(pymysql.MySQLError)
    async def database_unavailable(request, exc):
        return JSONResponse({"detail": "暂时无法核验持久化状态，请稍后重试。"}, status_code=503)

    if store.dialect == "postgresql":
        import psycopg

        app.add_exception_handler(psycopg.Error, database_unavailable)

    @app.get(PREFIX + "/health", responses=contracts.responses(contracts.Health))
    async def health():
        if source not in {"demo", PROFILE}:
            return JSONResponse(
                {
                    "service": "RentAgent",
                    "mode": "unavailable",
                    "detail": "正式数据源暂时无法核验。",
                },
                status_code=503,
            )
        enabled = os.getenv("RENT_PARSER") == "qwen" and bool(os.getenv("DASHSCOPE_API_KEY"))

        def ready():
            with store.transaction() as db:
                db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()

        try:
            await asyncio.wait_for(asyncio.to_thread(ready), 2)
        except TimeoutError:
            return JSONResponse(
                {
                    "service": "RentAgent",
                    "mode": "unavailable",
                    "detail": "暂时无法核验持久化状态。",
                },
                status_code=503,
            )
        # A quiet system must observe Redis recovery even before the next search.
        await redis.start()
        settings = await policy.snapshot()
        if settings is None:
            return JSONResponse(
                {"service": "RentAgent", "mode": "unavailable", "detail": "助手开关配置无效。"},
                status_code=503,
            )
        return {
            "service": "RentAgent",
            "mode": source,
            "parser": "qwen" if enabled else "local",
            "storage": store.dialect,
            "cache": "redis" if redis.available else "local",
            "mcp": mode if not pool or pool.ready.is_set() else "reconnecting",
            **({"orchestration": settings.describe()} if integrated else {}),
            "routes": ("amap" if "route" in settings.describe()["roles"] else "unavailable")
            if integrated
            else "amap"
            if route_provider.enabled()
            else "sample",
            "vectors": "cloud" if use_cloud else "offline",
            "index": dict(
                index.info(),
                environment=os.getenv("RENT_ENV"),
                jointRead=settings.flow == "supervised"
                and settings.joint_read
                and index.backend == "pgvector"
                and not index.cloud_only,
            )
            if integrated and not contract
            else getattr(app.state, "index_info", {}),
            "appSha256": APP_SHA256,
            "langfuse": bool(sink.client),
        }

    @app.get(PREFIX + "/rules/{rule_id}", responses=contracts.responses(contracts.Rule))
    async def rule(rule_id: str, version: int | None = None):
        if integrated:
            if rule_id == "ER-BOOKING" and version in (None, 1):
                return (await live.get().rule("预约规则"))["citations"][0]
            raise HTTPException(404, "没有找到适用的有效版本。")
        result = active_rules().get(rule_id)
        if not result or (version is not None and result["version"] != version):
            raise HTTPException(404, "没有找到适用的有效版本。")
        return {k: v for k, v in result.items() if k != "topics"}

    @app.post(
        PREFIX + "/profiles/activate",
        responses=contracts.responses(Start),
        include_in_schema=not integrated,
    )
    def activate(body: Start, request: Request, response: Response, ra_device: str = Cookie("")):
        if integrated:
            raise HTTPException(403, "请通过享租客切换账号。")
        body.profile = body.profile or "甲"
        key = "ra_tenant_a" if body.profile == "甲" else "ra_tenant_b"
        saved = request.cookies.get(key, "")
        if not saved and not request.cookies.get("ra_profile") and body.profile == "甲":
            saved = ra_device
        owner = set_device(response, saved, profile=body.profile, secure=secure)
        response.set_cookie(
            key,
            owner,
            httponly=True,
            secure=secure,
            samesite="strict",
            max_age=604800,
            path=PREFIX + "/profiles",
        )
        return {"profile": body.profile}

    @app.post(PREFIX + "/sessions", responses=contracts.responses(contracts.SessionView))
    def start(body: Start, response: Response, owner: str = Depends(request_owner)):
        if integrated:
            if body.profile:
                raise HTTPException(403, "不能指定模拟租客。")
            return store.new(owner, PROFILE)
        person = body.profile or "甲"
        require_active(person)
        return store.new(set_device(response, owner, secure=secure), person)

    @app.get(PREFIX + "/sessions", responses=contracts.responses(contracts.History))
    def history(
        q: str = Query("", max_length=100),
        offset: int = Query(0, ge=0),
        limit: int = Query(40, ge=1, le=100),
        owner: str = Depends(request_owner),
    ):
        return store.history(owner, active_profile.get() or "甲", q, offset, limit)

    # A local signal closes the provider socket immediately. The DB lease is
    # the cross-worker commit fence even if the original HTTP client disappeared.
    stops: dict[tuple[str, str, str, str], asyncio.Event] = {}

    @app.get(PREFIX + "/sessions/{sid}", responses=contracts.responses(contracts.SessionView))
    def get(sid: str, pending: UUID | None = None, ra_device: str = Depends(request_owner)):
        with store.transaction() as db:
            view = public_view(store.read(db, ra_device, sid))
            if pending is not None:
                lease = db.execute(
                    "SELECT expires_at FROM active_runs WHERE sid=? AND msgid=?",
                    (sid, str(pending)),
                ).fetchone()
                view["pendingRun"] = bool(lease and lease["expires_at"] > time.time())
            return view

    @app.post(
        PREFIX + "/sessions/{sid}/runs/stop",
        responses=contracts.responses(contracts.StopReceipt),
    )
    async def stop_turn(sid: str, body: Stop, owner: str = Depends(request_owner)):
        loop = asyncio.get_running_loop()
        key = (owner, sid, str(body.clientMessageId), body.runId)

        def notify():
            if signal := stops.get(key):
                signal.set()

        def revoke():
            with store.transaction() as db:
                store.read(db, owner, sid)
                stopped = (
                    db.execute(
                        "DELETE FROM active_runs WHERE sid=? AND msgid=? AND run_id=?",
                        (sid, str(body.clientMessageId), body.runId),
                    ).rowcount
                    == 1
                )
            # The caller can disconnect while the transaction is committing.
            # Dispatch from the thread that knows the durable outcome, but
            # touch the event and registry only on the owner's event loop.
            if stopped and not loop.is_closed():
                loop.call_soon_threadsafe(notify)
            return stopped

        stopped = await asyncio.to_thread(revoke)
        return {"stopped": stopped}

    @app.post(PREFIX + "/sessions/{sid}/check", responses=contracts.responses(contracts.PublicUnit))
    async def verify_card(sid: str, body: Reference, owner: str = Depends(request_owner)):
        with store.transaction() as db:
            snapshot = store.read(db, owner, sid)
            unit = card(snapshot, body.messageId, body.unitId)
        if integrated:
            await live.get().recheck([unit])
        else:
            latest = graph.UNITS.get(unit["unitId"])
            if (
                not latest
                or latest["availability"] != "AVAILABLE"
                or latest["revision"] != unit["revision"]
                or latest["monthlyRentFen"] != unit["monthlyRentFen"]
            ):
                raise HTTPException(409, "房源已下架、出租或调价，请重新搜索。")
        return unit

    @app.post(
        PREFIX + "/sessions/{sid}/runs",
        response_class=StreamingResponse,
        responses=contracts.responses(),
    )
    async def run(
        sid: str, body: Run | StopCommand, request: Request, ra_device: str = Depends(request_owner)
    ):
        if isinstance(body, StopCommand):
            return JSONResponse(await stop_turn(sid, body, ra_device))
        entered = time.monotonic()
        # A turn captures one immutable policy. A malformed live switch must not
        # silently substitute the legacy graph or change in-flight permissions.
        eligible = integrated and policy.base.enabled(ra_device)
        settings = await policy.snapshot() if eligible else policy.base
        policy_ready = time.monotonic()
        supervised = bool(eligible and (settings is None or settings.enabled(ra_device)))
        # A live EnjoyRent deployment cannot enter the standalone rule graph.
        # Archived offline HTTP contracts inject an in-memory platform, with no real traffic.
        standalone = not integrated or (contract and policy.base.flow == "legacy")
        if not supervised and not standalone:
            raise HTTPException(403, "当前账号没有启用模型助手，未改用其他方式处理。")
        if body.readScope == "housing":
            if not supervised or settings is None or not settings.streaming:
                raise HTTPException(403, "此模式不能保证仅查房源。")
            settings = settings.housing()
        deadline = min(entered + 25, getattr(request.state, "delegate_until", entered + 25))
        msg = str(body.clientMessageId)
        run_id = uuid4().hex
        if integrated:
            delegation.logger.info("request=%s runId=%s", delegation.request_id.get(), run_id)

        def begin():
            with store.transaction() as db:
                snapshot = store.read(db, ra_device, sid)
                # The session is locked. A rejected version, policy or card
                # rolls back this claim before any external read or response.
                duplicate = store.claim(db, sid, msg, body.text, run_id)
                top = snapshot["units"][:3]
                selected = [u for u in top if u["unitId"] in body.displayedIds]
                if not duplicate:
                    if body.cardRefs:
                        if (
                            body.displayedIds
                            or body.version is None
                            or body.listVersion is None
                            or len({ref.unitId for ref in body.cardRefs}) != len(body.cardRefs)
                        ):
                            raise HTTPException(409, "请重新选择不同房源。")
                        selected = [
                            card(snapshot, ref.messageId, ref.unitId) for ref in body.cardRefs
                        ]
                    if (
                        (body.version is not None and snapshot["version"] != body.version)
                        or (
                            body.listVersion is not None
                            and snapshot["listVersion"] != body.listVersion
                        )
                        or (not body.cardRefs and len(selected) != len(body.displayedIds))
                    ):
                        raise HTTPException(409, "列表已更新，请刷新后再试。")
                    if (
                        body.version is None
                        and body.listVersion is None
                        and standalone
                        and (body.displayedIds or graph.requires_list_version(body.text))
                    ):
                        raise HTTPException(409, "请刷新列表后再选择具体房源。")
                    if (
                        supervised
                        and (snapshot.get("focus") or top)
                        and (body.version is None or body.listVersion is None)
                    ):
                        raise HTTPException(409, "请刷新会话和房源列表后再试。")
                    if settings is None:
                        raise HTTPException(503, "助手开关暂时无法核验，原会话已保留。")
                elif msg != snapshot.get("lastMessageId"):
                    duplicate = "sync"
                prefs = store.preferences(db, ra_device + snapshot["profile"])
                if body.readScope == "housing":
                    guard_housing(snapshot, prefs)
                return snapshot, selected or snapshot.get("focus", top), duplicate, prefs

        committed = released = False

        def release():
            nonlocal released
            if not committed and not released:
                with store.transaction() as db:
                    store.release(db, sid, run_id)
                released = True

        # Cancelling to_thread does not stop its DB transaction. Wait for it to
        # settle before releasing this run's lease, even before a response exists.
        beginning = asyncio.create_task(asyncio.to_thread(begin))
        try:
            snapshot, selected, duplicate, prefs = await asyncio.shield(beginning)
            lease_ready = time.monotonic()
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await asyncio.gather(beginning, return_exceptions=True)
                await asyncio.to_thread(release)
            raise
        # The replay is a new event stream. Its sole event must not collide
        # with seq=1 of the original run; the view retains that run's ID.
        events = Events(run_id, body.streamFormat)
        latest_booking = None

        def calendar():
            with store.transaction() as db:
                view = store.read(db, ra_device, sid)
                return app.state.booking.provider.get_my_calendar(db, ra_device + view["profile"])

        def commit(result, summary):
            with store.transaction() as db:
                with store.edit_turn(db, ra_device, sid) as view:
                    if view["version"] != snapshot["version"]:
                        raise HTTPException(409, "会话已更新，请刷新后再试。")
                    action = result["action"]
                    if latest_booking and (action == "status" or supervised):
                        if integrated:
                            from .booking.platform import reconcile_in_turn

                            reconcile_in_turn(db, view, ra_device, latest_booking)
                        view["booking"] = latest_booking
                        result["showReceipt"] = integrated
                        op = view.get("bookingOperation") or {}
                        if op.get("requestId") and op["requestId"] == latest_booking.get(
                            "requestId"
                        ):
                            op.update(booking=latest_booking, message=result["answer"])
                    if action.startswith("search"):
                        if integrated:
                            # A supervised comparison can finish a "more" turn.
                            # Preserve exclusion history for the next page.
                            continuing = action == "search_more" or (
                                action == "search_compare" and result.get("continuing") is True
                            )
                            seen = result.get("seen_ids", []) if continuing else []
                            view["seenIds"] = list(
                                dict.fromkeys(
                                    seen
                                    + (
                                        result.get("examinedIds")
                                        or [u["unitId"] for u in result["units"][:3]]
                                    )
                                )
                            )
                        view.update(
                            filters=result["filters"],
                            units=result["units"],
                            routeMemo=result.get("route_memo", {}),
                            draft=None,
                            listVersion=view["listVersion"] + 1,
                        )
                    if action == "search_slots" and result["units"]:
                        action = "slots/" + result["units"][0]["unitId"]
                    if (
                        action.startswith("slots/")
                        # In the live supervisor a window read is a query only,
                        # whether asked alone or together with another task.
                        # A new list or an explicit new preview still supersedes
                        # a WAITING draft through the existing booking protocol.
                        and not (supervised and settings.streaming)
                        and (view.get("draft") or {}).get("unitId") != action[6:]
                    ):
                        view["draft"] = None
                    user = ra_device + view["profile"]
                    # Like PUT /preferences, a saved default applies on the next session.
                    # Changing current filters here would mislabel already verified units.
                    for key, value in result.get("remember", {}).items():
                        store.put_preference(
                            db,
                            user,
                            key,
                            value,
                            prefs.get(key, {}).get("version", 0),
                            preferred=key in result.get("preferred", []),
                        )
                    for key in result.get("forget", []):
                        store.delete_preference(db, user, key, prefs[key]["version"])
                    view["parser"] = result.get("parser", view["parser"])
                    view["lastRun"] = summary
                    # A client that missed the last SSE frame can recover the visible
                    # comparison or slot picker from the exact committed turn.
                    view["lastAction"] = action
                    view["lastMessageId"] = msg
                    view["actions"] = [*view.get("actions", [])[-2:], action.split("/")[0]]
                    if supervised:
                        from .agents.adapter import remember

                        remember(view, result)
                    elif action.startswith("search"):
                        view.pop("assistantContext", None)
                    append_turn(view, msg, run_id, body.text, result)
                    store.finish(db, sid, msg, body.text, run_id, action)
                return public_view(view), action

        async def stream():
            nonlocal committed, latest_booking
            if duplicate:
                yield events.make("completed", view=public_view(snapshot), action=duplicate)
                return
            acquired, status = False, "failed"
            failure = None
            incremental = supervised and settings.streaming and body.streamFormat == "live"
            published = []
            stop_key = (ra_device, sid, msg, run_id)
            stop_signal = asyncio.Event()
            if incremental:
                stops[stop_key] = stop_signal
            from .cloud_stream import mark

            with cloud.collect_usage(run_id) as usage:
                trace = RunTrace(
                    run_id, usage, transport=mode, cache_scope=redis.key("session", sid)
                )
                token = current_run.set(trace)
                ix = graph.retriever.set(index)
                tmp = graph.cache.set(redis)
                lag = LoopDelay(trace.stages) if supervised else None
                if body.readScope == "housing":
                    trace.stages["housingOnly"] = 1
                try:
                    if not await redis.allow(
                        ra_device + snapshot["profile"], int(os.getenv("RENT_RATE_LIMIT", "60"))
                    ):
                        raise HTTPException(429, "请求过于频繁，请稍后重试。")
                    trace.stages.update(
                        policyMs=round(1000 * (policy_ready - entered), 2),
                        admissionMs=round(1000 * (lease_ready - policy_ready), 2),
                        firstProgressMs=round(1000 * (time.monotonic() - entered), 2),
                    )
                    yield events.make("progress", message="正在整理找房条件")
                    note = ""
                    if standalone and integrated and graph.is_booking_status(body.text):
                        from .booking.platform import status_note

                        note, latest_booking = await status_note(snapshot)
                    elif not integrated and graph.is_booking_status(body.text):
                        started = time.perf_counter()
                        try:
                            records = await asyncio.wait_for(asyncio.to_thread(calendar), 4)
                            note, latest_booking = calendar_note(
                                snapshot, records, body.text, app.state.booking.provider.clock()
                            )
                        except (TimeoutError, ConnectionError):
                            trace.issue("calendar_unavailable")
                            note = "暂时无法核验本人申请的最新状态，请稍后打开看房日历重试。"
                        trace.steps.append(
                            {
                                "name": "查询本人看房日历",
                                "ms": round(1000 * (time.perf_counter() - started), 2),
                            }
                        )
                    inputs = {
                        "text": redacted(body.text),
                        "filters": snapshot["filters"],
                        "units": snapshot["units"],
                        "displayed": selected,
                        "seen_ids": snapshot.get(
                            "seenIds", [u["unitId"] for u in snapshot["units"][:3]]
                        ),
                        "explicit_selection": bool(body.cardRefs or body.displayedIds),
                        "protected_search": integrated
                        and not supervised
                        and any(
                            (snapshot.get("assistantContext") or {}).get(key)
                            for key in ("commute", "interests", "pendingRoute", "pendingAmount")
                        ),
                        "route_memo": snapshot.get("routeMemo", {}),
                        "context": prompt_context(snapshot),
                        "preferences": prefs,
                        "booking_status": note,
                    }
                    if supervised:
                        from .agents.adapter import attach_references

                        attach_references(inputs, snapshot, body.cardRefs)
                        mem = snapshot.get("assistantContext", {})
                        focus = (mem.get("pendingRoute") or mem.get("commute") or {}).get(
                            "focus", {}
                        )
                        if focus.get("messageId") and not body.cardRefs:
                            inputs["stored_focus"] = card(
                                snapshot, focus["messageId"], focus["unitId"]
                            )
                    result = dict(inputs)
                    queued = time.monotonic()
                    slot_start = queued

                    async def acquire_slot():
                        nonlocal acquired, slot_start
                        await slots.acquire()
                        # Record acquisition here, before racing cancellation can resume
                        # the consumer and reach its outer finally.
                        acquired = True
                        slot_start = time.monotonic()

                    limit = max(0.0, min(1.2, deadline - queued - 3))
                    timeout = asyncio.timeout(min(0.6, limit) if supervised else 5)
                    try:
                        async with timeout:
                            if supervised and settings.streaming and limit > 0.6:
                                queued_streams[timeout] = asyncio.get_running_loop().time() + limit
                            await _before_commit(
                                acquire_slot(), stop_signal if incremental else None
                            )
                    except TimeoutError:
                        raise QueueExpired from None
                    finally:
                        queued_streams.pop(timeout, None)
                        trace.stages["queueMs"] = round(1000 * (time.monotonic() - queued), 2)
                    last = start_graph = time.perf_counter()
                    async with asyncio.timeout(
                        max(0, deadline - time.monotonic() - 3) if supervised else 28
                    ):
                        if supervised:
                            from .agents.adapter import updates

                            live.get().check_retry_until = deadline - 3
                            live.get().allow_joint_read = settings.joint_read
                            stream_updates = updates(
                                inputs,
                                snapshot,
                                app.state.chat,
                                settings,
                                deadline - 3,
                                **({"stop": stop_signal} if incremental else {}),
                            )
                            try:
                                async for change in stream_updates:
                                    if stop_signal.is_set():
                                        raise HTTPException(409, "已停止生成。")
                                    if "progress" in change:
                                        yield events.make(
                                            "progress", message=change["progress"], plan=trace.plan
                                        )
                                    elif "preview" in change:
                                        if incremental:
                                            mark("preview")
                                            yield events.make(
                                                "preview",
                                                units=change["preview"],
                                                readOnly=True,
                                                clientMessageId=msg,
                                                version=snapshot["version"],
                                                listVersion=snapshot["listVersion"] + 1,
                                            )
                                    elif "answer_delta" in change:
                                        if incremental:
                                            mark("textSent")
                                            published.append(change["answer_delta"])
                                            yield events.make(
                                                "answer_delta",
                                                text=change["answer_delta"],
                                                version=snapshot["version"],
                                                listVersion=snapshot["listVersion"],
                                                clientMessageId=msg,
                                            )
                                    else:
                                        result.update(change["final"])
                                        latest_booking = result.pop("latest_booking", None)
                            finally:
                                await stream_updates.aclose()
                        elif standalone:
                            async for changes in workflow.astream(inputs, stream_mode="updates"):
                                for node, patch in changes.items():
                                    if patch:
                                        result.update(patch)
                                    now = time.perf_counter()
                                    if node in NODE_LABELS:
                                        trace.steps.append(
                                            {
                                                "name": NODE_LABELS[node],
                                                "ms": round((now - last) * 1000, 2),
                                            }
                                        )
                                    last = now
                                    if node == "plan":
                                        trace.plan = result["plan"]
                                        yield events.make(
                                            "progress", message=trace.plan[0], plan=trace.plan
                                        )
                                    elif node == "retrieve":
                                        yield events.make(
                                            "progress",
                                            message=f"找到 {len(result['candidates'])} 个候选，正在核验可租状态",
                                        )
                                    elif (
                                        node == "verify" and graph.needs_route(result) == "commute"
                                    ):
                                        yield events.make("progress", message="正在核对通勤路线")
                                    elif node == "collect" and result["replan"]:
                                        yield events.make("progress", message="正在补查其他候选")
                    trace.stages["workflowMs"] = round(
                        1000 * (time.perf_counter() - start_graph), 2
                    )
                    if published and "".join(published) != result["answer"]:
                        raise ConnectionError("Uncommitted stream mismatch")
                    if supervised and settings.streaming:
                        from .agents.response_evidence import verified_cards

                        cards = verified_cards(result)
                        if cards:
                            async with asyncio.timeout(max(0, deadline - time.monotonic() - 0.4)):
                                await _before_commit(
                                    live.get().recheck(
                                        cards, check_origins=bool(result.get("commuteState"))
                                    ),
                                    stop_signal if incremental else None,
                                )
                        mark("rechecked")
                    elif integrated and not result.get("clarify"):
                        if result["action"] == "compare":
                            pair = result.get("comparison", [])
                            if supervised and result.get("commuteState"):
                                await live.get().recheck(pair, check_origins=True)
                            else:
                                await live.get().recheck(pair)
                        elif result["action"].startswith("slots/"):
                            await live.get().recheck(
                                [u for u in selected if u["unitId"] == result["action"][6:]]
                            )
                        elif result["action"] == "explain" and result.get("explained"):
                            await live.get().recheck([result["explained"]])
                    if supervised and not settings.streaming and result.get("visit"):
                        await live.get().recheck([result["visit"]])
                    if stop_signal.is_set():
                        raise HTTPException(409, "已停止生成。")
                    if supervised and time.monotonic() >= deadline:
                        raise TimeoutError
                    if result.get("differences"):
                        trace.steps.append({"name": "核算面积与月租差额", "ms": 0})
                    trace.outcome(result)
                    if trace.evidence["pricesMatch"] is False:
                        trace.issue("inconsistent_price")
                        raise ConnectionError("Unverified price")
                    if lag:
                        lag.observe()
                    summary = trace.public("partial" if result.get("partial") else "completed")
                    saving = time.monotonic()
                    write = asyncio.create_task(asyncio.to_thread(commit, result, summary))
                    try:
                        view, action = await asyncio.shield(write)
                    except asyncio.CancelledError:
                        with anyio.CancelScope(shield=True):
                            await asyncio.gather(write, return_exceptions=True)
                            if not write.cancelled() and write.exception() is None:
                                committed, status = True, summary["status"]
                        raise
                    finally:
                        trace.stages["commitMs"] = round(1000 * (time.monotonic() - saving), 2)
                    committed, status = True, summary["status"]
                    # The workflow has no more model/tool I/O and the state is durable.
                    # A client reading the committed frames slowly must not occupy a worker.
                    trace.stages["slotHoldMs"] = round(1000 * (time.monotonic() - slot_start), 2)
                    slots.release()
                    acquired = False
                    # Never extend a stalled queue on errors, cancellations or a partial reply.
                    if status == "completed" and queued_streams:
                        now = asyncio.get_running_loop().time()
                        for waiter, cap in queued_streams.items():
                            if not waiter.expired() and now < waiter.when() < cap:
                                waiter.reschedule(cap)
                        queued_streams.clear()
                    if supervised and settings.streaming:
                        mark("committed")
                    if result.get("clarify") and not incremental:
                        yield events.make("clarification", text=result["answer"])
                    elif result["action"].startswith("search"):
                        yield events.make(
                            "candidates", units=view["units"][:3], listVersion=view["listVersion"]
                        )
                    comparison = result.get("comparison", [])
                    if (
                        action.endswith("compare")
                        and not result.get("clarify")
                        and len(comparison) == 2
                    ):
                        yield events.make(
                            "comparison", units=comparison, listVersion=view["listVersion"]
                        )
                    if result.get("citations"):
                        yield events.make("citations", citations=result["citations"])
                    if view.get("draft"):
                        yield events.make("approval_required", draft=view["draft"])
                    if result.get("transient"):
                        yield events.make(
                            "commute",
                            **result["transient"],
                            listVersion=view["listVersion"],
                            version=view["version"],
                            messageId=run_id,
                        )
                    if not published:
                        # Controlled/degraded and old clients receive one atomic post-commit message.
                        yield events.make(
                            "answer_delta",
                            text=result["answer"],
                            **(
                                {
                                    "clientMessageId": msg,
                                    "version": snapshot["version"],
                                    "listVersion": snapshot["listVersion"],
                                    "degraded": True,
                                }
                                if incremental
                                else {}
                            ),
                        )
                    # This frame is emitted only after commit. Transaction latency is not
                    # known while persisting lastRun. A replay reuses the stored view.
                    elapsed = {
                        **trace.stages,
                        "readyMs": round(1000 * (time.monotonic() - entered), 2),
                    }
                    if (
                        body.streamFormat in ("delta", "live")
                        and body.version == snapshot["version"]
                    ):
                        view = {**view, "messages": view["messages"][len(snapshot["messages"]) :]}
                        yield events.make(
                            "completed",
                            view=view,
                            action=action,
                            status=status,
                            baseVersion=snapshot["version"],
                            baseMessages=len(snapshot["messages"]),
                            timings=elapsed,
                        )
                    else:
                        yield events.make(
                            "completed", view=view, action=action, status=status, timings=elapsed
                        )
                except asyncio.CancelledError:
                    if not committed:
                        status = "cancelled"
                        trace.issue("client_cancelled")
                    raise
                except HTTPException as exc:
                    trace.issue(
                        "rate_limit"
                        if exc.status_code == 429
                        else "request_conflict"
                        if exc.status_code == 409
                        else "request_rejected"
                    )
                    reason = trace.failure_reason(exc.status_code)
                    detail = exc.detail
                    if reason in {
                        "duplicate_argument",
                        "invalid_call_count",
                        "invalid_choice_count",
                        "unexpected_argument",
                        "invalid_argument",
                        "malformed_arguments",
                        "invalid_call_envelope",
                        "incomplete_plan",
                        "incomplete_comparison",
                    }:
                        detail = (
                            "助手未能生成有效的操作参数，本轮没有保存结果。请重试或分开说明条件。"
                        )
                    failure = events.make(
                        "failed", message=detail, httpStatus=exc.status_code, reason=reason
                    )
                except QueueExpired:
                    trace.issue("queue_timeout")
                    failure = events.make(
                        "failed",
                        reason="queue_timeout",
                        message="当前请求较多，请稍后重试。本轮没有保存新结果。",
                    )
                except (TimeoutError, ConnectionError) as exc:
                    reason = "timeout" if isinstance(exc, TimeoutError) else "connection_error"
                    trace.issue(reason)
                    failure = events.make(
                        "failed", message="本轮暂时无法完成，请刷新会话后重试。", reason=reason
                    )
                except Exception:  # noqa: BLE001 - preserve the SSE error contract without emitting upstream details
                    trace.issue("run_error")
                    failure = events.make("failed", message="本轮未能完成，请恢复会话后重试。")
                finally:
                    stops.pop(stop_key, None)
                    if not committed and stop_signal.is_set():
                        trace.issue("client_cancelled")
                        status = "cancelled"
                    if acquired:
                        trace.stages["slotHoldMs"] = round(
                            1000 * (time.monotonic() - slot_start), 2
                        )
                        slots.release()
                    if lag:
                        lag.close()
                    trace.stages["endMs"] = round(1000 * (time.monotonic() - entered), 2)
                    sink.record(trace.public(status), usage)
                    current_run.reset(token)
                    graph.retriever.reset(ix)
                    graph.cache.reset(tmp)
            # A stalled downstream must not keep a failed turn pending. The
            # RunResponse cleanup is still the backstop for early disconnects.
            if failure is not None:
                with anyio.CancelScope(shield=True):
                    await asyncio.to_thread(release)
                yield failure

        return RunResponse(stream(), cleanup=None if duplicate else release)

    install_preferences(app, store, PREFIX)
    if integrated:
        from .booking.platform import install_platform_booking

        install_platform_booking(app, store, PREFIX)

        @app.get(PREFIX + "/capabilities", responses=contracts.responses(contracts.Capabilities))
        async def capabilities(owner: str = Depends(request_owner)):
            """Per-viewer UI hints only. Each turn repeats policy and identity checks."""
            if not policy.base.enabled(owner):
                return {"commute": False}
            settings = await policy.snapshot()
            if settings is None:
                raise HTTPException(503, "暂时无法核验可用功能。")
            return {
                "commute": settings.enabled(owner)
                and settings.allows("search")
                and settings.allows("route")
            }

        # Authentication runs before routing, so it is not inferred from FastAPI dependencies.
        spec = app.openapi()
        spec["components"]["securitySchemes"] = {
            "EnjoyRent": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
        }
        spec["security"] = [{"EnjoyRent": []}]
        spec["paths"][PREFIX + "/health"]["get"]["security"] = []
        spec["components"]["schemas"]["Start"]["properties"] = {}
        for path, methods in spec["paths"].items():
            if path != PREFIX + "/health":
                for operation in methods.values():
                    operation["responses"]["401"] = {
                        "description": "请登录享租客或刷新已过期的登录凭据",
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Problem"}}
                        },
                    }
    else:
        install_booking(app, store, PREFIX, clock=clock, provider=provider)
    dist = static_dir if static_dir is not None else ROOT / "web" / "dist"
    if not integrated and dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app


app = create_app()
