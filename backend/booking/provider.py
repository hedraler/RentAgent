"""Simulated business service. The provider owns its idempotency and inventory checks."""

from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from .. import catalog

RELEASED = {"WITHDRAWN", "REJECTED", "CANCELLED"}


def public_receipt(row):
    """Legacy receipts may predate request IDs, unit IDs and dates in result."""
    item = json.loads(row["result"])
    return {
        "id": item.get("id") or row["id"],
        "requestId": row["id"],
        "unitId": row["unit"],
        "slot": row["slot"],
        "name": item.get("name") or row["unit"],
        "status": item["status"],
        "simulated": True,
    }


def _archive(db, row):
    # The active row is locked. History retains the original snapshot fingerprint.
    db.execute(
        "INSERT INTO booking_history VALUES(?,?,?,?,?,?)",
        tuple(row[k] for k in ("id", "owner", "sid", "unit", "slot", "result")),
    )
    db.execute("DELETE FROM bookings WHERE id=?", (row["id"],))
    db.execute(
        "DELETE FROM booking_holds WHERE id IN "
        "(SELECT id FROM booking_ops WHERE request_id=? AND owner=?)",
        (row["id"], row["owner"]),
    )


def _archive_closed(db, rows):
    # A legacy data import or an independent landlord action can change result.
    # Lock only closed rows, in stable ID order, and recheck before moving them.
    for entry in sorted(rows, key=lambda r: r["id"]):
        if json.loads(entry["result"])["status"] not in RELEASED:
            continue
        row = db.execute("SELECT * FROM bookings WHERE id=?" + db.lock, (entry["id"],)).fetchone()
        if row and json.loads(row["result"])["status"] in RELEASED:
            _archive(db, row)


class Changed(Exception):
    """A definitive business rejection. The client may select a new slot."""

    def __init__(self, message: str, **changes):
        super().__init__(message)
        self.changes = changes


@dataclass(frozen=True)
class Lookup:
    status: Literal["FOUND", "ABSENT", "PENDING", "UNKNOWN"]
    booking: dict | None = None


def _fingerprint(draft: dict) -> str:
    snapshot = json.dumps(draft, sort_keys=True, separators=(",", ":"))
    return sha256(snapshot.encode()).hexdigest()


