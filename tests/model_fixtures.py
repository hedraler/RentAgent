"""Function-call recordings for isolated ASGI/SQLite tests. No message classifiers."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import cloud
from backend.agents.model import choices
from backend.app import create_app
from backend.enjoy import BASE
from tests.test_enjoyrent import Platform, Rig, published


def call(name, args=None):
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "call_test",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args or {})},
                        }
                    ]
                }
            }
        ]
    }


class Replay:
    """The test supplies each role's decision before a turn. No access to message text."""

    def __init__(self):
        self.fault = None
        self.frames = []
        self.set()

    def set(
        self,
        *,
        jobs=None,
        maps=None,
        review="finish",
        follow="estimate_commute",
        basis="balanced",
        missing="conditions",
        **tools,
    ):
        self.frames.clear()
        self.tools = tools
        roles = jobs or list(tools)
        self.plan = dict(jobs=roles, maps=maps or ("requested" if "route" in roles else "unused"))
        if roles == ["clarify"]:
            self.plan.update(missing=missing)
        self.review = review
        self.follow = follow
        self.basis = basis

    async def request(self, url, payload, kind, **kwargs):
        cloud._validate(url, payload, kind)
        menu = {t["function"]["name"] for t in payload["tools"]}
        if menu == {"verify_notes"}:
            self.frames.append(("supervisor", menu, payload))
            return call(
                "verify_notes", {k: self.plan.get(k, "") for k in ("lifestyle", "priority")}
            )
        messages = payload["messages"]
        role = messages[0]["content"].split("站内")[1].split("。")[0]
        prev = messages[2]["tool_calls"][0]["function"]["name"] if len(messages) == 4 else None
        assert choices(role, prev) == menu
        self.frames.append((role, menu, payload))
        if role == "supervisor":
            if self.fault == "timeout":
                raise TimeoutError
            if self.fault == "bad":
                return call("create_booking", dict(confirmed=True))
            if "delivery" in payload["tools"][0]["function"]["parameters"].get("required", []):
                # Fixed streaming decisions for replay scripts. The raw call()
                # helper deliberately preserves malformed frames for decoder tests.
                fields = dict(delivery="message", sessionUpdate="keep", areaLimits=[])
                return call("plan", {**fields, **self.plan})
            return call("plan", self.plan)
        if prev == "resolve_destination":
            return call(self.follow)
        if prev == "compare_homes":
            return call("advise", {"basis": self.basis})
        if prev:
            return call("review", {"decision": self.review})
        answer = self.tools[role]
        if isinstance(answer, Exception):
            raise answer
        if answer[0] == "compare_homes" and any(
            "goal" in t["function"]["parameters"].get("required", []) for t in payload["tools"]
        ):
            # Fixed model output for older scripts, independent of tenant text.
            # Malformed provider responses are exercised directly through decode().
            fields = dict(exclusive="none", siteAdvice=False, goal="facts", weigh="other")
            return call(answer[0], {**fields, **answer[1]})
        return call(*answer)


@pytest.fixture
def tenant(tmp_path, monkeypatch):
    for k, v in dict(
        RENT_SOURCE="enjoyrent",
        RENT_AGENT_SUBJECTS="1",
        RENT_AGENT_COMMUTE="1",
        RENT_AGENT_FLOW="supervised",
        RENT_CHAT_MODEL="qwen-plus",
        ENJOY_RENT_URL="http://127.0.0.1:18088",
    ).items():
        monkeypatch.setenv(k, v)
    server = Platform()
    server.units = [
        published(11, 308000, "一号庭院", area=39, description="内院安静。"),
        published(12, 315000, "二号庭院", area=48),
        published(13, 321000, "三号庭院"),
        published(14, 330000, "四号庭院"),
        published(15, 331000, "五号庭院"),
        published(16, 333000, "六号庭院"),
    ]
    script = Replay()
    monkeypatch.setattr(cloud, "_request", script.request)
    db = tmp_path / "fixture.sqlite3"
    # Resolve at request time so a per-test transport extension (transit,
    # outages, etc.) cannot depend on pytest's same-scope fixture order.
    app = create_app(
        db, platform_transport=httpx.MockTransport(lambda request: server.respond(request))
    )
    with TestClient(app) as c:
        rig = Rig(c, server)
        rig.db = db
        rig.script = script
        rig.app = app
        yield rig


