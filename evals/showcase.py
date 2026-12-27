"""Generate a portable interview report from measured records, with no runtime network calls."""

from __future__ import annotations

import json
from pathlib import Path

from .common import ROOT
from .retrieval.run import scores, summary

FIELDS = {"A": "vectorIds", "B": "fusedIds", "C": "rankedIds"}


def read(path):
    return json.loads((ROOT / path).read_text("utf-8-sig"))


def lines(name):
    data = (ROOT / "evals/retrieval" / name).read_text("utf8")
    return [json.loads(line) for line in data.splitlines() if line]


def ranking_data():
    source = read("reports/retrieval-final.json")
    labels = {q["id"]: q for q in lines("queries.jsonl") if q["split"] == "final"}
    entries = source["records"]
    if not (source["valid"] and source["complete"] and source["milvus"] and source["mysql"]):
        raise ValueError("The final live comparison must be complete and healthy.")
    if set(labels) != {r["id"] for r in entries} or len(labels) != len(entries):
        raise ValueError("Different held-out queries")
    comparison = {arm: summary(entries, arm) for arm in FIELDS}
    # Older frozen exports also recorded cost aggregates. Recompute those
    # two fields from their own receipts, without changing live metering.
    recorded = source["summary"]["final"]
    if any("averageCny" in row or "unsettledCny" in row for row in recorded.values()):
        from statistics import fmean

        for arm, row in comparison.items():
            usage = [entry["arms"][arm]["usage"] for entry in entries]
            row["averageCny"] = round(fmean(item["costCny"] for item in usage), 8)
            row["unsettledCny"] = round(sum(item["unsettledCny"] for item in usage), 8)
    if comparison != recorded:
        raise ValueError("Summary mismatch")
    keys, queries = set(), []
    for r in entries:
        q = labels[r["id"]]
        ranking = {arm: r["trace"][field] for arm, field in FIELDS.items()}
        if set(ranking["B"]) != set(ranking["C"]) or q["text"] != r["text"]:
            raise ValueError("Candidate or question changed")
        shown = {uid for ids in ranking.values() for uid in ids[:5]}
        keys.update(shown)
        values = {}
        for arm, ids in ranking.items():
            checked = scores(q["grades"], ids)
            if any(r["arms"][arm][k] != v for k, v in checked.items()):
                raise ValueError("Incorrect grade or ranking")
            values[arm] = checked.get("ndcg5")
        queries.append(
            {
                "id": r["id"],
                "text": r["text"],
                "category": r["category"],
                "eligible": len(q["eligible"]),
                "positive": sum(v > 0 for v in q["grades"].values()),
                "grades": {uid: q["grades"][uid] for uid in sorted(shown)},
                "rank": ranking,
                "scores": values,
                "best": [uid for uid, v in q["grades"].items() if v == 2],
            }
        )
    units = {
        u["unitId"]: {
            k: u[k]
            for k in ("district", "name", "rentalMode", "monthlyRentFen", "publicDescription")
        }
        for u in lines("units.jsonl")
        if u["unitId"] in keys
    }
    if set(units) != keys:
        raise ValueError("Public snapshot is incomplete")
    return {"questions": queries, "units": units, "summary": comparison, "n": source["units"]}


def agent_data():
    path = next(
        name
        for name in (
            "reports/verified/agent-delivery-http.json",
            "reports/verified/agent-workflow-http.json",
            "reports/verified/agent-http.json",
            "reports/release/agent-http.json",
            "reports/agent-http.json",
        )
        if (ROOT / name).is_file()
    )
    source = read(path)
    if not (source["transport"] == "loopback-http" and source["live"] and source["stack"]):
        raise ValueError("Expected metered HTTP measurements")
    task = next(t for t in source["tasks"] if t["name"] == "journey")
    journey = []
    for turn in task["turns"]:
        run = turn["run"]
        journey.append(
            {
                "question": turn["text"],
                "answer": turn["answer"],
                "steps": run["plan"],
                "id": run["runId"],
                "tools": [[t["name"], t["ids"]] for t in run["tools"]],
                "usage": run["usage"],
                "progress": turn["firstEventMs"],
                "answerMs": turn["firstAnswerMs"],
                "ms": turn["ms"],
                "rejected": run["rejected"],
                "reuse": run.get("routeReuse", {}),
            }
        )
    if not task["ok"] or len(journey) != 5:
        raise ValueError("No complete browser journey in the HTTP run")
    return {"journey": journey, "summary": source["summary"], "source": "../" + path}


def render():
    acceptance = read("reports/acceptance.json")
    if acceptance.get("sourceChangedDuringRun") or len(acceptance["cases"]) != 26:
        raise ValueError("Incomplete or mixed version acceptance report")
    payload = {
        "rag": ranking_data(),
        "agent": agent_data(),
        "acceptance": [[x["case"], x["title"], x["status"]] for x in acceptance["cases"]],
    }
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    raw = raw.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    html = Path(__file__).with_name("showcase.template.html").read_text("utf8")
    if html.count("__MEASURED_DATA__") != 1:
        raise ValueError("Missing offline data slot")
    return html.replace("__MEASURED_DATA__", raw)


if __name__ == "__main__":
    output = ROOT / "docs/showcase.html"
    output.write_text(render(), encoding="utf8", newline="\n")
    print(f"Interview report: {output.stat().st_size} bytes")
