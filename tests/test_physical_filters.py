"""Regression cases where returning a listing would silently relax a hard limit."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from backend import graph
from backend.app import create_app
from backend.catalog import UNITS
from backend.graph import matches
from backend.memory import memory_action
from backend.parse import Filters, local_changes, reconcile, redacted
from backend.revision import app_fingerprint
from tests.test_http_review import chat, start


@pytest.fixture
def session(tmp_path):
    with TestClient(create_app(tmp_path / "guard.sqlite3")) as client:
        yield client, start(client)


def ids(view):
    return {u["unitId"] for u in view["units"]}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("杭州滨江整租，租金低于3000", set()),
        ("杭州滨江整租，月租不高于3000", {"U103"}),
        ("杭州滨江整租，高于3050元，月租最多3100", {"U102"}),
        ("杭州滨江整租，月租不低于3100", {"U101", "U102"}),
        ("杭州滨江整租，超过3100的不要", {"U102", "U103", "U104"}),
        ("杭州滨江整租，只看两室一厅", {"U101"}),
        ("滨江2室1厅", {"U101"}),
        ("滨江整租，必须有阳台", set()),
        ("杭州整租，要带阳台", {"U108"}),
        ("朝南的整租，面积至少42平米", {"U102", "U108"}),
        ("杭州滨江整租，至少40平，面积在45平以内", {"U102"}),
    ],
)
def test_hard_filters(session, text, expected):
    view = chat(*session, text)
    assert view["listVersion"] == 1
    assert ids(view) == expected


def test_open_range_works_in_fen_and_resets(session):
    example = UNITS["U103"].copy()
    f = Filters(budget=3000, budgetExclusive=True)
    assert not matches(example, f)
    example["monthlyRentFen"] -= 1
    assert matches(example, f)
    chat(*session, "杭州滨江整租，租金低于3000")
    fresh = chat(*session, "现在预算最多3000")
    assert not fresh["filters"]["budgetExclusive"] and ids(fresh) == {"U103"}


@pytest.mark.parametrize(
    "text",
    [
        "必须有电梯",
        "只看有车位的",
        "预算高于3100，且不超过3100",
        "至少60平，但是最多40平",
        "只看一室或者两室",
    ],
)
def test_unverifiable_never_replaces_results(session, text):
    before = chat(*session, "滨江整租")
    after = chat(*session, text)
    assert after["filters"] == before["filters"]
    assert after["units"] == before["units"]
    assert after["listVersion"] == before["listVersion"]
    assert not after["lastRun"]["tools"]


def test_multi_turn_layout_clear_and_hall_count(session):
    assert ids(chat(*session, "只看两室一厅")) == {"U101"}
    assert not ids(chat(*session, "改成一室两厅"))
    assert ids(chat(*session, "户型不限，必须有阳台")) == {"U108"}
    assert "U103" in ids(chat(*session, "不要求阳台"))


@pytest.mark.parametrize(
    "text",
    [
        "请记住我必须安静，预算2800到3300元",
        "请记住滨江整租，必须有阳台",
        "请记住安静，租金低于3000",
        "请记住可养猫，目的地江陵路站",
    ],
)
def test_memory_never_saves_only_part_of_a_request(text):
    result = memory_action(text, {})
    assert "remember" not in result and "没有保存" in result["answer"]


def test_extra_constraints_require_local_support():
    text = "只看两室一厅，月租不到3500"
    local = local_changes(text)
    assert reconcile(text, {"rooms": 1, "facing": "南", "budget": 4500}, local, {}) == local
    assert "1203室" not in redacted("请约在测试路12号楼1203室")
    assert "一室" in redacted("1室1厅")


@pytest.mark.parametrize(
    "result", [{}, {"U103": {}}, {"U103": {"unitId": "U102", "availability": "RENTED"}}]
)
def test_broken_live_data_is_not_a_vacancy_result(session, monkeypatch, result):
    monkeypatch.setattr(graph, "read_tool", AsyncMock(return_value=result))
    view = chat(*session, "滨江整租，最多3000")
    assert view["lastRun"]["status"] == "partial"
    assert view["lastRun"]["degraded"] == ["verify_unavailable"]
    assert "暂时无法核验" in view["messages"][-1]["text"]
    assert view["lastRun"]["tools"][0]["status"] == "failed"


def test_api_fingerprint_is_cross_platform(tmp_path):
    (tmp_path / "backend").mkdir()
    f = tmp_path / "backend" / "x.py"
    f.write_bytes(b"print(10)\r\n")
    source = app_fingerprint(tmp_path)
    f.write_bytes(b"print(10)\n")
    assert app_fingerprint(tmp_path) == source
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "units.json").write_text("[]")
    assert app_fingerprint(tmp_path) != source
