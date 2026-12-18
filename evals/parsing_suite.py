"""Measure a frozen parser on known inputs. Do not overwrite first-pass evidence."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from backend.parse import Filters
from backend.revision import app_fingerprint

from .common import latencies, metadata, save
from .parsing import cases_for, run

SPLITS = ("dev", "holdout", "independent", "unseen", "validation", "audit", "extended-reviewed")


def grades(records, cases, arm):
    hits = 0
    failures = []
    for r, (prompt, prev, gold) in zip(records, cases, strict=True):
        if prompt != r["text"] or prev != r["previous"]:
            raise ValueError("Changed requests or ordering")
        result = r["runs"][arm]
        if "patch" in result and Filters(**{**prev, **gold}) == Filters(
            **{**prev, **result["patch"]}
        ):
            hits += 1
        else:
            failures.append(r["id"])
    return {"n": len(cases), "passed": hits, "rate": hits / len(cases), "failures": failures}


def combine(folder, live):
    reports = [json.loads((folder / f"parsing-{s}.json").read_text("utf8")) for s in SPLITS]
    for key in ("parserSha256", "promptSha256", "model", "sourceSha256"):
        if len({r[key] for r in reports}) != 1:
            raise ValueError("Parser or evaluation code changed")
    if reports[0]["sourceSha256"] != metadata()["sourceSha256"]:
        raise ValueError("Application changed during the run")
    arms = ("local", "qwen", "combined") if live else ("local",)
    rows = []
    cases = []
    breakdown = {}
    for split, report in zip(SPLITS, reports, strict=True):
        given = cases_for(split)
        if report["split"] != split or report["evaluatedFields"] != list(Filters.model_fields):
            raise ValueError("Incompatible scoring inputs")
        if (
            report["datasetSha256"]
            != hashlib.sha256(
                json.dumps(given, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
        ):
            raise ValueError("Labels changed during run")
        breakdown[split] = {arm: grades(report["records"], given, arm) for arm in arms}
        for arm in arms:
            if breakdown[split][arm]["failures"] != report["summary"][arm]["failures"]:
                raise ValueError("Inconsistent summary")
        rows.extend(report["records"])
        cases.extend(given)
    ext = reports[-1]["records"]
    first = cases_for("extended")
    return {
        "method": "Known-set regression, 23-field exact resulting state. The last 60 requests are also rescored against the original labels without extra calls.",
        "sourceSha256": reports[0]["sourceSha256"],
        "appSha256": app_fingerprint(),
        "parserSha256": reports[0]["parserSha256"],
        "promptSha256": reports[0]["promptSha256"],
        "model": reports[0]["model"],
        "fields": list(Filters.model_fields),
        "count": len(rows),
        "started": reports[0]["started"],
        "usage": {k: round(sum(r["usage"][k] for r in reports), 7) for k in reports[0]["usage"]},
        "latency": latencies([r["ms"] for r in rows]),
        "attemptedItems": sum(r["modelAttemptedItems"] for r in reports),
        "clarifications": [i for r in reports for i in r["clarifications"]],
        "fallback": [i for r in reports for i in r["fallback"]],
        "breakdown": breakdown,
        "extendedOriginal": {arm: grades(ext, first, arm) for arm in arms},
        "allOriginal": {arm: grades(rows, [*cases[: -len(first)], *first], arm) for arm in arms},
        "allReviewed": {arm: grades(rows, cases, arm) for arm in arms},
    }


async def measure(folder: Path, live: bool):
    for split in SPLITS:
        await run(live, folder / f"parsing-{split}.json", split)
    report = combine(folder, live)
    save(folder / "summary.json", report)
    print(
        json.dumps(
            {k: report[k] for k in ("usage", "fallback", "allReviewed", "allOriginal")},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", help="Use metered model calls")
    ap.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()
    asyncio.run(measure(args.output_dir, args.live))