class DemoBookings:
    def __init__(self, clock):
        self.clock = clock

    def terms(self, uid):
        return {
            "feeFen": 0,
            "feeNote": "模拟看房申请免费，提交时无需支付。",
            "termsVersion": 1,
        }

    def _verified_terms(self, uid):
        try:
            terms = self.terms(uid)
        except (TimeoutError, ConnectionError) as exc:
            raise Changed("暂时无法核验预约费用，请重新预览。") from exc
        # Missing fields cannot imply a free appointment. bool is an int subclass.
        if (
            not isinstance(terms, dict)
            or set(terms) != {"feeFen", "feeNote", "termsVersion"}
            or type(terms["feeFen"]) is not int
            or terms["feeFen"] < 0
            or type(terms["termsVersion"]) is not int
            or terms["termsVersion"] < 1
            or not isinstance(terms["feeNote"], str)
            or not terms["feeNote"].strip()
        ):
            raise Changed("预约费用或条款不完整，请重新预览。")
        return terms

    def get_my_calendar(self, db, user):
        rows = db.execute(
            "SELECT *,1 AS occupying FROM bookings WHERE owner=? UNION ALL "
            "SELECT *,0 AS occupying FROM booking_history WHERE owner=? ORDER BY slot,id",
            (user, user),
        ).fetchall()
        _archive_closed(db, [row for row in rows if row["occupying"]])
        return [public_receipt(row) for row in rows]

    @staticmethod
    def entry(db, user, request_id, *, lock=False):
        row = db.execute(
            "SELECT * FROM bookings WHERE id=? AND owner=?" + (db.lock if lock else ""),
            (request_id, user),
        ).fetchone()
        if row:
            if json.loads(row["result"])["status"] in RELEASED:
                _archive_closed(db, [row])
            return row
        return db.execute(
            "SELECT * FROM booking_history WHERE id=? AND owner=?", (request_id, user)
        ).fetchone()

    @staticmethod
    def withdraw(db, user, request_id):
        row = DemoBookings.entry(db, user, request_id, lock=True)
        if row and json.loads(row["result"])["status"] == "REQUESTED":
            item = json.loads(row["result"])
            item["status"] = "WITHDRAWN"
            row["result"] = json.dumps(item, ensure_ascii=False)
            _archive(db, row)
        return row

    @staticmethod
    def deliver(receipt):
        """Transport boundary after commit, replaceable in fault-injection tests."""
        return receipt

    def available(self, db, user, uid, published=None, own_hold=""):
        slots = catalog.upcoming_slots(uid, self.clock())
        _archive_closed(
            db,
            db.execute(
                "SELECT id,result FROM bookings WHERE unit=? OR owner=?", (uid, user)
            ).fetchall(),
        )
        occupied = db.execute(
            "SELECT slot FROM bookings WHERE unit=? OR owner=? UNION ALL "
            "SELECT slot FROM booking_holds WHERE (unit=? OR owner=?) AND id<>?",
            (uid, user, uid, user, own_hold),
        )
        taken = {row["slot"] for row in occupied}
        return [s for s in slots if s not in taken and (published is None or s in published)]

    def preview_booking(self, db, user, unit, slot, version):
        now = self.clock()
        uid = unit["unitId"]
        draft_id = str(uuid4())
        draft = {
            "draftId": draft_id,
            "operationId": draft_id,
            "draftVersion": version,
            "requestId": str(uuid4()),
            "unitId": uid,
            "name": unit["name"],
            "monthlyRentFen": unit["monthlyRentFen"],
            "revision": unit["revision"],
            "slot": slot,
            "timezone": "Asia/Shanghai",
            "simulated": True,
            "expiresAt": (now + timedelta(minutes=10)).isoformat(),
            **self._verified_terms(uid),
        }
        self.verify(db, user, draft)
        return draft

    def verify(self, db, user, draft):
        if self.clock() >= datetime.fromisoformat(draft["expiresAt"]):
            raise Changed("确认已过期，请重新选择。")
        uid = draft["unitId"]
        unit = catalog.UNITS.get(uid)
        if not unit or unit["availability"] != "AVAILABLE":
            raise Changed("房源已下架或出租，请重新选择。")
        if unit["monthlyRentFen"] != draft["monthlyRentFen"]:
            rent = unit["monthlyRentFen"]
            raise Changed(
                f"月租已从 {draft['monthlyRentFen'] / 100:g} 元改为 {rent / 100:g} 元，请重新搜索确认。",
                monthlyRentFen=rent,
            )
        if unit["revision"] != draft["revision"] or unit["name"] != draft["name"]:
            raise Changed("房源资料已更新，请重新搜索确认。", revision=unit["revision"])
        terms = self._verified_terms(uid)
        if any(draft.get(k) != v for k, v in terms.items()):
            raise Changed("预约费用或条款已变化，请重新确认。", **terms)
        if draft["slot"] not in self.available(db, user, uid, own_hold=draft["draftId"]):
            raise Changed("时段已失效、被占用或与你的日历冲突，请重新选择。")

    def get_booking_by_request(self, db, user, draft):
        return self._lookup(db, user, draft)

    @staticmethod
    def _lookup(db, user, draft):
        row = DemoBookings.entry(db, user, draft["requestId"])
        if not row:
            return Lookup("ABSENT")
        receipt = json.loads(row["result"])
        if not secrets.compare_digest(receipt.get("snapshotHash", ""), _fingerprint(draft)):
            raise Changed("请求号与确认内容不一致。")
        return Lookup("FOUND", receipt)

    def submit_booking(self, db, user, sid, draft):
        """Replay an identical request even if inventory or time has since changed."""
        existing = self._lookup(db, user, draft)
        if existing.status == "FOUND":
            return existing.booking
        self.verify(db, user, draft)
        receipt = {
            "id": str(uuid4()),
            "status": "REQUESTED",
            "simulated": True,
            "requestId": draft["requestId"],
            "slot": draft["slot"],
            "name": draft["name"],
            "unitId": draft["unitId"],
            "snapshotHash": _fingerprint(draft),
        }
        try:
            db.execute(
                "INSERT INTO bookings VALUES(?,?,?,?,?,?)",
                (
                    draft["requestId"],
                    user,
                    sid,
                    draft["unitId"],
                    draft["slot"],
                    json.dumps(receipt, ensure_ascii=False),
                ),
            )
        except sqlite3.IntegrityError as exc:
            previous = self.get_booking_by_request(db, user, draft)
            if previous.status == "FOUND":
                return previous.booking
            raise Changed("该时段已被占用或与你的日历冲突。") from exc
        return receipt
