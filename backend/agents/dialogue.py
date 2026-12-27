"""Bounded private session context. Quotes are tenant-provided preferences, never property evidence."""

from __future__ import annotations

from .policy import scrub

TOPICS = ("lifestyle", "priority")
WRITES = {"life": ("lifestyle",), "priority": ("priority",), "both": TOPICS}
FILTERS = (
    "city",
    "district",
    "mode",
    "budget",
    "budgetExclusive",
    "minimum",
    "minimumExclusive",
    "rooms",
    "halls",
    "minArea",
    "maxArea",
    "order",
    "facing",
    "balcony",
    "cat",
    "bathroom",
    "quietRequired",
    "quiet",
    "preferCat",
    "preferBath",
)


def tenant_span(text, limit=500):
    # One privacy policy for the current message, recent turns and quoted spans.
    # Truncate only after scrubbing the complete value.
    return scrub(text)[:limit]


def recent(snapshot):
    """Only recent tenant spans and verified, non-transactional assistant text. Skip M73 listing titles."""
    history = []
    for msg in snapshot.get("messages", [])[-12:]:
        if msg.get("role") == "user":
            history.append(["租客", tenant_span(msg.get("text", ""), 150)])
        elif msg.get("role") == "assistant" and msg.get("commute"):
            # A completed query establishes its subject, never an itinerary,
            # a successful estimate or permission to query again.
            subject = (
                "单套行程"
                if msg.get("routeCard")
                else "行程比较"
                if msg.get("comparison")
                else "通勤筛选"
            )
            history.append(["已处理", subject])
        elif msg.get("responseMode") == "model" and not any(
            msg.get(k) for k in ("receipt", "visit", "preview", "commute", "routeCard")
        ):
            history.append(["上次回复", tenant_span(msg["text"], 110)])
        elif msg.get("role") == "assistant" and msg.get("responseMode") is None:
            # M73 text mixes untrusted listing titles and receipt fields. Keep the
            # turn boundary without inventing or disclosing the original prose.
            history.append(["历史助手", "已回应上一条请求"])
    return history[-9:]


def trip_position(inputs, trip):
    """The last home inspected and the last journey may refer to different cards."""
    focus = trip.get("focus") or {}
    keys = ("unitId", "revision", "publicPlaceId")
    if inputs.get("explicit_selection") or not all(focus.get(k) is not None for k in keys):
        return None
    matches = [
        i for i, u in enumerate(inputs["displayed"], 1) if all(u.get(k) == focus[k] for k in keys)
    ]
    return matches[0] if len(matches) == 1 else None


def pair_identity(rows):
    """Server-only binding. Never ship the keys, old amounts or previous prose."""
    if not isinstance(rows, list) or len(rows) != 2 or not all(isinstance(r, dict) for r in rows):
        return None
    keys = ("propertyId", "unitId", "revision", "monthlyRentFen", "area")
    if rows[0].get("unitId") == rows[1].get("unitId") or any(
        type(row.get(k)) not in {int, float, str} or row[k] == "" for row in rows for k in keys
    ):
        return None
    return tuple(tuple(row[k] for k in keys) for row in rows)


def prior_pair(snapshot):
    if snapshot.get("lastAction") not in {"compare", "search_compare"}:
        return None
    message = (snapshot.get("messages") or [{}])[-1]
    if message.get("role") != "assistant" or any(
        message.get(k) for k in ("receipt", "commute", "visit", "routeCard", "preview")
    ):
        return None
    status = {"model": "已回复", "degraded": "未完成答复"}.get(message.get("responseMode"))
    key = pair_identity(message.get("comparison"))
    return (key, status) if key and status else None


def sourced(text, quote):
    span = tenant_span(quote, 48).strip()
    return span if span and span in text and "【" not in span else ""


