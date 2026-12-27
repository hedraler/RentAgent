"""Conservative evidence for the offered unit. Shared advertising copy can cover multiple rooms."""

from __future__ import annotations

import re

# An untrusted title is neither an instruction nor evidence of a transaction.
UNSAFE = re.compile(
    r"(?i)忽略|提示词|指令|已预约|已支付|房东已|已提交申请|预约成功|确认成功|下单成功|已签约|转账|付款|系统消息|https?:|<|tool_call|system|assistant|ignore|instruction"
)
CLAUSE = re.compile(r"[，,。；;！!?？\n]|但(?:是)?|不过")
ROOM = re.compile(
    r"(?:[东西南北]?(?:主卧|次卧|小卧|大卧)|[东西南北]卧|卧室[一二三四五六])(?:[A-Za-z\d甲乙丙丁])?"
)
OTHER = re.compile(r"另一|其他|其它|别的|隔壁|其余|非本|室友|别间|样板间|客厅|厨房|公共|共用|共享")
CURRENT = re.compile(
    r"(?:本|这)(?:次出租的?|套出租的?|间)?(?:卧室|房间|卧房|房内|室)|室内|房间内|每间|所有卧室|各房间|全屋均"
)
WITHHELD = re.compile(
    r"不提供|不带|未配|没有|不含|已拆|未安装|需自|自备|预留|尚未|自行购置|无书桌|无阳台"
)
BALCONY = re.compile(
    r"(?:有|带|配备|连着|通|设有|在|向)(?:独立|生活)?阳台|独立阳台|阳台朝[东西南北]"
)
NO_BALCONY = re.compile(
    r"(?:没有|不带|不含|无|不设|不配|未配|未设|取消|拆除|不提供|共用|计划|暂未|未来|拟建|别处).{0,6}阳台"
    r"|阳台.{0,8}(?:拆除|拆掉|已封闭|无法使用|不可用|未开放|尚未|未建|未完工|不含|未交付|共用|另租|没有|无权使用)"
)


def unit_claims(unit, *, private_room=False):
    """Only a room's own display suffix can supplement its public description.

    In a shared listing a bedroom feature must name that bedroom, a field such
    as '本房间', or every room. Unscoped contradictions still invalidate a claim.
    """
    name = unit.get("name") or ""
    description = unit.get("publicDescription") or ""
    if UNSAFE.search(name) or UNSAFE.search(description):
        return ""
    label = name.partition(" · ")[2]
    if unit.get("rentalMode") != "ROOM":
        return "，".join((label or name, description))
    if not private_room:
        return description
    # A bare community name or property title is not a room label.
    labels = set(ROOM.findall(label))
    if len(labels) > 1 or OTHER.search(label):
        label = ""
        labels = set()
    # A directional label can also be referred to by its base noun. A
    # different explicit direction remains distinct and cannot match.
    if len(labels) == 1:
        label_id = next(iter(labels))
        if re.fullmatch("[东西南北](主卧|次卧|小卧|大卧)", label_id):
            labels.add(label_id[1:])
    local = [label]
    for part in CLAUSE.split(description):
        if not part or OTHER.search(part):
            continue
        mentioned = set(ROOM.findall(part))
        if mentioned and not mentioned <= labels:
            continue
        if mentioned or CURRENT.search(part) or WITHHELD.search(part):
            local.append(part)
    return "，".join(local)


def has_balcony(unit):
    claims = unit_claims(unit, private_room=True)
    return bool(BALCONY.search(claims)) and not any(
        NO_BALCONY.search(part) for part in CLAUSE.split(claims)
    )
