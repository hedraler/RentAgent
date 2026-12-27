"""One bounded public-transit graph, invoked before and after candidate verification.

Only tenant constraints and business references enter durable state. Supplier evidence is a
one-shot, post-commit event. Follow-ups always perform a fresh public-place and route lookup.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, ValidationError, model_validator

from ..enjoy import BASE, live
from ..telemetry import current_run, issue
from . import leg_limits
from .commute_conditions import missing, public_conditions
from .contracts import child_graph, clarify
from .model import Strict
from .policy import Unavailable


class Choice(Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9]{5,32}$")
    name: str = Field(min_length=2, max_length=26)
    district: str = Field(pattern=r"^[一-龥]{1,6}区$")


class Places(Strict):
    status: Literal["UNIQUE", "AMBIGUOUS", "UNKNOWN", "UNAVAILABLE"]
    choices: list[Choice] = Field(max_length=6)


class Leg(Strict):
    mode: Literal["walk", "metro", "bus"]
    seconds: int | None = Field(default=None, ge=0, le=86400)
    meters: int | None = Field(default=None, ge=0, le=999999)
    line: str | None = Field(default=None, max_length=90)
    direction: str | None = Field(default=None, max_length=90)
    board: str | None = Field(default=None, max_length=90)
    alight: str | None = Field(default=None, max_length=90)
    stops: int | None = Field(default=None, ge=1, le=999)

    @model_validator(mode="after")
    def consistent(self):
        if self.mode != "walk" and not all((self.line, self.board, self.alight)):
            raise ValueError
        if self.mode == "walk":
            if self.seconds is None and self.meters is None:
                raise ValueError
            if any(
                v is not None
                for v in (self.line, self.board, self.alight, self.direction, self.stops)
            ):
                raise ValueError
        for value in (self.line, self.direction, self.board, self.alight):
            if value is not None and (
                not value.strip()
                or re.search(
                    r"(?i)[\x00-\x1f<>]|https?:|www\.|(?:\d{1,3}\.\d+\s*[,，/ ]\s*\d{1,3}\.\d+)|\d{7,}",
                    value,
                )
            ):
                raise ValueError
        return self


class Route(Strict):
    seconds: int = Field(ge=1, le=86400)
    meters: int | None = Field(default=None, ge=0, le=999999)
    transfers: int = Field(ge=0, le=23)
    legs: list[Leg] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def transfers_match(self):
        if sum(leg.mode != "walk" for leg in self.legs) != self.transfers + 1:
            raise ValueError
        return self


class Estimate(Strict):
    unitId: int = Field(gt=0)
    revision: int = Field(ge=0)
    status: Literal[
        "OK",
        "NO_ENTRANCE",
        "STALE",
        "NO_VERIFIED_ROUTE",
        "DESTINATION_CHANGED",
        "UNAVAILABLE",
        "BUSY",
        "DEFERRED",
    ]
    route: Route | None = None

    @model_validator(mode="after")
    def evidence_present(self):
        if (self.status == "OK") != (self.route is not None):
            raise ValueError
        return self


def worker(s, task, done):
    req = s["route"]
    data = {"request": req}
    if task.id == "place":
        return data, {
            "任务": "核对公开地点唯一性",
            "已提供地点": True,
            "已给出区县": bool(req["district"]),
        }
    if "homes" in done:
        homes = done["homes"]
        cards = homes["units"][: homes.get("requested", 3)]
        data.update(homes=homes)
    elif req.get("pairRefs"):
        cards = s["route_pair"]
    else:
        cards = s["route_cards"]
    data.update(cards=cards, place=done["place"])
    return data, {"任务": "根据地点决策与已核验房源查询公共交通", "起点数": len(cards)}


def ask_place(req, places):
    if places.status == "AMBIGUOUS":
        # The UI sends only district and public name. Identical buttons cannot
        # disambiguate a same-district collision. Never retain a provider POI ID.
        counts = {}
        for c in places.choices:
            counts[(c.name, c.district)] = counts.get((c.name, c.district), 0) + 1
        options = [
            dict(name=name, district=district) for (name, district), n in counts.items() if n == 1
        ]
        if not options:
            return missing(
                {k: v for k, v in req.items() if k not in ("district", "name")},
                "同一区内有多个同名地点，请补充更完整的公共地点名称，或指定附近的地铁站。",
            )
        result = missing(req, "目的地有多个同名地点。请按区县和完整名称确认后继续。")
        result["transient"] = dict(kind="choices", choices=options)
        return result
    if places.status == "UNKNOWN":
        return missing(
            {k: v for k, v in req.items() if k not in ("district", "name")},
            "没有核实到唯一公共地点，请提供更完整的地点名称和所在区。",
        )
    return missing(req, "暂时无法核实目的地，尚未判断房源是否符合通勤要求。请稍后重试。")


async def resolve(w):
    req = w.data["request"]
    try:
        payload = await live.get().request(
            BASE + "/destinations/resolve", {k: req[k] for k in ("name", "district")}
        )
        places = Places.model_validate(payload)
        if (
            places.status == "UNIQUE"
            and len(places.choices) != 1
            or places.status == "AMBIGUOUS"
            and len(places.choices) < 2
            or places.status in ("UNKNOWN", "UNAVAILABLE")
            and places.choices
            or len({c.id for c in places.choices}) != len(places.choices)
            or any(
                c.name != req["name"] or req["district"] and c.district != req["district"]
                for c in places.choices
            )
        ):
            raise ValueError
        return places
    except HTTPException as e:
        if e.status_code in (401, 403, 409):
            raise
    except (ValueError, TypeError):
        pass
    issue("destination_unavailable")
    return Places(status="UNAVAILABLE", choices=[])


async def invoke(s):
    w = s["worker"]
    if w.task.id == "place":
        hits = await w.read("resolve_destination", lambda: resolve(w))
        return {
            "result": {"places": hits},
            "facts": {"status": hits.status.lower(), "候选数": len(hits.choices)},
        }
    cards = w.data["cards"]
    if "homes" not in w.data:
        await live.get().recheck(cards, check_origins=True)
    if not cards:
        return {"result": {**w.data["homes"], "commuteState": public_conditions(w.data["request"])}}
    if w.data["place"].get("decision") != "estimate_commute":
        return {"result": clarify("请再说明要到达的地点。")}
    origins = origin_refs(cards)
    if origins:
        try:
            result = await w.read("estimate_commute", lambda: estimate(w, origins))
        except Unavailable:
            issue("route_unavailable")
            result = ({}, None)
    else:
        result = ({}, None)
    if "homes" not in w.data:
        await live.get().recheck(cards, check_origins=True)
    else:
        result = await supplement(w, *result)
    return {"result": finish(w, *result)}


def origin_refs(cards):
    return [
        dict(unitId=int(u["unitId"]), revision=u["revision"], publicPlaceId=u["publicPlaceId"])
        for u in cards
        if u.get("publicPlaceId")
    ]


async def supplement(w, received, stamp):
    """Backfill a verified shortfall only. Do not amplify a failed map dependency."""
    req = w.data["request"]
    homes = w.data["homes"]
    cards = w.data["cards"]
    budget = w.budget
    if (
        not stamp
        or not leg_limits.restricted(req)
        or req["compare"]
        or budget.tools >= 6
        or any(b for _, _, b in budget.attempted)
        or len(homes["units"]) <= len(cards)
    ):
        return received, stamp
    status = [classify(received.get(u["unitId"]), req)[0] for u in cards]
    # DEFERRED means that the local scheduler never started this origin.
    # Never retry a provider failure, a saturated gate, or an uncertain trip.
    if "DEFERRED" in status and ("OVER_LIMIT" not in status or "OK" in status):
        return received, stamp
    if any(k not in {"OK", "OVER_LIMIT", "DEFERRED"} for k in status):
        return received, stamp
    short = homes.get("requested", 3) - status.count("OK")
    if short <= 0:
        return received, stamp
    used = {u["unitId"] for u in cards}
    extra = [u for u in homes["units"] if u["unitId"] not in used and u.get("publicPlaceId")][
        : min(short, 2)
    ]
    if not extra:
        return received, stamp
    try:
        if budget.remaining() < (6 if "DEFERRED" in status else 4):
            return received, stamp
        budget.notify("按相同出发条件补查其他房源")
        current_run.get().replans += 1
        more, _ = await w.read("estimate_commute", lambda: estimate(w, origin_refs(extra)), batch=1)
    except Unavailable:
        issue("route_supplement_unavailable")
        more = {}
    # Both responses refer to the same destination, policy and departure.
    # Retain the older timestamp as the conservative freshness bound.
    w.data["cards"] = [*cards, *extra]
    return {**received, **more}, stamp


async def review(s):
    w = s["worker"]
    places = s["result"]["places"]
    action = await w.decide(
        "根据平台回执选择下一步。只有唯一的公共地点能估算通勤。同名须消歧，无法核验时说明未知。禁止捏造地点或路线。",
        ["estimate_commute", "choose_place", "report_unknown", "ask"],
        after=(s["call"], s["facts"]),
    )
    choice = action.name
    if places.status != "UNIQUE" or choice != "estimate_commute":
        if places.status == "UNAVAILABLE":
            issue("destination_unavailable")
        elif places.status == "UNKNOWN":
            issue("destination_unknown")
        elif places.status == "UNIQUE":
            issue("destination_review_declined")
            return dict(
                result=missing(
                    w.data["request"], "已核实目的地，本轮没有继续规划路线。请重试通勤查询。"
                )
            )
        if (
            places.status == "AMBIGUOUS"
            and choice != "choose_place"
            or places.status in {"UNKNOWN", "UNAVAILABLE"}
            and choice != "report_unknown"
        ):
            issue("destination_review_conflict")
        return dict(result=ask_place(w.data["request"], places))
    return dict(result={"decision": choice, "selected": places.choices[0].id, "call": action})


async def estimate(w, origins):
    req = w.data["request"]
    body = dict(
        destination={k: req[k] for k in ("name", "district")},
        selected=w.data["place"]["selected"],
        origins=origins,
        **{k: req[k] for k in ("day", "departure", "metro", "strategy")},
    )
    # Requeries use the original cap when choosing an itinerary. A pair or
    # detail request checks every selected reference even when one misses.
    if req.get("limit"):
        body["limitSeconds"] = req["limit"]
    body.update({k: req[k] for k in leg_limits.KEYS if req.get(k) is not None})
    if "homes" not in w.data:
        body["checkAll"] = True
    try:
        data = await live.get().request(BASE + "/commutes/estimate", body)
        stamp = datetime.fromisoformat(data["checkedAt"])
        if stamp.tzinfo is None or abs((datetime.now(UTC) - stamp).total_seconds()) > 120:
            raise ValueError
        rows = data["items"]
        if not isinstance(rows, list) or len(rows) != len(origins):
            raise ValueError
        received = {}
        allowed = {o["unitId"]: o["revision"] for o in origins}
        for row in rows:
            try:
                est = Estimate.model_validate(row)
            except ValidationError:
                issue("route_invalid")
                continue
            uid = str(est.unitId)
            if uid in received or est.revision != allowed.get(est.unitId):
                raise ValueError
            if est.status == "STALE":
                raise HTTPException(409, "房源或小区入口已发生变化，请重新核验房源。")
            received[uid] = est
        return received, stamp.isoformat()
    except HTTPException as e:
        if e.status_code in (401, 403, 409):
            raise
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    issue("route_unavailable")
    return {}, None


def classify(est, req):
    if not est:
        return "UNAVAILABLE", None
    if est.status != "OK":
        return est.status, None
    route = est.route
    if not route:
        return "UNAVAILABLE", None
    if not leg_limits.verified(route, req):
        return "NO_VERIFIED_ROUTE", None
    return ("OVER_LIMIT" if req.get("limit") and route.seconds > req["limit"] else "OK"), route


def finish(w, received, stamp):
    req = w.data["request"]
    cards = w.data["cards"]
    state = public_conditions(req)
    detail = req["detail"]
    pair = bool(req.get("pairRefs"))
    if detail:
        state["focus"] = req["focus"]
    strict = leg_limits.restricted(req)
    kept = []
    items = []
    unknown = verified = 0
    reasons = set()
    for u in cards:
        uid = u["unitId"]
        status, route = (
            classify(received.get(uid), req) if u.get("publicPlaceId") else ("NO_ENTRANCE", None)
        )
        if route:
            verified += 1
        else:
            unknown += 1
            reasons.add(status)
        if not detail and not pair and strict and status != "OK":
            continue
        kept.append(u)
        row = dict(
            unitId=uid,
            revision=u["revision"],
            status="BUSY" if status == "DEFERRED" else status,
            name=u["name"],
        )
        if route:
            row.update(seconds=route.seconds)
            if detail:
                row.update(route.model_dump())
        items.append(row)
    if (
        req.get("order") == "route"
        and not detail
        and not pair
        and w.data["homes"]["filters"].get("order") != "rent"
    ):
        items.sort(key=lambda r: r.get("seconds", 10**9))
        kept.sort(key=lambda u: next(i for i, r in enumerate(items) if r["unitId"] == u["unitId"]))
    info = dict(
        kind="directions" if detail else "comparison" if pair else "summary",
        items=items,
        checkedAt=stamp,
        conditions=public_conditions(req),
        examined=len(cards),
        verified=verified,
        source="高德地图 · 公共交通",
        latest=detail or pair,
    )
    note = f"{req['day']} {req['departure']} 出发，到{req['name']}。"
    if req.get("weekday"):
        note += "按下一个周一至周五的日期估算，未核对节假日。"
    if unknown:
        issue("route_unknown")
        for reason in sorted(reasons):
            issue(
                {
                    "NO_ENTRANCE": "route_origin_unknown",
                    "BUSY": "route_busy",
                    "DEFERRED": "route_deferred",
                    "DESTINATION_CHANGED": "route_destination_changed",
                    "NO_VERIFIED_ROUTE": "route_no_match",
                }.get(reason, "route_provider_unavailable")
            )
    if w.budget.settings.streaming:
        if detail or pair:
            base = dict(action="directions" if detail else "compare")
            if detail:
                base["routeCard"] = cards[0]
        else:
            base = dict(w.data["homes"], units=kept, examinedIds=[u["unitId"] for u in cards])
        return dict(
            base,
            answer="",
            transient=info,
            commuteState=state,
            routeGaps=sorted(reasons),
            partial=bool(unknown or base.get("partial")),
        )
    if pair:
        note += "已按同一出发条件重新核实两套房源。"
        if unknown:
            note += "有路线暂未核实，不能判断哪套更快。"
        elif any(row["status"] == "OVER_LIMIT" for row in items):
            note += "有路线超出通勤上限，已在对比中标明。"
        return dict(
            action="compare", answer=note, commuteState=state, transient=info, partial=bool(unknown)
        )
    if detail:
        note += "已按原房源版本重新核实。"
        if verified:
            note += "以下是最新估算，实际班次和路况可能变化。"
            if items[0]["status"] == "OVER_LIMIT":
                note += "按本次查询已超出原通勤时长要求。"
        else:
            note += "本次未能核实小区公共入口或可用路线，暂不能给出时长和站点。"
        return dict(
            action="directions",
            routeCard=cards[0],
            answer=note,
            commuteState=state,
            transient=info,
            partial=bool(unknown),
        )
    base = dict(w.data["homes"])
    if base.get("sampleByRent"):
        note += "本批优先检查月租较低的候选。"
    note += f"本批检查 {len(cards)} 套，核实路线 {verified} 套。"
    if unknown:
        if reasons == {"NO_ENTRANCE"}:
            note += f"有 {unknown} 套缺少可核实的公共入口。"
        elif reasons == {"DEFERRED"}:
            note += f"有 {unknown} 套因排队未开始路线查询，未计入达标结果。"
        elif reasons & {"BUSY", "UNAVAILABLE", "DEFERRED"}:
            note += f"有 {unknown} 套暂未取得可用路线，请稍后重试。"
        else:
            note += f"有 {unknown} 套的公共入口或路线暂时无法核实。"
    if strict:
        note += (
            f"按要求可确认 {len(kept)} 套。"
            if kept
            else "本批暂未核实到达标路线，不能据此判断其他房源。"
        )
    if kept:
        note += "可继续问「第一套具体怎么走」。"
    # Retain references for paging but no raw journey, POI, coordinates, seconds or geometry.
    if base.get("note"):
        note = base["note"] + note
    base.update(
        answer=note,
        units=kept,
        transient=info,
        commuteState=state,
        partial=bool(unknown or base.get("partial")),
    )
    base["examinedIds"] = [u["unitId"] for u in cards]
    return base


agent = child_graph("route", invoke, review)
