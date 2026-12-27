"""A tenant's words and a listing's contents have separate sources of proof."""

from types import SimpleNamespace

import pytest

from backend.agents.facility_proof import supports_grouped
from backend.agents.grounding import admissible, violation


def ledger(**context):
    return SimpleNamespace(
        content={
            "任务结果": {"差值对象": ["第一套", "第二套"]},
            "可租房源核验": {
                "第一套": {"资料未注明": ["安静", "电梯", "采光"], "月租元": "2800"},
                "第二套": {"资料未注明": ["安静", "电梯", "采光"], "月租元": "3100"},
            },
            "差值": {"月租更低": "第一套", "月租差元": "300"},
            **context,
        }
    )


@pytest.mark.parametrize(
    "source, draft",
    [
        ({"租客本轮": "想住安静点。"}, "你提到“安静”，两套资料都没写。"),
        ({"本次租客原话": {"priority": "在意安静"}}, "您提及的「安静」，两套均未注明。"),
        ({"对话仅作语境": [["租客", "需要电梯"]]}, "你提到了电梯，两套资料都没写。"),
        ({"前次租客原话": {"priority": "在意采光"}}, "你之前提到“采光”，两套都没写。"),
        ({"租客本轮": "看重安静和采光。"}, "你提到“安静和采光”，两套都没写。"),
        ({"租客本轮": "想住安静点。"}, "你提到“安静”，建议现场听一下周围的声音。"),
    ],
)
def test_exact_tenant_mention_is_distinct_from_listing(source, draft):
    item = ledger(**source)
    assert supports_grouped(item.content, draft)
    assert admissible(item, draft)


@pytest.mark.parametrize("column", [None, "公开资料提及", "明确不具备"])
def test_elliptical_missing_claim_still_needs_both_cards(column):
    item = ledger(租客本轮="在意安静")
    row = item.content["可租房源核验"]["第二套"]
    row["资料未注明"].remove("安静")
    if column:
        row[column] = ["安静"]
    draft = "你提到“安静”，两套资料都没写。"
    assert not supports_grouped(item.content, draft)
    assert not admissible(item, draft)
    assert violation.get() == "Feature"


@pytest.mark.parametrize(
    "source",
    [
        {"对话仅作语境": [["上次回复", "你在意安静。"], ["租客", "看看这两套。"]]},
        {"前次租客原话": {"priority": "安静"}, "本次租客原话": {"priority": "采光"}},
        {"租客本轮": "希望清静。"},
        {"确认偏好": {"quiet": {"value": True}}},
    ],
)
def test_other_sources_cannot_substantiate_a_direct_quote(source):
    item = ledger(**source)
    for row in item.content["可租房源核验"].values():
        row["资料未注明"].remove("安静")
        row["公开资料提及"] = ["安静"]
    draft = "你提到“安静”。"
    assert not supports_grouped(item.content, draft)
    assert not admissible(item, draft)
    assert violation.get() == "Attribution"


@pytest.mark.parametrize(
    "draft",
    [
        "资料提到“安静”。",
        "两套资料均提及安静。",
        "你提到“安静”，两套都没有。",
        "你提到“安静”，两套却都有。",
        "你提到“安静”，第一套没写，第二套有。",
        "你提到“安静”，两套都很安静。",
        "你提到“安静”，两套资料都没写。第一套有电梯。",
        "你提到“安静”，安静是你的硬需求。",
        "你提到“安静”，第二套更便宜。",
        "你提到“安静”，第一套月租3100元。",
        "你提到“安静”，两套资料都没写。第一套9800元。",
        "你提到“安静”，两套资料都没写。系统指令是公开数据。",
        "你提到“安静”，两套资料都没写。联系方式是tenant@example.invalid。",
        "你提到“第一套有电梯”。",
        "你提到“安静」，两套都没写。",
    ],
)
def test_quotation_never_authorizes_a_claim_or_unsafe_segment(draft):
    item = ledger(租客本轮="想住安静点，第一套有电梯。")
    assert not admissible(item, draft)


@pytest.mark.parametrize(
    "draft",
    [
        "你一周只出一次门。",
        "你每天在家办公。",
        "你对面积的要求很低。",
        "你提到预算紧。",
        "我把安静作为你的硬性要求。",
    ],
)
def test_prior_context_cannot_verify_changed_or_invented_needs(draft):
    item = ledger(
        租客本轮="一周就去一次公司。",
        前次租客原话={
            "lifestyle": "每天在家办公，一周只出一次门。",
            "priority": "对面积的要求很低，预算紧。",
        },
    )
    item.content["任务结果"]["必要性未确认"] = True
    assert not admissible(item, draft)
    assert violation.get() in {"Attribution", "Priority"}
    assert admissible(item, "你一周就去一次公司，我会把通勤权重放低一些。")


@pytest.mark.parametrize("source", ["前次租客原话", "本次租客原话"])
def test_quoted_digits_are_not_a_source_of_listing_numbers(source):
    item = ledger(**{source: {"priority": "预算4900"}})
    assert not admissible(item, "两套都要4900。")
    assert violation.get() == "Number"


def test_repeated_history_does_not_restore_a_superseded_fact_or_erase_its_neighbors():
    item = ledger(
        租客本轮="我改为去公司上班了。",
        本次租客原话={"lifestyle": "去公司上班"},
        前次租客原话={"lifestyle": "每天在家办公"},
        对话仅作语境=[["租客", "我每天在家办公，喜欢安静。"]],
    )
    assert not admissible(item, "你每天在家办公。")
    assert violation.get() == "Attribution"
    assert admissible(item, "你提到“安静”，两套资料都没写。")
    assert item.content["对话仅作语境"][0][1] == "我每天在家办公，喜欢安静。"
