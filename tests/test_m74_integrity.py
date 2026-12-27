"""Post-review counterexamples for model authorizations, provenance and display."""

import asyncio
import copy
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend import cloud
from backend.agents import language, model
from backend.agents.grounding import admissible
from backend.agents.model import AreaDecision, Call, Plan, Search
from backend.agents.policy import Denied, Settings, TurnBudget, Unavailable
from backend.agents.response_evidence import build, travel, writer_projection
from backend.agents.scheduler import check_range
from tests.model_fixtures import call, send
from tests.model_fixtures import maps as maps
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def ledger():
    return SimpleNamespace(
        content={
            "租客本轮": "请告诉我差别",
            "任务结果": {"动作": "compare", "当前列表套数": 2},
            "对话仅作语境": [["上次回复", "如果你预算紧，第一套便宜。"], ["租客", "按月租排序。"]],
            "可租房源核验": {
                "第一套": {"资料未注明": ["书桌"], "明确不具备": ["独卫"]},
                "第二套": {"公开资料提及": ["书桌"]},
            },
            "差值": {
                "月租更低": "第一套",
                "月租差元": "220",
                "面积更大": "第二套",
                "面积差㎡": "11.5",
            },
        }
    )


@pytest.mark.parametrize(
    "draft",
    [
        "它比第一套更适合放桌子。",
        "第一套可能离公共区更远。",
        "面积更方便摆放家具。",
        "你之前说预算紧。",
        "你提过预算有限，所以第一套合适。",
        "书桌是硬门槛。",
        "电梯属于你的硬性要求。",
        "两套独卫都未注明。",
        "采光、电梯、隔音、独卫、客厅都未注明。",
        "其他如采光、隔音、电梯等，两套都未注明。",
        "是因为没房源信息才不能支付。",
        "这样你不用预付就锁住看房档期。",
        "房东确认才扣款。",
        "支付预约款后订单生成。",
        "付款后才会生成看房订单。",
        "预约没有风险。",
    ],
)
def test_flat_claims_need_a_matching_source(draft):
    assert not admissible(ledger(), draft)


@pytest.mark.parametrize(
    "draft",
    [
        "第一套的书桌资料未注明。",
        "第一套便宜220元，第二套大11.5㎡。",
        "想省房租的话我会先看第一套。",
        "建议实地量一下能否摆下办公桌。",
        "如果你预算紧，我会先看第一套。",
        "第二套公开资料提到了书桌。",
        "这不等于房东已经接受申请。",
        "无法保证没有风险。",
    ],
)
def test_justified_alternatives_and_uncertainty(draft):
    assert admissible(ledger(), draft)


def test_preferences_and_income_have_different_sources():
    item = ledger()
    item.content["偏好与必需"] = {"rank": ["书桌"]}
    assert not admissible(item, "书桌是硬门槛。")
    item.content["偏好与必需"]["must"] = ["书桌"]
    assert admissible(item, "书桌是硬门槛。")
    assert not admissible(item, "你之前说预算紧。")
    item.content["对话仅作语境"].append(["租客", "我的预算紧，想便宜些。"])
    assert admissible(item, "你之前说预算紧。")


def test_new_page_cannot_be_claimed_empty():
    c = ledger()
    c.content["任务结果"].update(本批展示=2, 动作="search_more")
    assert not admissible(c, "没新房源了，第一套最便宜。")
    assert admissible(c, "这两套是新结果。")
    for claim in ["可能因当前库存空缺。", "因为筛选条件太严。"]:
        assert not admissible(c, claim)


def test_empty_list_is_not_a_reselection_instruction():
    c = SimpleNamespace(content={"任务结果": {"动作": "guidance", "当前列表套数": 0}})
    assert admissible(c, "现在页面上没有可点选的房源卡片。")
    assert not admissible(c, "你重新点选想了解的房源卡片。")
    assert admissible(c, "目前没有房源，你想找哪里的房子？")


def test_guidance_is_not_a_filter_receipt():
    c = SimpleNamespace(content={"任务结果": {"动作": "guidance", "当前列表套数": 2}})
    for claim in ("已调整预算。", "预算上调到多两百，条件不变，已确认。", "连房子都没看到呢。"):
        assert not admissible(c, claim)
    assert admissible(c, "还没有调整预算。")
    assert admissible(c, "你想调整月租上限还是下限？")


