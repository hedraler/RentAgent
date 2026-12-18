"""A question about visible listings must never change the underlying search."""

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_http_review import chat, start
from tests.test_references import turn


@pytest.fixture
def listings(tmp_path):
    with TestClient(create_app(tmp_path / "comparison.sqlite3")) as client:
        path = start(client)
        view = chat(client, path, "滨江整租，预算3200")
        assert [u["unitId"] for u in view["units"]] == ["U103", "U104", "U102"]
        yield (client, path), view


def unchanged(listings, text, displayed=()):
    session, before = listings
    events = turn(session, text, displayed)
    after = events["completed"]["view"]
    assert after["listVersion"] == before["listVersion"]
    assert after["filters"] == before["filters"]
    assert after["units"] == before["units"]
    assert not after["lastRun"]["tools"]
    return events, after["messages"][-1]["text"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("比较后两套", ["U104", "U102"]),
        ("对比最后两套", ["U104", "U102"]),
        ("比较第一套和倒数第一套", ["U103", "U102"]),
        ("比较第二和第三套", ["U104", "U102"]),
    ],
)
def test_relative_positions(listings, text, expected):
    events, answer = unchanged(listings, text)
    assert [u["unitId"] for u in events["comparison"]["units"]] == expected
    assert all(uid in answer for uid in expected)


def test_positions_in_current_panel(listings):
    _, answer = unchanged(listings, "解释最后一套")
    assert "demo-unit-U102-v4" in answer
    _, answer = unchanged(listings, "解释倒数第二套", ["U103", "U102"])
    assert "demo-unit-U103-v1" in answer


@pytest.mark.parametrize("text", ["第二天帮我预约看房", "第一个周六帮我约看"])
def test_calendar_ordinal_is_not_a_listing(listings, text):
    events, _ = unchanged(listings, text)
    assert events["completed"]["action"] == "guidance"
    assert "clarification" in events


@pytest.mark.parametrize(
    "text", ["解释右边那套", "比较前后两套", "比较倒数第四套和第一套", "哪套允许养猫？"]
)
def test_unclear_reference_never_guesses(listings, text):
    events, _ = unchanged(listings, text)
    assert "clarification" in events and "comparison" not in events


@pytest.mark.parametrize(
    "text",
    [
        "比较第一套和第三套哪套允许养猫",
        "清川公寓和闻溪庭哪一套可以养猫？",
        "对比 U103 和 U102 的宠物政策",
    ],
)
def test_pet_evidence_from_requested_pair(listings, text):
    events, answer = unchanged(listings, text)
    assert [u["unitId"] for u in events["comparison"]["units"]] == ["U103", "U102"]
    assert "清川公寓（U103）宠物政策未知" in answer
    assert "闻溪庭（U102）允许养猫" in answer


def test_single_listing_and_pair_have_independent_evidence(listings):
    events, answer = unchanged(listings, "第一套能养猫吗？")
    assert events["completed"]["action"] == "explain"
    assert "宠物政策未知" in answer and "U103" in answer
    events, answer = unchanged(listings, "这两套哪套通勤在35分钟以内？", ["U104", "U102"])
    assert events["completed"]["action"] == "compare"
    assert answer.count("通勤时间未知") == 2
    events, answer = unchanged(listings, "后两套都可以养猫吗？")
    assert [u["unitId"] for u in events["comparison"]["units"]] == ["U104", "U102"]
    assert answer.count("允许养猫") == 2


def test_private_bathroom_and_verified_commute(listings):
    session, _ = listings
    before = chat(*session, "重新找滨江分间，去江陵路站通勤35分钟")
    _, answer = unchanged((session, before), "对比这两套的卫生间和通勤")
    assert "西卧（U106）无独卫" in answer and "东卧（U105）有独卫" in answer
    assert answer.count("模拟通勤 20 分钟") == 2


def test_explicit_preference_still_updates_search(listings):
    session, before = listings
    events = turn(session, "喜欢安静，比较前两套")
    after = events["completed"]["view"]
    assert after["filters"]["quiet"] and after["listVersion"] == before["listVersion"] + 1
    assert [u["unitId"] for u in events["comparison"]["units"]] == ["U104", "U102"]
