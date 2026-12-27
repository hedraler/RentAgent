"""Multi-turn card binding against the isolated platform and verifier fixtures."""

import json

import pytest

from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural
from tests.test_model_tools import context


def turn(r, text, answer, *, refs=(), ids=(), **tools):
    r.p.script.set(**tools)
    r.output = [answer]
    r.votes = ["S"]
    payload = {**r.turn(text), "cardRefs": list(refs), "displayedIds": list(ids)}
    msg = completed(send(r.p, payload))
    assert msg["responseMode"] == "model" and msg["text"] == answer
    assert not r.p.platform.posts
    return msg


def search(r):
    return turn(
        r,
        "杭州找房，按月租排序",
        "可以先看看这三套。",
        search=("search_homes", {"city": "杭州", "order": "rent"}),
    )


def references(msg, *positions):
    return [{"messageId": msg["id"], "unitId": msg["unitIds"][i - 1]} for i in positions]


def inspect(position, feature):
    return "inspect_home", {"position": position, "features": [feature]}


def trip(scope, **fields):
    return "resolve_destination", {"scope": scope, "consent": True, **fields}


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(("positions", "expected"), [([2, 3], 1), ([3, 2], 2)])
def test_selection_uses_the_next_turns_actual_comparison_order(
    flowing, legacy, positions, expected
):
    r = flowing
    first = search(r)
    pair = turn(
        r, "比较这两套", "两套月租不同。", advisor=("compare_homes", {"positions": positions})
    )
    target = first["units"][1]
    selection = {"ids": [target["unitId"]]} if legacy else {"refs": references(first, 2)}
    turn(r, "这套的月租呢", "3150元。", **selection, advisor=inspect(1, "rent"))
    position = context(r.p)["lastPosition"]
    assert position == expected and pair["comparisonIds"][position - 1] == target["unitId"]
    turn(r, "那它的面积呢", "48㎡。", advisor=inspect(position, "area"))
    sent = json.loads(r.p.script.frames[1][2]["messages"][1]["content"])
    assert sent["最近核对的单套序号"] == expected
    assert r.writers[-1]["可租房源核验"] == {("第一套", "第二套")[expected - 1]: {"面积㎡": "48"}}


@pytest.mark.parametrize(
    "request_tools",
    [
        {"advisor": inspect(1, "area")},
        {"booking": ("read_window", {"position": 1})},
        {"advisor": ("compare_homes", {"positions": [1, 2]})},
        {
            "route": trip(
                "one", position=1, name="合成馆", day="tomorrow", departure="08:00", metro=False
            )
        },
    ],
)
def test_detached_card_requires_a_new_selection_before_an_ordinal_read(
    flowing, maps, request_tools
):
    r = flowing
    old = search(r)
    page = turn(r, "换一批", "再看看这几套。", search=("next_batch", {}))
    assert set(page["unitIds"]).isdisjoint(old["unitIds"])
    turn(r, "这套的月租呢", "3150元。", refs=references(old, 2), advisor=inspect(1, "rent"))
    assert "lastPosition" not in context(r.p)
    turn(r, "那它呢", "请重新点选房源。", **request_tools)
    assert r.writers[-1]["任务结果"]["待澄清"] == "房源指代"
    assert not maps.calls and "可租房源核验" not in r.writers[-1]
    assert not [a for a in r.p.get()["lastRun"]["agents"] if a["kind"] == "tool"]
    assert context(r.p)["outsideFocus"]["unitId"] == old["unitIds"][1]
    turn(r, "查这套月租", "3300元。", refs=references(page, 1), advisor=inspect(1, "rent"))
    assert context(r.p)["lastPosition"] == 1 and "outsideFocus" not in context(r.p)


def pending_pair(r):
    old = search(r)
    page = turn(r, "换一批", "再看看这几套。", search=("next_batch", {}))
    turn(
        r,
        "比较这两套到合成馆的公共交通",
        "希望哪天几点出发？",
        refs=references(old, 2, 3),
        advisor=("compare_homes", {"positions": [1, 2]}),
        route=trip("pair", name="合成馆", metro=False),
    )
    assert len(context(r.p)["pendingRoute"]["pairRefs"]) == 2
    return old, page


