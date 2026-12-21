"""Platform retrieval. Public catalog only, two independent recalls, then authoritative filtering."""

from __future__ import annotations

import asyncio
import math
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import HTTPException

from ..budget import BudgetExceeded, CloudError
from .documents import INDEX_VERSION, document
from .index import DIM, MODEL
from .rank import rrf
from .remote import RemoteVectors
from .standalone import chunks


def _vector_errors():
    """Import the optional Standalone driver only on the vector error path."""
    base = (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, IndexError)
    try:
        from grpc import RpcError
        from pymilvus.exceptions import MilvusException
    except ImportError:
        return base
    return (*base, RpcError, MilvusException)


def criteria(f):
    return {
        "city": f.city,
        "district": f.district,
        "rentalMode": f.mode,
        "minRentFen": None if f.minimum is None else f.minimum * 100 + int(f.minimumExclusive),
        "maxRentFen": None if f.budget is None else f.budget * 100 - int(f.budgetExclusive),
        "sort": "rentAsc" if f.order == "rent" else "relevance",
    }


def search_terms(text, f):
    """Map intent to fixed public descriptors. Never forward a raw utterance or personal details."""
    words = []
    for label, condition in [
        ("整租", f.mode == "WHOLE"),
        ("分间", f.mode == "ROOM"),
        ("安静", f.quiet or f.quietRequired),
        ("允许养猫", f.cat or f.preferCat),
        ("独卫", f.bathroom or f.preferBath),
        ("阳台", f.balcony or "阳台" in text),
        ("地铁", "地铁" in text),
        ("采光", any(k in text for k in ("采光", "明亮", "向阳", "阳光"))),
        ("朝南", f.facing == "南" or "朝南" in text),
        ("绿地", "绿地" in text),
        ("通勤", "通勤" in text),
        ("书桌", "书桌" in text),
        ("客厅", "客厅" in text),
        ("电梯", "电梯" in text),
        ("开间", "开间" in text),
    ]:
        if condition:
            words.append(label)
    return " ".join(words) or "可租房源"


def ms(start):
    return round((perf_counter() - start) * 1000, 3)


