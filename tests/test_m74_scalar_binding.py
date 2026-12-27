"""Each public scalar owns its unit. Do not infer how a tenant uses it."""

import json

import pytest

from backend.agents import language
from backend.agents.grounding import admissible
from backend.agents.navigation_evidence import check_navigation
from tests.test_m74_communication import comparison


def test_choosing_a_place_does_not_guarantee_comparison():
    info = {
        "任务结果": {"动作": "guidance", "待澄清": "核对公共目的地"},
        "通勤核验": {"待确认": "公共地点同名，请从界面选择"},
    }
    assert not check_navigation(info, "你从列表里选一个完整名称，我马上给你比前两套。")
    assert check_navigation(info, "请先在同名地点里选出你要去的那个。")


def pair():
    ledger = comparison(租客本轮="我每周只去公司一天，其他工作日都在家办公。请再权衡一下。")
    ledger.content["任务结果"].update(比较目标="reconsider", 有新自述=True)
    return ledger


@pytest.mark.parametrize(
    "draft,normalized",
    [
        ("第二套面积大[[A]]㎡。", "第二套面积大49.2㎡。"),
        ("第二套面积大[[A]] 平方米。", "第二套面积大49.2㎡。"),
        ("第一套月租低[[R]]元。", "第一套月租低730元。"),
        ("第一套月租低[[R]] 元。", "第一套月租低730元。"),
        ("第一套月租低[[R]]。", "第一套月租低730元。"),
        ("第一套月租低[[R]]，第二套面积大[[A]]。", "第一套月租低730元，第二套面积大49.2㎡。"),
    ],
)
def test_single_unit_per_reference(draft, normalized):
    ledger = pair()
    value = language.bind_values(draft, language.value_refs(ledger.content))
    assert value == normalized
    assert admissible(ledger, value)


@pytest.mark.parametrize(
    "draft",
    [
        "第二套面积大[[A]]元。",
        "第一套月租低[[R]]㎡。",
        "第一套月租低730元元。",
        "第一套月租低730元 元。",
        "第一套月租低[[R]]元元。",
        "第二套面积大49.2㎡㎡。",
        "第二套面积大49.2平方米㎡。",
        "第二套面积大49.2㎡平方米。",
        "第二套面积大49.2㎡元。",
        "第二套面积大[[A]]\n元。",
        "第二套面积大[[A]]㎡㎡。",
        "第一套面积大[[A]]㎡。",
        "第二套月租低[[R]]元。",
    ],
)
def test_unknown_repeated_mixed_or_wrongly_attributed_units_rejected(draft):
    ledger = pair()
    value = language.bind_values(draft, language.value_refs(ledger.content))
    assert not admissible(ledger, value)


@pytest.mark.parametrize(
    "draft",
    [
        "第二套大49.2㎡，直接关系到图纸铺开的余地。",
        "面积直接关系到你摆放设备的余量。",
        "总面积决定了你能用来画图的空间。",
        "第二套面积更大，图纸更容易铺开。",
        "现在办公时间占比更高。",
        "你在家办公的时间比以前更多。",
        "你实际用空间的频次更集中了。",
        "两套目前没测过能实际铺图的位置和尺寸。",
    ],
)
def test_a_proposed_use_and_an_actual_change_need_their_own_evidence(draft):
    assert not admissible(pair(), draft)


def test_legacy_binding_is_not_an_extra_set_of_quantities_in_the_writer():
    info = pair().content
    refs = language.value_refs(info)
    assert refs == {"[[A]]": "49.2㎡", "[[R]]": "730元"}
    body = language.payload(info)
    assert language.valid_payload(body, "platform_response")
    data = json.JSONDecoder().raw_decode(body["messages"][1]["content"])[0]
    assert "可引用的原值" not in data
    assert data["各套相对另一套的差额"]["第二套"]["面积"] == "大49.2㎡"
    for text in (
        "你在家办公，我会优先去第二套量可用位置。",
        "我会先看第二套，面积大49.2㎡，但得实地确认能不能铺开图纸。",
        "总面积不能证明哪套更适合画图。",
    ):
        assert admissible(pair(), text)
