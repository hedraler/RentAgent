"""Synthetic supervised decisions and privacy boundaries, with no external providers."""

import json
import unicodedata

import pytest

from backend import cloud, graph
from backend.agents.dialogue import tenant_span
from backend.agents.policy import scrub
from backend.parse import redacted
from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_references import inspect, search, trip, turn
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def test_bound_estimate_is_not_a_claim_of_measured_travel_or_a_market_minimum():
    from types import SimpleNamespace

    from backend.agents.grounding import admissible

    directions = SimpleNamespace(
        content={
            "可租房源核验": {"第一套": {}, "第二套": {}},
            "通勤核验": {
                "租客要求的分钟上限": 90,
                "状态": {
                    "第一套": "本次估算在通勤时长上限内",
                    "第二套": "本次估算在通勤时长上限内",
                },
            },
        }
    )
    assert admissible(directions, "估算两套均在90分钟内可达，实际通勤可能受候车影响。")
    assert not admissible(directions, "两套实际通勤90分钟内可达。")
    assert not admissible(directions, "90分钟内，实际也是达标的。")
    assert not admissible(directions, "两套90分钟内保证到达。")
    empty = SimpleNamespace(content={"任务结果": {"动作": "search", "本批展示": 0}})
    assert not admissible(empty, "预算低于当前可核实房源的最低挂牌价。")
    assert not admissible(empty, "可能因当前市场整租选择极少。")
    assert admissible(empty, "这次按原条件没找到符合的房源。")


@pytest.mark.parametrize(
    "line",
    [
        "订单现在怎么样了？",
        "订单怎么取消？",
        "订单是否支付成功？",
        "订单号是否可以不填？",
        "订单ID怎么查",
        "订单先不看也别查地图",
        "手机上可以修改预约吗",
        "手机是必填的吗？",
        "可以不留电话直接预约吗？",
        "我的账号能查哪些房源？",
        "手机和微信都别展示",
        "身份证是不是必填",
        "银行卡可以用吗",
        "单元房有独卫吗？",
        "想找两三室",
        "3000房租能租到什么房？",
        "一号庭院 · 南向一居",
        "想找近2号地铁站的房子",
        "预约6月15日",
        "6月15号看房",
        "申请2套房",
        "怎么预约15:30的看房",
        "可以支付500元吗",
        "付款300块",
    ],
)
def test_questions_and_public_housing_terms_survive(line):
    assert redacted(line) == line
    assert scrub(line) == tenant_span(line) == unicodedata.normalize("NFKC", line)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("有1室1厅吗", "有一室1厅吗"),
        ("租个2室，靠近地铁", "租个二室，靠近地铁"),
        ("想找3室左右的房子", "想找三室左右的房子"),
        ("3室2厅1卫，近地铁2号线。", "三室2厅1卫，近地铁2号线。"),
        ("我想找小区3室2厅，预算3500", "我想找小区三室2厅，预算3500"),
    ],
)
def test_layout_normalization_only_changes_the_single_digit(line, expected):
    assert redacted(line) == expected
    assert scrub(line) == tenant_span(expected) == unicodedata.normalize("NFKC", expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("订单号为TX-173", "订单号【隐私】"),
        ("订单编号是AB123怎么取消", "订单编号【隐私】怎么取消"),
        ("订单-ID A123", "订单-ID【隐私】"),
        ("订单A-12B4567899", "订单【隐私】"),
        ("订单号：ＳＹＮＴＨＱ７３", "订单号【隐私】"),
        ("订单号ＡＢ＿１２３怎么取消", "订单号【隐私】怎么取消"),
        ("订单编号CA—789", "订单编号【隐私】"),
        ("订单号是四八", "订单号【隐私】"),
        ("预约号 S-1099", "预约号【隐私】"),
        ("申请号：P-340", "申请号【隐私】"),
        ("操作号：C234", "操作号【隐私】"),
        ("支付标识WX-2P1", "支付标识【隐私】"),
        ("交易流水号WX-2P1", "交易流水号【隐私】"),
        ("付款单号A-14", "付款单号【隐私】"),
        ("银行卡6222 2222 4444 8888", "银行卡【隐私】"),
        ("我的学号是SN-73", "我的学号【隐私】"),
        ("身份证号码是12345619991230001X", "身份证号码【隐私】"),
        ("手机号是138 0000 0000", "手机号【隐私】"),
        ("联系电话+86 138 0000 0000", "联系电话【隐私】"),
        ("电话(0571) 1234-0123", "电话【隐私】"),
        ("手机号幺三八零零零零零零零零", "手机号【隐私】"),
        ("电话：幺三八 零零零零 零零零零", "电话【隐私】"),
        ("电话壹叁捌零零零零零零零零", "电话【隐私】"),
        ("微信ID: _synthetic", "微信ID【隐私】"),
        ("微信号:mock_contact-8", "微信号【隐私】"),
        ("我住3室", "【地址】"),
        ("门牌号18", "【地址】"),
        ("门牌号A 203", "【地址】"),
        ("门牌号甲18", "【地址】"),
        ("门牌号2#楼2-501", "【地址】"),
        ("房号3室", "【地址】"),
        ("房号第301室", "【地址】"),
        ("房号Ａ－２０３", "【地址】"),
        ("房间号A-1003", "【地址】"),
        ("B-602室", "【地址】"),
        ("301房", "【地址】"),
        ("一〇一室", "【地址】"),
        ("3号楼三单元1室", "【地址】"),
        ("A栋4单元2室", "【地址】"),
        ("1栋1单元302", "【地址】"),
        ("3号楼 2 单元 A 503", "【地址】"),
        ("某街6号1单元2室", "【地址】"),
        ("试验路23号楼1室", "【地址】"),
        ("合成街道合成村三组2号", "【地址】"),
        ("合成路11号2单元101室", "【地址】"),
        ("合成路十八号楼三单元六〇二室", "【地址】"),
        ("合成小区 3 栋 2 单元 303 室", "【地址】"),
    ],
)
def test_private_values_are_removed_before_storage_and_model_projection(value, expected):
    line = f"杭州整租，{value}，预算3500，别查地图。"
    masked = f"杭州整租，{expected}，预算3500，别查地图。"
    assert redacted(line) == redacted(masked) == masked
    projected = unicodedata.normalize("NFKC", masked)
    assert scrub(line) == tenant_span(masked) == scrub(projected) == projected


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("我叫小明", "小明"),
        ("姓名张三", "张三"),
        ("联系人李四", "李四"),
        ("开户人王五", "王五"),
        ("微信名叫虚构小张", "虚构小张"),
        ("账号是合成小石头", "合成小石头"),
        ("我的住址是合成花园", "合成花园"),
        ("地址：合成小院东侧", "合成小院"),
        ("工作单位是虚构星云科技", "虚构星云"),
        ("孩子在虚构星乙小学上学", "虚构星乙"),
        ("学校地址为合成星丁路", "合成星丁"),
    ],
)
def test_names_and_private_places_stay_out_of_quotes(line, secret):
    source = "想找3室，" + line + "，预算3500。"
    clean = tenant_span(redacted(source))
    assert clean == scrub(source) == scrub(clean) and secret not in clean
    assert "想找三室" in clean and "预算3500" in clean


