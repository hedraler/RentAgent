"""MCP startup has its own deadline. No slow or stale child may relax the tool policy."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from backend import tools


@pytest.fixture
def stub(monkeypatch):
    control = SimpleNamespace(
        names=list(tools.TOOL_NAMES), sent=[], startup=[], block=False, closed=0
    )

    @asynccontextmanager
    async def connect(params, *, errlog):
        assert "DASHSCOPE_API_KEY" not in params.env
        yield None, None

    class Session:
        def __init__(self, read, write, *, read_timeout_seconds=None):
            self.default = read_timeout_seconds

        async def __aenter__(self):
            return self

        async def __aexit__(self, typ, value, traceback):
            control.closed += 1

        async def initialize(self):
            control.startup.append(self.default)
            if control.block:
                await asyncio.Event().wait()

        async def list_tools(self):
            return SimpleNamespace(
                tools=[SimpleNamespace(name=name) for name in control.names],
                nextCursor=getattr(control, "cursor", None),
            )

        async def call_tool(self, name, arguments, *, meta=None, read_timeout_seconds=None):
            control.sent.append((name, read_timeout_seconds or self.default))
            return SimpleNamespace(isError=False, content=["checked"])

    monkeypatch.setenv("DASHSCOPE_API_KEY", "not-for-child")
    monkeypatch.setattr(tools, "stdio_client", connect)
    monkeypatch.setattr(tools, "ClientSession", Session)
    return control


def test_handshake_can_outlive_read_without_expanding_tool_timeout(stub):
    async def run():
        pool = tools.StdioPool()
        try:
            await pool.start()
            assert pool.starts == 1
            assert stub.startup[0] is None or stub.startup[0].total_seconds() > 4
            for name in sorted(tools.TOOL_NAMES):
                assert await pool.invoke(name, {}) == ["checked"]
            with pytest.raises(ValueError):
                await pool.invoke("create_booking", {})
            assert len(stub.sent) == len(tools.TOOL_NAMES)
            assert all(timeout.total_seconds() == 4 for _, timeout in stub.sent)
        finally:
            await pool.close()
        assert stub.closed == 1 and not pool.ready.is_set() and not pool.names

    asyncio.run(run())


@pytest.mark.parametrize("error", ["missing", "extra", "duplicate"])
def test_noncanonical_registry_never_becomes_visible(stub, error):
    if error == "missing":
        stub.names.pop()
    elif error == "duplicate":
        stub.names.append(stub.names[0])
    else:
        stub.names.append("create_booking")

    async def run():
        pool = tools.StdioPool()
        with pytest.raises(ValueError, match="registry"):
            async with pool._connected():
                pytest.fail("invalid MCP registry accepted")
        assert not pool.names and not pool.ready.is_set() and not stub.sent
        assert stub.closed == 1

    asyncio.run(run())


def test_handshake_uses_one_deadline_and_releases_child_on_expiry(stub, monkeypatch):
    async def run():
        pool = tools.StdioPool()
        assert 4 < tools.MCP_HANDSHAKE_SECONDS < tools.MCP_START_SECONDS == 20
        monkeypatch.setattr(tools, "MCP_HANDSHAKE_SECONDS", 0.03)
        stub.block = True
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(1):
                async with pool._connected():
                    pytest.fail("stalled MCP session became ready")
        assert not pool.names and not pool.ready.is_set() and not stub.sent
        assert stub.closed == 1

    asyncio.run(run())


def test_late_read_failure_does_not_disconnect_replacement():
    async def run():
        pool = tools.StdioPool()
        successor = object()

        async def stale(*a, **kw):
            pool.session = successor
            raise TimeoutError("untrusted detail")

        pool.session = SimpleNamespace(call_tool=stale)
        pool.ready.set()
        with pytest.raises(ConnectionError, match="^MCP transport unavailable$"):
            await pool.invoke("check_units", {})
        assert pool.session is successor and pool.ready.is_set() and not pool.restart.is_set()

    asyncio.run(run())


def test_paginated_registry_never_authorizes_unseen_tools(stub):
    stub.cursor = "has-another-page"

    async def run():
        pool = tools.StdioPool()
        with pytest.raises(ValueError, match="registry"):
            async with pool._connected():
                pytest.fail("only part of the registry was checked")
        assert not pool.names and not pool.ready.is_set()

    asyncio.run(run())


def test_stuck_read_revokes_only_its_own_transport(monkeypatch):
    async def run():
        pool = tools.StdioPool()
        monkeypatch.setattr(tools, "MCP_READ_TIMEOUT", tools.timedelta(seconds=0.02))

        async def blocked(*a, **kw):
            await asyncio.Event().wait()

        pool.session = SimpleNamespace(call_tool=blocked)
        pool.ready.set()
        async with asyncio.timeout(1):
            with pytest.raises(ConnectionError, match="^MCP transport unavailable$"):
                await pool.invoke("check_units", {})
        assert not pool.ready.is_set() and pool.restart.is_set()

    asyncio.run(run())