class PlatformRetriever:
    """Per-process, shared reader. The separate projection writer alone can trigger document embedding."""

    def __init__(
        self, projection, *, embedder, ranker, timeout=12, backend="milvus", concurrency=4,
        pgvector_percent=100,
    ):
        if backend not in {"milvus", "shadow", "pgvector", "off"} or not 1 <= concurrency <= 32:
            raise ValueError("Unsupported platform vector configuration")
        if (type(pgvector_percent) is not int or pgvector_percent not in (5, 25, 100)
                or pgvector_percent != 100 and (backend != "pgvector" or projection is None)):
            raise ValueError("A partial pgvector rollout requires a Milvus control projection")
        self.pgvector_percent = pgvector_percent
        self.backend = backend
        self._remote = RemoteVectors() if backend in {"pgvector", "shadow"} else None
        self._active_readers = {}
        self._slots = asyncio.Semaphore(concurrency)
        self.projection = projection
        self.embedder = embedder
        self.ranker = ranker
        self.timeout = timeout
        self._backend = None
        self._lock = asyncio.Lock()

    def _uses_pgvector(self, platform):
        if self.backend != "pgvector":
            return False
        if self.pgvector_percent == 100:
            return True
        bucket = getattr(platform, "vector_bucket", None)
        if not platform.delegated or type(bucket) is not int or not 0 <= bucket < 100:
            raise HTTPException(403, "未能确认向量检索分组。")
        return bucket < self.pgvector_percent

    async def regions_for(self, platform):
        if self._uses_pgvector(platform):
            return await self._remote.regions(platform)
        if self.projection is None:
            return {}
        return await asyncio.to_thread(self.projection.regions)

    def regions(self):
        return self.projection.regions() if self.projection else {}

    async def close(self):
        async with self._lock:
            if self._backend:
                await asyncio.to_thread(self._backend.close)
                self._backend = None

    def info(self):
        if self.backend in {"pgvector", "off"}:
            ctx = self._remote.current() if self._remote else None
            result = dict(
                source="enjoyrent", refresh="enjoy-search", engine=self.backend,
                collection=str(ctx["generation"]) if ctx else None,
                dimension=DIM, model=MODEL, rerank="qwen3-rerank" if self.ranker else "off",
                keyword="enjoy-search/elasticsearch", ready=bool(ctx),
            )
            if self.backend == "pgvector":
                result["pgvectorPercent"] = self.pgvector_percent
                if self.pgvector_percent < 100:
                    result["controlReady"] = bool(self.projection.active())
            return result
        generation = self.projection.active()
        return dict(
            source="enjoyrent",
            refresh="explicit-incremental",
            engine="milvus-standalone",
            collection=self.projection.backend(generation).name("units") if generation else None,
            dimension=self.projection.dim,
            model=self.projection.model,
            rerank="qwen3-rerank" if self.ranker else "off",
            keyword="enjoy-search/elasticsearch",
            ready=bool(generation),
        )

    @asynccontextmanager
    async def _milvus(self, trace):
        try:
            async with self._lock:
                generation = await asyncio.to_thread(self.projection.active)
                if not generation:
                    raise CloudError("index_unavailable")
                ix = self.projection.backend(generation)
                trace["collection"] = ix.name("units")
                if not self._backend or self._backend.profile != ix.profile:
                    await asyncio.wait_for(asyncio.to_thread(ix.ensure, "units"), 9)
                    prior, self._backend = self._backend, ix
                    if prior and not self._active_readers.get(id(prior)):
                        await asyncio.to_thread(prior.close)
                ix = self._backend
                self._active_readers[id(ix)] = self._active_readers.get(id(ix), 0) + 1
        except (BudgetExceeded, CloudError):
            raise
        except _vector_errors():
            raise CloudError("milvus_unavailable") from None
        try:
            try:
                await asyncio.wait_for(asyncio.to_thread(ix.client.get_server_version, timeout=3), 4)
            except _vector_errors():
                raise CloudError("milvus_unavailable") from None
            yield ix
        finally:
            async with self._lock:
                self._active_readers[id(ix)] -= 1
                if not self._active_readers[id(ix)]:
                    self._active_readers.pop(id(ix))
                    if self._backend is not ix:
                        await asyncio.to_thread(ix.close)

    async def _embed(self, query, trace):
        if not self.embedder:
            raise CloudError("cloud_gate_closed")
        start = perf_counter()
        vectors = await asyncio.wait_for(self.embedder.embed([query], kind="query"), self.timeout)
        trace["timingsMs"]["queryEmbedding"] = ms(start)
        if len(vectors) != 1:
            raise CloudError("invalid_vectors")
        return vectors[0]

    async def _recall(self, query, hard, target, skip, trace, platform, keyword_ids):
        if self.backend == "off":
            raise CloudError("cloud_gate_closed")
        try:
            await asyncio.wait_for(self._slots.acquire(), 0.3)
        except TimeoutError:
            raise CloudError("index_unavailable") from None
        try:
            if self._uses_pgvector(platform):
                if len(skip) > 500:
                    raise CloudError("index_unavailable")
                context = await self._remote.context(platform)
                vector = await self._embed(query, trace)
                start = perf_counter()
                (hits, keys), generation = await self._remote.recall(
                    platform, context, vector, hard, target, skip, keyword_ids
                )
                trace["timingsMs"]["pgvector"] = ms(start)
                trace["collection"] = str(generation)
                trace["vectorBackend"] = "pgvector/" + MODEL
                return hits, keys

            async with self._milvus(trace) as ix:
                vector = await self._embed(query, trace)
                start = perf_counter()
                try:
                    hits = await asyncio.wait_for(
                        asyncio.to_thread(ix.recall, vector, hard, target, skip), 9
                    )
                except BudgetExceeded:
                    raise
                except _vector_errors():
                    raise CloudError("milvus_unavailable") from None
                trace["timingsMs"]["milvus"] = ms(start)
                trace["vectorBackend"] = "milvus-standalone/" + self.projection.model
                ids = list(dict.fromkeys([uid for _, uid, _ in hits] + list(keyword_ids)))
                keys = await asyncio.to_thread(self.projection.keys, trace["collection"], ids)
            if self.backend == "shadow":
                start = perf_counter()
                try:
                    context = await self._remote.context(platform)
                    (parallel, _), generation = await self._remote.recall(
                        platform, context, vector, hard, target, skip, keyword_ids
                    )
                    reference = {key for key, _, _ in hits}
                    observed = {key for key, _, _ in parallel}
                    trace["shadow"] = dict(
                        generation=generation, reference=len(reference), observed=len(observed),
                        intersection=len(reference & observed),
                    )
                except BudgetExceeded:
                    raise
                except (CloudError, ValueError, TimeoutError, OSError):
                    trace["shadow"] = {"unavailable": True}
                trace["timingsMs"]["pgvectorShadow"] = ms(start)
            return hits, keys
        finally:
            self._slots.release()

    async def candidates(self, platform, text, filters, skip, target, matches):
        start = perf_counter()
        query = search_terms(text, filters)
        hard = criteria(filters)
        timings = {}
        issues = []
        trace = dict(
            indexVersion=INDEX_VERSION,
            vectorIds=[],
            keywordIds=[],
            fusedIds=[],
            rankedIds=[],
            vectorBackend="skipped",
            keywordBackend="enjoy-search/elasticsearch",
            reranker="skipped",
            degraded=issues,
            timingsMs=timings,
        )
        lower = max(1, hard["minRentFen"] or 0)
        upper = hard["maxRentFen"] if hard["maxRentFen"] is not None else 100_000_000
        if (lower > upper or (target and target in skip)
                or (filters.minArea and filters.maxArea and filters.minArea > filters.maxArea)):
            trace["keywordBackend"] = "skipped"
            return dict(ids=[], trace=trace, note="")
        es = await platform.candidates(query, hard)
        timings["keyword"] = ms(start)
        trace["esReturned"] = len(es)

        def wanted(uid):
            return uid not in skip and (not target or uid == target)

        by_id = {str(r["unitId"]): r for r in es if wanted(str(r["unitId"]))}
        trace["keywordIds"] = [uid for uid, r in by_id.items() if r["score"] > 0]
        trace["keywordMatches"] = len(trace["keywordIds"])
        stamp = perf_counter()
        notes = []
        planned_restriction = False
        hits, known = [], {}
        try:
            hits, known = await self._recall(query, hard, target, skip, trace, platform, list(by_id))
        except BudgetExceeded:
            raise
        except (CloudError, TimeoutError, ValueError, OSError) as exc:
            trace["vectorBackend"] = "unavailable"
            why = str(exc) if isinstance(exc, CloudError) else ""
            if why in {"milvus_unavailable", "index_unavailable"}:
                issues.append("vector_store")
                notes.append("向量索引暂不可用，本次仅按平台搜索结果筛选。")
            else:
                issues.append("query_embedding")
                if why in {"unreviewed_input", "cloud_gate_closed", "grant_already_used"}:
                    planned_restriction = True
                    notes.append("本次未启用计费检索，仅依据平台关键词与筛选条件展示。")
                else:
                    notes.append("云端向量检索未完成，本次仅按平台搜索结果筛选。")
        timings["vector"] = ms(stamp)
        stamp = perf_counter()
        vector_keys = {uid: key for key, uid, _ in hits if wanted(uid)}
        candidates = rrf(list(vector_keys), trace["keywordIds"])
        # Zero-score ES hits are hard-filter candidates, never counted as keyword matches.
        pool = list(
            dict.fromkeys(
                (list(by_id) if filters.order == "rent" else []) + candidates + list(by_id)
            )
        )
        timings["fusion"] = ms(stamp)
        stamp = perf_counter()
        units = {}
        vector_ids = []
        stale = 0
        rejected = 0
        # Visibility is checked before reranking, then checked again by the graph before rendering.
        for batch in chunks(pool, 20):
            fresh = await platform.check(batch)
            for uid in batch:
                row = fresh.get(uid)
                if not row or row["availability"] != "AVAILABLE" or not matches(row, filters):
                    rejected += 1
                    continue
                doc = document(row)
                ok = known.get(uid) == doc.key
                if uid in vector_keys:
                    if ok and doc.key == vector_keys[uid]:
                        vector_ids.append(uid)
                    else:
                        stale += 1
                r = by_id.get(uid)
                es_current = (
                    r
                    and r["version"] == row["revision"]
                    and r["monthlyRentFen"] == row["monthlyRentFen"]
                    and str(r["propertyId"]) == row["propertyId"]
                )
                if es_current or uid in vector_ids:
                    units[uid] = row
                else:
                    rejected += 1
            if len(units) >= 30:
                break
        timings["beforeRerankCheck"] = ms(stamp)
        trace.update(
            removed=rejected,
            stale=stale,
            vectorIds=[uid for uid in vector_keys if uid in vector_ids],
            keywordIds=[
                uid
                for uid in trace["keywordIds"]
                if uid in units
                and by_id[uid]["version"] == units[uid]["revision"]
                and by_id[uid]["monthlyRentFen"] == units[uid]["monthlyRentFen"]
                and str(by_id[uid]["propertyId"]) == units[uid]["propertyId"]
            ],
        )
        fused = rrf(trace["vectorIds"], trace["keywordIds"])
        fused = list(dict.fromkeys(fused + list(units)))[:30]
        if filters.order == "rent":
            fused = sorted(units, key=lambda uid: (units[uid]["monthlyRentFen"], int(uid)))[:30]
        trace["fusedIds"] = fused
        timings["hybrid"] = ms(start)
        stamp = perf_counter()
        ranked = fused
        if not issues and fused:
            current = [uid for uid in fused if known.get(uid) == document(units[uid]).key]
            if len(current) != len(fused):
                notes.append("部分房源资料刚更新，仅依据平台当前公开信息展示。")
                issues.append("stale_projection")
            if filters.order == "rent":
                trace["reranker"] = "price_order"
            elif len(current) > 1 and self.ranker:
                try:
                    # A deterministic provider input can be reviewed by exact hash before retrieval.
                    ordered = sorted(current, key=int)
                    order = await asyncio.wait_for(
                        self.ranker.rerank(query, [document(units[uid]).text for uid in ordered]),
                        self.timeout,
                    )
                    if sorted(pos for pos, _ in order) != list(range(len(current))) or not all(
                        math.isfinite(v) for _, v in order
                    ):
                        raise ValueError("invalid rerank response")
                    scores = {ordered[pos]: score for pos, score in order}
                    ranked = sorted(current, key=lambda uid: -scores[uid]) + [
                        uid for uid in fused if uid not in current
                    ]
                    trace["reranker"] = "cloud/qwen3-rerank"
                except BudgetExceeded:
                    raise
                except (OSError, TimeoutError, ValueError, RuntimeError, TypeError, IndexError):
                    trace["reranker"] = "unavailable"
                    issues.append("rerank")
                    notes.append("云端重排暂不可用，本次保留召回顺序。")
            elif len(current) > 1:
                trace["reranker"] = "disabled"
                issues.append("rerank_disabled")
                notes.append("本次未启用云端重排。")
        if filters.order == "rent":
            ranked = sorted(fused, key=lambda uid: (units[uid]["monthlyRentFen"], int(uid)))
        trace["rankedIds"] = ranked
        timings["rerank"] = ms(stamp)
        timings["total"] = ms(start)
        # A planned no-charge search can report an empty page only after ES completed
        # and every candidate was checked. Outages and truncated results remain errors.
        limited_empty = not ranked and planned_restriction and len(es) < 200
        if not ranked and notes and not limited_empty:
            raise HTTPException(503, "检索服务暂不可用，请稍后重试。")
        return {
            "ids": ranked,
            "trace": trace,
            "note": "".join(notes),
            "limited_empty": limited_empty,
        }
