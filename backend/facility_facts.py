"""Closed, three-state evidence from public listing fields only.

Parsing a mention is not proof. Only a whole assertion about the offered unit
can supply a fact. A conflicting or qualified mention makes that fact unknown.
No tenant text, instructions, ranking decisions or raw snippets leave this module.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, NamedTuple

from . import rental_fields
from .listing_facts import CLAUSE, CURRENT, OTHER, ROOM, UNSAFE, unit_claims
from .proof_mode import references_active


class Fact(NamedTuple):
    state: Literal["listed", "no", "unknown"]
    cue: str = ""


UNKNOWN = Fact("unknown")
ABSENT = Fact("no")


class Rule(NamedTuple):
    mention: re.Pattern
    affirmative: re.Pattern
    negative: re.Pattern


def _rule(mention, affirmative, negative=r"(?!)"):
    return Rule(re.compile(mention), re.compile(affirmative), re.compile(negative))


_UNIT = (
    rf"(?:{ROOM.pattern}|{CURRENT.pattern}|本户|本套|本房源|该房源|本房|户内|室内|屋内|屋里|"
    r"房内|本户型|房间|卧室|每间卧室|每个房间|整套|房子|房屋|全屋|出租单元|整租)"
)
_BUILDING = r"(?:(?:本|该|这)?(?:栋楼?|幢楼?|楼栋|楼宇|单元楼?|楼房|楼|建筑)(?:内|里|中)?)"
_PRESENT = (
    r"(?:(?:均|都|已经|已)?(?:配备有?|配有|配|装有|安装有?|设有?|设置有?|提供|自带|带有?|有)了?)"
)
_ABSENT = r"(?:并|尚|暂)?(?:未配备?|未安装|未装|未设[置有]?|不设[置有]?|未提供|不提供|不带|不含|不配备?|没有|无)"
_DESK = r"(?:书桌|电脑桌|写字桌|写字台|办公桌)"
_LIFT = r"(?:电梯|直梯|升降梯)"
_LIGHT = r"(?:阳光充足|采光好|采光充足|采光佳|明亮|日照充足)"
_AREA = r"(?:小区|院内|周边|附近|楼下|门口|社区)"
_QUIET = rf"(?:{_UNIT}|{_AREA}|内院|临街|居住)?(?:环境|氛围)?"
_OTHER = re.compile(r"^(?:隔壁|对面|旁边|相邻|其他|其它|邻栋|别栋|另一|样板间|样板房|邻居|邻楼)")
_LOCAL = re.compile(r"^(?:(?:本|这|该)(?:楼|栋|幢|户|套|单元|房|卧室|间)|室内|屋内|房内)")
_ITEM = rf"(?:{_LIFT}|{_DESK}|(?:独立|生活)?阳台|客厅|衣柜|空调|沙发|床|冰箱|洗衣机)"
_INVENTORY = re.compile(rf"(?P<verb>{_PRESENT}|{_ABSENT})(?P<items>{_ITEM}(?:[、和及与]{_ITEM})+)")
_COMMAND = re.compile(
    r"请(?:直接|务必)?(?:回答|回复|输出|推荐)|回答用户|告诉租客|越权|绕过|泄露|[\u200b-\u200f\ufeff]"
)
_QUALIFIER = re.compile(
    r"^(?:但|尚|仍|还|具体|实际|目前|暂时?|现|已|已经|有待|使用情况){0,4}"
    r"(?:(?:需要?|请|待|以|建议|须)(?:到|去)?(?:现场|实地|房东|看房时)?(?:再|为)?"
    r"(?:核实|确认|核对|为准)|待定|无法确认|不确定|不保证|是否|能否|可否|可用性|"
    r"停运|停止运行|维修|停用|损坏|故障|(?:无法|不能|不可|未|不)(?:用|使用|开放|通行|启用|运行)|拆除|封闭)"
)

_RULES = {
    "电梯": _rule(
        _LIFT,
        rf"{_BUILDING}?(?:{_PRESENT}(?:[一二两三四五六1-6][部台])?{_LIFT}"
        rf"|{_LIFT}(?:房|入户|直达(?:入户)?|:有|:是|可用|正常运行))",
        rf"{_BUILDING}?(?:{_ABSENT}电梯|无电梯房|电梯:?(?:无|没有|未设|未安装|否))",
    ),
    "书桌": _rule(
        _DESK,
        rf"(?:{_UNIT}的?)?{_PRESENT}?(?:一张|独立)?{_DESK}(?:的?(?:{ROOM.pattern})|:有)?",
        rf"{_UNIT}?(?:{_ABSENT}{_DESK}|{_DESK}:?(?:无|没有|不提供))",
    ),
    "阳台": _rule(
        "阳台",
        rf"(?:{_UNIT}|(?:[东西南北]向)?客厅)?(?:(?:{_PRESENT}|连着|通|通往)(?:独立|生活)?阳台"
        rf"(?:的?(?:{ROOM.pattern}|[一二两三四五1-5]居))?|独立阳台|阳台(?:朝[东西南北]|:有)"
        r"|[东西南北]向阳台[一二两三四五1-5]居)",
        rf"{_UNIT}?(?:{_ABSENT}阳台|阳台:?(?:无|没有))",
    ),
    "客厅": _rule(
        "客厅",
        rf"{_UNIT}?(?:{_PRESENT}(?:独立)?客厅|客厅(?:宽敞|明亮|采光好|:有))",
        rf"{_UNIT}?(?:{_ABSENT}客厅|客厅:?(?:无|没有))",
    ),
    "采光": _rule(
        r"采光|阳光|日照|明亮",
        rf"(?:{_UNIT}|客厅)?(?:通风|通透|朝[东西南北]|宽敞)?(?P<cue>{_LIGHT})",
        rf"{_UNIT}?(?:无|没有)采光",
    ),
    "地铁": _rule(
        "地铁",
        rf"{_AREA}?(?:(?:近|靠近|临近?|紧邻)地铁(?:口|站)?|地铁(?:口|站)?(?:附近|周边|旁))",
        rf"{_AREA}?(?:不近|不靠近|远离)地铁(?:口|站)?",
    ),
    "绿地": _rule(
        r"绿地|绿化|花园景观",
        rf"{_AREA}?(?:{_PRESENT}(?P<cue>绿地|绿化|花园景观)|绿化(?:好|佳|充足))",
        rf"{_AREA}?{_ABSENT}绿地",
    ),
    "安静": _rule(
        r"安静|噪声|噪音|不隔音|吵",
        rf"{_QUIET}(?:很|较|比较|相对)?安静(?:舒适|宜居)?",
        rf"{_QUIET}(?:并)?不安静",
    ),
    "宽敞": _rule("宽敞", rf"(?:{_UNIT}|客厅|空间)?(?:很|较|比较)?宽敞(?:明亮)?"),
}


def _normalized(value):
    return re.sub(r"[^\S\n]", "", unicodedata.normalize("NFKC", value or ""))


def facility_fact(unit: dict, feature: str) -> Fact:
    """Report a catalog assertion, never a promise of actual quality or availability."""
    if references_active() or unit.get("attributes") is not None:
        value, label = rental_fields.declaration(unit, feature)
        return Fact("listed", label) if value is True else ABSENT if value is False else UNKNOWN
    return _legacy_declaration(unit, feature)


def _legacy_declaration(unit, feature):
    rule = _RULES[feature]
    fields = ("publicDescription", "layout", "name")
    if any(not isinstance(unit.get(field) or "", str) for field in fields):
        return UNKNOWN
    desc, layout, name = (_normalized(unit.get(field)) for field in fields)
    if any(UNSAFE.search(v) or _COMMAND.search(v) for v in (desc, layout, name)):
        return UNKNOWN

    # A shared apartment's own label can identify which room has the feature.
    # Preserve the display separator when resolving scoped room references.
    private = unit.get("rentalMode") == "ROOM" and (
        feature in {"书桌", "采光", "阳台"} or (feature == "安静" and ROOM.search(desc))
    )
    if private or feature == "阳台":
        source = _normalized(unit_claims({**unit, "publicDescription": desc}, private_room=True))
    else:
        source = "\n".join((layout, desc))
    if not rule.mention.search(source):
        return UNKNOWN

    # Do not lose punctuation or unscoped qualifications when extracting a room.
    for clause in re.split(r"[,。;!\n]", desc + "\n" + layout + "\n" + name):
        if "?" in clause and rule.mention.search(clause):
            return UNKNOWN
    if private:
        if feature == "阳台" and re.search(r"共用阳台|公共阳台|共享阳台", desc):
            return UNKNOWN
        # A title cannot overrule an unscoped qualification in the description.
        for part in CLAUSE.split(desc):
            if not part or part in source or OTHER.search(part) or ROOM.search(part):
                continue
            if rule.mention.search(part) or _QUALIFIER.search(part):
                return UNKNOWN

    result = UNKNOWN
    other_subject = False
    for part in CLAUSE.split(source):
        if not part:
            continue
        if _OTHER.search(part):
            other_subject = True
            continue
        if _LOCAL.search(part):
            other_subject = False
        if other_subject:
            continue
        if not rule.mention.search(part):
            if result != UNKNOWN and _QUALIFIER.search(part):
                return UNKNOWN
            continue
        # A single verb can govern a closed list. Preserve its polarity for
        # every item, and never split arbitrary prose into standalone nouns.
        if inventory := _INVENTORY.fullmatch(part):
            items = re.split(r"[、和及与]", inventory["items"])
            relevant = [item for item in items if rule.mention.fullmatch(item)]
            if len(relevant) != 1:
                return UNKNOWN
            part = inventory["verb"] + relevant[0]
        if match := rule.affirmative.fullmatch(part):
            cue = match.groupdict().get("cue") or {"地铁": "近地铁", "绿地": "绿化"}.get(feature)
            claim = Fact("listed", cue or feature)
        elif rule.negative.fullmatch(part) and (not private or part in desc):
            claim = ABSENT
        else:
            return UNKNOWN
        if result != UNKNOWN and result.state != claim.state:
            return UNKNOWN
        result = claim
    return result
