"""Discover Gateway gRPC tools on healthy, same-environment Nacos instances only."""

from __future__ import annotations

import math
import time

import httpx

from .discovery import HOST, INSTANCE, LOGIN, RegistryError, Settings


class ToolDirectory:
    """A listing never expands the service's existing network trust boundary."""

    def __init__(self, settings: Settings, ports, *, client=None, clock=time.monotonic):
        self.settings = settings
        self.ports = frozenset(ports)
        self.client = client or httpx.AsyncClient(
            base_url="http://" + settings.address,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(1.0, connect=0.5),
        )
        self._clock = clock
        self._until = self._renew = 0.0
        self._current = frozenset()
        self._token = ""

    async def close(self):
        await self.client.aclose()

    def _eligible(self, rows):
        found = set()
        if not isinstance(rows, list) or len(rows) > 128:
            raise RegistryError("Invalid gateway list")
        for row in rows:
            if not isinstance(row, dict):
                continue
            meta = row.get("metadata")
            port, weight = row.get("port"), row.get("weight", 1)
            if (
                row.get("ip") == HOST
                and type(port) is int
                and port + 1000 in self.ports
                and type(weight) in (float, int)
                and math.isfinite(weight)
                and weight > 0
                and row.get("enabled") is True
                and row.get("healthy") is True
                and isinstance(meta, dict)
                and meta.get("ms-env") == self.settings.env
                and meta.get("ms-tools") == "true"
            ):
                # TripleServer.port defines this mapping. No model or registry
                # payload can introduce a hostname, URL or custom RPC port.
                found.add(port + 1000)
        return frozenset(found)

    async def _read(self):
        c = self.settings
        for _ in range(2):
            if not self._token or self._clock() >= self._renew:
                response = await self.client.post(
                    LOGIN, data={"username": c.username, "password": c.password}
                )
                if response.status_code != 200:
                    raise RegistryError("Gateway registry login rejected")
                body = response.json()
                token = body.get("accessToken") if isinstance(body, dict) else None
                if not isinstance(token, str) or not token:
                    raise RegistryError("Missing registry identity")
                self._token = token
                self._renew = self._clock() + max(
                    1, min(3500, int(body.get("tokenTtl", 1800)) * 0.8)
                )
            r = await self.client.get(
                INSTANCE + "/list",
                headers={"accessToken": self._token},
                params={
                    "namespaceId": "enjoyrent-" + c.env,
                    "groupName": "ENJOYRENT_" + c.env,
                    "serviceName": "enjoy-gateway",
                    "healthyOnly": "true",
                },
            )
            if r.status_code in (401, 403):
                self._token = ""
                continue
            body = r.json()
            code = body.get("code") if isinstance(body, dict) else None
            if code in (401, 403):
                self._token = ""
                continue
            if r.status_code != 200 or type(code) is not int or code != 0:
                raise RegistryError("Gateway discovery unavailable")
            return self._eligible(body.get("data"))
        raise RegistryError("Gateway discovery denied")

    async def allowed(self, stats):
        # The caller serializes refresh with Ready probes under the selection lock.
        if self._clock() >= self._until:
            self._current = frozenset()
            try:
                self._current = await self._read()
                stats["directory_refresh"] += 1
                if not self._current:
                    stats["directory_empty"] += 1
            except (httpx.HTTPError, RegistryError, ValueError, TypeError, OverflowError):
                stats["directory_error"] += 1
            self._until = self._clock() + (2 if self._current else 0.4)
        return self._current
