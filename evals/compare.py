"""Run full baseline, compare skill and route specialist on exactly the same cases."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from .agent import CASES
from .common import ROOT, save

ARMS = ("baseline", "skills", "multi")


def workload_digest():
    paths = [
        *ROOT.joinpath("backend").rglob("*.py"),
        *ROOT.joinpath("fixtures").glob("*.json"),
        ROOT / "evals/agent.py",
        ROOT / "evals/common.py",
        ROOT / "evals/variants.py",
        ROOT / "evals/skills/compare-rentals/SKILL.md",
    ]
    sha = hashlib.sha256()
    for path in sorted(paths):
        sha.update(path.relative_to(ROOT).as_posix().encode())
        sha.update(path.read_text("utf8").encode())
    return sha.hexdigest()


def compare(folder):
    results = {}
    digest = workload_digest()
    for arm in ARMS:
        file = folder / f"agent-{arm}.json"
        args = [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "evals.agent",
            "--live",
            "--stack",
            "--variant",
            arm,
            "--output",
            str(file),
        ]
        code = subprocess.run(args, cwd=ROOT, check=False).returncode
        data = json.loads(file.read_text("utf8"))
        if (
            code not in (0, 1)
            or data["variant"] != arm
            or [task["name"] for task in data["tasks"]] != list(CASES)
            or data["summary"]["actualTurns"] != data["summary"]["turns"]
        ):
            raise RuntimeError(f"Incomplete experiment for {arm}")
        if workload_digest() != digest:
            raise RuntimeError("Application or workload changed during study")
        env = data["environment"]
        if not (
            env["parser"] == "qwen"
            and env["storage"] == "mysql"
            and env["cache"] == "redis"
            and env["mcp"] == "stdio"
            and env["vectors"] == "cloud"
            and not env["index"]["degraded"]
        ):
            raise RuntimeError("Incomplete stack")
        import sqlite3
        from contextlib import closing

        from backend.cloud import ledger_path

        run_ids = [row["run"]["runId"] for task in data["tasks"] for row in task["turns"]]
        with closing(sqlite3.connect(ledger_path())) as db:
            placeholders = ",".join("?" for _ in run_ids)
            counts = dict(
                db.execute(
                    "SELECT kind,count(*) FROM usage WHERE run_id IN ("
                    + placeholders
                    + ") GROUP BY kind",
                    run_ids,
                )
            )
        observed = sum(counts.values())
        if observed != data["summary"]["usage"]["calls"]:
            raise RuntimeError("Ledger count mismatch")
        results[arm] = {"id": data["id"], "callBreakdown": counts, **data["summary"]}
        if arm == "skills" and not counts.get("compare_skill"):
            raise RuntimeError("No skill execution")
        if arm == "multi" and not counts.get("route_specialist"):
            raise RuntimeError("No route analysis execution")
    report = {
        "workloadSha256": digest,
        "arms": results,
        "method": "One sequential pass per arm. Same 16 tasks, fresh route-cache namespace; no user wait or ingestion.",
    }
    save(folder / "comparison.json", report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true", required=True)
    ap.add_argument("--output-dir", type=Path, default=Path("reports/variants"))
    compare(ap.parse_args().output_dir.resolve())
