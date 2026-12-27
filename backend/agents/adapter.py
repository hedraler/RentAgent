"""Translate one supervised graph invocation to progress frames and exactly one application patch."""

from __future__ import annotations

import asyncio
import copy

from ..booking.platform import TERMINAL_OPERATION_NOTES, status_note
from ..messages import card
from ..telemetry import issue
from .contracts import unavailable
from .policy import TurnBudget, Unavailable
from .scheduler import supervisor_graph


def attach_references(inputs, snapshot, refs):
    """Join validated business IDs to their original immutable message, never to a client route."""
    if inputs.get("explicit_selection"):
        # The point selection is a one-turn scope. The next text-only turn
        # returns to the last displayed group, which may be a comparison.
        inputs["priorFocus"] = snapshot.get("focus", snapshot["units"][:3])
    if refs:
        inputs["sourceIds"] = {r.unitId: r.messageId for r in refs}
        original = {m["id"]: m for m in snapshot["messages"] if m["role"] == "assistant"}
        trips = [original[r.messageId].get("commute") for r in refs]
        if len(refs) == 1:
            inputs["refId"] = refs[0].messageId
        inputs["tripConflict"] = len(trips) == 2 and trips[0] != trips[1]
        inputs["selectedTrip"] = None if inputs["tripConflict"] else trips[0]
        return
    if inputs.get("explicit_selection"):
        # A fresh selection via the older displayedIds contract also wins.
        return
    mem = snapshot.get("assistantContext", {})
    pair = (mem.get("pendingRoute") or {}).get("pairRefs") or []
    if len(pair) != 2:
        return
    from fastapi import HTTPException

    restored = []
    for ref in pair:
        if ref.get("messageId"):
            u = card(snapshot, ref["messageId"], ref["unitId"])
        else:
            u = next((u for u in inputs["displayed"] if u["unitId"] == ref["unitId"]), None)
        if not u or any(ref.get(k) != u.get(k) for k in ("revision", "publicPlaceId")):
            raise HTTPException(409, "比较中的房源已变化，请重新选择。")
        restored.append(u)
    inputs.update(resumePair=restored, sourceIds={u["unitId"]: u["messageId"] for u in pair})


def session_context(snapshot, *, natural=False):
    op = snapshot.get("bookingOperation") or {}
    # The read-only capability captures only what's required for the original receipt.
    status = {k: snapshot.get(k) for k in ("booking",)}
    draft = snapshot.get("draft") or {}
    status.update(
        draft={k: draft.get(k) for k in ("unitId", "propertyId", "requestId", "name")}
        if draft
        else None,
        bookingOperation={k: op.get(k) for k in ("status", "requestId")},
    )
    if natural and draft:
        status["draft"]["expiresAt"] = draft.get("expiresAt")

    async def read_status():
        return await status_note(status, check_draft_expiry=natural)

    mem = snapshot.get("assistantContext", {})
    return dict(
        **(conversation(snapshot, mem) if natural else {}),
        draft=bool(snapshot.get("draft")),
        receipt=bool(snapshot.get("booking") or op),
        read_status=read_status,
        commute=mem.get("commute", {}),
        pendingKind=mem.get("pending", ""),
        pendingAmount=mem.get("pendingAmount"),
        interests=mem.get("interests", {}),
        pendingRoute=mem.get("pendingRoute", {}),
        version=snapshot["version"],
        listVersion=snapshot["listVersion"],
    )


