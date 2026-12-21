"""Launch one local worker without binding a public port or implicitly spending API credits."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent


def signal_version(port):
    path = ROOT / "runtime" / ("stop.signal" if port == 8018 else f"stop-{port}.signal")
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def worker_file(port):
    return ROOT / "runtime" / f"worker-{port}.json"


def can_reuse(args):
    """Only an offline worker launched from this checkout with the same options."""
    if args.cloud:
        # Keys, budget, map and telemetry settings can change between launches.
        return False
    from backend.revision import app_fingerprint

    conn = HTTPConnection("127.0.0.1", args.port, timeout=1.5)
    try:
        marker = json.loads(worker_file(args.port).read_text("utf8"))
        if marker["stack"] != args.stack or marker["noRerank"] != args.no_rerank:
            return False
        conn.request("GET", "/api/agent/v1/health")
        with conn.getresponse() as res:
            # A public instance ID prevents confusing another checkout or Nginx
            # with this native process. No credentials are stored or sent.
            if (
                res.status != 200
                or not marker["id"]
                or res.getheader("x-rentagent-worker") != marker["id"]
            ):
                return False
            data = json.loads(res.read(16384))
            return (
                data.get("service") == "RentAgent"
                and data.get("appSha256") == app_fingerprint(ROOT)
                and data.get("mode") == "demo"
                and data.get("parser") == "local"
                and data.get("vectors") == "offline"
                and data.get("storage") == ("mysql" if args.stack else "sqlite")
                and data.get("routes") == "sample"
            )
    except (OSError, ValueError, AttributeError, TypeError, KeyError, HTTPException):
        return False
    finally:
        conn.close()


def configure(args):
    from dotenv import dotenv_values

    # Allowlist only project settings. In particular the start script never reads
    # a remote database URL from .env and the offline profile cannot bill a user.
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        RENT_SOURCE="demo",
        RENT_PARSER="qwen" if args.cloud else "local",
        RENT_VECTORS="cloud" if args.cloud else "offline",
        RENT_MCP="stdio",
        RENT_REDIS_URL="",
        RENT_MYSQL_URL="",
        RENT_MILVUS="0",
        RENT_RERANK="0" if args.no_rerank else "1",
        RENT_LANGFUSE="0",
        RENT_SECURE_COOKIE="0",
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="2",
        RENT_RUNTIME=str(ROOT / "runtime" / ("windows-stack" if args.stack else "")),
        RENT_LEDGER=str(ROOT / "runtime" / "api-usage.sqlite3"),
        RENT_MODEL_SECRET="",
        RENT_AMAP_ACTIVE="0",
        AMAP_WEB_SERVICE_KEY="",
        DASHSCOPE_API_KEY="",
        LANGFUSE_PUBLIC_KEY="",
        LANGFUSE_SECRET_KEY="",
    )
    if args.cloud:
        config = dotenv_values(ROOT / ".env")
        if not config.get("DASHSCOPE_API_KEY"):
            raise SystemExit(
                "Missing DASHSCOPE_API_KEY in .env. Run start.cmd for the offline demo."
            )
        for key in (
            "DASHSCOPE_API_KEY",
            "QWEN_MODEL",
            "RENT_BUDGET_CNY",
            "RENT_LANGFUSE",
            "LANGFUSE_BASE_URL",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        ):
            if config.get(key):
                os.environ[key] = config[key]
        from backend import route_provider
        from backend.cloud import ledger_summary

        if args.amap:
            try:
                route_provider.activate(config)
            except (OSError, ValueError):
                raise SystemExit(
                    "Review the map key, public places and cost ceiling in docs/amap.md."
                ) from None

        usage = ledger_summary()
        if usage["costCny"] + usage["unsettledCny"] >= usage["limitCny"]:
            raise SystemExit("Budget exhausted. Execution stopped. Do not retry or switch modes.")
        print("Cloud mode. API calls are metered in runtime/api-usage.sqlite3.", flush=True)
    if args.stack:
        from importlib.util import find_spec
        from urllib.parse import urlsplit

        if not find_spec("pymilvus"):
            raise SystemExit("Run setup.cmd --vectors first.")
        subprocess.run([sys.executable, "deploy/manage.py", "db", "--dev"], cwd=ROOT, check=True)
        config = dotenv_values(ROOT / "runtime" / "compose.env")
        for key in ("RENT_MYSQL_URL", "RENT_REDIS_URL"):
            value = config.get(key, "")
            url = urlsplit(value)
            if url.hostname != "127.0.0.1" or (
                key == "RENT_MYSQL_URL" and url.path != "/rent_agent"
            ):
                raise SystemExit("This profile requires the local RentAgent test services.")
            os.environ[key] = value
        if os.getenv("RENT_MILVUS_URI"):
            from backend.retrieval.standalone import Connection

            if Connection.load().namespace != "demo":
                raise SystemExit("A separate demo vector service is required for the demo stack.")
            os.environ["RENT_MILVUS"] = "1"


async def start(args, home, listener, initial, worker_id):
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            "backend.app:app",
            host="127.0.0.1",
            port=args.port,
            workers=1,
            access_log=False,
            headers=[("x-rentagent-worker", worker_id)],
        )
    )
    if signal_version(args.port) != initial:
        return
    task = asyncio.create_task(server.serve(sockets=[listener]))
    announced = False
    from backend import budget

    stopped = False
    while not task.done():
        if budget.marker(budget.LIVE).is_file():
            stopped = True
            server.should_exit = True
            break
        if initial != signal_version(args.port):
            server.should_exit = True
            break
        if server.started and not announced:
            announced = True
            print("RentAgent ready at " + home, flush=True)
            if args.open:
                await asyncio.to_thread(webbrowser.open, home)
        await asyncio.sleep(0.5 if announced else 0.1)
    await task
    if stopped or budget.marker(budget.LIVE).is_file():
        budget.check_launcher()
    if not server.started:
        raise SystemExit("Local startup failed. Check the port and dependencies.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true", help="Open the browser on startup")
    parser.add_argument(
        "--cloud", action="store_true", help="Legacy demo profile. Metered calls require a separately authorized scope"
    )
    parser.add_argument(
        "--stack", action="store_true", help="Use local demo MySQL/Redis and optional dedicated Milvus Standalone"
    )
    parser.add_argument("--no-rerank", action="store_true")
    parser.add_argument(
        "--amap", action="store_true", help="Enable budgeted public transit lookups in cloud mode"
    )
    parser.add_argument("--port", type=int, default=8018)
    args = parser.parse_args(argv)
    if args.amap and not args.cloud:
        parser.error("--amap requires --cloud and reviewed public locations.")
    if not 1024 <= args.port <= 65535:
        parser.error("Invalid local port.")
    if not (ROOT / "web" / "dist" / "index.html").is_file():
        raise SystemExit("Build the Vue app first with setup.cmd.")
    home = f"http://127.0.0.1:{args.port}/"
    initial = signal_version(args.port)
    # Reserve the port before starting Docker or initializing a metered index.
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", args.port))
        except OSError:
            if not can_reuse(args):
                raise SystemExit(
                    "Port unavailable. Stop the running service before changing settings "
                    "or restarting cloud mode. No new worker was started."
                ) from None
            print("RentAgent already running at " + home)
            if args.open:
                webbrowser.open(home)
            return
        configure(args)
        if signal_version(args.port) != initial:
            print("Local startup cancelled.")
            return
        worker_id = uuid4().hex
        if not args.cloud:
            marker = worker_file(args.port)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(
                json.dumps({"id": worker_id, "stack": args.stack, "noRerank": args.no_rerank}),
                encoding="utf8",
            )
        asyncio.run(start(args, home, listener, initial, worker_id))


if __name__ == "__main__":
    from backend.budget import cli_guard

    with cli_guard():
        main()
