"""No service or credentials required. Fake cloud implements the same async wire contract."""

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest

from backend.retrieval import Retriever, active_rules, is_rule_query, rrf
from backend.retrieval.documents import RULES
from backend.retrieval.index import Ngram
from backend.retrieval.rank import local_vector

UNITS = json.loads((Path(__file__).parents[1] / "fixtures/units.json").read_text("utf8"))


class Cloud:
    def __init__(self):
        self.batches = []
        self.error = None
        self.calls = 0

    async def embed(self, texts, *, kind):
        assert 0 < len(texts) <= 10
        self.batches.append((kind, texts))
        if self.error == kind:
            raise TimeoutError
        return [local_vector(text) for text in texts]

    async def rerank(self, query, documents):
        self.calls += 1
        if self.error == "rerank":
            raise TimeoutError
        if self.error == "partial":
            return [(0, 1)]
        return [(i, float(i)) for i in reversed(range(len(documents)))]


def test_eligible_only_and_no_properties_merged():
    async def check():
        r = Retriever()
        assert not (await r.start(UNITS))["degraded"]
        assert not (await r.search("", []))["ids"]
        result = await r.search("临近地铁 养猫", ["U105", "U106", "U106", "U107", "missing"])
        assert sorted(result["ids"]) == ["U105", "U106"]
        for key in ("keywordIds", "vectorIds", "fusedIds", "rankedIds"):
            assert set(result["trace"][key]) <= {"U105", "U106"}
        assert "临近地铁" not in json.dumps(result["trace"], ensure_ascii=False)
        await r.close()

    asyncio.run(check())


def test_rrf_dedup_ties_and_unequal_ranks():
    assert rrf(["x", "x", "a"], ["y", "a"]) == ["a", "x", "y"]
    assert rrf(["b", "a"], ["a", "b"]) == ["a", "b"]
    assert rrf(["a"], ["b", "c"]) == ["a", "b", "c"]


def test_batch_cache_and_tombstones(tmp_path):
    async def check():
        cloud = Cloud()
        r = Retriever(tmp_path, cloud=cloud)
        assert not (await r.start(UNITS))["degraded"]
        assert [len(rows) for kind, rows in cloud.batches if kind == "document"] == [
            10,
            10,
        ]
        assert "江陵路" not in str(cloud.batches)
        cloud.batches.clear()
        unit = UNITS[1]
        assert (await r.sync([unit]))["ignored"] == 1
        assert (await r.sync([{**unit, "revision": 5}]))["changed"] == 1
        assert not cloud.batches
        newer = {**unit, "revision": 6, "publicDescription": "有独立书房"}
        await r.sync([newer])
        assert len(cloud.batches) == 1 and "有独立书房" in cloud.batches[0][1][0]
        assert (await r.search("书房", ["U102"]))["trace"]["keywordIds"] == ["U102"]
        await r.sync([{"unitId": "U102", "revision": 6, "tombstone": True}])
        assert not (await r.search("书房", ["U102"]))["ids"]
        await r.close()
        cloud.batches.clear()
        r = Retriever(tmp_path, cloud=cloud)
        await r.start(UNITS)
        assert not cloud.batches
        assert not r.matches_snapshot(UNITS)
        assert not (await r.search("房源", ["U102"]))["ids"]
        await r.sync([newer])
        assert not (await r.search("房源", ["U102"]))["ids"]
        await r.sync([{**newer, "revision": 7}])
        assert (await r.search("书房", ["U102"]))["ids"] == ["U102"]
        await r.close()

    asyncio.run(check())


def test_concurrent_tombstone_wins():
    async def check():
        waiting, resume = asyncio.Event(), asyncio.Event()

        class Slow(Cloud):
            async def rerank(self, query, documents):
                waiting.set()
                await resume.wait()
                return await super().rerank(query, documents)

        r = Retriever(cloud=Slow())
        await r.start(UNITS)
        task = asyncio.create_task(r.search("安静", ["U102", "U103"]))
        await asyncio.wait_for(waiting.wait(), 2)
        await r.sync([{"unitId": "U102", "revision": 5, "deleted": True}])
        resume.set()
        assert (await task)["ids"] == ["U103"]
        await r.close()

    asyncio.run(check())


