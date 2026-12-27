import asyncio
import json
from collections import Counter

import pytest

from backend import cloud
from backend.retrieval import rrf
from evals.retrieval.dataset import ROOT, corpus, load, queries
from evals.retrieval.run import digest, evaluate, scores, summary


def test_reproducible_labels_split_and_coverage():
    units = load("units.jsonl")
    rows = load("queries.jsonl")
    assert units == list(corpus()) and len(units) == 144
    assert rows == list(queries(units))
    assert Counter(q["split"] for q in rows) == {"dev": 20, "final": 40}
    assert len({(q["split"], q["group"]) for q in rows}) == len({q["group"] for q in rows}) == 30
    assert {q["category"] for q in rows} == {
        "明确条件",
        "语义偏好",
        "同义表达",
        "否定条件",
        "多条件组合",
        "无结果",
    }
    for q in rows:
        excluded = [uid for ids in q["excluded"].values() for uid in ids]
        assert sorted(excluded + q["eligible"]) == sorted(u["unitId"] for u in units)
        assert q["eligible"] == list(q["grades"])
        assert (q["category"] == "无结果") == (not any(q["grades"].values()))


def test_metrics_use_grades_and_reject_unqualified_hits():
    grades = {"a": 2, "b": 1, "c": 0}
    assert scores(grades, ["a", "b"])["ndcg5"] == 1
    assert scores(grades, ["b", "a"])["ndcg5"] < 1
    assert scores(grades, ["c", "a"])["recall10"] == 0.5
    assert scores(grades, ["c"])["failure"] == "candidate_miss"
    assert scores({}, []) == {"correctEmpty": True, "failure": None}
    assert not scores({"a": 0}, ["a"])["correctEmpty"]
    with pytest.raises(ValueError):
        scores(grades, ["a", "a"])
    with pytest.raises(ValueError):
        scores(grades, ["x"])


def test_ndcg_keeps_the_frozen_reports_accumulation_order():
    # The final digit differs if a runtime switches to compensated summation.
    grades = dict(zip("abcde", [1, 2, 2, 2, 2], strict=True))
    assert scores(grades, list(grades))["ndcg5"] == 0.8480742992651265


def test_offline_full_experiment(tmp_path, monkeypatch):
    async def no_cloud(*args, **kwargs):
        raise AssertionError("Unexpected billable call")

    monkeypatch.setattr(cloud, "embed", no_cloud)
    monkeypatch.setattr(cloud, "rerank", no_cloud)
    data = asyncio.run(evaluate(index_dir=tmp_path))
    assert data["valid"] and data["complete"] and data["totalUsage"]["calls"] == 0
    assert data["summary"]["final"]["B"]["ranked"] == 34
    assert data["summary"]["final"]["C"]["empty"] == 6
    for row in data["records"]:
        t = row["trace"]
        assert len(t["vectorIds"]) <= 20 and len(t["keywordIds"]) <= 20 and len(t["fusedIds"]) <= 30
        assert set(t["fusedIds"]) == set(t["rankedIds"])
        assert row["arms"]["A"]["ms"] <= row["arms"]["B"]["ms"] <= row["arms"]["C"]["ms"]


def test_saved_report_replays_against_frozen_corpus():
    report = json.loads((ROOT / "offline.json").read_text("utf8"))
    assert report["valid"] and report["complete"] and report["totalUsage"]["calls"] == 0
    assert report["dataSha256"] == digest(
        [
            ROOT / "units.jsonl",
            ROOT / "queries.jsonl",
            ROOT.parents[1] / "fixtures/rules.json",
        ]
    )
    records = report["records"]
    for q, observation in zip(load("queries.jsonl"), records, strict=True):
        assert q["id"] == observation["id"] and q["text"] == observation["text"]
        t = observation["trace"]
        assert not t["degraded"]
        if q["eligible"]:
            assert t["vectorBackend"] == "milvus-lite/local-hash"
            assert t["keywordBackend"] == "mysql-ngram"
        assert t["fusedIds"] == rrf(t["vectorIds"], t["keywordIds"])[:30]
        assert sorted(t["fusedIds"]) == sorted(t["rankedIds"])
        for arm, field in zip("ABC", ["vectorIds", "fusedIds", "rankedIds"], strict=True):
            expected = scores(q["grades"], t[field])
            # Windows and Linux libm differ by a few ULPs on log2; keep labels and all other fields exact.
            for key, value in expected.items():
                actual = observation["arms"][arm][key]
                if key == "ndcg5" and value is not None:
                    assert abs(actual - value) <= 1e-14
                else:
                    assert actual == value
    for split in ("dev", "final"):
        rows = [r for r in records if r["split"] == split]
        assert report["summary"][split] == {arm: summary(rows, arm) for arm in "ABC"}