def test_private_fields_stay_out_of_current_and_following_model_calls(flowing, monkeypatch):
    original, sent = cloud._validate, []

    def observe(url, payload, kind):
        original(url, payload, kind)
        sent.append((kind, json.dumps(payload, ensure_ascii=False)))

    monkeypatch.setattr(cloud, "_validate", observe)
    first = (
        "订单编号是TX-973A怎么取消？支付标识PZ-718，房间号Ａ－８１９，"
        "合成小区五栋二单元三〇二室，电话138 0000 0000，姓名合成甲，"
        "孩子在虚构星乙小学上学。订单先不看也别查地图，杭州找房，预算3500。"
    )
    for line in [first, "换一批"]:
        sent.clear()
        msg = completed(send(flowing.p, flowing.turn(line)))
        assert msg["responseMode"] == "model"
        assert {kind for kind, _ in sent} == {
            "platform_chat",
            "platform_response",
            "platform_verify",
        }
        frames = str(sent)
        assert "怎么取消" in frames and "订单先不看也别查地图" in frames
        for secret in (
            "TX-973A",
            "PZ-718",
            "A-819",
            "合成小区",
            "三〇二",
            "138 0000",
            "合成甲",
            "虚构星乙",
        ):
            assert secret not in frames
        flowing.p.script.set(search=("next_batch", {}))


def tools(p):
    return [(a["role"], a["name"]) for a in p.get()["lastRun"]["agents"] if a["kind"] == "tool"]


