"""Validate only the proposed draft, using synthetic per-card evidence."""

import pytest

from backend.agents.facility_proof import supports_grouped


@pytest.mark.parametrize("group", ["第一、二套", "第一、第二套", "第1和2套", "第1、第二间"])
def test_compact_ordinals_only_bind_the_explicit_subset(group):
    from types import SimpleNamespace

    from backend.agents.grounding import admissible

    info = {
        "任务结果": {"动作": "search", "本批展示": 3},
        "可租房源核验": {
            "第一套": {"公开资料提及": ["采光较好"]},
            "第二套": {"公开资料提及": ["采光较好"]},
            "第三套": {"资料未注明": ["采光"]},
        },
    }
    claim = group + "资料明确写了“采光好”，第三套没提采光。"
    assert supports_grouped(info, claim)
    assert admissible(SimpleNamespace(content=info), claim)
    assert not supports_grouped(info, "第一、三套资料都明确标注了采光好。")
    info["可租房源核验"]["第一套"] = {"资料未注明": ["采光"]}
    assert not supports_grouped(info, claim)


def comparison():
    return {
        "任务结果": {"当前列表套数": 2, "差值对象": ["第一套", "第二套"]},
        "可租房源核验": {
            "第一套": {
                "公开资料提及": ["阳台", "书桌"],
                "明确不具备": ["独卫", "养猫"],
                "资料未注明": ["采光", "电梯", "客厅", "安静"],
            },
            "第二套": {
                "公开资料提及": ["阳台", "书桌"],
                "明确不具备": ["养猫"],
                "资料未注明": ["采光", "电梯", "客厅", "安静", "独卫"],
            },
        },
    }


@pytest.mark.parametrize(
    "text",
    [
        "其他如采光、电梯、安静、独卫等均未注明，两套都一样。",
        "其余如采光、电梯、客厅、安静、独卫，两套资料均未注明。",
        "两套资料均未注明采光、电梯、安静、独卫。",
        "两套均未明确提及是否有电梯、独卫和客厅。",
        "两套均未说明电梯及独立卫生间。",
        "两套资料也没有写明电梯、安静、独卫。",
        "两套没有电梯、独卫信息。",
        "独卫、电梯、安静和采光，两套都没写。",
        "两套的采光、独卫和电梯都未标明。",
        "两套公开资料都有书桌、阳台和独卫。",
        "两套资料都提到了阳台、书桌、客厅。",
        "两套的书桌、阳台、客厅均明确标注。",
        "第1套和第2套都有书桌、独卫和阳台。",
        "第一、第二套均有独卫及书桌。",
        "第一套没有书桌和独卫，第二套有书桌和阳台。",
        "第一套的独卫和电梯均未说明，第二套有阳台和书桌。",
        "书桌和阳台，第二套明确没有。",
        "采光和电梯，第一套都没有。",
        "两套没有独卫和书桌。",
        "两套都没有独卫。",
        "两套都未注明独卫。",
        "第一套有独卫，但第二套未说明独卫。",
        "前者未标注独卫，后者没有独卫。",
        "两套资料都没列出书桌、阳台。",
        "未标注书桌、阳台和采光，两套都是。",
        "采光、电梯和绿地，两套资料均未注明。",
        "第一套没有独卫，第二套资料未写书桌。",
        "第一套和第二套的资料都明确写有书桌以及电梯。",
        "第一套写明有书桌和阳台，第二套却没有书桌和电梯。",
        "第一套有房源资料，采光、书桌、独卫等其他项目，这两套房子都未注明。",
        "第一套无独卫，第二套也没有。",
        "第一套无独卫，第二套也无。",
        "独卫方面，第一套没有，第二套也没有。",
        "独卫、阳台和书桌，双方房源资料都未注明。",
        "书桌、安静和阳台两处都没写。",
        "电梯、独卫这两项，两套的公开资料都未注明。",
        "两套均未透露采光、电梯及独卫。",
        "两套房源均未说明是否带有电梯、独卫和书桌。",
        "两套里，书桌、阳台还有独卫都齐全。",
        "两套均有空调、书桌和独卫。",
        "两套都有阳台和空调。",
        "采光、电梯与独卫，均未在两套资料中提及。",
        "两套均缺少独卫和阳台信息。",
        "其他方面（比如采光、安静、电梯与独卫）均未注明。",
        "采光、电梯、独立卫生间等，前后两套都没提到。",
    ],
)
def test_every_column_on_every_referenced_card_is_required(text):
    assert not supports_grouped(comparison(), text)


