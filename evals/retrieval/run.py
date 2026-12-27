"""Run A/B/C in one pass. Costs and elapsed times are cumulative at each boundary."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean
from time import perf_counter
from uuid import uuid4

from backend import cloud
from backend.retrieval import Retriever
from backend.retrieval.documents import INDEX_VERSION

from .dataset import ROOT, exclusion, load


def scores(grades, ranked):
    if len(ranked) != len(set(ranked)) or not set(ranked) <= grades.keys():
        raise ValueError("duplicate or unqualified result")
    relevant = {uid for uid, grade in grades.items() if grade > 0}
    if not relevant:
        return {
            "correctEmpty": not ranked,
            "failure": None if not ranked else "false_positive",
        }

    def dcg(values):
        # Reproduce published pre-3.12 scores bit for bit. Python's builtin
        # floating sum changed across runtimes. Keep the original left fold
        # for both the ideal and the observed list, without rounding or epsilon.
        total = 0.0
        for i, v in enumerate(values[:5]):
            total += (2**v - 1) / math.log2(i + 2)
        return total

    ideal = dcg(sorted(grades.values(), reverse=True))
    values = [grades[uid] for uid in ranked]
    hits = relevant.intersection(ranked[:10])
    failure = None
    if not relevant.intersection(ranked):
        failure = "candidate_miss"
    elif not any(values[:3]):
        failure = "top3_miss"
    elif max(values[:5]) < max(grades.values()):
        failure = "best_below_5" if max(values) == max(grades.values()) else "best_not_recalled"
    return {
        "recall10": len(hits) / len(relevant),
        "ndcg5": dcg(values) / ideal,
        "hit3": int(any(values[:3])),
        "failure": failure,
    }


def summary(records, arm):
    trials = [r["arms"][arm] for r in records]
    ranked = [t for t in trials if "ndcg5" in t]
    empty = [t for t in trials if "correctEmpty" in t]

    def mean(rows, key):
        return round(fmean(row[key] for row in rows), 8) if rows else None

    return {
        "questions": len(trials),
        "ranked": len(ranked),
        "empty": len(empty),
        **{key: mean(ranked, key) for key in ("recall10", "ndcg5", "hit3")},
        "correctEmpty": mean(empty, "correctEmpty"),
        "p95Ms": sorted(t["ms"] for t in trials)[math.ceil(0.95 * len(trials)) - 1],
        "failures": {
            r["id"]: r["arms"][arm]["failure"] for r in records if r["arms"][arm]["failure"]
        },
    }


def digest(files):
    sha = hashlib.sha256()
    for path in sorted(files):
        sha.update(path.name.encode())
        sha.update(path.read_text("utf8").encode())
    return sha.hexdigest()


async def evaluate(
    *,
    split="all",
    use_cloud=False,
    mysql_url=None,
    milvus=False,
    index_dir=None,
    limit=None,
):
    units = load("units.jsonl")
    questions = [q for q in load("queries.jsonl") if split == "all" or q["split"] == split][:limit]
    run_id = uuid4().hex
    source = ROOT.parents[1] / "backend"
    report = {
        "runId": run_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "indexVersion": INDEX_VERSION,
        "data": "synthetic / rule-generated grades / no human review",
        "units": len(units),
        "os": platform.system(),
        "python": platform.python_version(),
        "split": split,
        "dataSha256": digest(
            [
                ROOT / "units.jsonl",
                ROOT / "queries.jsonl",
                source.parent / "fixtures/rules.json",
            ]
        ),
        "codeSha256": digest(
            [
                *ROOT.glob("*.py"),
                *(source / "retrieval").glob("*.py"),
                source / "cloud.py",
            ]
        ),
        "embedding": "text-embedding-v4" if use_cloud else "local-hash",
        "reranker": "qwen3-rerank" if use_cloud else "local-lexical",
        "mysql": bool(mysql_url),
        "milvus": milvus,
        "method": "A vector top20, B RRF(60, A+keyword top20) top30, C reorder B. Cumulative elapsed time.",
        "records": [],
    }
    retriever = Retriever(
        index_dir,
        cloud=cloud if use_cloud else None,
        mysql_url=mysql_url,
        milvus=milvus,
        timeout=20,
    )
    try:
        with cloud.collect_usage(run_id + "-index") as usage:
            start = perf_counter()
            sync = await retriever.start(units)
            if not retriever.matches_snapshot(units):
                raise ValueError(
                    "Stale or unrelated index. Use a separate --index-dir for this corpus."
                )
            report["index"] = {
                **sync,
                "usage": usage.summary(),
                "ms": round(1000 * (perf_counter() - start), 3),
            }
        for q in questions:
            ids = [u["unitId"] for u in units if exclusion(u, q["hard"]) is None]
            if ids != q["eligible"]:
                raise ValueError(f"unexpected eligible ids for {q['id']}")
            with cloud.collect_usage(run_id + "-" + q["id"]) as usage:
                retriever.meter = usage.summary
                result = await retriever.search(q["text"], ids)
                trace = result["trace"]
                before = result.get("beforeRerankUsage") or usage.summary()
                times = trace["timingsMs"]
                arms = {}
                for arm, field, step in [
                    ("A", "vectorIds", "vector"),
                    ("B", "fusedIds", "hybrid"),
                    ("C", "rankedIds", "total"),
                ]:
                    ranking = trace[field]
                    arms[arm] = {
                        **scores(q["grades"], ranking),
                        "ms": times.get(step, times["total"]),
                        "usage": usage.summary() if arm == "C" else before,
                    }
                if sorted(trace["rankedIds"]) != sorted(trace["fusedIds"]):
                    raise ValueError("C changed the candidate set")
                record = {k: q[k] for k in ("id", "text", "group", "category", "split")}
                report["records"].append({**record, "arms": arms, "trace": trace})
    finally:
        await retriever.close()
    records = report["records"]
    report["degraded"] = [r["id"] for r in records if r["trace"]["degraded"]]
    report["valid"] = not (report["degraded"] or report["index"]["degraded"])
    report["complete"] = len(records) == {"dev": 20, "final": 40, "all": 60}[split]
    report["summary"] = {}
    for part in ("dev", "final"):
        rows = [r for r in records if r["split"] == part]
        if rows:
            report["summary"][part] = {arm: summary(rows, arm) for arm in "ABC"}
    query_usage = [r["arms"]["C"]["usage"] for r in records]
    # The other two measurements are checkpoints in this pass. Do not bill them twice.
    report["totalUsage"] = {
        key: round(sum(r[key] for r in [*query_usage, report["index"]["usage"]]), 8)
        for key in report["index"]["usage"]
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cloud", action="store_true", help="BILLABLE cloud embedding and reranking"
    )
    parser.add_argument("--mysql", action="store_true", help="Use RENT_MYSQL_URL for FULLTEXT")
    parser.add_argument(
        "--milvus",
        action="store_true",
        help="Use a dedicated Milvus Standalone service for this evaluation",
    )
    parser.add_argument("--index-dir", type=Path)
    parser.add_argument("--split", choices=["dev", "final", "all"], default="all")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--limit", type=int, help="Smoke test on the first N cases")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.cloud or args.mysql:
        from evals.common import configure

        configure(live=args.cloud, stack=args.mysql)
    mysql_url = os.getenv("RENT_MYSQL_URL") if args.mysql else None
    if args.mysql and not mysql_url:
        parser.error("--mysql requires RENT_MYSQL_URL")
    path = args.index_dir or Path("runtime") / ("eval-cloud" if args.cloud else "eval-local")
    if not args.output:
        args.output = Path("runtime") / (
            "retrieval-cloud.json" if args.cloud else "retrieval-local.json"
        )
    data = asyncio.run(
        evaluate(
            split=args.split,
            use_cloud=args.cloud,
            mysql_url=mysql_url,
            milvus=args.milvus,
            index_dir=path,
            limit=args.limit,
        )
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8")
    print(
        json.dumps(
            {k: data[k] for k in ("valid", "degraded", "summary", "totalUsage")},
            ensure_ascii=False,
        )
    )
    if not data["valid"]:
        raise SystemExit("Degraded backend. Results saved for diagnosis only.")


if __name__ == "__main__":
    main()