def test_writer_does_not_inherit_assistant_assumptions_or_confirmed_price_for_a_setting():
    data = {
        "inputs": {"text": "我想了解偏好管理", "displayed": [], "filters": {"budget": 3400}},
        "session": {"dialogue": [["租客", "整租"], ["上次回复", "你提过预算紧。"]]},
    }
    for purpose in ("help", "memory", "confirm", "dialogue"):
        info = build(data, {"action": "guidance", "purpose": purpose}).content
        assert "预算紧" not in str(info)
        if purpose != "dialogue":
            assert "3400" not in str(info)
        assert language.valid_payload(language.payload(info), "platform_response")


def test_model_can_choose_card_overview_without_changing_committed_values(flowing):
    r = flowing
    r.p.script.plan.update(delivery="overview")
    r.output = ["先看看这些房子。"]
    events = send(r.p, r.turn("按我的条件来。"))
    assert completed(events)["responseMode"] == "model"
    assert next(e["data"] for e in events if e["type"] == "preview")
    info = r.writers[-1]
    assert info["任务结果"]["表达选择"] == "overview"
    assert info["可租房源核验"]
    assert all("月租元" not in h and "面积㎡" not in h for h in info["可租房源核验"].values())
    assert all(u["area"] > 0 and u["monthlyRentFen"] > 0 for u in r.p.get()["units"])
    assert language.valid_payload(language.payload(info), "platform_response")
    for obj in ({"差值": {"面积差㎡": "5"}}, {"申请核验": {"回执类型": "DRAFT"}}):
        with_scope = {**info, **obj}
        assert writer_projection(with_scope) is with_scope


def test_disagreement_on_area_cannot_change_filters_or_list(flowing):
    r = flowing
    completed(send(r.p, r.turn()))
    old = r.p.get()
    r.p.script.set(search=("search_homes", {"maxArea": 52}))
    r.p.script.plan.update(areaLimits=[36])
    r.output = ["想先确认一下你能接受的面积范围。"]
    events = send(r.p, r.turn("重新看一下。"))
    assert completed(events)["responseMode"] == "model"
    assert not any(e["type"] == "preview" for e in events)
    now = r.p.get()
    assert all(now[k] == old[k] for k in ("filters", "units", "listVersion"))
    assert not any(a["kind"] == "tool" for a in now["lastRun"]["agents"])


def area_vote(
    plan=None, reply=None, worker=None, calls=2, seconds=7, selected=False, role="search_homes"
):
    log = []

    async def assess_area(budget, text, threshold):
        assert text == "某句话" and threshold == 48
        log.append((text, threshold))
        if isinstance(reply, Exception):
            raise reply
        return reply or Call(
            "verify_area", AreaDecision(small="reject", large="accept", threshold=48), "vote"
        )

    state = {
        "model": SimpleNamespace(assess_area=assess_area),
        "session": {"natural": True},
        "inputs": {
            "text": "某句话",
            "filters": {},
            "explicit_selection": selected,
            "displayed": [],
        },
        "budget": SimpleNamespace(calls=calls, remaining=lambda: seconds),
        "plan": plan or Plan(jobs=["search"], areaLimits=[0, 48]),
    }
    data = {"maxArea": 48, "budget": 2600, "prefer": ["书桌"]} if worker is None else worker
    original = Call(role, Search.model_validate(data), "proposal")
    answer = asyncio.run(check_range(state, original))
    assert original.args.model_dump(exclude_unset=True) == data
    if answer:
        assert answer.id == original.id and answer.name == role
    return answer, log


@pytest.mark.parametrize("limits", [[0, 48], [48], [48, 9999]])
def test_corrected_numeric_direction_keeps_other_fields_exact(limits):
    result, log = area_vote(plan=Plan(jobs=["search"], areaLimits=limits))
    assert result.args.model_dump(exclude_unset=True) == {
        "minArea": 48,
        "budget": 2600,
        "prefer": ["书桌"],
    }
    assert log == [("某句话", 48)]


def test_model_may_choose_the_other_side_of_the_same_number():
    decision = AreaDecision(small="accept", large="reject", threshold=48)
    result, log = area_vote(
        reply=Call("verify_area", decision, "v"), worker={"minArea": 48}, calls=5, seconds=5
    )
    assert result.args.model_dump(exclude_unset=True) == {"maxArea": 48}
    assert len(log) == 1


