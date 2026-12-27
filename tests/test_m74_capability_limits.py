"""Bound the independent capability projection, time window and map comparison."""

import json
import unicodedata
from types import SimpleNamespace

import pytest

from backend.agents import language
from backend.agents.grounding import admissible
from backend.agents.navigation_evidence import check_navigation
from backend.agents.response_evidence import build, writer_projection


def help_info(utterance):
    state = {"inputs": {"text": utterance, "filters": {}, "displayed": []}, "session": {}}
    return build(state, {"action": "guidance", "purpose": "help"}).content


@pytest.mark.parametrize(
    "claim",
    [
        "实时筛选，不存记录也不代操作。",
        "不存数据。",
        "所有操作都不会留存任何记录。",
        "不会存下任何记录。",
        "还可以和你一起定看房时间。",
        "还能一起定看房时段。",
        "我能帮你敲定看房日期。",
        "可以替你约定看房时刻。",
        "我来确定看房时段。",
    ],
)
def test_unsupported_help_extensions(claim):
    assert not check_navigation(help_info("仅作功能介绍"), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我不能承诺不存记录。",
        "我们可以一起讨论想去看房的时间。",
        "我不能替你确定看房时段。",
        "我能查申请时允许填的意向看房时间。",
        "具体看房时间得等房东确认。",
        "你可以先定看房日期，再核对申请。",
        "我能按预算和租法帮你找房，也能对比两套的面积和月租。",
    ],
)
def test_real_capability_does_not_promise_actions(claim):
    assert check_navigation(help_info("任何一句话"), claim)


def test_help_writer_sees_the_capabilities_not_the_whole_account(monkeypatch):
    monkeypatch.delenv("RENT_LAB_BUILD", raising=False)
    for query in ("嗨，可以做什么呢？", "我上次怎么申请的？"):
        info = help_info(query)
        projection = writer_projection(info)
        projection["任务结果"]["表达选择"] = "message"
        body = language.payload(projection)
        assert "stop" not in body
        assert not language.valid_payload({**body, "stop": ["\n"]}, "platform_response")
        assert language.valid_payload(body, "platform_response")
        raw = body["messages"][1]["content"]
        data = json.JSONDecoder().raw_decode(raw)[0]
        assert data["证据"]["租客本轮"] == unicodedata.normalize("NFKC", query)
        assert "公开能力" in data and "长期偏好" not in raw and "保存到账号" not in raw
        assert "确认申请" not in raw and "代选卡片" not in raw
        assert "偏好入口" in info["任务结果"]
        assert language.valid_payload(
            language.payload(info, review=True, candidate="你好"), "platform_verify"
        )
        extra = body.copy()
        extra["messages"] = [
            body["messages"][0],
            dict(role="user", content=raw.replace("面积", "职业")),
        ]
        assert not language.valid_payload(extra, "platform_response")
    monkeypatch.setenv("RENT_LAB_BUILD", "isolated")
    lab = language.payload(writer_projection(help_info("能做什么？")))["messages"][1]["content"]
    assert "公开能力" not in lab and "实验页" in lab


@pytest.mark.parametrize(
    "claim",
    [
        "本次重算后，第一套仍比第二套快。",
        "第一套通勤依旧更短。",
        "第二套这次还是比第一套慢。",
        "第一套还是通勤更短。",
    ],
)
def test_map_recalculation_has_no_earlier_measurements_to_compare(claim):
    info = {
        "任务结果": {"动作": "compare", "差值对象": ["第一套", "第二套"]},
        "可租房源核验": {"第一套": {}, "第二套": {}},
        "通勤核验": {"比较中估时较短": "第一套"},
    }
    ledger = SimpleNamespace(content=info)
    assert admissible(ledger, "本次估算第一套通勤更短。")
    assert not admissible(ledger, claim)


@pytest.mark.parametrize(
    "claim",
    [
        "这次第二套仍在通勤时长上限内。",
        "第二套通勤估算依然没超时。",
        "第二套还是在上限内。",
        "本次仍然满足通勤限制。",
    ],
)
def test_a_transient_estimate_is_not_a_measured_baseline(claim):
    ledger = SimpleNamespace(
        content={
            "任务结果": {"动作": "directions"},
            "可租房源核验": {"第二套": {}},
            "通勤核验": {"状态": {"第二套": "本次估算在通勤时长上限内"}, "可核实换乘变化": False},
        }
    )
    assert not admissible(ledger, claim)
    assert admissible(ledger, "本次按少换乘策略查了第二套，估时在上限内。")
    assert admissible(ledger, "本次仍按少换乘策略查询。")
