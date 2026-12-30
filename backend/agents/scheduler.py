"""Bounded task DAG. Independent reads run concurrently. Only final validated fields leave this module."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from datetime import date
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .. import graph
from ..constraints import ClarificationRequired
from ..enjoy import live
from ..telemetry import current_run, issue
from . import advisor, booking, commute, search, supervisor
from .commute_conditions import prepare as prepare_trip
from .commute_conditions import select
from .contracts import Task, Worker, clarify, schedule
from .dialogue import conditions, tenant_span
from .filters import PREFERENCES, housing
from .model import (
    AmenityDecision,
    AreaDecision,
    Call,
    MissingPlanFields,
    Plan,
    Qwen,
    Search,
    choices,
)
from .policy import Denied, TurnBudget, Unavailable


class Parent(TypedDict, total=False):
    inputs: dict
    session: dict
    budget: TurnBudget
    model: Qwen
    schedule: tuple[Task, ...]
    plan: Plan
    result: dict
    route: dict
    prepared: dict
    route_pair: list[dict]
    calls: dict[str, Call]
    route_cards: list[dict]


async def plan(s):
    return await supervisor.decide(s["model"], s["budget"], s["inputs"], s["session"])


AGENTS = {
    "search": search.agent,
    "advisor": advisor.agent,
    "booking": booking.agent,
    "route": commute.agent,
}


async def propose(s, role):
    ctx = supervisor.projection(s["inputs"], s["session"], role, s["plan"])
    worker = Worker(Task("proposal", role, ""), s["model"], s["budget"], {}, ctx)
    proposed = await AGENTS[role].ainvoke({"worker": worker})
    return proposed["call"]


_FACILITIES = {"quiet": "安静", "bathroom": "独卫", "cat": "养猫"}


def _amenities(call, level):
    """Read only the specialist's typed selection. Never interpret tenant text here."""
    patch = call.args.model_dump(exclude_unset=True)
    selected = set(patch.get(level, ()))
    for field, label in _FACILITIES.items():
        if patch.get(field) == level:
            selected.add(label)
    return selected


def _protected_amenities(s):
    """Neither a clarification nor a second proposal can waive a prior requirement."""
    session = s["session"]
    pending = (session.get("pendingRoute") or {}).get("housing") or {}
    protected = set()
    for state, filters in (
        (session, s["inputs"].get("filters", {})),
        (pending, pending.get("filters", {})),
    ):
        protected.update((state.get("interests") or {}).get("must", ()))
        if filters.get("balcony"):
            protected.add("阳台")
        for field, label in _FACILITIES.items():
            if filters.get(PREFERENCES[field][0]):
                protected.add(label)
    return protected


def _has_removals(args):
    return (
        args.reset
        or bool(args.clear or args.remove)
        or any(getattr(args, k) == "clear" for k in args.model_fields_set & _FACILITIES.keys())
    )


def _amenities_only(args):
    """A dispute about necessity cannot authorize a reset, removal or other search edit."""
    fields = args.model_fields_set
    return (
        fields <= {"must", "prefer", *_FACILITIES}
        and not _has_removals(args)
        and len(set(args.must + args.prefer)) == len(args.must) + len(args.prefer)
    )


async def _review_search(s, call, allowed, expected_preferred):
    """Only a fresh search decision can propose a different level for a disputed item."""
    if not _amenities_only(call.args):
        return s
    vote = await s["model"].choose(
        s["budget"],
        "search",
        supervisor.AMENITY_REVIEW,
        {"本轮": tenant_span(s["inputs"]["text"])},
        sorted(choices("search")),
        retry=False,
    )
    if vote.name in {"ask", "next_batch"}:
        return s
    if vote.name != "search_homes" or not isinstance(vote.args, Search):
        raise Denied()
    if (
        not _amenities_only(vote.args)
        or _amenities(vote, "must") != allowed
        or _amenities(vote, "prefer") != expected_preferred
    ):
        return s
    if trace := current_run.get():
        trace.stages["amenityReconciled"] = 1
    reviewed = Call(call.name, vote.args, call.id)
    return {**s, "calls": {**s.get("calls", {}), "search": reviewed}}


