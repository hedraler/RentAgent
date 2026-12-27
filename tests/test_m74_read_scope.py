"""Housing-only is a voluntary reduction, never a grant or a classifier."""

import asyncio
import time

import pytest
from fastapi import HTTPException

from backend.agents.policy import Denied, Settings, TurnBudget
from tests.model_fixtures import send, tenant  # noqa: F401
from tests.test_m74_response import completed, flowing, natural  # noqa: F401


def restricted(r):
    return {**r.turn("同一份脱敏问句"), "readScope": "housing"}


def test_scoped_asgi_read_preview_replay_and_followup(flowing):  # noqa: F811
    r = flowing
    payload = restricted(r)
    result = send(r.p, payload)
    completed(result)
    view = r.p.get()
    assert view["lastRun"]["stages"]["housingOnly"] == 1
    assert result[-1]["data"]["timings"]["housingOnly"] == 1
    assert any(e["type"] == "preview" for e in result)
    cards = r.writers[0]["可租房源核验"]
    assert cards and all(set(c) == {"月租元", "面积㎡"} for c in cards.values())
    assert len(send(r.p, payload)) == 1 and r.p.get() == view
    r.p.script.set(advisor=("inspect_home", {"position": 1, "features": ["lift"]}))
    r.output = ["资料未注明电梯。"]
    completed(send(r.p, restricted(r)))
    assert r.p.get()["lastRun"]["stages"]["housingOnly"] == 1
    assert r.writers[-1]["可租房源核验"] == {"第一套": {"资料未注明": ["电梯"]}}
    r.p.script.set(advisor=("compare_homes", {"positions": [1, 2]}))
    r.output = ["两套已核实。"]
    completed(send(r.p, restricted(r)))
    assert r.p.get()["lastRun"]["stages"]["housingOnly"] == 1
    assert r.p.get()["lastAction"] == "compare"


def test_scope_cannot_import_an_unrestricted_history(flowing):  # noqa: F811
    r = flowing
    completed(send(r.p, r.turn()))
    prior = r.p.get()
    frames = list(r.p.script.frames)
    rejected = r.p.client.post(r.p.path + "/runs", json=restricted(r))
    assert rejected.status_code in (403, 409) and r.p.get() == prior
    assert r.p.script.frames == frames


@pytest.mark.parametrize("role", ["booking", "route"])
def test_scoped_role_denied_even_if_model_delegates(flowing, role):  # noqa: F811
    r = flowing
    r.p.script.set(jobs=[role])
    frames = send(r.p, restricted(r))
    assert len(r.p.script.frames) == 1 and not r.writers
    assert not any(k["type"] == "commute" for k in frames)
    assert all(k["kind"] != "tool" for k in r.p.get().get("lastRun", {}).get("agents", []))


@pytest.mark.parametrize("bad", ["booking", "all", "route", "", True, ["housing"], {}])
def test_no_permission_expansion_fields(flowing, bad):  # noqa: F811
    r = flowing
    rejected = r.p.client.post(r.p.path + "/runs", json={**restricted(r), "readScope": bad})
    assert rejected.status_code in (400, 422)
    assert not r.p.script.frames


@pytest.mark.parametrize(
    "role,name",
    [
        ("booking", "read_my_status"),
        ("booking", "read_window"),
        ("route", "resolve_destination"),
        ("route", "estimate_commute"),
        ("advisor", "read_rules"),
        ("search", "next_batch"),
    ],
)
def test_tool_gate_checks_each_read(role, name):
    full = Settings(flow="supervised", response="stream", maps=True)
    narrow = full.housing()
    assert full.maps and full.allows("booking") and not narrow.maps
    ledger = TurnBudget(narrow, time.monotonic() + 20, lambda _: None)

    async def forbidden():
        raise AssertionError("must block before access")

    with pytest.raises(Denied):
        asyncio.run(ledger.read(role, name, forbidden))
    assert ledger.tools == 0
    search = Settings(roles=frozenset({"search"})).housing()
    assert not search.allows("advisor") and search.allows("search")


@pytest.mark.parametrize(
    "bad",
    [
        "booking",
        "draft",
        "bookingOperation",
        "routeMemo",
        "commute",
        "pendingRoute",
        "receipt",
        "visit",
        "prefs",
        "mixed",
    ],
)
def test_no_private_context_reaches_an_eligible_housing_request(bad):
    from backend.app import guard_housing

    snapshot = {"messages": []}
    prefs = {}
    guard_housing(snapshot, prefs)
    if bad == "prefs":
        prefs = {"quiet": {"value": True}}
    elif bad in {"commute", "pendingRoute"}:
        snapshot["assistantContext"] = {bad: {"focus": {}}}
    elif bad in {"receipt", "visit"}:
        snapshot.update(lastRun={"stages": {"housingOnly": 1}}, messages=[{bad: {"private": True}}])
    elif bad == "mixed":
        snapshot["messages"] = [{"role": "user"}]
    else:
        snapshot[bad] = {"private": True}
    with pytest.raises(HTTPException):
        guard_housing(snapshot, prefs)