def conversation(snapshot, mem):
    from .dialogue import prior_pair, recent

    op = snapshot.get("bookingOperation") or {}
    status = op.get("status")
    return dict(
        natural=True,
        dialogue=recent(snapshot),
        priorPair=prior_pair(snapshot),
        notes=mem.get("notes", {}),
        lastPosition=mem.get("lastPosition"),
        outsideFocus=mem.get("outsideFocus"),
        pairActive=snapshot.get("lastAction") in {"compare", "search_compare"},
        afterGuidance=snapshot.get("lastAction") == "guidance",
        afterDirections=snapshot.get("lastAction") == "directions",
        awaitingReceipt=status in {"SUBMITTING", "VERIFYING"},
        # Server-side only. The writer gets a fresh classification, never the deadline.
        draftExpiry=(snapshot.get("draft") or {}).get("expiresAt"),
        terminalOperation=status
        if not snapshot.get("draft") and status in TERMINAL_OPERATION_NOTES
        else None,
    )


def remember(view, result):
    # Unavailability is not an answer to an earlier clarification. Preserve
    # the original structured question, never the user's failed reply.
    if result.get("preserveContext") and result["action"] == "guidance":
        if result.get("clearTrip"):
            existing = view.get("assistantContext", {})
            existing.pop("commute", None)
            existing.pop("pendingRoute", None)
        return
    before = view.get("assistantContext", {})
    ctx = {"schema": 1}
    if result.get("notes", before.get("notes")):
        ctx["notes"] = result.get("notes", before.get("notes"))
    if result.get("lastPosition"):
        ctx["lastPosition"] = result["lastPosition"]
    elif "lastPosition" in result and not (
        result.get("comparison") or result["action"].startswith("search")
    ):
        from .dialogue import single_card

        if chosen := single_card(result):
            # Never reinterpret an old card as an ordinal in a different list.
            ctx["outsideFocus"] = {
                k: chosen.get(k) for k in ("unitId", "revision", "publicPlaceId")
            }
        elif before.get("outsideFocus"):
            ctx["outsideFocus"] = before["outsideFocus"]
    elif (
        "lastPosition" not in result
        and result["action"] == "guidance"
        and before.get("lastPosition")
    ):
        ctx["lastPosition"] = before["lastPosition"]
    if result.get("pending"):
        ctx["pending"] = result["pending"]
    if result.get("pendingAmount"):
        ctx["pendingAmount"] = result["pendingAmount"]
    if result.get("pendingRoute"):
        ctx["pendingRoute"] = result["pendingRoute"]
    interests = (
        result.get("interests")
        if result["action"].startswith("search")
        else before.get("interests")
    ) or {}
    if interests.get("rank") or interests.get("must"):
        ctx["interests"] = interests
    if result.get("commuteState"):
        ctx["commute"] = result["commuteState"]
    elif (
        not result.get("clearTrip")
        and not result["action"].startswith("search")
        and "commute" in before
    ):
        ctx["commute"] = before["commute"]
    if len(ctx) > 1:
        view["assistantContext"] = ctx
    else:
        view.pop("assistantContext", None)


async def updates(inputs, snapshot, model, settings, deadline, *, stop=None):
    queue = asyncio.Queue()
    budget = TurnBudget(settings, deadline, queue.put_nowait)

    async def execute():
        try:
            v = await supervisor_graph.ainvoke(
                dict(
                    inputs=copy.deepcopy(inputs),
                    session=session_context(snapshot, natural=settings.streaming),
                    budget=budget,
                    model=model,
                )
            )
            return v["result"]
        except Unavailable:
            issue("workflow_unavailable")
            return {**unavailable(), **({"responseMode": "degraded"} if settings.streaming else {})}
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(execute())

    async def cancel_when_stopped():
        await stop.wait()
        task.cancel()

    watcher = asyncio.create_task(cancel_when_stopped()) if stop is not None else None
    try:
        while (name := await queue.get()) is not None:
            yield name if isinstance(name, dict) else {"progress": name}
        if stop is not None and stop.is_set():
            from fastapi import HTTPException

            raise HTTPException(409, "已停止生成。")
        yield {"final": await task}
    finally:
        if watcher:
            watcher.cancel()
        if not task.done():
            task.cancel()
        import anyio

        with anyio.CancelScope(shield=True):
            await asyncio.gather(task, *([watcher] if watcher else []), return_exceptions=True)