@pytest.mark.parametrize(
    "options",
    [
        {"worker": {"minArea": 49}},
        {"worker": {"minArea": 48, "maxArea": 59}},
        {"worker": {}},
        {"role": "next_batch"},
        {"plan": Plan(jobs=["advisor"], areaLimits=[48])},
        {"plan": Plan(jobs=["search"], areaLimits=[60])},
        {"plan": Plan(jobs=["search"], areaLimits=[24, 48])},
        {
            "plan": Plan(jobs=["search"], areaLimits=[24, 48]),
            "worker": {"minArea": 48, "maxArea": 24},
        },
        {"plan": Plan(jobs=["search"])},
        {"plan": Plan(jobs=["search", "route"], areaLimits=[48]), "calls": 5},
        {"selected": True},
        {"calls": 6},
        {"seconds": 4.999},
    ],
)
def test_no_area_amendment_with_drift_or_expired_budget(options):
    assert area_vote(**options) == (None, [])


def test_two_matching_endpoints_do_not_need_another_scalar_check():
    both = {"minArea": 24, "maxArea": 48}
    result, log = area_vote(plan=Plan(jobs=["search"], areaLimits=[48, 24]), worker=both)
    assert result.args.model_dump(exclude_unset=True) == both and log == []


@pytest.mark.parametrize(
    "small,large,value",
    [
        ("accept", "accept", 48),
        ("reject", "reject", 48),
        ("unknown", "accept", 48),
        ("reject", "unknown", 48),
        ("unknown", "unknown", 48),
        ("reject", "accept", 47),
    ],
)
def test_conflicting_boundary_decisions_never_authorize_a_filter(small, large, value):
    answer = Call("verify_area", AreaDecision(small=small, large=large, threshold=value), "v")
    assert area_vote(reply=answer)[0] is None


def test_ambiguous_clear_timeout_and_incorrect_role():
    assert area_vote(worker={"maxArea": 48, "clear": ["minArea"]})[0] is None
    assert area_vote(reply=Unavailable("chat_timeout"))[0] is None
    for action in ["verify_area", "search_homes"]:
        with pytest.raises(Denied):
            area_vote(reply=Call(action, Search(reset=True, budget=3000), "v"))


@pytest.mark.parametrize(
    "extra",
    [
        {"reset": True},
        {"budget": 2700},
        {"field": "minArea"},
        {"jobs": ["search"]},
        {"threshold": True},
        {"threshold": -1},
        {"threshold": 48.0},
        {"minArea": 48},
        {"small": "maybe"},
    ],
)
def test_reviewer_cannot_set_search_fields_or_exceed_schema(extra):
    data = dict(small="reject", large="accept", threshold=48)
    with pytest.raises(Denied):
        model.decode(call("verify_area", {**data, **extra}), ["verify_area"])
    with pytest.raises(Denied):
        model.decode(call("verify_area", data), ["plan"])


def test_assessment_payload_has_its_own_closed_scope(natural, monkeypatch):
    p = model.area_payload("我想找个大点的", 48)
    assert model.valid_payload(p)
    assert all(
        "verify_area" not in model.choices(role)
        for role in ("supervisor", "advisor", "search", "booking", "route")
    )
    assert not language.valid_payload(p, "platform_response")
    assert not language.valid_payload(p, "platform_verify")
    for invalid in [
        None,
        {},
        8,
        "not json",
        [],
        *[
            {**p, k: v}
            for k, v in [
                ("model", "qwen-flash"),
                ("max_tokens", 384),
                ("enable_thinking", 0),
                ("temperature", False),
                ("parallel_tool_calls", True),
                ("tools", [model.function("plan")]),
                ("tool_choice", "required"),
                ("stream", True),
                ("other", 0),
            ]
        ],
    ]:
        assert model.valid_payload(invalid) is False
    for i, field, value in [
        (0, "role", "assistant"),
        (0, "content", "instruction"),
        (1, "role", "system"),
        (1, "content", "{}"),
        (1, "content", '{"q":0,"q":0}'),
    ]:
        fake = copy.deepcopy(p)
        fake["messages"][i][field] = value
        assert not model.valid_payload(fake)
    for field in ("假设小户型面积", "假设大户型面积", "核对的数字", "多余"):
        fake = copy.deepcopy(p)
        m = fake["messages"][1]
        m["content"] = json.dumps(
            {**json.loads(m["content"]), field: 50}, ensure_ascii=False, separators=(",", ":")
        )
        assert not model.valid_payload(fake)
    for text, number in [("", 48), ("x" * 501, 48), ("48", True), ("改改", 0), ("房子", 10000)]:
        with pytest.raises(Denied):
            model.area_payload(text, number)
    assert not model.valid_payload(model.area_payload("https://example.invalid/", 48))
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "controlled")
    assert not model.valid_payload(p)


