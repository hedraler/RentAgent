"""Pure scorer and version checks. No service, credentials or database required."""

import httpx
import pytest

from evals.agent import check_http_source, timeout_flags, turn_metrics


def completed(passed, *degraded, tools=()):
    return {
        "checks": {"toolPolicy": passed},
        "run": {"degraded": list(degraded), "tools": [{"status": s} for s in tools]},
    }


def test_tool_policy_denominators_and_legacy_fields():
    rows = [completed(True), completed(True), completed(False)]
    incomplete = [timeout_flags(RuntimeError(), {})]
    stats = turn_metrics(rows, incomplete, planned=6)
    assert stats["turns"] == 6
    assert stats["attemptedTurns"] == 4
    assert stats["unattemptedTurns"] == 2
    assert stats["actualTurns"] == 3
    assert stats["incompleteTurns"] == 1
    assert stats["toolPolicyPass"] == 2
    assert stats["toolPolicyRate"] == stats["toolPolicyRatePlanned"] == 2 / 6
    assert stats["toolPolicyRateAttempted"] == 2 / 4
    assert stats["toolPolicyRateCompleted"] == 2 / 3


def test_timeout_turns_are_deduplicated_and_only_explicit_signals_count():
    rows = [
        completed(False, "route_timeout", "verify_timeout", tools=["timeout", "timeout"]),
        completed(False, "verify_unavailable", tools=["timeout"]),
        completed(True, "rerank_timeout"),
        completed(True, "rerank", "local_parser", "vector_search"),
        completed(False, "route_unavailable", tools=["failed"]),
    ]
    incomplete = [
        timeout_flags(httpx.ReadTimeout("client"), {}),
        timeout_flags(RuntimeError(), {"serverTimeout": True}),
        timeout_flags(TimeoutError(), {"serverTimeout": True}),
        timeout_flags(httpx.ConnectError("connection"), {}),
    ]
    stats = turn_metrics(rows, incomplete, planned=12)
    assert stats["clientTimeouts"] == stats["serverTimeouts"] == 2
    assert stats["timeouts"] == stats["incompleteTimeouts"] == 3
    assert stats["completedTimeouts"] == 3
    assert stats["timeoutTurns"] == 6
    assert stats["timeoutRate"] == 6 / 9


@pytest.mark.parametrize("status", [408, 504, 429, 503])
def test_http_timeout_status_without_sse(status):
    request = httpx.Request("POST", "https://example.invalid/")
    error = httpx.HTTPStatusError("failed", request=request, response=httpx.Response(status))
    flags = timeout_flags(error, {})
    assert not flags["clientTimeout"]
    assert flags["serverTimeout"] == flags["timeout"] == (status in (408, 504))


def test_no_observations_have_no_rate():
    stats = turn_metrics([], [], planned=3)
    assert stats["toolPolicyRatePlanned"] == 0
    assert stats["toolPolicyRateCompleted"] is None
    assert stats["toolPolicyRateAttempted"] is None
    assert stats["timeoutRate"] is None


def test_http_fingerprint_is_required_and_must_match_local_application():
    from backend.revision import app_fingerprint

    actual = app_fingerprint()
    assert check_http_source({"appSha256": actual}) == actual
    for health in ({}, {"appSha256": None}, {"appSha256": "0" * 64}):
        with pytest.raises(RuntimeError, match="fingerprint"):
            check_http_source(health)
