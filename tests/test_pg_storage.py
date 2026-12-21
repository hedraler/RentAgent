"""Frozen platform SQLite checks. No external model, account or live session is needed."""

import hashlib
import sqlite3
from contextlib import closing

import pytest

from backend.pg_storage import _check_file, _digest, _validate, install
from evals.pg_storage_fixture import sample


def test_frozen_platform_history_and_receipts(tmp_path):
    src = sample(tmp_path)
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    _check_file(src, digest)
    with closing(sqlite3.connect(src)) as conn:
        _validate(conn)
        first = _digest(conn.execute("SELECT * FROM booking_ops ORDER BY id"))
        assert first["count"] == 2
        assert first == _digest(conn.execute("SELECT * FROM booking_ops ORDER BY id"))
        assert first != _digest(conn.execute("SELECT * FROM booking_ops ORDER BY id DESC"))
    with pytest.raises(ValueError, match="checksum"):
        _check_file(src, "0" * 64)
    (tmp_path / "platform.sqlite-wal").write_bytes(b"not frozen")
    with pytest.raises(ValueError, match="frozen"):
        _check_file(src, digest)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("UPDATE sessions SET owner='demo:300:'", "session identity"),
        ("UPDATE session_history SET owner='enjoyrent:301:'", "owner mismatch"),
        ("UPDATE preferences SET owner='demo:300:'", "preference"),
        ("UPDATE turns SET sid='absent'", "orphan"),
        ("UPDATE booking_ops SET owner='enjoyrent:301:enjoyrent'", "owner mismatch"),
        ("UPDATE booking_ops SET request_id='other' WHERE id='earlier'", "booking draft"),
        ("UPDATE booking_ops SET detail='{}' WHERE id='earlier'", "receipt identity"),
        ("UPDATE booking_ops SET status='REJECTED' WHERE id='earlier'", "receipt identity"),
        ("UPDATE booking_ops SET token_hash='invalid' WHERE id='current'", "credential"),
        ("UPDATE booking_ops SET status='UNKNOWN'", "unknown booking"),
        ("UPDATE sessions SET state=json_remove(state,'$.draft')", "active draft"),
        ("INSERT INTO active_runs VALUES('1','2','3',4)", "active runs"),
        ("CREATE TABLE unknown(id INTEGER PRIMARY KEY)", "isolated"),
    ],
)
def test_refuse_ambiguous_snapshot(tmp_path, sql, reason):
    with closing(sqlite3.connect(sample(tmp_path))) as conn:
        conn.execute(sql)
        with pytest.raises(ValueError, match=reason):
            _validate(conn)


def test_wrong_source_stops_before_opening_postgresql(tmp_path, monkeypatch):
    source = sample(tmp_path)
    monkeypatch.setenv("RENT_ENV", "exercise")
    monkeypatch.setenv(
        "RENT_AGENT_OWNER_URL",
        "postgresql://ms_exercise_agent_owner:x@127.0.0.1/ms_exercise_agent?sslmode=disable",
    )
    monkeypatch.setattr("backend.pg_storage.psycopg.connect", lambda **kw: pytest.fail("opened PG"))
    with pytest.raises(ValueError, match="matching snapshot"):
        install(
            snapshot=source,
            source_env="test",
            sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        )
