"""Recover presentation state from a committed turn without repeating any write."""

import pytest
from fastapi.testclient import TestClient

from backend.app import PREFIX, create_app
from backend.memory import memory_action
from tests.test_http_review import chat, start


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "case.sqlite3")) as c:
        yield c


@pytest.mark.parametrize(
    "command",
    [
        "删除安静偏好，预算偏好不变",
        "请删除我的安静偏好，保留预算",
        "删除安静偏好，预算照旧。",
        "请只清除安静偏好，别动预算",
    ],
)
def test_forget_only_the_named_preference_in_storage(client, command):
    path = start(client)
    chat(client, path, "请记住我喜欢安静")
    chat(client, path, "请记住我的预算为3100元")
    url = PREFIX + "/preferences?sessionId=" + path.rsplit("/", 1)[-1]
    original = client.get(url).raise_for_status().json()["preferences"]
    assert {p["key"] for p in original} == {"quiet", "budget"}
    reply = chat(client, path, command)
    assert "已删除" in reply["messages"][-1]["text"]
    assert client.get(url).raise_for_status().json()["preferences"] == [
        p for p in original if p["key"] == "budget"
    ]
    latest = client.get(start(client)).raise_for_status().json()
    assert not latest["filters"]["quiet"] and latest["filters"]["budget"] == 3100


@pytest.mark.parametrize(
    "command",
    [
        "删除所有偏好，预算不变",
        "删除预算偏好，保留预算",
        "忘记安静偏好好不好",
        "删除安静偏好之前通知我",
        "删除安静偏好，把预算改成3000",
        "删除预算偏好或安静偏好",
        "删除安静偏好，除非我明天还需要",
        "忘记所有的事，预算和安静偏好还是照旧",
        "清除安静偏好是示例",
    ],
)
def test_ambiguous_forget_must_not_mutate_long_term_state(command):
    prefs = {"budget": {"value": 3100}, "quiet": {"value": True}}
    operation = memory_action(command, prefs)
    assert operation and not operation.get("forget") and not operation.get("remember")


@pytest.mark.parametrize(
    ("command", "keys"),
    [
        ("请忘掉我的全部长期偏好", {"budget", "quiet", "cat"}),
        ("清除所有偏好", {"budget", "quiet", "cat"}),
        ("忘掉安静和养猫偏好", {"quiet", "cat"}),
        ("请删除我的月租上限偏好。", {"budget"}),
    ],
)
def test_explicit_deletions_still_work(command, keys):
    prefs = dict.fromkeys(["budget", "quiet", "cat"])
    assert set(memory_action(command, prefs)["forget"]) == keys


def test_late_session_response_cannot_overwrite_another_tab_identity(client):
    a = start(client)
    previous = client.post(PREFIX + "/sessions", json={"profile": "甲"}).raise_for_status()
    b = start(client, "乙")
    # An old response received after activation must not reset a cookie.
    assert "set-cookie" not in previous.headers
    assert client.get(a).status_code == 404
    assert client.get(b + "/calendar").status_code == 200
    assert client.get(b).raise_for_status().json()["profile"] == "乙"
    client.post(PREFIX + "/profiles/activate", json={"profile": "甲"}).raise_for_status()
    assert client.get(a).status_code == 200
    assert client.get(b).status_code == 404


def test_unactivated_first_session_sets_owner_once(client):
    first = client.post(PREFIX + "/sessions", json={}).raise_for_status()
    assert "set-cookie" in first.headers
    next_one = client.post(PREFIX + "/sessions", json={}).raise_for_status()
    assert "set-cookie" not in next_one.headers
    assert client.get(PREFIX + "/sessions/" + first.json()["sessionId"]).status_code == 200


def test_lost_device_cookie_does_not_create_an_orphaned_session(client):
    original = start(client)
    del client.cookies["ra_device"]
    response = client.post(PREFIX + "/sessions", json={"profile": "甲"})
    assert response.status_code == 409
    assert "set-cookie" not in response.headers
    client.post(PREFIX + "/profiles/activate", json={"profile": "甲"}).raise_for_status()
    assert client.get(original).status_code == 200


@pytest.mark.parametrize("command", ["删除滨江偏好", "忘掉整租偏好", "删除西湖和整租偏好"])
def test_delete_does_not_match_a_different_saved_value(command):
    prefs = {"district": {"value": "西湖区"}, "mode": {"value": "ROOM"}}
    assert not memory_action(command, prefs)["forget"]
    assert set(memory_action("清除西湖和分间偏好", prefs)["forget"]) == set(prefs)


def test_read_after_lost_final_frame_keeps_action_and_unit(client):
    path = start(client)
    chat(client, path, "杭州滨江整租，3500以内，喜欢安静，到江陵路地铁35分钟内")
    compared = chat(client, path, "比较后两套")
    restored = client.get(path).raise_for_status().json()
    assert restored["lastAction"] == "compare"
    assert restored["lastRun"]["runId"] == compared["lastRun"]["runId"]
    assert restored["lastRun"]["evidence"]["comparisonIds"] == ["U101", "U103"]
    chat(client, path, "U103周六看房")
    restored = client.get(path).raise_for_status().json()
    assert restored["lastAction"] == "slots/U103"
    assert not restored["draft"] and not restored["booking"]
    assert "lastMessageId" not in restored