def _uncommitted_amenity_gap(s, call):
    """No prior filters, list, or explicit supervisor decision to overturn."""
    v, session, plan = s["inputs"], s["session"], s["plan"]
    fields = call.args.model_fields_set
    return (
        session.get("listVersion") == 0
        and not any(
            session.get(k)
            for k in (
                "interests",
                "notes",
                "pendingRoute",
                "commute",
                "outsideFocus",
                "lastPosition",
                "pendingAmount",
                "pairActive",
                "draft",
                "receipt",
            )
        )
        and not any(v.get(k) for k in ("displayed", "preferences", "units", "explicit_selection"))
        and not conditions(v.get("filters", {}))
        and "requiredAmenities" not in plan.model_fields_set
        and not (plan.requiredAmenities or plan.requiredFacing or plan.areaLimits)
        and plan.jobs == ["search"]
        and plan.maps in {"unused", "declined"}
        and fields
        <= {"city", "district", "mode", "budget", "count", "must", "prefer", *_FACILITIES}
        and len(set(call.args.must + call.args.prefer))
        == len(call.args.must) + len(call.args.prefer)
    )


def _initial_amenity_gap(s, call):
    session = s["session"]
    return (
        session.get("version") == 0
        and not (
            session.get("dialogue") or session.get("pendingKind") or session.get("afterGuidance")
        )
        and _uncommitted_amenity_gap(s, call)
    )


async def _confirm_amenity_gap(s, proposed, *, clarified):
    """Only one field may be confirmed. The original plan retains all authority."""
    vote = await s["model"].assess_amenities(s["budget"], tenant_span(s["inputs"]["text"]))
    if vote.name != "verify_amenities" or not isinstance(vote.args, AmenityDecision):
        raise Denied()
    required = vote.args.requiredAmenities
    if len(required) != len(proposed) or set(required) != proposed:
        return s
    if trace := current_run.get():
        trace.stages["clarifiedAmenityReviewed" if clarified else "initialAmenityReviewed"] = 1
    return {**s, "plan": s["plan"].model_copy(update={"requiredAmenities": required})}


async def _reconcile(s, call):
    """Ask the role with the stricter proposal once, before any read."""
    budget, original = s["budget"], s["plan"]
    if (
        not s["session"].get("natural")
        or s["inputs"]["explicit_selection"]
        or not call
        or call.name != "search_homes"
        or not isinstance(call.args, Search)
        or "search" not in original.jobs
        or budget.calls > 4
        or budget.tools
        or budget.response_calls
    ):
        return s
    allowed = set(original.requiredAmenities)
    proposed = _amenities(call, "must")
    preferred = _amenities(call, "prefer")
    # A missing item is not a vote for a preference. Each difference must be
    # in one direction and account for the exact same set of amenities.
    review_search = proposed > allowed
    review_plan = proposed < allowed and allowed - proposed <= preferred
    if not (review_search or review_plan):
        return s
    expected_preferred = preferred | (proposed - allowed)
    if _has_removals(call.args) or expected_preferred & _protected_amenities(s):
        return s
    # housing() clears trip fields on a plain search. A vote about an
    # amenity cannot substitute for a decision to discard those fields.
    filters = s["inputs"].get("filters", {})
    if "route" not in original.jobs and (
        filters.get("minutes") or filters.get("station") or filters.get("order") == "route"
    ):
        return s
    try:
        if budget.remaining() < 6:
            return s
        # An answer to a pending question is not a correction of ordinary
        # feedback. Never use a preference re-vote to relax the disputed item.
        if s["session"].get("pendingKind") == "amenities":
            if (
                review_search
                and supervisor.awaiting_amenities(s["inputs"], s["session"])
                and _uncommitted_amenity_gap(s, call)
            ):
                return await _confirm_amenity_gap(s, proposed, clarified=True)
            return s
        if review_search:
            if _initial_amenity_gap(s, call):
                return await _confirm_amenity_gap(s, proposed, clarified=False)
            return await _review_search(s, call, allowed, expected_preferred)
        vote = await s["model"].choose(
            budget,
            "supervisor",
            "你在做检索前的独立复核。仅用 plan 复核本轮是否明确授权按某种设施排除房源。"
            "协作范围已经固定，原样填写 jobs="
            + json.dumps(original.jobs)
            + "，maps="
            + original.maps
            + "。该次投票不更新记忆，sessionUpdate=keep，delivery=message，areaLimits=[]。明确提交 requiredAmenities 数组。"
            "只在租客明确表示缺了就不考虑时列入 requiredAmenities。表达不满、纠正关注点、希望、看重、优先均不足以排除房源，填空数组。不得增加筛选要求。",
            supervisor.projection(s["inputs"], s["session"]),
            ["plan"],
            retry=False,
        )
    except (Unavailable, MissingPlanFields):
        # An inconclusive review cannot authorize a read. bind() will ask the tenant.
        return s
    if vote.name != "plan" or not isinstance(vote.args, Plan):
        raise Denied()
    if (
        vote.args.jobs != original.jobs
        or vote.args.maps != original.maps
        or vote.args.requiredFacing != original.requiredFacing
        or "requiredAmenities" not in vote.args.model_fields_set
        or len(vote.args.requiredAmenities) != len(proposed)
        or set(vote.args.requiredAmenities) != proposed
    ):
        return s
    if trace := current_run.get():
        trace.stages["amenityReconciled"] = 1
    return {
        **s,
        "plan": original.model_copy(
            update={"requiredAmenities": list(vote.args.requiredAmenities)}
        ),
    }


