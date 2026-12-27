"""Signed measurements must belong to the card supported by this comparison."""

from types import SimpleNamespace

import pytest

from backend.agents.grounding import admissible


def pair():
    return SimpleNamespace(
        content={
            "租客本轮": "书桌优先，请把两套对照一下。",
            "任务结果": {"动作": "compare", "差值对象": ["第一套", "第二套"]},
            "可租房源核验": {
                "第一套": {"月租元": "3020", "面积㎡": "36.5", "资料未注明": ["书桌"]},
                "第二套": {"月租元": "3240", "面积㎡": "48", "公开资料提及": ["书桌"]},
            },
            "差值": {
                "月租更低": "第一套",
                "面积更大": "第二套",
                "月租差元": "220",
                "面积差㎡": "11.5",
            },
        }
    )


@pytest.mark.parametrize(
    "claim",
    [
        "你明确书桌优先，第二套公开资料提到了书桌，第一套没注明，所以我会先带你去看第二套；其他差异比如月租低220元、面积小11.5㎡，等现场确认书桌情况后再聊取舍。",
        "月租低220元、面积小11.5㎡。",
        "两套相比，面积大11.5㎡。",
        "第一套和第二套相比，月租高220元。",
        "我会先看第二套，因为月租低220元。",
        "我会先看第一套，面积大11.5㎡。",
        "第二套有书桌，月租却便宜220元。",
        "第一套月租低220元，面积也大11.5㎡。",
        "第二套面积大11.5㎡、每月还省220元。",
        "第二套比第一套贵220元，面积反而小11.5㎡。",
        "第一套面积36.5㎡，比第二套48㎡大11.5㎡。",
        "第一套比第二套月租低220元，但面积大11.5㎡。",
        "第二套：月租低二百二十元，面积小十一点五平方米。",
        "第二套的资料提到了书桌。月租低220元。",
        "第一套比第二套低3020元。",
        "第二套，月租也高3240元。",
        "第一套便宜220元，但面积更大。",
        "我会先看第二套，月租更低。",
        "我会先看第二套，因为租金更低。",
        "第二套和第一套，月租低220元。",
        "第一套比第一套低220元。",
        "面积大11.5㎡的是第一套。",
        "第二套和第一套，前者月租低220元。",
    ],
)
def test_unowned_and_reversed_differences_are_not_publishable(claim):
    assert not admissible(pair(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "你明确书桌优先，第二套公开资料提到了书桌，第一套没注明，所以我会先看第二套；第一套月租低220元、面积小11.5㎡。",
        "我倾向先看第一套，因月租低220元。",
        "我会先看第二套，面积大11.5㎡。",
        "第一套比第二套便宜220元，面积小11.5㎡。",
        "第二套比第一套贵220元，但面积大11.5㎡。",
        "第二套面积48㎡，比第一套36.5㎡大11.5㎡。",
        "第一套月租3020元，比第二套便宜220元。",
        "第一套比第二套月租低220元，但第二套面积大11.5㎡。",
        "第二套的面积比第一套大11.5㎡，每月也要多付220元。",
        "相比第二套，第一套每个月要少付220元。",
        "第一套面积小11.5㎡；第二套的月租高220元。",
        "月租相差220元，面积相差11.5㎡。",
        "两套月租差220元，面积差11.5㎡。",
        "第一套月租低二百二十元，第二套面积大十一点五平方米。",
        "第一套有36.5平方米，第二套有48平方米。",
        "如果更看重面积，你可以先看第二套。",
        "我会先看第二套，面积更大。",
        "我会先看第一套，月租更低。",
        "第一套月租低220.00元，但面积更小。",
        "第一套和第二套相比，月租低220元。",
        "面积大11.5㎡的是第二套，月租低220元的是第一套。",
        "第一套月租低220元，另一套面积大11.5㎡。",
        "第二套和第一套，前者月租高220元，后者面积小11.5㎡。",
        "现在无法确认网速，面积更大的那套可以先去看看。",
        "如果预算更重要，可以选月租更低的一套。",
        "第一套月租低220元，我更倾向面积更大的第二套。",
    ],
)
def test_signed_and_unsigned_measurements_remain_distinct(claim):
    assert admissible(pair(), claim)


def test_swapping_the_checked_measurements_reverses_only_the_housing_facts():
    ledger = pair()
    homes = ledger.content["可租房源核验"]
    claim = "我会先看第二套，月租低220元、面积小11.5㎡。"
    assert not admissible(ledger, claim)
    homes["第一套"], homes["第二套"] = homes["第二套"], homes["第一套"]
    ledger.content["差值"].update(月租更低="第二套", 面积更大="第一套")
    assert admissible(ledger, claim)
    assert not admissible(ledger, "我会先看第一套，月租低220元。")


def test_selected_pair_order_can_differ_from_the_display_order():
    ledger = pair()
    homes = ledger.content["可租房源核验"]
    homes["第三套"] = homes.pop("第一套")
    ledger.content["差值"].update(月租更低="第三套")
    ledger.content["任务结果"]["差值对象"] = ["第三套", "第二套"]
    assert admissible(ledger, "前者每月省220元，后者面积大11.5㎡。")
    assert not admissible(ledger, "后者每月省220元，前者面积大11.5㎡。")
    assert admissible(ledger, "第二套比第三套大11.5㎡，每月多付220元。")
    assert not admissible(ledger, "第二套比第三套大11.5㎡，每月少付220元。")


def test_no_signed_difference_is_provable_in_a_tie():
    data = pair()
    data.content["可租房源核验"]["第二套"].update({"月租元": "3020", "面积㎡": "36.5"})
    data.content["差值"].update(
        {"月租更低": "相同", "面积更大": "相同", "月租差元": "0", "面积差㎡": "0"}
    )
    assert admissible(data, "两套月租和面积相同。")
    assert not admissible(data, "我会先看第一套，月租更低。")
    assert not admissible(data, "选第二套，面积大0㎡。")
