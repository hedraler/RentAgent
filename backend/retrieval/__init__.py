"""Asynchronous hybrid retrieval. Hold one Retriever for the app lifetime."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from time import perf_counter

from ..budget import BudgetExceeded
from .documents import (
    INDEX_VERSION,
    active_rules,
    document,
    is_rule_query,
    rule_matches,
    sha,
)
from .index import DIM, MODEL, Manifest, Ngram
from .rank import cosine_search, keyword_search, local_rerank, local_vector, rrf
from .standalone import Connection, Standalone

__all__ = ["Retriever", "active_rules", "is_rule_query", "rrf"]


def _ms(since):
    return round((perf_counter() - since) * 1000, 4)


def _valid_vectors(values, count):
    if len(values) != count or any(
        len(v) != DIM or not all(map(math.isfinite, v)) or not any(v) for v in values
    ):
        raise ValueError("invalid embedding response")
    return values


class Retriever:
    def __init__(
        self,
        path=None,
        *,
        cloud=None,
        mysql_url=None,
        milvus=False,
        rerank=True,
        scope="demo",
        timeout=8.0,
        meter=None,
    ):
        path = Path(path) if path is not None else None
        self.cloud = cloud
        self.scope = scope
        self.timeout = timeout
        self.rerank = rerank
        self.meter = meter
        self.path = path
        self._lock = asyncio.Lock()
        self._fixture_lock = asyncio.Lock()
        self._sql = (
            Ngram(mysql_url, str(path.resolve() if path else "memory")) if mysql_url else None
        )
        self._milvus = (
            Standalone(Connection.load(), MODEL if cloud is not None else "local-hash", DIM)
            if milvus else None
        )
        self._source = None
        self._rules = {}
        self._issues = []
        self._vectors = {}

    async def contract_search(self, query, eligible, inventory):
        """Only used with the offline, in-memory legacy HTTP contract fixtures."""
        if self.path is not None or self.cloud is not None or self.scope != "enjoyrent":
            raise RuntimeError("Invalid legacy fixture adapter")
        async with self._fixture_lock:
            try:
                await self.start([inventory[uid] for uid in eligible])
                return await self.search(query, eligible)
            finally:
                await self.close()

    async def start(self, units):
        if self._source is not None:
            raise RuntimeError("retrieval already started")
        self._source = Manifest(self.path)
        return await self.sync(units, force=True)

    async def close(self):
        async with self._lock:
            if self._source is not None:
                self._source.db.close()
                self._source = None
            if self._milvus:
                await asyncio.to_thread(self._milvus.close)

    async def _prepare_vectors(self, docs):
        if self.cloud is None:
            self._vectors = {
                d.key: self._vectors[d.key] if d.key in self._vectors else local_vector(d.text)
                for d in docs
            }
            return
        # Cache by exact model input so that a revision-only change needn't be billed again.
        keys = {d.key: sha(f"{MODEL}:{DIM}:{d.text}") for d in docs}
        self._source.prune(set(keys.values()))
        values = self._source.vectors(set(keys.values()))
        missing = list({keys[d.key]: d.text for d in docs if keys[d.key] not in values}.items())
        for i in range(0, len(missing), 10):
            batch = missing[i : i + 10]
            result = await asyncio.wait_for(
                self.cloud.embed([text for _, text in batch], kind="document"),
                self.timeout,
            )
            rows = dict(zip([k for k, _ in batch], _valid_vectors(result, len(batch)), strict=True))
            self._source.save_vectors(rows)
            values.update(rows)
        self._vectors = {k: values[v] for k, v in keys.items()}

    async def sync(self, changes, *, force=False):
        async with self._lock:
            report = self._source.apply(changes)
            rules = {
                key: document(row, "rules") for key, row in active_rules(scope=self.scope).items()
            }
            if not (force or report["changed"] or self._issues or self._rules != rules):
                return {**report, "degraded": []}
            self._rules = rules
            units = [d for d in self._source.units.values() if not d.deleted]
            docs = units + list(rules.values())
            issues = []
            if self._sql:
                try:
                    await asyncio.to_thread(self._sql.sync, docs)
                except BudgetExceeded:
                    raise
                except Exception:  # noqa: BLE001 - optional DB driver errors may contain credentials
                    issues.append("mysql_sync")
            try:
                await self._prepare_vectors(docs)
            except BudgetExceeded:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
                self._vectors = {}
                issues.append("embedding_sync")
            if self._milvus:
                try:
                    for kind in ("units", "rules"):
                        vectors = {
                            d.key: self._vectors[d.key]
                            for d in docs
                            if d.kind == kind and d.key in self._vectors
                        }
                        await asyncio.to_thread(self._milvus.sync, kind, vectors)
                except BudgetExceeded:
                    raise
                except Exception:  # noqa: BLE001 - optional native SDK has its own exception hierarchy
                    issues.append("milvus_sync")
            self._issues = issues
            return {**report, "degraded": list(issues)}

    async def search(self, query: str, ids) -> dict:
        return await self._retrieve(query, "units", ids)

    def _cache_revision(self, ids: list[str]) -> str | None:
        # Cache only a complete small result, never a partial recall or a degraded index.
        if self._issues or self._lock.locked() or not 1 < len(ids) <= 20:
            return None
        entries = [self._source.units.get(uid) for uid in ids]
        if any(not doc or doc.deleted for doc in entries):
            return None
        profile = MODEL if self.cloud else "local"
        return sha(
            f"{INDEX_VERSION}:{profile}:{self.rerank}:" + ":".join(doc.key for doc in entries)
        )

    async def cached_units(self, query: str, ids: list[str], cache, scope: str) -> dict:
        """Reuse only a ranking permutation. Every candidate still goes through live MCP."""
        version = self._cache_revision(ids) if cache.available and scope else None
        if not version:
            return await self.search(query, ids)
        start = perf_counter()
        key = cache.key("candidates", scope, version, query)
        hit = await cache.get(key)
        if (
            isinstance(hit, list)
            and len(hit) == len(ids)
            and all(isinstance(i, str) for i in hit)
            and set(hit) == set(ids)
            and version == self._cache_revision(ids)
        ):
            return {
                "ids": hit,
                "trace": {
                    "indexVersion": INDEX_VERSION,
                    "rankedIds": hit,
                    "candidateCache": "hit",
                    "timingsMs": {"total": _ms(start)},
                },
            }
        result = await self.search(query, ids)
        trace = result["trace"]
        trace["candidateCache"] = "miss"
        if (
            not trace["degraded"]
            and len(result["ids"]) == len(ids)
            and set(result["ids"]) == set(ids)
            and version == self._cache_revision(ids)
        ):
            await cache.put(key, result["ids"], ttl=60)
        return result

    def matches_snapshot(self, units) -> bool:
        """Reject reused evaluation directories with any different published snapshot."""
        return self._source.units == {row["unitId"]: document(row) for row in units}

    async def rule(self, query: str) -> dict:
        rules = active_rules(scope=self.scope)
        if {k: d.original for k, d in self._rules.items()} != rules:
            await self.sync([])
        matched = rule_matches(query, rules)
        result = await self._retrieve(query, "rules", rules if matched else [])
        hit = next((uid for uid in result["ids"] if uid in matched), None)
        return {"rule": rules.get(hit), "trace": result["trace"]}

    async def _retrieve(self, query, kind, ids):
        start = perf_counter()
        source = self._source.units if kind == "units" else self._rules
        docs = {
            source[uid].key: source[uid] for uid in ids if uid in source and not source[uid].deleted
        }
        timings = {}
        issues = list(self._issues)
        trace = {
            "indexVersion": INDEX_VERSION,
            "vectorIds": [],
            "keywordIds": [],
            "fusedIds": [],
            "rankedIds": [],
            "vectorBackend": "skipped",
            "keywordBackend": "skipped",
            "reranker": "skipped",
            "degraded": issues,
            "timingsMs": timings,
        }
        if not docs:
            timings["total"] = _ms(start)
            return {"ids": [], "trace": trace}

        def unpack(keys):
            return list(dict.fromkeys(docs[k].uid for k in keys if k in docs))[:20]

        keys = list(docs)
        if "embedding_sync" not in issues and "milvus_sync" not in issues:
            try:
                if self.cloud is None:
                    embedding = local_vector(query)
                else:
                    data = await asyncio.wait_for(
                        self.cloud.embed([query], kind="query"), self.timeout
                    )
                    embedding = _valid_vectors(data, 1)[0]
                if self._milvus:
                    result = await asyncio.to_thread(self._milvus.search, kind, embedding, keys)
                else:
                    result = cosine_search(embedding, self._vectors, keys)
                trace["vectorIds"] = unpack(result)
                if not trace["vectorIds"]:
                    raise ValueError("missing vector hits")
                trace["vectorBackend"] = (
                    ("milvus-standalone" if self._milvus else "cosine")
                    + "/"
                    + (MODEL if self.cloud is not None else "local-hash")
                )
            except BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate native SDK and provider errors
                issues.append("vector_search")
                if isinstance(exc, TimeoutError):
                    trace["timeoutStage"] = "vector_search"
        if not trace["vectorIds"]:
            trace["vectorBackend"] = "unavailable"
        timings["vector"] = _ms(start)
        stamp = perf_counter()
        if self._sql and "mysql_sync" not in issues:
            try:
                trace["keywordIds"] = unpack(await asyncio.to_thread(self._sql.search, query, keys))
                trace["keywordBackend"] = "mysql-ngram"
            except BudgetExceeded:
                raise
            except Exception:  # noqa: BLE001 - do not expose DB diagnostics
                issues.append("mysql_search")
        if trace["keywordBackend"] == "skipped":
            trace["keywordIds"] = unpack(keyword_search(query, docs))
            trace["keywordBackend"] = "local-bm25"
        timings["keyword"] = _ms(stamp)

        stamp = perf_counter()
        fused = rrf(trace["vectorIds"], trace["keywordIds"])[:30]
        if not trace["vectorIds"]:
            # Keyword misses and a broken vector service must not hide otherwise eligible listings.
            fused = list(dict.fromkeys(fused + [d.uid for d in docs.values()]))[:30]
        trace["fusedIds"] = fused
        timings["fusion"] = _ms(stamp)
        timings["hybrid"] = _ms(start)
        usage = self.meter() if self.meter else None

        stamp = perf_counter()
        ranked = fused
        if self.rerank and trace["vectorIds"] and len(fused) > 1:
            by_id = {d.uid: d.text for d in docs.values()}
            passages = [by_id[uid] for uid in fused]
            try:
                if self.cloud is not None:
                    response = await asyncio.wait_for(
                        self.cloud.rerank(query, passages), self.timeout
                    )
                else:
                    response = local_rerank(query, passages)
                if sorted(i for i, _ in response) != list(range(len(fused))) or not all(
                    math.isfinite(score) for _, score in response
                ):
                    raise ValueError("reranker must return the same set")
                ranked = [fused[i] for i, _ in response]
                trace["reranker"] = "cloud" if self.cloud is not None else "local-lexical"
            except BudgetExceeded:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, IndexError) as exc:
                issues.append("rerank")
                if isinstance(exc, TimeoutError):
                    trace["timeoutStage"] = "rerank"
                trace["reranker"] = "fallback-rrf"
        elif not self.rerank:
            trace["reranker"] = "disabled"
        timings["rerank"] = _ms(stamp)

        # Even a concurrent tombstone while awaiting a cloud request must win over stale hits.
        current = self._source.units if kind == "units" else self._rules
        result = [uid for uid in ranked if uid in current and current[uid].key in docs]
        trace["rankedIds"] = result
        timings["total"] = _ms(start)
        return {"ids": result, "trace": trace, "beforeRerankUsage": usage}