@pytest.mark.parametrize("error", ["rerank", "partial", "query", "document", None])
def test_cloud_fallback_and_rerank_integrity(error):
    async def check():
        cloud = Cloud()
        cloud.error = error
        r = Retriever(cloud=cloud)
        await r.start(UNITS)
        result = await r.search("喜欢安静", ["U102", "U103", "U104", "U107"])
        t = result["trace"]
        assert sorted(result["ids"]) == ["U102", "U103", "U104"]
        if error in ("rerank", "partial"):
            assert t["degraded"] == ["rerank"] and result["ids"] == t["fusedIds"]
        elif error in ("query", "document"):
            assert t["vectorBackend"] == "unavailable" and t["degraded"] and cloud.calls == 0
            cloud.error = None
            assert not (await r.sync([]))["degraded"]
        else:
            assert result["ids"] == t["fusedIds"][::-1] and t["reranker"] == "cloud"
        r.rerank = False
        calls = cloud.calls
        assert (await r.search("安静", ["U102", "U103"]))["trace"]["reranker"] == "disabled"
        assert cloud.calls == calls
        await r.close()

    asyncio.run(check())


def test_unavailable_sql_never_exposes_driver_message(monkeypatch):
    def fail(_):
        raise ConnectionError("internal diagnostic")

    monkeypatch.setattr(Ngram, "connect", fail)

    async def check():
        r = Retriever(mysql_url="mysql://unavailable")
        assert (await r.start(UNITS))["degraded"] == ["mysql_sync"]
        result = await r.search("内院", ["U101", "U102"])
        assert result["trace"]["keywordBackend"] == "local-bm25"
        assert "diagnostic" not in str(result)
        await r.close()

    asyncio.run(check())


def test_rule_scope_boundary_and_abstention():
    old, current = RULES[:2]
    now = datetime.fromisoformat(current["validFrom"])
    assert "R01" not in active_rules(now, rules=[dict(old, active=True)])
    assert active_rules(now)["R01"]["version"] == 2
    assert not active_rules(now, scope="production")
    assert not active_rules(datetime.fromisoformat(current["validTo"]))

    async def check():
        r = Retriever()
        await r.start([])
        for q in ("如果临时有事，能取消吗？", "待确认能撤回吗", "已经接受能退款多少"):
            assert is_rule_query(q)
            rule = (await r.rule(q))["rule"]
            assert rule["source"].endswith("/R01?version=2") and "未规定退款金额" in rule["text"]
        for rule in active_rules().values():
            assert (await r.rule(rule["title"]))["rule"]["id"] == rule["id"]
        assert not (await r.rule("未收录的物业费减免条款"))["rule"]
        assert not is_rule_query("取消养猫，预算三千")
        await r.close()

    asyncio.run(check())


@pytest.mark.parametrize(
    "fault, expected",
    [("query", "vector_search_timeout"), ("rerank", "rerank_timeout"), ("partial", None)],
)
def test_timeout_trace_is_distinct_from_other_fallbacks(fault, expected):
    from backend.cloud import Usage
    from backend.telemetry import RunTrace

    async def check():
        cloud = Cloud()
        r = Retriever(cloud=cloud)
        await r.start(UNITS)
        cloud.error = fault
        try:
            result = await r.search("喜欢安静", ["U102", "U103"])
            trace = RunTrace("test", Usage("test"))
            trace.index(result["trace"])
            codes = [c for c in trace.public()["degraded"] if c.endswith("_timeout")]
            assert codes == ([expected] if expected else [])
        finally:
            await r.close()

    asyncio.run(check())
