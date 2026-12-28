"""HK reference protocol, including the actual SSE handler and specialist graphs."""

import copy
import json

import pytest

from backend import cloud
from backend.agents import language, response
from backend.agents import reference_frames as rf
from backend.proof_mode import references_active
from tests.model_fixtures import send, tenant  # noqa: F401
from tests.test_m74_response import completed, flowing, natural  # noqa: F401

INFO = {
    "租客本轮": "想听听你的看法。",
    "任务结果": {"动作": "search", "本批展示": 1, "当前列表套数": 1, "部分成功": False},
    "可租房源核验": {"第一套": {"月租元": "3080", "面积㎡": "39", "租法": "整租"}},
}


def frame(parts, sources=("cards",)):
    return json.dumps(dict(parts=parts, sources=sources), ensure_ascii=False)


def test_current_typed_values_only():
    raw = frame([1, "每月租金为", 11, "，面积是", 21, "。"])
    claim = rf.parse(raw, INFO, INFO)
    assert claim.text == "第一套每月租金为3080元，面积是39㎡。"
    assert claim.used == (1, 11, 21)
    after = copy.deepcopy(INFO)
    after["可租房源核验"]["第一套"]["月租元"] = "3190"
    with pytest.raises(rf.InvalidFrame):
        rf.parse(raw, INFO, after)
    assert "3190元" in rf.parse(raw, after, after).text
    projected = {k: v for k, v in INFO.items() if k != "可租房源核验"}
    with pytest.raises(rf.InvalidFrame):
        rf.parse(raw, projected, INFO)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "plain text",
        '{"parts":[1],"parts":[11],"sources":["cards"]}',
        "[]",
        frame([], ["cards"]),
        frame([1], ["route"]),
        frame([1], ["task"]),
        frame([True]),
        frame([11.0]),
        frame([12]),
        frame([0]),
        frame([-1]),
        frame([{"source": 1}]),
        frame(["\u0000"]),
        frame(["<script>"]),
        frame(["\u202e"]),
        frame(["3200元"]),
        frame(["２０元"]),
        frame(["t@example.org"]),
        frame(["【1】"]),
        frame([1], []),
        frame([1], ["cards", "cards"]),
        frame([1], ["cards", "other"]),
        frame(["yes"], ["booking"]),
        frame(["x" * 501]),
        frame(["ok"] * 49),
        frame([1]) + "\n" + frame([11]),
        frame(["x"]) + " trailing",
    ],
)
def test_bad_frames_are_not_partial_answers(raw):
    with pytest.raises(rf.InvalidFrame):
        rf.parse(raw, INFO, INFO)


def test_full_reconstruction_blocks_tool_injection_and_channel_confusion(monkeypatch):
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("MS_NACOS_ADDRESS", "127.0.0.1:8848")
    monkeypatch.setenv("RENT_AGENT_FLOW", "supervised")
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")
    assert references_active()
    seg = rf.parse(frame([1, "月租", 11, "。"]), INFO, INFO)
    for req, kind in [
        (rf.payload(INFO), "platform_response"),
        (rf.payload(INFO, segment=seg), "platform_verify"),
    ]:
        cloud._validate(cloud.CHAT, req, kind)
        for key, bad in [("temperature", False), ("max_tokens", 5000), ("tools", [])]:
            assert not rf.valid_payload(dict(req, **{key: bad}), kind)
        mutated = copy.deepcopy(req)
        mutated["messages"][0]["content"] += " "
        assert not rf.valid_payload(mutated, kind)
        for info in (dict(INFO, address="extra"), dict(INFO, 租客本轮="sk-privatecredential")):
            assert not rf.valid_payload(rf.payload(info), kind)
    with pytest.raises(cloud.CloudError):
        cloud._validate(cloud.CHAT, language.payload(INFO), "platform_response")


@pytest.fixture
def registered(flowing, monkeypatch):  # noqa: F811
    monkeypatch.setenv("RENT_EVIDENCE_PROTOCOL", "references-v1")

    def legacy(*a, **kw):
        raise AssertionError("Legacy language matching cannot run on registered application")

    for module, name in (
        (response, "admissible"),
        (response, "exact_value"),
        (language, "bind_values"),
        (language, "value_refs"),
    ):
        monkeypatch.setattr(module, name, legacy)
    return flowing