def area_patch(call):
    return {
        k: v
        for k, v in call.args.model_dump(exclude_unset=True).items()
        if k in {"minArea", "maxArea"}
    }


async def check_range(s, call):
    """Verify scalar range direction without local interpretation of tenant prose.

    The model selects which side of an agreed number is admissible. The
    adapter converts the two decisions to the search API's inclusive bounds.
    The reviewer may neither name search fields nor change other parameters.
    """
    if not call or not s["session"].get("natural"):
        return call
    plan, budget = s["plan"], s["budget"]
    bounds = area_patch(call)
    # Ignore a missing-side sentinel only if the worker did not set that side.
    limits = sorted(x for x in plan.areaLimits if x != 0)
    if len(limits) == 2 and limits[-1] == 9999 and 9999 not in bounds.values():
        limits.pop()
    if not (bounds or limits):
        return call
    if (
        call.name != "search_homes"
        or "search" not in plan.jobs
        or not isinstance(call.args, Search)
        or not bounds
        or sorted(bounds.values()) != limits
        or s["inputs"]["explicit_selection"]
    ):
        return None
    if len(limits) == 2:
        return call if bounds["minArea"] <= bounds["maxArea"] else None
    if budget.calls >= (5 if "route" in plan.jobs else 6) or budget.remaining() < 5:
        return None
    value = limits[0]
    text = supervisor.projection(s["inputs"], s["session"], "search", plan)["本轮"]
    try:
        verdict = await s["model"].assess_area(budget, text, value)
    except Unavailable:
        return None
    result = verdict.args
    if verdict.name != "verify_area" or not isinstance(result, AreaDecision):
        raise Denied()
    field = {("reject", "accept"): "minArea", ("accept", "reject"): "maxArea"}.get(
        (result.small, result.large)
    )
    if result.threshold != value or field is None or field in call.args.clear:
        return None
    confirmed = {field: value}
    if trace := current_run.get():
        trace.stages["areaReviewed"] = 1
        if bounds != confirmed:
            trace.stages["areaCorrected"] = 1
    other = {k: v for k, v in call.args.model_dump(exclude_unset=True).items() if k not in bounds}
    return Call(call.name, Search.model_validate({**other, **confirmed}), call.id)


async def verify_reselection(s, calls):
    """Check a changed one-card reference before the first read.

    An explicit click already has a server-checked binding. The model alone
    decides whether an unclicked follow-up means to switch to a different
    ordinal. A dissenting decision cannot silently redirect a request.
    """
    v, session, budget = s["inputs"], s["session"], s["budget"]
    previous = session.get("lastPosition")
    if (
        not session.get("natural")
        or not previous
        or v.get("explicit_selection")
        or session.get("outsideFocus")
        or "search" in calls
    ):
        return True
    for role, selected in calls.items():
        if selected.name not in {"inspect_home", "read_window"}:
            continue
        if selected.args.position == previous:
            continue
        if budget.calls >= 6 or budget.tools or budget.response_calls or budget.remaining() < 4:
            return False
        scope = {
            "可引用卡片数": len(v["displayed"]),
            "上轮对话": session.get("dialogue", [])[-2:],
            "最近核对的单套序号": previous,
            "本轮": tenant_span(v["text"]),
        }
        # No earlier proposal or card contents are given to this check.
        choice = await s["model"].choose(
            budget, role, supervisor.REFERENCE_CHECK, scope, sorted(choices(role)), retry=False
        )
        if choice.name != selected.name or choice.args.position != selected.args.position:
            return False
        if trace := current_run.get():
            trace.stages["referenceRechecked"] = 1
    return True


