"""Gateway-only, authenticated, bounded unary gRPC tools. No model-provided network targets."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import struct
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from contextvars import Context
from dataclasses import dataclass
from typing import Any

import grpc
from fastapi import HTTPException
from google.protobuf.json_format import ParseDict
from google.protobuf.message import Message

from .rpc_v1 import enjoy_pb2 as pb
from .rpc_v1.enjoy_pb2_grpc import AgentToolsStub

BASE = "/api/rent-assistant/"
OPERATIONS = {
    ("GET", "vector-context"): "context",
    ("GET", "window"): "window",
    ("POST", "candidates"): "candidates",
    ("POST", "vector-candidates"): "recall",
    ("POST", "units/check"): "check",
    ("POST", "destinations/resolve"): "resolve",
    ("POST", "commutes/estimate"): "estimate",
    ("POST", "preview"): "preview",
    ("POST", "bookings"): "confirm",
}
UUID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
UNAVAILABLE = "暂时无法核验享租客数据，请稍后重试。也可以返回享租客继续找房。"


def operation(path, body):
    if not path.startswith(BASE):
        return None
    relative = path[len(BASE) :]
    if body is None and relative.startswith("bookings/") and UUID.fullmatch(relative[9:]):
        return "lookup"
    return OPERATIONS.get(("GET" if body is None else "POST", relative))


def _encode(value):
    return value.SerializeToString(deterministic=True)


def _mac(key: bytes, method: str, proof: pb.ServiceProof, message: Message) -> bytes:
    signer = hmac.new(key, digestmod=hashlib.sha256)

    def part(data):
        signer.update(struct.pack(">I", len(data)))
        signer.update(data)

    part(("enjoy.v1.AgentTools/" + method).encode("ascii"))
    clean = pb.ServiceProof()
    clean.CopyFrom(proof)
    clean.ClearField("mac")
    part(_encode(clean))
    raw = type(message)()
    raw.CopyFrom(message)
    if isinstance(raw, pb.Challenge):
        part(_encode(raw))
    else:
        raw.ClearField("proof")
        if isinstance(raw, pb.ToolReply) and raw.HasField("recall"):
            pairs = sorted(raw.recall.keys.items())
            raw.recall.ClearField("keys")
            part(_encode(raw))
            for k, value in pairs:
                part(struct.pack(">q", k))
                part(value.encode("utf8"))
        else:
            part(_encode(raw))
    return signer.digest()


def _values(message):
    """Preserve int64 money as integers and explicit zero/false vs absent optional fields."""
    out = {}
    for field in message.DESCRIPTOR.fields:
        if field.has_presence and not message.HasField(field.name):
            continue
        item = getattr(message, field.name)
        if field.is_repeated:
            if field.message_type and field.message_type.GetOptions().map_entry:
                item = {str(k): v for k, v in item.items()}
            else:
                item = [_values(x) for x in item] if field.message_type else list(item)
        elif field.message_type:
            item = _values(item)
        out[field.json_name] = item
    if isinstance(message, pb.Recalled) and not out.pop("includesKeywords", False):
        out.pop("keywords", None)
    if isinstance(message, (pb.Checks, pb.CandidateList)):
        return out["items"]
    return out


@dataclass(slots=True)
class ToolResult:
    status_code: int
    headers: dict[str, str]
    data: Any = None
    message: str | None = None

    def json(self):
        return {
            "code": 0 if self.status_code == 200 else self.status_code,
            "data": self.data,
            "message": self.message,
        }

    def raise_for_status(self):
        if self.status_code != 200:
            raise HTTPException(503, UNAVAILABLE)


@dataclass(slots=True)
class Endpoint:
    stub: AgentToolsStub
    channel: grpc.aio.Channel
    index: int
    identity: str
    ready_until: float = 0
    retry_at: float = 0


@contextmanager
def _read_stage(name, phase):
    """Measure the caller's waits, including a cancelled read with no signed response."""
    if name not in ("context", "recall"):
        yield
        return
    from .telemetry import current_run

    run = current_run.get()
    start = time.perf_counter()
    try:
        yield
    finally:
        if run is not None:
            key = name + phase + "Ms"
            elapsed = 1000 * (time.perf_counter() - start)
            run.stages[key] = round(run.stages.get(key, 0.0) + elapsed, 3)