@pytest.mark.parametrize("replace", [False, True])
def test_resumed_pair_has_one_scope_for_route_advisor_and_writer(flowing, maps, replace):
    r = flowing
    old, page = pending_pair(r)
    expected = page["unitIds"][:2] if replace else old["unitIds"][1:3]
    msg = turn(
        r,
        "比较这两套，明天早上八点出发",
        "第一套的月租更低。",
        ids=expected if replace else (),
        advisor=("compare_homes", {"positions": [1, 2]}),
        route=trip("pair", day="tomorrow", departure="08:00"),
    )
    assert msg["comparisonIds"] == expected and len(maps.calls) == 1
    assert [str(o["unitId"]) for o in maps.calls[0]["origins"]] == expected
    evidence = r.writers[-1]
    assert list(evidence["可租房源核验"]) == ["第一套", "第二套"]
    assert evidence["可租房源核验"]["第一套"]["月租元"] == ("3300" if replace else "3150")
    assert list(evidence["通勤核验"]["状态"]) == ["第一套", "第二套"]
    assert "pendingRoute" not in context(r.p)
    assert [u["unitId"] for u in r.p.get()["units"][:3]] == page["unitIds"]
    assert not {"referenceScope", "priorFocus", "outsideFocus"}.intersection(r.p.get())
    assert "SYNTHPOI" not in str(evidence) and "unitId" not in str(evidence)


def test_changed_historical_pair_fails_before_estimate_or_publication(flowing, maps):
    r = flowing
    pending_pair(r)
    before, writers = r.p.get(), len(r.writers)
    r.p.platform.units[1]["revision"] += 1
    r.p.script.set(
        advisor=("compare_homes", {"positions": [1, 2]}),
        route=trip("pair", day="tomorrow", departure="08:00"),
    )
    events = send(r.p, r.turn("明早八点出发"))
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 409
    assert not maps.calls and len(r.writers) == writers and r.p.get() == before
    assert not any(e["type"] in {"preview", "answer_delta", "commute"} for e in events)


def test_original_single_trip_can_be_rechecked_without_a_list_ordinal(flowing, maps):
    r = flowing
    old = search(r)
    turn(r, "换一批", "再看看这几套。", search=("next_batch", {}))
    turn(
        r,
        "这套到合成馆，明早八点坐公交怎么走",
        "行程见下方卡片。",
        refs=references(old, 2),
        route=trip(
            "one", position=1, name="合成馆", day="tomorrow", departure="08:00", metro=False
        ),
    )
    turn(r, "尽量少换乘", "已重新估算。", route=trip("one", position=0, strategy="changes"))
    assert [c["origins"][0]["unitId"] for c in maps.calls] == [12, 12]
    assert maps.calls[-1]["strategy"] == "changes" and "lastPosition" not in context(r.p)


def test_card_from_another_session_never_reaches_planning(flowing):
    r = flowing
    old = search(r)
    from backend.app import PREFIX

    session = r.p.client.post(PREFIX + "/sessions", json={}).raise_for_status().json()
    calls = len(r.p.script.frames)
    other = PREFIX + "/sessions/" + session["sessionId"]
    payload = {
        **r.turn("看这套"),
        "version": session["version"],
        "listVersion": session["listVersion"],
        "cardRefs": references(old, 2),
    }
    assert r.p.client.post(other + "/runs", json=payload).status_code == 409
    assert r.p.client.get(other).raise_for_status().json() == session
    assert len(r.p.script.frames) == calls


def start_single_route(r):
    first = search(r)
    turn(
        r,
        "第二套到合成馆，明天八点坐公共交通。",
        "行程见下方卡片。",
        route=trip(
            "one", position=2, name="合成馆", day="tomorrow", departure="08:00", metro=False
        ),
    )
    return first


def plan_context(r):
    request = r.p.script.frames[0][2]["messages"][1]["content"]
    data = json.loads(request)
    return data, data["先前背景（全部已处理，仅供指代和省略使用）"]