def _search_channel(roles):
    """No tool or index read before a valid tool proposal and its approval."""
    platform = live.get()
    if (
        "search" in roles
        and getattr(platform, "delegated", False) is True
        and getattr(graph.retriever.get(None), "cloud_only", False) is True
        and (rpc := getattr(platform, "rpc", None)) is not None
    ):
        return rpc.search_proposal()
    return nullcontext()


async def prepare(s):
    roles = s["plan"].jobs
    s["budget"].notify("正在核对所需工具和条件")
    async with _search_channel(roles):
        proposals = await parallel([propose(s, role) for role in roles])
    calls = dict(zip(roles, proposals, strict=True))
    for call in proposals:
        if call.name == "ask":
            return dict(result=supervisor.question(call.args.missing))
    if not await verify_reselection(s, calls):
        issue("reference_conflict")
        return dict(result=supervisor.question("reference"))
    try:
        if "search" in calls:
            confirmed = await check_range(s, calls["search"])
            if confirmed is None:
                issue("area_scope_conflict")
                return dict(result=clarify("", pending="area_bounds"))
            calls["search"] = confirmed
        scoped = await _reconcile({**s, "calls": calls}, calls.get("search"))
        return bind(scoped, scoped["calls"])
    except ClarificationRequired as exc:
        return dict(result=clarify(str(exc)))
    except (ValueError, OverflowError):
        return dict(result=clarify("请核对金额、日期、面积和其他条件的有效范围。"))


def bind(s, calls):
    v, session = s["inputs"], s["session"]
    out = dict(calls=calls, schedule=schedule(calls))
    homes = None
    if "search" in calls:
        if v["explicit_selection"]:
            return dict(result=supervisor.question("scope"))
        if session.get("natural"):
            direction = s["plan"].requiredFacing
            search_args = calls["search"].args
            facing = getattr(search_args, "facing", None)
            if direction == "clear":
                matched = isinstance(search_args, Search) and (
                    "facing" in search_args.clear
                    or "facing" in search_args.model_fields_set
                    and facing == "any"
                )
            else:
                matched = not direction or facing == direction
            if not matched:
                issue("orientation_conflict")
                return dict(result=clarify("", pending="orientation"))
            # Two separate model decisions must agree before restricting
            # inventory on the basis of a new, non-negotiable amenity.
            # No inspection of the tenant's wording or silent softening.
            restrictions = _amenities(calls["search"], "must")
            required = set(s["plan"].requiredAmenities)
            if restrictions != required:
                if trace := current_run.get():
                    # Log only the direction of disagreement, never the fields,
                    # proposals, prior dialogue or tenant text.
                    kind = (
                        "amenityPlanOmitted"
                        if "requiredAmenities" not in s["plan"].model_fields_set
                        else "amenityWorkerStricter"
                        if restrictions > required
                        else "amenityPlanStricter"
                        if required > restrictions
                        else "amenitySetsDiffer"
                    )
                    trace.stages[kind] = 1
                issue("amenity_conflict")
                return dict(result=clarify("", pending="amenities"))
        homes = housing(v, session, calls["search"], transit="route" in calls)
        out["prepared"] = homes
    names = {c.name for c in calls.values()}
    pair = []
    if not homes and "compare_homes" in names and "route" in calls and v.get("resumePair"):
        # Apply the restored scope to the whole invocation, including the
        # response ledger. The current search page remains unchanged.
        v = {
            **v,
            "displayed": v["resumePair"],
            "referenceScope": v["resumePair"],
            "explicit_selection": True,
        }
        out["inputs"] = v
    if not homes and not v["explicit_selection"] and (outside := session.get("outsideFocus")):
        if names & {"inspect_home", "compare_homes", "read_window"}:
            return dict(result=supervisor.question("reference"))
        if "route" in calls:
            # Position zero may continue a separately bound historical trip.
            trip = calls["route"].args
            prior = session.get("pendingRoute") or session.get("commute") or {}
            focus = prior.get("focus") or {}
            if trip.position or any(focus.get(k) != value for k, value in outside.items()):
                return dict(result=supervisor.question("reference"))
    if (
        not homes
        and session.get("natural")
        and not v.get("displayed")
        and names & {"inspect_home", "compare_homes", "read_window"}
    ):
        return dict(result=supervisor.question("reference"))
    if "compare_homes" in names and not homes:
        pair = select(v, calls["advisor"].args.positions)
        out["route_pair"] = pair
    if "inspect_home" in names and not homes:
        select(v, [calls["advisor"].args.position])
    if "read_window" in names:
        window = calls["booking"].args
        if window.day and date.fromisoformat(window.day).isoformat() != window.day:
            return dict(result=supervisor.question("time"))
        if not homes:
            select(v, [window.position])
    if "route" in calls:
        trip, cards = prepare_trip(
            v, session, calls["route"].args, homes, pair, "compare_homes" in names
        )
        if trip.get("clarify"):
            return dict(result=trip)
        out.update(route=trip, route_cards=cards)
    return out


