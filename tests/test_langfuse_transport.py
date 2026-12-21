"""Exercise TraceSink's default SDK exporters against a disposable loopback receiver."""

import asyncio
import base64
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler
from importlib.metadata import version
from pathlib import Path
from socketserver import TCPServer
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
TRACES = "/api/public/otel/v1/traces"
SCORES = "/api/public/ingestion"
HOST = "127.0.0.1"


def _examples(marker):
    from backend.cloud import Usage
    from backend.telemetry import NODE_LABELS, RunTrace

    for case, label in [
        ("find", NODE_LABELS["retrieve"]),
        ("rule", NODE_LABELS["rules"]),
        ("booking", "确认申请"),
    ]:
        usage = Usage(uuid4().hex)
        # Exercise both RunTrace's private fields and a local-only summary field.
        trace = RunTrace(usage.run_id, usage, cache_scope=marker, plan=[marker])
        trace.steps.append({"name": label, "ms": 1.0})
        if case != "booking":
            uid = "U01" if case == "find" else "R01"
            trace.index({"rankedIds": [uid, marker], "query": marker})
            trace.route_plan = (marker, marker, marker)
        if case == "find":
            trace.tools.append(
                {"name": "check_units", "source": "policy", "status": "ok", "ids": [uid]}
            )
            trace.prices[uid] = 300000
            trace.outcome(
                {
                    "action": "search",
                    "units": [{"unitId": uid, "monthlyRentFen": 300000, "address": marker}],
                }
            )
        elif case == "rule":
            trace.outcome(
                {"action": "rules", "citations": [{"id": uid, "version": 2, "text": marker}]}
            )
        summary = trace.public("failed" if case == "booking" else "completed")
        if case == "booking":
            summary.update(booking=True, httpStatus=409)
        yield case, summary, usage


def decode_export(requests):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    spans, scores = [], []
    for path, body in requests:
        if path == TRACES:
            batch = ExportTraceServiceRequest.FromString(body)
            for resource in batch.resource_spans:
                for scope in resource.scope_spans:
                    spans.extend(scope.spans)
        else:
            for event in json.loads(body)["batch"]:
                assert event["type"] == "score-create"
                scores.append(event["body"])
    return spans, scores


def _verify(cases, requests):
    spans, scores = decode_export(requests)
    rows = []
    for case, summary, _ in cases:
        run_id = summary["runId"]
        booking = case == "booking"
        root = "rentagent.booking" if booking else "rentagent.turn"
        keys = {
            "ms",
            "status",
            "degraded",
            "usage",
            "rejected",
            "evidence",
            "routeReuse",
            "transport",
        }
        if booking:
            keys.add("httpStatus")
        expected = {root: ("span" if booking else "agent", {k: summary[k] for k in keys})}
        for step in summary["steps"]:
            expected[step["name"]] = ("span", {"ms": step["ms"]})
        for tool in summary["tools"]:
            expected[tool["name"]] = ("tool", tool)
        if summary["retrieval"]:
            uid = "U01" if case == "find" else "R01"
            expected["retrieval"] = (
                "retriever",
                {
                    "rankedIds": [uid],
                    "vectorIds": [],
                    "keywordIds": [],
                    "fusedIds": [],
                    "timingsMs": {},
                },
            )
        if case == "find":
            assert summary["evidence"]["shownIds"] == ["U01"]
            assert summary["evidence"]["pricesMatch"] is True
        if case == "rule":
            assert summary["evidence"]["rules"] == [{"id": "R01", "version": 2}]

        group = [s for s in spans if s.trace_id.hex() == run_id]
        assert sorted(s.name for s in group) == sorted(expected)
        assert len({s.span_id for s in group if any(s.span_id)}) == len(group)
        parent = next(s.span_id for s in group if s.name == root)
        for span in group:
            if span.name != root:
                assert span.parent_span_id == parent
            kind, metadata = expected[span.name]
            attrs = {a.key: getattr(a.value, a.value.WhichOneof("value")) for a in span.attributes}
            assert attrs["langfuse.observation.type"] == kind
            assert not any(k.endswith((".input", ".output")) for k in attrs)
            prefix = "langfuse.observation.metadata."
            fields = {k.removeprefix(prefix): v for k, v in attrs.items() if k.startswith(prefix)}
            assert fields.keys() == metadata.keys()
            for k, v in fields.items():
                decoded = (
                    json.loads(v) if isinstance(v, str) and not isinstance(metadata[k], str) else v
                )
                assert decoded == metadata[k]
        [score] = [s for s in scores if s["traceId"] == run_id]
        assert score["dataType"] == "BOOLEAN"
        assert score["name"] == ("booking_http_ok" if booking else "run_completed")
        assert score["value"] == int(not booking)
        rows.append(
            dict(
                case=case,
                runId=run_id,
                spans=sorted(s.name for s in group),
                score=score["name"],
                value=score["value"],
            )
        )
    assert len(scores) == len(rows)
    assert len(spans) == sum(len(row["spans"]) for row in rows)
    return {
        "mode": "synthetic cases / TraceSink / loopback HTTP receiver only",
        "langfuse": version("langfuse"),
        "requests": {path: sum(p == path for p, _ in requests) for path in (TRACES, SCORES)},
        "counts": {"traces": len(rows), "spans": len(spans), "scores": len(scores)},
        "rows": rows,
    }


