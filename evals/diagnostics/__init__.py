"""Decompose frozen errors. No inference, new labels, database or tuning."""

from collections import Counter, defaultdict
from json import loads
from statistics import fmean

from backend.parse import Filters
from evals.common import ROOT
from evals.retrieval.run import scores


def field_errors(previous: dict, expected: dict, patch: dict) -> dict:
    before = Filters(**previous).model_dump()
    wanted = Filters(**{**previous, **expected}).model_dump()
    returned = Filters(**{**previous, **patch}).model_dump()
    errors = {}
    for field, value in wanted.items():
        if value == returned[field]:
            continue
        if value == before[field]:
            errors[field] = "unrequestedChange"
        elif returned[field] == before[field]:
            errors[field] = "unchanged"
        else:
            errors[field] = "wrongValue"
    return errors


def parse_summary(report, labels):
    sections = defaultdict(Counter)
    by_field = defaultdict(Counter)
    wrong = []
    for record, gold in zip(report["records"], labels, strict=True):
        if any(record[k] != gold[k] for k in ("id", "text", "previous", "expected")):
            raise ValueError("Different prompts or labels")
        bucket = sections["update" if record["previous"] else "initial"]
        bucket["count"] += 1
        output = record["runs"]["combined"]
        if "patch" in output:
            errors = field_errors(gold["previous"], gold["expected"], output["patch"])
            for field, kind in errors.items():
                by_field[field][kind] += 1
            bucket["wrongPatch" if errors else "correct"] += 1
            expected_errors = list(errors)
        else:
            # A clarification fails the task. Do not count 23 imaginary field errors.
            bucket["noPatch"] += 1
            errors = {}
            expected_errors = ["invalid_response"]
        if output["errors"] != expected_errors or output["ok"] != (not expected_errors):
            raise ValueError("Stored parser judgment disagrees with final state")
        if expected_errors:
            wrong.append({"id": record["id"], "path": record["parser"], "fields": errors})
    if [r["id"] for r in wrong] != report["summary"]["combined"]["failures"]:
        raise ValueError("Failure set mismatch")
    return {
        "cohorts": dict(sections),
        "errorsByField": dict(by_field),
        "totalFieldErrors": sum(row.total() for row in by_field.values()),
        "failures": wrong,
    }


def ceilings(grades, candidates):
    """Upper bounds use oracle label order and are never returned by the application."""
    positives = sum(value > 0 for value in grades.values())
    if not positives or len(set(candidates)) != len(candidates) or set(candidates) - grades.keys():
        raise ValueError("Requires graded, unique candidates and at least one positive")
    best_possible = sorted(candidates, key=grades.get, reverse=True)
    best_scores = scores(grades, best_possible)
    return {
        "relevant": positives,
        "recallLimitAt10": min(10, positives) / positives,
        "candidateRecallLimitAt10": best_scores["recall10"],
        "candidateNdcgLimitAt5": best_scores["ndcg5"],
    }


def ranking_summary(report, labels):
    by_id = {q["id"]: q for q in labels if q["split"] == "final"}
    if not (report["complete"] and report["valid"] and not report["degraded"]):
        raise ValueError("Ranking must be a complete healthy measurement")
    results, pair_deltas = [], defaultdict(list)
    for row in report["records"]:
        q = by_id.pop(row["id"])
        if row["text"] != q["text"] or row["group"] != q["group"]:
            raise ValueError("Different ranking request")
        trace = row["trace"]
        fused, ranked = trace["fusedIds"], trace["rankedIds"]
        if sorted(fused) != sorted(ranked):
            raise ValueError("Candidate membership changed")
        grades = q["grades"]
        if not any(grades.values()):
            if fused or q["eligible"]:
                raise ValueError("Empty case is not hard-filtered")
            continue
        b, c = (scores(grades, ids) for ids in (fused, ranked))
        bounds = ceilings(grades, fused)
        delta = c["ndcg5"] - b["ndcg5"]
        pair_deltas[q["group"]].append(delta)
        results.append(
            {
                "id": q["id"],
                "group": q["group"],
                **bounds,
                "measuredRecallAt10": c["recall10"],
                "measuredNdcgAt5": c["ndcg5"],
                "rerankNdcgDelta": delta,
            }
        )
    if by_id or not results or any(len(v) != 2 for v in pair_deltas.values()):
        raise ValueError("Missing query or incomplete paraphrase group")
    pair_means = {k: round(fmean(v), 8) for k, v in sorted(pair_deltas.items())}
    return {
        "rankedQueries": len(results),
        "moreThanTenRelevant": sum(r["relevant"] > 10 for r in results),
        "queryMeans": {
            k: round(fmean(r[k] for r in results), 8)
            for k in (
                "recallLimitAt10",
                "candidateRecallLimitAt10",
                "measuredRecallAt10",
                "candidateNdcgLimitAt5",
                "measuredNdcgAt5",
                "rerankNdcgDelta",
            )
        },
        "groupMeanNdcgDelta": pair_means,
        "groupCountByDirection": dict(
            Counter("up" if v > 0 else "down" if v < 0 else "same" for v in pair_means.values())
        ),
        "rows": results,
    }


def diagnostics():
    parsed = loads((ROOT / "reports/verified/parsing-prospective.json").read_text("utf8"))
    cases = loads((ROOT / "evals/prospective.json").read_text("utf8"))
    ranked = loads((ROOT / "reports/retrieval-final.json").read_text("utf8"))
    labels = (ROOT / "evals/retrieval/queries.jsonl").read_text("utf8").splitlines()
    return {
        "parsingSourceRun": parsed["id"],
        "rankingSourceRun": ranked["runId"],
        "parsing": parse_summary(parsed, cases),
        "retrieval": ranking_summary(ranked, [loads(line) for line in labels if line]),
    }
