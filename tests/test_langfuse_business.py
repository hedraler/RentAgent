"""Run real application handlers and the real SDK. No model key or remote backend."""

import asyncio
import json
import os
from collections import Counter
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from tests.test_langfuse_transport import ROOT, SCORES, TRACES, _run, decode_export


async def exercise(marker, received):
    started = datetime.now(UTC).isoformat()
    os.environ.update(
        RENT_RUNTIME=str(Path.cwd()),
        RENT_LEDGER=str(Path.cwd() / "unused.sqlite3"),
        RENT_PARSER="local",
        RENT_VECTORS="offline",
        RENT_MCP="inprocess",
        RENT_SOURCE="demo",
        RENT_MILVUS="0",
        RENT_AMAP_ACTIVE="0",
    )
    from backend.app import PREFIX, create_app

    app = create_app(Path.cwd() / "business.sqlite3")
    sink = app.state.traces
    events = {}
    number = "13" + "0" * 9
    private = [marker, number, f"{marker}@example.invalid"]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver" + PREFIX + "/"
        ) as client,
    ):
        health = (await client.get("health")).raise_for_status().json()
        assert health["langfuse"] and health["parser"] == "local" and health["storage"] == "sqlite"
        view = (await client.post("sessions", json={"profile": "甲"})).raise_for_status().json()
        session = "sessions/" + view["sessionId"]
        private.extend([view["sessionId"], client.cookies["ra_device"]])

        async def turn(case, current, text):
            message = str(uuid4())
            private.extend([message, text])
            response = await client.post(
                session + "/runs",
                json={"clientMessageId": message, "version": current["version"], "text": text},
            )
            frames = [
                json.loads(line[6:])
                for line in response.raise_for_status().text.splitlines()
                if line.startswith("data: ")
            ]
            assert frames[-1]["type"] == "completed"
            updated = frames[-1]["data"]["view"]
            run = updated["lastRun"]
            assert not run["usage"]["calls"] and not run["degraded"]
            assert all(f["runId"] == run["runId"] for f in frames)
            events[run["runId"]] = (case, 200, "rentagent.turn")
            return updated

        async def booking(case, path, body=None, expected=200):
            reply = await client.get(path) if body is None else await client.post(path, json=body)
            assert reply.status_code == expected
            identifier = reply.headers["x-run-id"]
            assert identifier not in events
            events[identifier] = (case, expected, "rentagent.booking")
            return reply.json()

        view = await turn(
            "search",
            view,
            f"滨江整租，月租3200以内，到江陵路站通勤35分钟内，备注邮箱{marker}@example.invalid，电话{number}",
        )
        assert {u["unitId"] for u in view["units"]} == {"U102", "U103"}
        view = await turn("rule", view, "待确认能撤回吗")
        assert view["messages"][-1]["citations"][0]["id"] == "R01"
        slot = (await booking("slots", session + "/slots/U102"))["slots"][0]
        preview = await booking(
            "preview",
            session + "/drafts",
            {"unitId": "U102", "slot": slot, "version": view["version"]},
        )
        draft = preview["draft"]
        private.extend([draft["draftId"], draft["confirmationToken"]])
        confirm = "booking-drafts/" + draft["draftId"] + "/confirm"
        approval = {k: draft[k] for k in ("draftVersion", "confirmationToken")}
        await booking(
            "outdated", confirm, {**approval, "draftVersion": draft["draftVersion"] + 1}, 409
        )
        assert not (await booking("before", session + "/calendar"))["bookings"]
        receipt = (await booking("confirm", confirm, approval))["booking"]
        assert receipt["simulated"] and receipt["status"] == "REQUESTED"
        private.extend([receipt["requestId"], receipt["id"]])
        assert (await booking("repeat", confirm, approval))["booking"] == receipt
        assert (await booking("after", session + "/calendar"))["bookings"] == [receipt]
        path = session + "/bookings/" + receipt["requestId"] + "/withdraw"
        assert (await booking("withdraw", path, {"confirmed": True}))["booking"][
            "status"
        ] == "WITHDRAWN"

    await asyncio.to_thread(sink.client.shutdown)
    assert not sink.failures
    return await asyncio.to_thread(verify_run, started, events, private, received)


