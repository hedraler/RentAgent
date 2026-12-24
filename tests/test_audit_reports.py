"""Offline report integrity checks, including deliberately inconsistent copies."""

import pytest

from deploy import audit_reports as audit


def test_reference_live_turns_have_reproducible_counts():
    report = audit.read("verified/agent-delivery-http.json")
    counts = audit.check_turns(report)
    assert counts["tasks"] == len(audit.agent.CASES)
    assert counts["turns"] == sum(map(len, audit.agent.CASES.values()))


@pytest.mark.parametrize(
    "defect",
    ["duration", "identity", "tool", "engine", "partial", "tokens", "attribution", "task_time"],
)
def test_changes_to_stored_turns_are_detected(defect):
    report = audit.read("verified/agent-delivery-http.json")
    row = report["tasks"][0]["turns"][0]
    if defect == "duration":
        row["firstAnswerMs"] = 999999
    if defect == "identity":
        row["run"]["runId"] = report["tasks"][1]["turns"][0]["run"]["runId"]
    if defect == "tool":
        row["toolChecks"]["verifyParams"] = False
    if defect == "engine":
        row["run"]["retrieval"]["keywordBackend"] = "local-bm25"
    if defect == "partial":
        report["tasks"].pop()
    if defect == "tokens":
        row["run"]["usage"]["inputTokens"] += 1
    if defect == "attribution":
        row["run"]["tools"][0]["source"] = "policy"
    if defect == "task_time":
        report["summary"]["taskLatency"]["p95Ms"] += 1
    with pytest.raises(ValueError):
        audit.check_turns(report)


@pytest.mark.parametrize("key", ["calls", "inputTokens", "outputTokens"])
def test_usage_validation_detects_mismatched_counts(key):
    single = dict(calls=2, inputTokens=5, outputTokens=0)
    rows = [{"run": {"usage": single}} for _ in range(2)]
    total = dict(calls=4, inputTokens=10, outputTokens=0)
    audit.check_usage(rows, total)
    for value in (total[key] + 1, True, -1, float(total[key])):
        with pytest.raises(ValueError, match="Run receipts disagree"):
            audit.check_usage(rows, {**total, key: value})


def test_business_trace_score_must_count_version_conflict_as_failed():
    report = audit.read("langfuse-business.json")
    # This is a frozen historical evidence set, not a trace from the current checkout.
    sha = audit.read("verified/agent-delivery-http.json")["appSha256"]
    current = audit.app_fingerprint()
    if current != sha:
        with pytest.raises(ValueError, match="Incomplete application trace evidence"):
            audit.traces(report, current)
    assert audit.traces(report, sha)["scores"] == 10
    next(r for r in report["rows"] if r["case"] == "outdated")["value"] = 1
    with pytest.raises(ValueError):
        audit.traces(report, sha)


def test_load_summaries_bind_to_raw_data():
    measured = audit.read("load.json")
    audit.check_load(measured)
    measured["requests"][0]["ms"] = 123456
    with pytest.raises(ValueError):
        audit.check_load(measured)


def test_original_scores_are_recomputable_without_api_credentials():
    assert audit.parsing()["n"] == 120
    assert set(audit.ranking()) == {"A", "B", "C"}


def test_replay_rejects_scores_from_another_trace(monkeypatch):
    original = audit.read
    traces = original("langfuse.json")
    traces["rows"][0]["scores"]["ndcg5"] = -1
    monkeypatch.setattr(
        audit, "read", lambda path: traces if path == "langfuse.json" else original(path)
    )
    with pytest.raises(ValueError):
        audit.ranking()


@pytest.mark.parametrize("defect", ["filename", "missing", "failure", "skip", "count", "time"])
def test_integrity_checker_accepts_real_exporter_labels_and_detects_damage(tmp_path, defect):
    from deploy.evidence import SUITES, junit_report

    for filename in SUITES.values():
        (tmp_path / filename).write_text(
            '<testsuite tests="1" time="0.2"><testcase name="sample" time="0.1"/></testsuite>',
            encoding="utf8",
        )
    suites = junit_report(tmp_path)["suites"]
    assert audit.check_suites(suites) == dict.fromkeys(SUITES, 1)
    if defect == "filename":
        suites[0]["name"] = SUITES["pytest"]
    if defect == "missing":
        suites.pop()
    if defect == "failure":
        suites[0]["cases"][0]["result"] = "failure"
    if defect == "skip":
        suites[0]["skipped"] = 1
    if defect == "count":
        suites[0]["passed"] += 1
    if defect == "time":
        suites[0]["cases"][0]["seconds"] = -1
    with pytest.raises(ValueError, match="JUnit"):
        audit.check_suites(suites)
