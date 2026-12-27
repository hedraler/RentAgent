"""Negotiation, authentication, failure and data-isolation cases on the combined read."""

import asyncio

import pytest
from fastapi import HTTPException

from tests.test_pg_vectors import context, response, search, setup_engine


def warm():
    engine, api, units = setup_engine()
    api.allow_joint_read = True
    api.vector_bucket = 9
    api.vector_context.return_value = context(jointRead=True)
    original = search(engine, api)
    assert original["ids"] == ["1", "2"]
    assert "keyword" not in api.vector_candidates.await_args.args[0]
    api.vector_candidates.return_value = dict(response(units), keywords=api.candidates.return_value)
    for method in (api.vector_candidates, api.candidates, api.check):
        method.reset_mock()
    return engine, api, units


def test_joint_only_reuses_public_label_vector_and_rechecks_live_inventory():
    engine, api, _ = warm()
    result = search(engine, api, order="rent", minimum=2000, minimumExclusive=True, budget=4200)
    assert result["ids"] == ["2", "1"]
    assert result["trace"]["queryCache"] == "hit"
    assert "joint" in result["trace"]["timingsMs"]
    assert "keyword" not in result["trace"]["timingsMs"]
    assert "pgvector" not in result["trace"]["timingsMs"]
    assert result["trace"]["degraded"] == []
    assert result["trace"]["reranker"] == "price_order"
    body = api.vector_candidates.await_args.args[0]
    assert body["keyword"] == {"text": "整租", "sort": "rentAsc"}
    assert body["minRentFen"] == 200001 and body["maxRentFen"] == 420000
    assert body["keywordIds"] == [] and "012345" not in repr(body)
    api.check.assert_awaited_once()
    api.candidates.assert_not_awaited()
    engine.embedder.embed.assert_awaited_once()


@pytest.mark.parametrize("condition", ["not_supervised", "no_owner", "expired", "old", "unknown", "cold"])
def test_cold_and_unsupported_requests_follow_es_first(condition):
    engine, api, _ = warm()
    if condition == "not_supervised":
        api.allow_joint_read = False
    if condition == "no_owner":
        api.vector_bucket = None
    if condition == "expired":
        engine._remote._until = 0
    if condition in {"old", "unknown"}:
        engine._remote._until = 0
        api.vector_context.return_value = context() if condition == "old" else context(jointRead="true")
        asyncio.run(engine._remote.context(api))
    if condition == "cold":
        engine._tag_cache.clear()
    api.candidates.side_effect = HTTPException(503)
    with pytest.raises(HTTPException):
        search(engine, api)
    api.vector_candidates.assert_not_awaited()
    engine.embedder.embed.assert_awaited_once()


@pytest.mark.parametrize("status", [401, 403])
def test_joint_unauthorized_does_not_fall_back(status):
    engine, api, _ = warm()
    api.vector_candidates.side_effect = HTTPException(status)
    with pytest.raises(HTTPException) as error:
        search(engine, api)
    assert error.value.status_code == status
    api.candidates.assert_not_awaited()
    api.check.assert_not_awaited()


@pytest.mark.parametrize("broken", ["duplicate", "missing", "negative", "revision", "leaked", "key", "5xx", "timeout"])
def test_invalid_or_failed_joint_read_never_blends_unvalidated_rows(broken):
    engine, api, _ = warm()
    reply = api.vector_candidates.return_value
    row = reply["keywords"][0]
    if broken == "duplicate":
        reply["keywords"] = [row, row]
    if broken == "missing":
        del reply["keywords"]
    if broken == "negative":
        reply["keywords"] = [dict(row, monthlyRentFen=-1)]
    if broken == "revision":
        reply["keywords"] = [dict(row, version=True)]
    if broken == "leaked":
        reply["keywords"] = [dict(row, extra="unsafe")]
    if broken == "key":
        reply["keys"]["9999"] = "0" * 64
    if broken == "5xx":
        api.vector_candidates.side_effect = HTTPException(503)
    if broken == "timeout":
        api.vector_candidates.side_effect = TimeoutError()
    result = search(engine, api)
    api.candidates.assert_awaited_once()
    api.vector_candidates.assert_awaited_once()
    assert result["trace"]["degraded"] == ["vector_store"]
    assert result["trace"]["vectorIds"] == [] and result["ids"] == ["1", "2"]
    assert "unsafe" not in repr(result)


def test_joint_generation_retry_and_unsupported_rotation():
    engine, api, units = warm()
    api.vector_context.return_value = context(2, jointRead=True)
    api.vector_candidates.side_effect = [
        HTTPException(409), dict(response(units, 2), keywords=api.candidates.return_value)
    ]
    result = search(engine, api)
    assert result["trace"]["collection"] == "2"
    assert api.vector_candidates.await_count == 2
    api.candidates.assert_not_awaited()
    engine.embedder.embed.assert_awaited_once()
    api.vector_candidates.reset_mock()
    api.vector_candidates.side_effect = HTTPException(409)
    api.vector_context.return_value = context(3)
    assert search(engine, api)["trace"]["degraded"] == ["vector_store"]
    api.vector_candidates.assert_awaited_once()
    api.candidates.assert_awaited_once()


def test_exclude_target_withdrawal_and_tampered_keys():
    engine, api, units = warm()
    single = dict(response({"2": units["2"]}), keywords=api.candidates.return_value[1:])
    api.vector_candidates.return_value = single
    assert search(engine, api, target="2", skip={"1"})["ids"] == ["2"]
    api.candidates.assert_not_awaited()
    units["2"]["availability"] = "RENTED"
    assert not search(engine, api, target="2")["ids"]
    single["keys"]["1"] = "1" * 64
    with pytest.raises(HTTPException) as err:
        search(engine, api, target="2")
    assert err.value.status_code == 503
    api.candidates.assert_awaited_once()


def test_joint_cancellation_releases_slot_and_never_falls_back():
    engine, api, _ = warm()
    api.vector_candidates.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        search(engine, api)
    assert engine._slots._value == 4
    api.candidates.assert_not_awaited()
    api.check.assert_not_awaited()
