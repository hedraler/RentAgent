import json

import pytest

from evals.retrieval.dataset import load
from evals.retrieval.review import PAGE, render, rescore, snapshot, unique_keys


@pytest.fixture(scope="module")
def frozen():
    return snapshot()


def test_sheet_is_blind_and_current(frozen):
    sheet, _ = frozen
    assert sheet["emptyCount"] == 6
    assert len(sheet["tasks"]) == 34
    assert sum(len(t["ids"]) for t in sheet["tasks"].values()) == 2058
    html = PAGE.read_text("utf8")
    assert html == render(sheet)
    for field in ("grades", "prefer", "facts", "vectorIds", "rankedIds", "fusedIds"):
        assert f'"{field}":' not in html
    q = next(q for q in load("queries.jsonl") if q["id"] == "Q21")
    assert sorted(sheet["tasks"]["Q21"]["ids"]) == q["eligible"]
    assert sheet["tasks"]["Q21"]["ids"] != q["eligible"]


def test_partial_query_never_counts_as_zero(frozen):
    sheet, report = frozen
    a = report["records"][0]["trace"]["vectorIds"][0]
    labels = {"Q21": {a: 2}}
    checkpoint = {"version": sheet["version"], "labels": labels}
    with pytest.raises(ValueError, match="fully"):
        rescore(sheet, report, checkpoint)
    labels["Q21"] = {uid: 2 if uid == a else 0 for uid in sheet["tasks"]["Q21"]["ids"]}
    labels["Q22"] = {a: 0}
    result = rescore(sheet, report, checkpoint)
    assert result["scored"] == ["Q21"]
    assert not result["complete"]
    assert result["excludedMissingCounts"]["Q22"] == 131
    assert len(result["automaticEmptyChecksOutsideSummary"]) == 6
    assert result["summary"]["A"]["ndcg5"] == 1
    assert result["summary"]["A"]["recall10"] == 1


def test_frozen_metrics_match_rule_baseline_in_memory_only(frozen):
    sheet, report = frozen
    labels = {q["id"]: q["grades"] for q in load("queries.jsonl") if q["id"] in sheet["tasks"]}
    result = rescore(sheet, report, {"version": sheet["version"], "labels": labels})
    assert result["complete"]
    for arm, stats in result["summary"].items():
        for metric in ("recall10", "ndcg5", "hit3"):
            assert stats[metric] == report["summary"]["final"][arm][metric]


@pytest.mark.parametrize(
    "labels",
    [
        {"Q01": {}},
        {"Q21": {"E001": 1}},
        {"Q21": {"E002": True}},
        {"Q21": {"E002": 3}},
        {"Q21": {"E002": 1.0}},
        {"Q21": {"E002": "0"}},
    ],
)
def test_reject_invalid_labels(frozen, labels):
    sheet, report = frozen
    with pytest.raises(ValueError, match="Invalid"):
        rescore(sheet, report, {"version": sheet["version"], "labels": labels})


def test_version_and_duplicates(frozen):
    with pytest.raises(ValueError, match="version"):
        rescore(*frozen, {"version": "other", "labels": {}})
    with pytest.raises(ValueError, match="Duplicate"):
        json.loads('{"E002":1,"E002":2}', object_pairs_hook=unique_keys)
