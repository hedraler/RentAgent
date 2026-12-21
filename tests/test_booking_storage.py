"""Transaction invariants shared by chat, preferences and appointment operations."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException

from backend.storage import DemoStore


@pytest.fixture
def store(tmp_path):
    db = DemoStore(tmp_path / "store.db")
    db.initialize()
    return db


def test_legacy_sqlite_in_place(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    old = {
        "sessionId": "s",
        "profile": "甲",
        "version": 7,
        "messages": [],
        "draft": None,
        "booking": {"id": "original", "status": "REQUESTED"},
    }
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE sessions(id TEXT PRIMARY KEY,owner TEXT NOT NULL,state TEXT NOT NULL);
            CREATE TABLE turns(sid TEXT,msgid TEXT,text TEXT NOT NULL,action TEXT NOT NULL,
                               PRIMARY KEY(sid,msgid));
            CREATE TABLE bookings(id TEXT PRIMARY KEY,owner TEXT NOT NULL,sid TEXT NOT NULL,
                                  unit TEXT NOT NULL,slot TEXT NOT NULL,result TEXT NOT NULL,
                                  UNIQUE(unit,slot),UNIQUE(owner,slot));
        """)
        db.execute("INSERT INTO sessions VALUES(?,?,?)", ("s", "owner", json.dumps(old)))
        db.execute("INSERT INTO turns VALUES('s','m','test','search')")
        db.execute(
            "INSERT INTO bookings VALUES('original','owner甲','s','U102','slot',?)",
            (json.dumps(old["booking"]),),
        )
    db.close()
    store = DemoStore(path)
    store.initialize()
    store.initialize()
    with store.transaction() as db:
        view = store.read(db, "owner", "s")
        assert view["listVersion"] == 7 and view["booking"] == old["booking"]
        assert store.repeat(db, "s", "m", "test") == "search"
        assert db.execute("SELECT id FROM bookings").fetchone() == {"id": "original"}
        store.save(db, view)
    with store.transaction() as db:
        assert store.read(db, "owner", "s")["version"] == 8


def test_atomic_chat_claim_duplicate_and_stale_worker(store):
    sid = store.new("owner", "甲")["sessionId"]
    barrier = Barrier(4)

    def claim(run):
        barrier.wait()
        try:
            with store.transaction() as db:
                store.read(db, "owner", sid)
                assert store.claim(db, sid, "msg", "text", run) is None
                return run
        except HTTPException as exc:
            assert exc.status_code == 409

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(claim, ["a", "b", "c", "d"]))
    (winner,) = [r for r in results if r]
    with store.transaction() as db:
        store.release(db, sid, "stale")
        with pytest.raises(HTTPException):
            store.ensure_idle(db, sid)
        db.execute("UPDATE active_runs SET expires_at=0 WHERE sid=?", (sid,))
        store.claim(db, sid, "msg", "text", "new-run")
        with pytest.raises(HTTPException):
            store.finish(db, sid, "msg", "text", winner, "search")
        store.finish(db, sid, "msg", "text", "new-run", "search")
        assert store.claim(db, sid, "msg", "text", "duplicate") == "search"
        assert not db.execute("SELECT * FROM active_runs").fetchall()
        with pytest.raises(HTTPException):
            store.claim(db, sid, "msg", "different", "duplicate")


def test_roll_back_completion_and_release_on_failure(store):
    sid = store.new("owner", "甲")["sessionId"]
    with store.transaction() as db:
        store.claim(db, sid, "msg", "text", "run")
    with pytest.raises(RuntimeError), store.transaction() as db:
        view = store.read(db, "owner", sid)
        store.finish(db, sid, "msg", "text", "run", "search")
        store.save(db, view)
        raise RuntimeError
    with store.transaction() as db:
        assert store.read(db, "owner", sid)["version"] == 0
        assert store.repeat(db, sid, "msg", "text") is None
        store.release(db, sid, "run")
        store.ensure_idle(db, sid)


def test_a24_optimistic_update_delete_and_recreate(store):
    with store.transaction() as db:
        assert store.put_preference(db, "owner甲", "quiet", True, 0)["version"] == 1
        store.put_preference(db, "owner甲", "budget", 3200, version=0)
        assert not store.preferences(db, "owner乙")
    view = store.new("owner", "甲")
    assert view["filters"]["quiet"] and view["filters"]["budget"] == 3200
    assert not store.new("owner", "乙")["filters"]["quiet"]
    assert not store.new("other", "甲")["filters"]["quiet"]
    view["filters"]["quiet"] = False
    with store.transaction() as db:
        store.save(db, view)
        assert store.preferences(db, "owner甲")["quiet"] == {
            "value": True,
            "version": 1,
        }
        assert store.delete_preference(db, "owner甲", "quiet", 1)["version"] == 2
        assert (
            db.execute("SELECT pref_value FROM preferences WHERE pref_key='quiet'").fetchone()[
                "pref_value"
            ]
            is None
        )
        assert "quiet" not in store.preferences(db, "owner甲")
    assert not store.new("owner", "甲")["filters"]["quiet"]
    with store.transaction() as db:
        assert store.put_preference(db, "owner甲", "quiet", True, 0)["version"] == 3
        with pytest.raises(HTTPException) as conflict:
            store.delete_preference(db, "owner甲", "quiet", 1)
        assert conflict.value.status_code == 409


def test_concurrent_versioned_updates_only_one_succeeds(store):
    with store.transaction() as db:
        store.put_preference(db, "owner甲", "budget", 3200, 0)
    barrier = Barrier(2)

    def update(value):
        barrier.wait()
        try:
            with store.transaction() as db:
                store.put_preference(db, "owner甲", "budget", value, 1)
                return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, (3100, 3000))) == [200, 409]
    with store.transaction() as db:
        assert store.preferences(db, "owner甲")["budget"]["version"] == 2
