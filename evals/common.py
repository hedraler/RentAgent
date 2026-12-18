"""Evaluation utilities. All externally sent queries must come from the synthetic corpus."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/agent/v1"


def configure(*, live=False, stack=False, transport="stdio", experiment="baseline"):
    if stack:
        load_dotenv(ROOT / "runtime" / "compose.env", override=False)
        from urllib.parse import urlparse

        for key in ("RENT_MYSQL_URL", "RENT_REDIS_URL"):
            target = urlparse(os.getenv(key, ""))
            if target.hostname not in {"localhost", "127.0.0.1"}:
                raise ValueError("Evaluation requires explicit local-only databases")
        if urlparse(os.environ["RENT_MYSQL_URL"]).path != "/rent_agent":
            raise ValueError("Use the dedicated RentAgent database")
    else:
        os.environ.update(RENT_MYSQL_URL="", RENT_REDIS_URL="")
    os.environ.update(
        LANGSMITH_TRACING="false",
        RENT_MODEL_SECRET="",
        RENT_AMAP_ACTIVE="0",
        AMAP_WEB_SERVICE_KEY="",
        LANGCHAIN_TRACING_V2="false",
        RENT_LANGFUSE="0",
        RENT_PARSER="qwen" if live else "local",
        RENT_VECTORS="cloud" if live else "offline",
        RENT_MCP=transport,
        RENT_MILVUS=str(int(stack)),
        RENT_SOURCE="demo",
        RENT_RERANK="1",
        RENT_RUNTIME=str(ROOT / "runtime" / ("agent-live" if live else "agent-offline")),
        RENT_EXPERIMENT=experiment,
        RENT_CACHE_SCOPE=uuid4().hex,
        RENT_RATE_LIMIT="120",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="2",
    )
    if live:
        cfg = dotenv_values(ROOT / ".env")
        if not cfg.get("DASHSCOPE_API_KEY"):
            raise ValueError("Missing DASHSCOPE_API_KEY in project .env")
        os.environ.update(
            DASHSCOPE_API_KEY=cfg["DASHSCOPE_API_KEY"],
            RENT_LEDGER=str(ROOT / "runtime" / "api-usage.sqlite3"),
            QWEN_MODEL=cfg.get("QWEN_MODEL") or "qwen-plus",
            RENT_BUDGET_CNY=cfg.get("RENT_BUDGET_CNY") or "10",
        )
    else:
        os.environ.update(DASHSCOPE_API_KEY="", RENT_LANGFUSE="0")


def metadata() -> dict:
    paths = [
        *ROOT.joinpath("backend").rglob("*.py"),
        *ROOT.joinpath("evals").glob("*.py"),
        *ROOT.joinpath("fixtures").glob("*.json"),
    ]
    code = hashlib.sha256()
    for path in sorted(paths):
        code.update(path.relative_to(ROOT).as_posix().encode())
        code.update(path.read_text(encoding="utf8").encode())
    return {
        "id": uuid4().hex,
        "started": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": platform.system(),
        "sourceSha256": code.hexdigest(),
    }


def percentile(data, p):
    return round(sorted(data)[max(0, math.ceil(len(data) * p) - 1)], 2) if data else None


def latencies(data):
    return {
        "n": len(data),
        "p50Ms": percentile(data, 0.5),
        "p95Ms": percentile(data, 0.95),
        "maxMs": round(max(data), 2) if data else None,
    }


def save(path, report):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf8")


def new_session(client, profile="甲"):
    response = client.post(PREFIX + "/sessions", json={"profile": profile})
    response.raise_for_status()
    return response.json()


def ask(client, view, text, *, diagnostics=None):
    path = PREFIX + "/sessions/" + view["sessionId"] + "/runs"
    started = time.perf_counter()
    events, first_ms, answer_ms, completed = [], None, None, None
    with client.stream(
        "POST",
        path,
        json={
            "text": text,
            "clientMessageId": str(uuid4()),
            "version": view["version"],
            "listVersion": view["listVersion"],
        },
    ) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            packet = json.loads(line[6:])
            elapsed = (time.perf_counter() - started) * 1000
            if diagnostics is not None and re.fullmatch("[a-f0-9]{32}", packet.get("runId", "")):
                diagnostics["runId"] = packet["runId"]
                diagnostics["lastSeq"] = packet.get("seq")
                if packet.get("type") == "failed":
                    diagnostics["serverTimeout"] = packet.get("reason") == "timeout"
            if first_ms is None:
                first_ms = elapsed
            if packet["type"] == "answer_delta" and answer_ms is None:
                answer_ms = elapsed
            if packet["seq"] != len(events) + 1:
                raise ValueError("SSE sequence mismatch")
            events.append(packet["type"])
            if packet["type"] == "completed":
                completed = packet
    if not completed or events[-1] != "completed":
        raise RuntimeError("run_failed")
    return completed["view"], {
        "action": completed["action"],
        "events": events,
        "firstEventMs": round(first_ms, 2),
        "firstAnswerMs": round(answer_ms, 2) if answer_ms is not None else None,
        "ms": round(1000 * (time.perf_counter() - started), 2),
    }
