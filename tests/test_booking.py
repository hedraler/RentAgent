"""A17–A23. Fixed Shanghai time, local MCP and a fresh database per scenario."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import catalog
from backend.booking import install_booking
from backend.booking.provider import Changed, Lookup
from backend.identity import active_profile
from backend.storage import DemoStore


class Rig:
    now = datetime(2026, 12, 15, 10, tzinfo=catalog.SHANGHAI)
    profile = None
    device = "local-demo-device"

    def __init__(self, path):
        self.store = DemoStore(path)
        self.store.initialize()
        app = FastAPI()

        @app.middleware("http")
        async def identity(request, call_next):
            key = active_profile.set(self.profile)
            try:
                return await call_next(request)
            finally:
                active_profile.reset(key)

        self.provider = install_booking(app, self.store, "", clock=lambda: self.now).provider
        self.client = TestClient(app)
        self.client.cookies.set("ra_device", self.device)

    def session(self, profile="甲"):
        view = self.store.new(self.device, profile)
        view["units"] = [catalog.public(catalog.UNITS[uid]) for uid in ("U102", "U103")]
        with self.store.transaction() as db:
            self.store.save(db, view)
        return view["sessionId"]

    def view(self, sid):
        with self.store.transaction() as db:
            return self.store.read(db, self.device, sid)

    def slots(self, sid, uid="U102"):
        return self.client.get(f"/sessions/{sid}/slots/{uid}").raise_for_status().json()["slots"]

    def preview(self, sid, uid="U102", index=0):
        body = {
            "unitId": uid,
            "slot": self.slots(sid, uid)[index],
            "version": self.view(sid)["version"],
        }
        return (
            self.client.post(f"/sessions/{sid}/drafts", json=body)
            .raise_for_status()
            .json()["draft"]
        )

    def confirm(self, draft, **patch):
        body = {k: draft[k] for k in ("draftVersion", "confirmationToken")}
        return self.client.post(
            "/booking-drafts/" + draft["draftId"] + "/confirm", json={**body, **patch}
        )

    def dismiss(self, draft):
        return self.client.post(
            "/booking-drafts/" + draft["draftId"] + "/dismiss",
            json={"draftVersion": draft["draftVersion"]},
        )

    def operation(self, draft):
        return self.client.get("/booking-operations/" + draft["operationId"])

    def rows(self, table):
        with self.store.transaction() as db:
            return db.execute("SELECT * FROM " + table).fetchall()


@pytest.fixture
def rig(tmp_path):
    setup = Rig(tmp_path / "booking.sqlite3")
    with setup.client:
        yield setup


def test_a17_interrupt_before_writes_and_a18_restart(rig):
    sid = rig.session()
    first = rig.preview(sid)
    assert first["slot"] == "2026-12-19T14:00:00+08:00"
    assert first["monthlyRentFen"] == 310000 and first["unitId"] == "U102"
    assert first["feeFen"] == 0 and "免费" in first["feeNote"]
    assert first["expiresAt"] == "2026-12-15T10:10:00+08:00"
    assert not rig.rows("bookings")
    (op,) = rig.rows("booking_ops")
    assert op["status"] == "WAITING"
    assert json.loads(op["checkpoint"])["interrupt"]["value"]["draftId"] == first["draftId"]
    assert first["confirmationToken"] not in str(op)
    assert rig.dismiss(first).raise_for_status().json()["draft"] is None
    second = rig.preview(sid, index=1)
    fresh = Rig(rig.store.path)
    with fresh.client:
        assert fresh.confirm(first).status_code == 409
        assert fresh.view(sid)["draft"] == second
        assert fresh.operation(first).json()["status"] == "DISMISSED"
        assert not fresh.rows("bookings")
        assert fresh.confirm(second).json()["booking"]["slot"] == second["slot"]
        assert len(fresh.rows("bookings")) == 1


def test_replaced_card_and_validation_before_after_commit(rig):
    sid = rig.session()
    old = rig.preview(sid)
    draft = rig.preview(sid, "U103", 1)
    assert rig.operation(old).json()["status"] == "SUPERSEDED"
    assert rig.confirm(old).status_code == 409
    assert rig.confirm(draft, draftVersion=old["draftVersion"]).status_code == 409
    assert rig.confirm(draft, unitId="U102").status_code == 422
    assert rig.confirm(draft, confirmationToken=old["confirmationToken"]).status_code == 409
    assert not rig.rows("bookings")
    assert rig.confirm(draft).status_code == 200
    assert rig.confirm(draft, confirmationToken=old["confirmationToken"]).status_code == 409
    assert rig.dismiss(draft).status_code == 409
    assert len(rig.rows("bookings")) == 1


def test_a19_concurrent_double_click_single_dispatch(rig, monkeypatch):
    draft = rig.preview(rig.session())
    submit = Mock(wraps=rig.provider.submit_booking)
    monkeypatch.setattr(rig.provider, "submit_booking", submit)
    with ThreadPoolExecutor(max_workers=4) as threads:
        results = list(threads.map(rig.confirm, [draft] * 4))
    assert all(r.status_code == 200 for r in results)
    receipt = results[0].json()["booking"]
    assert all(r.json()["booking"] == receipt for r in results)
    assert receipt["status"] == "REQUESTED" and receipt["requestId"] == draft["requestId"]
    assert submit.call_count == 1 and len(rig.rows("bookings")) == 1
    assert not rig.rows("booking_holds")
    assert "待房东确认" in rig.operation(draft).json()["message"]


def test_a20_lost_after_commit_recovered_by_request_after_restart(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    calls = []
    for name in ("get_booking_by_request", "submit_booking"):
        fn = getattr(rig.provider, name)

        def record(*args, fn=fn):
            calls.append((fn.__name__, args[-1]["requestId"]))
            return fn(*args)

        monkeypatch.setattr(rig.provider, name, record)

    def lose(receipt):
        assert rig.rows("bookings")[0]["id"] == draft["requestId"]
        raise TimeoutError

    monkeypatch.setattr(rig.provider, "deliver", lose)
    reply = rig.confirm(draft)
    assert reply.status_code == 202 and reply.json()["bookingOperation"]["status"] == "VERIFYING"
    assert calls == [
        (method, draft["requestId"]) for method in ("get_booking_by_request", "submit_booking")
    ]
    assert len(rig.rows("booking_holds")) == 1 and rig.view(sid)["booking"] is None
    fresh = Rig(rig.store.path)
    with fresh.client:
        monkeypatch.setattr(fresh.provider, "submit_booking", Mock(side_effect=AssertionError))
        fresh.now += timedelta(hours=2)
        receipt = fresh.operation(draft).json()["booking"]
        assert receipt["id"] == json.loads(rig.rows("bookings")[0]["result"])["id"]
        assert fresh.confirm(draft).json()["booking"] == receipt
        assert len(fresh.rows("bookings")) == 1 and not fresh.rows("booking_holds")


@pytest.mark.parametrize("status", ["PENDING", "UNKNOWN"])
def test_uncertain_lookup_blocks_dispatch_and_duplicate_across_sessions(rig, monkeypatch, status):
    sid = rig.session()
    draft = rig.preview(sid)
    other_session = rig.session()
    submit = Mock(wraps=rig.provider.submit_booking)
    monkeypatch.setattr(rig.provider, "submit_booking", submit)
    with monkeypatch.context() as scoped:
        scoped.setattr(rig.provider, "get_booking_by_request", lambda *_: Lookup(status))
        assert rig.confirm(draft).status_code == 202
        assert rig.confirm(draft).status_code == 202
        assert not rig.operation(draft).json()["retryable"]
        assert rig.dismiss(draft).status_code == 409
        assert draft["slot"] not in rig.slots(other_session, "U103")
        assert draft["slot"] not in rig.slots(rig.session("乙"))
    assert rig.operation(draft).json()["retryable"]  # GET can never submit
    assert not submit.called and not rig.rows("bookings")
    assert rig.confirm(draft).json()["booking"]["requestId"] == draft["requestId"]
    assert submit.call_count == 1


@pytest.mark.parametrize("change", ["price", "revision", "rented", "slot", "terms", "expired"])
def test_a21_recheck_changes_and_expiry(rig, monkeypatch, change):
    sid = rig.session()
    draft = rig.preview(sid)
    if change == "price":
        monkeypatch.setitem(catalog.UNITS["U102"], "monthlyRentFen", 420000)
    elif change == "revision":
        monkeypatch.setitem(catalog.UNITS["U102"], "revision", 5)
    elif change == "rented":
        monkeypatch.setitem(catalog.UNITS["U102"], "availability", "RENTED")
    elif change == "slot":
        monkeypatch.setattr(catalog, "upcoming_slots", lambda *_: [])
    elif change == "terms":
        monkeypatch.setattr(rig.provider, "terms", lambda uid: {"feeFen": 100})
    else:
        rig.now += timedelta(minutes=10)
    result = rig.confirm(draft)
    assert result.status_code == 409
    if change == "price":
        assert result.json()["operation"]["changes"]["monthlyRentFen"] == 420000
    assert rig.view(sid)["draft"] is None and rig.view(sid)["booking"] is None
    assert rig.operation(draft).json()["status"] == "REJECTED"
    assert not rig.rows("bookings") and not rig.rows("booking_holds")


def test_a21_inventory_changes_between_claim_and_submission(rig, monkeypatch):
    draft = rig.preview(rig.session())
    original = rig.provider.get_booking_by_request

    def lookup(*args):
        monkeypatch.setitem(catalog.UNITS["U102"], "monthlyRentFen", 420000)
        return original(*args)

    monkeypatch.setattr(rig.provider, "get_booking_by_request", lookup)
    assert rig.confirm(draft).status_code == 409
    assert not rig.rows("bookings") and not rig.rows("booking_holds")


def test_a22_last_slot_and_private_calendar(rig):
    sids = [rig.session(profile) for profile in ("甲", "乙")]
    drafts = [rig.preview(sid) for sid in sids]
    with ThreadPoolExecutor(max_workers=2) as threads:
        responses = list(threads.map(rig.confirm, drafts))
    assert sorted(r.status_code for r in responses) == [200, 409]
    for sid, response in zip(sids, responses, strict=True):
        items = rig.client.get(f"/sessions/{sid}/calendar").json()["bookings"]
        if response.status_code == 200:
            assert items == [response.json()["booking"]]
            assert drafts[0]["slot"] not in rig.slots(sid, "U103")
        else:
            assert not items and response.json()["slots"]
            assert drafts[0]["slot"] not in response.json()["slots"]
            assert drafts[0]["slot"] in rig.slots(sid, "U103")
    assert len(rig.rows("bookings")) == 1


def test_a23_owner_and_profile_isolation_before_mcp_and_operations(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    rig.profile = "乙"
    monkeypatch.setattr(catalog, "read_tool", Mock(side_effect=AssertionError))
    assert rig.client.get(f"/sessions/{sid}/slots/U102").status_code == 404
    assert rig.client.get(f"/sessions/{sid}/calendar").status_code == 404
    assert rig.confirm(draft).status_code == rig.dismiss(draft).status_code == 404
    assert rig.operation(draft).status_code == 404 and not rig.rows("bookings")
    rig.profile = "甲"
    assert rig.confirm(draft).status_code == 200
    rig.client.cookies.set("ra_device", "another-device")
    assert rig.operation(draft).status_code == rig.confirm(draft).status_code == 404


def test_business_rejects_changed_payload_for_same_id(rig):
    sid = rig.session()
    draft = rig.preview(sid)
    rig.confirm(draft).raise_for_status()
    snapshot = json.loads(rig.rows("booking_ops")[0]["snapshot"])
    with rig.store.transaction() as db:
        rig.now += timedelta(hours=1)
        original = rig.provider.submit_booking(db, rig.device + "甲", sid, snapshot)
        assert original["requestId"] == draft["requestId"]
        assert (
            rig.provider.get_booking_by_request(db, rig.device + "乙", snapshot).status == "ABSENT"
        )
        with pytest.raises(Changed):
            rig.provider.submit_booking(db, rig.device + "甲", sid, {**snapshot, "feeFen": 1})


def test_poll_latest_business_status_keeps_new_card(rig):
    sid = rig.session()
    previous = rig.preview(sid)
    rig.confirm(previous).raise_for_status()
    current = rig.preview(sid, "U103")
    (row,) = rig.rows("bookings")
    receipt = json.loads(row["result"])
    receipt["status"] = "ACCEPTED"  # Inject a business-side status change.
    with rig.store.transaction() as db:
        db.execute("UPDATE bookings SET result=? WHERE id=?", (json.dumps(receipt), row["id"]))
    assert rig.operation(previous).json()["booking"]["status"] == "ACCEPTED"
    assert rig.view(sid)["draft"] == current
    assert rig.confirm(current).status_code == 200
    assert rig.view(sid)["booking"]["requestId"] == current["requestId"]


def test_search_invalidates_waiting_but_preserves_uncertain_card(rig, monkeypatch):
    sid = rig.session()
    waiting = rig.preview(sid)

    def search():
        with rig.store.transaction() as db:
            view = rig.store.read(db, rig.device, sid)
            view["draft"] = None
            rig.store.save(db, view)

    search()
    assert rig.confirm(waiting).status_code == 409
    draft = rig.preview(sid)
    with monkeypatch.context() as scoped:
        scoped.setattr(rig.provider, "submit_booking", Mock(side_effect=ConnectionError))
        assert rig.confirm(draft).status_code == 202
    search()
    assert rig.view(sid)["draft"] == draft
    assert rig.operation(draft).json()["retryable"]
    assert rig.confirm(draft).status_code == 200
    assert len(rig.rows("bookings")) == 1


def test_legacy_routes_and_chat_lock(rig):
    sid = rig.session()
    draft = rig.preview(sid)
    request = {key: draft[key] for key in ("draftId", "confirmationToken")}
    with rig.store.transaction() as db:
        rig.store.claim(db, sid, "msg", "test", "run")
    path = f"/sessions/{sid}/drafts/confirm"
    assert rig.client.post(path, json=request).status_code == 409
    assert not rig.rows("bookings")
    with rig.store.transaction() as db:
        rig.store.release(db, sid, "run")
    assert rig.client.post(path, json=request).status_code == 200
    assert rig.client.post(path, json=request).status_code == 200
    assert len(rig.rows("bookings")) == 1


def test_crash_after_business_commit_before_operation_update(rig, monkeypatch):
    sid = rig.session()
    draft = rig.preview(sid)
    monkeypatch.setattr(rig.provider, "deliver", Mock(side_effect=RuntimeError("stopped")))
    with pytest.raises(RuntimeError, match="stopped"):
        rig.confirm(draft)
    assert rig.view(sid)["bookingOperation"]["status"] == "SUBMITTING"
    assert len(rig.rows("bookings")) == 1
    fresh = Rig(rig.store.path)
    with fresh.client:
        monkeypatch.setattr(fresh.provider, "submit_booking", Mock(side_effect=AssertionError))
        op = fresh.operation(draft).raise_for_status().json()
        assert op["status"] == "COMPLETED"
        assert op["booking"]["requestId"] == draft["requestId"]
        assert not fresh.rows("booking_holds")
        assert fresh.view(sid)["draft"] is None


def test_absent_after_expiry_releases_hold_without_resubmitting(rig, monkeypatch):
    draft = rig.preview(rig.session())
    with monkeypatch.context() as scoped:
        scoped.setattr(rig.provider, "get_booking_by_request", Mock(side_effect=TimeoutError))
        assert rig.confirm(draft).status_code == 202
        rig.now += timedelta(hours=1)
        assert rig.operation(draft).json()["status"] == "VERIFYING"
        assert len(rig.rows("booking_holds")) == 1
    assert rig.operation(draft).json()["status"] == "REJECTED"
    assert not rig.rows("booking_holds") and not rig.rows("bookings")
    assert rig.confirm(draft).status_code == 409


def test_mcp_timeout_shows_unavailable_not_vacant(rig, monkeypatch):
    sid = rig.session()
    monkeypatch.setattr(catalog, "read_tool", Mock(side_effect=TimeoutError))
    response = rig.client.get(f"/sessions/{sid}/slots/U102")
    assert response.status_code == 503
    assert not rig.rows("booking_ops") and not rig.rows("bookings")
