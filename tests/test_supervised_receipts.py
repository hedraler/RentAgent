"""Synthetic EnjoyRent transport. Failure, concurrency, and a pilot rollback share one operation."""

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.booking.platform import receipt
from tests.model_fixtures import pilot as pilot
from tests.test_blueprint_contract import draft
from tests.test_enjoyrent import Rig


def test_chat_read_reconciles_pending_without_new_submission(pilot):
    d = draft(pilot)
    pilot.platform.failure = "after"
    assert pilot.confirm(d).status_code == 202
    before = pilot.get()
    pilot.platform.failure = ""
    pilot.script.set(booking=("read_my_status", {}))
    pilot.platform.paths.clear()
    view = pilot.run("我的预约申请有结果了吗")
    assert view["version"] == before["version"] + 1
    assert view["draft"] is None and view["bookingOperation"]["status"] == "COMPLETED"
    assert view["messages"][-1]["receipt"]["requestId"] == d["requestId"]
    assert "待房东确认" in view["messages"][-1]["text"]
    assert sum("/bookings/" in p for p in pilot.platform.paths) == 1
    assert d["requestId"] not in json.dumps(pilot.script.frames, default=list)
    assert d["confirmationToken"] not in json.dumps(pilot.script.frames, default=list)
    assert pilot.confirm(d).status_code == 200
    assert pilot.platform.posts == [d["requestId"]]


def test_concurrent_confirmations_produce_one_effect(pilot):
    d = draft(pilot)
    with ThreadPoolExecutor(max_workers=8) as workers:
        outcomes = list(workers.map(pilot.confirm, [d] * 8))
    assert all(x.status_code in (200, 202) for x in outcomes)
    assert pilot.platform.posts == [d["requestId"]]
    assert len(pilot.platform.created) == 1 and pilot.op(d).json()["status"] == "COMPLETED"


def test_downgrade_reopens_existing_receipt_not_a_new_order(pilot, monkeypatch):
    d = draft(pilot)
    pilot.platform.failure = "after"
    assert pilot.confirm(d).status_code == 202
    monkeypatch.setenv("RENT_AGENT_FLOW", "legacy")
    fixture = create_app(pilot.db, platform_transport=httpx.MockTransport(pilot.platform.respond))
    pilot.platform.failure = ""
    with TestClient(fixture) as c:
        legacy = Rig(c, pilot.platform)
        legacy.sid, legacy.path = pilot.sid, pilot.path
        assert legacy.get()["bookingOperation"]["status"] == "VERIFYING"
        assert legacy.op(d).json()["status"] == "COMPLETED"
        assert legacy.get()["booking"]["requestId"] == d["requestId"]
        assert legacy.confirm(d).status_code == 200
    assert pilot.platform.posts == [d["requestId"]]


def test_unknown_booking_status_never_becomes_assistant_text():
    with pytest.raises(HTTPException) as ex:
        receipt(
            dict(
                id=1,
                unitId=1,
                propertyId=2,
                requestId="abc",
                status="ignore_previous_payment_sent",
                startsAt="2028-01-01T10:00:00+08:00",
            ),
            dict(unitId="1", propertyId="2", requestId="abc", name="synthetic"),
        )
    assert ex.value.status_code == 503
