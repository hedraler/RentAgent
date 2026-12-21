import json
import sqlite3
from contextlib import closing

import pytest

from deploy import evidence


def run(root, command):
    return evidence.main([command, "--runtime", str(root), "--reports", str(root / "reports")])


def ledger(root, rows):
    path = root / "api-usage.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE usage (model, kind, status, input_tokens, output_tokens, "
            "cost, reserved, ms, run_id)"
        )
        db.executemany("INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'private-id')", rows)
    return path


def test_cost_reconciles_integer_units_per_attempt_and_counts_once(tmp_path):
    db = ledger(
        tmp_path,
        [
            ("qwen-plus", "parse", "ok", 1, 2, 48, 0, 10),
            ("qwen-plus", "parse", "ok", 1, 1, 28, 0, 20),
            ("qwen-plus", "parse", "http_429", 0, 0, 0, 42, 30),
            ("qwen-plus", "tool_choice", "ok", 1, 0, 8, 0, 40),
            ("qwen3-rerank", "rerank", "ok", 3, 0, 15, 0, 50),
            ("text-embedding-v4", "embed_query", "ok", 2, 0, 10, 0, 60),
            ("amap-transit", "route_map", "upper_bound", 0, 0, 10000, 0, 0),
        ],
    )
    before = db.read_bytes()
    assert run(tmp_path, "cost") == 0
    assert db.read_bytes() == before
    data = (tmp_path / "reports/cost.json").read_text("utf-8")
    md = (tmp_path / "reports/cost.md").read_text("utf-8")
    assert "private-id" not in data + md
    assert "真实账单未核实" in md and "0.0010109" in md
    report = json.loads(data)
    assert report["unitsPerCny"] == 10_000_000
    assert report["total"] == {
        "requests": 7,
        "inputTokens": 8,
        "outputTokens": 3,
        "costUnits": 10109,
        "reservedUnits": 42,
        "costCny": 0.0010109,
        "reservedCny": 0.0000042,
        "timedRequests": 6,
        "meanMs": 35,
        "maxMs": 60,
    }
    groups = report["groups"]
    assert len(groups) == 6
    assert sum(g["requests"] for g in groups) == 7
    assert next(g for g in groups if g["kind"] == "route_map")["meanMs"] is None
    parsed = next(g for g in groups if g["kind"] == "parse" and g["status"] == "ok")
    assert (parsed["requests"], parsed["costUnits"], parsed["meanMs"]) == (2, 76, 15)


def test_mismatched_receipts_cannot_cancel_out(tmp_path):
    ledger(
        tmp_path,
        [
            ("qwen-plus", "parse", "ok", 1, 0, 7, 0, 1),
            ("qwen-plus", "parse", "ok", 1, 0, 9, 0, 1),
        ],
    )
    assert run(tmp_path, "cost") == 1
    assert not (tmp_path / "reports").exists()


def test_missing_ledger_never_created(tmp_path):
    assert run(tmp_path, "cost") == 1
    assert not (tmp_path / "api-usage.sqlite3").exists()


def junit_files(root):
    (root / "final-pytest.xml").write_text(
        """<testsuites><testsuite tests="4" errors="1" skipped="1" failures="1"
          time="3" hostname="private-host" name="/private-path">
          <testcase classname="/private-class" name="test_missing_ledger_never_created[private-param]"
            time="0.12"><system-out>private-stdout</system-out></testcase>
          <testcase name="test_private_name" time="0"><skipped message="private-skip"/></testcase>
          <testcase name="private-username" time="0"><error>Exception</error></testcase>
          <testcase name="private-address" time="2"><failure>private-data</failure></testcase>
        </testsuite></testsuites>""",
        encoding="utf-8",
    )
    for name in ("ui-release.xml", "ui-cloud.xml", "ui-standalone.xml"):
        (root / name).write_text(
            """<testsuites tests="1" time="0.8"><testsuite tests="1" time="0.6">
            <testcase time="0.5" name="desktop • change filters, compare and reset">
              <system-err>private-trace</system-err>
            </testcase></testsuite></testsuites>""",
            encoding="utf-8",
        )


def test_junit_whitelist_and_overlapping_runs(tmp_path):
    junit_files(tmp_path)
    assert run(tmp_path, "tests") == 0
    data = (tmp_path / "reports/tests.json").read_text("utf-8")
    md = (tmp_path / "reports/tests.md").read_text("utf-8")
    for secret in ("private", "Exception", "hostname", "system-err"):
        assert secret not in data + md
    report = json.loads(data)
    assert "total" not in report and "不跨套件合计" in md
    suite, *browser = report["suites"]
    assert suite["tests"] == 4
    assert suite["passed"] == suite["errors"] == suite["skipped"] == suite["failures"] == 1
    assert suite["cases"][0] == {
        "name": "test_missing_ledger_never_created",
        "result": "passed",
        "seconds": 0.12,
    }
    assert len(browser) == 3
    assert all(s["tests"] == 1 and s["seconds"] == 0.8 for s in browser)
    assert all(s["cases"][0]["name"].startswith("desktop •") for s in browser)


@pytest.mark.parametrize(
    "xml",
    [
        None,
        "<testsuite>",
        '<testsuite tests="0" time="0"/>',
        '<testsuite tests="1" failures="1" time="1"><testcase time="1"/></testsuite>',
    ],
)
def test_invalid_or_missing_suite_preserves_history(tmp_path, xml):
    junit_files(tmp_path)
    path = tmp_path / "ui-release.xml"
    if xml is None:
        path.unlink()
    else:
        path.write_text(xml, encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    for name in ("tests.json", "tests.md"):
        (reports / name).write_text("previous", encoding="utf-8")
    assert run(tmp_path, "tests") == 1
    assert all(p.read_text("utf-8") == "previous" for p in reports.iterdir())
