"""Experimental paths. Not packaged in the deployment and not exposed to end users."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict

import yaml
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict

from backend import cloud, graph
from backend.budget import BudgetExceeded
from backend.telemetry import issue

SKILL = Path(__file__).parent / "skills" / "compare-rentals" / "SKILL.md"


class Comparison(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    lowerRent: str | None
    faster: str | None
    quietEvidence: str | None


class CommuteChoice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    fastest: str
    minutesSaved: int


def lesser(pair: list[dict], key: str):
    a, b = pair
    if a.get(key) is None or b.get(key) is None or a[key] == b[key]:
        return None
    return (a if a[key] < b[key] else b)["unitId"]


async def comparison_skill(state: graph.Turn):
    pair = state.get("comparison", [])[:2]
    if len(pair) < 2:
        return {}
    # Progressive disclosure. Only compare requests open the versioned instructions.
    _, frontmatter, body = SKILL.read_text("utf8").split("---", 2)
    metadata = yaml.safe_load(frontmatter)
    if metadata["name"] != SKILL.parent.name or not metadata["description"]:
        raise ValueError("invalid skill")
    data = [
        {
            "unitId": u["unitId"],
            "monthlyRentFen": u["monthlyRentFen"],
            "minutes": u.get("minutes"),
            "positiveQuiet": graph.quiet_evidence(u),
        }
        for u in pair
    ]
    quiet = [u["unitId"] for u in data if u["positiveQuiet"]]
    truth = Comparison(
        lowerRent=lesser(data, "monthlyRentFen"),
        faster=lesser(data, "minutes"),
        quietEvidence=quiet[0] if len(quiet) == 1 else None,
    )
    try:
        reply = await cloud.chat(
            [
                {"role": "system", "content": body.strip()},
                {"role": "user", "content": json.dumps(data)},
            ],
            kind="compare_skill",
            max_tokens=100,
        )
        value = Comparison.model_validate_json(reply["content"])
        if value != truth:
            raise ValueError("unsupported comparison")
    except BudgetExceeded:
        raise
    except (cloud.CloudError, TypeError, ValueError, KeyError):
        issue("skill_rejected")
        return {}
    facts = [
        f"{uid} {label}"
        for uid, label in [
            (value.lowerRent, "月租更低"),
            (value.faster, "通勤更短"),
            (value.quietEvidence, "有安静偏好的描述依据"),
        ]
        if uid
    ]
    return {"answer": state["answer"] + (" " + "，".join(facts) + "。" if facts else "")}


class RouteTask(TypedDict, total=False):
    filters: dict
    parser: str
    route_memo: dict
    verified: list[dict]
    note: str
    partial: bool


async def assess_routes(state: RouteTask):
    # Only verified public facts enter the route specialist's second decision.
    choices = [
        {k: u[k] for k in ("unitId", "minutes", "monthlyRentFen")}
        for u in state["verified"]
        if u.get("minutes") is not None
    ]
    if len(choices) < 2:
        return {}
    fastest = min(choices, key=lambda u: (u["minutes"], u["monthlyRentFen"], u["unitId"]))
    gap = max(u["minutes"] for u in choices) - fastest["minutes"]
    try:
        reply = await cloud.chat(
            [
                {
                    "role": "system",
                    "content": "你是通勤分析员。选时间最短的已核验单元，同分选更便宜的，再同分按编号升序。"
                    "只输出 JSON，fastest 是单元编号，minutesSaved 为比最慢单元节约的整数分钟。",
                },
                {"role": "user", "content": json.dumps(choices)},
            ],
            kind="route_specialist",
            max_tokens=80,
        )
        choice = CommuteChoice.model_validate_json(reply["content"])
        if choice.fastest != fastest["unitId"] or choice.minutesSaved != gap:
            raise ValueError("unsupported route")
    except BudgetExceeded:
        raise
    except (cloud.CloudError, ValueError, KeyError, TypeError):
        issue("specialist_rejected")
        return {}
    return {
        "note": state["note"]
        + f"本批 {choice.fastest} 通勤最短，比最慢一套少 {choice.minutesSaved} 分钟。"
    }


def build_route_specialist():
    specialist = StateGraph(RouteTask)
    specialist.add_node("call_route_tool", graph.commute)
    specialist.add_node("compare_journeys", assess_routes)
    specialist.add_edge(START, "call_route_tool")
    specialist.add_edge("call_route_tool", "compare_journeys")
    specialist.add_edge("compare_journeys", END)
    worker = specialist.compile(name="commute_analyst")

    async def delegate(state: graph.Turn):
        # No history, owner identity, credentials or selectable tools outside this scope.
        result = await worker.ainvoke(
            {
                "filters": state["filters"],
                "verified": state["verified"],
                "route_memo": state.get("route_memo", {}),
                "parser": state["parser"],
                "note": state.get("note", ""),
            }
        )
        return {k: result[k] for k in ("verified", "route_memo", "note", "partial")}

    return delegate


def make_workflow(variant: str, *, live: bool):
    if variant == "baseline":
        return graph.agent
    if not live:
        raise ValueError("Experimental paths require explicit --live authorization")
    if variant == "skills":
        return graph.compile_agent(compare_node=comparison_skill)
    if variant == "multi":
        return graph.compile_agent(route_node=build_route_specialist())
    raise ValueError("unknown variant")