def verify_run(started, events, private, received):
    from backend.revision import app_fingerprint

    files = [Path("traces.jsonl"), Path("booking-traces.jsonl")]
    bodies = [body for _, body in received] + [f.read_bytes() for f in files]
    assert all(isinstance(secret, str) and secret for secret in private)
    assert not any(secret.encode() in body for secret in private for body in bodies)
    logs = [json.loads(line) for path in files for line in path.read_text("utf8").splitlines()]
    assert Counter(item["runId"] for item in logs) == Counter(events.keys())
    spans, scores = decode_export(received)
    assert Counter(row["traceId"] for row in scores) == Counter(events.keys())
    assert {item.trace_id.hex() for item in spans} == events.keys()
    # Langfuse 4.18 supplies a non-recording parent when trace_context provides
    # an explicit trace ID. It must never join two application runs together.
    span_ids = {s.span_id for s in spans}
    assert len(span_ids) == len(spans)
    assert all(len(sid) == 8 and any(sid) for sid in span_ids)
    parents = set()
    rows = []
    for run_id, (case, status, kind) in events.items():
        group = [span for span in spans if span.trace_id.hex() == run_id]
        [root] = [s for s in group if s.name == kind]
        assert len(root.parent_span_id) == 8 and any(root.parent_span_id)
        assert root.parent_span_id not in span_ids | parents
        parents.add(root.parent_span_id)
        assert all(s.parent_span_id == root.span_id for s in group if s.name != kind)
        assert not any(a.key.endswith((".input", ".output")) for s in group for a in s.attributes)
        [record] = [log for log in logs if log["runId"] == run_id]
        assert record["status"] == ("completed" if status == 200 else "failed")
        assert record.get("httpStatus", 200) == status
        names = [
            kind,
            *(step["name"] for step in record["steps"]),
            *(tool["name"] for tool in record["tools"]),
        ]
        if record["retrieval"]:
            names.append("retrieval")
        assert Counter(s.name for s in group) == Counter(names)
        if case == "search":
            assert {"check_units", "estimate_routes", "retrieval"}.issubset(names)
            assert record["evidence"]["pricesMatch"]
        if case == "rule":
            assert record["evidence"]["rules"] == [{"id": "R01", "version": 2}]
        [score] = [s for s in scores if s["traceId"] == run_id]
        assert score["name"] == ("run_completed" if kind == "rentagent.turn" else "booking_http_ok")
        assert score["dataType"] == "BOOLEAN" and score["value"] == int(status == 200)
        rows.append(
            {
                "case": case,
                "runId": run_id,
                "httpStatus": status,
                "spans": names,
                "score": score["name"],
                "value": score["value"],
            }
        )
    assert len(parents) == len(events) == 10 and not Path("unused.sqlite3").exists()
    return {
        "started": started,
        "appSha256": app_fingerprint(),
        "mode": "FastAPI via ASGI, SQLite, in-process MCP, local retrieval, simulated inventory. Real SDK and loopback HTTP receiver only.",
        "langfuse": version("langfuse"),
        "requests": {k: sum(path == k for path, _ in received) for k in (TRACES, SCORES)},
        "counts": {"traces": len(rows), "spans": len(spans), "scores": len(scores)},
        "checks": {
            "matchedClientLogAndExport": True,
            "sensitiveMarkerHits": 0,
            "parentLinks": True,
            "distinctNonRecordingParents": len(parents),
            "applicationsBeforeConfirmation": 0,
            "applicationsAfterReplay": 1,
            "withdrawn": True,
        },
        "rows": rows,
    }


def test_business_traces_match_client_runs(tmp_path):
    result = _run(tmp_path, business=True)
    assert result["counts"]["scores"] == 10
    assert [row["case"] for row in result["rows"] if row["value"] == 0] == ["outdated"]


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        report = _run(directory, business=True)
    (ROOT / "reports/langfuse-business.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(report["counts"])
