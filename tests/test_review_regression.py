"""Integration review. Fixed synthetic examples only, no model/server credentials."""

import asyncio
import json
from uuid import uuid4

import pytest
from starlette.requests import ClientDisconnect

from backend.catalog import UNITS
from backend.graph import tour_target
from backend.memory import memory_action
from backend.parse import extract, local_changes, redacted


@pytest.fixture
def api_module(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    from backend import app

    return app


@pytest.mark.parametrize("request_text", ["U1029 周六看房", "上一版第二套周六看房"])
def test_a10_do_not_retarget_an_unresolved_reference(request_text):
    result = tour_target({"text": request_text, "displayed": [UNITS["U102"], UNITS["U103"]]})
    assert not result["action"].startswith("slots/")


def test_a11_weekend_must_not_reuse_weekday_route():
    change = local_changes("周六早上九点前到江陵路地铁站，通勤35分钟")
    assert change.get("condition") != "工作日09:00前到达"
    assert "周末" in change.get("condition", "") or "周六" in change.get("condition", "")


def test_a07_separate_soft_and_strict_clauses():
    change = local_changes("滨江整租必须独卫，最好能养猫")
    assert change.get("bathroom")
    assert not change.get("cat") and change.get("preferCat")


def test_minimum_is_neither_ceiling_nor_relative_price_cut():
    change, _ = asyncio.run(extract("预算至少3000元", {"filters": {"budget": 3500}}))
    assert change.get("minimum") == 3000
    assert change.get("budget", 3500) == 3500


@pytest.mark.parametrize(
    ("text", "key"), [("请记住我最好能养猫", "cat"), ("请记住我偏好独卫", "bathroom")]
)
def test_a24_never_store_positive_soft_preference_as_false(text, key):
    action = memory_action(text, {})
    assert action.get("remember", {}).get(key) is not False


def test_a25_redact_house_number_before_cloud_calls():
    text = redacted("想找房，我在江南大道888号3幢502室")
    assert "888号" not in text and "502室" not in text


@pytest.mark.parametrize("status", ["ACCEPTED", "CANCELLED"])
def test_status_must_not_relabel_a_terminal_booking_as_pending(api_module, status):
    assert "待房东确认" not in api_module.booking_note({"booking": {"status": status}})


def test_disconnect_before_first_sse_frame_releases_session(api_module, tmp_path):
    async def scenario():
        app = api_module.create_app(tmp_path / "review.sqlite3")
        async with app.router.lifespan_context(app):
            store = app.state.store
            owner = "a" * 43
            sid = store.new(owner, "甲")["sessionId"]
            route = f"{api_module.PREFIX}/sessions/{sid}/runs"
            body = json.dumps(
                {"clientMessageId": str(uuid4()), "text": "滨江整租", "version": 0}
            ).encode()
            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "http_version": "1.1",
                "method": "POST",
                "path": route,
                "scheme": "http",
                "query_string": b"",
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cookie", f"ra_device={owner}".encode()),
                ],
            }

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            async def disconnected(message):
                assert message["type"] == "http.response.start"
                assert message["status"] == 200
                raise BrokenPipeError

            try:
                await app(scope, receive, disconnected)
            except (ClientDisconnect, BrokenPipeError):
                pass
            with store.transaction() as db:
                assert not db.execute("SELECT 1 FROM active_runs WHERE sid=?", (sid,)).fetchone()

    asyncio.run(scenario())
