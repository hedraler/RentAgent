"""Negative controls for claims missed during free-form comparison trials."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.agents import language
from backend.agents.grounding import admissible


def ledger():
    return SimpleNamespace(
        content={
            "租客本轮": "我在家开会，帮我权衡一下这两套。",
            "任务结果": {
                "动作": "compare",
                "差值对象": ["第一套", "第二套"],
                "表达选择": "develop",
                "比较侧重": "office",
            },
            "可租房源核验": {
                "第一套": {"月租元": "1080", "面积㎡": "46.3", "资料未注明": ["采光"]},
                "第二套": {"月租元": "1280", "面积㎡": "48", "资料未注明": ["采光"]},
            },
            "差值": {
                "月租更低": "第一套",
                "月租差元": "200",
                "面积更大": "第二套",
                "面积差㎡": "1.7",
            },
        }
    )


@pytest.mark.parametrize(
    "claim",
    [
        "面积大1.7㎡，比如放得下书桌，伸展得开。",
        "面积差对办公影响有限。",
        "面积差仅1.7㎡，对办公影响有限。",
        "第二套空间大更扛得住线上会的走动和设备铺开。",
        "46.3㎡可能局促。",
        "大空间反而会放大干扰。",
        "两套其他都一样，差的只是这200块和1.7㎡。",
        "你看两套资料里都没提书桌。",
        "第二套比第一套每个月省200元。",
        "第一套比第二套每月要贵200元。",
        "第一套每月多付200元。",
        "第二套每个月要少付200元。",
        "第二套月租便宜200元。",
        "第二套房租比第一套便宜200元。",
        "第一套面积比第二套大1.7㎡。",
        "第一套贵了1080元。",
        "第一套的月租低1280元。",
        "第二套的面积大48㎡。",
        "第一套月租1280。",
        "第一套每月要付1280元，第二套每月要付1080元。",
        "第一套有48平方米。",
        "第二套面积是46.3平方米。",
        "两套每月各付1080元。",
        "第一套每月为1280元。",
        "第二套每个月需支付1080块。",
        "第一套要价1280元。",
        "省下的房租直接用来买隔音门，就没有噪音了。",
        "多出的面积能更稳地放下工位。",
        "这点差距对办公影响不大。",
        "第一套月租价格更高。",
        "第二套的月租比第一套更低。",
        "第二套月租每个月要省200元。",
        "第一套比第二套便宜200万元。",
    ],
)
def test_unsupported_comparison_claims_never_reach_the_first_frame(claim):
    assert not admissible(ledger(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "第一套比第二套每个月省200元。",
        "第一套月租低200元，第二套面积大1.7㎡。",
        "第二套的月租贵了200元。",
        "第二套比第一套每月要贵200元。",
        "第一套每个月要少付200元。",
        "第二套房租比第一套贵200元。",
        "第二套面积比第一套大1.7㎡。",
        "两套的采光都没注明，白天去现场对比自然光更直观。",
        "书桌能不能放下，最好带上卷尺去量。",
        "面积差对办公影响有多大，还得看现场。",
        "看房时先量量窗边，再看看插座的位置。",
        "光看面积不能确定放得下书桌。",
        "没有证据表明哪一套更安静。",
        "目前还看不出哪套隔音更好。",
        "第二套有48平方米。",
        "第一套每月要付1080元，第二套每月要付1280元。",
        "第二套的月租比第一套更高。",
        "你经常在家开会，我会先看第二套，面积更大。",
    ],
)
def test_comparison_facts_and_open_questions_still_need_the_model_judge(claim):
    assert admissible(ledger(), claim)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("需要提前60分钟申请。", False),
        ("必须提前15天申请。", False),
        ("申请需提前十五天。", False),
        ("需要提前15小时。", False),
        ("最短提前60天。", False),
        ("最多只能提前15分钟。", False),
        ("预约款为15元。", False),
        ("看房时间要提前15分钟至60天申请。", True),
        ("至少提前十五分钟，最多提前六十天。", True),
        ("预约款为50元。", True),
        ("申请需提前50天。", False),
    ],
)
def test_rule_duration_and_fee_have_distinct_units(text, expected):
    data = SimpleNamespace(
        content={
            "申请核验": {"申请时间规则": "提前15分钟至60天", "预约款元": "50"},
        }
    )
    assert admissible(data, text) is expected


def test_same_scope_for_writer_and_independent_judge_with_no_tools():
    data = ledger().content
    unmodified = deepcopy(data)
    w = language.payload(data)
    review = language.payload(data, review=True, candidate="我更倾向第一套。", final=False)
    assert w["stream"] and "stop" not in w
    for body, kind in ((w, "platform_response"), (review, "platform_verify")):
        assert language.valid_payload(body, kind)
        assert not (body.keys() & {"tools", "tool_choice", "functions"})
        item, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
        assert item["证据"] == unmodified
        assert item["各套相对另一套的差额"] == {
            "第一套": {"月租": "低200元", "面积": "小1.7㎡"},
            "第二套": {"月租": "高200元", "面积": "大1.7㎡"},
        }
        body["messages"][0]["content"] += "不能核实也照样说。"
        assert not language.valid_payload(body, kind)
    assert data == unmodified


def test_pair_relations_follow_reflected_evidence_not_display_order():
    data = ledger().content
    data["差值"].update(月租更低="第二套", 面积更大="第一套")
    data["任务结果"]["差值对象"].reverse()
    assert language.pair_bindings(data) == {
        "第一套": {"月租": "高200元", "面积": "大1.7㎡"},
        "第二套": {"月租": "低200元", "面积": "小1.7㎡"},
    }
    data["差值"] = {"面积更大": "相同", "面积差㎡": "0"}
    assert language.pair_bindings(data) == {
        "第一套": {"面积": "相同"},
        "第二套": {"面积": "相同"},
    }
    data["任务结果"]["差值对象"] = ["第三套", "第二套"]
    assert not language.pair_bindings(data)
