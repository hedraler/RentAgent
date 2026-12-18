"""Regression tests for clause scope and evidence in incremental requests."""

import pytest

from backend.parse import ClarificationRequired, local_changes, reconcile


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("预算不超过3000，不能合租", {"budget": 3000, "mode": "WHOLE"}),
        ("滨江区不要合租单间", {"district": "滨江区", "mode": "WHOLE"}),
        ("分间就不考虑了，整套租", {"mode": "WHOLE"}),
        ("不再整租，改看分租", {"mode": "ROOM"}),
        ("别看西湖区，我只想住上城", {"district": "上城区"}),
        ("西湖区不考虑了，换到余杭区", {"district": "余杭区"}),
        ("不骑车了，改坐公交", {"commuteMode": "公交"}),
    ],
)
def test_local_negation_overrides_an_inverted_suggestion(text, expected):
    local = local_changes(text)
    assert local == expected
    proposed = {**expected, "mode": "ROOM" if expected.get("mode") == "WHOLE" else "WHOLE"}
    assert reconcile(text, proposed, local, {}) == expected


@pytest.mark.parametrize(
    "text",
    [
        "不考虑滨江区",
        "除了西湖区都行",
        "排除临平和上城",
        "别看临平的房源，预算2000",
        "不想住在拱墅区，合租",
        "滨江区和上城区都可以",
        "不想坐地铁",
        "不要合租，也不考虑整租",
        "只看禁止养猫的房源",
    ],
)
def test_unsupported_exclusions_do_not_become_positive_filters(text):
    with pytest.raises(ClarificationRequired, match="？"):
        local_changes(text)


@pytest.mark.parametrize(
    ("duration", "minutes"),
    [
        ("一个半小时", 90),
        ("两小时半", 150),
        ("1.5小时", 90),
        ("1小时25分钟", 85),
        ("一个钟头五分钟", 65),
        ("一小时零三十分钟", 90),
        ("半个小时", 30),
    ],
)
def test_composite_duration_is_one_quantity(duration, minutes):
    assert local_changes(f"通勤{duration}内") == {"minutes": minutes}


def test_relative_duration_keeps_rent_and_clock_separate():
    assert local_changes("通勤再加半小时，八点半到，租金2900", {"minutes": 40, "budget": 3000}) == {
        "minutes": 70,
        "budget": 2900,
        "condition": "工作日08:30前到达",
    }


def test_model_cannot_rewrite_unmentioned_constraints():
    text = "预算改为三千五，其他不变"
    previous = {"mode": "WHOLE", "cat": True, "minutes": 30, "minimum": 2300}
    proposal = {
        "budget": 3500,
        "cat": False,
        "mode": "ROOM",
        "quiet": True,
        "condition": "工作日07:15出发",
        "minutes": 60,
        "commuteMode": "步行",
        "order": "rent",
        "minimum": 2800,
    }
    assert reconcile(text, proposal, local_changes(text), previous) == {"budget": 3500}


def test_clear_is_scoped_to_its_topic():
    text = "取消租金下限"
    proposed = {"budget": None, "station": None, "minutes": None, "cat": False, "minimum": None}
    previous = {"budget": 3300, "minimum": 2000, "station": "龙翔桥", "minutes": 40, "cat": True}
    assert reconcile(text, proposed, local_changes(text), previous) == {"minimum": None}


def test_model_can_still_resolve_an_indirect_preference():
    text = "在家办公，不想被楼下的声音打扰"
    assert not local_changes(text)
    assert reconcile(text, {"quiet": True, "cat": True}, {}, {}) == {"quiet": True}


def test_duration_does_not_authorize_price_or_departure_changes():
    text = "不坐公交了，地铁通勤上限两个小时"
    proposal = {"commuteMode": "公交", "condition": "周末10:00出发", "budget": 120}
    assert reconcile(text, proposal, local_changes(text), {}) == {
        "commuteMode": "地铁",
        "minutes": 120,
    }


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("整套房和分间均可，最好在西湖区", None),
        ("合租得有独立卫浴，整套房也可以", None),
        ("整租或单间，我无所谓", None),
        ("分租先算了吧，改看整租", "WHOLE"),
        ("不考虑整租，分间也行", "ROOM"),
    ],
)
def test_modes_use_local_acceptance_cues(text, mode):
    assert local_changes(text, {"mode": "ROOM"})["mode"] == mode


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("清静是硬指标，租金好商量", {"quiet": True, "quietRequired": True}),
        ("我想看隔音好的，这项不能让步", {"quiet": True, "quietRequired": True}),
        ("清静点更好，但这不是硬条件", {"quiet": True, "quietRequired": False}),
        ("安静这项先不考虑，猫必须能养", {"quiet": False, "quietRequired": False, "cat": True}),
        ("独立卫浴不再加分，安静优先", {"bathroom": False, "preferBath": False, "quiet": True}),
        ("不能跟他人合用洗手间", {"bathroom": True}),
        ("有独立卫浴就更好", {"preferBath": True, "bathroom": False}),
        ("不能养猫不考虑", {"cat": True}),
        ("没独卫不考虑", {"bathroom": True}),
    ],
)
def test_strength_stays_attached_to_the_requirement(text, expected):
    local = local_changes(text)
    assert local.items() >= expected.items()
    assert reconcile(text, {}, local, {}).items() >= expected.items()


def test_inconsistent_model_hard_and_soft_flags_follow_the_local_intent():
    text = "只要能带猫，另一个要求是我得有独卫"
    proposal = {"cat": True, "preferCat": True, "bathroom": True, "preferBath": True}
    assert reconcile(text, proposal, local_changes(text), {}) == {
        "cat": True,
        "preferCat": False,
        "bathroom": True,
        "preferBath": False,
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("之前说的40分钟改成三刻钟", {"minutes": 45}),
        ("原本两小时，现在调整到一个半小时", {"minutes": 90}),
        ("一刻钟太赶，再加十分钟", {"minutes": 25}),
        ("单程用时不设上限", {"minutes": None}),
        ("取消通勤上限，房租下限去掉", {"minutes": None, "minimum": None}),
        ("房租不设上限，通勤压到25分钟", {"budget": None, "minutes": 25}),
        ("能便宜一些也行，把预算下限取消", {"minimum": None}),
        ("同事和我约在武林广场站见面", {"station": "武林广场"}),
    ],
)
def test_explicit_revisions_do_not_change_neighboring_fields(text, expected):
    previous = {"minutes": 15, "budget": 3900, "minimum": 1800, "order": "route", "station": "近江"}
    assert local_changes(text, previous) == expected