def test_structured_sse_with_split_object_and_replay(registered):
    r = registered
    head = frame(["这批核验到", 51, "。"], ["task"])
    tail = frame([1, "月租", 11, "。"])
    r.output = [head[:3], head[3:] + "\n" + tail[:7], tail[7:]]
    params = r.turn("换个说法，按你理解给些合适的选择")
    rows = send(r.p, params)
    msg = completed(rows)
    assert msg["responseMode"] == "model" and len(r.writers) == 1
    assert r.checks == ["这批核验到3套。", "第一套月租3080元。"]
    assert [row["data"]["text"] for row in rows if row["type"] == "answer_delta"] == [
        r.checks[0],
        "\n" + r.checks[1],
    ]
    assert msg["text"] == "\n".join(r.checks)
    assert r.p.get()["messages"][-1] == msg
    assert len(send(r.p, params)) == 1 and len(r.writers) == 1


def test_invalid_binding_repairs_without_leaking_the_bad_head(registered):
    r = registered
    r.output = [frame(["错误内容", 99])]
    r.replacement = [frame([1, "月租", 11, "。"])]
    events = send(r.p, r.turn())
    assert "错误内容" not in str(events)
    assert completed(events)["text"] == "第一套月租3080元。"
    assert len(r.writers) == 2 and len(r.checks) == 1


def test_reviewer_always_required_and_can_deny_plausible_prose(registered):
    r = registered
    r.output = [frame(["不存在的承诺。"])]
    r.votes = ["A", "A"]
    events = send(r.p, r.turn())
    msg = completed(events)
    assert msg["responseMode"] == "degraded" and events[-1]["data"]["status"] == "partial"
    assert len(r.checks) == len(r.writers) == 2 and r.checks[0] not in str(events)
    # The deployed web client requires exactly one atomic, marked degraded receipt.
    # It cannot carry writer text or count as first trusted prose.
    deltas = [x for x in events if x["type"] == "answer_delta"]
    assert len(deltas) == 1 and deltas[0]["data"]["degraded"] is True
    assert deltas[0]["data"]["text"] == msg["text"] == r.p.get()["messages"][-1]["text"]
    assert events.index(deltas[0]) > next(
        i for i, e in enumerate(events) if e["type"] == "candidates"
    )
    timings = events[-1]["data"]["timings"]
    assert (
        timings["trustedSegments"] == 0
        and "textSentMs" not in timings
        and "trustedMs" not in timings
    )


def test_no_commit_after_verified_prefix_and_broken_continuation(registered):
    r = registered
    r.output = [frame(["已核实本批房源。"], ["task"]) + "\n", frame([65_535])]
    r.votes = ["Y"]
    r.replacement = ["invalid"]
    old = r.p.get()
    events = send(r.p, r.turn())
    assert [x["data"]["text"] for x in events if x["type"] == "answer_delta"] == [
        "已核实本批房源。"
    ]
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 503
    assert not any(x["type"] == "completed" for x in events)
    assert r.p.get() == old and not r.p.platform.posts


def test_signed_comparison_route_and_booking_boundaries():
    info = copy.deepcopy(INFO)
    info["任务结果"]["月租上限变动元"] = -150
    info["差值"] = {"月租差元": "0.01", "面积差㎡": "2.5"}
    info["通勤核验"] = {"租客要求的分钟上限": 30, "核验套数": 1, "有估算套数": 0}
    info["筛选现值"] = {"rooms": 2, "halls": 0, "minArea": 16}
    info["申请核验"] = {
        "可选看房开始时间下界": "2027-01-01 18:00",
        "可选看房开始时间上界": "2027-01-06 18:00",
        "指定日期": "2027-01-03",
    }
    refs = rf.catalog(info)
    assert [refs[i].display for i in (41, 42, 53, 62, 63, 64, 71, 72, 73, 81, 82, 83)] == [
        "0.01元",
        "2.5㎡",
        "-150元",
        "2室",
        "0厅",
        "16㎡",
        "1套",
        "0套",
        "30分钟",
        "2027-01-01 18:00",
        "2027-01-06 18:00",
        "2027-01-03",
    ]
    info["申请核验"]["指定日期"] = "2027-02-30"
    with pytest.raises(rf.InvalidFrame):
        rf.catalog(info)


@pytest.mark.parametrize(
    "amount", ["1.2e3", "NaN", "0.00001", "-2", "inf", True, "002", "1 2", "3元", "5e9999999"]
)
def test_untyped_prices_rejected(amount):
    info = copy.deepcopy(INFO)
    info["可租房源核验"]["第一套"]["月租元"] = amount
    with pytest.raises(rf.InvalidFrame):
        rf.catalog(info)
