"""Platform retrieval. Public catalog only, two independent recalls, then authoritative filtering."""

from __future__ import annotations

import asyncio
import math
import os
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import HTTPException

from ..cloud import CloudError, fingerprint
from .documents import INDEX_VERSION, document
from .index import DIM, MODEL
from .public_rank import RANK_VERSION, public_terms, rank_documents
from .rank import rrf
from .remote import RemoteVectors
from .semantic import VERSION, SemanticQuery, semantic_candidates
from .standalone import chunks
from .verified import catalog_candidates, read_catalog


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


def search_terms(descriptors, f):
    """Compile public catalog terms from validated dimensions, never a tenant sentence."""
    allowed = ("书桌","采光","地铁","宽敞","客厅","阳台","绿地","电梯")
    labels = set(descriptors) if isinstance(descriptors, (tuple,list)) else set()
    flags = [
        ("整租", f.mode=="WHOLE"), ("分间", f.mode=="ROOM"),
        ("安静",f.quiet or f.quietRequired), ("允许养猫",f.cat or f.preferCat),
        ("独卫",f.bathroom or f.preferBath), ("阳台",f.balcony), ("朝南",f.facing=="南"),
    ]
    words = [word for word,enabled in flags if enabled]
    words.extend(k for k in allowed if k in labels and k not in words)
    return " ".join(words) or "可租房源"


def ms(start):
    return round((perf_counter() - start) * 1000, 3)


def platform_document(row):
    """Reproduce the public-index payload; live-only travel references are not vector documents."""
    if "publicPlaceId" in row:
        row = {k: v for k, v in row.items() if k != "publicPlaceId"}
    return document(row)


