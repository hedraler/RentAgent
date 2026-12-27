"""Advisor chooses the trade-off. All amounts and comparative claims are server-derived."""

from __future__ import annotations

from decimal import Decimal

from ..enjoy import live
from ..messages import yuan
from ..telemetry import issue
from . import evidence
from .contracts import child_graph
from .policy import Unavailable


def facts(pair):
    a, b = pair
    fen = b["monthlyRentFen"] - a["monthlyRentFen"]
    area = Decimal(str(b["area"])) - Decimal(str(a["area"]))
    return dict(
        deltaFen=fen,
        deltaAreaM2=float(area),
        larger="h2" if area > 0 else "h1" if area < 0 else "equal",
        cheaper="h2" if fen < 0 else "h1" if fen > 0 else "equal",
    )


def explain(pair, d, priority, basis, matrix):
    space = abs(d["deltaAreaM2"])
    diff = abs(d["deltaFen"])
    titles = evidence.names(pair)
    bigger = titles[1 if d["larger"] == "h2" else 0]
    cheaper = titles[1 if d["cheaper"] == "h2" else 0]
    intro = f"{cheaper}每月少 {yuan(diff)} 元。" if diff else "两套的月租相同。"
    intro += f"{bigger}多 {space:g} ㎡。" if space else "两套面积相同。"
    tip = ""
    if basis in evidence.FEATURE:
        values = matrix.get(basis, [])
        # The model may only use a feature that the tenant asked for.
        # A positive record is useful evidence, not a negative claim about another card.
        if values.count("listed") == 1:
            tip = f"看重{evidence.FEATURE[basis]}可先看{titles[values.index('listed')]}。"
        else:
            issue("advisor_basis_unconfirmed")
            basis = "balanced"
    if basis == "rent" and diff:
        tip = f"如果优先省租金，建议先看{cheaper}。"
    elif basis == "area" and space:
        tip = (
            f"如果要留出办公空间，建议先看{bigger}。"
            if priority == "office"
            else f"在意空间可先看{bigger}。"
        )
    elif basis == "unknown":
        tip = "建议在相同时段实地比较两套房的环境。"
    if not tip and space and diff and cheaper == bigger:
        tip = "较大的一套月租也更低。"
    if not tip:
        tip = "可结合预算和可用空间选择。"
    summary = evidence.compare(pair, matrix)
    return intro + summary + tip + "面积和月租已复核，隔音和网速没有实测依据。"


async def invoke(s):
    w = s["worker"]
    call = s["call"]
    data = w.data

    async def inspect():
        if call.name == "read_rules":
            result = await live.get().rule_by_topic(call.args.topic)
            return {**result, "ruleTopic": call.args.topic}
        pair = data["displayed"]
        if not data.get("fresh"):
            await live.get().recheck(pair)
        if call.name == "inspect_home":
            u = pair[0]
            if w.budget.settings.streaming:
                return dict(
                    action="explain", explained=u, requestedFacts=data["features"], answer=""
                )
            extra = evidence.single(u, data["features"])
            return dict(
                action="explain",
                explained=u,
                answer=f"「{u['name']}」月租 {yuan(u['monthlyRentFen'])} 元，面积 {u['area']:g} ㎡。"
                + (extra or "已复核平台房源资料。"),
            )
        d = facts(pair)
        if w.budget.settings.streaming:
            return dict(
                action="compare",
                comparison=pair,
                differences=d,
                requestedFacts=data["features"],
                **(
                    {"priority": call.args.priority}
                    if "priority" in call.args.model_fields_set
                    else {}
                ),
                exclusive=call.args.exclusive,
                siteAdvice=call.args.siteAdvice,
                comparisonGoal=call.args.goal,
                weigh=call.args.weigh,
                answer="",
            )
        matrix = evidence.table(pair, data.get("features", ()))
        return dict(
            action="compare",
            comparison=pair,
            differences=d,
            answer=explain(pair, d, call.args.priority, "balanced", matrix),
        )

    result = await w.read(call.name, inspect)
    follow = {}
    if call.name == "compare_homes" and not w.budget.settings.streaming and w.budget.calls < 6:
        follow = {
            **result["differences"],
            "priority": call.args.priority,
            "sound": "unknown",
            "network": "unknown",
            "evidence": evidence.table(result["comparison"], data.get("features", ())),
        }
    return dict(result=result, facts=follow)


async def review(s):
    w = s["worker"]
    try:
        choice = await w.decide(
            "只返回basis。依据租客偏好及工具的两列证据选择。仅在对应项一套listed、另一套未核实时，可选desk书桌、light采光、lift电梯、bath独卫。办公先看书桌，再看面积area，省钱用rent。隔音和网速都没有实测用unknown，其余balanced。",
            ["advise"],
            after=(s["call"], s["facts"]),
        )
        basis = choice.args.basis
    except Unavailable:
        issue("explanation_unavailable")
        basis = "balanced"
    result = s["result"]
    return dict(
        result={
            **result,
            "answer": explain(
                result["comparison"],
                result["differences"],
                s["call"].args.priority,
                basis,
                s["facts"]["evidence"],
            ),
        }
    )


agent = child_graph("advisor", invoke, review)
