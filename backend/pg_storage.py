"""Install an independent Agent database or import one frozen platform SQLite snapshot."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql

from .storage import _TABLES, DemoStore, postgres_options

_KEYS = {
    "sessions": "id",
    "session_history": "sid",
    "turns": "sid,msgid",
    "bookings": "id",
    "booking_history": "id",
    "active_runs": "sid",
    "preferences": "owner,pref_key",
    "booking_ops": "id",
    "booking_holds": "id",
}
_OWNER = re.compile(r"enjoyrent:[1-9][0-9]*:")


def _validate(source):
    if source.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed")
    names = {
        r[0]
        for r in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    if names != _TABLES.keys():
        raise ValueError("Expected a current, isolated platform session snapshot")
    for table in ("bookings", "booking_history", "booking_holds", "active_runs"):
        if source.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError("Simulated reservations or active runs in platform snapshot")
    for sid, owner, state in source.execute("SELECT id,owner,state FROM sessions"):
        view = json.loads(state)
        if (
            not _OWNER.fullmatch(owner)
            or view["sessionId"] != sid
            or view["profile"] != "enjoyrent"
            or not isinstance(view["messages"], list)
        ):
            raise ValueError("Invalid session identity")
    for (owner,) in source.execute("SELECT DISTINCT owner FROM preferences"):
        if not re.fullmatch(r"enjoyrent:[1-9][0-9]*:enjoyrent", owner):
            raise ValueError("Unexpected preference identity")
    for table, predicate in (
        ("turns", "false"),
        ("session_history", "r.owner<>s.owner OR r.profile<>'enjoyrent'"),
        ("booking_ops", "r.owner<>s.owner||'enjoyrent'"),
    ):
        if source.execute(
            f"SELECT 1 FROM {table} r LEFT JOIN sessions s ON s.id=r.sid "
            f"WHERE s.id IS NULL OR {predicate} LIMIT 1"
        ).fetchone():
            raise ValueError("Session owner mismatch or orphan detected")
    for oid, request, raw, status, receipt, token_hash, state in source.execute(
        "SELECT b.id,b.request_id,b.snapshot,b.status,b.detail,b.token_hash,s.state "
        "FROM booking_ops b JOIN sessions s ON b.sid=s.id"
    ):
        if status not in {
            "WAITING",
            "SUPERSEDED",
            "COMPLETED",
            "DISMISSED",
            "SUBMITTING",
            "VERIFYING",
            "REJECTED",
        }:
            raise ValueError("Unexpected or unknown booking status")
        draft = json.loads(raw)
        detail = json.loads(receipt)
        if (
            not isinstance(draft, dict)
            or draft.get("draftId") != oid
            or draft.get("operationId", oid) != oid
            or draft.get("requestId") != request
            or draft.get("simulated") is not False
        ):
            raise ValueError("Inconsistent platform booking draft")
        if status in {"WAITING", "SUBMITTING", "VERIFYING"} and "draftVersion" in draft:
            current = json.loads(state).get("draft")
            if not isinstance(current, dict):
                raise ValueError("Missing active draft")
            confirmation = current.pop("confirmationToken", None)
            if current != draft:
                raise ValueError("Mismatched active draft")
            if (
                not isinstance(confirmation, str)
                or not confirmation
                or not isinstance(token_hash, str)
                or not hmac.compare_digest(
                    hashlib.sha256(confirmation.encode()).hexdigest(), token_hash
                )
            ):
                raise ValueError("Inconsistent active draft credential")
        if status in {"WAITING", "SUPERSEDED"} and detail == {}:
            continue
        if (
            not isinstance(detail, dict)
            or detail.get("operationId") != oid
            or detail.get("requestId") != request
            or detail.get("status") != status
            or detail.get("simulated") is not False
        ):
            raise ValueError("Booking receipt identity mismatch")


def _digest(rows, writer=None):
    value = hashlib.sha256()
    count = 0
    for row in rows:
        if writer:
            writer.write_row(row)
        value.update(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        value.update(b"\n")
        count += 1
    return {"count": count, "sha256": value.hexdigest()}


def _copy(source, target):
    _validate(source)
    result = {}
    for table, keys in _KEYS.items():
        fields = [c.name for c in target.execute(f"SELECT * FROM {table} LIMIT 0").description]
        if fields != [r[1] for r in source.execute(f"PRAGMA table_info({table})")]:
            raise ValueError("Column mismatch: " + table)
        with target.cursor().copy(f"COPY {table} FROM STDIN") as writer:
            original = _digest(source.execute(f"SELECT * FROM {table} ORDER BY {keys}"), writer)
        order = ",".join(f'{key} COLLATE "C"' for key in keys.split(","))
        with target.cursor(name="agent_check") as cursor:
            cursor.execute(f"SELECT * FROM {table} ORDER BY {order}")
            if original != _digest(cursor):
                raise ValueError("Import checksum mismatch: " + table)
        result[table] = original
    return result


def install(*, snapshot: Path | None = None, source_env=None, sha256=None):
    options = postgres_options(os.environ["RENT_AGENT_OWNER_URL"], owner=True)
    env = os.environ["RENT_ENV"]
    if snapshot is not None:
        snapshot = snapshot.resolve(strict=True)
        if source_env != env or not sha256 or not re.fullmatch("[a-f0-9]{64}", sha256):
            raise ValueError("An independently identified matching snapshot is required")
        _check_file(snapshot, sha256)
    elif source_env or sha256:
        raise ValueError("Missing source snapshot")
    with psycopg.connect(**options) as conn:
        if (
            conn.execute("SELECT current_database(),current_user").fetchone()
            != (options["dbname"], options["user"])
            or not conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(current_database(),0))"
            ).fetchone()[0]
        ):
            raise RuntimeError("Wrong database identity or concurrent migration")
        if conn.execute("SELECT 1 FROM pg_tables WHERE schemaname='public' LIMIT 1").fetchone():
            raise ValueError("Refusing to import over a non-empty database")
        role = sql.Identifier(options["dbname"])
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        conn.execute("""CREATE TABLE agent_schema(
            singleton boolean PRIMARY KEY CHECK(singleton), environment text NOT NULL,
            version integer NOT NULL, source_sha256 text, manifest jsonb NOT NULL,
            installed_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        conn.execute(sql.SQL("GRANT SELECT ON agent_schema TO {}").format(role))
        for table, columns in _TABLES.items():
            conn.execute(f"CREATE TABLE {table} ({columns.replace('LONGTEXT', 'TEXT')})")
            conn.execute(
                sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON {} TO {}").format(
                    sql.Identifier(table), role
                )
            )
        conn.execute(
            "CREATE INDEX by_owner ON session_history(owner,profile,touched DESC,sid DESC)"
        )
        manifest = {}
        if snapshot:
            with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as source:
                source.execute("BEGIN")
                manifest = _copy(source, conn)
                _check_file(snapshot, sha256)
        conn.execute(
            "INSERT INTO agent_schema(singleton,environment,version,source_sha256,manifest)"
            " VALUES(true,%s,1,%s,%s)",
            (env, sha256, json.dumps(manifest)),
        )
    return manifest


