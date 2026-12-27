"""Validate typed trip arguments, immutable business references and freshness."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..constraints import ClarificationRequired
from . import leg_limits
from .contracts import clarify
from .map_access import validate_destination
from .policy import scrub

ZONE = ZoneInfo("Asia/Shanghai")
PUBLIC_KEYS = (
    *leg_limits.KEYS,
    "name",
    "district",
    "day",
    "departure",
    "metro",
    "strategy",
    "limit",
    "weekday",
    "order",
)


def now():
    return datetime.now(ZONE)


def public_conditions(req):
    return {k: req[k] for k in PUBLIC_KEYS if k in req}


def missing(req, answer):
    return clarify(answer, pending="route", pendingRoute=req)


def select(v, positions, *, new=None):
    """Apply positions to exactly one list. Never guess another card if binding failed."""
    rows = v["displayed"] if new is None else new[:3]
    if (
        not positions
        or len(set(positions)) != len(positions)
        or any(type(i) is not int or not 1 <= i <= len(rows) for i in positions)
        or v["explicit_selection"]
        and (new is not None or len(rows) != len(positions))
    ):
        raise ClarificationRequired("无法对应指定房源，请重新点选需要查看的卡片。")
    chosen = [rows[i - 1] for i in positions]
    if len({u["unitId"] for u in chosen}) != len(chosen):
        raise ClarificationRequired("请重新选择不同的房源卡片。")
    return chosen


def reference(v, u):
    return dict(
        unitId=u["unitId"],
        revision=u["revision"],
        publicPlaceId=u.get("publicPlaceId"),
        messageId=v.get("sourceIds", {}).get(u["unitId"]),
    )


def focused(v, previous, position):
    if position or v["explicit_selection"]:
        return select(v, [position or 1])[0]
    ref = previous.get("focus") or {}
    for u in [*v["displayed"], *v["units"][:3], v.get("stored_focus")]:
        if u and all(ref.get(k) == u.get(k) for k in ("unitId", "revision", "publicPlaceId")):
            return u
    raise ClarificationRequired("请说明想查看哪套房源的路线，或点选对应房源。")


def prepare(v, session, trip, homes, pair, compare):
    from .supervisor import ANSWERS

    if not trip.consent:
        return clarify(ANSWERS["maps"]), []
    if trip.scope != ("results" if homes else "pair" if pair else "one"):
        return clarify(ANSWERS["scope"]), []
    pending = session.get("pendingRoute") or {}
    previous = v.get("selectedTrip", pending or session.get("commute")) or {}
    req = public_conditions(previous)
    req.update(detail=trip.scope == "one", compare=compare)
    if homes:
        req["housing"] = {k: homes[k] for k in ("filters", "interests", "requested")}
    cards = []
    if pair:
        req["pairRefs"] = [reference(v, u) for u in pair]
        if v.get("tripConflict"):
            return missing(
                req, "两张卡片的行程条件不同。请给出同一公共目的地、日期、出发时刻和方式。"
            ), []
    if req["detail"]:
        u = focused(v, previous, trip.position)
        ref = reference(v, u)
        prior = previous.get("focus") or {}
        if not ref["messageId"] and prior.get("unitId") == u["unitId"]:
            ref["messageId"] = prior.get("messageId")
        req["focus"] = ref
        cards = [u]
    patch = trip.model_dump(exclude_unset=True)
    for key in trip.clear:
        req.pop(key, None)
        if key == "name":
            req.pop("district", None)
    instant_now = now()
    current = scrub(v["text"])
    validate_destination(
        trip.name if trip.name != req.get("name") else "",
        trip.district if trip.district != req.get("district") else "",
        current,
    )
    if trip.name and trip.name != req.get("name"):
        req.pop("district", None)
    for key in PUBLIC_KEYS:
        if key in patch:
            req[key] = patch[key]
    if "day" in patch:
        req["weekday"] = trip.weekday or trip.day == "weekday"
        offsets = {
            "today": 0,
            "tomorrow": 1,
            "after": 2,
            "weekday": next(
                i for i in range(1, 4) if (instant_now + timedelta(days=i)).weekday() < 5
            ),
        }
        if trip.day in offsets:
            req["day"] = (instant_now.date() + timedelta(days=offsets[trip.day])).isoformat()
    if "sortByDuration" in patch:
        req.pop("order", None)
        if trip.sortByDuration:
            req["order"] = "route"
    req.setdefault("district", "")
    req.setdefault("strategy", "fast")
    if req.get("metroLine"):
        req["metro"] = True
    if trip.arrivalOnly:
        req.pop("departure", None)
        return missing(req, ANSWERS["arrival"]), []
    if not req.get("name"):
        return missing(req, ANSWERS["destination"]), []
    if not req.get("day") or not req.get("departure"):
        return missing(req, ANSWERS["time"]), []
    try:
        instant = datetime.strptime(req["day"] + " " + req["departure"], "%Y-%m-%d %H:%M").replace(
            tzinfo=ZONE
        )
        if instant.strftime("%Y-%m-%d %H:%M") != req["day"] + " " + req["departure"]:
            raise ValueError
    except ValueError:
        req.pop("departure", None)
        req.pop("day", None)
        return missing(req, ANSWERS["time"]), []
    current_time = instant_now
    if not current_time - timedelta(minutes=1) <= instant <= current_time + timedelta(days=15):
        req.pop("day", None)
        return missing(req, "出发时间已过或超过查询范围。请给出未来 15 天内的出发时间。"), []
    if "metro" not in req:
        return missing(req, ANSWERS["mode"]), []
    if req.get("limit") == 0:
        req.pop("limit", None)
        return missing(req, "请给出有效的通勤时长上限。"), []
    if homes and (req.get("order") == "route" or homes["filters"]["order"] == "route"):
        req["order"] = "route"
        if homes["filters"]["order"] != "rent":
            homes["filters"]["order"] = "route"
    return req, cards
