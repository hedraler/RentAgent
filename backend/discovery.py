"""One process, one pre-bound HTTP/SSE socket and one ephemeral Nacos service instance.

The supervisor and its four workers share one FastAPI lifespan, never separate
registrations. This launcher is for the authenticated loopback deployment.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx
import uvicorn

LOG = logging.getLogger("uvicorn.error")
HOST = "127.0.0.1"
INSTANCE = "/nacos/v3/client/ns/instance"
LOGIN = "/nacos/v3/auth/user/login"
SERVICE = "enjoy-agent"
HEALTH = "/api/agent/v1/health"
ROLES = frozenset(("search", "advisor", "route", "booking"))


def ready_for_registry(info):
    """A disabled supervisor or an individual specialist must never enter the full application pool."""
    if not isinstance(info, dict):
        return False
    policy = info.get("orchestration")
    if not isinstance(policy, dict):
        return False
    roles = policy.get("roles")
    return (
        info.get("service") == "RentAgent"
        and info.get("mode") == "enjoyrent"
        and info.get("storage") == "postgresql"
        and policy.get("flow") == "supervised"
        and policy.get("enabled") is True
        and policy.get("restricted") is True
        and policy.get("ruleFallback") is False
        and policy.get("intent") == "model_function_calling"
        and policy.get("response") == "stream"
        and policy.get("streamFormat") == "live"
        and isinstance(roles, list)
        and len(roles) == len(ROLES)
        and all(type(role) is str for role in roles)
        and set(roles) == ROLES
    )


@dataclass(frozen=True)
class Settings:
    env: str
    address: str
    username: str
    password: str = field(repr=False)

    @classmethod
    def load(cls, env):
        stage = env["RENT_ENV"]
        address = env["MS_NACOS_ADDRESS"]
        endpoint = urlsplit("http://" + address)
        if (
            env.get("RENT_SOURCE") != "enjoyrent"
            or stage not in {"dev", "test", "exercise", "bench"}
            or env.get("MS_NACOS_NAMESPACE") != "enjoyrent-" + stage
            or endpoint.hostname != HOST
            or not endpoint.port
            or address != f"{HOST}:{endpoint.port}"
            or not env.get("MS_NACOS_USER")
            or not env.get("MS_NACOS_PASSWORD")
        ):
            raise ValueError("Expected scoped local Agent discovery credentials and namespace")
        return cls(stage, address, env["MS_NACOS_USER"], env["MS_NACOS_PASSWORD"])


class RegistryError(Exception):
    """Intentionally does not retain HTTP bodies or credentials."""


class Registration:
    def __init__(self, config: Settings, port: int, client: httpx.AsyncClient):
        if not 1024 <= port <= 65535:
            raise ValueError("The bound server port is required")
        self.config = config
        self.client = client
        self.token = ""
        self.renew_token_at = 0.0
        self.registered = False
        self.owned = False
        self.local = f"http://{HOST}:{port}{HEALTH}"
        self.identity = dict(
            namespaceId="enjoyrent-" + config.env,
            groupName="ENJOYRENT_" + config.env,
            serviceName=SERVICE,
            ip=HOST,
            port=str(port),
            ephemeral="true",
        )
        self.metadata = json.dumps(
            {
                "ms-env": config.env,
                "ms-role": "multi-agent",
                "ms-api": "agent-v1",
            },
            separators=(",", ":"),
        )

    async def authenticate(self):
        c = self.config
        r = await self.client.post(LOGIN, data={"username": c.username, "password": c.password})
        if r.status_code != 200:
            raise RegistryError("login rejected")
        data = r.json()
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("accessToken"), str)
            or not data["accessToken"]
        ):
            raise RegistryError("invalid login response")
        self.token = data["accessToken"]
        self.renew_token_at = time.monotonic() + max(
            1, min(3500, int(data.get("tokenTtl", 1800)) * 0.8)
        )

    async def request(self, action):
        for attempt in range(2):
            if not self.token or time.monotonic() >= self.renew_token_at:
                await self.authenticate()
            headers = {"accessToken": self.token}
            if action == "remove":
                r = await self.client.delete(INSTANCE, params=self.identity, headers=headers)
            else:
                data = dict(self.identity, heartBeat="true" if action == "beat" else "false")
                if action == "add":
                    data.update(healthy="true", enabled="true", metadata=self.metadata)
                    self.owned = (
                        True  # A lost registration reply must not suppress shutdown cleanup.
                    )
                r = await self.client.post(INSTANCE, data=data, headers=headers)
            try:
                body = r.json()
            except ValueError:
                body = {}
            code = body.get("code") if isinstance(body, dict) else None
            if r.status_code in (401, 403) or code in (401, 403):
                self.token = ""
                if attempt == 0:
                    continue
                raise RegistryError("registry denied")
            if type(code) is not int:
                raise RegistryError("invalid registry response")
            if code == 21003 and action != "add":
                return False
            if r.status_code != 200 or code != 0:
                raise RegistryError("registry unavailable")
            return True

    async def withdraw(self):
        self.registered = False
        if self.owned:
            await self.request("remove")
            self.owned = False

    async def tick(self):
        try:
            r = await self.client.get(self.local)
            info = r.json() if r.status_code == 200 else {}
            ready = ready_for_registry(info)
        except (httpx.HTTPError, ValueError):
            ready = False
        if not ready:
            await self.withdraw()
            raise RegistryError("agent not ready")
        if self.registered and await self.request("beat"):
            return
        self.registered = False
        await self.request("add")
        self.registered = True
        LOG.info("Registered %s on port %s as one application", SERVICE, self.identity["port"])

    async def maintain(self):
        failures = 0
        while True:
            try:
                await self.tick()
                failures = 0
                delay = 4.0
            except (RegistryError, httpx.HTTPError, ValueError, TypeError, OverflowError) as exc:
                self.registered = False
                failures += 1
                if failures == 1 or failures % 12 == 0:
                    LOG.warning("Agent discovery retry %d (%s)", failures, type(exc).__name__)
                delay = min(5, 2 ** min(failures - 1, 3))
            await asyncio.sleep(delay + random.random() * 0.3)


class DiscoveredServer(uvicorn.Server):
    def __init__(self, config, registration):
        super().__init__(config)
        self.registration = registration
        self.worker = None

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started and not self.should_exit:
            self.worker = asyncio.create_task(self.registration.maintain(), name="nacos-agent")
            self.worker.add_done_callback(self._watch)

    def _watch(self, task):
        if not task.cancelled() and task.exception() is not None:
            LOG.error("Discovery stopped unexpectedly (%s)", type(task.exception()).__name__)
            self.should_exit = True

    async def retire(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None
        if self.registration.owned:
            try:
                await asyncio.wait_for(self.registration.withdraw(), 3.0)
            except (
                RegistryError,
                httpx.HTTPError,
                ValueError,
                TypeError,
                OverflowError,
                TimeoutError,
            ):
                LOG.warning("Withdrawal unavailable; Nacos will expire this ephemeral instance")

    async def shutdown(self, sockets=None):
        # Stop routing new requests before draining open SSE responses.
        await self.retire()
        await super().shutdown(sockets=sockets)


async def serve():
    settings = Settings.load(os.environ)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(
            "backend.app:app",
            host=HOST,
            port=port,
            workers=1,
            proxy_headers=False,
            access_log=False,
            lifespan="on",
            timeout_graceful_shutdown=28,
        )
        async with httpx.AsyncClient(
            base_url="http://" + settings.address,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(2.5, connect=1.0),
        ) as client:
            server = DiscoveredServer(config, Registration(settings, port, client))
            try:
                await server.serve(sockets=[sock])
                if not server.started:
                    raise RuntimeError("Agent did not start")
            finally:
                await server.retire()


if __name__ == "__main__":
    asyncio.run(serve())
