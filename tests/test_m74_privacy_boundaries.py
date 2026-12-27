"""Synthetic tenant-only spans. No provider or shared database is used."""

import json
import unicodedata

import pytest

from backend import cloud
from backend.agents.map_access import validate_destination
from backend.agents.policy import scrub
from backend.app import PREFIX
from backend.constraints import ClarificationRequired
from backend.messages import append_turn, index_content, normalize
from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_references import search, trip
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


@pytest.mark.parametrize(
    ("clause", "private"),
    [
        ("我住虚构青云小区", "虚构青云"),
        ("我住虚构北庄", "虚构北庄"),
        ("我家在虚构紫罗兰苑", "虚构紫罗兰"),
        ("请到我家：虚构蓝星花园", "虚构蓝星"),
        ("工作地点是虚构天河中心", "虚构天河"),
        ("我上班的地方是合成星新楼", "合成星新楼"),
        ("我在虚构橙色厂上班", "虚构橙色"),
        ("我在合成香堂上班", "合成香堂"),
        ("我叫合成甲", "合成甲"),
        ("联系人：合成乙", "合成乙"),
        ("我的密码是模拟密文甲", "模拟密文甲"),
        ("ＡＰＩ＿ＫＥＹ＝合成密文乙", "合成密文乙"),
        ("临时口令为模拟密文丙", "模拟密文丙"),
        ("临时密钥是模拟 密文丁", "密文丁"),
        ("API KEY：合成 模拟密文戊", "模拟密文戊"),
        ("合成测试坐标：12.34,56.78", "12.34"),
        ("虚构坐标：12.34，56.78", "56.78"),
        ("https://fixture.invalid/map?q=合成位置", "合成位置"),
    ],
)
def test_tenant_spans_are_removed_before_storage_index_and_cloud(clause, private):
    source = f"杭州整租，{clause}，预算3500，明早到合成大学地铁站。"
    view = {"messages": []}
    append_turn(view, "tenant-id", "reply-id", source, {"action": "guidance", "answer": "好的。"})
    user, assistant = view["messages"]
    assert user["id"] == "tenant-id" and assistant["id"] == "reply-id"
    for text in (user["text"], scrub(source), scrub(user["text"])):
        assert private not in text and "【" in text
        assert "杭州整租" in text and "预算3500" in text and "合成大学地铁站" in text
    assert scrub(source) == scrub(user["text"]) == scrub(scrub(source))
    assert private not in str(index_content(view))
    # Index rebuilds may be given a pre-upgrade view directly.
    user["text"] = source
    assert private not in str(index_content(view))
    assert user["text"] == source
    assert normalize(view)["messages"][0]["id"] == "tenant-id"
    assert private not in user["text"] and "预算3500" in user["text"]
    assert assistant["text"] == "好的。"
    once = json.dumps(view, ensure_ascii=False)
    assert json.dumps(normalize(view), ensure_ascii=False) == once


@pytest.mark.parametrize(
    "source",
    [
        "明天早上8点去合成大学地铁站，租金3500元以内。",
        "我平时在家办公，一周只去一次公司，去合成大学地铁站。",
        "我在家里上班，偶尔去合成大学地铁站。",
        "我在家远程上班，周二去合成大学地铁站。",
        "预算3000，学校附近有房吗？到合成大学地铁站怎么走？",
        "住得宽敞点，想找40㎡以上的两室，去合成大学地铁站。",
        "我住哪儿合适？希望到合成大学地铁站半小时以内。",
    ],
)
def test_public_destinations_and_preferences_remain_exact(source):
    assert scrub(source) == unicodedata.normalize("NFKC", source)
    validate_destination("合成大学地铁站", "", scrub(source))
    assert normalize({"messages": [{"role": "user", "text": source}]})["messages"] == [
        {"role": "user", "text": source, "id": "legacy-0"}
    ]


def test_history_details_titles_cloud_and_replay_on_disposable_store(flowing, monkeypatch):
    p = flowing.p
    original = cloud._validate
    sent = []

    def observe(url, payload, kind):
        original(url, payload, kind)
        sent.append((kind, json.dumps(payload, ensure_ascii=False)))

    monkeypatch.setattr(cloud, "_validate", observe)
    source = "我住虚构青云小区，工作地点是虚构天河中心，密码是模拟密文甲，杭州整租，预算3500。"
    canaries = ("虚构青云", "虚构天河", "模拟密文甲")
    first = flowing.turn(source)
    reply = completed(send(p, first))
    assert reply["responseMode"] == "model"
    frames = list(sent)
    assert completed(send(p, first)) == reply and sent == frames
    p.script.set(search=("next_batch", {}))
    completed(send(p, flowing.turn("换一批")))
    assert {kind for kind, _ in sent} == {"platform_chat", "platform_response", "platform_verify"}
    session = p.get()
    assert session["messages"][0]["id"] == first["clientMessageId"]
    assert "预算3500" in session["messages"][0]["text"]
    with p.app.state.store.transaction() as db:
        row = db.execute("SELECT title,body FROM session_history").fetchone()
        saved = db.execute("SELECT state FROM sessions").fetchone()["state"]
        assert "预算3500" in row["body"]
        for field in (*row.values(), saved, str(sent), str(session)):
            assert all(secret not in field for secret in canaries)
        # An old title is projected at read time, leaving the source row untouched.
        db.execute("UPDATE session_history SET title=?", (source[:36],))
    history = p.client.get(PREFIX + "/sessions").raise_for_status().json()
    assert history["items"][0]["sessionId"] == session["sessionId"]
    assert all(secret not in str(history) for secret in canaries)
    with p.app.state.store.transaction() as db:
        assert db.execute("SELECT title FROM session_history").fetchone()["title"] == source[:36]


def test_private_home_is_not_a_destination_but_public_station_remains_usable(flowing, maps):
    p = flowing.p
    search(flowing)
    source = "我住虚构青云小区，明早八点从第一套去合成大学地铁站，坐公共交通。"
    with pytest.raises(ClarificationRequired):
        validate_destination("虚构青云小区", "", scrub(source))
    p.script.set(
        route=trip(
            "one", position=1, name="合成大学地铁站", day="tomorrow", departure="08:00", metro=False
        )
    )
    flowing.output = ["请查看行程卡。"]
    reply = completed(send(p, flowing.turn(source)))
    assert reply["responseMode"] == "model" and len(maps.calls) == 1
    assert reply["commute"]["name"] == "合成大学地铁站"
    for field in (maps.calls, p.script.frames, flowing.writers, p.get()):
        assert "虚构青云" not in str(field)
