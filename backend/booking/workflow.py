"""One LangGraph thread per draft. Only the approval boundary survives a request."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Interrupt, interrupt


class Approval(TypedDict, total=False):
    draftId: str
    requestId: str
    draftVersion: int
    approved: bool
    receipt: dict


def _approve(state: Approval):
    # This node starts over on resume. Never touch the provider here.
    decision = interrupt({"draftId": state["draftId"], "draftVersion": state["draftVersion"]})
    return {"approved": decision is True}


def _graph(saver, submit=None):
    def create(state: Approval):
        if not state.get("approved") or submit is None:
            raise ValueError("缺少有效确认。")
        return {"receipt": submit()}

    graph = StateGraph(Approval)
    graph.add_node("approve", _approve)
    graph.add_node("submit", create)
    graph.add_edge(START, "approve")
    graph.add_conditional_edges("approve", lambda state: "submit" if state["approved"] else END)
    graph.add_edge("submit", END)
    return graph.compile(checkpointer=saver)


def _config(draft):
    return {"configurable": {"thread_id": draft["draftId"], "checkpoint_ns": ""}}


def _state(draft):
    return {key: draft[key] for key in ("draftId", "requestId", "draftVersion")}


def pause(draft: dict) -> str:
    """Export the public checkpoint tuple, including the interrupt's task write.

    Scratch storage belongs to this invocation only. JSON avoids arbitrary object
    deserialization. No confirmation token, identity, or conversation enters the graph.
    """
    saver = InMemorySaver()
    config = _config(draft)
    _graph(saver).invoke(_state(draft), config, durability="sync")
    saved = saver.get_tuple(config)
    [(task_id, channel, [waiting])] = saved.pending_writes
    if channel != "__interrupt__" or not isinstance(waiting, Interrupt):
        raise ValueError("预约流程未暂停。")
    return json.dumps(
        {
            "checkpoint": saved.checkpoint,
            "metadata": saved.metadata,
            "task": task_id,
            "interrupt": {"value": waiting.value, "id": waiting.id},
        }
    )


def resume(raw: str, draft: dict, submit: Callable[[], dict] | None = None):
    data = json.loads(raw)
    saver = InMemorySaver()
    config = _config(draft)
    checkpoint = data["checkpoint"]
    saved = saver.put(config, checkpoint, data["metadata"], checkpoint["channel_versions"])
    waiting = Interrupt(**data["interrupt"])
    saver.put_writes(saved, [("__interrupt__", [waiting])], data["task"])
    graph = _graph(saver, submit)
    state = graph.get_state(config)
    if (
        state.next != ("approve",)
        or state.values != _state(draft)
        or state.interrupts != (waiting,)
        or waiting.value != {"draftId": draft["draftId"], "draftVersion": draft["draftVersion"]}
    ):
        raise ValueError("预约检查点不匹配。")
    result = graph.invoke(Command(resume=submit is not None), config, durability="sync")
    if submit is not None:
        return result["receipt"]
