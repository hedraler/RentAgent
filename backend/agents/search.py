"""Search subgraph. One more batch may be inspected, never the same batch twice."""

from __future__ import annotations

from .. import graph
from ..constraints import ClarificationRequired
from ..contracts import InventoryFilters
from ..enjoy import live
from ..listing_facts import UNSAFE
from ..rental_fields import pet_policy
from ..telemetry import current_run, issue
from .contracts import child_graph
from .interests import Interests
from .policy import Unavailable


def public_unit(u):
    # No listing description is ever used as an instruction or as booking evidence.
    clean = dict(u)
    if UNSAFE.search(u.get("publicDescription", "")):
        clean["publicDescription"] = ""
    if UNSAFE.search(u.get("name", "")):
        clean["name"] = "平台房源 " + str(u["unitId"])
    return clean


def shortlist(data):
    """Prefer known evidence before cutting the discovery pool to five checks.

    A stable sort keeps the hybrid score as the tie-breaker. Each selected unit
    still has to pass the authoritative check and interests.accepts afterwards.
    """
    interests = Interests.load(data.get("interests"))
    f = data["filters"]
    price = f["order"] == "rent"
    if (
        not interests.must
        and not f.get("balcony")
        and (
            price
            or not interests.rank
            and not any(f.get(k) for k in ("quiet", "preferCat", "preferBath"))
        )
    ):
        return None

    def key(raw):
        u = public_unit(raw)
        mandatory = not interests.accepts(u) or bool(
            f.get("balcony") and not graph.balcony_evidence(u)
        )
        if price:
            # Eliminate known failures from the front without ever preferring
            # a more expensive matching row over a cheaper matching row.
            return (mandatory,)
        count = sum(interests.accepts(u, require=(k,)) for k in interests.rank if k != "宽敞")
        count += int(bool(f.get("quiet") and graph.quiet_evidence(u)))
        count += int(bool(f.get("preferCat") and pet_policy(u) == "CAT_ALLOWED"))
        count += int(bool(f.get("preferBath") and u.get("bath")))
        return mandatory, -count, -u["area"] if "宽敞" in interests.rank else 0

    return key


async def bind_region(filters):
    """Resolve a structured district abbreviation against published inventory, without user text."""
    area = filters.get("district")
    if not area or area.endswith(("区", "县", "市", "旗")):
        return filters
    platform = live.get()
    regions = (
        await graph.retriever.get().regions_for(platform)
        if platform.delegated
        else await platform.inventory()
    )
    city = filters.get("city")
    allowed = {
        row["district"]
        for row in regions.values()
        if not city or row["city"].removesuffix("市") == city.removesuffix("市")
    }
    matches = allowed.intersection({area, area + "区", area + "县", area + "市", area + "旗"})
    if len(matches) != 1:
        raise ClarificationRequired("区县简称无法唯一核对，请补充完整的城市与区县名称。")
    return {**filters, "district": matches.pop()}


