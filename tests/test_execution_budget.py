"""B1–B3. No real credentials, HTTP calls or writes to the live ledger."""
import asyncio
import json
import multiprocessing
import os
import socket
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import budget, cloud
from backend.app import PREFIX, create_app
from backend.retrieval import Retriever

CENT = 100_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    connect = socket.socket.connect
    def deny(sock, address):
        # asyncio creates a loopback socket pair on Windows.
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return connect(sock, address)
        raise AssertionError("socket connection in budget drill")
    assert budget.ledger_path() != budget.LIVE.resolve()
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setenv("RENT_ENV", "dev")
    monkeypatch.setenv("RENT_BUDGET_CNY", "9")
    monkeypatch.setenv("RENT_PHASE", "0")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "synthetic-budget")
    budget.enroll()


def hold(cents):
    return cloud._reserve("text-embedding-v4", "embed_document", cents * CENT)


def settle(row, cents, receipt=None):
    row.update(cost=cents * CENT, reserved=0, status="ok", receipt=receipt or uuid4().hex)
    cloud._settle(row)


def paid(cents):
    row = hold(cents)
    budget.dispatch(row["id"])
    settle(row, cents)


def child(ledger, env, ready, result):
    os.environ.update(RENT_ENV=env, RENT_LEDGER=ledger, RENT_BUDGET_CNY="9")
    ready.wait(timeout=30)
    try:
        hold(2)
        result.put("held")
    except cloud.BudgetExceeded:
        result.put("stopped")


def test_stop_cross_process_atomic():
    paid(898)
    ctx = multiprocessing.get_context("spawn")
    ready, result = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=child, args=(str(budget.ledger_path()), env, ready, result))
               for env in ("test", "dev")]
    for p in workers:
        p.start()
    for p in workers:
        p.join(45)
        assert p.exitcode == 0
    assert sorted([result.get(timeout=3), result.get(timeout=3)]) == ["held", "stopped"]
    assert budget.snapshot()["reserved"] == 2 * CENT
    with pytest.raises(budget.BudgetExceeded):
        hold(1)


def test_901_zero_sends_both_environments(monkeypatch):
    paid(890)
    hold(8)
    sends = []
    def fake(*args, **kwargs):
        sends.append(1)
        raise AssertionError
    monkeypatch.setattr(httpx.AsyncClient, "post", fake)
    monkeypatch.setattr(cloud, "_estimate", lambda _: 3 * CENT)
    with pytest.raises(budget.BudgetExceeded) as stopped:
        asyncio.run(cloud.embed(["synthetic"]))
    assert not sends
    note = json.loads(budget.marker().read_text("utf8"))
    assert stopped.value.notice == note
    assert note["spent"] + note["reserved"] + note["nextUpper"] == 901 * CENT
    assert note["lastRequestSent"] is False and note["reason"] == "projected_overrun"
    monkeypatch.setenv("RENT_ENV","test")
    with pytest.raises(budget.BudgetExceeded):
        budget.check()
    assert budget.snapshot()["calls"] == 2


@pytest.mark.parametrize("mode", ("exact", "provider", "over_upper"))
def test_stop_checkpoint_and_cold_restart(mode):
    with pytest.raises(budget.BudgetExceeded):
        if mode == "exact":
            paid(900)
        elif mode == "provider":
            budget.reconcile(901 * CENT)
        else:
            paid_row = hold(1)
            budget.dispatch(paid_row["id"])
            settle(paid_row, 2)
    p = subprocess.run([sys.executable,"-X","utf8","-m","backend.budget"], capture_output=True,
                       env={**os.environ,"RENT_ENV":"test"}, timeout=20)
    assert p.returncode == budget.STOP_STATUS
    assert json.loads(p.stdout)["code"] == "BUDGET_STOP"
    with pytest.raises(budget.BudgetExceeded):
        budget.enroll()


def test_unsettled_retry_and_duplicate_receipts(monkeypatch):
    for _ in range(2):
        async def timeout(*args, **kw):
            raise httpx.ReadTimeout("synthetic")
        monkeypatch.setattr(httpx.AsyncClient, "post", timeout)
        with pytest.raises(cloud.CloudError):
            asyncio.run(cloud.embed(["synthetic"]))
    a, b = hold(1), hold(1)
    budget.dispatch(a["id"])
    budget.dispatch(b["id"])
    settle(a, 1, "one-receipt")
    settle(a, 1, "one-receipt")
    settle(b, 1, "one-receipt")
    assert budget.snapshot()["spent"] == CENT
    assert budget.snapshot()["reserved"] == CENT * 3
    assert budget.snapshot()["calls"] == 4
    budget.reconcile(CENT)
    assert budget.snapshot()["spent"] == CENT
    assert budget.snapshot()["provider"] == CENT


def test_abandoned_worker_and_missing_usage(monkeypatch):
    row = hold(3)
    budget.dispatch(row["id"])
    second = hold(2)
    budget.dispatch(second["id"])
    cloud._account(second,{})
    cloud._settle(second)
    monkeypatch.setenv("RENT_ENV","test")
    budget.enroll()
    assert budget.snapshot()["reserved"] == 5 * CENT
    assert budget.snapshot()["calls"] == 2


def test_legacy_ceiling_and_shared_storage(monkeypatch):
    monkeypatch.setenv("RENT_BUDGET_CNY","0.02")
    hold(1)
    monkeypatch.setenv("RENT_BUDGET_CNY","99")
    assert budget.snapshot()["remaining"] == CENT
    with pytest.raises(budget.BudgetExceeded):
        hold(2)


def test_no_fake_key_scope_or_controlled_input_no_send(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY","not-a-provider-secret")
    with pytest.raises(cloud.CloudError, match="ledger_scope"):
        asyncio.run(cloud.embed(["synthetic"]))
    assert budget.snapshot()["calls"] == 0


def test_rate_ceiling_all_rows_and_repeated_query():
    assert cloud._estimate({"model":"qwen3-rerank","input":{"query":"x","documents":["a"]*30}}) == 6 * CENT
    assert cloud._estimate({"model":"text-embedding-v4","dimensions":1024,"input":["x"]*10}) == 5 * CENT
    with pytest.raises(cloud.CloudError):
        cloud._estimate({"model":"text-embedding-v4","dimensions":1024,"input":["x"]*11})


def test_background_embedding_stop_not_degraded(tmp_path):
    class Stop:
        async def embed(self, texts, **kwargs):
            hold(901)

    async def run():
        obj=Retriever(tmp_path/"index",cloud=Stop())
        try:
            with pytest.raises(budget.BudgetExceeded):
                await obj.start([])
        finally:
            await obj.close()
    asyncio.run(run())
    assert budget.snapshot()["stopped"]


def test_http_and_sse_stop_are_terminal(tmp_path,monkeypatch):
    monkeypatch.setenv("RENT_BUDGET_ID",budget.BUDGET_ID)

    class Stop:
        async def astream(self, *args, **kwargs):
            hold(901)
            yield {}
    with TestClient(create_app(tmp_path/"sse.sqlite3",workflow=Stop())) as client:
        session=client.post(PREFIX+"/sessions",json={"profile":"甲"}).json()
        path=PREFIX+"/sessions/"+session["sessionId"]
        version=client.get(path).json()["version"]
        with pytest.raises(budget.BudgetExceeded):
            client.post(path+"/runs",json={"version":version,"text":"杭州找房","clientMessageId":str(uuid4())})
        response=client.get(path)
        assert response.status_code == 503 and response.json()["code"] == "BUDGET_STOP"
        assert budget.snapshot()["calls"] == 0
