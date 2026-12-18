"""Status must come from the simulator, separately from rule questions."""

import json
from unittest.mock import Mock

from fastapi.testclient import TestClient

from backend.app import create_app
from tests.test_http_review import NOW, chat, decide, preview, request_body, start


def test_calendar_over_stale_chat_and_no_cross_tenant_lookup(tmp_path, monkeypatch):
    app = create_app(tmp_path / "new.sqlite3", clock=lambda: NOW)
    with TestClient(app) as client:
        path = start(client)
        draft = preview(client, path)["draft"]
        assert decide(client, draft).json()["booking"]["status"] == "REQUESTED"
        with app.state.store.transaction() as db:
            old = db.execute(
                "SELECT result FROM bookings WHERE id=?", (draft["requestId"],)
            ).fetchone()
            booking = {**json.loads(old["result"]), "status": "ACCEPTED"}
            db.execute(
                "UPDATE bookings SET result=? WHERE id=?", (json.dumps(booking), draft["requestId"])
            )
        provider = app.state.booking.provider
        method = Mock(wraps=provider.get_my_calendar)
        monkeypatch.setattr(provider, "get_my_calendar", method)
        rule = chat(client, path, "我的预约能取消吗？")["messages"][-1]
        assert "R01 v2" in rule["text"] and not method.called
        updated = chat(client, path, "我的预约现在怎么样？")
        assert updated["booking"]["status"] == "ACCEPTED" and method.call_count == 1
        assert "已接受" in updated["messages"][-1]["text"]
        new = chat(client, start(client), "查一下我的预约")
        assert "已接受" in new["messages"][-1]["text"] and not new["booking"]
        other = chat(client, start(client, "乙"), "我约上了吗")
        assert "没有已提交" in other["messages"][-1]["text"]
        method.side_effect = TimeoutError()
        failed = chat(client, start(client, "甲"), "查一下我的预约")
        assert "无法核验" in failed["messages"][-1]["text"]
        assert "calendar_unavailable" in failed["lastRun"]["degraded"]


def test_replayed_message_has_distinct_sequence_namespace(tmp_path):
    with TestClient(create_app(tmp_path / "once.sqlite3")) as client:
        path = start(client)
        body = request_body("滨江区整租")

        def events():
            response = client.post(path + "/runs", json=body).raise_for_status()
            return [
                json.loads(line[6:])
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]

        before, after = events(), events()
        assert len(after) == 1 and after[0]["type"] == "completed"
        assert before[0]["runId"] != after[0]["runId"]
        assert before[-1]["view"] == after[0]["view"]


def test_no_id_substring_or_extra_booking_in_trace(tmp_path):
    with TestClient(create_app(tmp_path / "trace.sqlite3", clock=lambda: NOW)) as client:
        path = start(client)
        draft = preview(client, path)["draft"]
        answer = chat(client, path, "为什么推荐 U10299？")["messages"][-1]
        assert "当前展示中没有" in answer["text"]
        response = decide(client, draft)
        assert response.status_code == 200
        text = (tmp_path / "booking-traces.jsonl").read_text("utf8")
        for key in ("requestId", "operationId", "confirmationToken", "name", "slot"):
            assert str(draft[key]) not in text
        last = json.loads(text.splitlines()[-1])
        assert last["runId"] == response.headers["x-run-id"]
        assert [s["name"] for s in last["steps"]] == [
            "确认申请",
            "复核房源与预约条件",
            "按请求号查单",
            "恢复确认流程并提交模拟申请",
        ]
