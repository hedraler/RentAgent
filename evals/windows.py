"""Smoke-test the installed Windows starter on an unused loopback port. No API calls."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from uuid import uuid4

import httpx

from .common import PREFIX, ROOT, ask, new_session, save

PORT = 18048


def check():
    if os.name != "nt":
        raise SystemExit("Use a Windows checkout with setup.cmd completed.")
    home = f"http://127.0.0.1:{PORT}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", PORT))
    private = ROOT / "runtime"
    private.mkdir(exist_ok=True)
    report = {
        "started": datetime.now(UTC).isoformat(),
        "python": sys.version.split()[0],
        "cleanConfig": not (ROOT / ".env").exists(),
        "port": PORT,
        "runs": [],
    }
    # A file signal only after the worker we started has announced readiness.
    signal = private / f"stop-{PORT}.signal"
    command = [sys.executable, "-X", "utf8", "run_local.py", "--port", str(PORT)]
    started = time.perf_counter()
    ready = False
    with (private / "windows-smoke.log").open("w", encoding="utf8") as log:
        proc = subprocess.Popen(
            command,
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            with httpx.Client(base_url=home, timeout=15, trust_env=False) as client:
                while time.perf_counter() - started < 60 and proc.poll() is None:
                    try:
                        info = client.get(PREFIX + "/health", timeout=3).raise_for_status().json()
                    except httpx.HTTPError:
                        time.sleep(0.25)
                        continue
                    if info.get("service") != "RentAgent":
                        raise RuntimeError("Unexpected local service")
                    ready = True
                    report["health"] = info
                    report["startupMs"] = round((time.perf_counter() - started) * 1000, 2)
                    break
                expected = {
                    "mode": "demo",
                    "parser": "local",
                    "storage": "sqlite",
                    "vectors": "offline",
                    "mcp": "stdio",
                    "langfuse": False,
                }
                if not ready or any(info.get(k) != v for k, v in expected.items()):
                    raise RuntimeError("Unexpected Windows starter profile")
                html = client.get("/").raise_for_status().text
                if 'id="app"' not in html or "/assets/" not in html:
                    raise RuntimeError("Vue application is missing")
                report["vue"] = True
                # Distinct client cookies prevent earlier simulated sessions affecting results.
                view = new_session(client)
                for text, expected_ids in [
                    ("滨江整租3200以内", ["U102", "U103", "U104"]),
                    ("工作日九点前到江陵路站，地铁不超过35分钟", ["U102", "U103"]),
                ]:
                    view, event = ask(client, view, text)
                    run = view["lastRun"]
                    ids = sorted(u["unitId"] for u in view["units"])
                    if ids != expected_ids or run["degraded"] or run["usage"]["calls"]:
                        raise RuntimeError("Incorrect offline result")
                    report["runs"].append(
                        {
                            "id": run["runId"],
                            "units": ids,
                            "ms": event["ms"],
                            "mcp": [t["name"] for t in run["tools"]],
                            "cloudCalls": run["usage"]["calls"],
                        }
                    )
                result = subprocess.run(
                    command,
                    cwd=ROOT,
                    timeout=25,
                    capture_output=True,
                    check=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                report["secondStartFoundExistingWorker"] = b"already running" in result.stdout
                if not report["secondStartFoundExistingWorker"]:
                    raise RuntimeError("Duplicate startup did not detect running service.")
        finally:
            if proc.poll() is None:
                if ready:
                    signal.write_text(uuid4().hex, "ascii")
                try:
                    proc.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    # Only the process created by this test. No external service control.
                    proc.terminate()
                    proc.wait(timeout=15)
            report["exitCode"] = proc.returncode
    if proc.returncode:
        raise RuntimeError("The starter failed to exit cleanly.")
    report["completed"] = datetime.now(UTC).isoformat()
    save(ROOT / "reports/windows.json", report)
    print(json.dumps(report))


if __name__ == "__main__":
    from backend.budget import cli_guard

    with cli_guard():
        check()
