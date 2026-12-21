"""RentAgent API. Demo and authenticated EnjoyRent resources are explicitly separated."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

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


class Run(Body):
    text: str = Field(min_length=1, max_length=500)
    clientMessageId: UUID
    displayedIds: list[str] = Field(default_factory=list, max_length=2)
    cardRefs: list[Reference] = Field(default_factory=list, max_length=2)
    version: int | None = Field(default=None, ge=0, strict=True)
    listVersion: int | None = Field(default=None, ge=0, strict=True)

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


class Events:
    def __init__(self, run_id):
        self.run_id = run_id
        self.seq = 0

    def make(self, name: str, **data):
        self.seq += 1
        # v1's original top-level fields remain readable by the Windows client.
        packet = {**data, "runId": self.run_id, "seq": self.seq, "type": name, "data": data}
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
        if os.getenv("RENT_BUDGET_ID"):
            try:
                cloud.budget.check()
            except cloud.BudgetExceeded:
                return await JSONResponse({"code": "BUDGET_STOP"}, status_code=503)(
                    scope, receive, send
                )
            except cloud.CloudError:
                return await JSONResponse({"code": "LEDGER_UNAVAILABLE"}, status_code=503)(
                    scope, receive, send
                )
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
                    client = EnjoyRent(request.app.state.http, request.headers.get("authorization", ""))
                    request.state.platform_owner = await client.authenticate()
                else:
                    owner, assertion, trace_id = delegation.verify(request)
                    client = EnjoyRent(
                        request.app.state.http, assertion, delegated=True, verified_owner=owner
                    )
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
        except cloud.BudgetExceeded:
            if http_status == 200:
                # Stream already started. The terminal event is sent by the generator.
                raise
            return await JSONResponse({"code": "BUDGET_STOP"}, status_code=503)(
                scope, receive, send
            )
        finally:
            if trace_id != "-":
                delegation.logger.info(
                    "request=%s agentMs=%.2f status=%s callbacks=%d meCalls=0",
                    trace_id, 1000 * (time.monotonic() - started), http_status, client.calls,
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
            raise ValueError("享租客接入模式仅启用本地解析，不使用地图服务")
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
    use_cloud = not contract and os.getenv("RENT_VECTORS", "cloud" if integrated else "offline") == "cloud"
    rerank = not contract and os.getenv("RENT_RERANK", "1") == "1"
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
    slots = asyncio.Semaphore(2)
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
            if not contract:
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
                    projection = Projection(os.getenv("RENT_INDEX_DIR", root / "index"), Connection.load())
                if use_cloud or rerank:
                    cloud.budget.check()
                index = PlatformRetriever(
                    projection, backend=backend, pgvector_percent=percent,
                    embedder=cloud if use_cloud else None,
                    ranker=cloud if rerank else None,
                    concurrency=int(os.getenv("RENT_VECTOR_CONCURRENCY", "4")),
                )
                app.state.index = index
            await asyncio.to_thread(store.initialize)
            await sink.start()
            async with httpx.AsyncClient(
                base_url=url,
                trust_env=False,
                timeout=6,
                follow_redirects=False,
                transport=platform_transport,
            ) as client:
                app.state.http = client
                app.state.index_info = {"source": PROFILE, "refresh": "contract-fixture"} if contract else index.info()
                try:
                    yield
                finally:
                    await index.close()
                    await sink.close()
                    await redis.close()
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
        return {
            "service": "RentAgent",
            "mode": source,
            "parser": "qwen" if enabled else "local",
            "storage": store.dialect,
            "cache": "redis" if redis.available else "local",
            "mcp": mode if not pool or pool.ready.is_set() else "reconnecting",
            "routes": "unavailable"
            if integrated
            else "amap"
            if route_provider.enabled()
            else "sample",
            "vectors": "cloud" if use_cloud else "offline",
            "index": dict(index.info(), environment=os.getenv("RENT_ENV"), grant=cloud.grant_status())
            if integrated and not contract else getattr(app.state, "index_info", {}),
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

    @app.get(PREFIX + "/sessions/{sid}", responses=contracts.responses(contracts.SessionView))
    def get(sid: str, ra_device: str = Depends(request_owner)):
        with store.transaction() as db:
            return public_view(store.read(db, ra_device, sid))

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
    async def run(sid: str, body: Run, ra_device: str = Depends(request_owner)):
        msg = str(body.clientMessageId)
        run_id = uuid4().hex
        if integrated:
            delegation.logger.info("request=%s runId=%s", delegation.request_id.get(), run_id)

        def begin():
            with store.transaction() as db:
                snapshot = store.read(db, ra_device, sid)
                duplicate = store.repeat(db, sid, msg, body.text)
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
                        and (body.displayedIds or graph.requires_list_version(body.text))
                    ):
                        raise HTTPException(409, "请刷新列表后再选择具体房源。")
                    store.claim(db, sid, msg, body.text, run_id)
                elif msg != snapshot.get("lastMessageId"):
                    duplicate = "sync"
                prefs = store.preferences(db, ra_device + snapshot["profile"])
                return snapshot, selected or snapshot.get("focus", top), duplicate, prefs

        committed = False

        def release():
            if not committed:
                with store.transaction() as db:
                    store.release(db, sid, run_id)

        # Cancelling to_thread does not stop its DB transaction. Wait for it to
        # settle before releasing this run's lease, even before a response exists.
        beginning = asyncio.create_task(asyncio.to_thread(begin))
        try:
            snapshot, selected, duplicate, prefs = await asyncio.shield(beginning)
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await asyncio.gather(beginning, return_exceptions=True)
                await asyncio.to_thread(release)
            raise
        # The replay is a new event stream. Its sole event must not collide
        # with seq=1 of the original run; the view retains that run's ID.
        events = Events(run_id)
        latest_booking = None

        def calendar():
            with store.transaction() as db:
                view = store.read(db, ra_device, sid)
                return app.state.booking.provider.get_my_calendar(db, ra_device + view["profile"])

        def commit(result, summary):
            with store.transaction() as db:
                view = store.read(db, ra_device, sid)
                if view["version"] != snapshot["version"]:
                    raise HTTPException(409, "会话已更新，请刷新后再试。")
                action = result["action"]
                if action == "status" and latest_booking:
                    view["booking"] = latest_booking
                    result["showReceipt"] = integrated
                    op = view.get("bookingOperation") or {}
                    if op.get("requestId") and op["requestId"] == latest_booking.get("requestId"):
                        op.update(booking=latest_booking, message=result["answer"])
                if action.startswith("search"):
                    if integrated:
                        seen = result.get("seen_ids", []) if action == "search_more" else []
                        view["seenIds"] = seen + [u["unitId"] for u in result["units"][:3]]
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
                    and (view.get("draft") or {}).get("unitId") != action[6:]
                ):
                    view["draft"] = None
                user = ra_device + view["profile"]
                # Like PUT /preferences, a saved default applies on the next session.
                # Changing current filters here would mislabel already verified units.
                for key, value in result.get("remember", {}).items():
                    store.put_preference(db, user, key, value, prefs.get(key, {}).get("version", 0))
                for key in result.get("forget", []):
                    store.delete_preference(db, user, key, prefs[key]["version"])
                view["parser"] = result.get("parser", view["parser"])
                view["lastRun"] = summary
                # A client that missed the last SSE frame can recover the visible
                # comparison or slot picker from the exact committed turn.
                view["lastAction"] = action
                view["lastMessageId"] = msg
                view["actions"] = [*view.get("actions", [])[-2:], action.split("/")[0]]
                append_turn(view, msg, run_id, body.text, result)
                store.finish(db, sid, msg, body.text, run_id, action)
                store.save(db, view)
                return public_view(view), action

        async def stream():
            nonlocal committed, latest_booking
            if duplicate:
                yield events.make("completed", view=public_view(snapshot), action=duplicate)
                return
            acquired, status = False, "failed"
            with cloud.collect_usage(run_id) as usage:
                trace = RunTrace(
                    run_id, usage, transport=mode, cache_scope=redis.key("session", sid)
                )
                token = current_run.set(trace)
                ix = graph.retriever.set(index)
                tmp = graph.cache.set(redis)
                try:
                    if not await redis.allow(
                        ra_device + snapshot["profile"], int(os.getenv("RENT_RATE_LIMIT", "60"))
                    ):
                        raise HTTPException(429, "请求过于频繁，请稍后重试。")
                    yield events.make("progress", message="正在整理找房条件")
                    note = ""
                    if integrated and graph.is_booking_status(body.text):
                        from .booking.platform import status_note

                        note, latest_booking = await status_note(snapshot)
                    elif graph.is_booking_status(body.text):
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
                        "explicit_selection": bool(body.cardRefs),
                        "route_memo": snapshot.get("routeMemo", {}),
                        "context": prompt_context(snapshot),
                        "preferences": prefs,
                        "booking_status": note,
                    }
                    result = dict(inputs)
                    await asyncio.wait_for(slots.acquire(), 5)
                    acquired = True
                    last = time.perf_counter()
                    async with asyncio.timeout(28):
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
                                elif node == "verify" and graph.needs_route(result) == "commute":
                                    yield events.make("progress", message="正在核对通勤路线")
                                elif node == "collect" and result["replan"]:
                                    yield events.make("progress", message="正在补查其他候选")
                    if integrated and not result.get("clarify"):
                        if result["action"] == "compare":
                            await live.get().recheck(result.get("comparison", []))
                        elif result["action"].startswith("slots/"):
                            await live.get().recheck(
                                [u for u in selected if u["unitId"] == result["action"][6:]]
                            )
                        elif result["action"] == "explain" and result.get("explained"):
                            await live.get().recheck([result["explained"]])
                    trace.outcome(result)
                    if trace.evidence["pricesMatch"] is False:
                        trace.issue("inconsistent_price")
                        raise ConnectionError("Unverified price")
                    summary = trace.public("partial" if result.get("partial") else "completed")
                    view, action = await asyncio.to_thread(commit, result, summary)
                    committed, status = True, summary["status"]
                    if result.get("clarify"):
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
                    for i in range(0, len(result["answer"]), 18):
                        yield events.make("answer_delta", text=result["answer"][i : i + 18])
                    yield events.make("completed", view=view, action=action, status=status)
                except cloud.BudgetExceeded:
                    trace.issue("budget_stop")
                    yield events.make("failed", message="本次执行已因费用保护停止。", reason="BUDGET_STOP")
                    raise
                except HTTPException as exc:
                    trace.issue(
                        "rate_limit"
                        if exc.status_code == 429
                        else "request_conflict"
                        if exc.status_code == 409
                        else "request_rejected"
                    )
                    yield events.make("failed", message=exc.detail)
                except (TimeoutError, ConnectionError) as exc:
                    reason = "timeout" if isinstance(exc, TimeoutError) else "connection_error"
                    trace.issue(reason)
                    yield events.make(
                        "failed", message="本轮暂时无法完成，请刷新会话后重试。", reason=reason
                    )
                except Exception:  # noqa: BLE001 - preserve the SSE error contract without emitting upstream details
                    trace.issue("run_error")
                    yield events.make("failed", message="本轮未能完成，请恢复会话后重试。")
                finally:
                    if acquired:
                        slots.release()
                    sink.record(summary if committed else trace.public(status), usage)
                    current_run.reset(token)
                    graph.retriever.reset(ix)
                    graph.cache.reset(tmp)

        return RunResponse(stream(), cleanup=None if duplicate else release)

    install_preferences(app, store, PREFIX)
    if integrated:
        from .booking.platform import install_platform_booking

        install_platform_booking(app, store, PREFIX)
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