class PlatformRetriever:
    """Per-process, shared reader. The separate projection writer alone can trigger document embedding."""

    def __init__(
        self, projection, *, embedder, ranker, timeout=12, backend="milvus", concurrency=4,
        pgvector_percent=100, cloud_only=False,
    ):
        if backend not in {"milvus", "shadow", "pgvector", "off", "catalog"} or not 1 <= concurrency <= 32:
            raise ValueError("Unsupported platform vector configuration")
        if (type(pgvector_percent) is not int or pgvector_percent not in (5, 25, 100)
                or pgvector_percent != 100 and (backend != "pgvector" or projection is None)):
            raise ValueError("A partial pgvector rollout requires a Milvus control projection")
        if backend == "catalog":
            from ..proof_mode import references_active

            if (not references_active() or projection is not None or embedder is not None
                    or ranker is not None):
                raise ValueError("Catalog mode requires reviewed fields and no vector provider")
        if type(cloud_only) is not bool:
            raise ValueError("Invalid cloud policy")
        if cloud_only:
            from ..proof_mode import references_active

            if (not references_active() or backend != "pgvector" or pgvector_percent != 100
                    or projection is not None or embedder is None or ranker is None):
                raise ValueError("Cloud retrieval requires pgvector, embeddings and reranking")
        self.cloud_only = cloud_only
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
        self._tag_cache = OrderedDict()
        self._score_cache = OrderedDict()
        self._score_locks = [asyncio.Lock() for _ in range(32)]
        self._tag_locks = [asyncio.Lock() for _ in range(32)]
        self._last_success = None
        self._last_failure = None
        self._computations = None
        self._checks = asyncio.BoundedSemaphore(8)
        self._parallel = False

    def configure(self):
        """Called only by the integrated runtime or its isolated experiment."""
        from .shared_cache import PublicComputations

        if self._computations is not None:
            raise RuntimeError("retrieval cache already configured")
        mode = os.getenv("RENT_RETRIEVAL_CACHE", "original")
        if mode != "original":
            self._computations = PublicComputations(mode)
        self._parallel = os.getenv("RENT_VERIFY_PARALLEL", "false") == "true"

    def cache_stats(self):
        if self._computations is None:
            return {"mode": "original"}
        return dict(self._computations.snapshot(), vectors=len(self._tag_cache), rankings=len(self._score_cache))

    @staticmethod
    def _shareable(platform):
        return (getattr(platform, "delegated", False) is True
                and type(getattr(platform, "vector_bucket", None)) is int
                and 0 <= platform.vector_bucket < 100)

    def _digest(self, kind, generation, query, extra=()):
        if self.cloud_only:
            if type(query) is not SemanticQuery:
                raise ValueError("Missing approved semantic input")
            identity = (VERSION, query.mode, query.features, query.area, query.south, query.text)
        else:
            public_terms(query)
            identity = query
        return fingerprint((
            "retrieval-public-1", os.getenv("RENT_ENV"), "enjoyrent", "public-verified",
            self.backend, kind, MODEL, DIM, self._computations.revision, INDEX_VERSION,
            str(generation), RANK_VERSION, "terms-v1", identity, extra,
        ))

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
        if self.backend == "catalog":
            rows, _, _ = await read_catalog(platform, {"sort": "latest"}, self._batches)
            return {uid: {"city": u["city"], "district": u["district"]} for uid, u in rows.items()}
        if self._uses_pgvector(platform):
            return await self._remote.regions(platform)
        if self.projection is None:
            return {}
        return await asyncio.to_thread(self.projection.regions)

    def regions(self):
        return self.projection.regions() if self.projection else {}

    async def close(self):
        if self._computations is not None:
            await self._computations.close()
        async with self._lock:
            if self._backend:
                await asyncio.to_thread(self._backend.close)
                self._backend = None

    def info(self):
        if self.backend == "catalog":
            return dict(source="enjoyrent", refresh="enjoy-search", engine="catalog",
                        collection=None, dimension=None, model=None, rerank="reviewed_fields",
                        keyword="off", ready=True, retrievalCache={"mode": "bypass"})
        if self.backend in {"pgvector", "off"}:
            ctx = self._remote.current() if self._remote else None
            result = dict(
                source="enjoyrent", refresh="enjoy-search", engine=self.backend,
                collection=str(ctx["generation"]) if ctx else None,
                dimension=DIM, model=MODEL, rerank="qwen3-rerank" if self.ranker else "off",
                keyword="enjoy-search/elasticsearch", ready=bool(ctx),
            )
            if self.backend == "pgvector":
                if self.cloud_only:
                    result.update(policy=VERSION, keyword="off", retrievalCache=self.cache_stats())
                result["pgvectorPercent"] = self.pgvector_percent
                if self._computations is not None:
                    result["retrievalCache"] = self.cache_stats()
                result.update(contextFresh=bool(ctx), projection=self._remote.health(),
                              lastVectorSuccess=self._last_success, lastVectorFailure=self._last_failure)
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
        except CloudError:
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
            raise CloudError("cloud_disabled")
        start = perf_counter()
        try:
            text = query.text if self.cloud_only else query
            vectors = await asyncio.wait_for(self.embedder.embed([text], kind="query"), self.timeout)
        finally:
            trace["timingsMs"]["queryEmbedding"] = ms(start)
        if len(vectors) != 1:
            raise CloudError("invalid_vectors")
        return vectors[0]

    async def _query_vector(self, query, trace, *, generation=None, platform=None):
        # Only fixed search_terms descriptors reach this process-local cache.
        # Neither a result set, a tenant's filters nor a platform permission is reusable.
        if self._computations is not None:
            key = self._digest("embedding", generation, query)
            before = perf_counter()
            try:
                return await self._computations.get(
                    "embedding", key, DIM, self._tag_cache, lambda: self._embed(query, trace),
                    trace, shared=bool(generation) and self._shareable(platform)
                )
            finally:
                trace["timingsMs"]["queryCompute"] = ms(before)
        key = (MODEL, INDEX_VERSION, DIM, query, generation) if self.cloud_only else (MODEL, INDEX_VERSION, DIM, query)
        wait = perf_counter()
        async with self._tag_locks[hash(key) % len(self._tag_locks)]:
            hit = self._tag_cache.get(key)
            if hit and hit[0] > perf_counter():
                trace["queryCache"] = "hit"
                trace["timingsMs"]["queryWait"] = ms(wait)
                self._tag_cache.move_to_end(key)
                return hit[1]
            trace["queryCache"] = "miss"
            vector = await self._embed(query, trace)
            if (not isinstance(vector, (list, tuple)) or len(vector) != DIM or not any(vector)
                    or not all(type(v) in (int, float) and abs(v) <= 65504 for v in vector)):
                raise CloudError("invalid_vectors")
            self._tag_cache[key] = (perf_counter() + 90, tuple(vector))
            self._tag_cache.move_to_end(key)
            while len(self._tag_cache) > 128:
                self._tag_cache.popitem(last=False)
            return vector

    async def _scores(self, query, docs, trace, *, platform=None):
        """Share only validated scores for an identical, already-authorized input.

        We never use cached membership. This runs after fresh public checks and
        version checks. Order in the key is the order of the public documents
        supplied to the reranker. The value cannot identify any property.
        """
        if self.cloud_only:
            if type(query) is not SemanticQuery or not 1 <= len(docs) <= 30:
                raise ValueError("Unapproved rerank input")
            passages = [query.passage(doc) for doc in docs]
            text = query.text
        else:
            passages = rank_documents(query, docs)
            text = query
        if self._computations is not None:
            generation = trace.get("collection")
            key = self._digest("rerank", generation, query, (
                "qwen3-rerank", "public-id-ascending-v1", [d.key for d in docs], passages
            ))
            return await self._computations.get(
                "rerank", key, len(docs), self._score_cache,
                lambda: self._rank(text, passages), trace,
                shared=bool(generation) and self._shareable(platform) and self._uses_pgvector(platform),
            )
        key = fingerprint(
            ("qwen3-rerank", INDEX_VERSION, RANK_VERSION,
             (VERSION, trace.get("collection"), text) if self.cloud_only else text,
             [d.key for d in docs], passages)
        )
        start = perf_counter()
        async with self._score_locks[hash(key) % len(self._score_locks)]:
            hit = self._score_cache.get(key)
            if hit and hit[0] > perf_counter():
                trace["scoreCache"] = "hit"
                self._score_cache.move_to_end(key)
                trace["timingsMs"]["scoreWait"] = ms(start)
                return hit[1]
            trace["scoreCache"] = "miss"
            scores = await self._rank(text, passages)
            self._score_cache[key] = (perf_counter() + 45, scores)
            self._score_cache.move_to_end(key)
            while len(self._score_cache) > 96:
                self._score_cache.popitem(last=False)
            return scores

    async def _rank(self, query, passages):
        order = await asyncio.wait_for(self.ranker.rerank(query, passages), self.timeout)
        if (
            not isinstance(order, (list, tuple))
            or len(order) != len(passages)
            or any(type(i) is not int or type(v) not in (int, float)
                   or not math.isfinite(v) for i, v in order)
            or sorted(i for i, _ in order) != list(range(len(passages)))
        ):
            raise ValueError("invalid rerank response")
        return tuple(v for _, v in sorted(order))

    def _joint_input(self, query, platform, skip):
        # Require a supervised, verified request AND a current server capability.
        # Never pre-embed a cold query or reuse another tenant's candidates.
        if (getattr(platform, "allow_joint_read", False) is not True
                or not platform.delegated or type(getattr(platform, "vector_bucket", None)) is not int
                or not 0 <= platform.vector_bucket < 100 or len(skip) > 500
                or not self._uses_pgvector(platform)):
            return None
        ctx = self._remote.current()
        if not ctx or not ctx.get("jointRead"):
            return None
        key = (MODEL, INDEX_VERSION, DIM, query)
        if self._computations is not None:
            if self._computations.mode == "off":
                return None
            key = self._digest("embedding", ctx["generation"], query)
        hit = self._tag_cache.get(key)
        if hit is None or hit[0] <= perf_counter():
            return None
        if self._computations is not None:
            from .shared_cache import valid

            if not valid("embedding", hit[1], DIM):
                self._tag_cache.pop(key, None)
                self._computations.metrics["embedding_l1_invalid"] += 1
                return None
        self._tag_cache.move_to_end(key)
        return ctx, hit[1]

    async def _recall(
        self, query, hard, target, skip, trace, platform, keyword_ids, *, joint=None, revisions=None
    ):
        if self.backend == "off":
            raise CloudError("cloud_disabled")
        queued = perf_counter()
        try:
            # Let one earlier burst drain within the existing 3.6s vector
            # budget. Do not increase concurrent index or provider reads.
            wait = min(self.timeout, 0.85) if self._uses_pgvector(platform) else 0.3
            await asyncio.wait_for(self._slots.acquire(), wait)
        except TimeoutError:
            trace["timeoutStage"] = "vector_queue"
            raise CloudError("vector_queue") from None
        finally:
            trace["timingsMs"]["vectorQueue"] = ms(queued)
        try:
            if self._uses_pgvector(platform):
                if len(skip) > 500:
                    raise CloudError("index_unavailable")
                if joint is not None:
                    context, vector = joint
                    if self._computations is not None:
                        self._computations.joint_hit(trace)
                    trace["queryCache"] = "hit"
                    start = perf_counter()
                    try:
                        (hits, keys), generation, rows = await self._remote.joint(
                            platform, context, vector, hard, target, skip, query
                        )
                    finally:
                        # No separate ES / PG durations can be inferred from a joint callback.
                        trace["timingsMs"]["joint"] = ms(start)
                    trace["collection"] = str(generation)
                    trace["vectorBackend"] = "pgvector/" + MODEL
                    self._last_success = int(time.time())
                    return hits, keys, rows
                # A slow optional stage cannot consume the whole 11s read-tool
                # budget. Include lock waits and any index-generation retry.
                context = await self._remote.context(platform)
                try:
                    async with asyncio.timeout(min(1.8, self.timeout)):
                        vector = await self._query_vector(
                            query, trace, generation=context["generation"], platform=platform
                        )
                except TimeoutError:
                    trace["timeoutStage"] = "embedding"
                    raise
                start = perf_counter()
                try:
                    (hits, keys), generation = await self._remote.recall(
                        platform, context, vector, hard, target, skip, keyword_ids,
                        **({"revisions": revisions} if revisions is not None else {}),
                    )
                finally:
                    trace["timingsMs"]["pgvector"] = ms(start)
                trace["collection"] = str(generation)
                trace["vectorBackend"] = "pgvector/" + MODEL
                self._last_success = int(time.time())
                return hits, keys

            async with self._milvus(trace) as ix:
                vector = await self._embed(query, trace)
                start = perf_counter()
                try:
                    hits = await asyncio.wait_for(
                        asyncio.to_thread(ix.recall, vector, hard, target, skip), 9
                    )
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
                except (CloudError, ValueError, TimeoutError, OSError):
                    trace["shadow"] = {"unavailable": True}
                trace["timingsMs"]["pgvectorShadow"] = ms(start)
            return hits, keys
        finally:
            self._slots.release()

    async def _batches(self, platform, pool, accepted):
        if not self._parallel or not self._shareable(platform):
            for batch in chunks(pool, 20):
                yield batch, await platform.check(batch)
            return

        async def read(batch):
            async with self._checks:
                return await platform.check(batch)

        batches = list(chunks(pool, 20))
        i = 0
        while i < len(batches):
            # A second batch is inevitable only if even a perfect first batch cannot fill 30.
            count = 2 if len(accepted) + len(batches[i]) < 30 else 1
            pair = batches[i:i + count]
            i += len(pair)
            if len(pair) == 1:
                yield pair[0], await read(pair[0])
                continue
            tasks = [asyncio.create_task(read(batch)) for batch in pair]
            try:
                results = await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            for batch, fresh in zip(pair, results, strict=True):
                yield batch, fresh

    async def candidates(self, platform, descriptors, filters, skip, target, matches, *, priority=None):
        if self.cloud_only:
            return await semantic_candidates(self, platform, descriptors, filters, skip, target, matches)
        if self.backend == "catalog":
            hard = criteria(filters)
            if hard["sort"] == "relevance":
                hard["sort"] = "latest"
            return await catalog_candidates(
                platform, hard, self._batches, filters, skip, target, matches, priority,
            )
        start = perf_counter()
        query = search_terms(descriptors, filters)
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
        def wanted(uid):
            return uid not in skip and (not target or uid == target)

        def by_unit(rows):
            return {str(r["unitId"]): r for r in rows if wanted(str(r["unitId"]))}

        joint = self._joint_input(query, platform, skip)
        es = None
        if joint is None:
            es = await platform.candidates(query, hard)
            timings["keyword"] = ms(start)
        stamp = perf_counter()
        notes = []
        planned_restriction = False
        hits, known = [], {}
        try:
            async with asyncio.timeout(3.6 if self._uses_pgvector(platform) else None):
                if joint is None:
                    hits, known = await self._recall(query, hard, target, skip, trace, platform, list(by_unit(es)))
                else:
                    hits, known, es = await self._recall(query, hard, target, skip, trace, platform, (), joint=joint)
        except (CloudError, TimeoutError, ValueError, OSError) as exc:
            trace["vectorBackend"] = "unavailable"
            why = str(exc) if isinstance(exc, CloudError) else ""
            if isinstance(exc, TimeoutError) and not trace.get("timeoutStage"):
                trace["timeoutStage"] = "vector"
                why = "index_unavailable"
            if self.backend == "pgvector" and why != "vector_queue":
                self._last_failure = dict(at=int(time.time()), reason=why if why in {
                    "index_unavailable", "cloud_disabled", "key_missing", "invalid_vectors",
                    "http_429", "http_503", "connect_error", "network_error"
                } else "vector_unavailable")
            if why == "vector_queue":
                issues.append("vector_queue")
                notes.append("向量检索排队时间较长，本次仅按平台搜索结果筛选。")
            elif why in {"milvus_unavailable", "index_unavailable"}:
                issues.append("vector_store")
                notes.append("向量索引暂不可用，本次仅按平台搜索结果筛选。")
            else:
                issues.append("query_embedding")
                if why == "cloud_disabled":
                    planned_restriction = True
                    notes.append("本次未启用云端检索，仅依据平台关键词与筛选条件展示。")
                else:
                    notes.append("云端向量检索未完成，本次仅按平台搜索结果筛选。")
        if joint is None:
            timings["vector"] = ms(stamp)
        elif es is None:
            # Discard the entire failed response. Authorization and cancellation
            # exceptions propagate above without performing a fallback read.
            stamp = perf_counter()
            es = await platform.candidates(query, hard)
            timings["keyword"] = ms(stamp)
        trace["esReturned"] = len(es)
        by_id = by_unit(es)
        trace["keywordIds"] = [uid for uid, r in by_id.items() if r["score"] > 0]
        trace["keywordMatches"] = len(trace["keywordIds"])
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
        docs = {}
        vector_ids = []
        stale = 0
        rejected = 0
        # Visibility is checked before reranking, then checked again by the graph before rendering.
        async for batch, fresh in self._batches(platform, pool, units):
            for uid in batch:
                row = fresh.get(uid)
                if not row or row["availability"] != "AVAILABLE" or not matches(row, filters):
                    rejected += 1
                    continue
                doc = platform_document(row)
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
                    docs[uid] = doc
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
            current = [uid for uid in fused if known.get(uid) == docs[uid].key]
            if len(current) != len(fused):
                notes.append("部分房源资料刚更新，仅依据平台当前公开信息展示。")
                issues.append("stale_projection")
            if filters.order == "rent":
                trace["reranker"] = "price_order"
            elif len(current) > 1 and self.ranker:
                try:
                    # Sort by public ID for reproducible tie handling.
                    ordered = sorted(current, key=int)
                    async with asyncio.timeout(min(self.timeout, 1.6) if self._uses_pgvector(platform) else None):
                        values = await self._scores(query, [docs[uid] for uid in ordered], trace, platform=platform)
                    scores = dict(zip(ordered, values, strict=True))
                    ranked = sorted(current, key=lambda uid: -scores[uid]) + [
                        uid for uid in fused if uid not in current
                    ]
                    trace["reranker"] = "cloud/qwen3-rerank"
                except (OSError, TimeoutError, ValueError, RuntimeError, TypeError, IndexError) as exc:
                    if isinstance(exc, TimeoutError):
                        trace["timeoutStage"] = "rerank"
                    trace["reranker"] = "unavailable"
                    issues.append("rerank")
                    notes.append("云端重排暂不可用，本次保留召回顺序。")
            elif len(current) > 1:
                trace["reranker"] = "disabled"
                issues.append("rerank_disabled")
                notes.append("本次未启用云端重排。")
        if filters.order == "rent":
            ranked = sorted(fused, key=lambda uid: (units[uid]["monthlyRentFen"], int(uid)))
        if priority:
            # This ordering is turn-specific. Do not modify shared model scores.
            ranked = sorted(ranked, key=lambda uid: priority(units[uid]))
        trace["rankedIds"] = ranked
        timings["rerank"] = ms(stamp)
        timings["total"] = ms(start)
        # An offline search can report an empty page only after ES completed
        # and every candidate was checked. Outages and truncated results remain errors.
        limited_empty = not ranked and planned_restriction and len(es) < 200
        if not ranked and notes and not limited_empty:
            raise HTTPException(503, "检索服务暂不可用，请稍后重试。")
        return {
            "ids": ranked,
            "proofs": {uid: (units[uid]["propertyId"], units[uid]["revision"], units[uid]["monthlyRentFen"])
                       for uid in ranked},
            "trace": trace,
            "note": "".join(notes),
            "limited_empty": limited_empty,
        }
