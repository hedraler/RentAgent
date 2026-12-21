"""Offline interpretation must preserve failures and distinguish theoretical ceilings."""

import json
from copy import deepcopy

import pytest

from deploy.audit_reports import check_diagnostics, read
from evals.common import ROOT
from evals.diagnostics import ceilings, field_errors, parse_summary, ranking_summary
from evals.diagnostics.view import comparison


def test_missed_clears_are_not_wrong_values():
    result = field_errors(
        {"budget": 3500, "cat": True},
        {"budget": 3200, "cat": False},
        {"budget": 3300, "quiet": True},
    )
    assert result == {"budget": "wrongValue", "cat": "unchanged", "quiet": "unrequestedChange"}


def test_no_patch_is_one_failed_task_not_many_field_errors():
    labels = [{"id": "N01", "text": "样本", "previous": {}, "expected": {"budget": 3000}}]
    reply = {"ok": False, "errors": ["invalid_response"]}
    records = [{**labels[0], "runs": {"combined": reply}, "parser": "clarification"}]
    report = {"records": records, "summary": {"combined": {"failures": ["N01"]}}}
    d = parse_summary(report, labels)
    assert d["cohorts"]["initial"] == {"count": 1, "noPatch": 1}
    assert d["totalFieldErrors"] == 0 and len(d["failures"]) == 1
    reply["ok"] = True
    with pytest.raises(ValueError):
        parse_summary(report, labels)


def test_candidate_bound_uses_global_denominator_and_cannot_recover_missing_units():
    grades = {str(i): 1 for i in range(19)}
    grades["best"] = 2
    result = ceilings(grades, ["0", "1", "2", "3", "4"])
    assert result["relevant"] == 20
    assert result["recallLimitAt10"] == 0.5
    assert result["candidateRecallLimitAt10"] == 0.25
    assert 0 < result["candidateNdcgLimitAt5"] < 1
    with pytest.raises(ValueError):
        ceilings(grades, ["0", "0"])


def test_grouping_requires_both_paraphrases_and_same_candidates():
    labels = [
        {"id": name, "text": name, "group": "pair", "split": "final", "grades": {"a": 2, "b": 0}}
        for name in ("q1", "q2")
    ]
    rows = [{**row, "trace": {"fusedIds": ["b", "a"], "rankedIds": ["a", "b"]}} for row in labels]
    report = {"records": rows, "complete": True, "valid": True, "degraded": []}
    assert ranking_summary(report, labels)["groupCountByDirection"] == {"up": 1}
    incomplete = deepcopy(report)
    incomplete["records"].pop()
    with pytest.raises(ValueError):
        ranking_summary(incomplete, labels)
    report["records"][0]["trace"]["rankedIds"] = ["a"]
    with pytest.raises(ValueError):
        ranking_summary(report, labels)


def test_published_breakdown_is_reproducible():
    result = check_diagnostics()
    assert result == {"fieldErrors": 35, "paraphraseGroups": 17}


def test_comparison_keeps_missing_output_separate_from_an_empty_change():
    report = read("verified/parsing-prospective.json")
    labels = json.loads((ROOT / "evals/prospective.json").read_text("utf8"))
    report["records"][0]["private"] = "omit-in-browser"
    payload = comparison(report, labels)
    by_id = {r["id"]: r for r in payload["rows"]}
    assert len(by_id) == 120 and len(payload["fields"]) == 23
    assert "private" not in by_id["N001"]
    assert by_id["N014"]["passed"] == {"local": False, "qwen": True, "combined": False}
    assert by_id["N012"]["calls"] == 0 and by_id["N012"]["patches"]["combined"] is None
    assert by_id["N119"]["patches"]["combined"] == {}
    assert by_id["N119"]["patches"]["qwen"] is None
    assert not by_id["N119"]["passed"]["combined"]
    assert (ROOT / "docs/parsing.html").is_file()


@pytest.mark.parametrize("arm", ["local", "qwen", "combined"])
def test_display_rejects_corrupted_arms_and_counts(arm):
    report = read("verified/parsing-prospective.json")
    labels = json.loads((ROOT / "evals/prospective.json").read_text("utf8"))
    output = report["records"][0]["runs"][arm]
    output["ok"] = not output["ok"]
    with pytest.raises(ValueError):
        comparison(report, labels)
    output["ok"] = not output["ok"]
    report["summary"][arm]["success"] += 1
    with pytest.raises(ValueError):
        comparison(report, labels)
