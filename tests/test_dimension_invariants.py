"""Independent invariants for preserving untouched limits in a multi-turn search."""

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.parse import Filters, local_changes, reconcile, redacted
from tests.test_http_review import chat, start

BASE = dict(
    station="江陵路",
    minutes=40,
    rooms=2,
    halls=1,
    minimum=2200,
    budget=3500,
    minArea=35,
    maxArea=86,
)


@pytest.mark.parametrize(
    "request_text,change",
    [
        ("地铁路程不设上限", {"minutes": None}),
        ("到江陵路站用时不限制，先按租金从低到高排序", {"minutes": None, "order": "rent"}),
        ("上班要多久不再限制，按价格从低到高排序", {"minutes": None, "order": "rent"}),
        ("通勤放宽到120分钟，租金还是不变", {"minutes": 120}),
        ("去单位改坐公交，原来终点照旧", {"commuteMode": "公交"}),
        ("房子改三室，其余条件保持", {"rooms": 3}),
        ("1室朝西，其他要求保留", {"rooms": 1, "facing": "西"}),
        ("客厅改成两个，不变更卧室数", {"halls": 2}),
        ("房租最低调为2600，至多3400", {"minimum": 2600, "budget": 3400}),
        ("最低价升到2400，面积上限仍旧不变", {"minimum": 2400}),
        ("面积下限设成42平米，90平米以内", {"minArea": 42, "maxArea": 90}),
        ("不限制面积了，租金下限仍然保留", {"minArea": None, "maxArea": None}),
    ],
)
def test_untouched_bounds_survive_local_and_proposed_changes(request_text, change):
    # Include entirely unsupported changes, including borrowed numbers from other topics.
    text = redacted(request_text)
    local = local_changes(text, BASE)
    proposed = {"budget": None, "minimum": None, "station": "单位", "maxArea": 999, "halls": None}
    expected = Filters(**{**BASE, **change})
    assert Filters(**{**BASE, **local}) == expected
    assert Filters(**{**BASE, **reconcile(text, proposed, local, BASE)}) == expected


@pytest.mark.parametrize("wording", ["从3000元到3100元", "在3000元和3100元之间", "3000~3100元"])
@pytest.mark.parametrize(
    "edge,expected", [("含两个端点", {"U102", "U103", "U104"}), ("不含两端", {"U104"})]
)
def test_both_price_bounds_are_enforced_on_real_cards(tmp_path, wording, edge, expected):
    with TestClient(create_app(tmp_path / "bounds.sqlite3")) as client:
        view = chat(client, start(client), f"滨江区整租，月租{wording}，{edge}")
        assert {u["unitId"] for u in view["units"]} == expected


def test_time_only_change_must_not_expose_an_over_budget_unit(tmp_path):
    with TestClient(create_app(tmp_path / "limits.sqlite3")) as client:
        path = start(client)
        chat(client, path, "滨江整租，最多3000，地铁到江陵路站35分钟")
        result = chat(client, path, "地铁路程不设上限")
        assert result["filters"]["budget"] == 3000 and not result["filters"]["minutes"]
        assert [u["unitId"] for u in result["units"]] == ["U103"]


def test_single_room_number_is_not_a_door_number():
    assert redacted("租个2室，靠近地铁") == "租个二室，靠近地铁"
    for text in ("某街19号楼603室", "某街6号1单元2室", "试验路23号楼1室"):
        assert "室" not in redacted(text)


@pytest.mark.parametrize(
    ("clause", "lower_open", "upper_open"),
    [
        ("月租2600到3200元不含边界", True, True),
        ("每月2600至3200元，含下限，不含上限", False, True),
        ("月租2600~3200元，不含2600", True, False),
        ("租金大于2600，低于3200元，但刚好3200也能接受", True, False),
    ],
)
def test_ranges_and_separate_clauses_agree(clause, lower_open, upper_open):
    parsed = Filters(**local_changes(clause))
    assert (parsed.minimum, parsed.budget) == (2600, 3200)
    assert (parsed.minimumExclusive, parsed.budgetExclusive) == (lower_open, upper_open)


def test_area_endpoints_never_change_rent():
    from backend.parse import ClarificationRequired

    text = "面积80至120平，含两端，其他照旧"
    assert local_changes(text, BASE) == {"minArea": 80, "maxArea": 120}
    with pytest.raises(ClarificationRequired, match="面积"):
        local_changes("面积50到80平，不含两端", BASE)
