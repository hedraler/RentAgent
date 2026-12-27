"""A listing tag records its presence, never relative placement or measurement history."""

import json

import pytest

from backend.agents import language
from backend.agents.grounding import admissible
from tests.test_m74_communication import comparison


def shared():
    return comparison(
        租客本轮="一定要有相关说明。",
        任务结果={"动作": "search", "本批展示": 2, "表达选择": "overview"},
        可租房源核验={
            "第一套": {"公开资料提及": ["采光好", "电梯"]},
            "第二套": {"公开资料提及": ["采光好"]},
        },
        差值={},
    )


@pytest.mark.parametrize(
    "claim",
    [
        "优先看第一套（资料标注更靠前）。",
        "第二套的采光在介绍中排在更前面。",
        "第一套的标注比第二套靠前。",
        "两套都提到采光，第一套的资料更详细。",
        "第二套关于采光的描述排在首位。",
        "第二套的标注更完整。",
        "第一套的介绍写得更具体。",
        "第一套的采光描述更可信。",
    ],
)
def test_no_invented_relative_quality_or_location_in_original_document(claim):
    assert not admissible(shared(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "两套都写了采光好。",
        "我会把采光放在前面考虑。",
        "建议你白天看看实际的光线。",
        "房源介绍里写明的才算符合你的要求。",
        "第一套的资料提到了电梯。",
    ],
)
def test_document_limits_do_not_prevent_advice_or_facts(claim):
    assert admissible(shared(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "多出的面积是当前已核实的、能直接支持你在家办公画图的客观条件。",
        "面积足以支持你居家工作。",
        "第二套能满足你在家办公的需求。",
        "这个面积可以支持远程办公。",
    ],
)
def test_floor_area_does_not_establish_usability(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我会优先看面积更大的第二套，具体怎么用要看现场。",
        "能否支持你在家办公，得现场确认。",
        "面积大不代表能支持你居家办公。",
        "能支持居家办公吗？",
    ],
)
def test_open_questions_and_conditional_recommendations_are_still_allowed(claim):
    assert admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "本次确认：唯一在售房源为整租、朝南。",
        "这套房屋正在出售。",
        "房子已经售出。",
        "第一套可以购买。",
        "全市只有这一套可租房源。",
    ],
)
def test_rental_evidence_never_proves_sale_or_market_availability(claim):
    assert not admissible(shared(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "这批两套都是可租房源。",
        "我只能核实房源出租信息。",
        "第一套资料提到了电梯。",
    ],
)
def test_rental_scope_is_unchanged(claim):
    assert admissible(shared(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "两套的安静程度、网络和隔音都还没实测过。",
        "噪声都没有检测过。",
        "两套房的网速从来没测过。",
        "采光还没人实测过。",
    ],
)
def test_no_records_do_not_prove_that_a_measurement_never_took_place(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "目前没有噪声实测记录。",
        "两套的隔音情况现在都无法判断。",
        "网络有没有实测过，我不清楚。",
        "我建议到现场听听噪声，再试试网络。",
    ],
)
def test_missing_records_can_still_be_acknowledged(claim):
    assert admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "目前没测过两套里能实际铺图的位置和尺寸。",
        "因为没测过可用位置和布局。",
        "第二套实际能铺开图纸的位置，现在都还没现场量过。",
        "两套的可用空间都未测量。",
        "墙面的长度暂时还没有人量过。",
        "房间还没人实际测过。",
        "目前没做过现场实测。",
    ],
)
def test_unreported_room_measurements_have_unknown_history(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "不知道有没有人量过可用空间。",
        "我不知道现场是否测量过。",
        "没测过的话，可以现场量一下。",
        "目前没有量过的记录。",
        "现场测量过没有，我无法确认。",
        "如果还没现场量过，建议你带上卷尺。",
        "目前没有可用空间的测量数据。",
    ],
)
def test_open_measurement_history_is_not_a_false_assertion(claim):
    assert admissible(comparison(), claim)


def test_presence_can_be_proven_in_both_ledgers_without_extrapolation():
    info = shared().content
    for review in (False, True):
        body = language.payload(info, review=review, candidate="两套都提到采光。")
        assert language.valid_payload(body, "platform_verify" if review else "platform_response")
        report = json.JSONDecoder().raw_decode(body["messages"][1]["content"])[0]
        assert report["所有核验房源共同记载"] == ["采光好"]
    del info["可租房源核验"]["第一套"]["公开资料提及"]
    raw = language.payload(info)["messages"][1]["content"]
    assert "所有核验房源共同记载" not in raw


@pytest.mark.parametrize(
    "claim",
    [
        "其余设施与环境无资料记载，无法比较。",
        "其他设施都未标注。",
        "其余情况没有任何记录。",
        "剩余项目均没有写明。",
        "其他房屋条件一概无记载。",
        "两套房源的其他设施都没有资料。",
    ],
)
def test_a_subset_of_catalog_attributes_does_not_prove_a_global_omission(claim):
    assert not admissible(shared(), claim)
    assert admissible(shared(), "其他设施尚未核验。")
    assert admissible(shared(), "其他方面我现在无法比较。")
    assert admissible(shared(), "其余的项目要现场了解。")
