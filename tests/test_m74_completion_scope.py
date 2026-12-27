"""Integrity checks over generated claims and signed business state only."""

from types import SimpleNamespace

import pytest

from backend.agents.grounding import admissible
from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_communication import comparison
from tests.test_m74_privacy_receipts import two_operations
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


@pytest.mark.parametrize("vote", ["S", "C"])
def test_rejected_tail_must_not_erase_an_independent_walkthrough(flowing, vote):
    r = flowing
    completed(send(r.p, r.turn()))
    r.writers.clear()
    r.checks.clear()
    before = r.p.get()
    r.p.script.set(
        advisor=("compare_homes", {"positions": [1, 2], "siteAdvice": True, "goal": "recommend"})
    )
    r.p.script.plan.update(delivery="develop")
    head, tail = "我倾向第一套。", "带上自己的桌子尺寸，到现场量量能用的宽度。"
    r.output = [head + "\n", "第一套月租9999元。"]
    r.replacement = [tail]
    r.votes = ["S", vote]
    events = send(r.p, r.turn("帮我权衡一下，还有到了现场怎么核对桌子摆不摆得下？"))
    assert "9999" not in str(events) + str(r.checks) + str(r.writers)
    assert r.writers[-1]["已核验首段"] == head
    assert r.checks == [head, tail]
    if vote == "S":
        assert completed(events)["text"] == head + "\n" + tail
        assert events[-1]["data"]["timings"]["supplementRepair"] == 1
    else:
        assert events[-1]["type"] == "failed"
        assert tail not in str(events)
        assert r.p.get() == before


def test_original_pending_operation_is_not_an_unsubmitted_draft(flowing):
    r = flowing
    _, draft = two_operations(r.p)
    r.p.platform.failure = "before"
    assert r.p.confirm(draft).status_code == 202
    r.p.platform.failure = ""
    posts = list(r.p.platform.posts)
    r.p.script.set(booking=("read_my_status", {}))
    r.output = ["原申请还在核对中，暂时不能确定结果。"]
    reply = completed(send(r.p, r.turn("前面的有结论了吗？")))
    assert reply["responseMode"] == "model"
    assert r.writers[-1]["申请核验"]["回执类型"] == "VERIFYING"
    for role in ("supervisor", "booking"):
        frame = next(item for agent, _, item in r.p.script.frames if agent == role)
        assert "原操作待核对" in str(frame)
        assert draft["requestId"] not in str(frame) and draft["confirmationToken"] not in str(frame)
    assert posts == r.p.platform.posts


@pytest.mark.parametrize("state", [None, "VERIFYING", "NO_RECORD", "UNCONFIRMED"])
@pytest.mark.parametrize(
    "claim",
    [
        "还没收到那边的确认消息，目前状态没更新。",
        "前面那单状态没有变化。",
        "房东还没有回复。",
        "还在等房东确认。",
    ],
)
def test_unresolved_lookup_is_not_a_current_landlord_update(state, claim):
    info = {"任务结果": {"动作": "status" if state else "dialogue"}}
    if state:
        info["申请核验"] = {"回执类型": state}
    assert not admissible(SimpleNamespace(content=info), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "第一套资料未注明是否允许养猫。",
        "第一套资料没有写是否可以养猫。",
        "第一套资料没说明能不能养猫。",
        "第一间房的“养猫”政策在资料中未注明。",
    ],
)
@pytest.mark.parametrize("column", ["资料未注明", "明确不具备", "公开资料提及", None])
def test_unknown_permission_must_match_the_referenced_card(claim, column):
    cards = {"第一套": {column: ["养猫"]} if column else {"面积㎡": "33"}}
    assert admissible(
        SimpleNamespace(content={"任务结果": {"动作": "explain"}, "可租房源核验": cards}), claim
    ) is (column == "资料未注明")


@pytest.mark.parametrize(
    "claim",
    ["第一套允许养猫。", "第一套不允许养猫。", "资料未注明是否允许养猫，但第一套允许养猫。"],
)
def test_missing_permission_is_neither_consent_nor_denial(claim):
    cards = {"第一套": {"资料未注明": ["养猫"]}}
    assert not admissible(
        SimpleNamespace(content={"任务结果": {"动作": "explain"}, "可租房源核验": cards}), claim
    )


def test_an_office_commute_is_not_evidence_of_a_schedule_change():
    assert not admissible(comparison(), "你在家办公的时间更集中。")
    assert admissible(
        comparison(租客本轮="最近我在家办公的时间更集中。"), "你在家办公的时间更集中。"
    )
