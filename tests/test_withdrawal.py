"""Inventory release, durable replay and scope of simulated booking withdrawals."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from uuid import uuid4

import pytest

from backend import catalog
from tests.test_booking import Rig


@pytest.fixture
def rig(tmp_path):
    setup = Rig(tmp_path / "withdraw.sqlite3")
    with setup.client:
        yield setup


def withdraw(rig, sid, request_id, **body):
    return rig.client.post(
        f"/sessions/{sid}/bookings/{request_id}/withdraw", json=body or {"confirmed": True}
    )


def calendar(rig, sid):
    return rig.client.get(f"/sessions/{sid}/calendar").raise_for_status().json()["bookings"]


def test_explicit_confirmation_and_private_request_only(rig, monkeypatch):
    sid, other = rig.session(), rig.session("乙")
    draft = rig.preview(sid)
    request = draft["requestId"]
    receipt = rig.confirm(draft).json()["booking"]
    monkeypatch.setattr(catalog, "read_tool", Mock(side_effect=AssertionError))
    url = f"/sessions/{sid}/bookings/{request}/withdraw"
    for body in (
        {},
        {"confirmed": False},
        {"confirmed": 1},
        {"confirmed": "true"},
        {"confirmed": True, "owner": rig.device},
        {"confirmed": None},
    ):
        assert rig.client.post(url, json=body).status_code == 422
    assert rig.client.get(url).status_code == 405
    assert withdraw(rig, sid, "bad").status_code == 422
    for key in (draft["draftId"], receipt["id"], str(uuid4())):
        assert withdraw(rig, sid, key).status_code == 404
    assert withdraw(rig, other, request).status_code == 404
    rig.profile = "乙"
    assert withdraw(rig, sid, request).status_code == 404
    rig.profile = "甲"
    rig.client.cookies.set("ra_device", "another-device")
    assert withdraw(rig, sid, request).status_code == 404
    assert len(rig.rows("bookings")) == 1 and not rig.rows("booking_history")


def test_cross_session_concurrent_retries_rebook_and_replay(rig):
    sid, later, other = rig.session(), rig.session(), rig.session("乙")
    draft = rig.preview(sid)
    receipt = rig.confirm(draft).json()["booking"]
    request = draft["requestId"]
    new_card = rig.preview(sid, "U103")
    with ThreadPoolExecutor(max_workers=4) as threads:
        responses = list(threads.map(lambda s: withdraw(rig, s, request), [sid, later] * 2))
    expected = {**receipt, "status": "WITHDRAWN"}
    assert all(
        r.raise_for_status().json() == {"booking": expected, "simulated": True} for r in responses
    )
    assert rig.view(sid)["booking"] == expected and rig.view(sid)["draft"] == new_card
    assert rig.view(later)["booking"] is None
    assert calendar(rig, later) == [expected] and calendar(rig, other) == []
    assert withdraw(rig, other, request).status_code == 404
    assert draft["slot"] in rig.slots(other) and draft["slot"] in rig.slots(later, "U103")
    assert not rig.rows("bookings") and len(rig.rows("booking_history")) == 1
    second = rig.preview(sid)
    assert second["slot"] == draft["slot"]
    active = rig.confirm(second).json()["booking"]
    assert withdraw(rig, later, request).json()["booking"] == expected
    assert rig.confirm(draft).json()["booking"] == expected
    assert rig.operation(draft).json()["booking"] == expected
    assert rig.view(sid)["booking"] == active
    assert draft["slot"] not in rig.slots(other)
    assert len(rig.rows("bookings")) == 1 and len(calendar(rig, later)) == 2
    assert withdraw(rig, later, second["requestId"]).status_code == 200
    assert len(rig.rows("booking_history")) == 2 and not rig.rows("bookings")


def test_two_sessions_withdraw_each_others_requests(rig):
    first, second = rig.session(), rig.session()
    a = rig.confirm(rig.preview(first)).json()["booking"]
    b = rig.confirm(rig.preview(second)).json()["booking"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda pair: withdraw(rig, *pair),
                [(first, b["requestId"]), (second, a["requestId"])],
            )
        )
    assert all(r.status_code == 200 for r in responses)
    for sid, original in [(first, a), (second, b)]:
        assert rig.view(sid)["booking"] == {**original, "status": "WITHDRAWN"}
    assert len(rig.rows("booking_history")) == 2 and not rig.rows("bookings")


@pytest.mark.parametrize("status", ["ACCEPTED", "CANCELLED", "REJECTED", "WITHDRAWN"])
def test_business_status_transition_preserves_history_and_releases_only_closed(rig, status):
    sid = rig.session()
    draft = rig.preview(sid)
    rig.confirm(draft).raise_for_status()
    (row,) = rig.rows("bookings")
    receipt = {**json.loads(row["result"]), "status": status}
    with rig.store.transaction() as db:
        db.execute("UPDATE bookings SET result=? WHERE id=?", (json.dumps(receipt), row["id"]))
    released = status != "ACCEPTED"
    assert (draft["slot"] in rig.slots(rig.session("乙"))) == released
    assert len(rig.rows("booking_history")) == int(released)
    assert len(rig.rows("bookings")) == int(not released)
    assert withdraw(rig, sid, row["id"]).status_code == (200 if status == "WITHDRAWN" else 409)
    assert rig.operation(draft).json()["booking"]["status"] == status
    assert rig.confirm(draft).json()["booking"]["status"] == status
    assert calendar(rig, sid)[0]["status"] == status


def test_lost_submission_then_withdraw_and_recover_after_restart(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    monkeypatch.setattr(rig.provider, "deliver", Mock(side_effect=TimeoutError))
    assert rig.confirm(draft).status_code == 202
    assert rig.rows("booking_holds")
    request = draft["requestId"]
    assert calendar(rig, sid)[0]["requestId"] == request
    withdraw(rig, rig.session(), request).raise_for_status()  # Drop the first response.
    assert not rig.rows("booking_holds") and not rig.rows("bookings")
    assert rig.view(sid)["draft"] is None
    fresh = Rig(rig.store.path)
    with fresh.client:
        monkeypatch.setattr(fresh.provider, "submit_booking", Mock(side_effect=AssertionError))
        booking = withdraw(fresh, sid, request).json()["booking"]
        assert booking["status"] == "WITHDRAWN" and "snapshotHash" not in booking
        assert fresh.operation(draft).json()["booking"] == booking
        assert fresh.confirm(draft).json()["booking"] == booking
        assert fresh.slots(sid)[0] == draft["slot"]
        assert len(fresh.rows("booking_history")) == 1


def test_error_after_archiving_rolls_back_release(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    original = rig.confirm(draft).json()["booking"]
    with monkeypatch.context() as scoped:
        scoped.setattr(rig.store, "save", Mock(side_effect=RuntimeError("failure")))
        with pytest.raises(RuntimeError, match="failure"):
            withdraw(rig, sid, draft["requestId"])
    assert calendar(rig, sid) == [original]
    assert not rig.rows("booking_history") and draft["slot"] not in rig.slots(sid)
    assert withdraw(rig, sid, draft["requestId"]).status_code == 200


@pytest.mark.parametrize("identifier", [uuid4().hex, str(uuid4()), "original"])
def test_legacy_booking_without_operation_or_extended_result(rig, identifier):
    sid = rig.session()
    original = {"id": identifier, "status": "REQUESTED"}
    slot = rig.slots(sid)[0]
    with rig.store.transaction() as db:
        db.execute(
            "INSERT INTO bookings VALUES(?,?,?,?,?,?)",
            (identifier, rig.device + "甲", sid, "U102", slot, json.dumps(original)),
        )
        view = rig.store.read(db, rig.device, sid)
        view["booking"] = original
        rig.store.save(db, view)
    item = calendar(rig, sid)[0]
    assert item["requestId"] == identifier and item["unitId"] == "U102" and item["slot"] == slot
    reply = withdraw(rig, rig.session(), identifier)
    if identifier == "original":
        assert reply.status_code == 422 and calendar(rig, sid) == [item]
    else:
        assert reply.json()["booking"]["status"] == "WITHDRAWN"
        assert calendar(rig, sid) == [rig.view(sid)["booking"]]
        assert slot in rig.slots(sid) and len(rig.rows("booking_history")) == 1
