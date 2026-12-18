"""Destructive-free recovery drill for rentagent-check on local Docker Desktop only."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx

from backend.revision import app_fingerprint
from deploy.manage import command, environment

from .common import ROOT, metadata, save
from .load import BASE, SEARCH, StopRun, check_health, docker, ensure, validate_port


def compose(*args, rerank=True):
    run = subprocess.run(
        [*command(check=True), *args],
        cwd=ROOT,
        env=environment(RENT_TAG="check", RENT_RERANK=str(int(rerank))),
        capture_output=True,
        timeout=200,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    ensure(run.returncode == 0, f"compose_{args[0]}_failed")


def healthy(client, *, redis=True, deadline=75):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        try:
            response = client.get("health", timeout=3)
            if response.status_code == 200:
                data = response.json()
                if redis:
                    check_health(data)
                else:
                    ensure(data["cache"] == "local")
                return data
        except (httpx.HTTPError, ValueError, KeyError, StopRun):
            pass
        time.sleep(0.6)
    raise RuntimeError("health_deadline")


def turn(client, path, view, prompt):
    body = {
        "text": prompt,
        "version": view["version"],
        "listVersion": view["listVersion"],
        "clientMessageId": str(uuid4()),
    }
    events = []
    with client.stream("POST", path + "/runs", json=body) as response:
        ensure(response.status_code == 200, "http_status")
        ensure("text/event-stream" in response.headers.get("content-type", ""), "stream")
        ensure("no-store" in response.headers.get("cache-control", ""), "cache")
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            ensure(event["seq"] == len(events) + 1)
            events.append(event["type"])
            if event["type"] == "completed":
                view = event["data"]["view"]
    ensure(
        events[0] == "progress" and events[-1] == "completed" and "answer_delta" in events, "frames"
    )
    ensure(not view["lastRun"]["usage"]["calls"], "unexpected_charge")
    ensure(not view["lastRun"]["degraded"], "retrieval_degraded")
    return view


def run(output: Path):
    validate_port()
    report = {
        **metadata(),
        "project": "rentagent-check",
        "mode": "local offline",
        "host": "Docker Desktop Linux engine on Windows",
        "checks": [],
        "complete": False,
    }
    started = time.perf_counter()

    def mark(name, **data):
        report["checks"].append(
            {
                "name": name,
                "ok": True,
                "sinceStartMs": round(1000 * (time.perf_counter() - started), 2),
                **data,
            }
        )
        save(output, report)
        print(name, "passed", flush=True)

    def api(client, method, path, payload=None, status=200):
        result = (
            client.request(method, path, json=payload)
            if payload is not None
            else client.request(method, path)
        )
        ensure(result.status_code == status, f"http_{result.status_code}_expected_{status}")
        return result.json()

    with (
        httpx.Client(base_url=BASE, timeout=40, trust_env=False) as client,
        httpx.Client(base_url=BASE, timeout=20, trust_env=False) as stranger,
    ):
        report["health"] = healthy(client)
        ensure(report["health"].get("appSha256") == app_fingerprint(), "old_api_image")
        ensure(report["health"].get("routes") == "sample", "external_map")
        root = client.get("http://127.0.0.1:18028/")
        ensure('id="app"' in root.text and root.status_code == 200, "vue_root")
        ensure("frame-ancestors 'none'" in root.headers.get("content-security-policy", ""), "csp")
        for service in ("api", "web"):
            image = docker(
                "inspect", "--format", "{{.Config.Image}}", "rentagent-check-" + service + "-1"
            )
            ensure(image == f"rentagent-{service}:check", "unexpected_image")
        report["images"] = {
            service: docker(
                "inspect", "--format", "{{.Image}}", "rentagent-check-" + service + "-1"
            )
            for service in ("api", "mysql", "redis", "web")
        }
        mark("compose_and_nginx")
        view = api(client, "POST", "sessions", {"profile": "甲"})
        sid = "sessions/" + view["sessionId"]
        view = turn(client, sid, view, SEARCH)
        ensure(
            {x["unitId"]: x["minutes"] for x in view["units"]} == {"U102": 30, "U103": 32}, "route"
        )
        trace = view["lastRun"]["retrieval"]
        ensure(
            trace["reranker"] == "local-lexical"
            and trace["keywordBackend"] == "mysql-ngram"
            and trace["vectorBackend"] == "milvus-lite/local-hash"
        )
        mark(
            "live_http_sse_and_mcp",
            engines=[trace[k] for k in ("keywordBackend", "vectorBackend", "reranker")],
        )
        view = turn(client, sid, view, SEARCH)
        repeated = view["lastRun"]
        ensure(repeated["retrieval"].get("candidateCache") == "hit", "cache_did_not_hit")
        ensure([t["name"] for t in repeated["tools"]] == ["check_units"], "skipped_reverification")
        ensure({u["unitId"] for u in view["units"]} == {"U102", "U103"})
        mark("redis_candidate_cache_and_live_reverification")
        uid = "U103"
        published = api(client, "GET", sid + "/slots/" + uid)["slots"]
        ensure(len(published) > 0, "test_inventory_full")
        slot = published[-1]
        preview = api(
            client,
            "POST",
            sid + "/drafts",
            {"slot": slot, "unitId": uid, "version": view["version"]},
        )
        ensure(
            not preview["booking"] and not api(client, "GET", sid + "/calendar")["bookings"],
            "premature_write",
        )
        draft = preview["draft"]
        confirm = "booking-drafts/" + draft["draftId"] + "/confirm"
        body = {k: draft[k] for k in ("confirmationToken", "draftVersion")}
        api(stranger, "POST", confirm, body, status=404)
        mark("no_write_before_consent_and_other_tenant_rejected")
        restart = time.perf_counter()
        before = docker("inspect", "--format", "{{.State.StartedAt}}", "rentagent-check-api-1")
        compose("restart", "api")
        healthy(client)
        after = docker("inspect", "--format", "{{.State.StartedAt}}", "rentagent-check-api-1")
        ensure(before != after and api(client, "GET", sid)["draft"] == draft, "checkpoint")
        mark(
            "persisted_interrupt_after_api_restart",
            recoveryMs=round((time.perf_counter() - restart) * 1000, 2),
        )
        first = api(client, "POST", confirm, body)["booking"]
        second = api(client, "POST", confirm, body)["booking"]
        ensure(first == second and first["status"] == "REQUESTED" and first["simulated"] is True)
        ensure(api(client, "GET", sid + "/calendar")["bookings"] == [first])
        ensure(slot not in api(client, "GET", sid + "/slots/" + uid)["slots"])
        mark("idempotent_submit_and_one_receipt", applications=1)
        withdrawal = sid + "/bookings/" + first["requestId"] + "/withdraw"
        api(stranger, "POST", withdrawal, {"confirmed": True}, status=404)
        withdrawn = api(client, "POST", withdrawal, {"confirmed": True})["booking"]
        ensure(withdrawn["status"] == "WITHDRAWN")
        ensure(api(client, "POST", withdrawal, {"confirmed": True})["booking"] == withdrawn)
        ensure(slot in api(client, "GET", sid + "/slots/" + uid)["slots"])
        ensure(api(client, "GET", sid + "/calendar")["bookings"] == [withdrawn])
        mark("withdrawal_releases_slot_and_keeps_history")
        try:
            compose("stop", "redis")
            view = turn(client, sid, api(client, "GET", sid), "滨江整租，预算3200元")
            ensure({u["unitId"] for u in view["units"]} == {"U102", "U103"}, "retained_route_limit")
            ensure(view["filters"]["minutes"] == 35 and view["filters"]["station"] == "江陵路")
            view = turn(client, sid, view, "取消通勤要求")
            ensure(
                {u["unitId"] for u in view["units"]} == {"U102", "U103", "U104"},
                "without_route_limit",
            )
            healthy(client, redis=False, deadline=5)
            mark("redis_down_local_fallback")
        finally:
            compose("start", "redis")
        # App-level retry window is five seconds. Probe through a real request.
        time.sleep(5.5)
        view = turn(client, sid, api(client, "GET", sid), "待确认可以撤回吗")
        ensure(view["messages"][-1]["citations"][0]["id"] == "R01")
        healthy(client)
        mark("redis_recovered")
        try:
            compose("up", "-d", "--wait", "--no-deps", "api", rerank=False)
            healthy(client)
            view = turn(client, sid, api(client, "GET", sid), SEARCH)
            ensure(view["lastRun"]["retrieval"]["reranker"] == "disabled")
            ensure({x["unitId"] for x in view["units"]} == {"U102", "U103"})
            mark("rollback_to_rrf_preserves_constraints")
        finally:
            compose("up", "-d", "--wait", "--no-deps", "api", rerank=True)
        healthy(client)
        view = turn(client, sid, api(client, "GET", sid), SEARCH)
        ensure(view["lastRun"]["retrieval"]["reranker"] == "local-lexical")
        ensure(api(client, "GET", sid + "/calendar")["bookings"] == [withdrawn], "lost_history")
        mark("rerank_restored_and_history_retained")
        try:
            compose("stop", "mysql")
            # Fail closed on loss of authoritative business storage.
            health = api(client, "GET", "health", status=503)
            missing = api(client, "GET", sid, status=503)
            ensure("units" not in missing and "booking" not in missing and "storage" not in health)
            mark("mysql_outage_503_no_fallback")
        finally:
            compose("start", "mysql")
        healthy(client)
        ensure(api(client, "GET", sid + "/calendar")["bookings"] == [withdrawn])
        view = turn(client, sid, api(client, "GET", sid), "重新找房，" + SEARCH)
        ensure(view["lastRun"]["retrieval"]["keywordBackend"] == "mysql-ngram")
        mark("mysql_recovered_with_history_and_fulltext")
        report["complete"] = True
        save(output, report)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--test-stack",
        action="store_true",
        required=True,
        help="Restart the local test API and interrupt its Redis and MySQL for a recovery check",
    )
    ap.add_argument("--output", type=Path, default=ROOT / "reports/deployment.json")
    args = ap.parse_args()
    try:
        run(args.output)
    except Exception as exc:  # noqa: BLE001 - never print customer bodies or booking capabilities
        import traceback

        print(
            "Recovery check failed",
            type(exc).__name__,
            "at line",
            [
                f.lineno
                for f in traceback.extract_tb(exc.__traceback__)
                if f.filename.endswith("deployment.py")
            ],
        )
        if isinstance(exc, ValueError) and len(str(exc)) < 64 and str(exc).isascii():
            print(str(exc))
        raise SystemExit(1) from None
