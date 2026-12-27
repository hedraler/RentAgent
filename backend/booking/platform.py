"""EnjoyRent appointments. Persist confirmation intent before HTTP, reconcile by the same UUID."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import contracts
from ..catalog import SHANGHAI
from ..enjoy import BASE, PROFILE, UNAVAILABLE, live
from ..identity import request_owner
from ..messages import card
from ..views import public_view
from . import Confirm, Preview
from .service import PENDING, STALE, _hash

LABELS = {
    "REQUESTED": "已提交，待房东确认",
    "ACCEPTED": "房东已接受，待支付预约款",
    "PAID": "预约款已支付",
    "ARRIVED": "已到场",
    "CANCELLED": "已取消",
    "REVIEW": "平台核查中",
    "EXPIRED": "已过期",
    "NO_SHOW": "未到场",
}
TERMINAL_OPERATION_NOTES = {
    "REJECTED": "最近一次看房申请操作未成功，没有取得该次申请的成功回执。",
    "DISMISSED": "最近一次看房申请草稿已放弃，没有提交。",
}


def selection(unit, slot):
    return {
        "unitId": int(unit["unitId"]),
        "propertyId": int(unit["propertyId"]),
        "revision": unit["revision"],
        "monthlyRentFen": unit["monthlyRentFen"],
        "startsAt": slot,
    }


def receipt(row, draft):
    try:
        if (
            not isinstance(row, dict)
            or str(row["unitId"]) != draft["unitId"]
            or str(row["propertyId"]) != draft["propertyId"]
            or row["requestId"] != draft["requestId"]
            or type(row["id"]) is not int
            or row["id"] <= 0
            or not isinstance(row["status"], str)
            or row["status"] not in LABELS
            or row.get("simulated")
            or (draft.get("id") and str(row["id"]) != draft["id"])
        ):
            raise ValueError
        slot = datetime.fromisoformat(row["startsAt"])
        if not slot.tzinfo:
            raise ValueError
        return {
            "id": str(row["id"]),
            "unitId": draft["unitId"],
            "propertyId": draft["propertyId"],
            "slot": slot.astimezone(SHANGHAI).isoformat(),
            "name": draft["name"],
            "requestId": draft["requestId"],
            "status": row["status"],
            "simulated": False,
        }
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, UNAVAILABLE) from None


async def lookup(draft):
    row = await live.get().request(f"{BASE}/bookings/{draft['requestId']}")
    return None if row is None else receipt(row, draft)


def draft_evidence(expires_at):
    """Read-only evidence for an unsubmitted card, never for a pending operation."""
    try:
        deadline = datetime.fromisoformat(expires_at)
        if deadline.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return "UNCONFIRMED", "无法核实这张确认卡的有效期，请先核对申请状态，不要重复提交。"
    if deadline <= datetime.now(SHANGHAI):
        return (
            "DRAFT_EXPIRED",
            "最近一次看房申请草稿已过期，未提交。原确认卡不能再确认，需要重新选择看房时间并预览。",
        )
    return (
        "DRAFT",
        "本次仅有对话中的待确认草稿，没有提交或平台收件。在本对话确认卡核对，草稿不在我的订单中。",
    )


async def status_note(snapshot, *, check_draft_expiry=False):
    current = snapshot.get("bookingOperation") or {}
    if current.get("status") in PENDING:
        draft = snapshot.get("draft")
        if (
            isinstance(draft, dict)
            and draft.get("requestId")
            and draft["requestId"] == current.get("requestId")
        ):
            if latest := await lookup(draft):
                return f"已按原申请编号核实，{LABELS[latest['status']]}。", latest
        return "上次申请的结果还在核对中，请点确认卡里的「查询进度」。", None
    if snapshot.get("draft"):
        if check_draft_expiry:
            return draft_evidence(snapshot["draft"].get("expiresAt"))[1], None
        return "当前确认卡还没有提交。请在卡片里核对时间和房源后确认。", None
    # A failed or dismissed operation has no receipt of its own. A receipt
    # retained for a previous request must never stand in for this one.
    if terminal := TERMINAL_OPERATION_NOTES.get(current.get("status")):
        return terminal, None
    if snapshot.get("booking"):
        latest = await lookup(snapshot["booking"])
        if latest:
            status = LABELS.get(latest["status"], latest["status"])
            return (
                f"本次对话最近一笔看房申请是{latest['name']}，{status}。其他预约可在「我的订单」查看。",
                latest,
            )
    return "本次对话没有可核验的申请。你可以在「我的订单」查看全部预约。", None


def read_operation(store, db, owner, oid):
    row = db.execute(
        "SELECT sid FROM booking_ops WHERE id=? AND owner=?", (oid, owner + PROFILE)
    ).fetchone()
    if not row:
        raise HTTPException(404, "没有找到本人的申请。")
    view = store.read(db, owner, row["sid"])
    op = db.execute(
        "SELECT * FROM booking_ops WHERE id=? AND owner=?" + db.lock, (oid, owner + PROFILE)
    ).fetchone()
    draft = json.loads(op["snapshot"])
    if (
        draft["requestId"] != op["request_id"]
        or draft["draftId"] != oid
        or draft["simulated"] is not False
    ):
        raise HTTPException(409, STALE)
    return view, op, draft


def record(store, db, view, op, status, note, booking=None, retryable=False):
    detail = {
        "status": status,
        "operationId": op["id"],
        "requestId": op["request_id"],
        "message": note,
        "booking": booking,
        "simulated": False,
        "retryable": retryable,
    }
    if json.loads(op["detail"]) == detail:
        return detail
    db.execute(
        "UPDATE booking_ops SET status=?,detail=?,checkpoint=? WHERE id=?",
        (
            status,
            json.dumps(detail, ensure_ascii=False),
            str(time.time()) if status == "SUBMITTING" else None,
            op["id"],
        ),
    )
    if (view.get("draft") or {}).get("draftId") == op["id"]:
        view["bookingOperation"] = detail
        if status not in PENDING:
            view["draft"] = None
        if booking:
            view["booking"] = booking
        store.save(db, view)
    return detail


def reconcile_in_turn(db, view, owner, latest):
    """Only close this actor's pending operation inside the existing single turn commit."""
    op = view.get("bookingOperation") or {}
    if op.get("status") not in PENDING:
        return
    draft = view.get("draft") or {}
    if (
        op.get("requestId") != latest["requestId"]
        or op.get("operationId") != draft.get("draftId")
        or draft.get("requestId") != latest["requestId"]
        or draft.get("unitId") != latest["unitId"]
        or draft.get("propertyId") != latest["propertyId"]
    ):
        raise HTTPException(409, STALE)
    op.update(status="COMPLETED", booking=latest, message=LABELS[latest["status"]], retryable=False)
    row = db.execute(
        "UPDATE booking_ops SET status='COMPLETED',detail=?,checkpoint=NULL "
        "WHERE owner=? AND sid=? AND id=? AND request_id=? AND status IN ('VERIFYING','SUBMITTING')",
        (
            json.dumps(op, ensure_ascii=False),
            owner + PROFILE,
            view["sessionId"],
            draft["draftId"],
            latest["requestId"],
        ),
    )
    if row.rowcount != 1:
        raise HTTPException(409, STALE)
    view["draft"] = None