@pytest.mark.parametrize("line", ["尽量少换乘", "中途，能少倒几次车就更好了。", "再算一算？"])
def test_active_trip_projects_only_committed_scope_and_allows_a_patch(flowing, maps, line):
    r = flowing
    start_single_route(r)
    turn(r, line, "已重新估算。", route=trip("one", position=0, strategy="changes"))
    data, prior = plan_context(r)
    assert prior["通勤"]["单套行程序号"] == 2
    assert prior["通勤"]["上一轮为单套行程"] is True
    assert prior["近期对话（仅用于承接，旧条件以当前状态为准）"][-1] == ["已处理", "单套行程"]
    assert "route" in data["辨别目标"]
    for private in ("合成线路", "乙站", "SYNTHPOI", "unitId", "行程见下方卡片", "publicPlaceId"):
        assert private not in str(data)
    assert len(maps.calls) == 2
    assert maps.calls[1] == {**maps.calls[0], "strategy": "changes"}
    trip_evidence = r.writers[-1]["通勤核验"]
    assert trip_evidence["同套查询条件变更"] == ["查询策略"]
    assert trip_evidence["策略"] == "少换乘" and trip_evidence["可核实换乘变化"] is False
    assert r.p.get()["listVersion"] == 1 and context(r.p)["lastPosition"] == 2


@pytest.mark.parametrize("choice", ["search", "advisor", "directions", "combined", "decline"])
def test_same_follow_up_can_change_subject_without_reapplying_route_authority(
    flowing, maps, choice
):
    r = flowing
    first = start_single_route(r)
    line = "换个角度，再看看"
    if choice == "search":
        turn(r, line, "再看看这几套。", search=("search_homes", {"budget": 3450}))
        assert r.p.get()["listVersion"] == 2 and r.p.get()["filters"]["budget"] == 3450
        assert "commute" not in context(r.p)
    elif choice == "advisor":
        turn(r, line, "3080元。", advisor=inspect(1, "rent"))
        assert context(r.p)["lastPosition"] == 1
        turn(r, "现在呢", "39㎡。", advisor=inspect(1, "area"))
        _, prior = plan_context(r)
        assert prior["最近核对的单套序号"] == 1
        assert prior["通勤"]["单套行程序号"] == 2
        assert prior["通勤"]["上一轮为单套行程"] is False
    elif choice == "directions":
        turn(r, line, "已重新估算。", route=trip("one", position=0, departure="09:30"))
        assert maps.calls[1] == {**maps.calls[0], "departure": "09:30"}
        assert r.writers[-1]["通勤核验"]["同套查询条件变更"] == ["出发时刻"]
    elif choice == "combined":
        turn(
            r,
            line,
            "请核对通勤结果。",
            search=("search_homes", {"budget": 3450}),
            route=trip("results", limit=5400),
        )
        assert r.p.get()["listVersion"] == 2 and len(maps.calls[1]["origins"]) > 1
        assert not context(r.p)["commute"].get("focus")
    else:
        turn(r, line, "3150元。", maps="declined", advisor=inspect(2, "rent"))
        assert "commute" not in context(r.p)
        turn(r, "继续", "48㎡。", advisor=inspect(2, "area"))
        _, prior = plan_context(r)
        assert "通勤" not in prior
    assert len(maps.calls) == (2 if choice in {"directions", "combined"} else 1)
    assert str(maps.calls[0]["origins"][0]["unitId"]) == first["unitIds"][1]


def test_history_route_boundary_carries_no_route_or_authorization():
    from backend.agents.dialogue import recent

    def marker(**kwargs):
        return {"role": "assistant", "responseMode": "model", "text": "机密", **kwargs}

    history = recent(
        {
            "messages": [
                marker(commute={"name": "机密"}, units=[{"unitId": "机密"}]),
                marker(commute={"name": "机密"}, comparison=[{"name": "机密"}]),
                marker(routeCard={"name": "机密"}, commute={"name": "机密"}),
                marker(visit={"address": "机密"}),
            ]
        }
    )
    assert history == [["已处理", "通勤筛选"], ["已处理", "行程比较"], ["已处理", "单套行程"]]
    assert "机密" not in str(history)


