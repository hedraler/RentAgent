"""Offline SSE lifecycle checks using the real app, an isolated DB and fixture responses."""

import asyncio
import json
from contextlib import contextmanager
from threading import Event

import httpx
import pytest

from backend import cloud, cloud_stream
from backend.app import PREFIX
from backend.telemetry import current_run
from tests.model_fixtures import send
from tests.test_m74_response import flowing, natural, tenant  # noqa: F401


@pytest.fixture
def one_slot(monkeypatch):
    monkeypatch.setenv("RENT_AGENT_SLOTS", "1")


def terminal(response):
    lines = response.raise_for_status().text.splitlines()
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")][-1]


def local_client(p, app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers=p.client.headers,
    )


def test_stalled_failure_does_not_hold_session_or_workflow_slot(one_slot, flowing):  # noqa: F811
    p = flowing.p
    turn = flowing.turn()
    before = p.get()
    flowing.output[-1] = cloud.CloudError("network_error")

    async def scenario():
        stalled, resume = asyncio.Event(), asyncio.Event()

        async def proxy(scope, receive, send):
            async def slow(message):
                if message.get("body", b"").startswith(b"event: failed\n") and not stalled.is_set():
                    stalled.set()
                    await resume.wait()
                await send(message)

            await p.app(scope, receive, slow)

        async with local_client(p, proxy) as client:
            first = asyncio.create_task(client.post(p.path + "/runs", json=turn))
            try:
                await asyncio.wait_for(stalled.wait(), 5)
                marker = p.path + "?pending=" + turn["clientMessageId"]
                pending = (await client.get(marker)).raise_for_status().json()
                assert pending["messages"] == before["messages"]
                flowing.output = ["重新核对完成。"]
                other = (await client.post(PREFIX + "/sessions", json={})).raise_for_status().json()
                path = PREFIX + "/sessions/" + other["sessionId"] + "/runs"
                next_turn = terminal(await client.post(path, json=turn))
                outcome = next_turn["data"].get("reason", next_turn["type"])
                assert (pending["pendingRun"], outcome) == (False, "completed")
                retry = terminal(await client.post(p.path + "/runs", json=turn))
                assert retry["type"] == "completed"
            finally:
                resume.set()
                assert terminal(await asyncio.wait_for(first, 3))["type"] == "failed"

    p.client.portal.call(scenario)
    final = p.get()
    assert final["version"] == before["version"] + 1
    assert len(final["messages"]) == len(before["messages"]) + 2
    assert final["messages"][-2]["id"] == turn["clientMessageId"]
    assert final["messages"][-1]["text"] == "重新核对完成。"


def test_cancelled_stop_request_still_closes_revoked_writer(flowing, monkeypatch):  # noqa: F811
    p = flowing.p
    turn = flowing.turn()
    before = p.get()

    async def scenario():
        started, closed, committed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        unblock = Event()
        run = {}

        async def writer(http, payload):
            run["runId"] = current_run.get().run_id
            started.set()
            try:
                await asyncio.Event().wait()
                yield "不会执行。"
            finally:
                closed.set()

        monkeypatch.setattr(cloud_stream, "generate", writer)
        async with local_client(p, p.app) as client:
            first = asyncio.create_task(client.post(p.path + "/runs", json=turn))
            try:
                await asyncio.wait_for(started.wait(), 5)
                store = p.app.state.store
                transaction = store.transaction
                loop = asyncio.get_running_loop()

                @contextmanager
                def pause_after_commit():
                    with transaction() as db:
                        yield db
                    # The DB thread has already committed when its caller disappears.
                    loop.call_soon_threadsafe(committed.set)
                    assert unblock.wait(5)

                with monkeypatch.context() as patch:
                    patch.setattr(store, "transaction", pause_after_commit)
                    command = dict(command="stop", clientMessageId=turn["clientMessageId"], **run)
                    stopping = asyncio.create_task(client.post(p.path + "/runs", json=command))
                    await asyncio.wait_for(committed.wait(), 3)
                    stopping.cancel()
                    unblock.set()
                    await asyncio.gather(stopping, return_exceptions=True)
                marker = p.path + "?pending=" + turn["clientMessageId"]
                assert not (await client.get(marker)).raise_for_status().json()["pendingRun"]
                done, _ = await asyncio.wait([first], timeout=1)
                assert closed.is_set() and first in done
                assert terminal(first.result())["type"] == "failed"
            finally:
                unblock.set()
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)

    p.client.portal.call(scenario)
    assert p.get() == before and not p.platform.posts


def test_expired_lease_cannot_commit_after_idle_refresh(flowing, monkeypatch):  # noqa: F811
    p = flowing.p
    turn = flowing.turn()
    before = p.get()
    original = cloud_stream.generate

    def expire():
        # Model wall-clock expiry without a minute-long sleep or a replacement claim.
        with p.app.state.store.transaction() as db:
            changed = db.execute(
                "UPDATE active_runs SET expires_at=0 WHERE sid=? AND msgid=?",
                (p.sid, turn["clientMessageId"]),
            )
            assert changed.rowcount == 1

    async def late_writer(http, payload):
        await asyncio.to_thread(expire)
        async with local_client(p, p.app) as client:
            marker = p.path + "?pending=" + turn["clientMessageId"]
            snapshot = (await client.get(marker)).raise_for_status().json()
            assert snapshot.pop("pendingRun") is False and snapshot == before
        async for chunk in original(http, payload):
            yield chunk

    with monkeypatch.context() as patch:
        patch.setattr(cloud_stream, "generate", late_writer)
        result = send(p, turn)
    assert result[-1]["type"] == "failed" and result[-1]["data"]["httpStatus"] == 409
    assert p.get() == before
    assert send(p, turn)[-1]["type"] == "completed"
    assert p.get()["version"] == before["version"] + 1
