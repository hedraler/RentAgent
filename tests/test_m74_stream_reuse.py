"""Check HTTP/1.1 connection reuse without sockets, credentials or a model endpoint."""

import asyncio

import httpcore
import httpx
import pytest

from backend import cloud, cloud_stream

STOP = b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
DONE = b"data: [DONE]\n\n"
BODY = STOP + DONE
HEADER = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
FIXED = HEADER + b"Content-Length: %d\r\n\r\n" % len(BODY) + BODY
CHUNK = HEADER + b"Transfer-Encoding: chunked\r\n\r\n%x\r\n" % len(BODY) + BODY + b"\r\n"


async def read(response):
    return [text async for text in cloud_stream.parse(response, {})]


def client_for(network):
    transport = httpx.AsyncHTTPTransport(trust_env=False)
    # Use the actual HTTP/1.1 parser and pool. Only the network is replaced.
    transport._pool = httpcore.AsyncConnectionPool(network_backend=network, max_connections=1)
    return httpx.AsyncClient(transport=transport, trust_env=False)


@pytest.mark.parametrize("chunked", [False, True])
def test_two_completed_streams_share_one_http11_connection(chunked):
    frames = [CHUNK, b"0\r\n\r\n"] if chunked else [FIXED]

    class Network(httpcore.AsyncMockBackend):
        connections = 0

        async def connect_tcp(self, *args, **kwargs):
            self.connections += 1
            return await super().connect_tcp(*args, **kwargs)

    async def run():
        network = Network(frames * 2)
        async with client_for(network) as client:
            for _ in range(2):
                async with client.stream("POST", "http://mock.invalid/") as response:
                    assert await read(response) == ["ok"]
            assert network.connections == 1

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["stall", "disconnect", "extra", "outer_deadline"])
def test_incomplete_http_tail_releases_the_only_pool_slot(monkeypatch, mode):
    class FirstStream(httpcore.AsyncMockStream):
        async def read(self, *args, **kwargs):
            if not self._buffer and mode in {"stall", "outer_deadline"}:
                await asyncio.Event().wait()
            return await super().read(*args, **kwargs)

    first = FirstStream([CHUNK, b"1\r\nx\r\n"] if mode == "extra" else [CHUNK])

    class Network(httpcore.AsyncMockBackend):
        connections = 0

        async def connect_tcp(self, *args, **kwargs):
            self.connections += 1
            if self.connections == 1:
                return first
            return await super().connect_tcp(*args, **kwargs)

    async def run():
        network = Network([FIXED])
        async with client_for(network) as client, asyncio.timeout(2):
            async with client.stream("POST", "http://mock.invalid/") as response:
                if mode == "outer_deadline":
                    monkeypatch.setattr(cloud_stream, "HTTP_FINISH_SECONDS", 1)
                    with pytest.raises(TimeoutError):
                        async with asyncio.timeout(0.02):
                            await read(response)
                else:
                    assert await read(response) == ["ok"]
            assert first._closed
            async with client.stream("POST", "http://mock.invalid/") as response:
                assert await read(response) == ["ok"]
            assert network.connections == 2

    asyncio.run(run())


class Tail:
    def __init__(self, body=BODY, mode="stall"):
        self.body, self.mode = body, mode
        self.entered = asyncio.Event()
        self.closed = False

    async def aiter_bytes(self):
        try:
            yield self.body
            self.entered.set()
            if self.mode == "stall":
                await asyncio.Event().wait()
            elif self.mode == "broken":
                raise httpx.ReadError("dropped after terminal event")
            else:
                yield b'data: {"choices":[{"delta":{"content":"extra"}}]}\n\n'
                pytest.fail("read beyond the first unexpected transport fragment")
        finally:
            self.closed = True


@pytest.mark.parametrize("mode", ["stall", "broken", "extra"])
def test_transport_tail_cannot_extend_or_reject_a_complete_reply(monkeypatch, mode):
    async def run():
        source = Tail(mode=mode)
        marks = []

        def observed(name):
            assert not source.entered.is_set()
            marks.append(name)

        monkeypatch.setattr(cloud_stream, "mark", observed)
        async with asyncio.timeout(1):
            assert await read(source) == ["ok"]
        assert source.entered.is_set() and source.closed
        assert marks == ["upstreamEnd", "upstreamFirst", "upstreamDone"]

    asyncio.run(run())


def test_caller_cancellation_wins_during_transport_finish():
    async def run():
        source = Tail()
        async with asyncio.timeout(1):
            task = asyncio.create_task(read(source))
            await source.entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert source.closed

    asyncio.run(run())


@pytest.mark.parametrize("body", [DONE, STOP + b"data: bad\n\n", b"x" * 512_001])
def test_no_extra_read_for_rejected_stream(body):
    async def run():
        source = Tail(body)
        async with asyncio.timeout(1):
            with pytest.raises((cloud.CloudError, ValueError)):
                await read(source)
        assert not source.entered.is_set()

    asyncio.run(run())