def test_destination_change_is_described_without_sending_either_place_to_the_writer(flowing, maps):
    r = flowing
    start_single_route(r)
    assert "同套查询条件变更" not in r.writers[-1]["通勤核验"]
    turn(r, "改到合成公园", "已重新估算。", route=trip("one", position=0, name="合成公园"))
    info = r.writers[-1]
    assert info["通勤核验"]["同套查询条件变更"] == ["公共目的地"]
    assert not any(x in str(info) for x in ("合成公园", "合成馆", "乙站", "SYNTHPOI"))
    turn(r, "换第三套，九点走", "已重新估算。", route=trip("one", position=3, departure="09:00"))
    assert "同套查询条件变更" not in r.writers[-1]["通勤核验"]
    assert len(maps.calls) == 3


def test_first_batch_is_known_by_identity_and_order_not_the_tenants_words(flowing):
    r = flowing
    page = search(r)
    line = "回头再看最开始那两套"
    for order, initial in [([2, 1], True), ([1, 2], False)]:
        turn(r, line, "两套月租不同。", advisor=("compare_homes", {"positions": order}))
        _, prior = plan_context(r)
        assert prior["首批序号仍对应当前列表"] is initial
        advisor = json.loads(r.p.script.frames[1][2]["messages"][1]["content"])
        assert advisor["首批序号仍对应当前列表"] is initial
        assert page["id"] not in str(prior) and "unitId" not in str(prior)
    turn(r, "换一批", "再看看这几套。", search=("next_batch", {}))
    turn(r, line, "请点选要核对的房源。", jobs=["clarify"], missing="reference")
    assert plan_context(r)[1]["首批序号仍对应当前列表"] is False


@pytest.mark.parametrize("line", ["它有多大？", "第一套面积呢", "再看一眼", "订单！地图？"])
@pytest.mark.parametrize("vote", [1, 2, None])
def test_switching_the_last_single_card_requires_matching_model_decisions(
    flowing, monkeypatch, line, vote
):
    from backend import cloud
    from tests.model_fixtures import call

    r = flowing
    start = search(r)
    turn(r, "点的这套月租多少？", "3150元。", refs=references(start, 2), advisor=inspect(1, "rent"))
    assert context(r.p)["lastPosition"] == 2
    observed = []
    upstream = cloud._request

    async def choose(url, payload, kind, **kwargs):
        if "inspect_home" in {t["function"]["name"] for t in payload.get("tools", [])}:
            observed.append(json.loads(payload["messages"][1]["content"]))
            if len(observed) == 2:
                return (
                    call(*inspect(vote, "area")) if vote else call("ask", {"missing": "reference"})
                )
        return await upstream(url, payload, kind, **kwargs)

    monkeypatch.setattr(cloud, "_request", choose)
    r.p.platform.paths.clear()
    turn(r, line, "39㎡。" if vote == 1 else "请点选要看的房源。", advisor=inspect(1, "area"))
    assert len(observed) == 2
    assert all(data["最近核对的单套序号"] == 2 for data in observed)
    assert all(data["本轮"] == observed[0]["本轮"] for data in observed)
    assert "上次已展示的数字（仅参考，稍后复核）" not in observed[1]
    tools = [a["name"] for a in r.p.get()["lastRun"]["agents"] if a["kind"] == "tool"]
    if vote == 1:
        assert tools == ["inspect_home"] and context(r.p)["lastPosition"] == 1
    else:
        assert not tools and context(r.p)["lastPosition"] == 2
        assert set(r.p.platform.paths) == {"/api/me"}
        assert r.writers[-1]["任务结果"]["待澄清"] == "房源指代"
        assert "可租房源核验" not in r.writers[-1]


def test_verified_prior_position_or_new_click_does_not_trigger_an_extra_vote(flowing):
    r = flowing
    first = search(r)
    turn(r, "第二套呢", "3150元。", advisor=inspect(2, "rent"))
    turn(r, "它有多大？", "48㎡。", advisor=inspect(2, "area"))
    assert [f[0] for f in r.p.script.frames] == ["supervisor", "advisor"]
    turn(r, "这套呢？", "39㎡。", refs=references(first, 1), advisor=inspect(1, "area"))
    assert [f[0] for f in r.p.script.frames] == ["supervisor", "advisor"]