def body(view, text):
    return dict(
        text=text,
        version=view["version"],
        listVersion=view["listVersion"],
        clientMessageId=str(uuid4()),
    )


def send(p, kwargs):
    r = p.client.post(p.path + "/runs", json=kwargs).raise_for_status()
    return [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]


class Transit:
    def __init__(self):
        self.calls = []
        self.status = "UNIQUE"
        self.fault = ""
        self.missing = set()
        self.seconds = {11: 1680, 12: 1800, 13: 1801}
        self.bus = set()

    def respond(self, p, request):
        path = request.url.path
        if path == BASE + "/units/check":
            rows = self.original(p, request).json()["data"]
            for r in rows:
                if (u := r["unit"]) and u["unitId"] not in self.missing:
                    r["publicPlaceId"] = f"hz-{u['propertyId']}-v{u['revision']}"
            return httpx.Response(200, json={"code": 0, "data": rows})
        if path == BASE + "/destinations/resolve":
            q = json.loads(request.content)
            if self.fault == "forbidden":
                return httpx.Response(403)
            choices = [dict(name=q["name"], district="上城区", id="SYNTHPOI11")]
            if self.status == "AMBIGUOUS":
                choices.append(dict(name=q["name"], district="西湖区", id="SYNTHPOI12"))
                if q["district"]:
                    # Return the district the tenant actually selected. A
                    # separate fixture deliberately contradicts that selection.
                    district = "上城区" if self.fault == "district_mismatch" else q["district"]
                    choices = [c for c in choices if c["district"] == district]
                    if not choices:
                        return httpx.Response(
                            200, json={"code": 0, "data": {"status": "UNKNOWN", "choices": []}}
                        )
            data = dict(status="AMBIGUOUS" if len(choices) > 1 else "UNIQUE", choices=choices)
            return httpx.Response(200, json={"code": 0, "data": data})
        if path == BASE + "/commutes/estimate":
            q = json.loads(request.content)
            self.calls.append(q)
            if self.fault == "timeout":
                raise httpx.ReadTimeout("synthetic")
            items = []
            for o in q["origins"]:
                uid = o["unitId"]
                route = dict(
                    seconds=self.seconds.get(uid, 1980),
                    meters=350,
                    transfers=1,
                    legs=[
                        dict(mode="walk", seconds=90, meters=120),
                        dict(
                            mode="bus" if uid in self.bus else "metro",
                            line=f"合成线路{uid}",
                            board=f"起点{uid}",
                            alight="乙站",
                            seconds=600,
                            direction="西",
                            stops=4,
                        ),
                        dict(
                            mode="bus",
                            line="测试接驳",
                            board="乙站",
                            alight="终点",
                            seconds=410,
                            stops=2,
                        ),
                    ],
                )
                if self.fault == "corrupt":
                    route["rawLocation"] = "INVALID"
                items.append(dict(unitId=uid, revision=o["revision"], route=route, status="OK"))
            if self.fault == "swapped":
                items.reverse()
            if self.fault == "rebind":
                items[0]["revision"] += 1
            data = dict(checkedAt=datetime.now(UTC).isoformat(), items=items)
            return httpx.Response(200, json={"code": 0, "data": data})
        return self.original(p, request)


@pytest.fixture
def maps(monkeypatch):
    m = Transit()
    m.original = Platform.respond
    monkeypatch.setattr(Platform, "respond", lambda platform, r: m.respond(platform, r))
    return m


# Existing platform contracts refer to the same isolated tenant fixture as pilot.
pilot = tenant