async def run_task(s, task, done):
    v = s["inputs"]
    call = done["place"]["call"] if task.id == "transit" else s["calls"][task.role]
    data, ctx = {}, {}
    new = done["homes"]["units"] if "homes" in done else None
    if task.role == "search":
        data = s["prepared"]
    elif task.role == "advisor":
        cards = []
        if call.name == "compare_homes":
            cards = s.get("route_pair") or select(v, call.args.positions, new=new)
        if call.name == "inspect_home":
            cards = select(v, [call.args.position], new=new)
        data = dict(
            displayed=[search.public_unit(u) for u in cards],
            fresh=new is not None,
            features=getattr(call.args, "features", []),
        )
    elif task.role == "booking":
        if call.name == "read_my_status":
            data["read_status"] = s["session"]["read_status"]
        else:
            data["displayed"] = select(v, [call.args.position], new=new)
    elif task.role == "route":
        data, ctx = commute.worker(s, task, done)
    else:
        raise Denied()
    worker = Worker(task, s["model"], s["budget"], data, ctx, call)
    state = await AGENTS[task.role].ainvoke({"worker": worker}, config={"recursion_limit": 7})
    return state["result"]


async def parallel(operations):
    """asyncio.gather preserves input order. On failure, join all children before releasing the session."""
    work = [asyncio.create_task(op) for op in operations]
    try:
        return await asyncio.gather(*work)
    finally:
        for task in work:
            if not task.done():
                task.cancel()
        await asyncio.gather(*work, return_exceptions=True)


async def execute(s):
    done = {}
    pending = list(s["schedule"])
    while pending:
        ready = [t for t in pending if set(t.after) <= done.keys()]
        if not 1 <= len(ready) <= 2:
            raise Denied()
        try:
            results = await parallel([run_task(s, t, done) for t in ready])
        except ClarificationRequired as exc:
            if "homes" not in done:
                return dict(result=clarify(str(exc)))
            done["homes"]["gap"] = "not_enough_cards"
            if not s["budget"].settings.streaming:
                done["homes"]["answer"] += " 本批核验结果不足，无法对应指定卡片。"
            done["homes"]["partial"] = True
            break
        except Unavailable:
            if "homes" not in done or ready[0].role not in {"advisor", "booking"}:
                raise
            issue("agent_unavailable")
            done["homes"]["gap"] = "additional_read_unavailable"
            if not s["budget"].settings.streaming:
                done["homes"]["answer"] += " 后续核对暂不可用，保留已核验房源。"
            done["homes"]["partial"] = True
            break
        for task, result in zip(ready, results, strict=True):
            if result.get("clarify") or result.get("action") == "guidance":
                return dict(result=result)
            if task.id == "homes":
                result = search.finish(result, natural=s["budget"].settings.streaming)
                if result.get("action") == "guidance":
                    return dict(result=result)
            if task.id == "transit" and "homes" in done:
                done["homes"] = result
            done[task.id] = result
            pending.remove(task)
    final = await combine(s, done)
    return dict(result=final)


