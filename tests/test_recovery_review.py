"""Regressions for landlord changes around a lost receipt or a calendar refresh."""

import json
from unittest.mock import Mock

import pytest

from backend.booking.recovery import reconcile_pending
from tests.test_booking import Rig


@pytest.fixture
def rig(tmp_path):
    setup = Rig(tmp_path / "review.sqlite3")
    with setup.client:
        yield setup


def landlord_update(rig, draft, status):
    request_id = draft["requestId"]
    with rig.store.transaction() as db:
        row = db.execute("SELECT result FROM bookings WHERE id=?", (request_id,)).fetchone()
        receipt = {**json.loads(row["result"]), "status": status}
        db.execute("UPDATE bookings SET result=? WHERE id=?", (json.dumps(receipt), request_id))


def test_reconcile_after_another_tenant_observes_closure(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    monkeypatch.setattr(rig.provider, "deliver", Mock(side_effect=TimeoutError))
    assert rig.confirm(draft).status_code == 202
    landlord_update(rig, draft, "CANCELLED")
    assert draft["slot"] in rig.slots(rig.session("乙"))
    assert not rig.rows("booking_holds") and len(rig.rows("booking_history")) == 1
    assert rig.view(sid)["bookingOperation"]["status"] == "VERIFYING"
    submit = Mock(side_effect=AssertionError("recovery must not resubmit"))
    monkeypatch.setattr(rig.provider, "submit_booking", submit)
    service = rig.client.app.state.booking
    assert reconcile_pending(service, batch=1) == {"COMPLETED": 1}
    assert reconcile_pending(service) == {}
    view = rig.view(sid)
    assert view["booking"]["status"] == "CANCELLED" and not view["draft"]
    assert view["bookingOperation"]["booking"] == view["booking"]
    submit.assert_not_called()


@pytest.mark.parametrize("status", ["ACCEPTED", "CANCELLED"])
def test_calendar_updates_current_receipt_once_and_preserves_new_draft(rig, status):
    sid, other = rig.session(), rig.session()
    draft = rig.preview(sid)
    rig.confirm(draft).raise_for_status()
    new_card = rig.preview(sid, "U103")
    before = rig.view(sid)
    landlord_update(rig, draft, status)
    other_calendar = rig.client.get(f"/sessions/{other}/calendar").raise_for_status().json()
    assert other_calendar["bookings"][0]["status"] == status
    assert "view" not in other_calendar and rig.view(other)["booking"] is None
    assert rig.view(sid) == before
    path = f"/sessions/{sid}/calendar"
    calendar = rig.client.get(path).raise_for_status().json()
    view = rig.view(sid)
    assert calendar["view"]["version"] == view["version"] == before["version"] + 1
    assert view["booking"] == calendar["bookings"][0] == calendar["view"]["booking"]
    assert view["booking"]["status"] == status
    assert view["draft"] == new_card and view["bookingOperation"] is None
    assert "view" not in rig.client.get(path).raise_for_status().json()
    assert rig.view(sid) == view


def test_confirm_replay_observes_acceptance_without_calendar_or_poll(rig):
    sid = rig.session()
    draft = rig.preview(sid)
    first = rig.confirm(draft).raise_for_status().json()
    landlord_update(rig, draft, "ACCEPTED")
    replay = rig.confirm(draft).raise_for_status().json()
    expected = {**first["booking"], "status": "ACCEPTED"}
    assert replay["booking"] == replay["bookingOperation"]["booking"] == expected
    assert rig.view(sid)["booking"] == expected
    assert len(rig.rows("bookings")) == 1
    assert rig.confirm(draft).raise_for_status().json() == replay
