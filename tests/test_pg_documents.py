"""All embedding and job responses here are synthetic. No ledger access or network I/O."""

import asyncio
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend import budget, cloud
from backend.retrieval import pg_documents, pg_job
from backend.retrieval.documents import INDEX_VERSION, document
from backend.retrieval.index import DIM, MODEL


def task(uid):
    return dict(
        generation=4,
        unitId=uid,
        revision=2,
        sourceDigest="a" * 64,
        leaseId=str(uuid4()),
        model=MODEL,
        template=INDEX_VERSION,
        dimensions=DIM,
        unit=dict(
            unitId=uid,
            revision=2,
            title="样例户型",
            propertyId=12,
            unitName="整套",
            community="南园",
            city="杭州",
            district="西湖区",
            rentalMode="WHOLE",
            monthlyRentFen=240000,
            area=71.2,
            description="南向采光",
        ),
    )


def receipt(i, state):
    return {"unitId": i, "state": state}


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud, "embed", AsyncMock(return_value=[[0.25] * DIM]))
    monkeypatch.setattr(pg_documents, "check_authorization", lambda _: None)
    return pg_documents.DocumentJournal(tmp_path, "exercise")


def sample():
    return document(
        dict(
            unitId="1",
            propertyId="2",
            city="杭州",
            district="西湖区",
            revision=1,
            availability="AVAILABLE",
            rentalMode="WHOLE",
            monthlyRentFen=100000,
        )
    )


def test_offline_and_closed_grant_never_dispatch(tmp_path, monkeypatch):
    embed = AsyncMock()
    monkeypatch.setattr(cloud, "embed", embed)
    job = pg_documents.DocumentJournal(tmp_path, "exercise")
    assert asyncio.run(job.obtain([sample()], approved=False)) == [None]
    with pytest.raises(budget.CloudError, match="document_grant_required"):
        asyncio.run(job.obtain([sample()], approved=True))
    embed.assert_not_awaited()


def test_known_rejection_frees_only_unbilled_requests(journal):
    cloud.embed.side_effect = budget.CloudError("unreviewed_input")
    with pytest.raises(budget.CloudError):
        asyncio.run(journal.obtain([sample()], approved=True))
    with closing(sqlite3.connect(journal.path)) as db:
        assert db.execute("SELECT count(*) FROM embeddings").fetchone() == (0,)


def test_uncertain_charge_stays_blocked_on_restart(journal):
    async def failure(*args, **kwargs):
        cloud._scopes.get()[-1].records.append({"status": "unknown"})
        raise budget.CloudError("connection_error")

    cloud.embed.side_effect = failure
    with pytest.raises(budget.CloudError, match="connection_error"):
        asyncio.run(journal.obtain([sample()], approved=True))
    restarted = pg_documents.DocumentJournal(journal.path.parent, journal.env)
    with pytest.raises(budget.CloudError, match="uncertain_document_receipt"):
        asyncio.run(restarted.obtain([sample()], approved=True))
    cloud.embed.assert_awaited_once()
    assert asyncio.run(restarted.obtain([sample()], approved=False)) == [None]


def test_lost_commit_reuses_result_and_never_embeds_done_or_stale(journal):
    worker = object.__new__(pg_job.Worker)
    worker.cache = None
    worker.journal = journal
    worker.approved_documents = True
    attempts = [task(1), task(2), task(3)]
    replies = [receipt(1, "DONE"), receipt(2, "MISSING"), receipt(3, "STALE")]
    worker._post = AsyncMock(side_effect=[attempts, replies, TimeoutError()])
    with pytest.raises(TimeoutError):
        asyncio.run(worker.batch(4))
    cloud.embed.assert_awaited_once()
    assert len(cloud.embed.await_args.args[0]) == 1
    assert cloud.embed.await_args.kwargs == {"kind": "document"}
    assert worker._post.await_args.args[1][0]["unitId"] == 2
    retry = task(2)
    retry["generation"] = 5
    worker.approved_documents = False
    worker._post = AsyncMock(side_effect=[[retry], [receipt(2, "MISSING")], [receipt(2, "DONE")]])
    assert asyncio.run(worker.batch(5)) == ["DONE"]
    cloud.embed.assert_awaited_once()
    payload = worker._post.await_args.args[1][0]
    assert payload["vector"] == [0.25] * DIM and payload["leaseId"] == retry["leaseId"]


@pytest.mark.parametrize("bad", [[0.0] * DIM, [1.0], [float("nan")] * DIM, [70000] * DIM])
def test_invalid_document_vector_cannot_be_published(journal, bad):
    cloud.embed.return_value = [bad]
    with pytest.raises(ValueError):
        asyncio.run(journal.obtain([sample()], approved=True))
    assert asyncio.run(journal.obtain([sample()], approved=False)) == [None]