async def combine(s, done):
    """Merge receipts without granting additional capabilities."""
    base = done.get("homes") or done.get("transit")
    advice, visit = done.get("advice"), done.get("booking")
    if base and advice:
        if (
            advice.get("comparison")
            and "homes" not in done
            and (
                [u["unitId"] for u in advice["comparison"]]
                != [u["unitId"] for u in s["route_pair"]]
            )
        ):
            raise Denied()
        if not s["budget"].settings.streaming:
            base["answer"] += " " + advice["answer"]
        for key in (
            "comparison",
            "differences",
            "explained",
            "citations",
            "requestedFacts",
            "exclusive",
            "siteAdvice",
            "comparisonGoal",
            "weigh",
            "priority",
            "ruleTopic",
            "ruleFee",
        ):
            if key in advice:
                base[key] = advice[key]
        if "comparison" in advice:
            base["action"] = "search_compare" if "homes" in done else "compare"
    final = base or advice or visit
    if not final:
        raise Denied()
    if visit and final is not visit:
        if not s["budget"].settings.streaming:
            final["answer"] += " " + visit["answer"]
        for key in ("windowEvidence", "requestedDay", "readStatus"):
            if key in visit:
                final[key] = visit[key]
        if visit["action"].startswith("slots/"):
            final["visit"] = visit["displayed"][0]
        if visit.get("latest_booking"):
            final["latest_booking"] = visit["latest_booking"]
    if "homes" in done and ("transit" in done or advice or visit or final.get("laterReview")):
        await live.get().recheck(final["units"][:3], check_origins="transit" in done)
    return final


def finalize(s):
    result = dict(s["result"])
    if s.get("plan"):
        result["parser"] = "qwen"
    if s.get("plan") and s["plan"].maps == "declined":
        result["clearTrip"] = True
    if result.get("action", "").startswith("search"):
        from ..contracts import InventoryFilters

        f = InventoryFilters.model_validate(result["filters"])
        # A comparison changes the display action to search_compare, but
        # does not make a "more" read the start of a new search.
        continuing = result["action"] == "search_more" or (
            result["action"] == "search_compare"
            and (s.get("prepared") or {}).get("action") == "search_more"
        )
        if continuing:
            result["continuing"] = True
            result["seen_ids"] = list(s["inputs"]["seen_ids"])
        seen = set(s["inputs"]["seen_ids"]) if continuing else set()
        for u in result["units"]:
            if u["unitId"] in seen or not graph.matches(u, f):
                raise Denied()
            seen.add(u["unitId"])
    # All numbers, actions and evidence come from validated handlers.
    keys = {
        "action",
        "answer",
        "clarify",
        "partial",
        "parser",
        "filters",
        "units",
        "comparison",
        "explained",
        "displayed",
        "seen_ids",
        "continuing",
        "remaining",
        "citations",
        "visit",
        "clearTrip",
        "latest_booking",
        "differences",
        "pending",
        "preserveContext",
        "pendingAmount",
        "interests",
        "commuteState",
        "transient",
        "pendingRoute",
        "examinedIds",
        "routeCard",
        "requestedFacts",
        "exclusive",
        "siteAdvice",
        "comparisonGoal",
        "weigh",
        "priority",
        "ruleTopic",
        "ruleFee",
        "windowEvidence",
        "requestedDay",
        "readStatus",
        "exhausted",
        "gap",
        "routeGaps",
        "purpose",
        "notes",
        "limited_empty",
    }
    return dict(result={k: v for k, v in result.items() if k in keys})


def compile_supervisor():
    from .response import generate_response

    g = StateGraph(Parent)
    for name, fn in [
        ("plan", plan),
        ("prepare", prepare),
        ("delegate", execute),
        ("merge", finalize),
        ("generate_response", generate_response),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_conditional_edges(
        "plan", lambda s: "merge" if s.get("result") else "prepare", ["merge", "prepare"]
    )
    g.add_conditional_edges(
        "prepare", lambda s: "merge" if s.get("result") else "delegate", ["merge", "delegate"]
    )
    g.add_edge("delegate", "merge")
    g.add_conditional_edges(
        "merge",
        lambda s: "generate_response" if s["budget"].settings.streaming else END,
        ["generate_response", END],
    )
    return g.compile(name="supervisor", checkpointer=False)


supervisor_graph = compile_supervisor()
