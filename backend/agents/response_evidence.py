"""Server ledger and a separate, closed public projection. No raw tool text crosses the boundary."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .. import rental_fields
from ..booking.platform import LABELS, TERMINAL_OPERATION_NOTES
from ..catalog import SHANGHAI
from ..messages import yuan
from ..proof_mode import references_active
from . import dialogue, evidence
from .advisor import facts
from .language import CONFIRM_GOAL, HELP_GOAL, unresolved_scope
from .policy import Denied
from .search import public_unit

POSITIONS = ("第一套", "第二套", "第三套")
GAPS = {
    "orientation": "房源朝向未能确认，原条件未改，仅核对接受的方向。",
    "area_bounds": "无法确认面积区间。原条件和列表未改，需要核对实际接受的面积下限或上限。",
    "amenities": "未重新检索，条件和列表未改。仅需核对租客本轮提到的要求是优先考虑还是必须满足，不列举其他设施，也不要暗示租客还需要指定新条件。",
    "amount": "缺金额基准或无法确定调整对象。只核对想调整的项目和原值。未改动任何筛选，不能声称已记下、不能计算或复述新金额。",
    "reference": "房源指代",
    "time": "出发日期或时刻",
    "destination": "公共目的地",
    "conditions": "具体需求",
    "mode": "交通方式",
    "arrival": "只能按出发时刻估算，不能保证到达时刻",
    "evidence": "硬要求缺少核验依据",
    "region": "明确区域",
    "privacy": "只可使用公共地点",
    "maps": "缺地图许可",
    "scope": "当前或新列表的指代",
    "unsupported": "暂不支持",
    "not_enough_cards": "展示的房源不足以完成所选任务。不对未展示房源的数量、属性、行程或处理进度下结论。",
    "additional_read_unavailable": "后续读取未完成",
}
GOALS = {
    "dialogue": "回应最新消息。原列表和条件未改，未重新搜索，不能推断有没有其他房子。新表态优先于历史反馈。不要评价市场、承诺后续行动或重复条件清单。",
    "help": HELP_GOAL,
    "confirm": CONFIRM_GOAL,
    "memory": "账号支持长期保存月租上限、区域、出租方式、安静、养猫、独立卫浴。只有本人在长期偏好面板里操作才生效。本轮聊天未改账号偏好。",
}
ACCOUNT_UI = {
    "偏好入口": "可从侧栏或筛选栏的「长期偏好」进入同一面板，逐项操作。保存用「保存」，删除点该项的垃圾桶再「确认清除」，新对话生效。聊天不能修改账号，不支持侧滑或自动保存。",
    "订单入口": "本人可在对话的草稿卡核对后点「确认申请」。这一步仅提交申请，不收款。已提交的申请可在侧栏「我的订单」的「看房预约」查看，不能在那里确认草稿。房东接受、未过期且页面开放支付入口时，本人才可操作付款。没有自行生成凭据的入口。聊天不能代确认、取消、支付、签约或生成凭据。",
}
LAB_UI = (
    "这里只能用合成房源进行检索、对比和公共交通估算。本页没有偏好编辑、看房申请、订单或付款入口。"
)
TAG_PROPERTIES = ("unitId", "revision", "propertyId", "monthlyRentFen")


def number(value):
    return format(Decimal(str(value)).normalize(), "f")


def verified_cards(result):
    rows = []
    if result["action"].startswith("search"):
        rows.extend(result.get("units", [])[:3])
    rows.extend(result.get("comparison", []))
    rows.extend(result.get(k) for k in ("explained", "visit", "routeCard"))
    if result["action"].startswith("slots/"):
        rows.append(result["displayed"][0])
    indexed = {}
    for row in filter(None, rows):
        uid = row["unitId"]
        if row.get("availability") != "AVAILABLE" or (
            uid in indexed
            and any(indexed[uid].get(k) != row.get(k) for k in (*TAG_PROPERTIES, "area"))
        ):
            raise Denied()
        indexed[uid] = row
    return list(indexed.values())


def bind_labels(inputs, result, cards):
    if result["action"].startswith("search"):
        source = result["units"][:3]
    elif inputs.get("referenceScope"):
        source = inputs["referenceScope"]
    elif inputs.get("explicit_selection"):
        source = inputs["displayed"]
    else:
        source = inputs.get("displayed") or inputs.get("units", [])[:3]
    labels = {}
    for unit in cards:
        pos = next(
            (
                i
                for i, v in enumerate(source)
                if all(v.get(k) == unit.get(k) for k in TAG_PROPERTIES)
            ),
            None,
        )
        if pos is None or pos > 2:
            if unit != result.get("routeCard"):
                raise Denied()
            name = "所选房源"
        elif (
            inputs.get("explicit_selection")
            and len(source) == 1
            and not result["action"].startswith("search")
        ):
            name = "所选房源"
        else:
            name = POSITIONS[pos]
        labels[unit["unitId"]] = name
    return labels


def card_facts(unit, requested=(), narrow=False, attributes=None):
    u = public_unit(unit)
    record = {
        "月租元": yuan(u["monthlyRentFen"]),
        "面积㎡": number(u["area"]),
        "租法": "整租" if u["rentalMode"] == "WHOLE" else "单间",
    }
    if u.get("facing") in ("东", "南", "西", "北", "东北", "东南", "西北", "西南"):
        record["朝向"] = u["facing"]
    if references_active() or u.get("attributes") is not None:
        if layout := rental_fields.layout(u):
            record["户型"] = layout
    elif re.fullmatch(
        r"开间|[\d一二两三四五六七八九]+[室居](?:[\d一二两三四五六七八九]+厅)?(?:[\d一二两三四五六七八九]+卫)?",
        u.get("layout", ""),
    ):
        record["户型"] = u["layout"]
    pos, neg, missing = [], [], []
    for key, name in evidence.FEATURE.items():
        if (narrow and key not in requested) or (attributes is not None and key not in attributes):
            continue
        # Grade the original listing so a scrubbed field cannot hide a conflict.
        fact = evidence.fact(unit, key)
        if fact.state == "listed":
            pos.append(fact.cue)
        elif fact.state == "no":
            neg.append(name)
        elif key in requested or attributes is not None:
            missing.append(name)
    if pos:
        record["公开资料提及"] = pos
    if neg:
        record["明确不具备"] = neg
    missing.extend(
        {"sound": "隔音实测", "network": "网速实测"}[k]
        for k in requested
        if k in {"sound", "network"}
    )
    if missing:
        record["资料未注明"] = missing
    if narrow:
        # Only the advisor's own typed field projection. No parsing of the user's wording.
        field = {"rent": "月租元", "area": "面积㎡", "layout": "户型", "facing": "朝向"}
        keys = {field.get(k) for k in requested} | {"公开资料提及", "明确不具备", "资料未注明"}
        record = {k: v for k, v in record.items() if k in keys}
        if not record:
            record["资料未注明"] = ["所问项目缺少可核实资料"]
    if attributes is not None:
        if "layout" not in attributes:
            record.pop("户型", None)
        if "facing" not in attributes:
            record.pop("朝向", None)
    return record


def compare(pair, labels):
    d = facts(pair)

    def who(k):
        return "相同" if d[k] == "equal" else labels[pair[0 if d[k] == "h1" else 1]["unitId"]]

    return {
        "月租更低": who("cheaper"),
        "月租差元": yuan(abs(d["deltaFen"])),
        "面积更大": who("larger"),
        "面积差㎡": number(abs(d["deltaAreaM2"])),
    }


def trip_changes(previous, current):
    """Only comparable request fields. No old itinerary or destination leaves this scope."""
    before, after = previous.get("focus") or {}, current.get("focus") or {}
    if not all(
        before.get(k) is not None and before[k] == after.get(k)
        for k in ("unitId", "revision", "publicPlaceId")
    ):
        return []
    fields = {
        "查询策略": ("strategy",),
        "出发日期": ("day",),
        "出发时刻": ("departure",),
        "公共目的地": ("name", "district"),
        "交通方式限制": ("metro",),
        "通勤上限": ("limit",),
    }
    return [
        label
        for label, keys in fields.items()
        if any(previous.get(k) != current.get(k) for k in keys)
    ]


def travel(result, labels, previous=None):
    """Route text, seconds, transfer counts and station names are never model or history fields."""
    t = result.get("transient", {})
    if t.get("kind") == "choices":
        return {"待确认": "公共地点同名，请从界面选择"}
    if not t:
        return {}
    req = result.get("commuteState", {})
    states = {
        "OK": "本次估算在通勤时长上限内" if req.get("limit") else "本次取得估算",
        "OVER_LIMIT": "本次估算超过时长上限",
        "NO_ENTRANCE": "无法核实公共入口",
        "BUSY": "本次未取得估算",
        "NO_VERIFIED_ROUTE": "缺少符合条件的行程证据",
        "DESTINATION_CHANGED": "需重新核对目的地",
    }
    trip = {
        "核验套数": t["examined"],
        "有估算套数": t["verified"],
        "类型": t["kind"],
        "状态": {
            labels[i["unitId"]]: states.get(i["status"], "本次未取得估算")
            for i in t["items"]
            if i["unitId"] in labels
        },
        "缺口": [states.get(x, "本次未取得估算") for x in result.get("routeGaps", [])],
    }
    if t["kind"] == "directions" and t["verified"]:
        # Only the itinerary card carries the current estimate. A strategy
        # describes a request, not an observed improvement or optimality.
        trip.pop("核验套数")
        trip.pop("有估算套数")
        trip["可核实换乘变化"] = False
        if changes := trip_changes(previous or {}, req):
            trip["同套查询条件变更"] = changes
        trip["行程展示"] = (
            "行程卡已展示分段路线、时长和换乘明细。策略只是查询偏好，没有前后换乘次数对照。按钮「重新查询」沿用原条件。「改终点」后可「按新终点查询」。原出发时间过期需先用「改时间」，再「按新时间查询」。"
        )
    if len(pair := result.get("comparison", [])) == 2:
        # A same-departure ordinal is sufficient to explain the trade-off.
        # Never expose journey durations, POI, provider names, stops or geometry.
        values = {
            row["unitId"]: row["seconds"]
            for row in t["items"]
            if row["status"] in {"OK", "OVER_LIMIT"} and row.get("seconds")
        }
        a, b = (values.get(u["unitId"]) for u in pair)
        if a and b:
            trip["比较中估时较短"] = "相同" if a == b else labels[pair[0 if a < b else 1]["unitId"]]
    elif t["kind"] == "summary" and len(labels) > 1:
        # Rank only displayed and comparable estimates from this same request.
        # Never make invisible candidates, elapsed seconds or routes public.
        comparable = {
            labels[i["unitId"]]: i["seconds"]
            for i in t["items"]
            if i["unitId"] in labels
            and i.get("status") == "OK"
            and type(i.get("seconds")) is int
            and i["seconds"] > 0
        }
        if len(comparable) == len(labels):
            least = min(comparable.values())
            trip["本批最短估时"] = [label for label, value in comparable.items() if value == least]
    if req:
        trip["出发日"] = req.get("day")
        trip["出发时刻"] = req.get("departure")
        trip["策略"] = {
            "fast": "时间短",
            "walk": "少步行",
            "changes": "少换乘",
            "subway": "地铁优先",
        }.get(req.get("strategy"))
        if req.get("weekday"):
            trip["工作日假设"] = True
        if req.get("limit") and not req["limit"] % 60:
            trip["租客要求的分钟上限"] = req["limit"] // 60
    return trip


def appointment(result, session, labels):
    data = {}
    window = result.get("windowEvidence")
    if window:
        u = result.get("visit") or result["displayed"][0]
        data.update(
            对象=labels[u["unitId"]],
            仅读取可申请窗口="以下端点限制申请单里想去看房的开始时刻，均为北京时间。还未校验具体时段冲突，范围内的时刻不一定都可选。能否看还需房东确认。没有房东日程数据。",
        )
        start, end = (
            datetime.fromisoformat(window[k]).astimezone(SHANGHAI) for k in ("earliest", "latest")
        )
        from datetime import timedelta

        # The lower bound may include seconds. Never advertise an earlier minute.
        if start.second or start.microsecond:
            start += timedelta(minutes=1)
        data["可选看房开始时间下界"] = start.strftime("%Y-%m-%d %H:%M")
        data["可选看房开始时间上界"] = end.strftime("%Y-%m-%d %H:%M")
        if day := result.get("requestedDay"):
            data["指定日期"] = day
            data["指定日可申请"] = start.date().isoformat() <= day <= end.date().isoformat()
        if "feeFen" in window:
            data["预约款元"] = yuan(window["feeFen"])
    if result.get("readStatus"):
        from ..booking.platform import draft_evidence

        receipt = result.get("latest_booking")
        if session.get("terminalOperation") in TERMINAL_OPERATION_NOTES:
            if receipt:
                raise Denied()
            state = session["terminalOperation"]
            data["本会话本人回执"] = TERMINAL_OPERATION_NOTES[state]
            data["回执类型"] = state
        elif session.get("draft") and not session.get("awaitingReceipt"):
            if receipt:
                raise Denied()
            # The deadline may pass during planning. Only unsubmitted drafts
            # expire locally. Pending requests still require their own receipt.
            data["回执类型"], data["本会话本人回执"] = draft_evidence(session.get("draftExpiry"))
        elif receipt:
            data["本会话本人回执"] = LABELS[receipt["status"]]
            data["回执类型"] = receipt["status"]
        elif session.get("awaitingReceipt"):
            data["本会话本人回执"] = "原申请在核对中，使用原操作查进度，不能重复提交"
            data["回执类型"] = "VERIFYING"
        elif session.get("receipt"):
            data["本会话本人回执"] = (
                "有过历史操作，这次未能核对最新结果。请在我的订单查看，不可推断当前状态或重复提交。"
            )
            data["回执类型"] = "UNCONFIRMED"
        else:
            data["本会话本人回执"] = (
                "当前对话没有可核实的申请记录。不能断言已提交、等待回复、未提交或不存在其他订单。可在我的订单查看。"
            )
            data["回执类型"] = "NO_RECORD"
    if topic := result.get("ruleTopic"):
        data["规则主题"] = topic
        if (
            topic == "booking"
            and result.get("citations")
            and result["citations"][0]["id"] == "ER-BOOKING"
        ):
            data.update(
                申请时间规则="提交申请时，意向看房开始时刻距当前15分钟至60天。该区间只限制看房时刻。",
                收件规则="本人提交申请，平台实际收到才有申请记录。收件与房东确认接受是两步。",
                付款条件=["房东接受", "没有过期", "页面开放支付入口"],
                付款人="租客本人自行操作",
            )
            if result.get("ruleFee") is not None:
                data["预约款元"] = yuan(result["ruleFee"])
        if topic == "withdrawal":
            data["取消说明"] = "在我的订单查看，退款取决于付款状态和距离看房的时间"
        if topic == "other":
            data["规则缺失"] = True
    return data


@dataclass(frozen=True)
class Ledger:
    # Retained for this turn only. No IDs, versions, display names or listing copy are exported.
    rows: tuple
    labels: dict
    content: dict


def build(s, result):
    inputs, session = s["inputs"], s["session"]
    cards = verified_cards(result)
    labels = bind_labels(inputs, result, cards)
    filters = dialogue.conditions(result.get("filters", inputs["filters"]))
    old = dialogue.conditions(inputs["filters"])
    before = {k: old.get(k) for k in dialogue.FILTERS if old.get(k) != filters.get(k)}
    action = result["action"].split("/")[0]
    scope = {"动作": action, "部分成功": bool(result.get("partial"))}
    if delivery := getattr(s.get("plan"), "delivery", None):
        scope["表达选择"] = delivery
    if purpose := result.get("purpose"):
        scope["目的"] = GOALS[purpose]
    if os.environ.get("RENT_LAB_BUILD"):
        scope["实验页"] = LAB_UI
        if result.get("purpose") in {"confirm", "help", "memory"}:
            scope["目的"] = "仅按本页开放的功能回答。"
    elif result.get("purpose") in {"help", "memory", "confirm"}:
        if purpose != "confirm":
            scope["偏好入口"] = ACCOUNT_UI["偏好入口"]
        if purpose != "memory":
            scope["订单入口"] = ACCOUNT_UI["订单入口"]
    if result.get("exhausted"):
        scope["换批"] = "本范围没有更多已核验房源，仍保留原列表"
    if action.startswith("search"):
        scope.update(本批展示=min(3, len(result["units"])))
        # Only the two server-side snapshots can establish a signed budget
        # change. It is neither a rent nor a difference between listings.
        for field, metric in (("budget", "月租上限变动元"), ("minimum", "月租下限变动元")):
            if field in before and type(before[field]) is int and type(filters.get(field)) is int:
                scope[metric] = filters[field] - before[field]
        withdrawn = [
            k
            for k in ("facing", "minArea", "maxArea", "minimum", "budget", "district", "mode")
            if old.get(k) is not None and not filters.get(k)
        ]
        if withdrawn:
            scope["本轮已撤销的限制"] = withdrawn
        if result.get("remaining"):
            scope["本批之外仍有待核验候选"] = True
    scope["当前列表套数"] = scope.get("本批展示", len(inputs.get("displayed", ())))
    if result.get("clearTrip"):
        scope["本轮拒绝地图"] = True
    if result.get("clarify") or result.get("gap"):
        key = result.get("pending") or result.get("gap")
        if key in {"reference", "amount", "scope", "not_enough_cards"}:
            scope["未绑定"] = key
        if key == "amenities":
            scope["必要性未确认"] = True
        if key == "route":
            req = result.get("pendingRoute", {})
            scope["通勤已给"] = {
                k: req[k] for k in ("day", "departure", "metro", "strategy") if k in req
            }
            scope["已有公共目的地"] = bool(req.get("name"))
        # Only server-owned validation failures. No role's ordinary answer is passed to the writer.
        scope["待澄清"] = GAPS.get(key) or dialogue.tenant_span(result.get("answer", ""), 100)
    if "priority" in result:
        scope["比较侧重"] = result["priority"]
    if type(result.get("siteAdvice")) is bool:
        scope["需要现场核实方法"] = result["siteAdvice"]
    if result.get("comparisonGoal"):
        scope["比较目标"] = result["comparisonGoal"]
        if result["comparisonGoal"] != "facts" and result.get("weigh") in {"rent", "area"}:
            scope["顾问侧重"] = {"rent": "月租更低", "area": "面积更大"}[result["weigh"]]
        if getattr(s.get("plan"), "sessionUpdate", None) in {"life", "priority", "both"}:
            scope["有新自述"] = True
    if result.get("requestedFacts"):
        scope["关注项目"] = result["requestedFacts"]
    requested = result.get("requestedFacts", ())
    narrow = bool(
        action == "explain" and requested and not result.get("visit") and "other" not in requested
    )
    # The supervisor gets measurements plus attributes selected by the worker,
    # active search or confirmed preference. Do not distract with unrelated amenities.
    interests = result.get("interests", session.get("interests", {}))
    attributes = set(requested)
    attributes.update(
        k
        for k, name in evidence.FEATURE.items()
        if name in interests.get("rank", ()) or name in interests.get("must", ())
    )
    for field, key in (
        ("quiet", "quiet"),
        ("quietRequired", "quiet"),
        ("bathroom", "bath"),
        ("preferBath", "bath"),
        ("preferCat", "cat"),
        ("cat", "cat"),
        ("balcony", "balcony"),
        ("rooms", "layout"),
        ("halls", "layout"),
        ("facing", "facing"),
    ):
        if filters.get(field) or (field == "halls" and filters.get(field) == 0):
            attributes.add(key)
    checked = {
        labels[u["unitId"]]: card_facts(
            u, requested, narrow, None if action == "explain" else attributes
        )
        for u in cards
    }
    if getattr(getattr(s.get("budget"), "settings", None), "housing_only", False):
        # The narrower client scope only needs public measurements, filter
        # values already requested, and evidence for the requested facilities.
        allowed = {"月租元", "面积㎡", "公开资料提及", "明确不具备", "资料未注明"}
        if filters.get("mode"):
            allowed.add("租法")
        checked = {
            name: {k: v for k, v in row.items() if k in allowed} for name, row in checked.items()
        }
    if action in {"slots", "directions"} and not result.get("explained"):
        checked = {k: {} for k in checked}
    if pair := result.get("comparison"):
        # The visible preview can be larger than the two homes that were
        # actually compared. The full inventory remains in the internal ledger
        # and is rechecked on commit. Only the selected pair owns the delta.
        selected = [labels[u["unitId"]] for u in pair]
        scope["差值对象"] = selected
        prior = session.get("priorPair")
        if (
            action == "compare"
            and prior
            and prior[0] == dialogue.pair_identity(pair)
            and not result.get("clarify")
            and not result.get("partial")
            and result.get("exclusive") not in {"rent", "area"}
            and not result.get("commuteState")
            and not result.get("visit")
        ):
            scope["上轮同组比较"] = prior[1]
        if not result.get("visit") and not result.get("explained"):
            checked = {k: checked[k] for k in selected}
        if len({row.get("租法") for row in checked.values()}) == 1 and "other" not in requested:
            for row in checked.values():
                row.pop("租法", None)
    if "quiet" in attributes and checked:
        scope["噪音实测"] = "当前没有噪音实测或隔音认证的记录。是否曾经实测过未知。"
    if len(checked) >= 2 and not pair and not (interests.get("rank") or interests.get("must")):
        for field, title, fn in (("面积㎡", "本批最大面积", max), ("月租元", "本批最低月租", min)):
            if not all(field in row for row in checked.values()):
                continue
            values = {k: Decimal(row[field]) for k, row in checked.items()}
            scope[title] = [k for k, v in values.items() if v == fn(values.values())]
    if result.get("purpose") == "dialogue":
        scope["仅回应反馈"] = True
    info = {
        # The planner and workers have the full bounded exchange. Only the
        # tenant's turns can corroborate their preferences or personal history.
        "对话仅作语境": [line for line in session.get("dialogue", []) if line[0] == "租客"],
        "确认偏好": dialogue.preferences(inputs),
        "本次租客原话": result.get("notes", {}),
        "筛选现值": filters,
        "本轮变更前": before,
        "偏好与必需": interests,
        "任务结果": scope,
        "可租房源核验": checked,
        "差值": compare(result["comparison"], labels) if result.get("comparison") else {},
        "通勤核验": travel(
            result, labels, None if inputs.get("explicit_selection") else session.get("commute")
        ),
        "申请核验": appointment(result, session, labels),
        "租客本轮": dialogue.tenant_span(inputs["text"]),
    }
    if (
        action == "compare"
        and scope.get("有新自述")
        and not info["通勤核验"]
        and not info["申请核验"]
        and result.get("exclusive") not in {"rent", "area"}
        and not scope.get("待澄清")
    ):
        # Preserve the exact preceding span when the model updated a topic.
        # It is history, never an additional active filter or an inferred edit.
        now = info["本次租客原话"]
        info["前次租客原话"] = {
            key: old_quote
            for key, old_quote in dialogue.personal(inputs, session).items()
            if key in now and old_quote != now[key]
        }
    if info["通勤核验"]:
        # A resolved destination is needed by the map worker but never by the writer.
        place = result.get("commuteState", {}).get("name") or (
            result.get("pendingRoute") or {}
        ).get("name")
        if place:
            info["租客本轮"] = info["租客本轮"].replace(place, "指定公共目的地")
            info["本次租客原话"] = {
                k: v.replace(place, "指定公共目的地") for k, v in info["本次租客原话"].items()
            }
            info["对话仅作语境"] = [
                [r, t.replace(place, "指定公共目的地")] for r, t in info["对话仅作语境"]
            ]
    # Only the advisor can narrow the requested measurement. The comparison
    # card and the final version checks still cover both original objects.
    exclusive = result.get("exclusive")
    if action == "compare" and exclusive == "commute" and info["通勤核验"] and not info["申请核验"]:
        # The authorized route worker has already read this pair. A narrower
        # comparison never initiates a map request or exposes trip durations.
        info["可租房源核验"] = {label: {} for label in checked}
        info.pop("差值")
        scope.update(仅比单项="通勤估时", 关注项目=["commute"])
        for field in ("噪音实测", "比较侧重", "顾问侧重", "有新自述"):
            scope.pop(field, None)
        for k in (
            "筛选现值",
            "本轮变更前",
            "对话仅作语境",
            "确认偏好",
            "偏好与必需",
            "本次租客原话",
            "前次租客原话",
        ):
            info.pop(k, None)
    if (
        action in {"compare", "search_compare"}
        and exclusive in {"rent", "area"}
        and not (result.get("partial") or result.get("clarify") or result.get("explained"))
        and not info["通勤核验"]
        and not info["申请核验"]
        and info["差值"]
    ):
        field, order, delta = {
            "rent": ("月租元", "月租更低", "月租差元"),
            "area": ("面积㎡", "面积更大", "面积差㎡"),
        }[exclusive]
        info["可租房源核验"] = {k: {field: v[field]} for k, v in checked.items()}
        info["差值"] = {k: info["差值"][k] for k in (order, delta)}
        info["任务结果"]["仅比单项"] = field
        info["任务结果"]["关注项目"] = [exclusive]
        info["任务结果"].pop("噪音实测", None)
        for key in (
            "筛选现值",
            "本轮变更前",
            "对话仅作语境",
            "确认偏好",
            "偏好与必需",
            "本次租客原话",
        ):
            info.pop(key, None)
    if (
        action in {"slots", "directions", "status", "rules"} and not result.get("explained")
    ) or narrow:
        # Time, order status, public rules and a single itinerary have their own
        # independently resolved context. Do not confuse them with old property details.
        for field in ("筛选现值", "偏好与必需", "确认偏好", "本次租客原话", "对话仅作语境"):
            info.pop(field, None)
    if result.get("purpose") in {"help", "confirm", "memory"} or result.get("pending") in {
        "unsupported",
        "privacy",
    }:
        for field in ("筛选现值", "偏好与必需", "确认偏好", "本次租客原话", "对话仅作语境"):
            info.pop(field, None)
    if result.get("pending") in {"reference", "amount", "scope"} and not checked:
        # An unbound position or money adjustment is not a new binding.
        # Only the planner and the worker need the former values.
        for field in ("筛选现值", "本轮变更前", "对话仅作语境", "本次租客原话", "确认偏好"):
            info.pop(field, None)
        # Personal data or unresolved ordinal values are not evidence. The
        # supervisor and worker have already selected the missing field.
        if result["pending"] == "reference" and scope["当前列表套数"]:
            scope["引用缺口"] = (
                "已展示的列表与租客指向的对象没有可靠的绑定。需要点选想查看的房源卡片，不要引用顺序编号。"
            )
        if result["pending"] == "amount" and old.get("minimum") and old.get("budget"):
            scope["待澄清"] = (
                "当前月租区间上下限都有值。未知的是调整对象，不是增减方向。条件未改。只需问指哪一笔或哪端，不预设为租金。"
            )
        elif result["pending"] == "amount" and not (old.get("minimum") or old.get("budget")):
            scope["待澄清"] = (
                "当前没有已核实的金额基准。需要弄清调整的是哪笔钱、原来是多少，不能假定已有区间、房源或其他费用。原条件未改。"
            )
    if result.get("purpose") == "dialogue":
        # The supervisor has already resolved the latest message as feedback,
        # with no listing read. An earlier reply may name a stale card. Keep
        # the speaker's own context and the live filters, never that old claim.
        info["对话仅作语境"] = [line for line in info.get("对话仅作语境", []) if line[0] == "租客"][
            -2:
        ]
    if action == "directions" and info["通勤核验"]:
        info["通勤核验"].pop("租客要求的分钟上限", None)
    return Ledger(tuple(cards), labels, {k: v for k, v in info.items() if v})


def writer_projection(info, *, repair=False):
    """Restrict comparison drafts to verified differences when no totals were requested.

    Never mutate the verifier's original ledger, which retains both absolute values,
    exact bindings and the full filter history. No recommendation is chosen here.
    """
    task = info["任务结果"]
    if task.get("目的") == GOALS["help"]:
        # General capability questions need no account navigation details.
        # Keep both verified entry points in the independent review ledger.
        task = {k: v for k, v in task.items() if k not in ACCOUNT_UI}
        info = {**info, "任务结果": task}
    if unresolved_scope(info):
        # An unresolved disagreement has no selection, ranking or read
        # receipt. Keep the tenant's words, not the old list or old filters.
        view = {
            "租客本轮": info["租客本轮"],
            "任务结果": {
                k: task[k] for k in ("动作", "表达选择", "待澄清", "必要性未确认") if k in task
            },
        }
        if history := info.get("对话仅作语境"):
            view["对话仅作语境"] = history[-2:]
        return view
    if repair and task.get("未绑定"):
        # The first attempt and the verifier see the complete request. Do not
        # let a rejected reference or amount become a fact on continuation.
        # Keep the actual gap selected by the supervisor and all confirmed
        # outcomes, never the rejected text or an inferred replacement value.
        view = {"租客本轮": "", "任务结果": task}
        for key in ("申请核验", "通勤核验", "可租房源核验", "差值"):
            if key in info:
                view[key] = info[key]
        if trip := view.get("通勤核验"):
            view["通勤核验"] = {
                k: v
                for k, v in trip.items()
                if k in {"状态", "缺口", "待确认", "类型", "比较中估时较短"}
            }
        if task["未绑定"] == "not_enough_cards":
            view["任务结果"] = {k: v for k, v in task.items() if k != "本批之外仍有待核验候选"}
            view.pop("可租房源核验", None)
        return view
    # The eligibility status is the measured result. A requested duration
    # is a constraint, never an estimate. Keep the request, the strategy and
    # the full, independent verifier ledger without duplicating this number.
    if "租客要求的分钟上限" in (trip := info.get("通勤核验", {})):
        info = {**info, "通勤核验": {k: v for k, v in trip.items() if k != "租客要求的分钟上限"}}
    if (
        task.get("动作") == "compare"
        and task.get("比较目标") in {"recommend", "reconsider"}
        and not (task.get("部分成功") or task.get("待澄清"))
        and info.get("差值")
        and not task.get("仅比单项")
        and not info.keys() & {"通勤核验", "申请核验"}
    ):
        # The independent reviewer keeps the full ledger. A recommendation
        # only needs the two measured differences, the relevant facts and
        # the tenant's own context. Omit unrelated filters and older claims.
        narrowed = {
            k: info[k]
            for k in ("租客本轮", "前次租客原话", "本次租客原话", "偏好与必需", "确认偏好", "差值")
            if k in info
        }
        narrowed["任务结果"] = {
            k: task[k]
            for k in (
                "动作",
                "表达选择",
                "差值对象",
                "比较侧重",
                "关注项目",
                "顾问侧重",
                "比较目标",
                "有新自述",
                "上轮同组比较",
                "需要现场核实方法",
                "噪音实测",
            )
            if k in task
        }
        if task.get("噪音实测"):
            # Keep the record-level gap for the independent reviewer. In a
            # recommendation we only know that real-world sound is unknown.
            narrowed["任务结果"]["噪音实测"] = (
                "实际噪声与隔音效果未知。资料标签不能证明真实听感，无法判断是否曾经实测。"
            )
        if history := info.get("对话仅作语境"):
            narrowed["对话仅作语境"] = history[-2:]
        narrowed["可租房源核验"] = {
            label: {k: v for k, v in row.items() if k not in {"月租元", "面积㎡"}}
            for label, row in info["可租房源核验"].items()
        }
        if set(task.get("关注项目", ())) & {"rent", "area", "other"}:
            narrowed["可租房源核验"] = info["可租房源核验"]
        return narrowed
    if (
        task.get("表达选择") == "overview"
        and task.get("本批展示")
        and info.get("可租房源核验")
        and not info.keys() & {"差值", "申请核验"}
    ):
        # Qwen chose a card overview. Exact values remain on the cards and
        # in the original ledger for verification, without arithmetic prompts.
        public = {
            **{k: v for k, v in info.items() if k not in {"本轮变更前", "对话仅作语境"}},
            "可租房源核验": {
                label: {k: v for k, v in row.items() if k not in {"月租元", "面积㎡"}}
                for label, row in info["可租房源核验"].items()
            },
        }
        return public
    if (
        task.get("动作") != "compare"
        or not info.get("差值")
        or info["差值"].get("面积更大") == info["差值"].get("月租更低") == "相同"
        or info.keys() & {"通勤核验", "申请核验"}
        or set(task.get("关注项目", ())) & {"rent", "area", "other"}
        or task.get("仅比单项")
    ):
        return info
    reduced = {k: v for k, v in info.items() if k not in {"本轮变更前", "筛选现值"}}
    reduced["可租房源核验"] = {
        label: {k: v for k, v in row.items() if k not in {"月租元", "面积㎡"}}
        for label, row in info.get("可租房源核验", {}).items()
    }
    return reduced
