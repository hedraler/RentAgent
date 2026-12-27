"""Bind a typed search tool call to server-owned data. This layer never sees an utterance."""

from __future__ import annotations

from ..constraints import ClarificationRequired
from ..contracts import InventoryFilters
from .interests import Interests

PREFERENCES = {
    "quiet": ("quietRequired", "quiet"),
    "cat": ("cat", "preferCat"),
    "bathroom": ("bathroom", "preferBath"),
}


def money(f, patch, name):
    delta, exclusive = name + "Delta", name + "Exclusive"
    if delta in patch and name in patch:
        raise ClarificationRequired("请只给出调整后的月租金额或一个增减量。")
    if delta in patch:
        if f.get(name) is None:
            raise ClarificationRequired("还没有对应的月租基准，请直接给出月租区间或上限。")
        f[name] += patch[delta]
    elif name in patch:
        f[name] = patch[name]
        f[exclusive] = False
    if exclusive in patch:
        if f.get(name) is None:
            raise ClarificationRequired("请给出月租区间或上限。")
        f[exclusive] = patch[exclusive]


def housing(v, session, call, *, transit=False):
    """Only a validated patch can amend the current (or uncommitted pending) search."""
    patch = call.args.model_dump(exclude_unset=True)
    prior = (session.get("pendingRoute") or {}).get("housing", {}) if transit else {}
    defaults = InventoryFilters().model_dump()
    f = dict(defaults) if patch.get("reset") else {**defaults, **prior.get("filters", v["filters"])}
    saved = Interests.load(prior.get("interests", session.get("interests")))
    clear = set(patch.get("clear", []))
    # The two *typed* clear forms have an identical effect. A concrete
    # direction still conflicts with a simultaneous clear.
    if session.get("natural") and "facing" in clear and patch.get("facing") == "any":
        del patch["facing"]
    if clear.intersection(patch):
        raise ClarificationRequired("请确认希望保留哪些筛选条件。")
    if patch.get("reset") or "preferences" in clear:
        saved = Interests.load(None)
        for hard, soft in PREFERENCES.values():
            f[hard] = f[soft] = False
        f["balcony"] = False
    for key in clear - {"preferences"}:
        f[key] = defaults[key]
        if key in {"minimum", "budget"}:
            f[key + "Exclusive"] = False
        if key == "city":
            f["district"] = None
    for key in ("city", "district"):
        if key in patch:
            value = patch[key]
            if not 2 <= len(value) <= 18 or not all("一" <= c <= "龥" for c in value):
                raise ClarificationRequired("请核对要查询的城市和区县。")
            if key == "city":
                value = value.removesuffix("市")
                if f["city"] and f["city"].removesuffix("市") != value:
                    f["district"] = None
            f[key] = value
    for key in ("mode", "rooms", "halls", "minArea", "maxArea", "facing", "order"):
        if key in patch:
            f[key] = None if patch[key] == "any" else patch[key]
    for key in PREFERENCES:
        if key in patch:
            hard, soft = PREFERENCES[key]
            f[hard], f[soft] = patch[key] == "must", patch[key] == "prefer"
    for key in ("minimum", "budget"):
        money(f, patch, key)
    rank, required = set(saved.rank), set(saved.must)
    hard, soft, remove = (set(patch.get(k, [])) for k in ("must", "prefer", "remove"))
    if hard & soft or remove & (hard | soft):
        raise ClarificationRequired("请确认哪些设施是必须的，哪些只是偏好。")
    if "宽敞" in hard:
        raise ClarificationRequired("希望至少多少平方米？请给出具体面积下限。")
    interests = Interests.load(
        dict(rank=list((rank | hard | soft) - remove), must=list((required | hard) - soft - remove))
    )
    if "阳台" in (hard | soft | remove):
        f["balcony"] = "阳台" in hard
    if not transit and f["order"] == "route":
        if patch.get("order") == "route":
            raise ClarificationRequired("按通勤排序需要同时查询路线，请确认出发条件。")
        f["order"] = "match"
    f.update(minutes=None, station=None)
    validated = InventoryFilters.model_validate(f)
    if validated.minimum is not None and validated.budget is not None:
        if validated.minimum * 100 + int(validated.minimumExclusive) > validated.budget * 100 - int(
            validated.budgetExclusive
        ):
            raise ClarificationRequired("月租上下限不重叠，请重新给出有效区间。")
    if validated.minArea and validated.maxArea and validated.minArea > validated.maxArea:
        raise ClarificationRequired("面积上下限不重叠，请核对面积区间。")
    return dict(
        filters=validated.model_dump(),
        interests=interests.wire(),
        requested=patch.get("count", prior.get("requested", 3)),
        transit=transit,
        descriptors=interests.rank,
        text=" ".join(interests.rank),
        seen_ids=v["seen_ids"],
        action="search_more" if call.name == "next_batch" else "search",
    )
