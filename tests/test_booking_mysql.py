"""Opt-in smoke test against the project's isolated, loopback-only MySQL container."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from dotenv import dotenv_values
from fastapi import HTTPException

from backend.catalog import SHANGHAI
from tests.test_booking import Rig


@pytest.mark.skipif(
    os.getenv("RENT_BOOKING_MYSQL_TEST") != "1",
    reason="仅显式启用时使用项目本机 MySQL 测试库",
)
def test_mysql_storage_booking_and_competing_sessions():
    url = dotenv_values(Path("runtime/compose.env")).get("RENT_MYSQL_URL", "")
    parsed = urlsplit(url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1") or parsed.path != "/rent_agent":
        pytest.fail("仅允许本机独立的 rent_agent 库。")
    exercise_booking_store(url, "mysql")


def exercise_booking_store(url, dialect):
    rig = Rig(url)
    rig.device = "booking-it-" + uuid4().hex
    rig.client.cookies.set("ra_device", rig.device)
    # Test-only future dates isolate inventory from normal local demonstrations.
    rig.now = datetime(2100, 1, 1, 10, tzinfo=SHANGHAI) + timedelta(weeks=secrets.randbelow(300000))
    store = rig.store
    assert store.dialect == dialect
    owner = rig.device + "甲"
    with store.transaction() as db:
        store.put_preference(db, owner, "quiet", True, 0)
        assert store.preferences(db, owner)["quiet"] == {"value": True, "version": 1}
    sid = rig.session()
    assert rig.view(sid)["filters"]["quiet"]
    with store.transaction() as db:
        store.delete_preference(db, owner, "quiet", 1)
        assert not store.preferences(db, owner)

    # One logical field covers both the old hard default and ranking-only
    # intent. Verify on this real SQL dialect, including rollback after the
    # marker is updated and two editors using the same revision.
    with store.transaction() as db:
        store.put_preference(db, owner, "cat", True, 0, preferred=True)
    with pytest.raises(RuntimeError, match="rollback preference"):
        with store.transaction() as db:
            store.put_preference(db, owner, "cat", True, 1, preferred=False)
            raise RuntimeError("rollback preference")
    inherited = rig.view(rig.session())["filters"]
    assert inherited["preferCat"] and not inherited["cat"]
    with store.transaction() as db:
        assert store.preferences(db, owner) == {
            "cat": {"preferred": True, "value": True, "version": 1}
        }

    def compete(priority):
        try:
            with store.transaction() as db:
                store.put_preference(db, owner, "cat", True, 1, preferred=priority)
            return priority
        except HTTPException as error:
            assert error.status_code == 409
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        (priority,) = [choice for choice in pool.map(compete, [True, False]) if choice is not None]
    new = rig.view(rig.session())["filters"]
    assert new["preferCat"] is priority and new["cat"] is not priority
    with store.transaction() as db:
        assert store.preferences(db, owner)["cat"]["version"] == 2
        store.delete_preference(db, owner, "cat", 2)
        assert not store.preferences(db, owner)
        assert not db.execute(
            "SELECT 1 AS n FROM preferences WHERE owner=? AND pref_value IS NOT NULL", (owner,)
        ).fetchone()

    def claim(run):
        with store.transaction() as db:
            store.read(db, rig.device, sid)
            try:
                store.claim(db, sid, "test-message", "测试", run)
                return run
            except HTTPException as exc:
                assert exc.status_code == 409

    with ThreadPoolExecutor(max_workers=2) as pool:
        (winner,) = [value for value in pool.map(claim, ["a", "b"]) if value]
    with store.transaction() as db:
        store.finish(db, sid, "test-message", "测试", winner, "search")
        assert store.repeat(db, sid, "test-message", "测试") == "search"

    with rig.client:
        sessions = [sid, rig.session("乙")]
        drafts = [rig.preview(s) for s in sessions]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(rig.confirm, drafts))
        assert sorted(r.status_code for r in responses) == [200, 409]
        success = next(i for i, response in enumerate(responses) if response.status_code == 200)
        assert (
            rig.confirm(drafts[success]).json()["booking"] == responses[success].json()["booking"]
        )
        with store.transaction() as db:
            assert (
                db.execute(
                    "SELECT COUNT(*) AS n FROM bookings WHERE id IN (?,?)",
                    tuple(d["requestId"] for d in drafts),
                ).fetchone()["n"]
                == 1
            )
        request_id = drafts[success]["requestId"]
        actor = sessions[success]
        other = sessions[1 - success]

        def withdraw(session):
            return rig.client.post(
                f"/sessions/{session}/bookings/{request_id}/withdraw", json={"confirmed": True}
            )

        assert withdraw(other).status_code == 404
        again = rig.session("甲" if success == 0 else "乙")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(withdraw, [actor, again, actor, again]))
        assert all(
            r.status_code == 200 and r.json()["booking"]["status"] == "WITHDRAWN" for r in results
        )
        assert rig.confirm(drafts[success]).json()["booking"]["status"] == "WITHDRAWN"
        with store.transaction() as db:
            assert not db.execute("SELECT id FROM bookings WHERE id=?", (request_id,)).fetchone()
            assert db.execute("SELECT id FROM booking_history WHERE id=?", (request_id,)).fetchone()
        retry = rig.preview(other)
        assert retry["slot"] == drafts[success]["slot"]
        assert rig.confirm(retry).json()["booking"]["status"] == "REQUESTED"
