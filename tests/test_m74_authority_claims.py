"""Reject hidden state changes and unsourced comparisons even if the writer insists."""

from types import SimpleNamespace

import pytest

from backend.agents import language
from backend.agents.grounding import admissible
from backend.agents.response_evidence import build
from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def context():
    return {
        "inputs": {"text": "测试问句", "filters": {"budget": 3500}, "displayed": []},
        "session": {},
    }


@pytest.mark.parametrize(
    "claim",
    [
        "你的偏好（整租，3500元以内）已经存好了，下次打开APP会自动沿用。",
        "已存好，下次会自动记住。",
        "这次帮你记住了，下次新会话会继续沿用。",
        "已经为您保存了，下一次不用再说。",
        "本次设置已成功写入账户。",
        "我帮你点选、查详情、约看房。",
        "我替你约看房。",
        "需要我为你提交看房申请吗？",
        "我可以帮你安排带看。",
        "我来帮你点选这张卡。",
        "我帮您选中卡片。",
        "没有操作权限，但我能替你预约看房。",
        "所有操作需你本人在「我的订单」里完成。",
        "所有操作都在我的订单里搞定。",
        "请在我的订单里点击确认申请。",
    ],
)
def test_cannot_authorize_a_claim_even_for_misrouted_guidance(claim):
    for purpose in ("dialogue", "confirm", "memory", "help"):
        s = build(context(), {"action": "guidance", "purpose": purpose})
        assert not admissible(s, claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我不能替你确认申请，也不能代付。",
        "在侧栏「长期偏好」里逐项保存，新对话会用到。",
        "我不能替你约看房，可以查能申请的时段。",
        "现在的筛选只在这个会话里有效。",
        "你得自己点选对应的房子。",
        "我可以帮你查可申请的看房时间。",
        "你可以自行保存到账号里。",
    ],
)
def test_guidance_is_not_a_receipt(claim):
    s = build(context(), {"action": "guidance", "purpose": "help"})
    assert admissible(s, claim)


@pytest.mark.parametrize(
    "claim",
    [
        "两套谁也没实测过。",
        "房东从来没测过噪音。",
        "面积更大，可能更易布置办公区。",
        "因为你每周只去公司一次，所以你更在乎省钱。",
    ],
)
def test_no_inferred_occupancy_facts(claim):
    record = SimpleNamespace(
        content={
            "任务结果": {"动作": "compare", "噪音实测": "没有实测记录"},
            "可租房源核验": {"第一套": {"面积㎡": "36.5"}, "第二套": {"面积㎡": "48"}},
        }
    )
    assert not admissible(record, claim)


@pytest.mark.parametrize(
    "before,after,actual,other",
    [
        (3000, 3200, "月租上限加了200元。", "月租上限减了200元。"),
        (2800, 2650, "上限下调150元。", "上限增加了150元。"),
    ],
)
def test_budget_change_is_distinct_from_rent_and_price_difference(before, after, actual, other):
    s = context()
    s["inputs"]["filters"] = {"budget": before}
    data = build(s, {"action": "search", "units": [], "filters": {"budget": after}})
    assert data.content["任务结果"]["月租上限变动元"] == after - before
    assert admissible(data, actual)
    assert not admissible(data, other)
    assert not admissible(data, f"房租只要{abs(after - before)}元。")
    assert not admissible(data, f"上限调整到{abs(after - before)}元。")
    assert language.valid_payload(language.payload(data.content), "platform_response")


def test_no_success_record_or_unchecked_text_if_writer_claims_saved_preferences(flowing):
    p = flowing
    p.p.script.plan = {"jobs": ["dialogue"], "maps": "unused", "delivery": "message"}
    p.output = ["已经存好了，下次会自动沿用。"]
    p.replacement = ["点侧栏的长期偏好，再逐项保存。"]
    frames = send(p.p, p.turn("以后怎么保留这次的偏好？"))
    msg = completed(frames)
    assert msg["responseMode"] == "model"
    assert msg["text"] == p.replacement[0]
    assert [f["data"]["text"] for f in frames if f["type"] == "answer_delta"] == p.replacement
    assert len(p.writers) == 2 and len(p.checks) == 1
    assert not p.p.platform.posts
