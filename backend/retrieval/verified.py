"""Complete, bounded catalog reads for reference-based housing searches.

Inputs are typed filters, server-owned IDs and reviewed listing attributes. Neither
the conversation nor listing copy participates in retrieval or scoring.
"""

from __future__ import annotations

from time import perf_counter

from fastapi import HTTPException

from ..proof_mode import references_active

LIMIT = 200


def _elapsed(start):
    return round(1000 * (perf_counter() - start), 3)


def _proof(row):
    return row["propertyId"], row["revision"], row["monthlyRentFen"]


def _require_references():
    if not references_active():
        raise ValueError("Catalog search requires reviewed evidence references")


def select_verified(inventory, filters, skip, target, matches, priority, *, start, timings):
    """Rank the full eligible set, before the graph's limited display checks."""
    _require_references()
    stamp = perf_counter()
    selected = [
        uid
        for uid, row in inventory.items()
        if uid not in skip
        and (target is None or uid == target)
        and row.get("unitId") == uid
        and matches(row, filters)
    ]
    # The index score, result order and text are deliberately irrelevant.
    # Resolve ties reproducibly even when ES shards or check batches change order.
    selected.sort(key=int)
    if filters.order == "rent":
        selected.sort(key=lambda uid: inventory[uid]["monthlyRentFen"])
    if priority is not None:
        selected.sort(key=lambda uid: priority(inventory[uid]))
    timings["rerank"] = _elapsed(stamp)
    timings["total"] = _elapsed(start)
    trace = dict(
        indexVersion="reviewed-catalog-v1",
        vectorBackend="skipped",
        keywordBackend="skipped",
        reranker="reviewed_fields",
        vectorIds=[],
        keywordIds=[],
        fusedIds=[],
        rankedIds=selected,
        degraded=[],
        timingsMs=timings,
        removed=len(inventory) - len(selected),
        stale=0,
    )
    return dict(
        ids=selected,
        proofs={uid: _proof(inventory[uid]) for uid in selected},
        trace=trace,
        note="",
    )


def withdrawn(uid, row):
    """Only a typed, ID-bound negative status is a definitive exclusion.

    EnjoyRent.check normalizes rented or offline units to just these two fields.
    An omitted, malformed or stale response still fails the entire read.
    """
    return (
        isinstance(row, dict)
        and row.keys() == {"unitId", "availability"}
        and row["unitId"] == uid
        and row["availability"] in ("RENTED", "OFFLINE")
    )


async def read_catalog(platform, hard, batches):
    """No keyword search, vector requests, fallback reads or cross-tenant result cache."""
    _require_references()
    if getattr(platform, "delegated", False) is not True:
        raise HTTPException(403, "需要助手查询委托。")
    start = perf_counter()
    hits = await platform.candidates("", hard, limit=LIMIT)
    timings = {"catalog": _elapsed(start)}
    # The service returns no total count. At the limit, even a globally
    # cheapest match is unprovable once preferences and hard filters interact.
    if len(hits) >= LIMIT:
        raise HTTPException(503, "候选达到核验上限，请缩小查询范围。")
    expected = {
        str(h["unitId"]): (str(h["propertyId"]), h["version"], h["monthlyRentFen"]) for h in hits
    }
    if len(expected) != len(hits):
        raise HTTPException(503, "候选信息不一致，请重新查询。")
    inventory = {}
    removed = set()
    stamp = perf_counter()
    async for ids, checked in batches(platform, list(expected), inventory):
        if set(checked) != set(ids):
            raise HTTPException(503, "候选核验不完整，请重新查询。")
        for uid in ids:
            row = checked[uid]
            if uid in inventory or uid in removed or uid not in expected:
                raise HTTPException(503, "候选核验不完整，请重新查询。")
            if withdrawn(uid, row):
                removed.add(uid)
                continue
            if (
                not row
                or row.get("unitId") != uid
                or row.get("availability") != "AVAILABLE"
                or _proof(row) != expected[uid]
            ):
                raise HTTPException(503, "候选房源信息已变化，请重新查询。")
            inventory[uid] = row
    if inventory.keys() | removed != expected.keys():
        raise HTTPException(503, "候选核验不完整，请重新查询。")
    timings["beforeRerankCheck"] = _elapsed(stamp)
    return inventory, timings, len(removed)


async def catalog_candidates(platform, hard, batches, filters, skip, target, matches, priority):
    start = perf_counter()
    _require_references()
    if getattr(platform, "delegated", False) is not True:
        raise HTTPException(403, "需要助手查询委托。")
    lower = max(1, hard["minRentFen"] or 0)
    upper = hard["maxRentFen"] if hard["maxRentFen"] is not None else 100_000_000
    if (
        lower > upper
        or (target and target in skip)
        or (filters.minArea and filters.maxArea and filters.minArea > filters.maxArea)
    ):
        inventory, timings, removed = {}, {}, 0
    else:
        inventory, timings, removed = await read_catalog(platform, hard, batches)
    result = select_verified(
        inventory,
        filters,
        skip,
        target,
        matches,
        priority,
        start=start,
        timings=timings,
    )
    result["trace"]["esReturned"] = len(inventory) + removed
    result["trace"]["removed"] += removed
    return result
