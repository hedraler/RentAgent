"""The same unit IDs must drive the chat, SSE comparison and next positional action."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_http_review import chat, request_body, start


@pytest.fixture
def session(tmp_path):
    with TestClient(create_app(tmp_path / "references.sqlite3")) as client:
        path = start(client)
        view = chat(client, path, "滨江整租，预算3200")
        assert [u["unitId"] for u in view["units"]] == ["U103", "U104", "U102"]
        yield client, path


def turn(session, text, displayed=()):
    client, path = session
    current = client.get(path).raise_for_status().json()
    body = request_body(text, current["version"])
    body.update(displayedIds=list(displayed), listVersion=current["listVersion"])
    response = client.post(path + "/runs", json=body).raise_for_status()
    events = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    assert events[-1]["type"] == "completed"
    return {event["type"]: event["data"] for event in events}


@pytest.mark.parametrize(
    "text", ["比较第二套和第三套", "对比闻溪庭和白鹭花园", "U104 和 u102 哪套更便宜？"]
)
def test_explicit_pair(session, text):
    events = turn(session, text)
    view = events["completed"]["view"]
    answer = view["messages"][-1]["text"]
    assert "U102" in answer and "U104" in answer and "U103" not in answer
    assert [u["unitId"] for u in events["comparison"]["units"]] == ["U104", "U102"]
    assert events["comparison"]["listVersion"] == view["listVersion"] == 1
    assert not view["lastRun"]["tools"]


def test_explain_named_unit_and_position_in_comparison(session):
    events = turn(session, "为什么推荐闻溪庭")
    assert "demo-unit-U102-v4" in events["completed"]["view"]["messages"][-1]["text"]
    pair = ["U104", "U102"]
    events = turn(session, "解释一下第一套", pair)
    assert "白鹭花园" in events["completed"]["view"]["messages"][-1]["text"]
    assert turn(session, "第二套周六看房", pair)["completed"]["action"] == "slots/U102"


@pytest.mark.parametrize(
    "text",
    [
        "比较这两套",
        "比较上次的第一套和第二套",
        "对比 U102 和 U1039",
        "为什么推荐第二套闻溪庭",
        "对比白鹭花园和栖云里",
        "为什么推荐第四套",
    ],
)
def test_unresolved_or_stale_references(session, text):
    events = turn(session, text)
    assert "clarification" in events and "comparison" not in events
    assert events["completed"]["action"] == "guidance"
    assert events["completed"]["view"]["listVersion"] == 1


def test_shared_rooms_can_be_named_independently(session):
    turn(session, "重新找滨江分间")
    events = turn(session, "解释东卧")
    answer = events["completed"]["view"]["messages"][-1]["text"]
    assert "U105" in answer and "U106" not in answer


def test_new_ranking_vs_pinned_pair(session):
    events = turn(session, "上限改为3500，喜欢安静，比较前两套", ["U103", "U102"])
    view = events["completed"]["view"]
    assert events["completed"]["action"] == "search_compare"
    assert view["listVersion"] == 2
    assert events["comparison"]["units"] == view["units"][:2]
    assert [u["unitId"] for u in events["comparison"]["units"]] == ["U104", "U102"]
    events = turn(session, "预算改为3050，比较 U104 和 U102")
    assert "comparison" not in events and "clarification" in events
    assert "重新选择" in events["completed"]["view"]["messages"][-1]["text"]
    client, path = session
    body = dict(request_body("比较第二套和第三套", view["version"]), listVersion=2)
    assert client.post(path + "/runs", json=body).status_code == 409
