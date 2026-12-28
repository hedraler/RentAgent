"""Agent callbacks into enjoy-search. Only opaque keys, never account details, are cached."""

from __future__ import annotations

import asyncio
import math
import time

from fastapi import HTTPException

from ..cloud import CloudError
from ..enjoy import EnjoyRent
from .documents import INDEX_VERSION
from .index import DIM, MODEL


class RemoteVectors:
    def __init__(self, *, ttl=4.0):
        self.ttl = ttl
        self._context = None
        self._until = 0.0
        self._refresh = asyncio.Lock()
        self._verified_at = None
        self._failed_at = None

    def health(self):
        """Last observation, distinct from a fresh authorization or a provider probe."""
        return dict(lastVerifiedAt=self._verified_at, lastFailedAt=self._failed_at,
                    lastGeneration=(self._context or {}).get("generation"),
                    status=("unknown" if self._verified_at is None and self._failed_at is None else
                            "unavailable" if self._failed_at is not None and
                            (self._verified_at is None or self._failed_at >= self._verified_at)
                            else "last_verified"))

    def current(self):
        return self._context if time.monotonic() < self._until else None

    async def context(self, platform, *, force=False):
        if not platform.delegated:
            raise HTTPException(403, "向量检索需要助手查询委托。")
        if not force and (cached := self.current()):
            return cached
        async with self._refresh:
            if not force and (cached := self.current()):
                return cached
            try:
                result = await asyncio.wait_for(platform.vector_context(), 2)
                if (
                    not isinstance(result, dict)
                    or result.get("ready") is not True
                    or result.get("model") != MODEL
                    or result.get("template") != INDEX_VERSION
                    or result.get("dimensions") != DIM
                    or type(result.get("generation")) is not int
                    or result["generation"] < 1
                    or type(result.get("regionVersion")) is not int
                    or result["regionVersion"] < 0
                    or not isinstance(result.get("regions"), list)
                    or len(result["regions"]) > 4096
                    or not all(
                        isinstance(row, dict)
                        and set(row) == {"city", "district"}
                        and all(isinstance(v, str) and len(v) <= 80 for v in row.values())
                        for row in result["regions"]
                    )
                ):
                    raise CloudError("index_unavailable")
            except HTTPException as exc:
                if exc.status_code in (401, 403):
                    raise
                self._failed_at = time.time()
                raise CloudError("index_unavailable") from None
            except (OSError, TimeoutError, CloudError):
                self._failed_at = time.time()
                raise CloudError("index_unavailable") from None
            self._verified_at = time.time()
            self._context = {
                key: result[key]
                for key in (
                    "generation",
                    "regionVersion",
                    "model",
                    "template",
                    "dimensions",
                    "regions",
                )
            }
            self._context["jointRead"] = result.get("jointRead") is True
            self._until = time.monotonic() + self.ttl
            return self._context

    async def regions(self, platform):
        try:
            context = await self.context(platform)
        except CloudError:
            return {}
        return {str(i): dict(r) for i, r in enumerate(context["regions"])}

    async def recall(self, platform, context, embedding, hard, target, skip, keyword_ids, *, revisions=None):
        result, generation, _ = await self._request(
            platform, context, embedding, hard, target, skip, keyword_ids, revisions=revisions
        )
        return result, generation

    async def joint(self, platform, context, embedding, hard, target, skip, query):
        return await self._request(platform, context, embedding, hard, target, skip, (), query=query)

    async def _request(
        self, platform, context, embedding, hard, target, skip, keyword_ids, *, query=None, revisions=None
    ):
        if (
            not isinstance(embedding, (list, tuple))
            or len(embedding) != DIM
            or not any(embedding)
            or not all(
                type(v) in (float, int) and abs(v) <= 65504 and math.isfinite(v) for v in embedding
            )
        ):
            raise CloudError("invalid_vectors")
        if len(skip) > 500:
            raise CloudError("index_unavailable")
        ids = list(map(int, keyword_ids))[:200]
        body = dict(
            model=MODEL,
            template=INDEX_VERSION,
            vector=list(embedding),
            limit=80,
            city=hard["city"],
            district=hard["district"],
            rentalMode=hard["rentalMode"],
            minRentFen=hard["minRentFen"],
            maxRentFen=hard["maxRentFen"],
            target=int(target) if target else None,
            exclude=sorted(map(int, skip)),
            keywordIds=ids,
        )
        if query is not None:
            body["keyword"] = {"text": query, "sort": hard["sort"]}
        for attempt in range(2):
            if query is not None and context.get("jointRead") is not True:
                raise CloudError("index_unavailable")
            try:
                reply = await asyncio.wait_for(
                    platform.vector_candidates(dict(body, generation=context["generation"])), 2.5
                )
                if (
                    not isinstance(reply, dict)
                    or type(reply.get("generation")) is not int
                    or reply["generation"] < 1
                ):
                    raise CloudError("index_unavailable")
                if reply["generation"] == context["generation"]:
                    keywords = None
                    if query is not None:
                        keywords = EnjoyRent.validated_candidates(reply.get("keywords"))
                        ids = [row["unitId"] for row in keywords]
                        if any(str(uid) in skip or (target and str(uid) != target) for uid in ids):
                            raise CloudError("index_unavailable")
                    rows = self.validate(reply, ids)
                    if revisions is not None:
                        revisions.update({str(r["unitId"]): r["revision"] for r in reply["hits"]})
                    return rows, context["generation"], keywords
            except HTTPException as exc:
                if exc.status_code in (401, 403):
                    raise
                if exc.status_code != 409:
                    raise CloudError("index_unavailable") from None
            except (OSError, TimeoutError):
                raise CloudError("index_unavailable") from None
            # Retry a generation change with the same authorized query vector.
            if attempt == 0:
                context = await self.context(platform, force=True)
        raise CloudError("index_unavailable")

    @staticmethod
    def validate(reply, keyword_ids):
        keys, rows = reply.get("keys"), reply.get("hits")
        if (
            not isinstance(keys, dict)
            or not isinstance(rows, list)
            or len(rows) > 80
            or len(keys) > 280
            or not all(
                isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)
                for v in keys.values()
            )
        ):
            raise CloudError("index_unavailable")
        seen, hits = set(), []
        for row in rows:
            if (
                not isinstance(row, dict)
                or type(row.get("unitId")) is not int
                or row["unitId"] < 1
                or row["unitId"] in seen
                or type(row.get("revision")) is not int
                or row["revision"] < 0
                or type(row.get("distance")) not in (int, float)
                or not -1e-6 <= row["distance"] <= 2.000001
                or not isinstance(row.get("docKey"), str)
                or row["docKey"] != keys.get(str(row["unitId"]))
            ):
                raise CloudError("index_unavailable")
            seen.add(row["unitId"])
            hits.append((row["docKey"], str(row["unitId"]), 1.0 - row["distance"]))
        if not set(keys) <= set(map(str, seen.union(keyword_ids))):
            raise CloudError("index_unavailable")
        return hits, keys
