"""No write-on-boot and no release on an uncertain outcome."""

import sqlite3
from datetime import timedelta
from unittest.mock import Mock

from fastapi.testclient import TestClient

from backend.app import PREFIX, create_app
from backend.booking.provider import Lookup
from backend.booking.recovery import reconcile_pending
from tests.test_booking import Rig
from tests.test_http_review import request_body, start


def test_reconcile_crash_after_commit(tmp_path, monkeypatch):
    rig = Rig(tmp_path / "committed.sqlite3")
    service = rig.client.app.state.booking
    with rig.client:
        sid = rig.session()
        draft = rig.preview(sid)
        monkeypatch.setattr(rig.provider, "deliver", Mock(side_effect=TimeoutError))
        assert rig.confirm(draft).status_code == 202
        assert len(rig.rows("booking_holds")) == 1
        submit = Mock(side_effect=AssertionError("must never issue another write"))
        monkeypatch.setattr(rig.provider, "submit_booking", submit)
        assert reconcile_pending(service, batch=1) == {"COMPLETED": 1}
        assert not rig.rows("booking_holds") and len(rig.rows("bookings")) == 1
        assert reconcile_pending(service) == {}
        assert rig.view(sid)["booking"]["requestId"] == draft["requestId"]
        submit.assert_not_called()


def test_reconcile_unknown_holds_until_proven_empty(tmp_path, monkeypatch):
    rig = Rig(tmp_path / "uncertain.sqlite3")
    service = rig.client.app.state.booking
    with rig.client:
        sid = rig.session()
        draft = rig.preview(sid)
        submit = Mock(side_effect=AssertionError("unapproved retry"))
        original = rig.provider.get_booking_by_request
        monkeypatch.setattr(rig.provider, "submit_booking", submit)
        monkeypatch.setattr(
            rig.provider, "get_booking_by_request", Mock(return_value=Lookup("UNKNOWN"))
        )
        assert rig.confirm(draft).status_code == 202
        rig.now += timedelta(hours=1)
        assert reconcile_pending(service) == {"VERIFYING": 1}
        assert len(rig.rows("booking_holds")) == 1
        monkeypatch.setattr(rig.provider, "get_booking_by_request", original)
        assert reconcile_pending(service) == {"REJECTED": 1}
        assert not rig.rows("booking_holds") and not rig.rows("bookings")
        submit.assert_not_called()


def test_content_not_retained_in_idempotency_table(tmp_path):
    app = create_app(tmp_path / "digest.sqlite3")
    with TestClient(app) as client:
        path = start(client)
        query = "滨江整租，预算3200，token=synthetic-canary"
        body = request_body(query)
        result = client.post(path + "/runs", json=body)
        assert "synthetic-canary" not in result.text and "【凭据】" in result.text
        duplicate = client.post(path + "/runs", json=body)
        assert duplicate.status_code == 200 and "event: completed" in duplicate.text
        assert (
            client.post(path + "/runs", json={**body, "text": query + "-changed"}).status_code
            == 409
        )
        with app.state.store.transaction() as db:
            saved = db.execute("SELECT text FROM turns").fetchone()["text"]
            assert saved == app.state.store._digest(
                path.split("/")[-1], body["clientMessageId"], query
            )
            assert saved.startswith("sha256:") and len(saved) == 71 and "synthetic" not in saved


def test_wrong_origin_and_primary_outage_are_closed(tmp_path, monkeypatch):
    app = create_app(tmp_path / "outage.sqlite3")
    with TestClient(app) as client:
        path = start(client)
        assert (
            client.post(
                path + "/runs",
                json=request_body("滨江整租"),
                headers={"origin": "http://other.example"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                path + "/runs",
                json=request_body("滨江整租"),
                headers={"origin": "http://testserver"},
            ).status_code
            == 200
        )
        monkeypatch.setattr(
            app.state.store,
            "_connect",
            Mock(side_effect=sqlite3.OperationalError("private-database-path")),
        )
        for address in (path, PREFIX + "/health"):
            response = client.get(address)
            assert (
                response.status_code == 503
                and "private" not in response.text
                and response.headers["cache-control"] == "no-store"
            )
