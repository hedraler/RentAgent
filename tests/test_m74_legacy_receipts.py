"""Historical-only receipts must not become an extra chat message on save."""

import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from backend.contracts import SessionView
from tests.model_fixtures import body, send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def old_session(p):
    """The previous version stored this booking without a corresponding message."""
    assert p.app.state.contract_transport and p.app.state.store.dialect == "sqlite"
    rid = str(uuid4())
    p.platform.created[1, rid] = dict(
        id=611, unitId=12, propertyId=12, startsAt=p.platform.slot, requestId=rid, status="ACCEPTED"
    )
    with closing(sqlite3.connect(p.db)) as db, db:
        state = json.loads(
            db.execute("SELECT state FROM sessions WHERE id=?", (p.sid,)).fetchone()[0]
        )
        state["booking"] = dict(
            id="611",
            unitId="12",
            propertyId="12",
            name="旧房源",
            requestId=rid,
            slot=p.platform.slot,
            status="REQUESTED",
            simulated=False,
        )
        state["messages"].extend(
            [
                dict(id="old-question", role="user", text="查房"),
                dict(id="old-answer", role="assistant", text="已查看。"),
            ]
        )
        state["version"] += 1
        db.execute("UPDATE sessions SET state=? WHERE id=?", (json.dumps(state), p.sid))
    p.platform.paths.clear()
    return rid


def check_pair(p, fmt, text, *, partial=False):
    before = p.get()
    assert p.get() == before
    data = {**body(before, text), "streamFormat": fmt}
    events = send(p, data)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["runId"] for e in events}) == 1
    assert events[-1]["type"] == "completed"
    end = events[-1]["data"]
    assert end["status"] == ("partial" if partial else "completed")
    view = p.get()
    SessionView.model_validate(view)
    assert view["version"] == before["version"] + 1
    assert view["listVersion"] == before["listVersion"]
    n = len(before["messages"])
    assert view["messages"][:n] == before["messages"]
    assert len(view["messages"]) == n + 2
    user, reply = view["messages"][n:]
    assert user["role"] == "user" and user["id"] == data["clientMessageId"]
    assert (
        reply["role"] == "assistant"
        and reply["id"] == events[-1]["runId"] == view["lastRun"]["runId"]
    )
    assert reply["text"] == "".join(
        e["data"]["text"] for e in events if e["type"] == "answer_delta"
    )
    if fmt in {"live", "delta"}:
        assert end["baseVersion"] == before["version"] and end["baseMessages"] == n
        assert end["view"] == {**view, "messages": [user, reply]}
    else:
        assert end["view"] == view
    replays = send(p, data)
    assert (
        len(replays) == 1
        and replays[0]["type"] == "completed"
        and replays[0]["data"]["view"] == view
    )
    assert p.get() == view
    return view, reply


@pytest.mark.parametrize("fmt", ["live", "delta", "compact", "v1"])
@pytest.mark.parametrize("decision", ["help", "confirm", "lookup_failure", "read"])
def test_old_receipt_is_never_appended_as_a_new_chat_card(flowing, fmt, decision):
    p = flowing.p
    rid = old_session(p)
    old = p.get()["booking"]
    failure = decision == "lookup_failure"
    if decision in {"help", "confirm"}:
        p.script.set(jobs=[decision])
        text = "能做什么？" if decision == "help" else "帮我付款。"
        flowing.output = ["可以帮你找房。"] if decision == "help" else ["我不能替你付款。"]
    else:
        p.script.set(booking=("read_my_status", {}))
        p.platform.failure = "lookup" if failure else ""
        text = "我的申请进度呢？"
        flowing.output = ["房东已接受，待支付预约款。"]
    view, reply = check_pair(p, fmt, text, partial=failure)
    assert reply["responseMode"] == ("degraded" if failure else "model")
    if decision == "read":
        assert reply["receipt"] == view["booking"] == {**old, "status": "ACCEPTED"}
    else:
        assert "receipt" not in reply and view["booking"] == old
    lookups = [path.split("/")[-1] for path in p.platform.paths if "/bookings/" in path]
    assert lookups == ([rid] if decision in {"read", "lookup_failure"} else [])
    assert not p.platform.posts and p.client.get(p.path, headers=p.other).status_code == 404


