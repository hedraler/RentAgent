"""Only replaceable, public facts and short-lived counters may enter Redis."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections import OrderedDict


class TransientCache:
    def __init__(self, url: str | None):
        self.scope = os.getenv("RENT_CACHE_SCOPE", "app")
        self.redis = None
        self.available = False
        self._retry_at = 0.0
        self._local: OrderedDict[str, tuple[float, int]] = OrderedDict()
        if url:
            from redis.asyncio import Redis
            from redis.asyncio.retry import Retry
            from redis.backoff import NoBackoff

            self.redis = Redis.from_url(
                url,
                socket_connect_timeout=0.4,
                socket_timeout=0.4,
                decode_responses=True,
                retry=Retry(NoBackoff(), 0),
            )

    async def _safe(self, operation, *args):
        if self.redis is None or time.monotonic() < self._retry_at:
            return None
        try:
            async with asyncio.timeout(0.6):
                result = await operation(*args)
                self.available = True
                return result
        except Exception:  # noqa: BLE001 - an unavailable optional Redis driver must not block search
            self.available = False
            self._retry_at = time.monotonic() + 5
            return None

    async def start(self):
        if self.redis is not None:
            await self._safe(self.redis.ping)

    async def close(self):
        if self.redis is not None:
            await self.redis.aclose()

    def key(self, family: str, *parts) -> str:
        digest = hashlib.sha256(
            json.dumps([self.scope, *parts], ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        return "rentagent:demo:v1:" + family + ":" + digest

    async def get(self, key: str):
        if self.redis is not None:
            value = await self._safe(self.redis.get, key)
            if value:
                try:
                    return json.loads(value)
                except ValueError:
                    pass
        return None

    async def put(self, key: str, value, ttl=300):
        if self.redis is not None:
            await self._safe(self.redis.setex, key, ttl, json.dumps(value, ensure_ascii=False))

    async def allow(self, owner: str, limit: int) -> bool:
        key = self.key("runs", owner, int(time.time() // 60))
        if self.redis is not None:
            script = (
                "local n=redis.call('incr',KEYS[1]); "
                "if n==1 then redis.call('expire',KEYS[1],65) end; return n"
            )
            count = await self._safe(self.redis.eval, script, 1, key)
            if isinstance(count, int):
                return count <= limit
        # Single worker fallback. Bounded memory even for many synthetic devices.
        expiry, count = self._local.get(key, (time.monotonic() + 65, 0))
        self._local[key] = (expiry, count + 1)
        while self._local and (
            len(self._local) > 2048 or next(iter(self._local.values()))[0] < time.monotonic()
        ):
            self._local.popitem(last=False)
        return count < limit
