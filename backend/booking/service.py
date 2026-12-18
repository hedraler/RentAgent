"""User-scoped intent, durable confirmation, and recovery by business request ID."""

from __future__ import annotations

import json
import secrets
import sqlite3
from hashlib import sha256

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from ..messages import card
from ..telemetry import booking_step
from ..views import public_view
from . import workflow
from .provider import Changed, public_receipt

PENDING = ("SUBMITTING", "VERIFYING")
STALE = "请使用最新的确认卡。"


def _hash(token):
    return sha256(token.encode()).hexdigest()


def _response(view, operation):
    if operation["status"] == "REJECTED":
        return JSONResponse(
            {
                "detail": operation["message"],
                "slots": operation["slots"],
                "operation": operation,
            },
            status_code=409,
        )
    if operation["status"] in PENDING:
        return JSONResponse(public_view(view), status_code=202)
    return {
        **public_view(view),
        "bookingOperation": operation,
        "booking": operation.get("booking") or view.get("booking"),
    }


class BookingService:
    def __init__(self, store, provider):
        self.store = store
        self.provider = provider

    def preview(self, owner, sid, body):
        with self.store.transaction() as db:
            view = self.store.read(db, owner, sid)
            self.store.ensure_idle(db, sid)
            if (view.get("bookingOperation") or {}).get("status") in PENDING:
                raise HTTPException(409, "上次申请仍在核对，请先查询原申请。")
            if view["version"] != body.version:
                raise HTTPException(409, "列表已更新，请刷新后再试。")
            unit = (
                card(view, body.messageId, body.unitId)
                if getattr(body, "messageId", None)
                else next((u for u in view["units"] if u["unitId"] == body.unitId), None)
            )
            if not unit:
                raise HTTPException(409, "请先选择当前列表里的房源。")
            user = owner + view["profile"]
            try:
                draft = self.provider.preview_booking(
                    db, user, unit, body.slot, view["version"] + 1
                )
            except Changed as exc:
                return JSONResponse(
                    {
                        "detail": str(exc),
                        "changes": exc.changes,
                        "slots": self.provider.available(db, user, body.unitId),
                    },
                    status_code=409,
                )
            token = secrets.token_urlsafe(32)
            with booking_step("暂停并保存确认检查点"):
                checkpoint = workflow.pause(draft)
            db.execute(
                "INSERT INTO booking_ops VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    draft["draftId"],
                    draft["requestId"],
                    sid,
                    user,
                    _hash(token),
                    json.dumps(draft, ensure_ascii=False),
                    checkpoint,
                    "WAITING",
                    "{}",
                ),
            )
            view["draft"] = {**draft, "confirmationToken": token}
            view["bookingOperation"] = None
            self.store.save(db, view)
            return public_view(view)

    def _load(self, db, owner, op_id, sid=None):
        # Always lock the session before the operation to keep SQL lock order stable.
        if sid is None:
            row = db.execute("SELECT sid FROM booking_ops WHERE id=?", (op_id,)).fetchone()
            if not row:
                raise HTTPException(404, "找不到当前会话，请重新开始。")
            sid = row["sid"]
        view = self.store.read(db, owner, sid)
        op = db.execute(
            "SELECT * FROM booking_ops WHERE id=? AND sid=? AND owner=?" + db.lock,
            (op_id, sid, owner + view["profile"]),
        ).fetchone()
        if not op:
            raise HTTPException(409, STALE)
        draft = json.loads(op["snapshot"])
        if draft["draftId"] != op_id or draft["requestId"] != op["request_id"]:
            raise HTTPException(409, STALE)
        return view, op, draft

    def _record(self, db, view, op, status, message, *, booking=None, **extra):
        detail = {
            "operationId": op["id"],
            "requestId": op["request_id"],
            "status": status,
            "message": message,
            "booking": booking,
            "simulated": True,
            **extra,
        }
        if json.loads(op["detail"]) == detail:
            return detail
        checkpoint = op["checkpoint"] if status in PENDING else None
        db.execute(
            "UPDATE booking_ops SET status=?,detail=?,checkpoint=? WHERE id=?",
            (status, json.dumps(detail, ensure_ascii=False), checkpoint, op["id"]),
        )
        if op["status"] == "COMPLETED":
            # Polling an old receipt must never clear a newer confirmation card.
            if (view.get("booking") or {}).get("requestId") == op["request_id"]:
                view["booking"] = booking
                if (view.get("bookingOperation") or {}).get("operationId") == op["id"]:
                    view["bookingOperation"] = detail
                self.store.save(db, view)
            return detail
        if status not in PENDING:
            db.execute("DELETE FROM booking_holds WHERE id=?", (op["id"],))
            view["draft"] = None
        if booking:
            view["booking"] = booking
        view["bookingOperation"] = detail
        self.store.save(db, view)
        return detail

    def _reject(self, db, view, op, draft, exc):
        slots = self.provider.available(db, op["owner"], draft["unitId"], own_hold=op["id"])
        return self._record(db, view, op, "REJECTED", str(exc), slots=slots, changes=exc.changes)

    def calendar(self, owner, sid):
        with self.store.transaction() as db:
            view = self.store.read(db, owner, sid)
            user = owner + view["profile"]
            current = view.get("booking") or {}
            request_id = current.get("requestId")
            # Only synchronize this session's receipt. Lock its operation
            # before reading inventory, in the same order as withdrawal.
            op = None
            if request_id:
                op = db.execute(
                    "SELECT * FROM booking_ops WHERE request_id=? AND owner=? AND sid=?" + db.lock,
                    (request_id, user, sid),
                ).fetchone()
            bookings = self.provider.get_my_calendar(db, user)
            result = {"bookings": bookings, "timezone": "Asia/Shanghai", "simulated": True}
            key = "requestId" if request_id else "id"
            latest = next((b for b in bookings if b[key] == current.get(key)), None)
            if latest and latest != current:
                if op and op["status"] == "COMPLETED":
                    self._complete(db, view, op, latest)
                else:
                    # Legacy receipts can predate both operations and request IDs.
                    view["booking"] = latest
                    self.store.save(db, view)
                result["view"] = public_view(view)
            return result

    def withdraw(self, owner, sid, request_id):
        with self.store.transaction() as db:
            # The caller can be in a different session. Only lock the source
            # session, avoiding an A -> B / B -> A lock cycle.
            caller = self.store.read(db, owner, sid, lock=False)
            user = owner + caller["profile"]
            row = db.execute(
                "SELECT id,sid FROM bookings WHERE owner=? AND id IN (?,?) UNION ALL "
                "SELECT id,sid FROM booking_history WHERE owner=? AND id IN (?,?)",
                (user, str(request_id), request_id.hex) * 2,
            ).fetchone()
            if not row:
                raise HTTPException(404, "找不到本人的申请。")
            view = self.store.read(db, owner, row["sid"])
            if view["profile"] != caller["profile"]:
                raise HTTPException(404, "找不到本人的申请。")
            op = db.execute(
                "SELECT * FROM booking_ops WHERE request_id=? AND owner=? AND sid=?" + db.lock,
                (row["id"], user, row["sid"]),
            ).fetchone()
            with booking_step("核验本人申请并撤回"):
                entry = self.provider.withdraw(db, user, row["id"])
            if not entry:
                raise HTTPException(404, "找不到本人的申请。")
            booking = public_receipt(entry)
            if op:
                self._complete(db, view, op, booking)
            else:
                current = view.get("booking") or {}
                if current.get("id") == booking["id"] and current != booking:
                    view["booking"] = booking
                    self.store.save(db, view)
            if booking["status"] != "WITHDRAWN":
                # Commit any observed landlord closure and the corresponding release.
                return JSONResponse({"detail": "只能撤回待房东确认的申请。"}, status_code=409)
            return {"booking": booking, "simulated": True}

    def decide(self, owner, op_id, action, token, version, sid=None):
        with self.store.transaction() as db:
            view, op, draft = self._load(db, owner, op_id, sid)
            if version is not None and version != draft["draftVersion"]:
                raise HTTPException(409, STALE)
            if action not in ("confirm", "dismiss") or (action == "confirm" and not token):
                raise HTTPException(409, STALE)
            if token is not None and not secrets.compare_digest(op["token_hash"], _hash(token)):
                raise HTTPException(409, STALE)
            if op["status"] in ("COMPLETED", "REJECTED") and action == "confirm":
                if op["status"] == "COMPLETED":
                    row = self.provider.entry(db, op["owner"], op["request_id"])
                    if row:
                        return _response(view, self._complete(db, view, op, public_receipt(row)))
                return _response(view, json.loads(op["detail"]))
            if op["status"] == "DISMISSED" and action == "dismiss":
                return public_view(view)
            if op["status"] in PENDING and action == "dismiss":
                raise HTTPException(409, "已发出的申请不能通过关闭草稿撤回。")
            if op["status"] not in ("WAITING", *PENDING):
                raise HTTPException(409, STALE)
            self.store.ensure_idle(db, op["sid"])
            if op["status"] == "WAITING":
                if (view.get("draft") or {}).get("draftId") != op_id:
                    raise HTTPException(409, STALE)
                if action == "dismiss":
                    with booking_step("恢复并结束草稿"):
                        workflow.resume(op["checkpoint"], draft)
                    self._record(db, view, op, "DISMISSED", "已放弃确认，未提交申请。")
                    return public_view(view)
                try:
                    with booking_step("复核房源与预约条件"):
                        self.provider.verify(db, op["owner"], draft)
                    # Keep a reservation until the outcome is definitive, even across
                    # sessions, restarts, provider timeouts and lost HTTP responses.
                    db.execute(
                        "INSERT INTO booking_holds VALUES(?,?,?,?)",
                        (op_id, op["owner"], draft["unitId"], draft["slot"]),
                    )
                except (Changed, sqlite3.IntegrityError) as exc:
                    reason = exc if isinstance(exc, Changed) else Changed("时段冲突，请重新选择。")
                    return _response(view, self._reject(db, view, op, draft, reason))
                self._record(db, view, op, "SUBMITTING", "已确认，正在提交模拟申请。")

        # The approval and hold are durable before a provider can see this request.
        view, detail = self._drive(owner, op_id, allow_submit=True)
        return _response(view, detail)

    def operation(self, owner, op_id):
        # A refresh can reconcile a receipt. Only an explicit POST can issue a write.
        return self._drive(owner, op_id, allow_submit=False)[1]

    def _drive(self, owner, op_id, *, allow_submit):
        with self.store.transaction() as db:
            view, op, draft = self._load(db, owner, op_id)
            if op["status"] == "COMPLETED" and not allow_submit:
                try:
                    lookup = self.provider.get_booking_by_request(db, op["owner"], draft)
                except (TimeoutError, ConnectionError, Changed) as exc:
                    raise HTTPException(503, "暂时无法核验申请状态。") from exc
                if lookup.status != "FOUND" or not lookup.booking:
                    raise HTTPException(503, "暂时无法核验申请状态。")
                return view, self._complete(db, view, op, lookup.booking)
            if op["status"] not in PENDING:
                detail = json.loads(op["detail"])
                return view, detail or {
                    "operationId": op["id"],
                    "requestId": op["request_id"],
                    "status": op["status"],
                    "booking": None,
                    "simulated": True,
                }
            try:
                with booking_step("按请求号查单"):
                    result = self.provider.get_booking_by_request(db, op["owner"], draft)
                if result.status == "FOUND" and result.booking:
                    return view, self._complete(db, view, op, result.booking)
                if result.status != "ABSENT":
                    return view, self._unknown(db, view, op)
                if not allow_submit:
                    self.provider.verify(db, op["owner"], draft)
                    return view, self._record(
                        db,
                        view,
                        op,
                        "VERIFYING",
                        "已核实当前无申请，可使用原确认卡重试。",
                        retryable=True,
                    )
                with booking_step("恢复确认流程并提交模拟申请"):
                    receipt = workflow.resume(
                        op["checkpoint"],
                        draft,
                        lambda: self.provider.submit_booking(db, op["owner"], op["sid"], draft),
                    )
            except Changed as exc:
                return view, self._reject(db, view, op, draft, exc)
            except (TimeoutError, ConnectionError):
                return view, self._unknown(db, view, op)

        # Commit the simulated business transaction separately. A crash here is
        # recoverable by querying bookings with the original request ID.
        try:
            # The transport may mutate its input. Keep the original flat receipt
            # for comparison only here, since a later lookup can observe a new status.
            received = self.provider.deliver(receipt.copy())
        except (TimeoutError, ConnectionError):
            received = None
        with self.store.transaction() as db:
            view, op, _ = self._load(db, owner, op_id)
            if op["status"] not in PENDING:
                return view, json.loads(op["detail"])
            if (
                not isinstance(received, dict)
                or received != receipt
                or received.get("simulated") is not True
            ):
                return view, self._unknown(db, view, op)
            return view, self._complete(db, view, op, receipt)

    def _unknown(self, db, view, op):
        return self._record(
            db,
            view,
            op,
            "VERIFYING",
            "正在核对原申请，请查询操作结果。",
            retryable=False,
        )

    def _complete(self, db, view, op, receipt):
        fields = ("id", "unitId", "requestId", "name", "slot", "status", "simulated")
        draft = json.loads(op["snapshot"])
        if not all(receipt.get(key) for key in fields) or any(
            receipt[key] != draft[key] for key in ("requestId", "unitId", "slot")
        ):
            if op["status"] == "COMPLETED":
                raise HTTPException(503, "暂时无法核验申请状态。")
            return self._unknown(db, view, op)
        booking = {key: receipt[key] for key in fields}
        message = {
            "REQUESTED": "模拟申请已提交，待房东确认。",
            "ACCEPTED": "房东已接受模拟申请。",
            "WITHDRAWN": "模拟申请已撤回。",
            "REJECTED": "房东已拒绝模拟申请。",
            "CANCELLED": "模拟申请已取消。",
        }
        return self._record(
            db,
            view,
            op,
            "COMPLETED",
            message.get(booking["status"], "模拟申请状态已更新。"),
            booking=booking,
        )