@pytest.mark.parametrize("pos,both", [(1, False), (2, False), (2, True)])
def test_reading_another_window_does_not_supersede_the_unsubmitted_draft(flowing, pos, both):
    p = flowing.p
    homes = p.run("在杭州找房")["messages"][-1]
    data = dict(
        version=p.get()["version"],
        messageId=homes["id"],
        unitId=homes["unitIds"][0],
        slot=p.platform.slot,
    )
    snapshot = p.client.post(p.path + "/drafts", json=data).raise_for_status().json()
    draft = snapshot["draft"]
    options = dict(booking=("read_window", {"position": pos}))
    if both:
        options["advisor"] = ("inspect_home", {"position": pos, "features": ["area"]})
    p.script.set(**options)
    flowing.output = ["可以在可选范围内提出申请。"]
    view, reply = check_pair(p, "live", "再看一下可以申请的时间。")
    assert reply["visit"]["unitId"] == homes["unitIds"][pos - 1]
    assert view["draft"] == draft and p.op(draft).json()["status"] == "WAITING"
    assert draft["confirmationToken"] not in str(reply)
    assert not p.platform.posts
    # The old card remains bound to its own ID. Creating a new preview
    # explicitly, rather than reading another window, supersedes it.
    new = (
        p.client.post(
            p.path + "/drafts",
            json={**data, "version": view["version"], "unitId": homes["unitIds"][1]},
        )
        .raise_for_status()
        .json()["draft"]
    )
    assert new["draftId"] != draft["draftId"] and new["unitId"] == homes["unitIds"][1]
    assert p.op(draft).status_code == 409
    with closing(sqlite3.connect(p.db)) as db:
        row = db.execute(
            "SELECT status FROM booking_ops WHERE id=?", (draft["operationId"],)
        ).fetchone()
        assert row == ("SUPERSEDED",)
    assert p.op(new).json()["status"] == "WAITING"
    assert not p.platform.posts


@pytest.mark.parametrize("lost", [False, True])
def test_transaction_cards_and_chat_reconciliation_are_distinct(flowing, lost):
    p = flowing.p
    homes = p.run("在杭州找房")["messages"][-1]
    data = dict(
        version=p.get()["version"],
        messageId=homes["id"],
        unitId=homes["unitIds"][0],
        slot=p.platform.slot,
    )
    preview = p.client.post(p.path + "/drafts", json=data).raise_for_status().json()
    draft = preview["draft"]
    rid = draft["requestId"]
    assert preview["messages"][-1]["preview"]["requestId"] == rid
    assert draft["confirmationToken"] not in json.dumps(preview["messages"])
    p.platform.failure = "after" if lost else ""
    confirmation = p.confirm(draft)
    assert confirmation.status_code == (202 if lost else 200)
    initial = p.get()
    if lost:
        assert initial["bookingOperation"]["status"] == "VERIFYING"
        assert not any(m.get("receipt") for m in initial["messages"])
    else:
        card = initial["messages"][-1]
        assert card["actions"] == ["order"] and card["receipt"] == initial["booking"]
        assert card["receipt"]["status"] == "REQUESTED"
    p.platform.created[1, rid]["status"] = "ACCEPTED"
    p.platform.failure = ""
    p.platform.paths.clear()
    p.script.set(booking=("read_my_status", {}))
    flowing.output = ["房东已接受，待支付预约款。"]
    current, reply = check_pair(p, "live", "查看刚才那笔申请。")
    assert reply["responseMode"] == "model"
    assert current["draft"] is None and current["bookingOperation"]["status"] == "COMPLETED"
    assert current["booking"] == current["bookingOperation"]["booking"] == reply["receipt"]
    assert (reply["receipt"]["requestId"], reply["receipt"]["status"]) == (rid, "ACCEPTED")
    assert [path.split("/")[-1] for path in p.platform.paths if "/bookings/" in path] == [rid]
    assert p.op(draft).json()["status"] == "COMPLETED"
    assert p.confirm(draft).json()["booking"] == reply["receipt"]
    assert p.get() == current and p.platform.posts == [rid]
