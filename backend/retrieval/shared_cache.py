"""A Redis ACL dedicated to reusable public computations. No candidate sets, user IDs or text."""

from __future__ import annotations

import asyncio
import hmac
import math
import os
import re
import secrets
import struct
import time
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

# Each lock is scoped to an immutable input digest. Expired holders cannot publish or unlock
# a successor's result. Only values created by this ACL and namespace are indexed or evicted.
CLAIM = """
local value=redis.call('GET',KEYS[1])
if value then return {1,value,redis.call('PTTL',KEYS[1])} end
if redis.call('SET',KEYS[2],ARGV[1],'NX','PX',ARGV[2]) then return {2} end
return {3}
"""
PUBLISH = """
if redis.call('GET',KEYS[2])~=ARGV[1] then return -1 end
redis.call('SET',KEYS[1],ARGV[2],'PX',ARGV[3])
redis.call('DEL',KEYS[2])
redis.call('ZREMRANGEBYSCORE',KEYS[3],'-inf',ARGV[4])
redis.call('ZADD',KEYS[3],tonumber(ARGV[4])+tonumber(ARGV[3]),KEYS[1])
redis.call('PEXPIRE',KEYS[3],ARGV[6])
local over=redis.call('ZCARD',KEYS[3])-tonumber(ARGV[5])
if over<=0 then return 0 end
local keys=redis.call('ZRANGE',KEYS[3],0,over-1)
for _,key in ipairs(keys) do
  if string.sub(key,1,string.len(ARGV[7]))==ARGV[7] then redis.call('DEL',key) end
  redis.call('ZREM',KEYS[3],key)
end
return over
"""
RELEASE = """
if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end
return 0
"""
LIMITS = {"embedding": (128, 90, 512, 180), "rerank": (96, 45, 384, 90)}
ERRORS = (RedisError, OSError, TimeoutError, ValueError, TypeError, struct.error)


def _nodes(name):
    parts = os.environ[name].split(",")
    if not 1 <= len(parts) <= 5 or len(parts) != len(set(parts)):
        raise ValueError("Invalid retrieval cache topology")
    result = []
    for value in parts:
        match = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{3,4})", value)
        if not match or int(match[1]) > 65535:
            raise ValueError("Only explicit local retrieval endpoints are supported")
        result.append(int(match[1]))
    return result


def _client(port: int, user: str, password: str) -> Redis:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", user) or user == "default" or len(password) < 16:
        raise ValueError("Restricted retrieval identities required")
    return Redis(
        host="127.0.0.1",
        port=port,
        username=user,
        password=password,
        protocol=2,
        retry=Retry(NoBackoff(), 0),
        socket_connect_timeout=0.06,
        socket_timeout=0.08,
        max_connections=8,
        decode_responses=False,
    )


def valid(kind, values, size):
    try:
        return (
            kind in LIMITS
            and type(values) in (tuple, list)
            and len(values) == size
            and size > 0
            and all(type(v) in (int, float) and math.isfinite(v) for v in values)
            and (kind != "embedding" or (any(values) and all(abs(v) <= 65504 for v in values)))
        )
    except OverflowError:
        return False