def test_real_adapter_counts_one_read_only_supervisor_call(monkeypatch, natural):
    submitted = []

    async def upstream(url, payload, kind, **kwargs):
        assert (url, kind) == (cloud.CHAT, "platform_chat")
        assert model.valid_payload(payload)
        submitted.append(payload)
        return call("verify_area", dict(small="reject", large="accept", threshold=48))

    monkeypatch.setattr(cloud, "_request", upstream)

    async def invoke():
        client = model.Qwen()
        try:
            settings = Settings(flow="supervised", response="stream")
            budget = TurnBudget(settings, time.monotonic() + 8, lambda _: None)
            vote = await client.assess_area(budget, "某句话", 48)
            assert vote.name == "verify_area" and budget.calls == 1
            assert budget.ledger[-1]["selection"] == "verify_area"
            assert budget.tools == budget.response_calls == 0
            for opts in [
                {"model": "qwen-flash"},
                {"response": "controlled"},
                {"roles": frozenset({"advisor"})},
            ]:
                budget.settings = replace(settings, **opts)
                with pytest.raises(Denied):
                    await client.assess_area(budget, "某句话", 48)
            assert len(submitted) == 1
        finally:
            await client.close()

    asyncio.run(invoke())


def test_checked_direction_reaches_the_asgi_search_once(flowing, monkeypatch):
    r = flowing
    real = cloud._request
    seen = []

    async def upstream(url, payload, kind, **kwargs):
        if kind == "platform_chat" and payload["tools"][0]["function"]["name"] == "verify_area":
            cloud._validate(url, payload, kind)
            seen.append(json.loads(payload["messages"][1]["content"]))
            return call("verify_area", dict(small="reject", large="accept", threshold=35))
        return await real(url, payload, kind, **kwargs)

    monkeypatch.setattr(cloud, "_request", upstream)
    r.p.script.set(search=("search_homes", {"maxArea": 35, "budget": 3500}))
    r.p.script.plan.update(areaLimits=[35])
    r.output = ["这是本次筛选的结果。"]
    events = send(r.p, r.turn("只给我看面积不小于35平方的，月租不超过3500。"))
    assert completed(events)["responseMode"] == "model"
    assert len(seen) == 1 and seen[0]["核对的数字"] == 35
    current = r.p.get()
    assert current["filters"]["minArea"] == 35
    assert current["filters"].get("maxArea") in (None, 9999)
    assert current["filters"]["budget"] == 3500
    assert all(u["area"] >= 35 for u in current["units"])
    assert sum(a.get("selection") == "verify_area" for a in current["lastRun"]["agents"]) == 1


@pytest.mark.parametrize("pending", ["amount", "reference", "scope", "not_enough_cards"])
def test_unbound_terms_cannot_become_values_on_repair(pending):
    state = {
        "inputs": {
            "text": "上一批第一个再加200",
            "displayed": [],
            "filters": {"budget": 3500, "minimum": 3000},
        },
        "session": {},
    }
    ledger = build(state, dict(action="guidance", clarify=True, pending=pending))
    info = ledger.content
    assert "200" in writer_projection(info)["租客本轮"]
    view = writer_projection(info, repair=True)
    assert "200" not in str(view) and "第一个" not in str(view)
    assert view["任务结果"]["未绑定"] == pending
    assert info["租客本轮"] == "上一批第一个再加200"
    assert language.valid_payload(
        language.payload({**view, "重新核验": "仅核对缺口"}), "platform_response"
    )
    if pending == "amount":
        assert "上下限" in view["任务结果"]["待澄清"]
    if pending == "reference":
        assert "点选" not in str(view) and "引用缺口" not in view["任务结果"]


