"""End-to-end checks for what the demo inventory and its output units can prove."""

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_http_review import NOW, chat, start
from tests.test_references import turn


@pytest.fixture
def session(tmp_path):
    with TestClient(create_app(tmp_path / "scope.sqlite3", clock=lambda: NOW)) as client:
        yield client, start(client)


def ids(view):
    return {item["unitId"] for item in view["units"]}


@pytest.mark.parametrize(
    "text, explanation",
    [
        ("只考虑宁波市的整租", "杭州"),
        ("绍兴整租，3000以内", "杭州"),
        ("只租昆明市的房源", "杭州"),
        ("滨江整租，预算3000以内，绝对不要临街", "临街"),
        ("滨江整租，必须不临街", "临街"),
        ("临街的不要，只看滨江整租", "临街"),
        ("只看不靠马路的房源", "马路"),
        ("滨江整租，不临街是硬性要求", "临街"),
        ("预算3000以内，帮我预约U101", "筛选"),
        ("U103 只要能养猫就帮我约看", "筛选"),
        ("U103 到江陵路站通勤最多30分钟就约看", "筛选"),
        ("滨江整租，到江陵路站通勤不少于30分钟", "上限"),
        ("滨江整租，到江陵路站通勤少于1分钟", "分钟"),
    ],
)
def test_unverifiable_or_mixed_requests_never_open_a_wrong_listing(session, text, explanation):
    events = turn(session, text)
    view = events["completed"]["view"]
    assert events["completed"]["action"] == "guidance"
    assert "clarification" in events and explanation in view["messages"][-1]["text"]
    assert not view["units"] and not view["lastRun"]["tools"]
    assert view["draft"] is None and view["booking"] is None


@pytest.mark.parametrize(
    "text",
    [
        "预算改为3000，第三套帮我约一下",
        "约看第二套，必须有独卫",
        "面积要50平以上，第一套周六看房",
        "房源朝南才能帮我约第一套",
    ],
)
def test_a_selection_cannot_silently_ignore_a_new_filter(session, text):
    first = chat(*session, "滨江整租，预算3200")
    events = turn(session, text)
    view = events["completed"]["view"]
    assert events["completed"]["action"] == "guidance" and "clarification" in events
    assert view["units"] == first["units"] and view["filters"] == first["filters"]
    assert not view["lastRun"]["tools"] and view["draft"] is None


@pytest.mark.parametrize(
    "wording", ["少于30分钟", "小于半小时", "严格低于三十分钟", "<30分钟", "不到两刻钟"]
)
def test_exclusive_commute_is_an_inclusive_bound_in_whole_minutes(session, wording):
    first = chat(*session, "滨江整租，到江陵路站通勤" + wording)
    assert first["filters"]["minutes"] == 29 and ids(first) == {"U101"}
    update = chat(*session, "预算改成3200，别的条件保留")
    assert update["filters"]["minutes"] == 29 and not ids(update)
    inclusive = chat(*session, "通勤改为不超过30分钟")
    assert inclusive["filters"]["minutes"] == 30 and ids(inclusive) == {"U102"}


@pytest.mark.parametrize("text", ["月租必须正好3100元", "租金只能是三千一", "每月房租恰好3100"])
def test_an_exact_monthly_price_is_not_a_ceiling(session, text):
    view = chat(*session, "滨江整租，" + text)
    assert view["filters"]["budget"] == view["filters"]["minimum"] == 3100
    assert not view["filters"]["minimumExclusive"] and not view["filters"]["budgetExclusive"]
    assert ids(view) == {"U102"}


def test_do_not_convert_endpoint_acceptance_or_soft_preferences_into_exact_demands(session):
    view = chat(*session, "杭州市滨江整租，月租低于3100元，但刚好3100也能接受，最好不临街")
    assert view["filters"]["minimum"] is None and view["filters"]["budget"] == 3100
    assert ids(view) == {"U102", "U103", "U104"}
    assert turn(session, "U103 2026年12月19日14点看房")["completed"]["action"] == "slots/U103"


def test_city_words_are_not_places(session):
    view = chat(*session, "杭州全市整租，预算3000以内，附近有超市更好")
    assert ids(view) == {"U103"}


@pytest.mark.parametrize(
    "wording", ["不高于", "不可大于", "不能高于", "不大于", "不超过", "<=", "最多"]
)
def test_inclusive_upper_bounds_are_not_minimum_times(session, wording):
    view = chat(*session, f"滨江整租，到江陵路站通勤{wording}30分钟")
    assert view["filters"]["minutes"] == 30 and ids(view) == {"U101", "U102"}
