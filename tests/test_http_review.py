"""HTTP and ASGI boundary regressions. Each test uses a fresh local-only store."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

from backend import graph
from backend.catalog import SHANGHAI

API = "/api/agent/v1"
NOW = datetime(2026, 12, 15, 10, tzinfo=SHANGHAI)
QUERY = "杭州滨江整租，月租3200以内，通勤到江陵路站35分钟"
INTERNAL = {"routeMemo", "actions", "lastMessageId"}


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_PARSER", "local")
    monkeypatch.setenv("RENT_SECURE_COOKIE", "0")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    from backend.app import create_app

    def factory(**kwargs):
        return create_app(tmp_path / "case.sqlite3", clock=lambda: NOW, **kwargs)

    return factory


@pytest.fixture
def client(build):
    with TestClient(build()) as c:
        yield c


def start(client, profile="甲"):
    client.post(API + "/profiles/activate", json={"profile": profile}).raise_for_status()
    data = client.post(API + "/sessions", json={"profile": profile}).raise_for_status().json()
    return API + "/sessions/" + data["sessionId"]


def request_body(text, version=0):
    return {"clientMessageId": str(uuid4()), "text": text, "version": version}


def chat(client, path, text=QUERY):
    view = client.get(path).raise_for_status().json()
    reply = client.post(path + "/runs", json=request_body(text, view["version"])).raise_for_status()
    last = json.loads(
        [line[6:] for line in reply.text.splitlines() if line.startswith("data: ")][-1]
    )
    assert last["type"] == "completed"
    return last["view"]


def preview(client, path):
    v = chat(client, path)
    slot = client.get(path + "/slots/U102").raise_for_status().json()["slots"][0]
    return (
        client.post(
            path + "/drafts",
            json={"slot": slot, "version": v["version"], "unitId": "U102"},
        )
        .raise_for_status()
        .json()
    )


def decide(client, draft, action="confirm", **extra):
    body = {k: draft[k] for k in ("draftVersion", "confirmationToken")}
    return client.post(
        API + "/booking-drafts/" + draft["draftId"] + "/" + action,
        json={**body, **extra},
    )


def counts(store):
    with store.transaction() as db:
        return {
            k: db.execute("SELECT count(*) AS n FROM " + k).fetchone()["n"]
            for k in ("bookings", "booking_holds", "active_runs", "turns")
        }


@pytest.mark.parametrize(
    "question", ["请不要删除我的安静偏好", "如何删除安静偏好？", "不要忘记安静偏好"]
)
def test_preference_question_or_negation_does_not_delete(client, question):
    path = start(client)
    chat(client, path, "请记住我喜欢安静")
    url = API + "/preferences?sessionId=" + path.rsplit("/", 1)[-1]
    before = client.get(url).raise_for_status().json()["preferences"]
    assert before == [{"key": "quiet", "value": True, "version": 1}]
    chat(client, path, question)
    assert client.get(url).raise_for_status().json()["preferences"] == before


def test_remembering_future_budget_keeps_current_result_and_preview_consistent(client):
    path = start(client)
    old = preview(client, path)
    saved = chat(client, path, "请记住我预算2000元")
    assert saved["filters"] == old["filters"]
    assert saved["filters"]["budget"] == 3200
    assert saved["units"] == old["units"] and saved["listVersion"] == old["listVersion"]
    assert saved["draft"]["draftId"] == old["draft"]["draftId"]
    assert "本次筛选保持不变" in saved["messages"][-1]["text"]
    new_path = start(client)
    assert client.get(new_path).json()["filters"]["budget"] == 2000
    assert not chat(client, new_path, "滨江整租")["units"]


@pytest.mark.parametrize("action", ["preview", "confirm", "dismiss", "pending"])
def test_booking_view_exposes_only_public_fields(client, action, monkeypatch):
    path = start(client)
    result = preview(client, path)
    if action != "preview":
        if action == "pending":
            monkeypatch.setattr(
                client.app.state.booking.provider,
                "deliver",
                Mock(side_effect=TimeoutError),
            )
        response = decide(client, result["draft"], "dismiss" if action == "dismiss" else "confirm")
        assert response.status_code == (202 if action == "pending" else 200)
        result = response.json()
    public = client.get(path).raise_for_status().json()
    assert not INTERNAL.intersection(public)
    assert not INTERNAL.intersection(result)
    assert result == public


@pytest.mark.parametrize(
    "terms",
    [
        {},
        {"feeFen": 0},
        {
            "feeFen": False,
            "termsVersion": 1,
            "feeNote": "模拟看房申请免费，提交时无需支付。",
        },
    ],
)
def test_missing_or_malformed_terms_must_block_submission(client, monkeypatch, terms):
    path = start(client)
    draft = preview(client, path)["draft"]
    monkeypatch.setattr(client.app.state.booking.provider, "terms", lambda uid: terms)
    reply = decide(client, draft)
    assert reply.status_code in {409, 503}
    assert counts(client.app.state.store)["bookings"] == 0


def test_unverified_preview_terms_cannot_issue_a_confirmation(client, monkeypatch):
    path = start(client)
    v = chat(client, path)
    slot = client.get(path + "/slots/U102").json()["slots"][0]
    monkeypatch.setattr(client.app.state.booking.provider, "terms", lambda uid: {})
    reply = client.post(
        path + "/drafts", json={"slot": slot, "version": v["version"], "unitId": "U102"}
    )
    assert reply.status_code in {409, 503}
    assert client.get(path).json()["draft"] is None


async def dispatch(app, owner, sid, body, send):
    payload = json.dumps(body).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "path": f"{API}/sessions/{sid}/runs",
        "scheme": "http",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"cookie", f"ra_device={owner}".encode()),
        ],
    }

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    await app(scope, receive, send)


def test_cancel_during_session_claim_releases_database_lease(build, monkeypatch):
    async def scenario():
        app = build()
        async with app.router.lifespan_context(app):
            store = app.state.store
            owner = "b" * 43
            sid = store.new(owner, "甲")["sessionId"]
            loop = asyncio.get_running_loop()
            acquired = asyncio.Event()
            resume = Event()
            original = store.claim

            def pause(*args, **kwargs):
                value = original(*args, **kwargs)
                loop.call_soon_threadsafe(acquired.set)
                assert resume.wait(5)
                return value

            async def send(_):
                pass

            monkeypatch.setattr(store, "claim", pause)
            task = asyncio.create_task(dispatch(app, owner, sid, request_body(QUERY), send))
            try:
                await asyncio.wait_for(acquired.wait(), 3)
                task.cancel()
                await asyncio.sleep(0)
            finally:
                resume.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            # The read takes the same SQLite writer lock, so the worker must have
            # completed or rolled back its transaction before the assertion.
            state = await asyncio.to_thread(counts, store)
            assert state["active_runs"] == 0
            assert state["turns"] == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("frame", ["progress", "candidates", "completed"])
def test_stream_disconnect_recovery_and_exactly_once_commit(build, frame):
    async def scenario():
        app = build()
        async with app.router.lifespan_context(app):
            store = app.state.store
            owner = "c" * 43
            sid = store.new(owner, "甲")["sessionId"]
            message = request_body(QUERY)
            sent = []

            async def cut(message):
                if message["type"] == "http.response.body" and message["body"].startswith(
                    f"event: {frame}".encode()
                ):
                    raise BrokenPipeError

            async def collect(message):
                if message["type"] == "http.response.body":
                    sent.append(message["body"])

            with pytest.raises((ClientDisconnect, BrokenPipeError)):
                await dispatch(app, owner, sid, message, cut)
            state = counts(store)
            assert state["active_runs"] == 0
            assert state["turns"] == int(frame != "progress")
            await dispatch(app, owner, sid, message, collect)
            assert b"event: completed" in b"".join(sent)
            assert counts(store) == {
                "turns": 1,
                "active_runs": 0,
                "booking_holds": 0,
                "bookings": 0,
            }

    asyncio.run(scenario())


def test_separate_browsers_with_same_profile_cannot_access_each_other(build):
    with TestClient(build()) as first, TestClient(build()) as other:
        a = start(first)
        b = start(other)
        sid = a.rsplit("/", 1)[-1]
        chat(first, a, "请记住我喜欢安静")
        draft = preview(first, a)["draft"]
        before = counts(first.app.state.store)
        assert other.get(API + "/preferences?sessionId=" + b.rsplit("/", 1)[-1]).json() == {
            "preferences": []
        }
        for reply in (
            other.get(a),
            other.post(a + "/runs", json=request_body(QUERY)),
            other.get(a + "/calendar"),
            other.get(a + "/slots/U102"),
            other.post(
                a + "/drafts",
                json={"slot": draft["slot"], "unitId": "U102", "version": 1},
            ),
            other.put(
                API + "/preferences/quiet?sessionId=" + sid,
                json={"value": False, "version": 1},
            ),
            other.request(
                "DELETE",
                API + "/preferences/quiet?sessionId=" + sid,
                json={"version": 1},
            ),
            decide(other, draft),
            decide(other, draft, "dismiss"),
            other.get(API + "/booking-operations/" + draft["operationId"]),
        ):
            assert reply.status_code == 404
            assert set(reply.json()) == {"detail"}
            assert draft["confirmationToken"] not in reply.text
        assert counts(first.app.state.store) == before
        assert (
            first.get(API + "/preferences?sessionId=" + sid).json()["preferences"][0]["value"]
            is True
        )
        decide(first, draft).raise_for_status()
        assert other.get(API + "/booking-operations/" + draft["operationId"]).status_code == 404
        assert other.get(b + "/calendar").json()["bookings"] == []


def test_switch_back_restores_only_own_waiting_card(client):
    a = start(client)
    draft = preview(client, a)["draft"]
    b = start(client, "乙")
    assert client.get(a).status_code == 404
    assert decide(client, draft).status_code == 404
    own = preview(client, b)["draft"]
    assert own["draftId"] != draft["draftId"]
    client.post(API + "/profiles/activate", json={"profile": "甲"}).raise_for_status()
    assert client.get(b).status_code == 404
    assert client.get(a).json()["draft"] == draft
    assert decide(client, own).status_code == 404
    decide(client, draft).raise_for_status()
    client.post(API + "/profiles/activate", json={"profile": "乙"}).raise_for_status()
    assert decide(client, own).status_code == 409
    assert counts(client.app.state.store)["bookings"] == 1


def test_existing_card_rejects_cross_site_and_invalid_requests_without_echo(client):
    path = start(client)
    draft = preview(client, path)["draft"]
    body = {key: draft[key] for key in ("confirmationToken", "draftVersion")}
    url = API + "/booking-drafts/" + draft["draftId"] + "/confirm"
    blocked = client.post(url, json=body, headers={"Sec-Fetch-Site": "cross-site"})
    assert blocked.status_code == 403
    malformed = client.post(url, json={**body, "unitId": "U103"})
    assert malformed.status_code == 422
    assert draft["confirmationToken"] not in blocked.text + malformed.text
    assert counts(client.app.state.store)["bookings"] == 0
    assert client.get(path).json()["draft"] == draft


def test_chat_in_flight_blocks_replay_other_chat_and_confirmation(build):
    entered, release = Event(), Event()

    class SlowOnce:
        calls = 0

        async def astream(self, inputs, **kwargs):
            self.calls += 1
            if inputs["text"] == "为什么推荐":
                entered.set()
                assert await asyncio.to_thread(release.wait, 8)
            async for patch in graph.agent.astream(inputs, **kwargs):
                yield patch

    flow = SlowOnce()
    with (
        TestClient(build(workflow=flow)) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        path = start(client)
        draft = preview(client, path)["draft"]
        v = client.get(path).json()
        body = request_body("为什么推荐", v["version"])
        first = pool.submit(client.post, path + "/runs", json=body)
        try:
            assert entered.wait(5)
            assert client.post(path + "/runs", json=body).status_code == 409
            assert (
                client.post(
                    path + "/runs", json=request_body("比较这两套", v["version"])
                ).status_code
                == 409
            )
            assert decide(client, draft).status_code == 409
            assert counts(client.app.state.store)["bookings"] == 0
        finally:
            release.set()
        assert "event: completed" in first.result(timeout=8).text
        assert "event: completed" in client.post(path + "/runs", json=body).text
        assert flow.calls == 2
        assert counts(client.app.state.store)["turns"] == 2
        assert decide(client, draft).status_code == 200


def test_parallel_confirm_and_dismiss_linearize_to_one_final_state(client):
    path = start(client)
    draft = preview(client, path)["draft"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(decide, client, draft, action) for action in ("confirm", "dismiss")]
        outcomes = [job.result(timeout=8).status_code for job in requests]
    assert sorted(outcomes) == [200, 409]
    v = client.get(path).raise_for_status().json()
    assert v["draft"] is None
    expected = "COMPLETED" if outcomes[0] == 200 else "DISMISSED"
    assert v["bookingOperation"]["status"] == expected
    assert counts(client.app.state.store)["bookings"] == int(outcomes[0] == 200)
    assert counts(client.app.state.store)["booking_holds"] == 0