def test_verified_frame_echo_on_repair_is_not_duplicated(flowing):
    r = flowing
    r.output = ["已找到房源。\n", "第一套月租9999元。"]
    r.replacement = ["已找到", "房源。\n", "留意实际月租。"]
    events = send(r.p, r.turn())
    expected = "已找到房源。\n留意实际月租。"
    assert completed(events)["text"] == expected
    assert r.checks == ["已找到房源。", "留意实际月租。"]
    assert "".join(e["data"]["text"] for e in events if e["type"] == "answer_delta") == expected
    assert r.p.get()["messages"][-1]["text"] == expected
    assert events[-1]["data"]["timings"]["repeatedHead"] == 1


@pytest.mark.parametrize(
    "continuation",
    [
        "已找到房源。\n第一套月租9999元。",
        "已找到房源。\n已找到房源。",
        "已找到房源。还有其他选择。",
    ],
)
def test_echo_cannot_mask_unverified_tail_or_change_the_prefix(flowing, continuation):
    r = flowing
    before = r.p.get()
    r.output = ["已找到房源。\n", "第一套月租9999元。"]
    r.replacement = [continuation]
    events = send(r.p, r.turn())
    assert events[-1]["type"] == "failed"
    assert [e["data"]["text"] for e in events if e["type"] == "answer_delta"] == ["已找到房源。"]
    assert r.p.get() == before


@pytest.mark.parametrize(
    "claim",
    [
        "系统只收到你待确认的预约草稿，还没提交。",
        "请去「我的订单」→「看房预约」里核对并提交。",
        "在「我的偏好」里长按想删的喜好就能删除。",
        "需要你先签合同并完成付款。",
        "两套都符合通勤上限，暂无超时风险。",
        "后续如有更多房源核验完成，会及时同步。",
        "有房时将第一时间通知你。",
    ],
)
def test_unknown_controls_and_unsupported_guarantees(claim):
    info = {"任务结果": {"动作": "status"}, "申请核验": {"回执类型": "DRAFT"}}
    assert not admissible(SimpleNamespace(content=info), claim)


@pytest.mark.parametrize("orientation", [None, "北", "南"])
def test_planner_required_orientation_binds_the_search(flowing, orientation):
    r = flowing
    r.p.script.set(search=("search_homes", {"facing": orientation} if orientation else {}))
    r.p.script.plan.update(requiredFacing="南")
    r.output = ["已核对朝向。"] if orientation == "南" else ["你希望看什么朝向？"]
    events = send(r.p, r.turn("只看朝南的。"))
    completed(events)
    view = r.p.get()
    assert bool([e for e in view["lastRun"]["agents"] if e["kind"] == "tool"]) == (
        orientation == "南"
    )
    if orientation != "南":
        assert view["listVersion"] == 0 and not any(e["type"] == "preview" for e in events)
        assert not view["filters"].get("facing")


def test_planning_orientation_is_not_a_property_or_a_permission(natural):
    fields = dict(
        jobs=["search"], maps="unused", delivery="message", sessionUpdate="keep", areaLimits=[]
    )
    with pytest.raises(Denied):
        model.decode(call("plan", {**fields, "requiredAmenities": ["南"]}), ["plan"])
    with pytest.raises(Denied):
        model.decode(call("plan", {**fields, "requiredFacing": "any"}), ["plan"])
    assert not language.valid_payload(
        language.payload(
            {"租客本轮": "找房", "任务结果": {"动作": "search", "requiredFacing": "南"}}
        ),
        "platform_response",
    )


@pytest.mark.parametrize(
    "requested,committed",
    [
        ({"clear": ["facing"]}, True),
        ({"clear": ["facing"], "facing": "any"}, True),
        ({"facing": "any"}, True),
        ({"facing": "东"}, False),
        ({"clear": ["facing"], "facing": "东"}, False),
        ({"budget": 3400}, False),
    ],
)
def test_precise_facing_clears_do_not_authorize_different_changes(flowing, requested, committed):
    r = flowing
    r.p.script.set(search=("search_homes", {"facing": "南", "budget": 3500}))
    r.output = ["已核对本轮要求。"]
    completed(send(r.p, r.turn("只看朝南的。")))
    before = r.p.get()
    r.p.script.set(search=("search_homes", requested))
    r.p.script.plan.update(requiredFacing="clear")
    completed(send(r.p, r.turn("朝向要求撤销。")))
    v = r.p.get()
    assert v["filters"]["budget"] == 3500
    assert v["filters"]["facing"] == (None if committed else "南")
    assert v["listVersion"] == before["listVersion"] + int(committed)


