"""Only the parent sees the request snapshot. Child graphs receive task-specific projections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .model import SCHEMAS, Call, Qwen, choices
from .policy import ACTIONS, LABELS, Denied, TurnBudget


@dataclass(frozen=True)
class Task:
    id: str
    role: str
    goal: str
    after: tuple[str, ...] = ()


def schedule(calls):
    """Create only structural edges between the tools selected by the models."""
    chain = []
    if "search" in calls:
        chain.append(Task("homes", "search", calls["search"].name))
    if "route" in calls:
        chain.append(Task("place", "route", calls["route"].name))
        chain.append(Task("transit", "route", "estimate_commute", tuple(t.id for t in chain)))
    for key, role in (("advice", "advisor"), ("booking", "booking")):
        if role in calls:
            chain.append(Task(key, role, calls[role].name, tuple(t.id for t in chain)))
    if not chain:
        raise Denied()
    return tuple(chain)


@dataclass
class Worker:
    task: Task
    model: Qwen
    budget: TurnBudget
    data: dict
    projection: dict
    call: Call | None = None

    async def decide(self, prompt, names, *, after=None):
        if not self.budget.settings.allows(self.task.role):
            raise Denied()
        reply = await self.model.choose(
            self.budget, self.task.role, prompt, self.projection, names, after=after
        )
        if reply.name not in names or not isinstance(reply.args, SCHEMAS[reply.name]):
            raise Denied()
        return reply

    async def read(self, name, fn, *, batch=0):
        return await self.budget.read(self.task.role, name, fn, batch=batch)

    async def review(self, call, facts, instruction, choices):
        reply = await self.decide(instruction, ["review"], after=(call, facts))
        value = reply.args.decision
        if value not in choices:
            raise Denied()
        return value


class State(TypedDict, total=False):
    worker: Worker
    call: Call
    result: dict
    facts: dict
    decision: str
    batch: int


def child_graph(role, invoke, review=None):
    """Two phases let the parent check all proposals before the first business read.
    Each invocation receives one role projection, never the whole parent state.
    """

    async def decide(s):
        w = s["worker"]
        if w.task.role != role or not w.budget.settings.allows(role):
            raise Denied()
        if w.call is None:
            from .supervisor import FOLLOW, PROMPTS, STREAM_ADVISOR

            instruction = PROMPTS[role]
            if w.budget.settings.streaming:
                instruction = (STREAM_ADVISOR if role == "advisor" else instruction) + FOLLOW[role]
            selection = await w.decide(instruction, sorted(choices(role)))
            return {"call": selection, "decision": "proposed"}
        if w.call.name != w.task.goal or w.call.name not in ACTIONS[role]:
            raise Denied()
        w.budget.notify(LABELS[role])
        return {"call": w.call, "decision": "authorized"}

    def branch(s):
        return "invoke" if s["decision"] == "authorized" else END

    def next_node(s):
        return "review" if s.get("facts") and s.get("batch", 0) == 0 else END

    graph = StateGraph(State)
    graph.add_node("decide", decide)
    graph.add_node("invoke", invoke)
    if review:
        graph.add_node("review", review)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", branch, ["invoke", END])
    if not review:
        graph.add_edge("invoke", END)
        return graph.compile(name=role, checkpointer=False)
    graph.add_conditional_edges("invoke", next_node, ["review", END])
    graph.add_conditional_edges(
        "review",
        lambda s: "invoke" if s.get("decision") == "next_batch" and s.get("batch") == 1 else END,
        ["invoke", END],
    )
    return graph.compile(name=role, checkpointer=False)


def clarify(message, **extra):
    return dict(action="guidance", answer=message, clarify=True, **extra)


def unavailable(message="本轮暂时无法完成核验，原有条件和列表已保留，请稍后重试。"):
    return dict(action="guidance", answer=message, partial=True, preserveContext=True)