class PublicRedis:
    """Discover the writable node by Sentinel quorum, then check role and a fixed endpoint allowlist."""

    def __init__(self, stats):
        domain = os.environ["RENT_ENV"]
        ns = os.environ["RENT_CACHE_NAMESPACE"]
        self.revision = os.environ["RENT_CACHE_MODEL_REVISION"]
        self.master = os.environ["RENT_CACHE_MASTER"]
        if domain not in ("exercise", "test", "bench", "dev") or not all(
            re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", v) for v in (ns, self.master, self.revision)
        ):
            raise ValueError("Invalid retrieval scope")
        self.prefix = f"er:m75:{domain}:{ns}:public-v1:"
        self.stats = stats
        user = os.environ["RENT_CACHE_USER"]
        secret = os.environ["RENT_CACHE_PASSWORD"]
        watcher = os.environ["RENT_CACHE_SENTINEL_USER"]
        read_only = os.environ["RENT_CACHE_SENTINEL_PASSWORD"]
        if user == watcher or secret == read_only:
            raise ValueError("Separate watcher and data identities required")
        self.key = hmac.digest(secret.encode(), b"enjoy-public-cache-v1", "sha256")
        self.nodes = {p: _client(p, user, secret) for p in _nodes("RENT_CACHE_NODES")}
        self.watchers = [_client(p, watcher, read_only) for p in _nodes("RENT_CACHE_SENTINELS")]
        if len(self.watchers) < 3:
            raise ValueError("A Sentinel quorum is required")
        self.refresh = asyncio.Lock()
        self._current = None
        self._refresh_at = 0.0
        self._open_until = 0.0
        self._errors = 0

    async def client(self):
        if not self._current or time.monotonic() >= self._refresh_at:
            async with self.refresh:
                if not self._current or time.monotonic() >= self._refresh_at:
                    results = await asyncio.gather(
                        *(
                            s.execute_command("SENTINEL", "GET-MASTER-ADDR-BY-NAME", self.master)
                            for s in self.watchers
                        ),
                        return_exceptions=True,
                    )
                    votes = Counter(
                        int(r[1])
                        for r in results
                        if isinstance(r, (list, tuple))
                        and len(r) == 2
                        and r[0] == b"127.0.0.1"
                        and int(r[1]) in self.nodes
                    )
                    if not votes or max(votes.values()) <= len(self.watchers) // 2:
                        raise ValueError("No trusted primary")
                    node = self.nodes[votes.most_common(1)[0][0]]
                    if (await node.execute_command("ROLE"))[0] != b"master":
                        raise ValueError("Not writable")
                    self._current = node
                    self._refresh_at = time.monotonic() + 2
                    self.stats["sentinel_refresh"] += 1
        return self._current

    def pack(self, key, values):
        raw = b"ER1" + struct.pack(">" + str(len(values)) + "d", *values)
        return hmac.digest(self.key, key.encode() + raw, "sha256") + raw

    def unpack(self, key, data, kind, n):
        if (
            len(data) != 35 + n * 8
            or data[32:35] != b"ER1"
            or not hmac.compare_digest(
                data[:32], hmac.digest(self.key, key.encode() + data[32:], "sha256")
            )
        ):
            raise ValueError("Bad cache envelope")
        values = struct.unpack(">" + str(n) + "d", data[35:])
        if not valid(kind, values, n):
            raise ValueError("Invalid numeric value")
        return values

    async def call(self, kind, script, *args):
        t = time.perf_counter_ns()
        try:
            async with asyncio.timeout(0.16):
                client = await self.client()
                result = await client.eval(script, *args)
                self._errors = 0
                return result
        except ERRORS:
            self._current = None
            self._errors += 1
            self.stats[kind + "_l2_error"] += 1
            if self._errors >= 2:
                self._open_until = time.monotonic() + 2
                self.stats["circuit_open"] += 1
            return None
        finally:
            self.stats["redis_calls"] += 1
            self.stats["redis_us"] += (time.perf_counter_ns() - t) // 1000

    async def get_or_load(self, kind, digest, n, load, trace):
        stats = self.stats
        metric = kind + "_l2_"
        if time.monotonic() < self._open_until:
            stats[metric + "bypass"] += 1
            trace["l2"] = "open"
            return await load(), None
        prefix = self.prefix + kind + ":"
        key = prefix + digest
        lock = key + ":lease"
        token = secrets.token_hex(16)
        # Stay inside the existing 1.8/1.6s provider budgets. A healthy lease belongs to
        # another process. Joining it must never trigger a competing paid request.
        stop = time.monotonic() + (1.55 if kind == "embedding" else 1.35)
        waited = False
        pause = 0.012
        stats[metric + "lookup"] += 1
        while True:
            result = await self.call(kind, CLAIM, 2, key, lock, token, 2400)
            if not result:
                trace["l2"] = "error"
                return await load(), None
            if result[0] == 1:
                try:
                    if not 0 < result[2] <= LIMITS[kind][3] * 1000:
                        raise ValueError("bad expiry")
                    values = self.unpack(key, result[1], kind, n)
                except ERRORS:
                    stats[metric + "invalid"] += 1
                    trace["l2"] = "invalid"
                    # Only discard the invalid value we actually read, not a concurrent replacement.
                    await self.call(kind, RELEASE, 1, key, result[1])
                    if time.monotonic() < stop:
                        continue
                    return await load(), None
                trace["l2"] = "joined" if waited else "hit"
                if not waited:
                    stats[metric + "hit"] += 1
                return values, result[2] / 1000
            if result[0] == 2:
                break
            if not waited:
                waited = True
                stats[metric + "join"] += 1
            if time.monotonic() >= stop:
                stats[metric + "wait_timeout"] += 1
                trace["l2"] = "wait_timeout"
                raise TimeoutError("public computation still in progress")
            await asyncio.sleep(pause)
            pause = min(0.08, pause * 1.5)
        trace["l2"] = "miss"
        stats[metric + "miss"] += 1
        try:
            values = await load()
            if not valid(kind, values, n):
                raise ValueError("Invalid origin")
            _, _, capacity, ttl = LIMITS[kind]
            duration = ttl * 1000 - secrets.randbelow(ttl * 100)
            data = self.pack(key, values)
            result = await self.call(
                kind,
                PUBLISH,
                3,
                key,
                lock,
                prefix + "capacity",
                token,
                data,
                duration,
                time.time_ns() // 1_000_000,
                capacity,
                ttl * 1000 + 1000,
                prefix,
            )
            if result is not None:
                if result < 0:
                    stats[metric + "superseded"] += 1
                    return values, 0.0
                else:
                    stats[metric + "write"] += 1
                    stats[metric + "bytes"] += len(data)
                    stats[metric + "evicted"] += result
            return values, None
        except BaseException:
            await self.call(kind, RELEASE, 1, lock, token)
            raise

    async def close(self):
        await asyncio.gather(*(r.aclose() for r in [*self.nodes.values(), *self.watchers]))


