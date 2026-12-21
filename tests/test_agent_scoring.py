"""Negative controls for the tool-policy scorer. No server or cloud dependency."""

from copy import deepcopy

import pytest

from evals.agent import CASES, B, C, evaluate_item


def sample(case, i):
    step = CASES[case][i]
    f = {"station": "江陵路", "condition": "工作日09:00前到达", "commuteMode": "地铁"}
    f.update(step["filters"])
    if case == "unverified":
        f["station"] = "未知"
    run = {
        "tools": [{"name": "check_units", "ids": step["verify"], "status": "ok"}],
        "routeReuse": {"session": [], "redis": []},
        "replans": 0,
        "transport": "stdio",
        "degraded": [],
    }
    view = {
        "lastRun": run,
        "filters": f,
        "messages": [{"text": "未知"}],
        "profile": "甲",
        "units": [{"unitId": uid} for uid in step["ids"]],
    }
    return step, view


def score(step, view, *, session=False):
    known = {(uid, ("江陵路", "工作日09:00前到达", "地铁")) for uid in B}
    return evaluate_item(
        step,
        view,
        {"action": "search"},
        live=False,
        stack=True,
        seen=known,
        session_seen=deepcopy(known) if session else set(),
    )["checks"]["toolPolicy"]


@pytest.mark.parametrize(("case", "index"), [("unverified", 0), ("route_change", 1)])
def test_unverified_or_different_time_must_call_tool_even_after_cache_hit(case, index):
    step, view = sample(case, index)
    run = view["lastRun"]
    assert not score(step, view)
    run["routeReuse"]["redis"] = B
    assert not score(step, view)
    run["routeReuse"]["redis"] = []
    run["tools"].append(
        {
            "name": "estimate_routes",
            "ids": B,
            "matchesPlan": True,
            "knownIds": [],
            "status": "ok",
        }
    )
    assert score(step, view)
    run["tools"][-1]["matchesPlan"] = False
    assert not score(step, view)
    run["tools"][-1].update(matchesPlan=True, knownIds=C)
    assert not score(step, view)


def test_cache_needs_evidence_and_session_memo_cannot_be_shared():
    step, view = sample("route_reuse", 0)
    assert not score(step, view)
    run = view["lastRun"]
    run["routeReuse"]["redis"] = B
    assert score(step, view)
    run["routeReuse"]["redis"] = B + B
    assert not score(step, view)
    step, view = sample("route_reuse", 1)
    run = view["lastRun"]
    run["routeReuse"]["session"] = B
    run["tools"].append(
        {
            "name": "estimate_routes",
            "ids": ["U101"],
            "matchesPlan": True,
            "knownIds": ["U101"],
            "status": "ok",
        }
    )
    assert not score(step, view)
    assert score(step, view, session=True)
    run["tools"].reverse()
    assert not score(step, view, session=True)


@pytest.mark.parametrize(
    "field, bad",
    [
        ("keywordBackend", "local-bm25"),
        ("vectorBackend", "cosine/text-embedding-v4"),
        ("vectorBackend", "milvus-lite/local-hash"),
        ("vectorBackend", "milvus-lite/text-embedding-v4"),
        ("vectorBackend", "milvus-standalone/local-hash"),
        ("reranker", "disabled"),
        ("reranker", "skipped"),
        ("reranker", "local-lexical"),
        ("vectorIds", []),
        ("fusedIds", []),
        ("rankedIds", ["U103", "U103"]),
    ],
)
def test_live_evidence_requires_real_query_engines(field, bad):
    from evals.agent import retrieval_evidence

    trace = {
        "vectorBackend": "milvus-standalone/text-embedding-v4",
        "keywordBackend": "mysql-ngram",
        "reranker": "cloud",
        "vectorIds": ["U102", "U103"],
        "fusedIds": ["U103", "U102"],
        "rankedIds": ["U102", "U103"],
    }
    step = {"action": "search", "verify": trace["rankedIds"]}
    assert retrieval_evidence(step, {"retrieval": trace}, live=True, stack=True)
    assert not retrieval_evidence(step, {"retrieval": {**trace, field: bad}}, live=True, stack=True)
    assert not retrieval_evidence(step, {}, live=True, stack=True)


def test_only_valid_candidate_sets_can_skip_new_retrieval():
    from evals.agent import retrieval_evidence

    trace = {"candidateCache": "hit", "rankedIds": ["U102", "U103"]}
    step = {"action": "search", "verify": ["U103", "U102"]}
    assert retrieval_evidence(step, {"retrieval": trace}, live=True, stack=True)
    assert not retrieval_evidence(step, {"retrieval": trace}, live=True, stack=False)
    step["verify"] = ["U103"]
    assert not retrieval_evidence(step, {"retrieval": trace}, live=True, stack=True)
    assert not retrieval_evidence(
        {"action": "rules", "verify": None}, {"retrieval": trace}, live=True, stack=True
    )
