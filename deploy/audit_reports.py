"""Check packaged evidence without a server, private ledger, model key or new experiment."""

import hashlib
import json
import math
from statistics import mean

from backend.parse import SYSTEM, Filters
from backend.revision import app_fingerprint
from deploy.evidence import RATES, SCALE, SUITES
from evals import acceptance, agent, compare, load
from evals.common import ROOT, latencies
from evals.diagnostics import diagnostics
from evals.diagnostics.view import render as parsing_page
from evals.langfuse_eval import evaluate, experiment_data
from evals.parsing import cases_for
from evals.parsing_suite import grades
from evals.showcase import render as showcase_page


def read(name):
    return json.loads((ROOT / "reports" / name).read_text("utf-8-sig"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest_of(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def check_diagnostics():
    data = diagnostics()
    require(data == read("diagnostics.json"), "Stored diagnostics do not match source runs")
    require(
        parsing_page() == (ROOT / "docs/parsing.html").read_text("utf8"),
        "Interactive comparison differs from first-pass results",
    )
    require(
        showcase_page() == (ROOT / "docs/showcase.html").read_text("utf8"),
        "Interactive ranking or journey differs from recorded results",
    )
    return {
        "fieldErrors": data["parsing"]["totalFieldErrors"],
        "paraphraseGroups": len(data["retrieval"]["groupMeanNdcgDelta"]),
    }


def parsing():
    frozen = read("verified/freeze.json")
    review = read("verified/prospective-review.json")
    data = read("verified/parsing-prospective.json")
    source = b"".join((ROOT / "backend" / f).read_bytes() for f in ("parse.py", "constraints.py"))
    cases = cases_for("prospective")
    digest = hashlib.sha256(
        json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    require(
        data["sourceSha256"] == frozen["sourceSha256"]
        and data["parserSha256"] == frozen["parserSha256"] == hashlib.sha256(source).hexdigest()
        and data["promptSha256"]
        == frozen["promptSha256"]
        == hashlib.sha256(SYSTEM.encode()).hexdigest()
        and data["datasetSha256"] == review["datasetSha256"] == digest
        and data["evaluatedFields"] == frozen["fields"] == list(Filters.model_fields)
        and data["split"] == "prospective"
        and len(cases) == review["records"] == 120,
        "Parsing source, prompt or sample mismatch",
    )
    result = {}
    for arm in ("local", "qwen", "combined"):
        scored = grades(data["records"], cases, arm)
        saved = data["summary"][arm]
        require(
            scored["passed"] == saved["success"]
            and scored["n"] == saved["count"]
            and saved["accuracy"] == 1 - len(scored["failures"]) / scored["n"]
            and scored["failures"] == saved["failures"],
            "Parsed state scores do not agree",
        )
        result[arm] = scored["passed"]
    return {"n": len(cases), **result}


def ranking():
    report = read("retrieval-final.json")
    replay = read("langfuse.json")
    require(
        replay["sourceRunId"] == report["runId"]
        and replay["rankingsSha256"] == digest_of("reports/retrieval-final.json")
        and replay["labelsSha256"] == digest_of("evals/retrieval/queries.jsonl")
        and not replay["mismatches"]
        and len({row["traceId"] for row in replay["rows"]}) == replay["counts"]["traces"]
        and len(replay["rows"]) == replay["counts"]["items"] == 120,
        "Langfuse replay source or trace count mismatch",
    )
    replay_scores = {(r["id"], r["arm"]): r["scores"] for r in replay["rows"]}
    require(len(replay_scores) == 120, "Duplicate replay")
    labels = (ROOT / "evals/retrieval/queries.jsonl").read_text("utf8").splitlines()
    queries = [q for line in labels if (q := json.loads(line))["split"] == "final"]
    require(
        report["valid"] and report["complete"] and not report["degraded"] and len(queries) == 40,
        "Incomplete or degraded ranking experiment",
    )
    items = experiment_data(report, queries)
    by_id = {r["id"]: r for r in report["records"]}
    results = {arm: {} for arm in ("A", "B", "C")}
    for item in items:
        meta = item["metadata"]
        arm = meta["arm"]
        row = by_id[meta["id"]]
        require(
            sorted(row["trace"]["fusedIds"]) == sorted(row["trace"]["rankedIds"]),
            "Rerank changed candidate membership",
        )
        for metric in evaluate(output=item["input"], expected_output=item["expected_output"]):
            name, value = metric["name"], metric["value"]
            require(
                math.isclose(row["arms"][arm][name], value, abs_tol=1e-8)
                and math.isclose(replay_scores[meta["id"], arm][name], value, abs_tol=1e-8),
                "Per-query score mismatch",
            )
            results[arm].setdefault(name, []).append(value)
    require(
        replay["counts"]["matchedScores"]
        == sum(len(scores) for scores in replay_scores.values())
        == sum(len(v) for scores in results.values() for v in scores.values()),
        "Replay score counts disagree",
    )
    for arm, scores in results.items():
        summary = report["summary"]["final"][arm]
        for metric, values in scores.items():
            require(
                len(values) == summary["empty" if metric == "correctEmpty" else "ranked"]
                and math.isclose(mean(values), summary[metric], abs_tol=1e-8),
                "Aggregate ranking score mismatch",
            )
    return {
        arm: {name: round(mean(values), 4) for name, values in scores.items()}
        for arm, scores in results.items()
    }


def _frozen_lite(sha):
    # Only the two archived releases used Lite. Never count one as a new Standalone run.
    return sha in {
        read("verified/agent-delivery-http.json")["appSha256"],
        read("verified/freeze.json")["appSha256"],
    }


def check_turns(data):
    frozen = _frozen_lite(data.get("appSha256") or data.get("environment", {}).get("appSha256"))
    tasks = data["tasks"]
    require([t["name"] for t in tasks] == list(agent.CASES), "Task set mismatch")
    rows = []
    for task in tasks:
        require(task["ok"] and task["noBookings"], "Incomplete or unexpected task effects")
        for step, row in zip(agent.CASES[task["name"]], task["turns"], strict=True):
            run = row["run"]
            require(
                step["text"] == row["text"]
                and row["ok"]
                and all(row["checks"].values())
                and bool(row["toolChecks"])
                and all(row["toolChecks"].values())
                and agent.retrieval_evidence(
                    step, run, live=data["live"], stack=data["stack"], frozen_lite=frozen
                ),
                "Missing checks or retrieval provenance",
            )
            rows.append(row)
    summary = data["summary"]
    tools = [tool for row in rows for tool in row["run"]["tools"]]
    require(
        all(tool["name"] in {"check_units", "estimate_routes"} for tool in tools)
        and all(tool["status"] == "ok" for tool in tools)
        and summary["qwenToolCalls"] == sum(t["source"] == "qwen" for t in tools)
        and (not data["live"] or summary["qwenToolCalls"] == len(tools))
        and not any(r["run"]["degraded"] for r in rows)
        and summary["taskLatency"]
        == latencies([sum(r["ms"] for r in task["turns"]) for task in tasks])
        and summary["turnLatency"] == latencies([r["ms"] for r in rows])
        and summary["meanTaskCny"] == round(summary["usage"]["costCny"] / len(tasks), 8),
        "Inconsistent tools, timing or mean task cost",
    )
    for k, v in agent.turn_metrics(rows, [], len(rows)).items():
        require(summary[k] == v, "Turn metrics mismatch")
    require(
        len({r["run"]["runId"] for r in rows}) == len(rows)
        and len(tasks) == summary["taskPass"] == summary["tasks"]
        and sum(len(r["run"]["tools"]) for r in rows) == summary["toolCalls"],
        "Task, trace or tool counts disagree",
    )
    for key in ("calls", "inputTokens", "outputTokens", "costCny", "unsettledCny"):
        require(
            math.isclose(
                sum(r["run"]["usage"][key] for r in rows), summary["usage"][key], abs_tol=1e-8
            ),
            "Run receipts disagree with aggregate",
        )
    if data["transport"] == "loopback-http":
        for event, field in [
            ("firstProgress", "firstEventMs"),
            ("firstAnswer", "firstAnswerMs"),
        ]:
            require(
                summary[event] == latencies([r[field] for r in rows if r[field] is not None]),
                "HTTP latency mismatch",
            )
    return {"tasks": len(tasks), "turns": len(rows), "tools": summary["toolCalls"]}


def comparison(sha):
    freeze = read("verified/freeze.json")
    change = read("verified/workflow-verification.json")
    study = read("variants-release/comparison.json")
    require(
        change["appSha256"] == sha
        and change["workloadSha256"] == compare.workload_digest()
        and change["reversePatchSha256"] == digest_of("reports/verified/from-freeze.patch")
        and change["reconstructedFreeze"]
        == {k: freeze[k] for k in ("sourceSha256", "appSha256", "workloadSha256")}
        and study["workloadSha256"] == freeze["workloadSha256"]
        and set(study["arms"]) == set(compare.ARMS),
        "Workload or freeze comparison mismatch",
    )
    result = {}
    for arm in compare.ARMS:
        report = read(f"variants-release/agent-{arm}.json")
        saved = study["arms"][arm]
        counts = saved["callBreakdown"]
        require(
            report["variant"] == arm
            and report["live"]
            and report["stack"]
            and report["environment"]["appSha256"] == freeze["appSha256"]
            and report["sourceSha256"] == freeze["sourceSha256"]
            and saved == {"id": report["id"], "callBreakdown": counts, **report["summary"]}
            and sum(counts.values()) == saved["usage"]["calls"]
            and bool(counts.get("compare_skill")) == (arm == "skills")
            and bool(counts.get("route_specialist")) == (arm == "multi"),
            "Comparison arms or calls disagree",
        )
        check_turns(report)
        result[arm] = saved["usage"]["calls"]
    return result


def business(sha):
    data = read("acceptance.json")
    require(
        not data["sourceChangedDuringRun"] and data["sourceSha256"] == acceptance.fingerprint(),
        "Acceptance source mismatch",
    )
    require([c["case"] for c in data["cases"]] == sorted(acceptance.CASES), "Wrong acceptance set")
    for case in data["cases"]:
        counts = case["counts"]
        require(
            case["status"] == "passed"
            and counts["turns"] == len(case["runs"]) > 0
            and counts["holds"] == counts["activeRuns"] == 0
            and counts["bookings"] == case["businessCalls"].count("submit"),
            "Acceptance run, hold or submit count mismatch",
        )
    require(data["total"] == data["passed"] == len(data["cases"]) == 26, "Incomplete acceptance")
    result = {"acceptance": data["passed"]}
    for profile in ("local", "http"):
        report = read(f"verified/agent-delivery-{profile}.json")
        live = profile == "http"
        require(
            report["environment"]["appSha256"] == sha
            and report["stack"] == report["live"] == live
            and (not live or report["transport"] == "loopback-http"),
            "Agent version or profile mismatch",
        )
        result[profile] = check_turns(report)
    return result


def cost(report):
    require(
        report["unitsPerCny"] == SCALE
        and report["ratesPerTokenUnits"]
        == {k: {"input": i, "output": o} for k, (i, o) in RATES.items()},
        "Rate table mismatch",
    )
    for g in report["groups"]:
        if g["model"] == "amap-transit":
            continue
        rates = report["ratesPerTokenUnits"][g["model"]]
        require(
            rates["input"] * g["inputTokens"] + rates["output"] * g["outputTokens"]
            == g["costUnits"],
            "Inconsistent token cost",
        )
    total = report["total"]
    for key in ("requests", "inputTokens", "outputTokens", "costUnits", "reservedUnits"):
        require(sum(g[key] for g in report["groups"]) == total[key], "Inconsistent ledger total")
    require(
        (total["costUnits"] + total["reservedUnits"]) <= 10 * report["unitsPerCny"]
        and total["costCny"] == total["costUnits"] / report["unitsPerCny"]
        and total["reservedCny"] == total["reservedUnits"] / report["unitsPerCny"],
        "Invalid budget total",
    )
    return {
        k: total[k] for k in ("requests", "inputTokens", "outputTokens", "costCny", "reservedCny")
    }


def traces(report, sha):
    rows = report["rows"]
    cases = "search rule slots preview outdated before confirm repeat after withdraw".split()
    checks = report["checks"]
    require(
        report["appSha256"] == sha
        and [r["case"] for r in rows] == cases
        and len({r["runId"] for r in rows})
        == report["counts"]["traces"]
        == report["counts"]["scores"]
        == len(cases)
        and sum(len(r["spans"]) for r in rows) == report["counts"]["spans"]
        and checks["matchedClientLogAndExport"]
        and checks["parentLinks"]
        and checks["distinctNonRecordingParents"] == len(cases)
        and checks["sensitiveMarkerHits"] == checks["applicationsBeforeConfirmation"] == 0
        and checks["applicationsAfterReplay"] == 1
        and checks["withdrawn"],
        "Incomplete application trace evidence",
    )
    for row in rows:
        turn = row["case"] in {"search", "rule"}
        conflict = row["case"] == "outdated"
        require(
            row["spans"][0] == ("rentagent.turn" if turn else "rentagent.booking")
            and row["score"] == ("run_completed" if turn else "booking_http_ok")
            and row["httpStatus"] == (409 if conflict else 200)
            and row["value"] == int(not conflict),
            "Inconsistent runtime score",
        )
    return report["counts"]


def check_load(measured):
    for key in ("tasks", "requests"):
        require(
            load.summary(measured[key]) == measured[key[:-1] + "Summary"],
            "Load summary disagrees with observations",
        )
    for key, group, field in [
        ("tasks", "tasksByPhase", "phase"),
        ("tasks", "tasksByKind", "task"),
        ("requests", "requestsByEndpoint", "endpoint"),
        ("tasks", "soakByKind", "task"),
        ("requests", "soakRequests", "endpoint"),
    ]:
        rows = measured[key]
        if group.startswith("soak"):
            rows = [r for r in rows if r["phase"] == "soak"]
        require(load.grouped(rows, field) == measured[group], "Load subgroup mismatch")
    samples = [r for r in measured["samples"] if r["phase"] == "soak"]
    require(
        measured["soakSeconds"] >= load.DURATION
        and load.describe(samples) == measured["soakResources"]
        and measured["passed"]
        and load.workload_passed(measured),
        "Incomplete load gate or resource summary mismatch",
    )


def check_suites(suites):
    # Public reports use the suite names. Filenames refer only to private JUnit inputs.
    require(
        [s["name"] for s in suites] == list(SUITES)
        and all(
            s["tests"] == len(s["cases"]) == s["passed"] > 0
            and s["failures"] == s["skipped"] == s["errors"] == 0
            and math.isfinite(s["seconds"])
            and s["seconds"] >= 0
            and all(
                c["result"] == "passed" and math.isfinite(c["seconds"]) and c["seconds"] >= 0
                for c in s["cases"]
            )
            for s in suites
        ),
        "Failed or incomplete JUnit evidence",
    )
    return {s["name"]: s["passed"] for s in suites}


def integration(sha):
    counts = check_suites(read("tests.json")["suites"])
    measured = read("load.json")
    check_load(measured)
    require(measured["health"]["appSha256"] == sha, "Wrong load build")
    require(
        load.report_text(measured).strip() == (ROOT / "reports/load.md").read_text("utf8").strip(),
        "Load report differs from raw samples",
    )
    deployment = read("deployment.json")
    rollback = read("rollback.json")
    restore = read("restore.json")
    require(
        deployment["complete"]
        and deployment["health"]["appSha256"] == sha
        and len(deployment["checks"]) == 13
        and all(c["ok"] for c in deployment["checks"])
        and rollback["complete"]
        and rollback["restore"]["appSha256"] == sha
        and all(
            record["unchangedSession"]
            and record["unchangedDatabaseAndRedisInstances"]
            and record["healthy"] == 4
            and record["simulatedApplicationsForNewProfile"] == 0
            for record in (rollback["rollback"], rollback["restore"])
        )
        and restore["ok"]
        and restore["cleanup"] == "REMOVED"
        and len(restore["tables"]) == 8
        and all(
            table["schemaMatches"]
            and table["sourceRows"] == table["restoredRows"]
            and (not table["sourceRows"] or table["contentMatches"])
            for table in restore["tables"].values()
        ),
        "Recovery evidence incomplete",
    )
    windows = read("windows.json")
    stack = read("compose.json")
    browser = read("compose-browser.json")
    require(
        windows["cleanConfig"]
        and windows["exitCode"] == 0
        and windows["vue"]
        and windows["secondStartFoundExistingWorker"]
        and [r["units"] for r in windows["runs"]] == [["U102", "U103", "U104"], ["U102", "U103"]]
        and all(r["cloudCalls"] == 0 for r in windows["runs"])
        and windows["health"]["appSha256"] == sha
        and stack["appSha256"] == sha
        and len({s["service"] for s in stack["containers"]}) == len(stack["containers"]) == 4
        and all(s["state"] == "healthy" and not s["oomKilled"] for s in stack["containers"])
        and browser["health"]["appSha256"] == sha
        and browser["entry"] == "Nginx"
        and browser["contentType"].startswith("text/event-stream")
        and browser["retrieval"]["vectorBackend"]
        == ("milvus-lite/local-hash" if _frozen_lite(sha) else "cosine/local-hash")
        and browser["retrieval"]["keywordBackend"] == "mysql-ngram"
        and browser["bookingSteps"]
        == ["empty calendar", "reloaded draft", "REQUESTED", "WITHDRAWN"]
        and not browser["jsErrors"]
        and not browser["cloudCalls"],
        "Local launch or browser evidence mismatch",
    )
    return counts


def main():
    sha = app_fingerprint()
    checks = {
        "business": lambda: business(sha),
        "comparison": lambda: comparison(sha),
        "parsing": parsing,
        "ranking": ranking,
        "diagnostics": check_diagnostics,
        "traces": lambda: traces(read("langfuse-business.json"), sha),
        "cost": lambda: cost(read("cost.json")),
        "integration": lambda: integration(sha),
    }
    for label, check in checks.items():
        try:
            print(label, json.dumps(check(), ensure_ascii=False))
        except (OSError, KeyError, ValueError, TypeError, IndexError, load.StopRun) as exc:
            print(label, "report verification failed", type(exc).__name__)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
