"""Strict supervised semantic search. Only reviewed attributes leave the query boundary."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from time import perf_counter

from fastapi import HTTPException

from ..agents.evidence import FEATURE, grade, label, negative_label
from ..agents.interests import INTERESTS
from ..cloud import CloudError
from ..proof_mode import references_active
from ..telemetry import current_run
from .documents import INDEX_VERSION
from .verified import withdrawn

MODES = {"ROOM": "分间", "WHOLE": "整租"}
CODES = {v: k for k, v in FEATURE.items() if v in INTERESTS}
VERSION = "approved-cloud-v1"


@dataclass(frozen=True)
class SemanticQuery:
    """Build both inputs from typed model arguments. Never tokenize a tenant sentence."""

    mode: str | None
    features: tuple[str, ...]
    area: bool
    south: bool

    @classmethod
    def from_filters(cls, descriptors, filters):
        if not isinstance(descriptors, (list, tuple)) or any(
            type(d) is not str or d not in INTERESTS for d in descriptors
        ):
            raise ValueError("Expected validated model dimensions")
        requested = {CODES[d] for d in descriptors if d in CODES}
        for field, enabled in (
            ("quiet", filters.quiet or filters.quietRequired),
            ("cat", filters.cat or filters.preferCat),
            ("bath", filters.bathroom or filters.preferBath),
            ("balcony", filters.balcony),
        ):
            if enabled:
                requested.add(field)
        return cls(
            filters.mode, tuple(sorted(requested)), "宽敞" in descriptors, filters.facing == "南"
        )

    def __post_init__(self):
        if (
            self.mode is not None
            and self.mode not in MODES
            or type(self.features) is not tuple
            or any(k not in FEATURE for k in self.features)
            or tuple(sorted(set(self.features))) != self.features
            or type(self.area) is not bool
            or type(self.south) is not bool
        ):
            raise ValueError("Invalid semantic dimensions")

    @property
    def text(self):
        preferences = [MODES[self.mode]] if self.mode else []
        preferences.extend(label(k) for k in self.features)
        if self.south:
            preferences.append("朝南")
        if self.area:
            preferences.append("面积宽敞")
        return "寻找可租房源" + ("，希望" + "、".join(preferences) if preferences else "")

    def passage(self, doc):
        unit = doc.original
        if (
            not references_active()
            or doc.deleted
            or doc.kind != "units"
            or unit.get("availability") != "AVAILABLE"
            or unit.get("unitId") != doc.uid
            or unit.get("revision") != doc.revision
            or unit.get("rentalMode") not in MODES
        ):
            raise ValueError("Unverified rerank document")
        info = [MODES[unit["rentalMode"]]] if self.mode else []
        for k in self.features:
            value = grade(unit, k)
            if value == "listed":
                info.append(label(k))
            elif value == "no":
                info.append(negative_label(k))
        if self.south and unit.get("facing") == "南":
            info.append("朝南")
        if self.area:
            area = unit.get("area")
            if type(area) in (int, float) and 1 <= area <= 9999 and round(area, 3) == area:
                info.append(f"{area:g}平方米")
        return "可租房源" + ("，" + "、".join(info) if info else "")


def _elapsed(start):
    return round(1000 * (perf_counter() - start), 3)


def _unavailable(trace, kind):
    trace["degraded"].append(kind)
    run = current_run.get(None)
    if run is not None:
        run.index(trace)
    raise HTTPException(503, "云端检索或核验未完成，请稍后重试。")


async def semantic_candidates(engine, platform, descriptors, filters, skip, target, matches):
    from .platform import criteria, platform_document

    if not references_active() or getattr(platform, "delegated", None) is not True:
        raise HTTPException(403, "云端检索需要有效的助手委托。")
    hard = criteria(filters)
    query = SemanticQuery.from_filters(descriptors, filters)
    clock = {}
    trace = dict(
        indexVersion=INDEX_VERSION,
        vectorBackend="skipped",
        keywordBackend="skipped",
        reranker="skipped",
        vectorIds=[],
        keywordIds=[],
        fusedIds=[],
        rankedIds=[],
        degraded=[],
        timingsMs=clock,
        removed=0,
        stale=0,
    )
    start = perf_counter()
    lower = max(1, hard["minRentFen"] or 0)
    upper = hard["maxRentFen"] if hard["maxRentFen"] is not None else 100_000_000
    if (
        lower > upper
        or (target and target in skip)
        or (filters.minArea and filters.maxArea and filters.minArea > filters.maxArea)
    ):
        clock["total"] = _elapsed(start)
        return dict(ids=[], trace=trace, proofs={}, note="")
    revisions = {}
    try:
        async with asyncio.timeout(3.6):
            hits, known = await engine._recall(
                query, hard, target, skip, trace, platform, (), revisions=revisions
            )
    except (CloudError, TimeoutError, ValueError, OSError) as exc:
        trace["vectorBackend"] = "unavailable"
        clock["vector"] = clock["total"] = _elapsed(start)
        reason = str(exc) if isinstance(exc, CloudError) else ""
        failure = (
            reason
            if reason
            in {
                "http_429",
                "http_503",
                "connect_error",
                "network_error",
                "index_unavailable",
                "key_missing",
                "invalid_vectors",
                "vector_queue",
                "cloud_disabled",
            }
            else "vector_unavailable"
        )
        engine._last_failure = dict(at=int(time.time()), reason=failure)
        if isinstance(exc, TimeoutError):
            trace.setdefault("timeoutStage", "vector")
        _unavailable(trace, failure)
    clock["vector"] = _elapsed(start)
    keys = {uid: key for key, uid, _ in hits}
    if (
        len(keys) != len(hits)
        or set(known) != set(keys)
        or set(revisions) != set(keys)
        or any(uid in skip or (target and target != uid) for uid in keys)
    ):
        _unavailable(trace, "invalid_vector_candidates")
    # An ANN window cannot establish the cheapest result over the whole catalog.
    if filters.order == "rent" and len(hits) >= 80:
        _unavailable(trace, "incomplete_price_window")

    stamp = perf_counter()
    docs, seen = {}, set()
    async for ids, checked in engine._batches(platform, list(keys), docs):
        if set(checked) != set(ids):
            _unavailable(trace, "incomplete_check")
        for uid in ids:
            row = checked[uid]
            if uid in seen or uid not in keys:
                _unavailable(trace, "incomplete_check")
            seen.add(uid)
            if withdrawn(uid, row):
                continue
            if not row or row.get("unitId") != uid or row.get("availability") != "AVAILABLE":
                _unavailable(trace, "incomplete_check")
            doc = platform_document(row)
            if doc.revision > revisions[uid]:
                # This offer changed while the public projection was catching up.
                # Exclude the stale hit before computing scores, retain current peers.
                trace["stale"] += 1
                continue
            if doc.revision != revisions[uid] or doc.key != keys[uid] or doc.key != known[uid]:
                _unavailable(trace, "stale_projection")
            if matches(row, filters):
                docs[uid] = doc
        if len(docs) >= 30 and filters.order != "rent":
            break
    clock["beforeRerankCheck"] = _elapsed(stamp)
    if len(seen) != len(keys) and (len(docs) < 30 or filters.order == "rent"):
        _unavailable(trace, "incomplete_check")
    if trace["stale"] and (not docs or filters.order == "rent"):
        _unavailable(trace, "stale_projection")
    if not docs and len(hits) == 80:
        _unavailable(trace, "incomplete_vector_window")
    trace["removed"] = len(seen) - len(docs)
    trace["vectorIds"] = eligible = [uid for uid in keys if uid in docs]
    if filters.order == "rent":
        eligible = sorted(eligible, key=lambda uid: docs[uid].original["monthlyRentFen"])
    fused = eligible[:30]
    trace["fusedIds"] = fused
    stamp = perf_counter()
    ranked = fused
    if len(fused) > 1:
        # Public ID order makes cache identity independent of ANN order. Scores are
        # always bound back to those IDs before applying a user's explicit sort.
        ordered = sorted(fused, key=int)
        try:
            async with asyncio.timeout(min(engine.timeout, 1.6)):
                scores = await engine._scores(
                    query, [docs[uid] for uid in ordered], trace, platform=platform
                )
            values = dict(zip(ordered, scores, strict=True))
            ranked = sorted(fused, key=lambda uid: -values[uid])
            trace["reranker"] = "cloud/qwen3-rerank"
        except (OSError, TimeoutError, ValueError, RuntimeError, TypeError, IndexError) as exc:
            if isinstance(exc, TimeoutError):
                trace["timeoutStage"] = "rerank"
            trace["reranker"] = "unavailable"
            clock["rerank"] = _elapsed(stamp)
            clock["total"] = _elapsed(start)
            _unavailable(trace, "rerank")
    if filters.order == "rent":
        ranked = sorted(ranked, key=lambda uid: docs[uid].original["monthlyRentFen"])
    trace["rankedIds"] = ranked
    clock["rerank"] = _elapsed(stamp)
    clock["total"] = _elapsed(start)
    proofs = {}
    for uid in ranked:
        row = docs[uid].original
        proofs[uid] = row["propertyId"], row["revision"], row["monthlyRentFen"]
    note = ""
    if trace["stale"]:
        trace["degraded"].append("stale_projection")
        note = "部分房源资料刚更新，已略过待核验房源。"
    return dict(ids=ranked, trace=trace, proofs=proofs, note=note)
