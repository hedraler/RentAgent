"""Round trip a compatible historic offline API/Web pair on rentagent-check only."""

import argparse
import re
import time

import httpx

from backend.revision import app_fingerprint
from deploy import manage
from evals.common import ROOT, metadata, save
from evals.deployment import healthy, turn
from evals.load import BASE, SERVICES, docker, ensure, validate_port

APPS = ("api", "web")
IMAGE_ID = r"sha256:[0-9a-f]{64}"


def image_pair(tag):
    ensure(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,60}", tag), "invalid_tag")
    result = {}
    for service in APPS:
        image = docker("image", "inspect", "--format", "{{.Id}}", f"rentagent-{service}:{tag}")
        ensure(re.fullmatch(IMAGE_ID, image), "invalid_image_id")
        result[service] = image
    return result


def infrastructure(pair):
    """Verify actual running images, project labels and health, not mutable tags alone."""
    validate_port()
    fields = (
        "{{.Name}} {{.Id}} {{.Image}} {{.State.Health.Status}} {{.State.StartedAt}} "
        '{{index .Config.Labels "com.docker.compose.project"}}'
    )
    services = {}
    for line in docker("inspect", "--format", fields, *SERVICES).splitlines():
        name, cid, image, health, since, project = line.split()
        service = SERVICES[name.lstrip("/")]
        ensure(project == "rentagent-check" and health == "healthy", "unexpected_container")
        if service in APPS:
            ensure(pair[service] == image, "wrong_running_image")
        services[service] = cid, since
    ensure(set(services) == set(SERVICES.values()), "missing_container")
    return {s: services[s] for s in ("redis", "mysql")}


def switch(tag, pair):
    status = manage.main(
        ["rollback", "--dev", "--tag", tag, "--api-id", pair["api"], "--web-id", pair["web"]]
    )
    ensure(status == 0, "compose_failed")


def verify_phase(client, session, original, databases, pair, tag, restored, start):
    ensure(infrastructure(pair) == databases, "data_service_restarted")
    data = healthy(client)
    if restored:
        ensure(data.get("appSha256") == app_fingerprint() and data.get("routes") == "sample")
    page = client.get("http://127.0.0.1:18028/").raise_for_status()
    ensure('id="app"' in page.text, "web_entry")
    view = client.get(session).raise_for_status().json()
    for key in ("version", "listVersion", "sessionId", "profile", "messages", "units"):
        ensure(view[key] == original[key], "lost_session")
    ensure(view["filters"]["budget"] == 3200 and view["filters"]["mode"] == "WHOLE")
    ensure(not view["draft"] and not view["booking"])
    ensure(not client.get(session + "/calendar").raise_for_status().json()["bookings"])
    sha = data.get("appSha256")
    return {
        "tag": tag,
        "images": pair,
        "appSha256": sha if isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha) else None,
        "switchThroughReadMs": round((time.perf_counter() - start) * 1000, 2),
        "healthy": 4,
        "unchangedSession": True,
        "unchangedDatabaseAndRedisInstances": True,
        "matchingUnits": len(view["units"]),
        "simulatedApplicationsForNewProfile": 0,
        "offline": True,
    }


def exercise(client, report, tag, previous, current, databases):
    initial = healthy(client)
    ensure(initial.get("appSha256") == app_fingerprint() and initial.get("routes") == "sample")
    first = client.post("sessions", json={"profile": "甲"}).raise_for_status().json()
    sid = "sessions/" + first["sessionId"]
    original = turn(client, sid, first, "杭州滨江整租，预算3200元以内")
    ensure({u["unitId"] for u in original["units"]} == {"U102", "U103", "U104"})
    ensure(not client.get(sid + "/calendar").raise_for_status().json()["bookings"])
    try:
        start = time.perf_counter()
        switch(tag, previous)
        report["rollback"] = verify_phase(
            client, sid, original, databases, previous, tag, False, start
        )
    finally:
        start = time.perf_counter()
        switch("check", current)
        report["restore"] = verify_phase(
            client, sid, original, databases, current, "check", True, start
        )
    report["complete"] = True


def run(tag, previous, output):
    ensure(tag != "check" and image_pair(tag) == previous, "incorrect_historic_image")
    current = image_pair("check")
    ensure(current != previous, "same_release")
    databases = infrastructure(current)
    report = {
        **metadata(),
        "project": "rentagent-check",
        "method": "Existing local images, no build or pull. API/Web only. No database migration.",
        "current": current,
        "complete": False,
    }
    try:
        with httpx.Client(base_url=BASE, timeout=30, trust_env=False) as client:
            exercise(client, report, tag, previous, current, databases)
    finally:
        save(output, report)
    print(
        "Application rollback and restore passed. Both databases retained their original processes."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-stack", action="store_true", required=True)
    parser.add_argument("--tag", required=True, help="Compatible, trusted local offline version")
    for service in APPS:
        parser.add_argument(f"--{service}-id", required=True)
    args = parser.parse_args()
    try:
        run(args.tag, {"api": args.api_id, "web": args.web_id}, ROOT / "reports/rollback.json")
    except Exception as exc:  # noqa: BLE001 - never print session paths, responses or credentials
        print("Rollback verification failed:", type(exc).__name__)
        raise SystemExit(1) from None
