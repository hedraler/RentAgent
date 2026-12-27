"""Exercise the same restricted directory and signed Ready handshake as the Linux service."""

import asyncio
from collections import Counter
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from backend.discovery import INSTANCE, LOGIN, Settings
from backend.tool_directory import ToolDirectory
from backend.tool_rpc import ToolChannel, _mac, pb


def gateway(port=24600, **changes):
    return dict(
        {
            "ip": "127.0.0.1",
            "enabled": True,
            "healthy": True,
            "port": port,
            "metadata": {"ms-env": "exercise", "ms-tools": "true"},
        },
        **changes,
    )


def directory(handler, clock):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:28948", trust_env=False
    )
    return ToolDirectory(
        Settings("exercise", "127.0.0.1:28948", "tester", "test-only"),
        {25600, 25610},
        client=client,
        clock=clock,
    )


def test_only_healthy_enabled_same_environment_tool_gateways_meet_local_policy():
    async def run():
        d = directory(None, lambda: 0)
        async with d.client:
            assert d._eligible([gateway(), gateway(24610), gateway()]) == {25600, 25610}
            assert not d._eligible(
                [
                    gateway(24100),
                    gateway("24600"),
                    gateway(True),
                    gateway(24601),
                    gateway(enabled=1),
                    gateway(healthy=False),
                    gateway(ip="192.0.2.1"),
                    gateway(weight=0),
                    gateway(weight=float("nan")),
                    gateway(metadata={"ms-env": "exercise"}),
                    gateway(metadata={"ms-env": "dev", "ms-tools": "true"}),
                    gateway(metadata={}),
                    {},
                    None,
                ]
            )

    asyncio.run(run())


def test_partial_outage_token_renewal_and_expired_view_is_not_reused():
    async def run():
        now = 100
        requests = []
        responses = [403, [gateway()], None, [], [gateway(24610)]]

        def handler(request):
            requests.append(request.url.path)
            if request.url.path == LOGIN:
                return httpx.Response(200, json=dict(accessToken="temporary"))
            assert request.url.path == INSTANCE + "/list"
            assert request.headers["accessToken"] == "temporary"
            assert dict(request.url.params) == dict(
                namespaceId="enjoyrent-exercise",
                groupName="ENJOYRENT_exercise",
                serviceName="enjoy-gateway",
                healthyOnly="true",
            )
            reply = responses.pop(0)
            if reply is None:
                raise httpx.ConnectError("offline")
            if isinstance(reply, int):
                return httpx.Response(reply)
            return httpx.Response(200, json={"code": 0, "data": reply})

        d = directory(handler, lambda: now)
        stats = Counter()
        try:
            assert await d.allowed(stats) == {25600}
            assert await d.allowed(stats) == {25600}
            assert requests.count(LOGIN) == 2 and requests.count(INSTANCE + "/list") == 2
            now += 2
            assert not await d.allowed(stats)
            now += 1
            assert not await d.allowed(stats)
            now += 1
            assert await d.allowed(stats) == {25610}
            assert stats == dict(directory_refresh=3, directory_error=1, directory_empty=1)
        finally:
            await d.close()

    asyncio.run(run())


def test_pool_removes_within_discovery_ttl_and_rechecks_identity_on_return():
    async def run():
        now = 100
        members = [gateway(), gateway(24610)]

        def handler(request):
            return httpx.Response(
                200,
                json={"accessToken": "fake"}
                if request.url.path == LOGIN
                else {"code": 0, "data": members},
            )

        key = b"x" * 32
        d = directory(handler, lambda: now)
        channel = ToolChannel("exercise", ["[::1]:25600", "[::1]:25610"], key, directory=d)
        probes = []

        def responder(endpoint):
            async def ready(challenge, **kwargs):
                import time

                probes.append(endpoint.index)
                proof = pb.ServiceProof(
                    issuer=endpoint.identity,
                    audience="erms/exercise/agent",
                    nonce=challenge.nonce,
                    sent_at_ms=time.time_ns() // 1000000,
                )
                proof.mac = _mac(key, "Ready", proof, challenge)
                return SimpleNamespace(proof=proof)

            return ready

        try:
            for endpoint in channel._pool:
                endpoint.stub = SimpleNamespace(Ready=responder(endpoint))
            assert [(await channel._select()).index for _ in range(4)] == [0, 1, 0, 1]
            now += 3
            members.clear()
            with pytest.raises(HTTPException) as failure:
                await channel._select()
            assert failure.value.status_code == 503
            assert probes == [0, 1]
            now += 1
            members.append(gateway(24610))
            assert (await channel._select()).index == 1
            assert probes == [0, 1, 1]
        finally:
            await channel.close()
        assert d.client.is_closed

    asyncio.run(run())


def test_discovery_never_merges_static_targets(monkeypatch):
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("ER_TOOL_KEY", "0" * 64)
    monkeypatch.setenv("RENT_RPC_DISCOVERY", "nacos")
    monkeypatch.setenv("RENT_RPC_ENDPOINTS", "[::1]:25100")
    with pytest.raises(ValueError):
        ToolChannel.from_env()
    monkeypatch.delenv("RENT_RPC_ENDPOINTS")
    monkeypatch.setenv("RENT_RPC_DISCOVERY", "external")
    with pytest.raises(ValueError):
        ToolChannel.from_env()