@dataclass
class Flight:
    task: asyncio.Task
    waiters: int = 0


class PublicComputations:
    """One owner per digest, independent waiters. Last cancellation also cancels the origin."""

    def __init__(self, mode):
        if mode not in {"off", "l1", "l2"}:
            raise ValueError("Invalid retrieval cache mode")
        self.mode = mode
        self.metrics = Counter()
        self.pending = {}
        self.shared = PublicRedis(self.metrics) if mode == "l2" else None
        self.revision = (
            self.shared.revision
            if self.shared
            else os.getenv("RENT_CACHE_MODEL_REVISION", "process")
        )

    def snapshot(self):
        return dict(mode=self.mode, active=len(self.pending), **self.metrics)

    def joint_hit(self, trace):
        trace.setdefault("cacheLayers", {})["embedding"] = {"l1": "hit", "joint": True}
        self.metrics["embedding_l1_lookup"] += 1
        self.metrics["embedding_l1_hit"] += 1

    async def get(
        self,
        kind,
        digest,
        size,
        cache: OrderedDict,
        load: Callable[[], Awaitable],
        trace,
        *,
        shared,
    ):
        layer = trace.setdefault("cacheLayers", {})[kind] = {}
        stats = self.metrics
        label = "queryCache" if kind == "embedding" else "scoreCache"
        prefix = kind + "_l1_"

        async def origin():
            stats[kind + "_origin"] += 1
            values = tuple(await load())
            if not valid(kind, values, size):
                raise ValueError("Bad provider result")
            return values

        if self.mode == "off" or not shared:
            stats[prefix + "bypass"] += 1
            layer["l1"] = "disabled" if self.mode == "off" else "private"
            if self.shared:
                stats[kind + "_l2_bypass"] += 1
                layer["l2"] = "private"
            trace[label] = "miss"
            return await origin()

        stats[prefix + "lookup"] += 1
        now = time.perf_counter()
        if entry := cache.get(digest):
            if entry[0] > now and valid(kind, entry[1], size):
                cache.move_to_end(digest)
                stats[prefix + "hit"] += 1
                trace[label] = layer["l1"] = "hit"
                return entry[1]
            cache.pop(digest, None)
            stats[prefix + "expired" if entry[0] <= now else prefix + "invalid"] += 1
        stats[prefix + "miss"] += 1
        trace[label] = layer["l1"] = "miss"

        async def leader():
            if self.shared:
                value, remaining = await self.shared.get_or_load(kind, digest, size, origin, layer)
            else:
                value, remaining = await origin(), None
            if remaining == 0:
                return value
            cap, ttl, _, _ = LIMITS[kind]
            ttl = ttl - secrets.randbelow(ttl * 100) / 1000
            cache[digest] = (
                time.perf_counter() + min(ttl, remaining if remaining is not None else ttl),
                value,
            )
            cache.move_to_end(digest)
            while len(cache) > cap:
                cache.popitem(last=False)
                stats[prefix + "evicted"] += 1
            return value

        key = (kind, digest)
        flight = self.pending.get(key)
        if flight is None:
            flight = self.pending[key] = Flight(asyncio.create_task(leader()))
        else:
            layer["l1"] = "joined"
            stats[prefix + "join"] += 1
            # Preserve the existing trace field used by the M74 UI. Layer metrics exclude joins.
            trace[label] = "hit"
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task)
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and self.pending.get(key) is flight:
                del self.pending[key]
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)

    async def close(self):
        jobs = [f.task for f in self.pending.values()]
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self.pending.clear()
        if self.shared:
            await self.shared.close()