@pytest.mark.parametrize(
    "text",
    [
        "两套资料均未注明采光、电梯、安静。",
        "其余如采光、电梯、客厅、安静，两套资料均未注明。",
        "采光、电梯以及客厅，两套都没有明确标注。",
        "两套的公开资料均提到了书桌、阳台。",
        "第一、第二套都有阳台和书桌。",
        "书桌及阳台，两套资料都明确写了。",
        "书桌、阳台两套都有，电梯和采光两套都没写。",
        "第一套的资料注明没有独卫，第二套的资料没提到独卫。",
        "第一套没有独卫，第二套独卫和电梯都未注明。",
        "第一套的独卫明确没有，第二套的独卫资料未注明。",
        "前者无独卫，后者没有独卫信息。",
        "第一套有书桌和阳台；第二套没有标注电梯和独卫。",
        "第１套没有独卫，第２套资料未标注独卫。",
        "第一套资料里没有明确提到安静。",
        "两套都没写有没有电梯。",
        "有无电梯和独卫，建议看房时分别核实。",
        "电梯和独卫的实际情况，还需现场确认。",
        "看房时确认是否有电梯和独卫。",
        "是否有书桌、阳台，最好现场确认。",
        "建议实地查看书桌、独卫以及阳台。",
        "不能确定是否有电梯和独卫。",
        "没标注不等于没有电梯和书桌。",
        "你需要有独卫和电梯吗？",
        "安静程度和隔音效果现在都无法判断。",
        "第一套有书桌，建议现场确认能否放下你的电脑。",
        "第二套没有电梯信息。",
        "书桌和电梯对你来说哪个更重要？",
        "第一套月租更低，第二套面积更大。",
        "没有证据表示两套都有电梯和独卫。",
        "你是想优先考虑有独卫和电梯的房源吗？",
        "如果你觉得没有电梯和独卫不方便，就先查看别的。",
        "能否接受没有独卫和电梯的房源？",
        "第一套不允许养猫，第二套也不允许养猫。",
        "独卫，第一套没有，第二套未注明。",
        "第一套有书桌和阳台，第二套也有。",
    ],
)
def test_supported_facts_and_open_questions(text):
    assert supports_grouped(comparison(), text)


@pytest.mark.parametrize(
    "column,verb", [("资料未注明", "未注明"), ("明确不具备", "没有"), ("公开资料提及", "有")]
)
def test_swapping_or_removing_any_single_ledger_cell_changes_the_verdict(column, verb):
    fields = ["电梯", "阳台", "客厅", "书桌", "独卫"]
    info = {"可租房源核验": {name: {column: fields.copy()} for name in ("第一套", "第二套")}}
    for text in (
        f"两套均{verb}电梯、阳台、客厅、书桌和独卫。",
        f"电梯、阳台、客厅、书桌和独卫，两套均{verb}。",
    ):
        assert supports_grouped(info, text)
        for card in info["可租房源核验"].values():
            for item in fields:
                card[column].remove(item)
                assert not supports_grouped(info, text)
                card[column].append(item)


def test_scope_uses_actual_pair_and_visible_order_not_dictionary_order():
    info = comparison()
    first, second = info["可租房源核验"].values()
    info["任务结果"] = {"本批展示": 3, "差值对象": ["第三套", "第一套"]}
    info["可租房源核验"] = {"第三套": second, "第二套": {}, "第一套": first}
    assert supports_grouped(info, "这两套都有阳台和书桌。")
    assert supports_grouped(info, "前者未注明独卫，后者无独卫。")
    assert supports_grouped(info, "第一套和第三套都有书桌和阳台。")
    for group in ("所有房源", "前两套", "后两套", "三套", "每套"):
        assert not supports_grouped(info, group + "都有书桌和阳台。")
    del info["可租房源核验"]["第二套"]
    assert supports_grouped(info, "这两套均有阳台、书桌。")
    assert not supports_grouped(info, "三套都有阳台、书桌。")
    assert not supports_grouped(info, "前两套都有阳台、书桌。")


def test_only_checked_missing_fields_count_as_unmentioned():
    info = {"可租房源核验": {"所选房源": {"资料未注明": ["电梯"]}}}
    text = "所选房源的电梯和独卫都没写。"
    assert not supports_grouped(info, text)
    row = info["可租房源核验"]["所选房源"]
    row["资料未注明"].append("独卫")
    assert supports_grouped(info, text)
    row["明确不具备"] = ["独卫"]
    assert not supports_grouped(info, text)


def test_no_evidence_table_and_no_draft_claim_do_not_change_other_conversations():
    assert supports_grouped({}, "如果没有独卫和电梯，你还考虑吗？")
    assert supports_grouped({"可租房源核验": {}}, "可以对照有书桌和阳台的房源。")
    info = comparison()
    info["租客本轮"] = "第一套有书桌和独卫。"
    assert supports_grouped(info, "建议实地确认。")
    assert not supports_grouped(info, "第一套有书桌和独卫。")
