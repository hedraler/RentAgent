"""No network, real async lifecycle operations and Nacos wire shapes."""

import asyncio
import json
from urllib.parse import parse_qs

import httpx
import pytest

from backend.discovery import INSTANCE, LOGIN, Registration, RegistryError, Settings


def health(**updates):
    policy = {
        "roles": ["advisor", "booking", "search", "route"],
        "flow": "supervised",
        "response": "stream",
        "streamFormat": "live",
        "ruleFallback": False,
        "intent": "model_function_calling",
        "enabled": True,
        "restricted": True,
    }
    policy.update(updates)
    return {
        "service": "RentAgent",
        "mode": "enjoyrent",
        "storage": "postgresql",
        "orchestration": policy,
    }


def configuration(**changes):
    return Settings.load(
        {
            "RENT_ENV": "test",
            "RENT_SOURCE": "enjoyrent",
            "MS_NACOS_ADDRESS": "127.0.0.1:8848",
            "MS_NACOS_NAMESPACE": "enjoyrent-test",
            "MS_NACOS_USER": "test-agent",
            "MS_NACOS_PASSWORD": "test-only-placeholder",
            **changes,
        }
    )


@pytest.mark.parametrize(
    "change",
    [
        {"RENT_ENV": "prod"},
        {"RENT_SOURCE": "demo"},
        {"MS_NACOS_NAMESPACE": "enjoyrent-dev"},
        {"MS_NACOS_ADDRESS": "127.0.0.1:65536"},
        {"MS_NACOS_ADDRESS": "127.0.0.1:8848/x"},
        {"MS_NACOS_ADDRESS": "user@external.example:8848"},
        {"MS_NACOS_PASSWORD": ""},
    ],
)
def test_rejects_cross_environment_and_untrusted_address(change):
    with pytest.raises(ValueError):
        configuration(**change)


def test_one_instance_heartbeat_expiry_refresh_readiness_and_shutdown():
    async def exercise():
        calls = []
        tokens = []
        ready = False
        replies = [0, 0, 21003, 0, 403, 0, 0, 0, 0]

        def handle(request):
            if request.url.path.endswith("/health"):
                assert request.url.port == 39991
                assert "accessToken" not in request.headers
                return httpx.Response(200 if ready else 503, json=health())
            if request.url.path == LOGIN:
                tokens.append(f"token-{len(tokens)}")
                return httpx.Response(200, json={"accessToken": tokens[-1], "tokenTtl": 600})
            assert request.url.path == INSTANCE and request.headers["accessToken"] == tokens[-1]
            assert "accessToken" not in str(request.url)
            fields = (
                dict(request.url.params)
                if request.method == "DELETE"
                else {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            )
            assert fields["serviceName"] == "enjoy-agent"
            assert (fields["namespaceId"], fields["groupName"]) == (
                "enjoyrent-test",
                "ENJOYRENT_test",
            )
            assert (fields["ip"], fields["port"], fields["ephemeral"]) == (
                "127.0.0.1",
                "39991",
                "true",
            )
            if request.method == "DELETE":
                calls.append("remove")
            elif fields["heartBeat"] == "true":
                assert "metadata" not in fields
                calls.append("beat")
            else:
                assert json.loads(fields["metadata"]) == {
                    "ms-env": "test",
                    "ms-role": "multi-agent",
                    "ms-api": "agent-v1",
                }
                calls.append("add")
            code = replies.pop(0)
            return httpx.Response(403 if code == 403 else 200, json={"code": code})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url="http://127.0.0.1:8848"
        ) as client:
            reg = Registration(configuration(), 39991, client)
            assert "placeholder" not in repr(reg.config)
            with pytest.raises(RegistryError):
                await reg.tick()
            assert not calls
            ready = True
            for _ in range(4):
                await reg.tick()
            assert calls == ["add", "beat", "beat", "add", "beat", "beat"]
            assert len(tokens) == 2
            ready = False
            with pytest.raises(RegistryError):
                await reg.tick()
            assert not reg.registered and calls[-1] == "remove"
            ready = True
            await reg.tick()
            await reg.withdraw()
            await reg.withdraw()
            assert not replies and calls[-2:] == ["add", "remove"]

    asyncio.run(exercise())


def test_lost_registration_reply_still_triggers_withdrawal():
    async def exercise():
        events = []

        def handle(request):
            if request.url.path.endswith("/health"):
                return httpx.Response(200, json=health())
            if request.url.path == LOGIN:
                return httpx.Response(200, json={"accessToken": "demo"})
            events.append(request.method)
            if request.method == "POST":
                raise httpx.ReadTimeout("lost ack")
            return httpx.Response(200, json={"code": 21003})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handle), base_url="http://127.0.0.1:8848"
        ) as client:
            reg = Registration(configuration(), 39992, client)
            with pytest.raises(httpx.ReadTimeout):
                await reg.tick()
            await reg.withdraw()
            assert events == ["POST", "DELETE"] and not reg.owned

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"service": "RentAgent", "mode": "enjoyrent"},
        dict(health(), mode="unavailable"),
        dict(health(), storage="memory"),
        dict(health(), orchestration=None),
        health(roles=["advisor"]),
        health(roles=["search", "route", "booking", "route"]),
        health(roles=["advisor", "search", "booking", {}]),
        health(roles=["advisor", "search", "booking", "route", "other"]),
        health(roles="search,advisor,route,booking"),
        health(flow="single"),
        health(response="controlled"),
        health(intent="disabled"),
        health(enabled=False),
        health(ruleFallback=True),
        health(restricted=False),
        health(streamFormat=None),
    ],
)
def test_registry_removes_incomplete_application_even_with_http_200(bad):
    async def exercise():
        states = iter([health(), bad, bad, health()])
        observed = []

        def transport(req):
            if req.url.path.endswith("/health"):
                return httpx.Response(200, json=next(states))
            if req.url.path == LOGIN:
                return httpx.Response(200, json={"accessToken": "demo"})
            assert req.url.path == INSTANCE
            observed.append(req.method)
            return httpx.Response(200, json={"code": 0})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(transport), base_url="http://127.0.0.1:8848"
        ) as client:
            reg = Registration(configuration(), 39993, client)
            await reg.tick()
            assert reg.registered
            for _ in range(2):
                with pytest.raises(RegistryError):
                    await reg.tick()
                assert not reg.registered and not reg.owned
            await reg.tick()
            assert reg.registered and observed == ["POST", "DELETE", "POST"]
            await reg.withdraw()

    asyncio.run(exercise())


def test_registry_rejects_false_instead_of_numeric_status():
    async def exercise():
        def transport(req):
            if req.url.path.endswith("/health"):
                return httpx.Response(200, json=health())
            if req.url.path == LOGIN:
                return httpx.Response(200, json={"accessToken": "demo"})
            return httpx.Response(200, json={"code": 0 if req.method == "DELETE" else False})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(transport), base_url="http://127.0.0.1:8848"
        ) as client:
            reg = Registration(configuration(), 39994, client)
            with pytest.raises(RegistryError):
                await reg.tick()
            assert not reg.registered
            await reg.withdraw()
            assert not reg.owned

    asyncio.run(exercise())