def install_platform_booking(app, store, prefix):
    def read(owner, sid):
        with store.transaction() as db:
            return store.read(db, owner, sid, lock=False)

    @app.get(
        prefix + "/sessions/{sid}/slots/{uid}",
        responses=contracts.responses(contracts.Window, booking=True),
    )
    async def window(sid: str, uid: str, messageId: str, owner: str = Depends(request_owner)):
        view = await asyncio.to_thread(read, owner, sid)
        unit = card(view, messageId, uid)
        await live.get().recheck([unit])
        limits = await live.get().window()
        return {**limits, "timezone": "Asia/Shanghai", "simulated": False}

    @app.post(
        prefix + "/sessions/{sid}/drafts",
        responses=contracts.responses(contracts.SessionView, booking=True),
    )
    async def preview(sid: str, body: Preview, owner: str = Depends(request_owner)):
        view = await asyncio.to_thread(read, owner, sid)
        if body.version != view["version"] or not body.messageId:
            raise HTTPException(409, STALE)
        unit = card(view, body.messageId, body.unitId)
        try:
            requested = datetime.fromisoformat(body.slot)
            if requested.tzinfo != SHANGHAI or requested.second or requested.microsecond:
                raise ValueError
            slot = requested.isoformat(timespec="seconds")
        except ValueError:
            raise HTTPException(422, "请按北京时间选择看房日期和时间。") from None
        terms = await live.get().window(selection(unit, slot))
        oid, token = str(uuid4()), secrets.token_urlsafe(32)
        draft = {
            **{
                key: unit[key]
                for key in ("unitId", "propertyId", "name", "monthlyRentFen", "revision")
            },
            "draftId": oid,
            "operationId": oid,
            "requestId": str(uuid4()),
            "draftVersion": body.version + 1,
            "slot": slot,
            "simulated": False,
            "timezone": "Asia/Shanghai",
            "expiresAt": (datetime.now(SHANGHAI) + timedelta(minutes=10)).isoformat(),
            "feeFen": terms["feeFen"],
            "feeNote": terms["feeNote"],
            "termsVersion": 1,
        }

        def save():
            with store.transaction() as db:
                current = store.read(db, owner, sid)
                store.ensure_idle(db, sid)
                if current["version"] != body.version:
                    raise HTTPException(409, STALE)
                if (current.get("bookingOperation") or {}).get("status") in PENDING:
                    raise HTTPException(409, "请先核对上一笔申请。")
                db.execute(
                    "INSERT INTO booking_ops VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        oid,
                        draft["requestId"],
                        sid,
                        owner + PROFILE,
                        _hash(token),
                        json.dumps(draft, ensure_ascii=False),
                        None,
                        "WAITING",
                        "{}",
                    ),
                )
                current["draft"] = {**draft, "confirmationToken": token}
                current["bookingOperation"] = None
                store.save(db, current)
                return public_view(current)

        return await asyncio.to_thread(save)

    def begin(owner, oid, decision=None, dismiss=False):
        with store.transaction() as db:
            view, op, draft = read_operation(store, db, owner, oid)
            if decision:
                if (
                    decision.draftVersion != draft["draftVersion"]
                    or not decision.confirmationToken
                    or not hmac.compare_digest(op["token_hash"], _hash(decision.confirmationToken))
                ):
                    raise HTTPException(409, STALE)
                store.ensure_idle(db, view["sessionId"])
            state = op["status"]
            if state in {"SUPERSEDED", "DISMISSED"}:
                raise HTTPException(409, STALE)
            if dismiss:
                if state != "WAITING":
                    raise HTTPException(409, "申请已提交或正在核对，请查看订单。")
                record(store, db, view, op, "DISMISSED", "已放弃，未提交申请。")
                return public_view(view)
            if state == "REJECTED" and decision:
                raise HTTPException(409, json.loads(op["detail"])["message"])
            retry = state == "VERIFYING" and json.loads(op["detail"]).get("retryable")
            submit = bool(decision and (state == "WAITING" or retry))
            if submit:
                if (view.get("draft") or {}).get("draftId") != oid:
                    raise HTTPException(409, STALE)
                if datetime.fromisoformat(draft["expiresAt"]) <= datetime.now(SHANGHAI):
                    if state == "WAITING":
                        raise HTTPException(409, "确认已过期，请重新选择看房时间。")
                    submit = False
                else:
                    record(store, db, view, op, "SUBMITTING", "正在提交并核对结果。")
            return view, op, draft, submit

    def finish(owner, oid, outcome=None, rejected=None, *, checked=False, submit=False):
        with store.transaction() as db:
            view, op, draft = read_operation(store, db, owner, oid)
            if op["status"] not in PENDING:
                return view, json.loads(op["detail"])
            if outcome:
                detail = record(
                    store,
                    db,
                    view,
                    op,
                    "COMPLETED",
                    LABELS.get(outcome["status"], "请查看订单。"),
                    outcome,
                )
            elif rejected:
                detail = record(store, db, view, op, "REJECTED", rejected)
            elif (
                not submit
                and op["status"] == "SUBMITTING"
                and time.time() - float(op["checkpoint"]) < 15
            ):
                detail = json.loads(op["detail"])
            elif checked and datetime.fromisoformat(draft["expiresAt"]) <= datetime.now(SHANGHAI):
                detail = record(
                    store, db, view, op, "REJECTED", "原请求未查到预约，确认卡已过期，请重新选时。"
                )
            else:
                detail = record(
                    store,
                    db,
                    view,
                    op,
                    "VERIFYING",
                    "原请求暂未查到订单，可按原号重试。"
                    if checked
                    else "结果暂不确定，请查询进度，勿重复申请。",
                    retryable=checked,
                )
            return view, detail

    async def resolve(owner, oid, decision=None):
        view, op, draft, submit = await asyncio.to_thread(begin, owner, oid, decision)
        if op["status"] == "COMPLETED":
            latest = await lookup(draft)
            if latest is None:
                raise HTTPException(503, UNAVAILABLE)
            detail = {**json.loads(op["detail"]), "booking": latest}
            if (view.get("booking") or {}).get("requestId") == draft["requestId"]:
                view["booking"] = latest
            if (view.get("bookingOperation") or {}).get("operationId") == oid:
                view["bookingOperation"] = detail
            return view, detail
        if not submit and op["status"] not in PENDING:
            return view, json.loads(op["detail"]) or {
                "operationId": oid,
                "requestId": draft["requestId"],
                "simulated": False,
                "booking": None,
                "status": "WAITING",
                "message": "请核对后确认。",
            }
        outcome, rejected, checked = None, None, False
        try:
            if not submit or op["status"] == "VERIFYING":
                outcome = await lookup(draft)
                checked = True
            if submit and not outcome:
                checked = False
                data = await live.get().request(
                    BASE + "/bookings",
                    {
                        "selection": selection(draft, draft["slot"]),
                        "requestId": draft["requestId"],
                        "feeFen": draft["feeFen"],
                        "confirmed": True,
                    },
                )
                outcome = receipt(data, draft)
        except HTTPException as exc:
            if submit and exc.status_code in {400, 403, 409, 422}:
                rejected = exc.detail
            elif exc.status_code == 401:
                # The new credential must first look up this UUID. Do not leave an
                # operation stuck behind the in-flight grace period after login expiry.
                if submit:
                    await asyncio.to_thread(finish, owner, oid, submit=True)
                raise
            # A lost response does not imply failure. Only a subsequent successful
            # read with no receipt enables a user-initiated retry with this same UUID.
        return await asyncio.to_thread(
            finish, owner, oid, outcome, rejected, checked=checked, submit=submit
        )

    @app.post(
        prefix + "/booking-drafts/{draft_id}/confirm",
        responses=contracts.responses(contracts.SessionView, pending=True, booking=True),
    )
    async def confirm(draft_id: UUID, body: Confirm, owner: str = Depends(request_owner)):
        view, detail = await resolve(owner, str(draft_id), body)
        if detail["status"] == "REJECTED":
            raise HTTPException(409, detail["message"])
        if detail["status"] in PENDING:
            return JSONResponse(public_view(view), status_code=202)
        return public_view(view)

    @app.post(
        prefix + "/booking-drafts/{draft_id}/dismiss",
        responses=contracts.responses(contracts.SessionView, booking=True),
    )
    def dismiss(draft_id: UUID, body: Confirm, owner: str = Depends(request_owner)):
        return begin(owner, str(draft_id), body, dismiss=True)

    @app.get(
        prefix + "/booking-operations/{op_id}",
        responses=contracts.responses(contracts.Operation, booking=True),
    )
    async def operation(op_id: UUID, owner: str = Depends(request_owner)):
        _, detail = await resolve(owner, str(op_id))
        return detail

    @app.get(
        prefix + "/sessions/{sid}/bookings/{request_id}",
        responses=contracts.responses(contracts.Receipt, booking=True),
    )
    async def current(sid: str, request_id: UUID, owner: str = Depends(request_owner)):
        view = await asyncio.to_thread(read, owner, sid)
        for msg in view["messages"]:
            original = msg.get("receipt") or {}
            if original.get("requestId") == str(request_id):
                result = await lookup(original)
                if result:
                    return result
                raise HTTPException(503, UNAVAILABLE)
        raise HTTPException(404, "没有找到本会话的预约。")
