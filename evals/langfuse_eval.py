"""Local Langfuse experiment over frozen retrieval traces, without model calls."""

import hashlib
import json
import math
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from statistics import mean
from uuid import uuid4

import httpx
from langfuse import Langfuse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

ROOT = Path(__file__).resolve().parents[1]
RANKINGS = ROOT / "reports/retrieval-final.json"
LABELS = ROOT / "evals/retrieval/queries.jsonl"
ARMS = {"A": "vectorIds", "B": "fusedIds", "C": "rankedIds"}
METRICS = ("recall10", "ndcg5", "hit3")


def evaluate(*, output, expected_output, **kwargs):
    grades = expected_output
    if len(output) != len(set(output)) or not set(output) <= grades.keys():
        raise ValueError("Invalid ranking")
    relevant = sum(g > 0 for g in grades.values())
    if not relevant:
        return [{"name": "correctEmpty", "value": int(not output)}]

    def gain(values):
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(values[:5]))

    values = [grades[uid] for uid in output]
    return [
        {"name": "recall10", "value": sum(g > 0 for g in values[:10]) / relevant},
        {"name": "ndcg5", "value": gain(values) / gain(sorted(grades.values(), reverse=True))},
        {"name": "hit3", "value": int(any(values[:3]))},
    ]


def experiment_data(report, labels):
    queries = {q["id"]: q for q in labels}
    records = report["records"]
    if (
        len(queries) != len(labels)
        or len(records) != len(queries)
        or {r["id"] for r in records} != queries.keys()
    ):
        raise ValueError("Missing or duplicate query")
    data = []
    for row in records:
        q = queries[row["id"]]
        if row["split"] != "final" or row["text"] != q["text"]:
            raise ValueError("Query does not match final labels")
        for arm, field in ARMS.items():
            data.append(
                {
                    "input": row["trace"][field],
                    "expected_output": q["grades"],
                    "metadata": {"id": q["id"], "arm": arm},
                }
            )
    return data


def replay(*, item):
    return item["input"]


def local_experiment(data):
    received = []
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"service.name": "rentagent-eval"}))
    base = "http://127.0.0.1:1"

    def ingest(request):
        if request.method != "POST" or str(request.url) != base + "/api/public/ingestion":
            raise ValueError("Unexpected SDK request")
        received.extend(
            e["body"] for e in json.loads(request.content)["batch"] if e["type"] == "score-create"
        )
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(ingest), trust_env=False) as http:
        sdk = Langfuse(
            public_key=uuid4().hex,
            secret_key=uuid4().hex,
            base_url=base,
            httpx_client=http,
            tracer_provider=provider,
            span_exporter=exporter,
            environment="offline",
            tracing_enabled=True,
            sample_rate=1,
            flush_at=64,
            flush_interval=0.2,
        )
        try:
            result = sdk.run_experiment(
                name="rentagent-retrieval",
                data=data,
                task=replay,
                evaluators=[evaluate],
                max_concurrency=4,
            )
            sdk.flush()
            spans = exporter.get_finished_spans()
        finally:
            sdk.shutdown()
            provider.shutdown()
    traces = {format(span.context.trace_id, "032x") for span in spans}
    rows, expected = [], Counter()
    for item in result.item_results:
        scores = {ev.name: ev.value for ev in item.evaluations}
        keys = set(METRICS) if any(item.item["expected_output"].values()) else {"correctEmpty"}
        if set(scores) != keys or item.trace_id not in traces:
            raise ValueError("Incomplete evaluation or missing span")
        rows.append({**item.item["metadata"], "traceId": item.trace_id, "scores": scores})
        expected.update((item.trace_id, key, value) for key, value in scores.items())
    actual = Counter((s["traceId"], s["name"], s["value"]) for s in received)
    if (
        expected != actual
        or len(rows) != len(data)
        or len({row["traceId"] for row in rows}) != len(data)
    ):
        raise ValueError("SDK score or trace mismatch")
    return rows, {
        "items": len(rows),
        "traces": len(traces),
        "spans": len(spans),
        "matchedScores": len(received),
    }


def run():
    raw, source = RANKINGS.read_bytes(), LABELS.read_bytes()
    report = json.loads(raw)
    labels = [q for q in map(json.loads, source.splitlines()) if q["split"] == "final"]
    rows, counts = local_experiment(experiment_data(report, labels))
    scores = {(r["id"], r["arm"]): r["scores"] for r in rows}
    summary = {}
    for arm in ARMS:
        items = [scores[q["id"], arm] for q in labels]
        empty = sum("correctEmpty" in s for s in items)
        summary[arm] = {
            "ranked": len(items) - empty,
            "empty": empty,
            **{
                k: round(mean(s[k] for s in items if k in s), 8) for k in (*METRICS, "correctEmpty")
            },
        }
    # Compare only after collecting the independently calculated SDK scores.
    mismatches = []
    for record in report["records"]:
        for arm in ARMS:
            for key, value in scores[record["id"], arm].items():
                if not math.isclose(value, record["arms"][arm][key], abs_tol=1e-12):
                    mismatches.append([record["id"], arm, key])

    cases = []
    for q in labels:
        uid, grades = q["id"], q["grades"]
        if not any(grades.values()):
            continue
        trace = next(r["trace"] for r in report["records"] if r["id"] == uid)
        cases.append(
            {
                "id": uid,
                "text": q["text"],
                "deltaCminusB": scores[uid, "C"]["ndcg5"] - scores[uid, "B"]["ndcg5"],
                "bestGrade": max(grades.values()),
                "top5": {a: [[x, grades[x]] for x in trace[f][:5]] for a, f in ARMS.items()},
            }
        )
    return {
        "mode": "local SDK / in-memory spans / HTTPX MockTransport",
        "langfuse": version("langfuse"),
        "sourceRunId": report["runId"],
        "rankingsSha256": hashlib.sha256(raw).hexdigest(),
        "labelsSha256": hashlib.sha256(source).hexdigest(),
        "counts": counts,
        "summary": summary,
        "mismatches": mismatches,
        "largestGain": max(cases, key=lambda c: c["deltaCminusB"]),
        "largestDrop": min(cases, key=lambda c: c["deltaCminusB"]),
        "rows": rows,
    }


if __name__ == "__main__":
    result = run()
    (ROOT / "reports/langfuse.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(result["counts"], result["summary"])
    if result["mismatches"]:
        raise SystemExit("Scores diverge from the original report")