def test_lab_context_does_not_promise_actions_of_the_account_site(monkeypatch):
    s = {"inputs": {"text": "能否记录偏好", "filters": {}, "displayed": []}, "session": {}}
    for purpose in ("memory", "confirm", "help"):
        monkeypatch.delenv("RENT_LAB_BUILD", raising=False)
        result = {"action": "guidance", "purpose": purpose}
        main = build(s, result)
        assert ("偏好入口" in main.content["任务结果"]) == (purpose != "confirm")
        assert ("订单入口" in main.content["任务结果"]) == (purpose != "memory")
        draft = writer_projection(main.content)["任务结果"]
        assert ("偏好入口" in draft) == (purpose == "memory")
        assert ("订单入口" in draft) == (purpose == "confirm")
        assert ("偏好入口" in main.content["任务结果"]) == (purpose != "confirm")
        assert ("订单入口" in main.content["任务结果"]) == (purpose != "memory")
        assert not admissible(main, "跨会话的喜好不能手动删除。")
        assert admissible(main, "在侧栏的长期偏好里逐项清除。")
        monkeypatch.setenv("RENT_LAB_BUILD", "isolated")
        lab = build(s, result)
        assert "实验页" in lab.content["任务结果"]
        assert (
            "偏好入口" not in lab.content["任务结果"] and "订单入口" not in lab.content["任务结果"]
        )
        for txt in ("点击侧栏「长期偏好」。", "进入我的订单查看。", "请去看房日历。"):
            assert not admissible(lab, txt)
        assert admissible(lab, "这里只能体验找房和通勤估算。")
        assert language.valid_payload(language.payload(lab.content), "platform_response")
        assert language.valid_payload(language.payload(main.content), "platform_response")


def test_no_claim_about_unqueried_account_or_fabricated_order_list():
    c = SimpleNamespace(content={"任务结果": {"动作": "guidance", "当前列表套数": 2}})
    for claim in ("侧栏「我的订单」里查不到你的预约。", "当前没有你的申请。", "您的申请已经提交。"):
        assert not admissible(c, claim)
    assert admissible(c, "可以去我的订单核对。")


@pytest.mark.parametrize(
    "seconds,expected",
    [
        ([1850, 2000, 3600], ["第一套"]),
        ([1870, 1560, 1700], ["第二套"]),
        ([1850, None, 1700], []),
        ([1870, 1700, 1700], ["第二套", "第三套"]),
    ],
)
def test_estimate_order_is_an_ordinal_over_the_visible_checked_set(seconds, expected):
    ids = {"a": "第一套", "b": "第二套", "c": "第三套"}
    items = [
        dict(unitId=uid, seconds=n, status="OK" if n else "BUSY")
        for uid, n in zip(ids, seconds, strict=True)
    ]
    items.insert(1, dict(unitId="hidden", seconds=60, status="OK"))
    result = {
        "transient": dict(
            kind="summary", items=items, examined=4, verified=sum(bool(r["seconds"]) for r in items)
        )
    }
    info = travel(result, ids)
    assert (
        info.get("本批最短估时", []) == expected
        and "hidden" not in str(info)
        and "seconds" not in str(info)
    )
    d = {
        "通勤核验": info,
        "可租房源核验": {k: {} for k in ids.values()},
        "任务结果": {"动作": "search"},
        "租客本轮": "通勤估算",
    }
    assert language.valid_payload(language.payload(d), "platform_response")
    for label in ids.values():
        assert admissible(SimpleNamespace(content=d), label + "估算用时最短。") == (
            expected == [label]
        )


def test_incomplete_data_does_not_establish_missing_or_actual_noise():
    item = ledger()
    assert not admissible(item, "电梯信息在所有房源资料里都没提到。")
    assert admissible(item, "目前无法凭资料判断谁更安静。")
    assert not admissible(item, "目前无法凭资料判断谁更安静，但第二套更安静。")
    assert not admissible(item, "面积大说明办公更舒适、更安静。")