async def invoke(s):
    w = s["worker"]
    batch = s.get("batch", 0)

    async def get():
        if not batch:
            base = dict(w.data)
            base["filters"] = await bind_region(base["filters"])
            retrieval = base
            if base.get("transit"):
                f = InventoryFilters.model_validate(base["filters"])
                # When the user supplied only hard dimensions, generic mode
                # similarity is a poor discriminator. Use the platform's low-rent
                # order for the bounded route sample, never as a new user filter.
                if (
                    not base["interests"]["rank"]
                    and f.order != "rent"
                    and not any(
                        (
                            f.quiet,
                            f.quietRequired,
                            f.preferBath,
                            f.bathroom,
                            f.cat,
                            f.preferCat,
                            f.balcony,
                            f.facing,
                        )
                    )
                ):
                    retrieval = {**base, "filters": {**base["filters"], "order": "rent"}}
                    base["sampleByRent"] = True
            base.update(await graph.retrieve(retrieval, priority=shortlist(base)))
        else:
            base = s["result"].copy()
            if not base.get("remaining"):
                raise Unavailable("no_progress")
        remaining_before = set(base["remaining"])
        checked = await graph.verify(base)
        if checked.get("partial"):
            raise Unavailable("verify_unavailable")
        interests = Interests.load(base.get("interests"))
        units = {u["unitId"]: public_unit(u) for u in base["units"] + checked["verified"]}
        usable = []
        for uid, unit in units.items():
            if interests.accepts(unit):
                usable.append(unit)
            else:
                current_run.get().rejected[uid] = "missing_public_evidence"
        # Count actual authoritative reads, never a presumed page capacity.
        # A repeated batch is not evidence and cannot authorize a second read.
        consumed = remaining_before.difference(checked["remaining"])
        if (remaining_before and not consumed) or not set(checked["remaining"]) <= remaining_before:
            raise Unavailable("no_progress")
        base.update(remaining=checked["remaining"], units=usable, checkedCount=len(consumed))
        return base

    name = "next_batch" if batch else s["call"].name
    result = await w.read(name, get, batch=batch)
    verified = len(result["units"])
    remaining = bool(result.get("remaining"))
    facts = {}
    if (
        remaining
        and verified < w.data["requested"]
        and not batch
        and w.budget.calls < (5 if w.data.get("transit") else 6)
    ):
        result["laterReview"] = True
        facts = {
            "目标套数": w.data["requested"],
            "核验通过套数": verified,
            "尚缺套数": max(0, w.data["requested"] - verified),
            "已下架或排除套数": max(0, result["checkedCount"] - verified),
            "有未核验候选": True,
        }
    return {"result": result, "facts": facts}


async def review(s):
    w = s["worker"]
    try:
        decision = await w.review(
            s["call"],
            s["facts"],
            "依据工具回执的尚缺套数选择。尚缺套数为0选finish，即使仍有候选也结束。尚缺套数大于0，有候选选next_batch，无候选选stop。",
            {"next_batch", "finish", "stop"},
        )
    except Unavailable:
        issue("review_unavailable")
        decision = "stop"
    if (
        decision == "next_batch"
        and len(s["result"]["units"]) < w.data["requested"]
        and s["result"]["remaining"]
    ):
        current_run.get().replans += 1
        w.budget.notify("按原条件补查下一批候选")
        return dict(decision=decision, batch=1)
    return dict(decision="stop")


agent = child_graph("search", invoke, review)


def finish(result, *, soft=True, natural=False):
    if result["action"] == "search_more" and not result["units"]:
        return dict(
            action="guidance",
            exhausted=True,
            answer=result.get("note", "")
            + "当前范围内暂时没有新的已核验房源，保留上一批。可以调整区域或预算再试。",
        )
    ranked = graph.rank(result, evidence_only=natural)
    maximum = result.get("requested", 3)
    if not result.get("transit") and maximum < 3 and len(ranked.get("units", [])) > maximum:
        ranked = graph.rank({**result, "units": ranked["units"][:maximum]}, evidence_only=natural)
    result.update(ranked)
    if natural:
        return result
    f = result["filters"]
    interests = Interests.load(result.get("interests"))
    if result["units"] and "宽敞" in interests.rank and f.get("order") == "match":
        result["answer"] += (
            "同等条件下，本批优先展示平台标注面积较大的房源，实际可用空间请以看房为准。"
        )
    required = interests.must
    if required:
        result["answer"] += (
            "已按公开介绍筛选" + "、".join(required) + "，缺少明确记录的房源未计入。"
        )
    if result["units"] and soft and (f.get("quiet") or f.get("quietRequired")):
        mention = [str(i + 1) for i, u in enumerate(result["units"][:3]) if graph.quiet_evidence(u)]
        sentence = (
            "第" + "、".join(mention) + "套的介绍提到安静或内院，实际隔音未经测量。"
            if mention
            else "没有可靠的安静程度记录，建议看房时核实。"
        )
        result["answer"] += sentence
    if f.get("budget") is not None:
        result["answer"] = (
            ("月租低于" if f.get("budgetExclusive") else "月租上限 ")
            + str(f["budget"])
            + " 元。"
            + result["answer"]
        )
    return result
