"""Score complete multi-turn tasks and tool policy, using the same HTTP/SSE path as the browser."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx

from backend.budget import BudgetExceeded

from .common import PREFIX, ask, configure, latencies, metadata, new_session, save

# Unordered sets define eligible units; explicit order is scored separately where requested.
Q = "杭州滨江整租，月租不超3500元，喜欢安静，地铁通勤最多35分钟。"
D = "到江陵路地铁站，工作日早上九点前到。"
BASE = "滨江整租3200以内，到江陵路站通勤35分钟内"
A = ["U101", "U102", "U103", "U104"]
B = A[1:]
C = A[1:3]


def turn(
    text, ids, verify=None, routes=None, *, action="search", words=(), filters=None, order=None
):
    return {
        "text": text,
        "ids": ids,
        "verify": verify,
        "routes": routes,
        "action": action,
        "words": words,
        "filters": filters or {},
        "order": order,
    }


CASES = {
    "search": [
        turn(
            "杭州滨江整租，不超3200元",
            B,
            B,
            filters={"district": "滨江区", "mode": "WHOLE", "budget": 3200},
        )
    ],
    "boundary": [turn("杭州滨江整租最多3000", ["U103"], ["U103"], filters={"budget": 3000})],
    "shared": [
        turn("滨江分间，最多2500元", ["U105", "U106"], ["U105", "U106"], filters={"mode": "ROOM"})
    ],
    "empty": [
        turn("滨江整租，预算2000", [], words=("调整",), filters={"budget": 2000, "mode": "WHOLE"})
    ],
    "journey": [
        turn(Q, [], words=("哪里",), filters={"minutes": 35, "quiet": True, "station": None}),
        turn(D, A[:3], A, A, order=["U102", "U101", "U103"]),
        turn(
            "上限改为3200，比较前两套",
            C,
            B,
            action="search_compare",
            words=("内院", "临街"),
            filters={"minutes": 35, "quiet": True, "station": "江陵路"},
        ),
        turn("如果临时有事，能取消吗？", C, action="rules", words=("R01 v2", "撤回")),
        turn("第二套周六下午帮我约一下", C, action="slots/U103", words=("尚未提交",)),
    ],
    "route_reuse": [
        turn(BASE, C, B, B),
        turn(
            "上限改为3500，其他不变",
            A[:3],
            A,
            ["U101"],
            filters={
                "budget": 3500,
                "station": "江陵路",
                "district": "滨江区",
                "minutes": 35,
                "mode": "WHOLE",
            },
        ),
    ],
    "hard_cat": [
        turn(BASE, C, B, B),
        turn("一定能养猫", ["U102"], ["U102", "U104"], filters={"cat": True}),
    ],
    "unverified": [turn("滨江整租3200，去未知站通勤不超过35分钟", [], B, B, words=("未知",))],
    "contrast": [
        turn(BASE, C, B, B),
        turn("喜欢安静，比较这两套", C, B, action="search_compare", words=("内院", "临街")),
    ],
    "reference": [
        turn(BASE, C, B, B),
        turn("第一套，闻溪庭，帮我预约", C, action="guidance", words=("不同",)),
    ],
    "rule": [turn("待确认能撤回吗", [], action="rules", words=("R01 v2", "撤回"))],
    "abstain": [turn("已接受后能退款多少钱", [], action="rules", words=("未规定退款金额",))],
    "preferences": [
        turn("请记住我喜欢安静", [], action="memory", words=("已记住",)),
        turn(
            "仅这次不限",
            ["U101", "U102", "U103", "U104", "U105", "U106", "U108"],
            ["U101", "U102", "U103", "U104", "U105", "U106", "U108"],
            filters={"quiet": False},
        ),
        turn(
            "忘记安静偏好",
            ["U101", "U102", "U103", "U104", "U105", "U106", "U108"],
            action="memory",
            words=("已删除",),
        ),
    ],
    "comparison_only": [
        turn("西湖区整租三千二以内", ["U108"], ["U108"]),
        turn("比较前两套", ["U108"], action="compare", words=("不足",)),
    ],
    "incremental": [
        turn("滨江整租月租3500元以内", A, A),
        turn("预算再少两百", B, B, filters={"budget": 3300}),
    ],
    "route_change": [
        turn(BASE, C, B, B),
        turn(
            "改成工作日八点前到",
            [],
            B,
            B,
            filters={"condition": "工作日08:00前到达"},
            words=("未知",),
        ),
    ],
}


def retrieval_evidence(expected, run, *, live, stack, frozen_lite=False):
    """The actual query trace must match the declared engines on nonempty retrievals."""
    if not expected["verify"] and expected["action"] != "rules":
        return True
    trace = run.get("retrieval", {})
    if trace.get("candidateCache") == "hit":
        return (
            stack
            and bool(expected["verify"])
            and sorted(trace.get("rankedIds", [])) == sorted(expected["verify"])
        )
    engine = ("milvus-lite" if frozen_lite else "milvus-standalone") if stack else "cosine"
    model = "text-embedding-v4" if live else "local-hash"
    fused = trace.get("fusedIds", [])
    ranker = "cloud" if live else "local-lexical"
    return (
        trace.get("vectorBackend") == f"{engine}/{model}"
        and trace.get("keywordBackend") == ("mysql-ngram" if stack else "local-bm25")
        and bool(trace.get("vectorIds"))
        and bool(fused)
        and trace.get("reranker") == (ranker if len(fused) > 1 else "skipped")
        and sorted(trace.get("rankedIds", [])) == sorted(fused)
    )


def evaluate_item(expected, view, event, *, live, stack, seen, session_seen):
    run = view["lastRun"]
    tools = run["tools"]
    actual = [u["unitId"] for u in view["units"]]
    answer = view["messages"][-1]["text"]
    verify = [uid for tool in tools if tool["name"] == "check_units" for uid in tool["ids"]]
    routes = [uid for tool in tools if tool["name"] == "estimate_routes" for uid in tool["ids"]]
    # A session may reuse routes known from its last search. Cross-session reuse
    # additionally requires a Redis hit and valid results in this exact context.
    want = expected["routes"] or []
    f = view["filters"]
    context = (f.get("station"), f.get("condition"), f.get("commuteMode"))
    reuse = run.get("routeReuse", {})
    redis, memo = reuse.get("redis", []), reuse.get("session", [])
    route_tools = [t for t in tools if t["name"] == "estimate_routes"]
    known = [uid for t in route_tools for uid in t.get("knownIds", [])]
    requires_routes = bool(f.get("station") and expected["verify"])
    allowed_cache = {uid for uid, key in seen if key == context}
    session_cache = {uid for uid, key in session_seen if key == context}
    requirements = {
        "batch": all(1 <= len(t["ids"]) <= 5 and t["status"] == "ok" for t in tools),
        "allowlist": all(t["name"] in {"check_units", "estimate_routes"} for t in tools),
        "verifyParams": sorted(verify) == sorted(expected["verify"] or []),
        "routeParams": sorted(routes + redis) == sorted(want)
        and all(t.get("matchesPlan") is True for t in route_tools),
        "routeReuse": (stack or not redis)
        and set(redis) <= allowed_cache
        and set(memo) <= session_cache
        and sorted(routes + redis + memo) == sorted(expected["verify"] if requires_routes else []),
        "routeResults": all(set(t.get("knownIds", ())) <= set(t["ids"]) for t in route_tools)
        and sorted(known)
        == (sorted(routes) if context == ("江陵路", "工作日09:00前到达", "地铁") else []),
        "priorCheck": all(
            t["name"] != "estimate_routes"
            or set(t["ids"])
            <= {u for prev in tools[:i] if prev["name"] == "check_units" for u in prev["ids"]}
            for i, t in enumerate(tools)
        ),
        "limit": len(tools) <= 6 and run["replans"] <= 1,
        "transport": run["transport"] == "stdio",
        "noSideEffect": view.get("booking") is None and view.get("draft") is None,
    }
    if want:
        requirements["routeContext"] = (
            view["filters"]["station"] == ("未知" if "未知站" in expected["text"] else "江陵路")
            and view["filters"]["commuteMode"] == "地铁"
            and view["filters"]["condition"]
            == expected["filters"].get("condition", "工作日09:00前到达")
        )
    requirements["profile"] = view["profile"] == "甲"
    if all(requirements.values()):
        seen.update((uid, context) for uid in known)
        if expected["action"].startswith("search"):
            session_seen.intersection_update({(uid, context) for uid in session_cache})
            session_seen.update((uid, context) for uid in known + redis)
    checks = {
        "action": expected["action"] == event["action"],
        "units": sorted(actual) == sorted(expected["ids"]),
        "evidence": all(w in answer for w in expected["words"]),
        "order": not expected["order"] or actual == expected["order"],
        "constraints": all(view["filters"].get(k) == v for k, v in expected["filters"].items()),
        "toolPolicy": all(requirements.values()),
        "retrieval": retrieval_evidence(expected, run, live=live, stack=stack),
        "noDegradation": not run["degraded"],
        "cloud": not live
        or not expected["verify"]
        or (view["parser"] == "qwen" and all(t["source"] == "qwen" for t in tools)),
    }
    if expected["action"] == "rules":
        checks["ruleVersion"] = [c["version"] for c in view["messages"][-1]["citations"]] == [2]
    return {
        **event,
        "text": expected["text"],
        "actual": actual,
        "answer": answer,
        "checks": checks,
        "toolChecks": requirements,
        "ok": all(checks.values()),
        "run": run,
    }


def failed_usage(run_id):
    """A failed SSE may have incurred charges. Count only attributable local receipts."""
    if not run_id:
        return None
    import sqlite3
    from contextlib import closing

    from backend.cloud import Usage, ledger_path

    if not ledger_path().is_file():
        return None
    with closing(sqlite3.connect(ledger_path())) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute("SELECT * FROM usage WHERE run_id=?", (run_id,))]
    return Usage(run_id, rows).summary()


def check_http_source(health):
    """Bind loopback measurements to the application that was actually loaded."""
    from backend.revision import app_fingerprint

    expected = app_fingerprint()
    if health.get("appSha256") != expected:
        raise RuntimeError("Missing or mismatched HTTP application fingerprint")
    return expected


def timeout_flags(exc, details):
    client = isinstance(exc, (TimeoutError, httpx.TimeoutException))
    server = bool(details.get("serverTimeout")) or (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (408, 504)
    )
    return {"clientTimeout": client, "serverTimeout": server, "timeout": client or server}


def turn_metrics(rows, incomplete, planned):
    """Count a turn once even if several tools time out or both clocks expire."""
    completed = len(rows)
    attempted = completed + len(incomplete)
    passed = sum(t["checks"]["toolPolicy"] for t in rows)
    aborted_timeouts = sum(t["timeout"] for t in incomplete)
    completed_timeouts = sum(
        any(code == "timeout" or code.endswith("_timeout") for code in t["run"]["degraded"])
        or any(tool["status"] == "timeout" for tool in t["run"]["tools"])
        for t in rows
    )
    affected = aborted_timeouts + completed_timeouts
    planned_rate = passed / planned if planned else None
    return {
        "turns": planned,
        "actualTurns": completed,
        "attemptedTurns": attempted,
        "incompleteTurns": len(incomplete),
        "unattemptedTurns": planned - attempted,
        "timeouts": aborted_timeouts,  # Legacy field counts interrupted requests only.
        "incompleteTimeouts": aborted_timeouts,
        "clientTimeouts": sum(t.get("clientTimeout", False) for t in incomplete),
        "serverTimeouts": sum(t.get("serverTimeout", False) for t in incomplete),
        "completedTimeouts": completed_timeouts,
        "timeoutTurns": affected,
        "timeoutRate": affected / attempted if attempted else None,
        "toolPolicyPass": passed,
        "toolPolicyRate": planned_rate,  # Keep the historical denominator.
        "toolPolicyRatePlanned": planned_rate,
        "toolPolicyRateAttempted": passed / attempted if attempted else None,
        "toolPolicyRateCompleted": passed / completed if completed else None,
    }


def run_suite(args):
    configure(live=args.live, stack=args.stack, experiment=args.variant)
    from fastapi.testclient import TestClient

    from backend import cloud
    from backend.app import create_app

    from .variants import make_workflow

    tasks, seen = [], set()
    report = {
        **metadata(),
        "live": args.live,
        "stack": args.stack,
        "variant": args.variant,
        "transport": "loopback-http" if args.http else "TestClient",
        "tasks": tasks,
    }
    started = time.perf_counter()
    if args.http:
        if args.variant != "baseline":
            raise ValueError("Only the deployed baseline can use --http")
        connection = httpx.Client(base_url="http://127.0.0.1:18038", timeout=40, trust_env=False)
    else:
        connection = TestClient(create_app(workflow=make_workflow(args.variant, live=args.live)))
    with connection as client:
        report["environment"] = client.get(PREFIX + "/health").raise_for_status().json()
        env = report["environment"]
        if args.http:
            report["appSha256"] = check_http_source(env)
        if not (
            env["mode"] == "demo"
            and env.get("routes") == "sample"
            and env["parser"] == ("qwen" if args.live else "local")
            and env["storage"] == ("mysql" if args.stack else "sqlite")
            and env["vectors"] == ("cloud" if args.live else "offline")
            and env["mcp"] == "stdio"
            and (not args.stack or env["cache"] == "redis")
            and not env["index"]["degraded"]
        ):
            raise RuntimeError("Unexpected or degraded evaluation stack")
        report["healthMs" if args.http else "startupMs"] = round(
            (time.perf_counter() - started) * 1000, 2
        )
        for name in args.cases or CASES:
            v = new_session(client)
            task = {"name": name, "turns": []}
            session_seen = set()
            tasks.append(task)
            for step in CASES[name]:
                details = {}
                request_start = time.perf_counter()
                try:
                    v, result = ask(client, v, step["text"], diagnostics=details)
                    item = evaluate_item(
                        step,
                        v,
                        result,
                        live=args.live,
                        stack=args.stack,
                        seen=seen,
                        session_seen=session_seen,
                    )
                    task["turns"].append(item)
                except BudgetExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001 - keep every independent task, never persist exception text
                    task["error"] = type(exc).__name__
                    task["incomplete"] = {
                        **details,
                        "ms": round((time.perf_counter() - request_start) * 1000, 2),
                        **timeout_flags(exc, details),
                        "usage": failed_usage(details.get("runId")) if args.live else None,
                    }
                    break
            path = PREFIX + "/sessions/" + v["sessionId"]
            task["noBookings"] = not client.get(path + "/calendar").json()["bookings"]
            task["ok"] = (
                len(task["turns"]) == len(CASES[name])
                and all(t["ok"] for t in task["turns"])
                and task["noBookings"]
            )
            print(name, task["ok"], flush=True)
            save(args.output, report)
    rows = [turn for task in tasks for turn in task["turns"]]
    incomplete = [t["incomplete"] for t in tasks if "incomplete" in t]
    receipts = [t["run"]["usage"] for t in rows] + [t["usage"] for t in incomplete if t["usage"]]
    n = sum(len(CASES[t["name"]]) for t in tasks)
    usage = {
        k: round(sum(r[k] for r in receipts), 7)
        for k in ("calls", "inputTokens", "outputTokens", "costCny", "unsettledCny")
    }
    calls = [item for t in rows for item in t["run"]["tools"]]
    report["summary"] = {
        "tasks": len(tasks),
        **turn_metrics(rows, incomplete, n),
        "usageUnattributed": sum(not t["usage"] for t in incomplete) if args.live else 0,
        "toolCalls": len(calls),
        "toolTurns": sum(bool(t["run"]["tools"]) for t in rows),
        "toolCallsInPassingTurns": sum(
            len(t["run"]["tools"]) for t in rows if t["checks"]["toolPolicy"]
        ),
        "toolPolicyFailures": [
            {"runId": t["run"]["runId"], "failed": [k for k, v in t["toolChecks"].items() if not v]}
            for t in rows
            if not t["checks"]["toolPolicy"]
        ],
        "taskPass": sum(t["ok"] for t in tasks),
        "taskRate": sum(t["ok"] for t in tasks) / len(tasks),
        "qwenToolCalls": sum(t["source"] == "qwen" for t in calls),
        "failed": [t["name"] for t in tasks if not t["ok"]],
        "turnLatency": latencies([t["ms"] for t in rows if t["ok"]]),
        "taskLatency": latencies(
            [sum(t["ms"] for t in task["turns"]) for task in tasks if task["ok"]]
        ),
        "usage": usage,
        "meanTaskCny": round(usage["costCny"] / len(tasks), 8),
    }
    report["ledgerAfter"] = cloud.ledger_summary()
    if args.http:
        report["summary"]["firstProgress"] = latencies([t["firstEventMs"] for t in rows if t["ok"]])
        report["summary"]["firstAnswer"] = latencies(
            [t["firstAnswerMs"] for t in rows if t["ok"] and t["firstAnswerMs"] is not None]
        )
    save(args.output, report)
    print(json.dumps(report["summary"]))
    return int(bool(report["summary"]["failed"]))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--stack", action="store_true")
    ap.add_argument(
        "--http", action="store_true", help="Test the matching local server on port 18038"
    )
    ap.add_argument("--cases", nargs="+", choices=list(CASES))
    ap.add_argument("--variant", default="baseline", choices=["baseline", "skills", "multi"])
    ap.add_argument("--output", type=Path, required=True)
    from backend.budget import cli_guard

    with cli_guard():
        raise SystemExit(run_suite(ap.parse_args()))