class ToolChannel:
    """Per-event-loop channel pool. Only authenticated Ready responses join the rotation."""

    @classmethod
    def from_env(cls):
        discovery = os.getenv("RENT_RPC_DISCOVERY")
        if discovery not in (None, "nacos") or (discovery and os.getenv("RENT_RPC_ENDPOINTS")):
            raise ValueError("Select a single tool discovery method")
        endpoints = os.getenv("RENT_RPC_ENDPOINTS", "").split(",")
        env = os.environ["RENT_ENV"]
        secret = os.environ.get("ER_TOOL_KEY", "")
        allowed = {
            "dev": {25100},
            "test": {25200},
            "bench": {25400},
            "exercise": {25300, 25600, 25610},
        }
        family = os.environ.get("MS_RPC_LOOPBACK", "ipv6")
        if family not in ("ipv4", "ipv6"):
            raise ValueError("Expected an RPC loopback family")
        address = "127.0.0.1" if family == "ipv4" else "[::1]"
        hosts = {f"{address}:{port}" for port in allowed.get(env, set())}
        directory = None
        if discovery:
            endpoints = sorted(hosts)
        if (
            not endpoints
            or not set(endpoints) <= hosts
            or len(set(endpoints)) != len(endpoints)
            or len(secret) != 64
            or not all(c in "0123456789abcdef" for c in secret)
        ):
            raise ValueError("Invalid internal tool deployment")
        if discovery:
            from .discovery import Settings
            from .tool_directory import ToolDirectory

            directory = ToolDirectory(Settings.load(os.environ), allowed[env])
        return cls(env, endpoints, bytes.fromhex(secret), directory=directory)

    def __init__(self, env, endpoints, key, *, directory=None):
        self._directory = directory
        self._key = key
        self._agent = f"erms/{env}/agent"
        self._gateway = f"erms/{env}/gateway"
        self._pool: list[Endpoint] = []
        self._stats = Counter()
        self._cursor = 0
        self._lock = asyncio.Lock()
        self._slots = asyncio.BoundedSemaphore(12)
        for i, host in enumerate(endpoints):
            channel = grpc.aio.insecure_channel(
                host,
                options=(
                    ("grpc.enable_retries", 0),
                    ("grpc.enable_http_proxy", 0),
                    ("grpc.max_send_message_length", 4 * 1024 * 1024),
                    ("grpc.max_receive_message_length", 4 * 1024 * 1024),
                    ("grpc.initial_reconnect_backoff_ms", 200),
                    ("grpc.max_reconnect_backoff_ms", 2000),
                ),
            )
            identity = self._gateway + "@" + host.rsplit(":", 1)[1]
            self._pool.append(Endpoint(AgentToolsStub(channel), channel, i, identity))

    def _verify(self, peer, method, nonce, proof, message):
        if (
            proof.issuer != peer.identity
            or proof.audience != self._agent
            or proof.nonce != nonce
            or abs(time.time() * 1000 - proof.sent_at_ms) > 10000
            or not hmac.compare_digest(proof.mac, _mac(self._key, method, proof, message))
        ):
            self._stats["identity_denied"] += 1
            raise HTTPException(503, UNAVAILABLE)

    def _remove(self, endpoint):
        endpoint.ready_until = 0
        endpoint.retry_at = time.monotonic() + 1
        self._stats["removed"] += 1

    async def prepare(self):
        """Connect this lifespan's actual channel before discovery advertises the Agent.

        Only the existing signed Ready operation may run here. No delegated request
        or cached permissions. Directory and identity expiry still apply on every read.
        """
        if self._directory is None:
            return
        denied = self._stats["identity_denied"]
        try:
            async with asyncio.timeout(6):
                while True:
                    try:
                        peer = await self._select()
                    except HTTPException as exc:
                        if exc.status_code != 503 or self._stats["identity_denied"] != denied:
                            raise
                        await asyncio.sleep(0.5)
                    else:
                        # Startup owns the pool until lifespan yields. Do not advance
                        # the rotation past the verified peer before the first user.
                        self._cursor = peer.index
                        self._stats["prepared"] += 1
                        return
        except TimeoutError as exc:
            raise RuntimeError("No verified Gateway at Agent startup") from exc

    async def _prime_search(self):
        # The coroutine is scheduled separately, so recheck contention here. Never
        # queue speculative work behind an active tool or reserve a business slot.
        if self._lock.locked() or self._slots.locked():
            self._stats["prime_busy"] += 1
            return False
        try:
            await self._select(probe=True)
        except HTTPException:
            # _select has discarded failed peers. The actual read still goes
            # through all ordinary directory, readiness and identity checks.
            self._stats["prime_unavailable"] += 1
            return False
        self._stats["prime_ready"] += 1
        return True

    @asynccontextmanager
    async def search_proposal(self):
        """Overlap only directory lookup and signed Ready with a search proposal."""
        if self._directory is None:
            yield
            return
        from .telemetry import current_run

        started = time.perf_counter()

        async def ready():
            ok = await self._prime_search()
            return ok, time.perf_counter() - started

        # Isolate the probe from the turn's tenant, delegation and model context.
        check = asyncio.create_task(ready(), context=Context())
        try:
            yield
        finally:
            if not check.done():
                check.cancel()
            (outcome,) = await asyncio.gather(check, return_exceptions=True)
            if isinstance(outcome, asyncio.CancelledError):
                self._stats["prime_cancelled"] += 1
            elif isinstance(outcome, BaseException):
                raise outcome
            elif outcome[0] and (run := current_run.get()) is not None:
                run.stages["searchReadyMs"] = round(1000 * outcome[1], 3)

    async def _select(self, *, probe=False):
        async with self._lock:
            active = await self._directory.allowed(self._stats) if self._directory else None
            if active is not None:
                for peer in self._pool:
                    if int(peer.identity.rpartition("@")[2]) not in active:
                        peer.ready_until = 0
            cursor = self._cursor
            for _ in self._pool:
                endpoint = self._pool[cursor]
                cursor = (cursor + 1) % len(self._pool)
                if not probe:
                    self._cursor = cursor
                now = time.monotonic()
                if active is not None and int(endpoint.identity.rpartition("@")[2]) not in active:
                    continue
                if endpoint.retry_at > now:
                    continue
                if now >= endpoint.ready_until:
                    value = pb.Challenge(nonce=str(uuid.uuid4()))
                    try:
                        ready = await endpoint.stub.Ready(value, timeout=0.8, wait_for_ready=False)
                        self._verify(endpoint, "Ready", value.nonce, ready.proof, value)
                    except (grpc.aio.AioRpcError, HTTPException):
                        self._remove(endpoint)
                        continue
                    endpoint.ready_until = now + 3
                    self._stats["ready"] += 1
                return endpoint
        self._stats["no_ready_endpoint"] += 1
        raise HTTPException(503, UNAVAILABLE)

    def _build(self, peer, path, data, callback, trace):
        name = operation(path, data)
        if not name or not UUID.fullmatch(trace) or not callback or len(callback) > 6144:
            raise HTTPException(403, "不在助手委托范围内。")
        if name == "lookup":
            data = {"requestId": path.rsplit("/", 1)[-1]}
        if name == "check":
            data = {"items": data}
        if name == "confirm" and (not isinstance(data, dict) or data.get("confirmed") is not True):
            raise HTTPException(403, "预约需要本人确认。")
        method = "Submit" if name == "confirm" else "Read"
        request = pb.ToolCall(callback=callback, trace=trace)
        part = getattr(request, name)
        part.SetInParent()
        if data is not None:
            ParseDict(data, part, ignore_unknown_fields=False)
        proof = pb.ServiceProof(
            issuer=self._agent,
            audience=peer.identity,
            nonce=str(uuid.uuid4()),
            sent_at_ms=time.time_ns() // 1_000_000,
        )
        proof.mac = _mac(self._key, method, proof, request)
        request.proof.CopyFrom(proof)
        return name, method, request

    async def request(self, path, body, callback, trace):
        if self._slots.locked():
            self._stats["rejected"] += 1
            return ToolResult(429, {})
        async with self._slots:
            end = time.monotonic() + 6
            try:
                async with asyncio.timeout(6):
                    kind = operation(path, body)
                    if kind is None:
                        raise HTTPException(403, "不在助手委托范围内。")
                    with _read_stage(kind, "Select"):
                        peer = await self._select()
                    name, method, query = self._build(peer, path, body, callback, trace)
                    self._stats[name] += 1
                    self._stats[f"peer_{peer.index}"] += 1
                    fn = peer.stub.Submit if method == "Submit" else peer.stub.Read
                    try:
                        with _read_stage(name, "Read"):
                            reply = await fn(
                                query,
                                timeout=max(0.001, end - time.monotonic()),
                                wait_for_ready=False,
                            )
                    except grpc.aio.AioRpcError as exc:
                        code = exc.code()
                        self._stats[code.name] += 1
                        if code in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED):
                            self._remove(peer)
                        status = {
                            grpc.StatusCode.UNAUTHENTICATED: 401,
                            grpc.StatusCode.PERMISSION_DENIED: 403,
                            grpc.StatusCode.RESOURCE_EXHAUSTED: 429,
                        }.get(code, 503)
                        return ToolResult(status, {})
                    self._verify(peer, method, query.proof.nonce, reply.proof, reply)
                    if not UUID.fullmatch(reply.trace):
                        raise HTTPException(503, UNAVAILABLE)
                    data = None
                    if reply.status == 200:
                        if reply.absent:
                            if name != "lookup" or reply.WhichOneof("output"):
                                raise ValueError("Invalid receipt")
                        elif reply.WhichOneof("output") != name:
                            raise ValueError("Wrong result type")
                        else:
                            data = _values(getattr(reply, name))
                    self._stats["ok" if reply.status == 200 else "denied_or_failed"] += 1
                    return ToolResult(
                        reply.status, {"X-Request-ID": reply.trace}, data, reply.message or None
                    )
            except TimeoutError:
                self._stats["timeout"] += 1
                return ToolResult(504, {})
            except asyncio.CancelledError:
                self._stats["cancelled"] += 1
                raise

    async def close(self):
        try:
            await asyncio.gather(*(p.channel.close() for p in self._pool))
        finally:
            if self._directory is not None:
                await self._directory.close()

    def stats(self):
        return dict(self._stats)
