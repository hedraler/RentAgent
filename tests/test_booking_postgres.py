"""Database integration is opt-in and restricted to an isolated local Agent database."""

import os
import sqlite3
from urllib.parse import urlsplit

import pytest

from backend.storage import DemoStore, postgres_options
from tests.test_booking_mysql import exercise_booking_store


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://ms_test_agent:x@localhost/ms_test_agent",
        "postgresql://ms_exercise_trade:x@localhost/ms_exercise_trade",
        "postgresql://ms_exercise_agent_owner:x@localhost/ms_exercise_agent",
        "postgresql://ms_exercise_agent:x@host/ms_exercise_agent?sslmode=disable",
        "postgresql://ms_exercise_agent:x@localhost/ms_exercise_agent?dbname=ms_exercise_user",
        "postgresql://ms_exercise_agent:x@localhost/ms_exercise_agent?sslmode=verify-full&sslmode=disable",
    ],
)
def test_reject_wrong_environment_role_and_transport(monkeypatch, dsn):
    monkeypatch.setenv("RENT_ENV", "exercise")
    with pytest.raises(ValueError):
        postgres_options(dsn)


def test_production_requires_certificate(monkeypatch):
    monkeypatch.setenv("RENT_ENV", "prod")
    dsn = "postgresql://ms_prod_agent:x@127.0.0.1/ms_prod_agent"
    assert postgres_options(dsn)["sslmode"] == "verify-full"
    with pytest.raises(ValueError):
        postgres_options(dsn + "?sslmode=disable")


@pytest.mark.skipif(not os.getenv("RENT_PG_TEST_URL"), reason="requires an isolated Agent database")
def test_postgresql_storage_booking_and_competing_sessions(monkeypatch):
    monkeypatch.setenv("RENT_ENV", "exercise")
    url = os.environ["RENT_PG_TEST_URL"]
    if urlsplit(url).hostname != "127.0.0.1":
        pytest.fail("Integration requires the local exercise database.")
    postgres_options(url)
    exercise_booking_store(url, "postgresql")
    store = DemoStore(url)
    with store.transaction() as db:
        db.execute("INSERT INTO booking_holds VALUES(?,?,?,?)", ("hold", "u", "unit", "slot"))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO booking_holds VALUES(?,?,?,?)", ("hold2", "v", "unit", "slot"))
        assert db.execute("DELETE FROM booking_holds WHERE id=?", ("hold",)).rowcount == 1


@pytest.mark.parametrize("size", ["0", "-1", "65", "invalid"])
def test_pg_pool_bounds_before_network(monkeypatch, size):
    monkeypatch.setenv("RENT_ENV", "exercise")
    monkeypatch.setenv("RENT_AGENT_PG_POOL_SIZE", size)
    store = DemoStore("postgresql://ms_exercise_agent:x@127.0.0.1/ms_exercise_agent")
    with pytest.raises(ValueError):
        store.open_pool()


@pytest.mark.skipif(not os.getenv("RENT_PG_TEST_URL"), reason="requires an isolated Agent database")
def test_pool_reuse_bounds_and_rollback(monkeypatch):
    from psycopg_pool import PoolClosed, PoolTimeout

    monkeypatch.setenv("RENT_ENV", "exercise")
    monkeypatch.setenv("RENT_AGENT_PG_POOL_SIZE", "1")
    url = os.environ["RENT_PG_TEST_URL"]
    if urlsplit(url).hostname != "127.0.0.1":
        pytest.fail("Integration requires the local exercise database.")
    store = DemoStore(url)
    store.open_pool()
    try:
        store.initialize()
        with pytest.raises(RuntimeError, match="已启动"):
            store.open_pool()
        with store.transaction() as db:
            pid = db.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
            with pytest.raises(PoolTimeout), store.transaction():
                pytest.fail("A saturated pool opened another connection")
        with pytest.raises(RuntimeError, match="test rollback"), store.transaction() as db:
            db.execute("SET LOCAL statement_timeout='777ms'")
            db.execute("INSERT INTO booking_holds VALUES(?,?,?,?)", ("rollback", "t", "test", "s"))
            raise RuntimeError("test rollback")
        with store.transaction() as db:
            assert db.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"] == pid
            assert db.execute("SHOW statement_timeout").fetchone()["statement_timeout"] != "777ms"
            assert db.execute("SELECT 1 FROM booking_holds WHERE id='rollback'").fetchone() is None
    finally:
        store.close_pool()
    with pytest.raises(PoolClosed), store.transaction():
        pytest.fail("Closed pool bypassed")