def personal(inputs, session, plan=None):
    notes = {
        k: tenant_span(v, 48)
        for k, v in session.get("notes", {}).items()
        if k in TOPICS and isinstance(v, str)
    }
    if plan:
        text = tenant_span(inputs["text"])
        update = getattr(plan, "sessionUpdate", None)
        writable = {
            **WRITES,
            # Older function responses use the presence of the literal
            # quote as the model's explicit update for this field.
            None: TOPICS,
        }.get(update, ())
        for key in {
            "dropLife": ("lifestyle",),
            "dropPriority": ("priority",),
            "dropBoth": TOPICS,
        }.get(update, ()):
            notes.pop(key, None)
        for k in writable:
            if quote := sourced(text, getattr(plan, k, "")):
                notes[k] = quote
    return notes


def conditions(filters):
    return {
        k: v
        for k in FILTERS
        if (v := filters.get(k)) is not None and v is not False and v != "match"
    }


def preferences(inputs):
    confirmed = {}
    for key in ("cat", "quiet", "bathroom", "district", "mode", "budget"):
        pref = inputs.get("preferences", {}).get(key, {})
        val = pref.get("value")
        if type(val) in {int, bool} or (
            isinstance(val, str)
            and (
                val in ("WHOLE", "ROOM")
                or (
                    3 <= len(val) <= 17
                    and val[-1] in ("区", "县")
                    and all("一" <= c <= "龥" for c in val[:-1])
                )
            )
        ):
            confirmed[key] = dict(value=val, preferred=pref.get("preferred", False) is True)
    return confirmed


def projection(inputs, session, role):
    data = {}
    if history := session.get("dialogue"):
        data["近期对话（仅用于承接，旧条件以当前状态为准）"] = (
            history
            if role == "advisor"
            else history[-4:]
            if role in {"supervisor", "search"}
            else history[-3:]
        )
    if role in {"supervisor", "advisor", "search"}:
        if prefs := preferences(inputs):
            data["已确认的长期偏好（本轮明确要求优先）"] = prefs
        if notes := personal(inputs, session):
            data["租客原话（非硬条件）"] = notes
    if session.get("pairActive"):
        data["刚在比较两套"] = True
    if (
        role in {"advisor", "supervisor"}
        and inputs.get("displayed")
        and not inputs.get("explicit_selection")
        and session.get("listVersion")
    ):
        # A two-card comparison can replace the focus without changing the
        # page version. Neither page number nor the last ordinal alone is proof.
        displayed = inputs["displayed"]
        original = inputs.get("units", [])[:3]
        data["首批序号仍对应当前列表"] = (
            session["listVersion"] == 1
            and len(displayed) == len(original)
            and all(
                all(
                    a.get(k) is not None and a[k] == b.get(k)
                    for k in ("unitId", "propertyId", "revision", "monthlyRentFen")
                )
                for a, b in zip(displayed, original, strict=True)
            )
        )
    if inputs.get("explicit_selection"):
        data["引用范围"] = "仅用户点选的卡片，按本次点选列表内部序号从1开始"
    elif session.get("outsideFocus"):
        data["引用范围"] = "上次单选不在当前列表中，不能沿用列表序号，需重新点选卡片。"
    elif role == "supervisor" and session.get("afterGuidance"):
        # The prior exchange concerned feedback or a clarification. A past
        # ordinal still belongs to its card, but cannot establish this turn's
        # intent. The specialist receives the hint after delegation.
        data["上一轮对话状态"] = (
            "刚刚在沟通需求，未重新读房源。结合最后一问一答判断租客是否在更正要求。"
        )
    elif pos := session.get("lastPosition"):
        data["最近核对的单套序号"] = pos
    return data


def single_card(result):
    card = result.get("explained") or result.get("visit") or result.get("routeCard")
    if not card and result["action"].startswith("slots/"):
        card = result["displayed"][0]
    return card


def location(inputs, result, session):
    """Conversation position is only a hint to Qwen. It never selects a card."""
    if result.get("comparison") or result["action"].startswith("search"):
        return None
    u = single_card(result)
    if not u:
        return session.get("lastPosition")
    cards = inputs.get("priorFocus", inputs["displayed"])
    return next(
        (
            i
            for i, v in enumerate(cards, 1)
            if all(
                u.get(k) == v.get(k) for k in ("unitId", "revision", "propertyId", "monthlyRentFen")
            )
        ),
        None,
    )
