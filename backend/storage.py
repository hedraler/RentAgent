"""Transactional state shared by the API and the simulated booking provider."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import uuid4

from fastapi import HTTPException

from .messages import append_booking, index_content, normalize
from .parse import tenant_redacted

# A ranking-only preference has a false legacy *requirement* and a marker
# pinned to that revision. Old readers cannot unintentionally exclude homes.
_RANKING = {"cat": "preferCat", "bathroom": "preferBath"}


# Keep the original three tables (including their column order) usable in place.
# Key lengths also fit InnoDB's utf8mb4 composite index limit.
_TABLES = {
    "sessions": """id VARCHAR(64) PRIMARY KEY, owner VARCHAR(192) NOT NULL,
                   state LONGTEXT NOT NULL""",
    "session_history": """sid VARCHAR(64) PRIMARY KEY, owner VARCHAR(192) NOT NULL,
                          profile VARCHAR(24) NOT NULL, title VARCHAR(128) NOT NULL,
                          body LONGTEXT NOT NULL, touched BIGINT NOT NULL""",
    "turns": """sid VARCHAR(64), msgid VARCHAR(64), text TEXT NOT NULL,
                action VARCHAR(128) NOT NULL, PRIMARY KEY (sid,msgid)""",
    "bookings": """id VARCHAR(64) PRIMARY KEY, owner VARCHAR(192) NOT NULL,
                   sid VARCHAR(64) NOT NULL, unit VARCHAR(64) NOT NULL,
                   slot VARCHAR(48) NOT NULL, result TEXT NOT NULL,
                   UNIQUE(unit,slot), UNIQUE(owner,slot)""",
    "booking_history": """id VARCHAR(64) PRIMARY KEY, owner VARCHAR(192) NOT NULL,
                          sid VARCHAR(64) NOT NULL, unit VARCHAR(64) NOT NULL,
                          slot VARCHAR(48) NOT NULL, result TEXT NOT NULL""",
    "active_runs": """sid VARCHAR(64) PRIMARY KEY, run_id VARCHAR(64) NOT NULL,
                      msgid VARCHAR(64) NOT NULL, expires_at BIGINT NOT NULL""",
    "preferences": """owner VARCHAR(192), pref_key VARCHAR(64), pref_value TEXT,
                      version BIGINT NOT NULL, PRIMARY KEY(owner,pref_key)""",
    "booking_ops": """id VARCHAR(64) PRIMARY KEY, request_id VARCHAR(64) NOT NULL UNIQUE,
                      sid VARCHAR(64) NOT NULL, owner VARCHAR(192) NOT NULL,
                      token_hash VARCHAR(64) NOT NULL, snapshot TEXT NOT NULL,
                      checkpoint LONGTEXT, status VARCHAR(32) NOT NULL, detail TEXT NOT NULL""",
    "booking_holds": """id VARCHAR(64) PRIMARY KEY, owner VARCHAR(192) NOT NULL,
                        unit VARCHAR(64) NOT NULL, slot VARCHAR(48) NOT NULL,
                        UNIQUE(unit,slot), UNIQUE(owner,slot)""",
}


def postgres_options(dsn: str, *, owner=False):
    env = os.getenv("RENT_ENV")
    if env not in {"dev", "test", "exercise", "bench", "prod"}:
        raise ValueError("请指定助手数据库所属环境。")
    db = f"ms_{env}_agent"
    user = db + ("_owner" if owner else "")
    url = urlsplit(dsn)
    options = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
    if (
        url.scheme != "postgresql" or not url.hostname or "," in url.hostname
        or url.hostname.startswith("/") or url.fragment or not url.password
        or url.username != user or url.path != "/" + db
        or options not in ([], [("sslmode", "verify-full")], [("sslmode", "disable")])
    ):
        raise ValueError("请配置当前环境独立的 RentAgent PostgreSQL 库、角色和凭证。")
    mode = dict(options).get("sslmode", "verify-full")
    if mode != "verify-full" and (env == "prod" or url.hostname != "127.0.0.1"):
        raise ValueError("远端连接需要验证 PostgreSQL 服务端证书。")
    return dict(
        host=url.hostname, port=url.port or 5432, dbname=db, user=user,
        password=unquote(url.password), sslmode=mode, connect_timeout=5,
        options="-c search_path=public -c timezone=UTC -c lock_timeout=5000 -c statement_timeout=15000",
        application_name="rent-agent-migrate" if owner else "rent-agent",
    )


class Database:
    """Queries use positional ? placeholders. All rows are dictionaries."""

    def __init__(self, connection, dialect):
        self.connection = connection
        self.dialect = dialect
        self.lock = " FOR UPDATE" if dialect != "sqlite" else ""

    def execute(self, sql, params=()):
        if self.dialect == "sqlite":
            return self.connection.execute(sql, params)
        if self.dialect == "postgresql":
            import psycopg

            statement = sql.replace("%", "%%").replace("?", "%s")
            if sql.startswith(("INSERT INTO bookings ", "INSERT INTO booking_holds ")):
                # A conflict is followed by a receipt lookup or a rejection in the same transaction.
                try:
                    with self.connection.transaction():
                        return self.connection.execute(statement, params)
                except psycopg.errors.UniqueViolation as exc:
                    raise sqlite3.IntegrityError("数据库唯一约束冲突") from exc
            return self.connection.execute(statement, params)
        import pymysql

        cursor = self.connection.cursor()
        try:
            cursor.execute(sql.replace("%", "%%").replace("?", "%s"), params)
        except pymysql.IntegrityError as exc:
            # Stable error type for unique-key collisions in either backend.
            raise sqlite3.IntegrityError("数据库唯一约束冲突") from exc
        return cursor


class DemoStore:
    def __init__(self, path: Path | str):
        self._pool = None
        self.dialect = (
            "mysql" if str(path).startswith(("mysql://", "mysql+pymysql://")) else "sqlite"
        )
        if str(path).startswith("postgresql://"):
            self.dialect = "postgresql"
            self._options = postgres_options(str(path))
        elif self.dialect == "mysql":
            url = urlsplit(str(path))
            if (
                not url.hostname
                or not url.username
                or not url.path.strip("/")
                or url.query
                or url.fragment
            ):
                raise ValueError("请配置独立的 RentAgent MySQL 连接和库名。")
            self._options = {
                "host": url.hostname,
                "port": url.port or 3306,
                "user": unquote(url.username),
                "password": unquote(url.password or ""),
                "database": unquote(url.path.strip("/")),
                "charset": "utf8mb4",
                "connect_timeout": 5,
                "read_timeout": 15,
                "write_timeout": 15,
            }
        else:
            if "://" in str(path):
                raise ValueError("仅支持 SQLite 文件、MySQL 或 PostgreSQL。")
            self.path = Path(path)

    def open_pool(self):
        """Called once per serving process. Offline imports use direct, short-lived connections."""
        if self.dialect != "postgresql":
            return
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        if self._pool is not None and not self._pool.closed:
            raise RuntimeError("助手数据库连接池已启动。")
        limit = int(os.getenv("RENT_AGENT_PG_POOL_SIZE", "6"))
        if not 1 <= limit <= 64:
            raise ValueError("助手 PG 连接池大小必须为 1 到 64。")
        pool = ConnectionPool(
            kwargs={**self._options, "row_factory": dict_row},
            min_size=1,
            max_size=limit,
            max_waiting=2 * limit,
            timeout=2,
            max_idle=90,
            num_workers=min(3, limit),
            check=ConnectionPool.check_connection,
            name="rent-agent",
            open=False,
        )
        try:
            pool.open(wait=True, timeout=8)
        except BaseException:
            pool.close()
            raise
        self._pool = pool

    def close_pool(self):
        if self._pool is not None:
            # Keep the closed handle so a late task cannot silently open a direct connection.
            self._pool.close()

    def _connect(self):
        if self.dialect == "sqlite":
            connection = sqlite3.connect(self.path, timeout=10)
            connection.row_factory = lambda cur, row: dict(
                zip((c[0] for c in cur.description), row, strict=True)
            )
            return connection
        if self.dialect == "postgresql":
            import psycopg
            from psycopg.rows import dict_row

            return psycopg.connect(**self._options, row_factory=dict_row)
        import pymysql

        return pymysql.connect(
            **self._options, cursorclass=pymysql.cursors.DictCursor, autocommit=False
        )

    @contextmanager
    def transaction(self):
        if self._pool is not None:
            # The pool context commits or rolls back before the connection becomes available again.
            with self._pool.connection() as connection:
                db = Database(connection, self.dialect)
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                yield db
            return
        with closing(self._connect()) as connection:
            db = Database(connection, self.dialect)
            if self.dialect == "mysql":
                # A query resolving a draft to its session may precede the session lock.
                # After waiting for that lock, see the last committed operation.
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                connection.begin()
            elif self.dialect == "postgresql":
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            else:
                db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def initialize(self):
        if self.dialect == "postgresql":
            # DDL and imports run once under the separate migration role.
            with self.transaction() as db:
                info = db.execute(
                    "SELECT current_database() AS db,current_user AS role,environment,version "
                    "FROM agent_schema WHERE singleton"
                ).fetchone()
                if not info or info != {
                    "db": self._options["dbname"], "role": self._options["user"],
                    "environment": os.environ["RENT_ENV"], "version": 1,
                }:
                    raise RuntimeError("助手数据库身份或版本不匹配。")
            return
        if self.dialect == "sqlite":
            self.path.parent.mkdir(exist_ok=True, parents=True)
        suffix = (
            " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin"
            if self.dialect == "mysql"
            else ""
        )
        with self.transaction() as db:
            for table, columns in _TABLES.items():
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns}){suffix}")
            if self.dialect == "sqlite":
                db.execute(
                    "CREATE INDEX IF NOT EXISTS by_owner ON session_history(owner,profile,touched)"
                )
            elif not db.execute(
                "SHOW INDEX FROM session_history WHERE Key_name='by_owner'"
            ).fetchone():
                db.execute("CREATE INDEX by_owner ON session_history(owner,profile,touched)")
            # Old snapshots have no creation time. Keep their original text and sort them
            # below dated conversations until a new turn adds a real timestamp.
            rows = db.execute(
                "SELECT s.owner,s.state FROM sessions s LEFT JOIN session_history h "
                "ON h.sid=s.id WHERE h.sid IS NULL"
            ).fetchall()
            for row in rows:
                self._index(db, json.loads(row["state"]), row["owner"], 0)

    @staticmethod
    def _index(db, view, owner, touched):
        title, body = index_content(view)
        sql = (
            "INSERT INTO session_history(sid,owner,profile,title,body,touched) VALUES(?,?,?,?,?,?)"
        )
        if db.dialect == "mysql":
            sql += " ON DUPLICATE KEY UPDATE title=?,body=?,touched=?"
        else:
            sql += " ON CONFLICT(sid) DO UPDATE SET title=?,body=?,touched=?"
        db.execute(
            sql,
            (view["sessionId"], owner, view["profile"], title, body, touched, title, body, touched),
        )

    def history(self, owner, profile, query, offset, limit):
        locate = "strpos" if self.dialect == "postgresql" else "INSTR"
        with self.transaction() as db:
            items = db.execute(
                "SELECT sid,title,touched FROM session_history WHERE owner=? AND profile=? "
                f"AND title<>'' AND {locate}(body,?)>0 ORDER BY touched DESC,sid DESC LIMIT ? OFFSET ?",
                (owner, profile, query.strip().casefold(), limit + 1, offset),
            ).fetchall()
        return {
            "items": [
                {
                    "sessionId": r["sid"],
                    "title": tenant_redacted(r["title"]),
                    "updatedAt": r["touched"],
                }
                for r in items[:limit]
            ],
            "more": len(items) > limit,
        }

    def new(self, owner: str, profile: str) -> dict:
        from .graph import empty_view

        view = {
            **empty_view(),
            "sessionId": uuid4().hex,
            "profile": profile,
            "listVersion": 0,
        }
        with self.transaction() as db:
            prefs = self.preferences(db, owner + profile)
            for key in ("quiet", "cat", "bathroom", "district", "mode", "budget"):
                if key in prefs:
                    field = _RANKING[key] if prefs[key].get("preferred") else key
                    view["filters"][field] = prefs[key]["value"]
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (view["sessionId"], owner, json.dumps(view, ensure_ascii=False)),
            )
        return view

    @staticmethod
    def read(db, owner: str, sid: str, *, lock=True) -> dict:
        row = db.execute(
            "SELECT state FROM sessions WHERE id=? AND owner=?" + (db.lock if lock else ""),
            (sid, owner),
        ).fetchone()
        return DemoStore._view(row)

    @staticmethod
    def _view(row):
        from .identity import require_active

        if not row:
            raise HTTPException(404, "找不到当前会话，请重新开始。")
        view = normalize(json.loads(row["state"]))
        require_active(view["profile"])
        view.setdefault("listVersion", view["version"])
        # Pre-upgrade cards have neither a fee snapshot nor a graph checkpoint.
        # Keep historical receipts but require a fresh preview for such cards.
        if view.get("draft") and "draftVersion" not in view["draft"]:
            view["draft"] = None
        return view

    @classmethod
    @contextmanager
    def edit_turn(cls, db, owner, sid):
        """One locked read for a chat commit, including the previous draft.

        The original JSON stays private to this transaction. Callers that
        edited a snapshot outside this lock must still use save().
        """
        previous = db.execute(
            "SELECT owner,state FROM sessions WHERE id=? AND owner=?" + db.lock,
            (sid, owner),
        ).fetchone()
        view = cls._view(previous)
        yield view
        if view["sessionId"] != sid:
            raise HTTPException(409, "会话引用发生变化，请刷新后再试。")
        cls._save_locked(db, view, previous, chat_turn=True)

    @staticmethod
    def save(db, view):
        # Target the old primary key directly. A session can have only one live draft.
        sid = view["sessionId"]
        previous = db.execute(
            "SELECT owner,state FROM sessions WHERE id=?" + db.lock, (sid,)
        ).fetchone()
        DemoStore._save_locked(db, view, previous, chat_turn=False)

    @staticmethod
    def _save_locked(db, view, previous, *, chat_turn):
        sid = view["sessionId"]
        before = json.loads(previous["state"])
        if before["version"] != view["version"]:
            raise HTTPException(409, "会话已更新，请刷新后再试。")
        old = before.get("draft")
        if old and old["draftId"] != (view.get("draft") or {}).get("draftId"):
            if (view.get("bookingOperation") or {}).get("status") in (
                "SUBMITTING",
                "VERIFYING",
            ):
                # An unrelated search must not discard the only retry credential.
                view["draft"] = old
            else:
                op = view.get("bookingOperation") or {}
                same = op.get("operationId") == old["draftId"]
                view.setdefault("decisions", {})[old["draftId"]] = {
                    "status": op["status"] if same else "SUPERSEDED",
                    "message": op.get("message", "") if same else "",
                }
                db.execute(
                    "UPDATE booking_ops SET status='SUPERSEDED',checkpoint=NULL "
                    "WHERE id=? AND sid=? AND status='WAITING'",
                    (old["draftId"], sid),
                )
        view["version"] += 1
        # append_turn already binds any freshly verified receipt to the reply.
        # Never backfill an older booking as a third message in a chat delta.
        if not chat_turn:
            append_booking(view, before)
        if len(view["messages"]) != len(before["messages"]):
            DemoStore._index(db, view, previous["owner"], time.time_ns() // 1_000_000)
        db.execute(
            "UPDATE sessions SET state=? WHERE id=?",
            (json.dumps(view, ensure_ascii=False), sid),
        )

    @staticmethod
    def _digest(sid, msgid, text):
        # Long-lived idempotency does not need an unbounded second transcript.
        return "sha256:" + sha256(f"{sid}\0{msgid}\0{text}".encode()).hexdigest()

    @classmethod
    def repeat(cls, db, sid: str, msgid: str, text: str):
        row = db.execute(
            "SELECT text,action FROM turns WHERE sid=? AND msgid=?", (sid, msgid)
        ).fetchone()
        if (
            row
            and row["text"] != cls._digest(sid, msgid, text)
            and (row["text"].startswith("sha256:") or row["text"] != text)
        ):
            raise HTTPException(409, "这条消息编号已经使用。")
        return row["action"] if row else None

    @staticmethod
    def ensure_idle(db, sid):
        row = db.execute(
            "SELECT expires_at FROM active_runs WHERE sid=?" + db.lock, (sid,)
        ).fetchone()
        if row and row["expires_at"] > time.time():
            raise HTTPException(409, "本会话正在处理上一条消息，请稍后重试。")
        if row:
            db.execute("DELETE FROM active_runs WHERE sid=?", (sid,))

    @classmethod
    def claim(cls, db, sid, msgid, text, run_id, ttl=60):
        """Call within the session read transaction, before starting an external tool."""
        action = cls.repeat(db, sid, msgid, text)
        if action:
            return action
        if db.dialect == "postgresql":
            # Never overwrite a live lease. The old run ID remains fenced
            # out by finish() even after a new worker claims an expired turn.
            now = int(time.time())
            changed = db.execute(
                "INSERT INTO active_runs (sid,run_id,msgid,expires_at) VALUES(?,?,?,?) "
                "ON CONFLICT(sid) DO UPDATE SET run_id=excluded.run_id, "
                "msgid=excluded.msgid,expires_at=excluded.expires_at "
                "WHERE active_runs.expires_at<=?",
                (sid, run_id, msgid, now + ttl, now),
            ).rowcount
            if changed != 1:
                raise HTTPException(409, "本会话正在处理上一条消息，请稍后重试。")
            return None
        cls.ensure_idle(db, sid)
        db.execute(
            "INSERT INTO active_runs VALUES(?,?,?,?)",
            (sid, run_id, msgid, int(time.time()) + ttl),
        )
        return None

    @classmethod
    def finish(cls, db, sid, msgid, text, run_id, action):
        # A lease that GET already considers expired must not become a
        # completed answer simply because no other run has claimed it yet.
        now = int(time.time())
        if db.dialect == "postgresql":
            # No receipt without the exact original lease. The row and
            # the session update are committed together by the caller.
            inserted = db.execute(
                "WITH finished AS ("
                "DELETE FROM active_runs WHERE sid=? AND run_id=? AND msgid=? "
                "AND expires_at>? RETURNING sid,msgid"
                ") INSERT INTO turns (sid,msgid,text,action) "
                "SELECT sid,msgid,?,? FROM finished",
                (sid, run_id, msgid, now, cls._digest(sid, msgid, text), action),
            ).rowcount
            if inserted != 1:
                raise HTTPException(409, "任务已失效，请刷新会话。")
            return
        if not db.execute(
            "DELETE FROM active_runs WHERE sid=? AND run_id=? AND msgid=? AND expires_at>?",
            (sid, run_id, msgid, now),
        ).rowcount:
            raise HTTPException(409, "任务已失效，请刷新会话。")
        db.execute(
            "INSERT INTO turns VALUES(?,?,?,?)", (sid, msgid, cls._digest(sid, msgid, text), action)
        )

    @staticmethod
    def release(db, sid, run_id):
        db.execute("DELETE FROM active_runs WHERE sid=? AND run_id=?", (sid, run_id))

    @staticmethod
    def preferences(db, user):
        rows = db.execute(
            "SELECT pref_key,pref_value,version FROM preferences "
            "WHERE owner=? AND pref_value IS NOT NULL ORDER BY pref_key",
            (user,),
        )
        prefs = {
            row["pref_key"]: {
                "value": json.loads(row["pref_value"]),
                "version": row["version"],
            }
            for row in rows
        }
        for key, flag in _RANKING.items():
            marker = prefs.pop(flag, None)
            base = prefs.get(key)
            # An old editor can update/delete the requirement on its own. An
            # orphan or stale marker must never reactivate after that.
            if (
                marker
                and base
                and base["value"] is False
                and marker["version"] == base["version"]
                and marker["value"] is True
            ):
                base.update(value=True, preferred=True)
        return prefs

    @staticmethod
    def put_preference(db, user, key, value, version=None, *, preferred=False):
        if key in _RANKING.values() or preferred and (key not in _RANKING or value is not True):
            raise ValueError("Invalid preference scope")
        # A tombstone preserves the sequence across delete/recreate, without retaining the value.
        insert = "INSERT INTO preferences VALUES(?,?,NULL,0)"
        insert += (
            " ON DUPLICATE KEY UPDATE version=version"
            if db.dialect == "mysql"
            else " ON CONFLICT(owner,pref_key) DO NOTHING"
        )
        db.execute(insert, (user, key))
        row = db.execute(
            "SELECT pref_value,version FROM preferences WHERE owner=? AND pref_key=?" + db.lock,
            (user, key),
        ).fetchone()
        current = row["version"] if row["pref_value"] is not None else 0
        if version is not None and version != current:
            raise HTTPException(409, "偏好已更新，请重新读取。")
        if value is None and not current:
            raise HTTPException(404, "找不到该偏好。")
        next_version = row["version"] + 1
        raw = (
            json.dumps(False if preferred else value, ensure_ascii=False)
            if value is not None
            else None
        )
        db.execute(
            "UPDATE preferences SET pref_value=?,version=? WHERE owner=? AND pref_key=?",
            (raw, next_version, user, key),
        )
        entry = {"key": key, "value": value, "version": next_version}
        if key in _RANKING:
            # The primary row lock and the enclosing transaction fence both
            # writes. No DDL, separate grant or independent version sequence.
            flag = _RANKING[key]
            db.execute("DELETE FROM preferences WHERE owner=? AND pref_key=?", (user, flag))
            if preferred:
                db.execute(
                    "INSERT INTO preferences(owner,pref_key,pref_value,version) VALUES(?,?,?,?)",
                    (user, flag, "true", next_version),
                )
                entry["preferred"] = True
        return entry

    @classmethod
    def delete_preference(cls, db, user, key, version=None):
        return cls.put_preference(db, user, key, None, version)
