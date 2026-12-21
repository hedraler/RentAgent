"""A spoken reference, the dialog and the personal calendar must agree."""

import pytest
from fastapi.testclient import TestClient

from backend import graph
from backend.app import create_app
from backend.catalog import UNITS
from tests.test_http_review import NOW, chat, decide, start


@pytest.mark.parametrize(
    "visible,text,target",
    [
        (["U103", "U104", "U102"], "栖云里，第二套周六帮我约一下", None),
        (["U106", "U105"], "东卧，第一套帮我约一下", None),
        (["U106", "U105"], "东卧，倒数第二套帮我约一下", None),
        (["U106", "U105"], "U105，第三套帮我约一下", None),
        (["U106", "U105"], "东卧，u105，第二套帮我约一下", "slots/U105"),
        (["U103", "U104", "U102"], "闻溪庭，U102，最后一套周六看房", "slots/U102"),
        (["U102"], "我想看房", None),
        ([], "U102 周六约看", "search_slots"),
    ],
)
def test_tour_must_resolve_every_reference(visible, text, target):
    result = graph.tour_target({"text": text, "displayed": [UNITS[uid] for uid in visible]})
    if not target:
        assert result["action"] == "guidance" and result["clarify"]
    else:
        assert result["action"] == target


def card(client, path, uid, index=0):
    current = client.get(path).raise_for_status().json()
    slot = client.get(path + "/slots/" + uid).raise_for_status().json()["slots"][index]
    body = {"unitId": uid, "version": current["version"], "slot": slot}
    return client.post(path + "/drafts", json=body).raise_for_status().json()["draft"]


def test_personal_queries_disambiguate_history_draft_and_current_receipt(tmp_path):
    with TestClient(create_app(tmp_path / "calendar.sqlite3", clock=lambda: NOW)) as client:
        path = start(client)
        chat(client, path, "滨江整租，预算3200")
        first = card(client, path, "U102")
        decide(client, first).raise_for_status()
        url = f"{path}/bookings/{first['requestId']}/withdraw"
        client.post(url, json={"confirmed": True}).raise_for_status()
        second = card(client, path, "U103")
        draft = chat(client, path, "我的 U103 预约提交了吗？")
        assert "尚未提交" in draft["messages"][-1]["text"] and draft["draft"] == second
        active = decide(client, second).raise_for_status().json()
        for text in ("帮我查U102预约状态", "我的申请，闻溪庭现在什么状态", "查一下闻溪庭的预约"):
            result = chat(client, path, text)
            answer = result["messages"][-1]["text"]
            assert "U102" in answer and "已撤回" in answer and "待房东确认" not in answer
            assert result["booking"] == active["booking"]
            assert result["bookingOperation"] == active["bookingOperation"]
        assert "没有匹配" in chat(client, path, "U10299 的申请状态")["messages"][-1]["text"]
        assert "2 条" in chat(client, path, "我的申请状态")["messages"][-1]["text"]
        later = card(client, path, "U102")
        decide(client, later).raise_for_status()
        assert "2 条" in chat(client, path, "查U102预约状态")["messages"][-1]["text"]
        dated = chat(client, path, "查 U102 12月19日14:00 预约状态")
        assert "已撤回" in dated["messages"][-1]["text"]
        assert dated["booking"]["requestId"] == later["requestId"]
        missing = chat(client, path, "查 U102 2027年12月19日14:00 预约状态")
        assert "没有匹配" in missing["messages"][-1]["text"]
        other = chat(client, start(client, "乙"), "帮我查U102预约状态")
        assert "没有匹配" in other["messages"][-1]["text"] and not other["booking"]


def test_negative_requests_do_not_open_slots_or_replace_another_card(tmp_path):
    with TestClient(create_app(tmp_path / "guidance.sqlite3", clock=lambda: NOW)) as client:
        path = start(client)
        chat(client, path, "滨江整租，预算3200")
        draft = card(client, path, "U103")
        for text in ("取消U102预约", "不要预约U102", "请撤回闻溪庭看房申请", "取消我的看房"):
            result = chat(client, path, text)
            assert "看房日历" in result["messages"][-1]["text"]
            assert result["draft"] == draft and not result["booking"]
        policy = chat(client, path, "如何取消 U102 的预约？")
        assert "R01 v2" in policy["messages"][-1]["text"]
        assert policy["draft"] == draft and not client.get(path + "/calendar").json()["bookings"]


@pytest.mark.parametrize(
    "text",
    [
        "帮我预约最后一套",
        "末尾那间帮我约一下",
        "帮我解释一下倒数第1套",
        "比较后两套",
        "对比前两套",
        "比较第一和第三套",
        "这套能养猫吗",
    ],
)
def test_relative_references_need_the_screen_version(tmp_path, text):
    from uuid import uuid4

    with TestClient(create_app(tmp_path / "ref.sqlite3", clock=lambda: NOW)) as client:
        path = start(client)
        chat(client, path, "滨江整租，预算3200")
        card(client, path, "U103")
        before = client.get(path).json()
        reply = client.post(path + "/runs", json={"clientMessageId": str(uuid4()), "text": text})
        assert reply.status_code == 409
        assert client.get(path).json() == before


def test_a_new_ranking_and_a_weekday_are_not_old_positions():
    assert not graph.requires_list_version("月租上限改成四千，比较前两套")
    assert not graph.requires_list_version("下个月第一个周六约看")
    assert not graph.requires_list_version("最后一个时段有空吗")


def test_status_only_matches_the_requested_clock_time(tmp_path):
    with TestClient(create_app(tmp_path / "time.sqlite3", clock=lambda: NOW)) as client:
        path = start(client)
        chat(client, path, "滨江整租，预算3200")
        confirmed = decide(client, card(client, path, "U102")).raise_for_status().json()
        assert "2026-12-19T14:00" in confirmed["booking"]["slot"]
        for when in (
            "12月19日14:30",
            "12月19日14点30分",
            "下午2点半",
            "下午两点一刻",
            "十四时十五分",
            "周六上午",
            "下周六下午",
            "今天下午",
        ):
            result = chat(client, path, f"查 U102 {when} 预约状态")
            assert "没有匹配" in result["messages"][-1]["text"]
            assert result["booking"] == confirmed["booking"]
        for when in ("这周六下午2点", "12月19日十四点整", "周六14:00", "本星期六"):
            result = chat(client, path, f"查 U102 {when} 预约状态")
            assert "待房东确认" in result["messages"][-1]["text"]
        for when in ("14:60", "14:00或16:00", "12月39日", "下午两点左右"):
            result = chat(client, path, f"查 U102 {when} 预约状态")
            assert "请指定一个有效的日期和时间" in result["messages"][-1]["text"]
