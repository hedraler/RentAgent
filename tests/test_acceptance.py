"""Repeat each acceptance scenario with a clean app and read the actual run evidence."""

import json

import pytest

from evals.acceptance import run_case


@pytest.mark.parametrize("key", [f"A{n:02d}" for n in range(1, 27)])
def test_acceptance(key):
    row = run_case(key)
    assert row["status"] == "passed", (key, row.get("line"), row.get("error"))
    assert row["observations"] and row["counts"]["turns"] == len(row["runs"])
    assert row["runId"] == row["runs"][-1]["runId"]
    assert len({run["runId"] for run in row["runs"]}) == len(row["runs"])
    assert row["counts"]["bookings"] == row["businessCalls"].count("submit")
    serialized = json.dumps(row, ensure_ascii=False)
    for blocked in (
        "ra_device",
        "confirmationToken",
        "sessionId",
        "clientMessageId",
        '"text":',
        '"messages":',
    ):
        assert blocked not in serialized