async def _probe(*, business=False):
    public, secret, marker = (uuid4().hex for _ in range(3))
    auth = "Basic " + base64.b64encode(f"{public}:{secret}".encode()).decode()
    received, blocked = [], []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if (
                self.path not in (TRACES, SCORES)
                or self.headers.get("Authorization") != auth
                or self.headers.get("x-langfuse-public-key") != public
                or marker in str(self.headers)
                or marker.encode() in body
                or secret.encode() in body
            ):
                blocked.append("unexpected request or sensitive data")
                self.send_error(400)
                return
            received.append((self.path, body))
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "application/json" if self.path == SCORES else "application/x-protobuf",
            )
            self.end_headers()
            if self.path == SCORES:
                self.wfile.write(b"{}")

    # TCPServer avoids HTTPServer's reverse DNS lookup. Install the audit hook in
    # this disposable process only, before importing the application or SDK.
    with TCPServer((HOST, 0), Receiver) as server:

        def restrict(event, args):
            if event == "socket.connect" and args[1] == server.server_address:
                return
            if event == "socket.getaddrinfo" and args[0] == HOST:
                return
            if event in {
                "socket.connect",
                "socket.getaddrinfo",
                "socket.gethostbyname",
                "socket.gethostbyaddr",
                "socket.sendto",
            }:
                blocked.append(event)
                raise PermissionError("Only the test receiver is allowed")

        sys.addaudithook(restrict)
        os.environ.update(
            RENT_LANGFUSE="1",
            LANGFUSE_PUBLIC_KEY=public,
            LANGFUSE_SECRET_KEY=secret,
            LANGFUSE_BASE_URL=f"http://{HOST}:{server.server_address[1]}",
            LANGFUSE_MEDIA_UPLOAD_ENABLED="false",
            LANGFUSE_FLUSH_INTERVAL="0.1",
        )
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            if business:
                from tests.test_langfuse_business import exercise

                report = await exercise(marker, received)
            else:
                from backend.telemetry import TraceSink

                cases = list(_examples(marker))
                sink = TraceSink(Path("traces.jsonl"))
                await sink.start()
                assert sink.client is not None
                for _, summary, usage in cases:
                    sink.record(summary, usage)
                await sink.close()
                await asyncio.to_thread(sink.client.shutdown)
                assert not sink.failures
                report = _verify(cases, received)
        finally:
            server.shutdown()
            thread.join()
        assert not blocked
        return report


def _run(directory, *, business=False):
    # Do not inherit project keys, proxies, OTLP endpoints or other SDK configuration.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    env.update(
        TEMP=str(directory),
        TMP=str(directory),
        TMPDIR=str(directory),
        PYTHON_DOTENV_DISABLED="1",
        NO_PROXY="*",
        LANGCHAIN_TRACING_V2="false",
        LANGSMITH_TRACING="false",
        OTEL_TRACES_EXPORTER="none",
        OTEL_METRICS_EXPORTER="none",
        OTEL_LOGS_EXPORTER="none",
    )
    script = (
        "import sys, asyncio, json; sys.path.insert(0, sys.argv[1]); "
        "from tests.test_langfuse_transport import _probe; "
        f"print(json.dumps(asyncio.run(_probe(business={business!r}))))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(ROOT)],
        cwd=directory,
        env=env,
        stdout=subprocess.PIPE,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def test_langfuse_transport(tmp_path):
    assert _run(tmp_path)["counts"]["traces"] == 3


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        report = _run(directory)
    (ROOT / "reports/langfuse-transport.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    print(report["counts"])
