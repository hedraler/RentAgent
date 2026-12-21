"""Immutable turn snapshots and references. Never put a confirmation credential in a message."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from fastapi import HTTPException

from .parse import redacted


def now_iso():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def normalize(view):
    # Stable across reads of legacy plain text sessions, including before the first new save.
    for i, message in enumerate(view["messages"]):
        message.setdefault("id", f"legacy-{i}")
    return view


def card(view, message_id, uid):
    if message_id:
        for msg in view["messages"]:
            if msg.get("id") == message_id and msg["role"] == "assistant":
                for item in [
                    *msg.get("units", []),
                    *msg.get("comparison", []),
                    msg.get("visit") or {},
                ]:
                    if item.get("unitId") == uid:
                        return item
    else:
        for item in view["units"][:3]:
            if item["unitId"] == uid:
                return item
    raise HTTPException(409, "未找到这条回复中的出租单元，请重新选择。")


def reason(unit, filters):
    if unit.get("minutes") is not None and filters.get("station"):
        return f"到{filters['station']}约 {unit['minutes']} 分钟"
    if unit["petPolicy"] == "CAT_ALLOWED" and (filters.get("cat") or filters.get("preferCat")):
        return "公开资料明确允许养猫"
    if unit.get("bath") and (filters.get("bathroom") or unit["rentalMode"] == "ROOM"):
        return "房间配有独用卫生间"
    if unit.get("photoFileId") and unit.get("publicDescription") and unit["rentalMode"] != "ROOM":
        # Use an entire short sentence from the published unit, never cut off a qualification.
        detail = re.split(r"[。！？\n]", unit["publicDescription"], maxsplit=1)[0].strip()
        if 5 <= len(detail) <= 24 and not re.search(
            r"演示|测试|样例|联系|微信|电话|[0-9]{6}", detail
        ):
            return detail
    if filters.get("budget") is not None:
        saving = filters["budget"] * 100 - unit["monthlyRentFen"]
        if saving == 0:
            return "月租刚好符合预算上限"
        if saving > 0:
            facing = f"朝{unit['facing']}，" if unit.get("facing") else ""
            return f"{facing}每月比预算少 {yuan(saving)} 元"
    if unit.get("facing"):
        return f"朝{unit['facing']}，面积 {unit['area']:g} ㎡"
    return "整套出租" if unit["rentalMode"] == "WHOLE" else "按房间出租"


def yuan(fen):
    return f"{fen // 100}.{fen % 100:02d}".rstrip("0").rstrip(".")


def advice(pair):
    first, second = pair
    cheaper, dearer = sorted(pair, key=lambda u: u["monthlyRentFen"])
    delta = dearer["monthlyRentFen"] - cheaper["monthlyRentFen"]
    space = abs(first["area"] - second["area"])
    bigger = max(pair, key=lambda u: u["area"])
    cost = f"选{cheaper['name']}每月能省 {yuan(delta)} 元。" if delta else "两套月租相同。"
    if space >= 0.005:
        return cost + f"{bigger['name']}多出 {round(space, 2):g} ㎡，更适合在意空间的租客。"
    if first.get("bath") != second.get("bath") and any(u.get("bath") for u in pair):
        return (
            cost + f"在意卫浴私密性，可以优先看{next(u['name'] for u in pair if u.get('bath'))}。"
        )
    return cost + "面积相近，建议看房时再比较采光和隔音。"


def append_turn(view, msg_id, run_id, text, result):
    stamp = now_iso()
    action = result["action"]
    reply = {
        "id": run_id,
        "role": "assistant",
        "text": result["answer"],
        "citations": result.get("citations", []),
        "createdAt": stamp,
    }
    if action.startswith("search"):
        shown = view["units"][:3]
        view["focus"] = shown
        if shown:
            measure = "间" if all(u["rentalMode"] == "ROOM" for u in shown) else "套"
            after = (
                f"还想细看哪{measure}？可以直接问「第二{measure}呢」，或选两{measure}加入对比。"
                if len(shown) > 1
                else "想看看其他选择吗？可以调整预算，或试试附近的区域。"
            )
            if view["profile"] == "enjoyrent" and (
                len(view["units"]) > 3 or result.get("remaining")
            ):
                after = f"可以选两{measure}加入对比，或说「换一批」继续看符合这些条件的房源。"
            reply.update(
                units=[{**u, "reason": reason(u, view["filters"])} for u in shown],
                unitIds=[u["unitId"] for u in shown],
                actions=["detail", "compare", "visit"],
                listVersion=view["listVersion"],
                after=after,
            )
    pair = result.get("comparison", [])
    if action.endswith("compare") and len(pair) == 2 and not result.get("clarify"):
        reply.update(
            comparison=pair,
            comparisonIds=[u["unitId"] for u in pair],
            actions=["detail", "compare", "visit"],
            after=advice(pair),
        )
        if action == "compare":
            view["focus"] = pair
    if action.startswith("slots/"):
        uid = action[6:]
        unit = next(u for u in result["displayed"] if u["unitId"] == uid)
        reply.update(visit=unit, actions=["preview"])
    elif action == "search_slots" and view["units"]:
        reply.update(visit=view["units"][0])
    if action == "status" and view.get("booking") and result.get("showReceipt"):
        reply["receipt"] = view["booking"]
    view["messages"].extend(
        [
            {"role": "user", "id": msg_id, "text": redacted(text), "createdAt": stamp},
            reply,
        ]
    )


def append_booking(view, previous):
    """Record only public draft/receipt fields. A later refresh must not replace an old turn."""
    draft = view.get("draft")
    if draft and draft["draftId"] != (previous.get("draft") or {}).get("draftId"):
        safe = {
            k: draft[k]
            for k in (
                "draftId",
                "operationId",
                "name",
                "slot",
                "unitId",
                "monthlyRentFen",
                "feeFen",
                "feeNote",
                "expiresAt",
                "requestId",
            )
        }
        view["messages"].append(
            {
                "id": "preview-" + safe["draftId"],
                "role": "assistant",
                "createdAt": now_iso(),
                "text": "请核对看房申请。确认前不会提交。",
                "preview": safe,
                "actions": ["confirm", "dismiss"],
            }
        )
    booking = view.get("booking")
    if (
        booking
        and "simulated" in booking
        and not any(m.get("receipt", {}).get("id") == booking["id"] for m in view["messages"])
    ):
        view["messages"].append(
            {
                "id": "booking-" + str(booking["id"]),
                "role": "assistant",
                "createdAt": now_iso(),
                "text": "已收到平台回执。" if not booking["simulated"] else "已收到模拟申请回执。",
                "receipt": booking,
                "actions": ["order"],
            }
        )


def index_content(view):
    texts = [m["text"] for m in view["messages"]]
    first = next((m["text"] for m in view["messages"] if m["role"] == "user"), "")
    title = re.sub(r"\s+", " ", first).strip()[:36]
    for msg in view["messages"]:
        texts.extend(u["name"] for u in [*msg.get("units", []), *msg.get("comparison", [])])
        if msg.get("after"):
            texts.append(msg["after"])
    return title, "\n".join(texts).casefold()
