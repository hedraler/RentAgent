"""One durable spending authority for the entire EnjoyRent migration.

Amounts are integers in 10^-7 CNY. The old usage table remains append-compatible.
Only explicit enrolment may initialize the live execution. The legacy aggregate
and the execution limit are checked under the same write lock on every send.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "runtime" / "api-usage.sqlite3"
BUDGET_ID = "er-ms-20261218-131718"
SCALE = 10_000_000
HARD_LIMIT = 9 * SCALE
STOP_STATUS = 86
_USAGE = """CREATE TABLE IF NOT EXISTS usage(
  id TEXT PRIMARY KEY, run_id TEXT, started REAL, model TEXT, kind TEXT,
  reserved INTEGER, cost INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  status TEXT, ms REAL)"""
_STATE = """CREATE TABLE IF NOT EXISTS execution_budget(
  id TEXT PRIMARY KEY, since REAL NOT NULL, base_cost INTEGER NOT NULL,
  base_reserved INTEGER NOT NULL, baseline_pending INTEGER, cap INTEGER NOT NULL,
  provider INTEGER, stopped TEXT, notification TEXT)"""
_CALL = """CREATE TABLE IF NOT EXISTS execution_call(
  id TEXT PRIMARY KEY REFERENCES usage(id), budget_id TEXT NOT NULL,
  environment TEXT NOT NULL, phase TEXT NOT NULL, ceiling INTEGER NOT NULL,
  sent REAL, receipt TEXT UNIQUE, settled REAL)"""


class CloudError(RuntimeError):
    """Only fixed, non-sensitive reason codes leave the client."""


class BudgetExceeded(RuntimeError):
    def __init__(self, notice):
        super().__init__("budget_stopped")
        self.notice = notice


def ledger_path() -> Path:
    return Path(os.environ.get("RENT_LEDGER") or LIVE).resolve()


def marker(path=None):
    return (path or ledger_path()).with_suffix(".STOP.json")


def budget_limit() -> int:
    try:
        amount = Decimal(os.environ.get("RENT_BUDGET_CNY", "9"))
        if not amount.is_finite() or amount < 0:
            raise ValueError
        return int(min(amount, 9) * SCALE)
    except (InvalidOperation, ValueError) as exc:
        raise CloudError("invalid_budget") from exc


def _totals(db):
    total, held = db.execute(
        "SELECT COALESCE(sum(cost),0),COALESCE(sum(reserved),0) FROM usage"
    ).fetchone()
    if any(type(x) is not int or x < 0 for x in [total, held]):
        raise CloudError("invalid_ledger")
    return total, held


def _bootstrap(db, live):
    for ddl in (_USAGE, _STATE, _CALL):
        db.execute(ddl)
    if db.execute("SELECT 1 FROM execution_budget").fetchone():
        return
    previous, reserved = _totals(db)
    if live:
        # Record the actual protected copy. Never silently re-baseline after rollback.
        count = db.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
        if (count, previous, reserved) != (3093, 13_337_984, 0):
            raise CloudError("baseline_changed")
    db.execute(
        "INSERT INTO execution_budget VALUES(?,?,?,?,?,?,NULL,NULL,NULL)",
        (BUDGET_ID, time.time(), previous, reserved, 7_900_000 if live else 0, budget_limit()),
    )


@contextmanager
def ledger(*, initialize=False):
    path = ledger_path()
    live = path == LIVE.resolve()
    try:
        if not live:
            path.parent.mkdir(parents=True, exist_ok=True)
        uri = path.as_uri() + ("?mode=rw" if live else "?mode=rwc")
        with closing(sqlite3.connect(uri, uri=True, timeout=12, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                if initialize or not live:
                    _bootstrap(db, live)
                state = db.execute("SELECT * FROM execution_budget").fetchall()
                if len(state) != 1 or state[0]["id"] != BUDGET_ID:
                    raise CloudError("ledger_scope")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
    except (OSError, sqlite3.Error):
        raise CloudError("ledger_unavailable") from None


def state(db):
    info = dict(db.execute("SELECT * FROM execution_budget WHERE id=?", (BUDGET_ID,)).fetchone())
    total, held = _totals(db)
    if total < info["base_cost"]:
        raise CloudError("ledger_regressed")
    spent = max(total - info["base_cost"], info["provider"] or 0)
    # The earlier history imposes a separate, narrower lifetime constraint.
    cap = min(info["cap"], budget_limit(), HARD_LIMIT)
    available = min(HARD_LIMIT - spent - held, cap - info["base_cost"] - spent - held)
    return {
        **info,
        "cap": cap,
        "spent": spent,
        "reserved": held,
        "remaining": max(0, available),
        "total": total,
        "calls": db.execute("SELECT count(*) FROM execution_call").fetchone()[0],
    }


def snapshot():
    with ledger() as db:
        return state(db)


def _halt(db, reason, upper=0, sent=False, env=None, phase=None):
    current = state(db)
    if current["stopped"]:
        return json.loads(current["notification"])
    notice = {
        "id": BUDGET_ID,
        "code": "BUDGET_STOP",
        "reason": reason,
        "time": time.time(),
        "environment": env or os.getenv("RENT_ENV", "demo"),
        "phase": phase or os.getenv("RENT_PHASE", "0"),
        "spent": current["spent"],
        "reserved": current["reserved"],
        "provider": current["provider"],
        "baselinePending": current["baseline_pending"],
        "remaining": current["remaining"],
        "legacy": current["base_cost"],
        "unit": "1e-7 CNY",
        "nextUpper": upper,
        "lastRequestSent": sent,
        "inFlightCount": db.execute(
            "SELECT COUNT(*) FROM execution_call c JOIN usage u ON c.id=u.id "
            "WHERE c.sent IS NOT NULL AND u.reserved>0 AND u.status='pending'"
        ).fetchone()[0],
        "pendingWork": "停止本次索引、联调、重试、评测和后续阶段，保留检查点及未结算责任",
    }
    db.execute(
        "UPDATE execution_budget SET stopped=?,notification=? WHERE id=?",
        (reason, json.dumps(notice, ensure_ascii=False), BUDGET_ID),
    )
    return notice


def _signal(notice):
    if notice:
        # The transaction has committed even if an external file watcher fails.
        path = marker()
        if not path.exists():
            tmp = path.with_suffix(f".{os.getpid()}.{time.time_ns()}.tmp")
            try:
                tmp.write_text(json.dumps(notice, ensure_ascii=False), encoding="utf8")
                tmp.replace(path)
            except OSError:
                pass
        raise BudgetExceeded(notice)


def _guard(db, upper=0):
    current = state(db)
    if current["stopped"]:
        return json.loads(current["notification"])
    if marker().exists():
        return _halt(db, "checkpoint_stop")
    if current["cap"] < db.execute("SELECT cap FROM execution_budget").fetchone()[0]:
        db.execute("UPDATE execution_budget SET cap=?", (current["cap"],))
    if current["spent"] >= HARD_LIMIT or current["base_cost"] + current["spent"] >= HARD_LIMIT:
        return _halt(db, "limit_reached", upper)
    if upper > current["remaining"]:
        return _halt(db, "projected_overrun", upper)
    return None


def check():
    with ledger() as db:
        notice = _guard(db)
    _signal(notice)


def check_launcher():
    """Check this checkout before starting local CLI work, including offline demos."""
    if marker(LIVE).is_file():
        # A missing or damaged database must not mask a durable stop.
        raise BudgetExceeded({"id": BUDGET_ID, "code": "BUDGET_STOP", "reason": "checkpoint_stop"})
    if LIVE.is_file() or os.getenv("RENT_BUDGET_ID"):
        if ledger_path() != LIVE.resolve() or os.getenv("RENT_BUDGET_ID", BUDGET_ID) != BUDGET_ID:
            raise CloudError("ledger_scope")
        check()


@contextmanager
def cli_guard():
    """Translate the terminal signal once at a command-line boundary."""
    try:
        check_launcher()
        yield
    except BudgetExceeded as exc:
        print(json.dumps(exc.notice, ensure_ascii=False), flush=True)
        raise SystemExit(STOP_STATUS) from None
    except CloudError as exc:
        raise SystemExit("Billing protection unavailable: " + str(exc)) from None


def reserve(row):
    if type(row["reserved"]) is not int or row["reserved"] <= 0:
        raise CloudError("invalid_upper")
    with ledger() as db:
        grant = row.get("grant")
        if ledger_path() == LIVE.resolve() and not grant:
            raise CloudError("missing_input_grant")
        if grant:
            db.execute("""CREATE TABLE IF NOT EXISTS execution_grant(
                fingerprint TEXT PRIMARY KEY, call_id TEXT UNIQUE NOT NULL)""")
            if db.execute("SELECT 1 FROM execution_grant WHERE fingerprint=?", (grant,)).fetchone():
                raise CloudError("grant_already_used")
        notice = _guard(db, row["reserved"])
        if not notice:
            if grant:
                db.execute("INSERT INTO execution_grant VALUES(?,?)", (grant, row["id"]))
            db.execute(
                "INSERT INTO usage VALUES(:id,:run_id,:started,:model,:kind,:reserved,:cost,"
                ":input_tokens,:output_tokens,:status,:ms)",
                row,
            )
            db.execute(
                "INSERT INTO execution_call VALUES(?,?,?,?,?,NULL,NULL,NULL)",
                (
                    row["id"],
                    BUDGET_ID,
                    os.getenv("RENT_ENV", "demo"),
                    os.getenv("RENT_PHASE", "0"),
                    row["reserved"],
                ),
            )
    _signal(notice)


def dispatch(call_id):
    with ledger() as db:
        notice = _guard(db)
        if (
            not notice
            and db.execute(
                "UPDATE execution_call SET sent=? WHERE id=? AND sent IS NULL AND settled IS NULL",
                (time.time(), call_id),
            ).rowcount
            != 1
        ):
            raise CloudError("invalid_dispatch")
    _signal(notice)


def settle(row):
    with ledger() as db:
        call = db.execute("SELECT * FROM execution_call WHERE id=?", (row["id"],)).fetchone()
        if not call:
            raise CloudError("unknown_reservation")
        if call["settled"] is not None:
            notice = _guard(db)
        else:
            cost = row["cost"]
            if type(cost) is not int or cost < 0:
                raise CloudError("invalid_receipt")
            receipt = row.get("receipt")
            duplicate = (
                receipt
                and db.execute(
                    "SELECT id FROM execution_call WHERE receipt=? AND id<>?", (receipt, row["id"])
                ).fetchone()
            )
            if duplicate or not cost or row["reserved"]:
                row.update(reserved=call["ceiling"], cost=0)
                if duplicate:
                    row["status"] = "receipt_duplicate"
            else:
                db.execute(
                    "UPDATE execution_call SET receipt=?,settled=? WHERE id=?",
                    (receipt, time.time(), row["id"]),
                )
            db.execute(
                """UPDATE usage SET reserved=:reserved,cost=:cost,input_tokens=:input_tokens,
                    output_tokens=:output_tokens,status=:status,ms=:ms WHERE id=:id""",
                row,
            )
            current = state(db)
            reason = None
            if cost > call["ceiling"]:
                reason = "upper_breached"
            elif (
                current["spent"] >= HARD_LIMIT
                or current["base_cost"] + current["spent"] >= HARD_LIMIT
            ):
                reason = "limit_reached"
            notice = (
                _halt(
                    db,
                    reason,
                    sent=bool(call["sent"]),
                    env=call["environment"],
                    phase=call["phase"],
                )
                if reason
                else _guard(db)
            )
    _signal(notice)


def reconcile(confirmed_units):
    """Conservative matched execution total, net of historical charges. Never a credit."""
    if type(confirmed_units) is not int or confirmed_units < 0:
        raise CloudError("invalid_provider_total")
    with ledger() as db:
        db.execute(
            "UPDATE execution_budget SET provider=max(coalesce(provider,0),?)", (confirmed_units,)
        )
        rec = state(db)
        if (
            rec["provider"] >= HARD_LIMIT
            or rec["base_cost"] + rec["spent"] + rec["reserved"] > rec["cap"]
        ):
            notice = _halt(db, "provider_limit")
        else:
            notice = _guard(db)
    _signal(notice)


def enroll():
    with ledger(initialize=True) as db:
        notice = _guard(db)
    _signal(notice)


if __name__ == "__main__":
    import sys

    try:
        if sys.argv[1:] == ["enroll"]:
            enroll()
        else:
            check()
        print(json.dumps(snapshot(), ensure_ascii=False))
    except BudgetExceeded as exc:
        print(json.dumps(exc.notice, ensure_ascii=False))
        raise SystemExit(STOP_STATUS) from None
