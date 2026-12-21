"""FastAPI boundary tests with a request-local HTTP transport and a disposable database.

The live MySQL/Spring/Edge run is in enjoy-rent/frontend-user/e2e/agent-live.mjs.
Here timeouts, crossed identities and malformed RPC payloads are deterministic.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import contracts
from backend.app import PREFIX, create_app
from backend.catalog import SHANGHAI
from backend.enjoy import BASE, platform_url
from backend.storage import DemoStore


def published(uid, price, name, district="滨江区", *, city="杭州", room=None, **extra):
    return {
        "propertyId": 20 if room else uid,
        "unitId": uid,
        "revision": 3,
        "title": name + " · 南向一居",
        "unitName": room or "整套",
        "community": name,
        "city": city,
        "district": district,
        "rentalMode": "ROOM" if room else "WHOLE",
        "monthlyRentFen": price,
        "area": 35.5,
        "facing": "南",
        "description": "阳台朝南，厨房有门。",
        "bath": None,
        "photoFileId": None,
        **extra,
    }


class Platform:
    """Records operations only, never request headers in the fake history."""

    def __init__(self):
        self.units = [
            published(11, 330055, "西桥"),
            published(12, 240050, "东桥", bath=True),
            published(13, 280000, "北桥"),
            published(14, 218000, "平江", "吴中区", city="苏州"),
            published(21, 155000, "花溪", "余杭区", room="东卧", bath=True),
            published(22, 120000, "花溪", "余杭区", room="西卧", bath=False),
        ]
        self.status = {}
        self.posts = []
        self.created = {}
        self.failure = ""
        self.now = datetime.now(SHANGHAI).replace(second=0, microsecond=0)
        self.slot = (self.now + timedelta(days=2)).isoformat()
        self.terms = {
            "earliest": (self.now + timedelta(minutes=16)).isoformat(),
            "latest": (self.now + timedelta(days=60)).isoformat(),
            "feeFen": 5000,
            "feeNote": "提交时不扣款，房东接受后再支付。",
        }
        self.paths = []

    def respond(self, request):
        who = {"Bearer local-one": 1, "Bearer local-two": 2}.get(
            request.headers.get("authorization")
        )
        path = request.url.path
        assert request.url.host == "127.0.0.1"
        self.paths.append(path)
        if not who:
            return httpx.Response(401)
        body = json.loads(request.content) if request.content else None
        if path == "/api/me":
            data = {"id": who, "roles": ["USER"]}
        elif path == BASE + "/inventory":
            if self.failure == "inventory":
                return httpx.Response(503)
            rows = [u for u in self.units if u["unitId"] > int(request.url.params["after"])]
            data = {"items": rows[:2], "next": rows[1]["unitId"] if len(rows) > 2 else None}
        elif path == BASE + "/units/check":
            data = []
            for uid in body:
                item = next(u for u in self.units if u["unitId"] == uid)
                state = self.status.get(uid, "AVAILABLE")
                data.append(
                    {
                        "unitId": uid,
                        "availability": state,
                        "unit": item if state == "AVAILABLE" else None,
                    }
                )
            if self.failure == "wrong-order":
                data.reverse()
        elif path in (BASE + "/window", BASE + "/preview"):
            data = self.terms
        elif path == BASE + "/bookings":
            assert request.method == "POST" and body["confirmed"] is True
            assert body["feeFen"] == self.terms["feeFen"]
            selected = body["selection"]
            assert selected["revision"] == 3
            rid = body["requestId"]
            self.posts.append(rid)
            if self.failure == "auth":
                return httpx.Response(401)
            if self.failure == "before":
                raise httpx.ReadTimeout("no delivery")
            if self.failure == "price":
                return httpx.Response(409, json={"message": "房源已调价"})
            data = self.created.setdefault(
                (who, rid),
                {
                    "id": 500 + len(self.created),
                    "requestId": rid,
                    "status": "REQUESTED",
                    **{k: selected[k] for k in ("propertyId", "unitId", "startsAt")},
                },
            )
            if self.failure == "after":
                raise httpx.ReadTimeout("lost response")
            if self.failure == "untrusted":
                data = {**data, "simulated": True}
        elif path.startswith(BASE + "/bookings/"):
            if self.failure == "lookup":
                return httpx.Response(503)
            data = self.created.get((who, path.rsplit("/", 1)[-1]))
        else:
            raise AssertionError(path)
        return httpx.Response(200, json={"code": 0, "message": "ok", "data": data})


class Rig:
    def __init__(self, c, platform):
        self.client = c
        self.platform = platform
        self.client.headers.update(
            {"authorization": "Bearer local-one", "x-rent-source": "enjoyrent"}
        )
        self.other = {"authorization": "Bearer local-two"}
        self.sid = c.post(PREFIX + "/sessions", json={}).raise_for_status().json()["sessionId"]
        self.path = PREFIX + "/sessions/" + self.sid

    def get(self):
        return self.client.get(self.path).raise_for_status().json()

    def run(self, text, refs=(), *, success=True):
        current = self.get()
        body = {
            "text": text,
            "version": current["version"],
            "listVersion": current["listVersion"],
            "clientMessageId": str(uuid4()),
            "cardRefs": list(refs),
        }
        stream = self.client.post(self.path + "/runs", json=body).raise_for_status()
        events = [json.loads(s[6:]) for s in stream.text.splitlines() if s.startswith("data: ")]
        last = events[-1]
        if not success:
            assert last["type"] == "failed"
            return last["message"]
        assert last["type"] == "completed", last.get("message")
        view = last["view"]
        contracts.SessionView.model_validate(view)
        return view

    def draft(self):
        search = self.run("杭州滨江整租，月租 4000 以内")
        result = search["messages"][-1]
        ref = {"messageId": result["id"], "unitId": result["unitIds"][0]}
        choose = self.run("预约看房", [ref])
        reply = choose["messages"][-1]
        window = self.client.get(
            self.path + "/slots/" + ref["unitId"], params={"messageId": reply["id"]}
        )
        assert contracts.Window.model_validate(window.raise_for_status().json()).simulated is False
        body = {
            "messageId": reply["id"],
            "unitId": ref["unitId"],
            "slot": self.platform.slot,
            "version": choose["version"],
        }
        response = self.client.post(self.path + "/drafts", json=body)
        view = response.raise_for_status().json()
        contracts.SessionView.model_validate(view)
        return view["draft"]

    def confirm(self, d, headers=None):
        return self.client.post(
            PREFIX + "/booking-drafts/" + d["draftId"] + "/confirm",
            headers=headers,
            json={k: d[k] for k in ("confirmationToken", "draftVersion")},
        )

    def op(self, d, headers=None):
        return self.client.get(PREFIX + "/booking-operations/" + d["operationId"], headers=headers)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("RENT_SOURCE", "enjoyrent")
    monkeypatch.setenv("ENJOY_RENT_URL", "http://127.0.0.1:18088")
    server = Platform()
    app = create_app(
        tmp_path / "local.sqlite3", platform_transport=httpx.MockTransport(server.respond)
    )
    with TestClient(app) as c:
        yield Rig(c, server)
    for f in tmp_path.iterdir():
        if f.is_file():
            assert b"Bearer local-" not in f.read_bytes()


def test_authenticated_endpoints_and_no_cross_tenant_access(rig):
    c = rig.client
    assert c.get(PREFIX + "/health").json()["mode"] == "enjoyrent"
    assert c.get(rig.path, headers={"authorization": ""}).status_code == 401
    assert c.get(rig.path, headers={"x-rent-source": "demo"}).status_code == 503
    assert c.post(PREFIX + "/profiles/activate", json={"profile": "甲"}).status_code == 403
    assert c.post(PREFIX + "/sessions", json={"profile": "乙"}).status_code == 403
    assert c.post(PREFIX + "/sessions", json={"owner": "another"}).status_code == 422
    d = rig.draft()
    assert c.get(rig.path, headers=rig.other).status_code == 404
    assert c.get(PREFIX + "/preferences?sessionId=" + rig.sid, headers=rig.other).status_code == 404
    assert not c.get(PREFIX + "/sessions", headers=rig.other).json()["items"]
    assert rig.confirm(d, rig.other).status_code == 404
    assert rig.op(d, rig.other).status_code == 404
    assert not rig.platform.posts


def test_ordered_cards_survive_changes_search_and_compare_and_are_private(rig):
    c = rig.client
    assert not c.get(PREFIX + "/sessions").json()["items"]
    one = rig.run("杭州滨江整租，预算 4000，租金从低到高")
    original = one["messages"][-1]
    assert original["unitIds"] == ["12", "13", "11"]
    assert original["units"][0]["monthlyRentFen"] == 240050
    assert original["units"][0]["petPolicy"] == "UNKNOWN"
    assert "东桥" in rig.run("第一套呢")["messages"][-1]["text"]
    pair = rig.run("比较后两套")["messages"][-1]
    assert pair["comparisonIds"] == ["13", "11"]
    assert "西桥" in rig.run("第二套呢")["messages"][-1]["text"]
    updated = rig.run("把预算降到3200")
    assert updated["messages"][1] == original
    assert updated["messages"][-1]["unitIds"] == ["12", "13"]
    page = c.get(PREFIX + "/sessions", params={"q": "西桥"}).json()
    contracts.History.model_validate(page)
    assert [r["sessionId"] for r in page["items"]] == [rig.sid]
    ref = {"messageId": original["id"], "unitId": "11"}
    assert c.post(rig.path + "/check", json=ref).json()["unitId"] == "11"
    wrong = {**ref, "messageId": updated["messages"][-1]["id"]}
    assert c.post(rig.path + "/check", json=wrong).status_code == 409
    assert rig.run("预约看房", [ref])["messages"][-1]["visit"]["unitId"] == "11"
    assert not rig.platform.posts


def test_city_switch_and_ambiguous_shared_rooms(rig):
    view = rig.run("杭州滨江区整租，月租 3000 元以内")
    assert view["filters"]["district"] == "滨江区"
    again = rig.run("换到苏州")
    assert again["filters"]["district"] is None
    assert again["filters"]["budget"] == 3000
    assert again["messages"][-1]["unitIds"] == ["14"]
    rooms = rig.run("重新找杭州余杭区分间")["messages"][-1]
    assert rooms["unitIds"] == ["22", "21"]
    ambiguous = rig.run("预约花溪")
    assert "visit" not in ambiguous["messages"][-1]
    assert "visit" not in rig.run("预约第一间花溪东卧")["messages"][-1]
    assert "visit" not in rig.run("预约花溪东卧，预算 2000 元")["messages"][-1]
    assert rig.run("预约花溪东卧")["messages"][-1]["visit"]["unitId"] == "21"
    assert rig.run("预约花溪 · 西卧")["messages"][-1]["visit"]["unitId"] == "22"
    assert "有独卫" in rig.run("花溪的东卧有独卫吗？")["messages"][-1]["text"]
    assert rig.run("重新帮我找带独卫的房间")["messages"][-1]["unitIds"] == ["21"]
    assert not rig.platform.posts


def test_listing_names_are_not_new_search_filters(rig):
    rig.platform.units[1]["title"] = "东桥 · 整租带阳台"
    rig.run("杭州滨江整租")
    assert rig.run("预约东桥 · 整租带阳台")["messages"][-1]["visit"]["unitId"] == "12"
    assert "visit" not in rig.run("预约东桥 · 整租带阳台，换成分间")["messages"][-1]


def test_more_results_keep_filters_recheck_and_do_not_repeat(rig):
    rig.platform.units.extend([published(31, 388899, "南桥"), published(32, 391200, "中桥")])
    first = rig.run("杭州滨江整租，月租4000元以内，按租金从低到高")
    assert first["messages"][-1]["unitIds"] == ["12", "13", "11"]
    assert "换一批" in first["messages"][-1]["after"]
    rig.platform.status[32] = "RENTED"
    second = rig.run("换一批")
    assert second["filters"] == first["filters"]
    assert second["messages"][:2] == first["messages"]
    assert second["messages"][-1]["unitIds"] == ["31"]
    assert "看过了" in rig.run("还有其他的吗？")["messages"][-1]["text"]
    assert "南桥" in rig.run("第一套呢")["messages"][-1]["text"]
    assert rig.run("把预算降到 3200")["messages"][-1]["unitIds"] == ["12", "13"]


def test_negative_facts_do_not_become_positive_evidence(rig):
    rig.platform.units[1]["description"] = "禁止养猫。临街不安静，没有阳台。"
    rig.platform.units[2]["description"] = "可养猫。朝向内院。"
    one = rig.run("杭州滨江整租，租金从低到高")["messages"][-1]["units"]
    assert one[0]["petPolicy"] == "NO_CATS" and one[1]["petPolicy"] == "CAT_ALLOWED"
    assert "禁止养猫" in rig.run("第一套能养猫吗？")["messages"][-1]["text"]
    assert "缺少阳台证据" in rig.run("第一套有阳台吗？")["messages"][-1]["text"]
    assert "没有可靠" in rig.run("第一套安静吗？")["messages"][-1]["text"]
    assert rig.run("我养猫，有哪些房源适合我？")["messages"][-1]["unitIds"] == ["13"]


def test_no_guessed_commute_or_demo_rules(rig):
    blocked = rig.run("杭州整租，到江陵路站地铁通勤不超过35分钟")
    assert not blocked["units"]
    assert "无法核验" in blocked["messages"][-1]["text"]
    updated = rig.run("取消通勤")
    assert updated["units"] and all(not u.get("minutes") for u in updated["units"])
    rule = rig.run("看房收费吗？")["messages"][-1]
    assert "50 元" in rule["text"] and rule["citations"][0]["scope"] == "enjoyrent"
    assert rig.client.get(PREFIX + "/rules/R01").status_code == 404
    assert not rig.platform.posts


@pytest.mark.parametrize("failure", ["inventory", "wrong-order", "malformed", "private"])
def test_no_sample_fallback_or_history_overwrite_on_provider_failure(rig, failure):
    original = rig.run("杭州整租")
    rig.platform.failure = failure
    if failure == "malformed":
        rig.platform.units[0]["monthlyRentFen"] = "210000"
    if failure == "private":
        rig.platform.units[0]["address"] = "unexpected private field"
    assert "暂时无法核验" in rig.run("杭州整租", success=False)
    assert rig.get()["messages"] == original["messages"]


@pytest.mark.parametrize(
    "status,note",
    [
        ("RENTED", "已出租"),
        ("OFFLINE", "已下架"),
        ("PRICE", "月租已调整"),
        ("VERSION", "资料已更新"),
    ],
)
def test_historical_actions_recheck_before_side_effects(rig, status, note):
    original = rig.run("杭州滨江整租")["messages"][-1]
    ref = {"messageId": original["id"], "unitId": "12"}
    if status == "PRICE":
        rig.platform.units[1]["monthlyRentFen"] += 12001
    elif status == "VERSION":
        rig.platform.units[1]["revision"] += 1
    else:
        rig.platform.status[12] = status
    refusal = rig.client.post(rig.path + "/check", json=ref)
    assert refusal.status_code == 409 and note in refusal.json()["detail"]
    assert note in rig.run("预约看房", [ref], success=False)
    assert rig.get()["messages"][-1] == original and not rig.platform.posts


def test_booking_is_bound_to_owner_preview_and_request_id(rig):
    draft = rig.draft()
    assert draft["feeFen"] == 5000 and draft["simulated"] is False
    assert draft["confirmationToken"] not in json.dumps(rig.get()["messages"])
    assert rig.confirm({**draft, "confirmationToken": "x" * 32}).status_code == 409
    assert rig.confirm({**draft, "draftVersion": 900}).status_code == 409
    assert contracts.Operation.model_validate(rig.op(draft).json()).status == "WAITING"
    assert not rig.platform.posts
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(rig.confirm, [draft] * 3))
    assert all(r.status_code in (200, 202) for r in results)
    assert rig.platform.posts == [draft["requestId"]]
    completed = rig.get()
    contracts.SessionView.model_validate(completed)
    assert completed["draft"] is None
    assert len([m for m in completed["messages"] if "receipt" in m]) == 1
    receipt = completed["messages"][-1]["receipt"]
    assert receipt["simulated"] is False
    path = rig.path + "/bookings/" + draft["requestId"]
    assert rig.client.get(path, headers=rig.other).status_code == 404
    rig.platform.created[1, draft["requestId"]]["status"] = "CANCELLED"
    assert rig.client.get(path).json()["status"] == "CANCELLED"
    assert rig.confirm(draft).json()["booking"]["status"] == "CANCELLED"
    check = rig.run("我的预约")
    assert check["messages"][-1]["receipt"]["status"] == "CANCELLED"
    assert check["messages"][-3]["receipt"] == receipt


@pytest.mark.parametrize("failure", ["after", "untrusted"])
def test_timeout_or_wrong_source_is_reconciled_without_second_write(rig, failure):
    d = rig.draft()
    rig.platform.failure = failure
    response = rig.confirm(d)
    assert response.status_code == 202
    assert response.json()["booking"] is None
    rig.platform.failure = "lookup"
    assert not rig.op(d).json()["retryable"]
    rig.platform.failure = ""
    assert rig.op(d).json()["booking"]["simulated"] is False
    assert rig.get()["booking"]["requestId"] == d["requestId"]
    assert rig.platform.posts == [d["requestId"]]


@pytest.mark.parametrize("failure", ["before", "auth"])
def test_retries_require_absent_read_and_explicit_action_with_the_same_id(rig, failure):
    d = rig.draft()
    rig.platform.failure = failure
    assert rig.confirm(d).status_code == (401 if failure == "auth" else 202)
    assert rig.get()["bookingOperation"]["status"] == "VERIFYING"
    rig.platform.failure = "lookup"
    assert not rig.op(d).json()["retryable"]
    assert rig.run("把预算降到 3000")["draft"]["draftId"] == d["draftId"]
    rig.platform.failure = ""
    assert rig.op(d).json()["retryable"] is True
    assert len(rig.platform.posts) == 1
    assert rig.confirm(d).json()["booking"]["requestId"] == d["requestId"]
    assert rig.platform.posts == [d["requestId"]] * 2 and len(rig.platform.created) == 1


def test_rejected_order_and_explicit_dismissal_remain_historical(rig):
    d = rig.draft()
    rig.platform.failure = "price"
    assert rig.confirm(d).status_code == 409
    rig.platform.failure = ""
    second = rig.draft()
    response = rig.client.post(
        PREFIX + "/booking-drafts/" + second["draftId"] + "/dismiss",
        json={k: second[k] for k in ("draftVersion", "confirmationToken")},
    )
    decisions = response.raise_for_status().json()["decisions"]
    assert decisions[d["draftId"]]["status"] == "REJECTED"
    assert decisions[second["draftId"]]["status"] == "DISMISSED"
    assert rig.confirm(second).status_code == 409
    assert not rig.platform.created


def test_legacy_text_history_is_indexed_once_without_truncation(tmp_path):
    store = DemoStore(tmp_path / "legacy.sqlite3")
    store.initialize()
    view = store.new("client", "甲")
    old = [{"role": "user" if i % 2 == 0 else "assistant", "text": f"正文 {i}"} for i in range(56)]
    with store.transaction() as db:
        db.execute(
            "UPDATE sessions SET state=? WHERE id=?",
            (json.dumps({**view, "messages": old}), view["sessionId"]),
        )
    store.initialize()
    store.initialize()
    assert len(store.history("client", "甲", "正文 55", 0, 10)["items"]) == 1
    assert not store.history("client", "乙", "正文", 0, 10)["items"]
    with store.transaction() as db:
        stored = store.read(db, "client", view["sessionId"])
        ids = [msg["id"] for msg in stored["messages"]]
        assert len(set(ids)) == len(old)
        assert [m["text"] for m in stored["messages"]] == [m["text"] for m in old]


@pytest.mark.parametrize(
    "url", ["http://example.org", "https://a@host", "https://host/data", "http://localhost?x=1"]
)
def test_rejects_unsafe_upstream_base_urls(monkeypatch, url):
    monkeypatch.setenv("ENJOY_RENT_URL", url)
    with pytest.raises(ValueError):
        platform_url()
