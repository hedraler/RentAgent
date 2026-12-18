import math

import pytest

from evals.langfuse_eval import evaluate, experiment_data, run


def scores(ranking, grades):
    return {x["name"]: x["value"] for x in evaluate(output=ranking, expected_output=grades)}


def test_independent_cutoffs_and_gain():
    grades = {str(i): 0 for i in range(12)}
    grades.update({"3": 1, "4": 2, "5": 2, "10": 1})
    result = scores(list(grades), grades)
    ideal = 3 + 3 / math.log2(3) + 0.5 + 1 / math.log2(5)
    assert result["ndcg5"] == pytest.approx((1 / math.log2(5) + 3 / math.log2(6)) / ideal)
    assert result["hit3"] == 0
    assert result["recall10"] == 0.75
    assert scores([], {}) == {"correctEmpty": 1}
    assert scores(["x"], {"x": 0}) == {"correctEmpty": 0}
    assert scores([], {"x": 1}) == {"hit3": 0, "recall10": 0, "ndcg5": 0}
    for ranking in (["x", "x"], ["z"]):
        with pytest.raises(ValueError):
            scores(ranking, {"x": 1})


def test_build_without_saved_scores():
    q = {"id": "Q", "split": "final", "text": "test"}
    row = {**q, "trace": {"vectorIds": [], "fusedIds": ["x"], "rankedIds": ["x"]}}
    labels = [{**q, "grades": {"x": 2}}]
    data = experiment_data({"records": [row]}, labels)
    assert [x["input"] for x in data] == [[], ["x"], ["x"]]
    with pytest.raises(ValueError):
        experiment_data({"records": [row, row]}, labels)


def test_real_sdk_replays_and_exports_all_scores():
    report = run()
    assert report["mismatches"] == []
    counts = report["counts"]
    assert counts["traces"] == counts["items"] == 120
    assert counts["matchedScores"] == 3 * (34 * 3 + 6)
    assert counts["spans"] >= counts["traces"]
    assert report["largestGain"]["deltaCminusB"] > 0
    assert report["largestDrop"]["deltaCminusB"] < 0
