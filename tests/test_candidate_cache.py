"""Rankings are scoped, short-lived hints, never inventory or receipts."""

import asyncio
from unittest.mock import AsyncMock

from backend.cache import TransientCache
from backend.catalog import UNITS
from backend.retrieval import Retriever


def test_scope_digest_revision_and_malformed_hit():
    async def exercise():
        index = Retriever()
        ids = ["U102", "U103"]
        await index.start([UNITS[k] for k in ids])
        temp = TransientCache(None)
        temp.redis = AsyncMock()
        store = {}

        async def write(key, ttl, value):
            assert ttl == 60 and "甲" not in key and "街道" not in key
            assert "街道" not in value and "甲" not in value
            store[key] = value

        temp.redis.setex.side_effect = write
        temp.redis.get.side_effect = store.get
        temp.available = True

        async def ask(scope):
            return (await index.cached_units("不临街道", ids, temp, scope))["trace"]

        try:
            assert (await ask("租客甲"))["candidateCache"] == "miss"
            assert (await ask("租客甲"))["candidateCache"] == "hit"
            assert (await ask("租客乙"))["candidateCache"] == "miss"
            assert len(store) == 2
            for raw in ('["U107","U102"]', '["U102","U102"]', "[{}]", "null", "invalid"):
                store[next(iter(store))] = raw
                assert (await ask("租客甲"))["candidateCache"] == "miss"
            await index.sync(
                [
                    {
                        **UNITS["U102"],
                        "revision": UNITS["U102"]["revision"] + 1,
                        "monthlyRentFen": 305000,
                    }
                ]
            )
            assert (await ask("租客甲"))["candidateCache"] == "miss"
            index.rerank = False
            assert (await ask("租客甲"))["reranker"] == "disabled"
            await index.sync(
                [{"unitId": "U103", "revision": UNITS["U103"]["revision"] + 1, "tombstone": True}]
            )
            trace = await ask("租客甲")
            assert "candidateCache" not in trace and trace["rankedIds"] == ["U102"]
        finally:
            await index.close()

    asyncio.run(exercise())