def _check_file(snapshot, expected):
    for suffix in ("-wal", "-journal"):
        other = snapshot.with_name(snapshot.name + suffix)
        if other.exists() and other.stat().st_size:
            raise ValueError("Use a frozen, self-contained SQLite backup")
    with snapshot.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Snapshot checksum mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "import", "verify"])
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--source-env")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    parameters = (args.snapshot, args.source_env, args.sha256)
    if (args.action == "import" and not all(parameters)) or (
        args.action != "import" and any(parameters)
    ):
        parser.error("import requires --snapshot, --source-env and --sha256")
    if args.action == "verify":
        dsn = os.environ["RENT_AGENT_POSTGRES_URL"]
        postgres_options(dsn)
        store = DemoStore(dsn)
        store.initialize()
        with store.transaction() as db:
            for table in _TABLES:
                db.execute(f"SELECT 1 FROM {table} LIMIT 1")
            if db.execute(
                "SELECT has_schema_privilege('public','CREATE') OR "
                "has_table_privilege('agent_schema','INSERT,UPDATE,DELETE,TRUNCATE') AS excess"
            ).fetchone()["excess"]:
                raise ValueError("Unexpected runtime privileges")
        print("Agent database verified")
    else:
        print(
            json.dumps(
                install(snapshot=args.snapshot, source_env=args.source_env, sha256=args.sha256)
            )
        )


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        sqlite3.Error,
        psycopg.Error,
        RuntimeError,
    ) as exc:
        raise SystemExit("Agent migration stopped: " + type(exc).__name__) from None
