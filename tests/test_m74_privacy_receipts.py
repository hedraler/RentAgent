"""Check private projections and operation attribution with a disposable Java transport."""

import json

import pytest

from backend import cloud
from backend.agents.policy import scrub
from backend.app import PREFIX
from backend.booking.platform import TERMINAL_OPERATION_NOTES
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


@pytest.fixture(params=["controlled", "stream"])
def client_mode(request, monkeypatch):
    monkeypatch.setenv("RENT_AGENT_RESPONSE", request.param)
    if request.param == "controlled":
        return request.getfixturevalue("tenant"), None
    r = request.getfixturevalue("flowing")
    return r.p, r


def two_operations(p):
    """Seed one older, accepted booking and a distinct new draft using only fake HTTP."""
    p.script.set(search=("search_homes", {"city": "杭州", "order": "rent"}))
    homes = p.run("杭州找房")["messages"][-1]

    def preview(i):
        body = {
            "version": p.get()["version"],
            "messageId": homes["id"],
            "unitId": homes["unitIds"][i],
            "slot": p.platform.slot,
        }
        return p.client.post(p.path + "/drafts", json=body).raise_for_status().json()["draft"]

    first = preview(0)
    assert p.confirm(first).status_code == 200
    p.platform.created[1, first["requestId"]]["status"] = "ACCEPTED"
    second = preview(1)
    assert first["unitId"] != second["unitId"]
    return first, second


@pytest.mark.parametrize("state", ["REJECTED", "DISMISSED", "DRAFT", "VERIFYING", "OUTAGE"])
def test_latest_operation_never_borrows_an_older_receipt(client_mode, state):
    p, writer = client_mode
    older, new = two_operations(p)
    if state == "DISMISSED":
        path = PREFIX + "/booking-drafts/" + new["draftId"] + "/dismiss"
        choice = {k: new[k] for k in ("draftVersion", "confirmationToken")}
        assert p.client.post(path, json=choice).status_code == 200
    elif state == "REJECTED":
        p.platform.failure = "price"
        assert p.confirm(new).status_code == 409
    elif state in {"VERIFYING", "OUTAGE"}:
        p.platform.failure = "before"
        assert p.confirm(new).status_code == 202
    p.platform.failure = "lookup" if state == "OUTAGE" else ""
    before = p.get()
    posts = list(p.platform.posts)
    p.platform.paths.clear()
    p.script.set(booking=("read_my_status", {}))
    if writer:
        writer.writers.clear()
        writer.output = [
            {
                "REJECTED": "最近一次申请操作未成功。",
                "DISMISSED": "最近一次草稿已放弃。",
                "DRAFT": "目前只有待确认草稿。",
                "VERIFYING": "原申请还在核对中。",
                "OUTAGE": "这句不会被调用。",
            }[state]
        ]
    after = p.run("刚才第二套的申请怎么样了？")
    reply = after["messages"][-1]
    assert after["version"] == before["version"] + 1
    assert (
        after["booking"] == before["booking"]
        and after["booking"]["requestId"] == older["requestId"]
    )
    assert after.get("bookingOperation") == before.get("bookingOperation")
    assert after.get("draft") == before.get("draft") and p.platform.posts == posts
    assert "receipt" not in reply and "房东已接受" not in reply["text"]
    lookups = [path.split("/")[-1] for path in p.platform.paths if "/bookings/" in path]
    assert lookups == ([new["requestId"]] if state in {"VERIFYING", "OUTAGE"} else [])
    if state == "OUTAGE":
        assert "暂时无法核对申请" in reply["text"]
        if writer:
            assert reply["responseMode"] == "degraded" and not writer.writers
    elif writer:
        assert reply["responseMode"] == "model"
        status = writer.writers[-1]["申请核验"]
        assert status["回执类型"] == state
        if state in TERMINAL_OPERATION_NOTES:
            assert status["本会话本人回执"] == TERMINAL_OPERATION_NOTES[state]
    elif state in TERMINAL_OPERATION_NOTES:
        assert reply["text"] == TERMINAL_OPERATION_NOTES[state]
    exported = str(p.script.frames) + str(writer.writers if writer else [])
    for draft in (older, new):
        assert draft["requestId"] not in exported and draft["confirmationToken"] not in exported


@pytest.mark.parametrize(
    ("source", "secret"),
    [
        ("我的护照号码是SYNTHQ73", "SYNTHQ73"),
        ("我的护照号：ＳＹＮＴＨＱ７３", "SYNTHQ73"),
        ("员工编号为SY73AF", "SY73AF"),
        ("我的学号是SN-73", "SN-73"),
        ("驾驶证编号是AB2-31", "AB2-31"),
        ("我的住处是虚构星甲小区", "虚构星甲"),
        ("我现在住的是合成星乙公寓", "合成星乙"),
        ("收件地址：合成星丙园", "合成星丙"),
        ("我的工作单位是虚构云丁科技", "虚构云丁"),
        ("我目前就职于合成五号企业", "合成五号"),
        ("我在虚构星甲公司上班", "虚构星甲"),
        ("孩子在虚构星乙小学上学", "虚构星乙"),
        ("我的学校是虚构星丙大学", "虚构星丙"),
        ("学校地址为合成星丁路", "合成星丁"),
    ],
)
def test_explicit_private_spans_preserve_neighboring_rental_constraints(source, secret):
    masked = scrub("杭州整租，" + source + "，预算3500，优先采光。")
    assert secret not in masked and "【" in masked
    assert "杭州整租" in masked and "预算3500" in masked and "优先采光" in masked


@pytest.mark.parametrize(
    "text",
    ["在家办公", "一周只去一次公司", "我平时在家办公", "明早到合成大学地铁站", "学校附近有房吗"],
)
def test_public_destinations_and_general_work_preferences_remain_available(text):
    assert scrub(text) == text


def test_no_private_spans_in_proposals_writer_verifier_or_next_turn(flowing, monkeypatch):
    r = flowing
    original = cloud._validate
    sent = []

    def observe(url, payload, kind):
        original(url, payload, kind)
        sent.append((kind, json.dumps(payload, ensure_ascii=False)))

    monkeypatch.setattr(cloud, "_validate", observe)
    private = "我的护照号码是SYNTHQ73，我的住处是虚构星甲小区，工作单位是合成星丙公司，孩子在合成星丁小学上学。"
    r.p.script.plan.update(lifestyle="在家办公", sessionUpdate="life")
    for text in (private + "在家办公，杭州找房，预算3500。", "这批还有别的选择吗？"):
        sent.clear()
        reply = completed(send(r.p, r.turn(text)))
        assert reply["responseMode"] == "model"
        assert {kind for kind, _ in sent} == {
            "platform_chat",
            "platform_response",
            "platform_verify",
        }
        assert "在家办公" in str(sent)
        for private_field in ("SYNTHQ73", "虚构星甲", "合成星丙", "合成星丁"):
            assert all(private_field not in projection for _, projection in sent)
        r.p.script.set(search=("next_batch", {}))
