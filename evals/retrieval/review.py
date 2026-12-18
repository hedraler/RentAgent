"""Build an offline blind review sheet or rescore complete queries from a checkpoint."""

import argparse
import hashlib
import json
from pathlib import Path

from .dataset import ROOT, exclusion, load
from .run import digest, scores, summary

PROJECT = ROOT.parents[1]
REPORT = PROJECT / "reports/retrieval-final.json"
PAGE = PROJECT / "docs/review.html"
ARMS = {"A": "vectorIds", "B": "fusedIds", "C": "rankedIds"}


def snapshot():
    report = json.loads(REPORT.read_text("utf8"))
    data_hash = digest(
        [ROOT / "units.jsonl", ROOT / "queries.jsonl", PROJECT / "fixtures/rules.json"]
    )
    if not (
        report["valid"]
        and report["complete"]
        and report["split"] == "final"
        and report["dataSha256"] == data_hash
    ):
        raise ValueError("Expected a complete, valid final run matching the dataset")
    units = load("units.jsonl")
    questions = [q for q in load("queries.jsonl") if q["split"] == "final"]
    tasks = {}
    for q, record in zip(questions, report["records"], strict=True):
        key = q["id"]
        ids = [u["unitId"] for u in units if exclusion(u, q["hard"]) is None]
        if ids != q["eligible"] or any(q[k] != record[k] for k in ("id", "text", "split")):
            raise ValueError(f"Candidate or query mismatch: {key}")
        trace = record["trace"]
        for field in ARMS.values():
            ranking = trace[field]
            if len(set(ranking)) != len(ranking) or not set(ranking) <= set(ids):
                raise ValueError(f"Invalid ranking: {key}/{field}")
        if set(trace["fusedIds"]) != set(trace["rankedIds"]):
            raise ValueError(f"Candidate set changed: {key}")
        if ids:
            ids.sort(key=lambda uid, k=key: hashlib.sha256(f"{k}/{uid}".encode()).digest())
            tasks[key] = {"text": q["text"], "ids": ids}
    public = ("city", "district", "monthlyRentFen", "rentalMode", "layout", "publicDescription")
    pool = {uid for task in tasks.values() for uid in task["ids"]}
    sheet = {
        "version": "review-v1-" + digest([REPORT]),
        "tasks": tasks,
        "units": {u["unitId"]: {k: u[k] for k in public} for u in units if u["unitId"] in pool},
        "emptyCount": len(questions) - len(tasks),
    }
    return sheet, report


def render(sheet):
    data = json.dumps(sheet, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    return (ROOT / "review.html").read_text("utf8").replace("<!--SHEET-->", data)


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def rescore(sheet, report, checkpoint):
    if not isinstance(checkpoint, dict) or checkpoint.get("version") != sheet["version"]:
        raise ValueError("Checkpoint version mismatch")
    labels = checkpoint.get("labels")
    tasks = sheet["tasks"]
    if not isinstance(labels, dict) or not labels.keys() <= tasks.keys():
        raise ValueError("Invalid question keys")
    for key, row in labels.items():
        if (
            not isinstance(row, dict)
            or not row.keys() <= set(tasks[key]["ids"])
            or any(type(v) is not int or v not in (0, 1, 2) for v in row.values())
        ):
            raise ValueError(f"Invalid candidate or grade: {key}")
    rows, skipped, empty = [], {}, {}
    for record in report["records"]:
        key = record["id"]
        if key not in tasks:
            empty[key] = {a: not record["trace"][field] for a, field in ARMS.items()}
            continue
        row = labels.get(key, {})
        missing = len(tasks[key]["ids"]) - len(row)
        if missing:
            skipped[key] = missing
            continue
        arms = {}
        for arm, field in ARMS.items():
            original = record["arms"][arm]
            arms[arm] = {
                **scores(row, record["trace"][field]),
                "usage": original["usage"],
                "ms": original["ms"],
            }
        rows.append({"id": key, "arms": arms})
    if not rows:
        raise ValueError("No fully labeled query")
    metrics = {}
    for arm in ARMS:
        stats = summary(rows, arm)
        metrics[arm] = {
            k: stats[k]
            for k in (
                "questions",
                "ranked",
                "empty",
                "recall10",
                "ndcg5",
                "hit3",
                "correctEmpty",
                "failures",
            )
        }
    return {
        "source": "Synthetic corpus, imported labels (authorship unverified), frozen rankings",
        "runId": report["runId"],
        "version": sheet["version"],
        "complete": not skipped,
        "scored": [r["id"] for r in rows],
        "excludedMissingCounts": skipped,
        "automaticEmptyChecksOutsideSummary": empty,
        "summary": metrics,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--build", action="store_true", help="Rebuild docs/review.html")
    options.add_argument("--score", type=Path, help="Read a checkpoint and print scores")
    args = parser.parse_args()
    try:
        sheet, report = snapshot()
        if args.build:
            PAGE.write_text(render(sheet), encoding="utf8", newline="\n")
            print(
                f"{PAGE}: {len(sheet['tasks'])} queries, {sum(len(t['ids']) for t in sheet['tasks'].values())} pairs"
            )
        else:
            checkpoint = json.loads(
                args.score.read_text("utf-8-sig"), object_pairs_hook=unique_keys
            )
            print(json.dumps(rescore(sheet, report, checkpoint), indent=2))
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
