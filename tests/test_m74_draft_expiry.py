"""A draft deadline applies only to the unsubmitted confirmation card."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.agents.adapter import session_context
from backend.agents.grounding import admissible
from backend.agents.policy import Denied
from backend.agents.response_evidence import appointment
from backend.booking import platform
from backend.catalog import SHANGHAI
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_privacy_receipts import two_operations
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def freeze(monkeypatch, now):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(platform, "datetime", Clock)


def snapshot(expiry):
    return {
        "version": 4,
        "listVersion": 1,
        "draft": {"expiresAt": expiry, "name": "测试房源", "requestId": "new"},
        "booking": {"requestId": "old", "status": "ACCEPTED"},
    }


def test_expiry_boundary_and_invalid_time_do_not_restore_an_older_receipt(monkeypatch):
    instant = datetime(2030, 1, 1, 8, 0, tzinfo=SHANGHAI)
    freeze(monkeypatch, instant)
    raw = snapshot("2030-01-01T00:00:00.000001+00:00")
    session = session_context(raw, natural=True)
    read = {"readStatus": True}
    assert appointment(read, session, {})["回执类型"] == "DRAFT"
    # A valid draft can expire while planning. Recheck against the clock at the read.
    freeze(monkeypatch, instant + timedelta(microseconds=1))
    proof = appointment(read, session, {})
    assert proof["回执类型"] == "DRAFT_EXPIRED"
    assert asyncio.run(session["read_status"]()) == (proof["本会话本人回执"], None)
    with pytest.raises(Denied):
        appointment({**read, "latest_booking": raw["booking"]}, session, {})
    for invalid in (None, "", "corrupt", "2030-01-01T08:00:00", 0):
        session = session_context(snapshot(invalid), natural=True)
        proof = appointment(read, session, {})
        assert proof["回执类型"] == "UNCONFIRMED"
        assert "待确认" not in proof["本会话本人回执"]
        assert asyncio.run(session["read_status"]()) == (proof["本会话本人回执"], None)


def test_expired_draft_is_read_only_and_not_a_platform_expiry(flowing, monkeypatch):
    r, p = flowing, flowing.p
    _, draft = two_operations(p)
    before = p.get()
    posts = list(p.platform.posts)
    p.platform.paths.clear()
    freeze(monkeypatch, datetime.fromisoformat(draft["expiresAt"]))
    p.script.set(booking=("read_my_status", {}))
    r.writers.clear()
    r.output = ["这张确认卡已过期，申请未提交。请重新选择看房时间并预览。"]
    turn = r.turn("刚才的申请能确认了吗？")
    events = send(p, turn)
    reply = completed(events)
    assert reply["responseMode"] == "model" and reply["text"] == r.output[0]
    assert "receipt" not in reply
    assert r.writers[-1]["申请核验"]["回执类型"] == "DRAFT_EXPIRED"
    exported = str(p.script.frames) + str(r.writers)
    for key in ("expiresAt", "requestId", "confirmationToken", "operationId"):
        assert draft[key] not in exported
    assert len(send(p, turn)) == 1
    current = p.get()
    for key in ("draft", "booking", "bookingOperation"):
        assert current.get(key) == before.get(key)
    assert not any("/bookings/" in path for path in p.platform.paths)
    assert p.platform.posts == posts


@pytest.mark.parametrize("state", ["SUBMITTING", "VERIFYING"])
@pytest.mark.parametrize("found", [False, True])
def test_elapsed_card_deadline_never_short_circuits_pending_lookup(monkeypatch, state, found):
    raw = snapshot("2001-01-01T00:00:00+08:00")
    raw["bookingOperation"] = {"status": state, "requestId": "new"}
    checked = []

    async def lookup(draft):
        checked.append(draft["requestId"])
        return {"status": "EXPIRED", "requestId": "new"} if found else None

    monkeypatch.setattr(platform, "lookup", lookup)
    session = session_context(raw, natural=True)
    _, receipt = asyncio.run(session["read_status"]())
    proof = appointment({"readStatus": True, "latest_booking": receipt}, session, {})
    assert proof["回执类型"] == ("EXPIRED" if found else "VERIFYING")
    assert checked == ["new"]


def test_no_expired_card_can_be_presented_as_a_trade_or_active_draft():
    info = SimpleNamespace(content={"申请核验": {"回执类型": "DRAFT_EXPIRED"}})
    assert admissible(info, "草稿已经过期，未提交，请重新选时并预览。")
    assert admissible(info, "原确认卡已失效，不能再确认。")
    assert admissible(info, "确认卡已过期，无法继续确认，也不能直接提交。")
    unknown = SimpleNamespace(content={"申请核验": {"回执类型": "UNCONFIRMED"}})
    assert not admissible(unknown, "可以直接确认申请。")
    assert admissible(unknown, "暂时无法核实申请进展，请不要重复提交。")
    for unsupported in (
        "订单已过期。",
        "预约已过期。",
        "房东已拒绝。",
        "待房东确认。",
        "申请已提交。",
        "平台已收件。",
        "草稿仍然有效。",
        "这份草稿尚未过期。",
        "请在原确认卡上点击确认申请。",
        "仍可以直接确认。",
        "请按原号重试。",
        "这份草稿还在等待你确认。",
    ):
        assert not admissible(info, unsupported), unsupported