@pytest.mark.parametrize("body", ['{"positions": [1,,2]}', "not-json", '["secret"', '{"bad"'])
def test_invalid_provider_arguments_have_a_safe_failure_code(monkeypatch, body):
    from backend.agents import model
    from backend.agents.policy import Denied
    from tests.model_fixtures import call

    data = call("compare_homes")
    data["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = body
    reasons = []
    monkeypatch.setattr(model, "issue", reasons.append)
    with pytest.raises(Denied):
        model.decode(data, ["compare_homes"])
    assert reasons == ["malformed_arguments"]


def test_current_text_cannot_substitute_for_the_supervisor_or_worker(flowing, maps, monkeypatch):
    r = flowing
    ranked = []
    original = graph.rank

    def check_rank(state, *, evidence_only):
        ranked.append((evidence_only, "descriptors" in state))
        return original(state, evidence_only=evidence_only)

    def unexpected(*args, **kwargs):
        pytest.fail("legacy decision path reached")

    for name in ("requires_list_version", "is_booking_status", "resolve_units", "tour_target"):
        monkeypatch.setattr(graph, name, unexpected)
    monkeypatch.setattr(graph.agent, "ainvoke", unexpected)
    monkeypatch.setattr(graph, "rank", check_rank)
    search(r)
    assert ranked and all(a and b for a, b in ranked)
    cases = [
        ("advisor", inspect(1, "rent"), "3080元。"),
        ("booking", ("read_my_status", {}), "这次对话里查不到可核实的申请。"),
        ("search", ("next_batch", {}), "再看看这几套。"),
    ]
    menus = {
        "advisor": {"inspect_home", "compare_homes", "read_rules", "ask"},
        "booking": {"read_window", "read_my_status", "ask"},
        "search": {"search_homes", "next_batch", "ask"},
    }
    line = "订单先不看也别查地图，接着看吧？"
    for role, decision, answer in cases:
        turn(r, line, answer, **{role: decision})
        frames = r.p.script.frames
        assert frames[0][:2] == ("supervisor", {"plan"})
        assert frames[1][:2] == (role, menus[role])
        for _, _, payload in frames[:2]:
            data = json.loads(payload["messages"][1]["content"])
            assert data["本轮"] == unicodedata.normalize("NFKC", line)
        assert tools(r.p) == [(role, decision[0])]
    assert not maps.calls and not r.p.platform.posts


@pytest.mark.parametrize("suffix", ["", "？", "！！！", "。\n订单，预约，支付，地图，换一批"])
def test_punctuation_and_keywords_do_not_reroute_a_tool(flowing, maps, suffix):
    search(flowing)
    turn(flowing, "第一套的月租" + suffix, "3080元。", advisor=inspect(1, "rent"))
    assert tools(flowing.p) == [("advisor", "inspect_home")]
    assert not maps.calls and not flowing.p.platform.posts


@pytest.mark.parametrize(
    "decision",
    [
        {"jobs": ["booking", "booking"]},
        {"booking": ("search_homes", {"budget": 3600})},
        {"advisor": ("create_booking", {"position": 1})},
        {"booking": ("read_my_status", {"requestId": "synthetic-other"})},
    ],
)
def test_invalid_delegation_reaches_no_business_tool(flowing, maps, decision):
    p = flowing.p
    initial = p.get()
    p.script.set(**decision)
    events = send(p, flowing.turn("查一下这份订单"))
    assert events[-1]["type"] == "failed" and events[-1]["data"]["httpStatus"] == 403
    assert p.get() == initial and not flowing.writers
    assert set(p.platform.paths) == {"/api/me"}
    assert not maps.calls and not p.platform.posts


@pytest.mark.parametrize(
    ("maps_choice", "consent"), [("declined", True), ("unused", True), ("requested", False)]
)
def test_map_permission_needs_both_decisions(flowing, maps, maps_choice, consent):
    search(flowing)
    p = flowing.p
    p.script.set(
        maps=maps_choice,
        route=(
            "resolve_destination",
            dict(
                scope="one",
                position=1,
                name="合成馆",
                day="tomorrow",
                departure="08:00",
                metro=False,
                consent=consent,
            ),
        ),
    )
    flowing.output = ["请确认是否需要查询。"]
    completed(send(p, flowing.turn("第一套到合成馆")))
    assert not tools(p) and not maps.calls and not p.platform.posts
    assert [item[0] for item in p.script.frames] == (
        ["supervisor", "route"] if maps_choice == "requested" else ["supervisor"]
    )


@pytest.mark.parametrize(("fault", "count"), [("", 2), ("timeout", 1), ("corrupt", 1)])
def test_only_a_verified_shortfall_allows_one_disjoint_supplement(flowing, maps, fault, count):
    p = flowing.p
    maps.seconds[14] = 1700
    maps.fault = fault
    p.script.set(
        search=("search_homes", {"city": "杭州", "order": "rent"}),
        route=trip(
            "results", name="合成馆", day="tomorrow", departure="08:00", metro=False, limit=1800
        ),
    )
    flowing.output = ["请核对通勤结果。"]
    completed(send(p, flowing.turn("杭州找房，明早八点公共交通到合成馆半小时内")))
    assert len(maps.calls) == count
    origins = [[o["unitId"] for o in q["origins"]] for q in maps.calls]
    assert origins == ([[11, 12, 13], [14]] if count == 2 else [[11, 12, 13]])
    assert tools(p).count(("route", "resolve_destination")) == 1
    assert tools(p).count(("route", "estimate_commute")) == count
    assert not p.platform.posts


def test_client_id_replay_stays_inside_its_session_and_owner(flowing):
    from tests.test_enjoyrent import Rig

    p = flowing.p
    first = flowing.turn("杭州找房，预算3500，原会话在家办公")
    one = completed(send(p, first))
    before = p.get()
    frames = list(p.script.frames)
    assert completed(send(p, first)) == one
    assert p.get() == before and p.script.frames == frames and len(flowing.writers) == 1
    assert p.client.get(p.path, headers=p.other).status_code in (403, 404)
    other = Rig(p.client, p.platform)
    p.script.set(search=("search_homes", {"budget": 3300}))
    second = {**first, "text": "杭州找房，预算3300"}
    two = completed(send(other, second))
    assert other.get()["filters"]["budget"] == 3300 and p.get() == before
    assert one["id"] != two["id"] and len(flowing.writers) == 2
    assert "原会话在家办公" not in str(p.script.frames)
    assert not p.platform.posts
