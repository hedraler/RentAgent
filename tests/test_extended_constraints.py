"""Independent paraphrases for compound requests and changes to existing filters."""

import pytest

from backend.parse import ClarificationRequired, Filters, local_changes, reconcile, redacted


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("面积下限调高五平上限降低三平", {"minArea": 45, "maxArea": 87}),
        ("面积上下限都涨七平米", {"minArea": 47, "maxArea": 97}),
        ("面积上下限取消", {"minArea": None, "maxArea": None}),
        ("去掉最小面积，房租上限减三百", {"minArea": None, "budget": 3500}),
        ("面积不设上限，下限再加八平", {"minArea": 48, "maxArea": None}),
        ("面积最少四十五平，至多九十六平", {"minArea": 45, "maxArea": 96}),
        ("面积六十至八十平都行", {"minArea": 60, "maxArea": 80}),
        ("房租至少2000面积不能低于三十平", {"minimum": 2000, "minArea": 30}),
        ("面积上限降八平，房租下限加三百", {"minimum": 2000, "maxArea": 82}),
        ("朝向和阳台都不要求，客厅换成两个", {"facing": None, "balcony": False, "halls": 2}),
        ("卧室、客厅都不限制，朝向换成正北", {"rooms": None, "halls": None, "facing": "北"}),
        ("四间卧室，客厅不要了", {"rooms": 4, "halls": None}),
        ("不看三居了，换成两室，没客厅", {"rooms": 2, "halls": 0}),
        ("房租不得低于1900，也别超过3600", {"minimum": 1900, "budget": 3600}),
        (
            "租金得高于1900但不能高于3600",
            {"minimum": 1900, "minimumExclusive": True, "budget": 3600},
        ),
        ("月租不要达到三千二", {"budget": 3200, "budgetExclusive": True}),
        ("月租必须高于原来的下限", {"minimumExclusive": True}),
        ("房租要低于上次的上限", {"budgetExclusive": True}),
        ("租金下限再紧点，恰好1700的不要", {"minimum": 1700, "minimumExclusive": True}),
        (
            "走去武林门地铁站，通勤短的排前面",
            {"commuteMode": "步行", "station": "武林门", "order": "route"},
        ),
        (
            "去西湖文化广场坐公交，按匹配度排",
            {"station": "西湖文化广场", "commuteMode": "公交", "order": "match"},
        ),
    ],
)
def test_only_mentioned_fields_change(text, expected):
    old = {
        "rooms": 3,
        "halls": 1,
        "balcony": True,
        "facing": "东",
        "minArea": 40,
        "maxArea": 90,
        "minimum": 1700,
        "budget": 3800,
        "order": "rent",
    }
    assert local_changes(redacted(text), old) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("最好允许养猫必须带独卫", {"preferCat": True, "bathroom": True}),
        ("独卫与养猫都不用考虑了", {}),
        ("能带猫从必须降为加分项，独卫可有可无", {"preferCat": True}),
        ("独立卫生间优先，共用卫生间也能接受", {"preferBath": True}),
        ("养猫由加分项换为硬条件，独卫偏好取消", {"cat": True}),
        ("安静由硬条件改成优先，养猫与否不用考虑", {"quiet": True}),
        ("两居朝东最好有独卫", {"rooms": 2, "facing": "东", "preferBath": True}),
    ],
)
def test_preference_revisions_survive_an_inverted_proposal(text, expected):
    previous = {"bathroom": True, "cat": True, "quiet": True, "quietRequired": True}
    attributes = {
        "cat": ("猫", "preferCat"),
        "bathroom": ("卫", "preferBath"),
        "quiet": ("安静", "quietRequired"),
    }
    proposal = {}
    for key, (cue, other) in attributes.items():
        if cue in text:
            for flag in (key, other):
                expected.setdefault(flag, False)
                proposal[flag] = not expected[flag]
    local = local_changes(text, previous)
    assert local == expected
    assert reconcile(text, proposal, local, previous) == expected


def test_model_cannot_treat_a_large_area_as_rent():
    text = "最小面积改为120平米，面积上限取消"
    old = Filters(minimum=1700, budget=3800, maxArea=150).model_dump()
    local = local_changes(text)
    proposal = {"minimum": 120, "budget": None, "minArea": 15}
    assert reconcile(text, proposal, local, old) == {"minArea": 120, "maxArea": None}


@pytest.mark.parametrize("text", ["不看一室", "面积加六平", "面积下限增加六平米"])
def test_unsupported_exclusions_and_missing_reference_require_clarification(text):
    with pytest.raises(ClarificationRequired):
        local_changes(text)
