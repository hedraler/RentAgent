"""Public-catalog facts. Model input is a closed matrix of codes, never the listing copy."""

from __future__ import annotations

from ..facility_facts import Fact, facility_fact
from ..rental_fields import pet_policy
from .interests import Interests

FEATURE = {
    "desk": "书桌",
    "light": "采光",
    "lift": "电梯",
    "lounge": "客厅",
    "metro": "地铁",
    "green": "绿地",
    "quiet": "安静",
    "bath": "独卫",
    "cat": "养猫",
    "balcony": "阳台",
}
DESCRIPTION = {
    "light": "采光较好",
    "metro": "近地铁",
    "green": "绿化",
    "cat": "允许养猫",
}
NEGATIVE = {
    "cat": "不允许养猫",
    "bath": "无独卫",
    "quiet": "不安静",
    "metro": "不靠近地铁",
}


def fact(unit, key):
    if key == "bath":
        state = (
            "listed"
            if unit.get("bath") is True
            else "no"
            if unit.get("bath") is False
            else "unknown"
        )
    elif key == "cat":
        state = {"CAT_ALLOWED": "listed", "NO_CATS": "no", "NO_PETS": "no"}.get(
            pet_policy(unit), "unknown"
        )
    else:
        return facility_fact(unit, FEATURE[key])
    return Fact(state, label(key) if state == "listed" else "")


def grade(unit, key):
    return fact(unit, key).state


def table(cards, keys):
    return {key: [grade(u, key) for u in cards] for key in keys if key in FEATURE}


def label(key):
    return DESCRIPTION.get(key, FEATURE[key])


def negative_label(key):
    return NEGATIVE.get(key, "无" + FEATURE[key])


def card_reason(unit, prior):
    ids = {FEATURE[k]: k for k in FEATURE if k not in {"cat", "bath", "quiet"}}
    known = []
    for item in Interests.load(prior).rank:
        if item in ids and grade(unit, ids[item]) == "listed":
            known.append(label(ids[item]))
    return "公开介绍提到" + "、".join(known[:3]) if known else ""


def single(unit, features):
    values = []
    for k in dict.fromkeys(features):
        if k in FEATURE:
            state = grade(unit, k)
            if state == "listed":
                values.append("公开资料提到" + label(k))
            elif state == "no":
                values.append("公开资料注明" + negative_label(k))
            else:
                values.append("公开资料未明确说明" + FEATURE[k])
        elif k == "layout":
            values.append(unit.get("layout") or "户型未知")
        elif k == "facing":
            values.append("朝" + unit["facing"] if unit.get("facing") else "朝向未知")
        elif k in {"network", "sound"}:
            values.append("网速和隔音没有实测依据")
        else:
            values.append("该项暂无可核实的记录")
    return "".join(x + "。" for x in dict.fromkeys(values))


def names(pair):
    a, b = [u["name"] for u in pair]
    if a == b:
        return "对比卡一", "对比卡二"
    return "「" + a + "」", "「" + b + "」"


def compare(pair, matrix):
    if not matrix:
        return ""
    refs = names(pair)
    clauses = []
    both = []
    missing = []
    listed = [[], []]
    for key, values in matrix.items():
        if "no" in values:
            stated = {
                "no": "注明" + negative_label(key),
                "listed": "提到" + label(key),
                "unknown": FEATURE[key] + "待确认",
            }
            clauses.append("，".join(refs[i] + stated[x] for i, x in enumerate(values)) + "。")
        elif "listed" not in values:
            missing.append(FEATURE[key])
        elif values == ["listed", "listed"]:
            both.append(label(key))
        else:
            for i, value in enumerate(values):
                if value == "listed":
                    listed[i].append(label(key))
    if both:
        clauses.append("两套的公开资料都提到" + "、".join(both) + "。")
    parts = [refs[i] + "提到" + "、".join(items) for i, items in enumerate(listed) if items]
    if parts:
        clauses.append("公开介绍中，" + "，".join(parts) + "。")
        if any(values.count("listed") == 1 and "unknown" in values for values in matrix.values()):
            clauses.append("没有注明的项目还需确认。")
    if missing:
        clauses.append("两套都缺少" + "、".join(missing) + "的明确记录。")
    return "".join(clauses)
