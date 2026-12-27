"""Ground model proposals in signed facts, never dispatch on a tenant's wording."""

import json
from types import SimpleNamespace

import pytest

from backend.agents import language
from backend.agents.grounding import admissible
from backend.agents.model import Plan
from backend.agents.response_evidence import build, writer_projection
from tests.model_fixtures import maps as maps
from tests.model_fixtures import send
from tests.model_fixtures import tenant as tenant
from tests.test_m74_response import completed
from tests.test_m74_response import flowing as flowing
from tests.test_m74_response import natural as natural


def comparison(**changes):
    info = {
        "租客本轮": "我一周只去一次公司",
        "任务结果": {"动作": "compare", "差值对象": ["第一套", "第二套"]},
        "可租房源核验": {
            "第一套": {"月租元": "2280", "面积㎡": "32.8", "资料未注明": ["采光", "安静"]},
            "第二套": {"月租元": "3010", "面积㎡": "82", "资料未注明": ["采光", "安静"]},
        },
        "差值": {"月租更低": "第一套", "月租差元": "730", "面积更大": "第二套", "面积差㎡": "49.2"},
        **changes,
    }
    return SimpleNamespace(content=info)


@pytest.mark.parametrize(
    "claim",
    [
        "你一周只去一次公司，居家办公对面积依赖小。",
        "你一周只去一次公司，居家办公时间长。",
        "在家办公对空间的需求不高。",
        "你对面积的要求很低。",
        "一周去一次公司，所以你不需要太大的空间。",
        "远程工作对居住面积要求不高。",
        "对空间的即时压力其实不大。",
        "面积差几乎不影响工位布置或日常动线。",
        "多出的这点空间更可能影响书桌摆放和活动余量。",
        "省钱的同时，可把预算余量用于评估隔音实际体验。",
        "省下的钱能更灵活应对后续可能的隔音需求。",
        "第二套便宜些，但实际可用办公空间明显更紧凑。",
        "换来的是实打实的宽松感。",
        "空间直接关系到会议时的活动余地、设备摆放和背景整洁度。",
        "面积差一点不影响基本办公。",
        "其他五项——办公、采光、安静，两套资料都没写。",
        "其余4项均未注明。",
        "其余三项——采光、安静，尚无法确认。",
    ],
)
def test_unfounded_conclusions_and_unbound_counts(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "你一周只去一次公司，我会把通勤权重放低一些。",
        "如果你对空间要求不高，我更倾向第一套。",
        "我会先看第二套，面积大49.2㎡。",
        "居家办公需要多大空间，还得看你自己的安排。",
        "你对面积的要求高吗？",
        "安静和采光这两项，两套都未注明。",
        "能放得下书桌才是关键，得现场量。",
    ],
)
def test_suggestions_and_real_questions_are_not_false_assertions(claim):
    assert admissible(comparison(), claim)


def test_own_explicit_requirement_can_be_quoted():
    claim = "我对面积的要求很低"
    assert admissible(comparison(租客本轮=claim), "你说过“我对面积的要求很低”。")


@pytest.mark.parametrize(
    "claim",
    [
        "我不能替你确认、支付或生成凭据——这必须由你本人在「确认申请」卡片上操作。",
        "可以在确认申请卡片上付款。",
        "请通过「确认申请」直接支付预约款。",
        "到确认卡里完成付款。",
        "你在确认申请里自己生成凭据。",
        "付款前无任何费用。",
        "申请看房全程零费用。",
        "我们约个你不用出门的时段。",
        "咱们一起去看房。",
        "我陪你到现场。",
        "你一确认申请就可以付预约款。",
    ],
)
def test_confirmation_card_cannot_issue_receipts_or_accept_payments(claim):
    assert not admissible(SimpleNamespace(content={"任务结果": {"动作": "guidance"}}), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我不能代你确认申请、付款或生成凭据。",
        "确认卡里不能付款。",
        "确认申请后还要等房东接受，不能立即付款。",
        "申请需要本人在确认卡上操作，支付预约款需要等房东接受。",
        "请在对话中核对草稿后再点确认申请。",
    ],
)
def test_no_denial_of_a_correct_transaction_boundary(claim):
    assert admissible(SimpleNamespace(content={"任务结果": {"动作": "guidance"}}), claim)


def test_supervisor_can_choose_to_acknowledge_without_reopening_prior_feedback():
    plan = Plan(jobs=["dialogue"], maps="unused", delivery="acknowledge", sessionUpdate="keep")
    ctx = {
        "inputs": {"text": "上限照旧", "filters": {"budget": 3500}, "displayed": []},
        "session": {"dialogue": [["租客", "没相中"], ["租客", "我在意的是日照"]]},
        "plan": plan,
    }
    info = build(ctx, {"action": "guidance", "purpose": "dialogue"}).content
    projection = writer_projection(info)
    assert info["任务结果"]["表达选择"] == "acknowledge"
    assert projection["租客本轮"] == "上限照旧"
    assert projection["对话仅作语境"][-1] == ["租客", "我在意的是日照"]
    assert projection["筛选现值"]["budget"] == 3500
    for review in (False, True):
        request = language.payload(projection, review=review, candidate="上限没动。")
        assert language.valid_payload(request, "platform_verify" if review else "platform_response")
        if not review:
            assert request["stop"] == ["\n"]


@pytest.mark.parametrize(
    "requested,goal", [(True, "recommend"), (False, "facts"), (False, "reconsider")]
)
def test_the_model_owns_the_walkthrough_decision_for_identical_text(flowing, requested, goal):
    r = flowing
    completed(send(r.p, r.turn()))
    before = r.p.get()
    r.p.script.set(
        advisor=("compare_homes", {"positions": [1, 2], "siteAdvice": requested, "goal": goal})
    )
    r.p.script.plan.update(delivery="develop")
    r.output = ["我倾向第一套。"]
    completed(send(r.p, r.turn("把这两套放在一起聊聊。")))
    info = r.writers[-1]
    assert info["任务结果"]["需要现场核实方法"] is requested
    assert info["任务结果"]["比较目标"] == goal
    assert r.p.get()["filters"] == before["filters"]
    assert r.p.get()["listVersion"] == before["listVersion"]
    assert not r.p.platform.posts


def test_pair_projection_of_common_unknowns_requires_exact_intersection():
    info = comparison().content
    info["可租房源核验"]["第二套"]["资料未注明"] = ["安静", "书桌"]
    info["任务结果"]["表达选择"] = "develop"
    for review in (True, False):
        body = language.payload(info, review=review, candidate="我会先看第二套。")
        assert language.valid_payload(body, "platform_verify" if review else "platform_response")
        proof, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
        assert proof["两套资料都未注明的项目"] == ["安静"]
        assert proof["各套相对另一套的差额"]["第一套"]["月租"] == "低730元"


def test_typed_pair_values_are_local_single_pass_and_bound_by_the_transport():
    info = comparison(本次租客原话={"lifestyle": "一周只去一次公司", "priority": "旧说法"}).content
    info["任务结果"].update(比较目标="reconsider", 有新自述=True)
    refs = language.value_refs(info)
    assert refs == {"[[R]]": "730元", "[[A]]": "49.2㎡", "[[L]]": "一周只去一次公司"}
    body = language.payload(info)
    assert language.valid_payload(body, "platform_response")
    body["messages"][1]["content"] = body["messages"][1]["content"].replace("730元", "99元")
    assert not language.valid_payload(body, "platform_response")
    expanded = language.bind_values("你说“[[L]]”。第一套月租低[[R]]。", refs)
    assert expanded == "你说“一周只去一次公司”。第一套月租低730元。"
    assert language.bind_values("[[L]]", {"[[L]]": "[[R]]", "[[R]]": "730元"}) == "[[R]]"
    assert not admissible(comparison(), language.bind_values("第二套月租低[[R]]。", refs))
    for marker in ("[[P]]", "[[R", "[[X]]", "[[R\n]]", "[[A1]]"):
        assert not admissible(comparison(), language.bind_values(marker, refs))
    for key in ("通勤核验", "申请核验"):
        assert not language.value_refs({**info, key: {"状态": "未核验"}})
    for extra in ({"比较目标": "facts"}, {"部分成功": True}, {"待澄清": "金额"}):
        assert not language.value_refs({**info, "任务结果": {**info["任务结果"], **extra}})


@pytest.mark.parametrize("quote", ["[[R]]", "【已隐藏】", "<标签>", "前\n后", "tel:18800000000"])
def test_only_eligible_literal_self_statements_can_be_expanded(quote):
    info = comparison(租客本轮=quote, 本次租客原话={"lifestyle": quote}).content
    info["任务结果"].update(比较目标="recommend")
    refs = language.value_refs(info)
    assert "[[L]]" not in refs and refs["[[A]]"] == "49.2㎡"


def test_reference_tokens_are_checked_after_binding_before_any_visible_delta(flowing):
    r = flowing
    completed(send(r.p, r.turn()))
    r.p.script.set(
        advisor=("compare_homes", dict(positions=[1, 2], goal="recommend", weigh="rent"))
    )
    r.p.script.plan.update(delivery="develop", sessionUpdate="life", lifestyle="在家办公")
    r.writers.clear()
    r.checks.clear()
    r.output = ["第一套月租低[", "[R", "]]。\n", "你说“[[L", "]]”，建议现场听听周围的声音。"]
    events = send(r.p, r.turn("我在家办公，想了解两套的差别。"))
    expected = ["第一套月租低70元。", "你说“在家办公”，建议现场听听周围的声音。"]
    assert r.checks == expected
    assert completed(events)["text"] == "\n".join(expected) == r.p.get()["messages"][-1]["text"]
    assert "[[" not in str(events)


def test_review_keeps_the_original_question_when_repair_is_narrowed():
    info = comparison(本次租客原话={"lifestyle": "我一周只去一次公司"}).content
    info["任务结果"].update(
        表达选择="develop",
        比较目标="recommend",
        需要现场核实方法=True,
        比较侧重="office",
        关注项目=["quiet"],
        有新自述=True,
    )
    short = writer_projection(info, repair=True)
    assert short["租客本轮"] == info["租客本轮"] == "我一周只去一次公司"
    assert short["本次租客原话"] == info["本次租客原话"] and short["差值"] == info["差值"]
    assert "月租元" not in short["可租房源核验"]["第二套"]
    assert info["可租房源核验"]["第二套"]["月租元"] == "3010"
    repair = dict(short, 已核验首段="我会先看第二套。", 重新核验="请核对数字。")
    assert language.valid_payload(language.payload(repair), "platform_response")
    audit = language.payload(info, review=True, candidate="你可以去现场看。")
    assert language.valid_payload(audit, "platform_verify")
    assert info["租客本轮"] in audit["messages"][1]["content"]
    for body in (language.payload(writer_projection(info)), language.payload(repair), audit):
        data, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
        assert data["证据"]["任务结果"]["比较侧重"] == "office"
        assert data["证据"]["任务结果"]["关注项目"] == ["quiet"]
        assert data["证据"]["租客本轮"] == "我一周只去一次公司"
        assert data["本轮目标"] and data["现场建议"]
        assert data["两套资料都未注明的项目"] == ["安静", "采光"]
        assert data["各套相对另一套的差额"]["第二套"]["面积"] == "大49.2㎡"


def test_lifestyle_update_carries_forward_the_actual_prior_quote(flowing):
    r = flowing
    r.p.script.plan.update(lifestyle="在家办公", sessionUpdate="life")
    completed(send(r.p, r.turn("在家办公，预算3500")))
    r.p.script.set(
        advisor=("compare_homes", dict(positions=[1, 2], goal="reconsider", weigh="area"))
    )
    r.p.script.plan.update(lifestyle="每周到公司一次", sessionUpdate="life", delivery="develop")
    r.output = ["两套的面积不同。"]
    completed(send(r.p, r.turn("我每周到公司一次。")))
    info = r.writers[-1]
    assert info["前次租客原话"] == {"lifestyle": "在家办公"}
    assert info["本次租客原话"] == {"lifestyle": "每周到公司一次"}
    assert info["任务结果"]["有新自述"] is True
    steps = r.p.get()["lastRun"]["agents"]
    assert "在家办公" not in str(steps) and "每周到公司一次" not in str(steps)
    advisor = next(a for a in steps if a.get("selection") == "compare_homes")
    assert advisor["goal"] == "reconsider" and advisor["weigh"] == "area"
    assert advisor["siteAdvice"] is False


@pytest.mark.parametrize("field", ["exclusive", "goal", "weigh", "siteAdvice"])
def test_stream_requires_the_advisors_actual_decision(field, monkeypatch):
    from backend.agents.model import decode
    from backend.agents.policy import Denied
    from tests.model_fixtures import call

    name = "compare_homes"
    values = dict(positions=[1, 2], exclusive="none", siteAdvice=False, goal="facts", weigh="other")
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "stream")
    assert decode(call(name, values), [name]).args.goal == "facts"
    values.pop(field)
    with pytest.raises(Denied):
        decode(call(name, values), [name])
    with pytest.raises(Denied):
        decode(call(name, {**values, field: None}), [name])
    monkeypatch.setenv("RENT_AGENT_RESPONSE", "controlled")
    assert decode(call(name, {"positions": [1, 2]}), [name]).args.goal is None


@pytest.mark.parametrize("last", ["S", "C"])
def test_clean_stop_after_partial_coverage_gets_one_verified_continuation(flowing, last):
    r = flowing
    before = r.p.get()
    r.output = ["我倾向第一套。\n"]
    r.votes = ["Y", last]
    r.replacement = ["它的月租更低。"]
    events = send(r.p, r.turn())
    assert len(r.writers) == 2 and r.writers[-1]["已核验首段"] == "我倾向第一套。"
    assert r.checks == ["我倾向第一套。", "它的月租更低。"]
    if last == "S":
        assert completed(events)["text"] == "我倾向第一套。\n它的月租更低。"
        assert events[-1]["data"]["timings"]["supplementRepair"] == 1
    else:
        assert events[-1]["type"] == "failed"
        assert "它的月租更低。" not in str(events) and r.p.get() == before


@pytest.mark.parametrize(
    "claim",
    [
        "资料未注明两套的窗户朝向、隔音情况及插座数量。",
        "其余如卫浴、工位条件，资料都没写。",
        "这些在现有资料里均未记载。",
    ],
)
def test_unqueried_fields_are_not_negative_listing_evidence(claim):
    data = comparison(可租房源核验={"第一套": {"面积㎡": "32.8"}, "第二套": {"面积㎡": "82"}})
    assert not admissible(data, claim)
    assert admissible(data, "本轮还无法核实插座数量。")


@pytest.mark.parametrize("basis,expected", [("月租更低", "第一套"), ("面积更大", "第二套")])
def test_the_advisors_perspective_is_not_a_tenant_preference(basis, expected):
    info = comparison().content
    info["任务结果"].update(顾问侧重=basis, 比较目标="recommend", 表达选择="message")
    for _ in range(2):
        body = language.payload(info)
        assert language.valid_payload(body, "platform_response")
        proof, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
        opinion = proof["比较顾问的判断（不是租客的意见）"]
        assert opinion["核验结果"] == expected
        assert opinion["该套的相对数据"] == proof["各套相对另一套的差额"][expected]
        assert not {"本次租客原话", "确认偏好", "筛选现值"} & set(proof["证据"])
        info["可租房源核验"]["第一套"], info["可租房源核验"]["第二套"] = (
            info["可租房源核验"]["第二套"],
            info["可租房源核验"]["第一套"],
        )
        for field in ("月租更低", "面积更大"):
            info["差值"][field] = "第一套" if info["差值"][field] == "第二套" else "第二套"
        expected = "第一套" if expected == "第二套" else "第二套"
    info["差值"].update(月租更低="相同", 面积更大="相同", 月租差元="0", **{"面积差㎡": "0"})
    assert "比较顾问的判断" not in language.payload(info)["messages"][1]["content"]


@pytest.mark.parametrize(
    "claim",
    [
        "本次估算换乘更少，符合你“尽量少换乘”的要求。",
        "少换乘策略生效，这次中转次数减少了。",
        "第二套换乘更少，可以先看。",
        "换车次数比之前少了。",
        "符合你「地铁优先」的要求。",
        "这次换乘明显更少。",
        "实际中转次数降了下来。",
        "新方案比刚才少了一次换乘。",
        "按少换乘重算后，换乘次数确实降低了。",
        "这次比之前少倒了一次车。",
        "第二套这回换乘次数比之前更少。",
    ],
)
def test_a_planning_strategy_is_not_a_verified_trip_improvement(claim):
    trip = {"策略": "少换乘", "类型": "directions", "状态": {"第二套": "本次取得估算"}}
    ledger = comparison(通勤核验=trip)
    assert not admissible(ledger, claim)
    assert admissible(ledger, "这次按少换乘偏好重查了第二套的行程。")
    assert admissible(ledger, "是不是换乘更少，还不能确认。")
    assert admissible(ledger, "换乘是否更少要看行程卡里的分段详情。")
    assert admissible(ledger, "这次把少换乘作为查询偏好，第二套的估算已经更新。")


@pytest.mark.parametrize(
    "claim",
    [
        "第一套是本批唯一资料明确标了“安静”的，适合在家办公。",
        "第二套更适合居家办公。",
        "这套很适合你在家办公。",
        "这套不适合远程办公。",
        "第一套资料标注安静，能满足居家办公需求。",
    ],
)
def test_a_listing_keyword_or_area_cannot_prove_working_conditions(claim):
    ledger = comparison()
    ledger.content["可租房源核验"]["第一套"].update(公开资料提及=["安静"], 资料未注明=["采光"])
    assert not admissible(ledger, claim)
    assert admissible(ledger, "第一套资料标了安静，我建议你先去听听。")
    assert admissible(ledger, "能否满足居家办公需求还需要你到现场看看。")
    assert admissible(ledger, "哪套更适合在家办公，还要核实采光和噪声。")
    assert admissible(ledger, "没法判断哪套更适合在家办公。")


def test_comparison_writer_must_reach_actual_provider_stop_not_a_line_stop():
    for mode in ("message", "develop"):
        info = comparison().content
        info["任务结果"].update(比较目标="facts", 表达选择=mode)
        request = language.payload(info)
        assert "stop" not in request and request["stream"]
        assert language.valid_payload(request, "platform_response")
        assert not language.valid_payload({**request, "stop": ["\n"]}, "platform_response")


def test_a_new_batch_does_not_give_the_advisor_measurements_from_the_old_page():
    from backend.agents.supervisor import projection

    inputs = {
        "displayed": [
            {"monthlyRentFen": 241300, "area": 38.7, "unitId": "hidden-123", "name": "旧卡标题"}
        ],
        "text": "比较一下",
        "filters": {},
    }
    session = {"natural": True}
    result = projection(inputs, session, "advisor", Plan(jobs=["advisor"]))
    assert result["上次已展示的数字（仅参考，稍后复核）"] == [
        {"序号": 1, "月租分": 241300, "面积㎡": "38.7"}
    ]
    assert "旧卡标题" not in str(result) and "hidden-123" not in str(result)
    upcoming = projection(inputs, session, "advisor", Plan(jobs=["search", "advisor"]))
    assert "241300" not in str(upcoming) and "38.7" not in str(upcoming)
    assert inputs["displayed"][0]["name"] == "旧卡标题"


@pytest.mark.parametrize(
    "claim",
    [
        "那办公需求其实很轻，你更在意安静的话，咱们现场重点听听两套的实测噪音。",
        "看起来你居家办公的需求不高。",
        "你对通勤的需求已经不大，主要看面积。",
        "你的办公需求很重，我会先看第二套。",
        "到现场先确认书桌是否稳固，再决定选哪间。",
        "试一下办公桌稳不稳。",
    ],
)
def test_personal_weight_and_equipment_cannot_be_invented(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我会把通勤放在后面，先比较两套的租金。",
        "一周只去一次公司不代表你的办公需求很轻。",
        "你的办公需求很重吗？",
        "如果你的居家办公需求不高，我倾向第一套。",
        "我无法判断你的通勤需求高不高。",
        "要用书桌的话，建议现场量好尺寸。",
        "如果房里有书桌，可以看看是否稳固。",
    ],
)
def test_tradeoffs_do_not_assert_a_tenant_need_or_existing_desk(claim):
    assert admissible(comparison(), claim)


def test_new_and_superseded_statements_on_work_needs_stay_separate():
    prior = "我的办公需求很重"
    assert admissible(comparison(租客本轮=prior), "你说自己的办公需求很重。")
    updated = comparison(前次租客原话={"lifestyle": prior}, 对话仅作语境=[["租客", prior]])
    assert not admissible(updated, "你的办公需求很重。")
    for row in updated.content["可租房源核验"].values():
        row["公开资料提及"] = ["书桌"]
    assert admissible(updated, "看房时也可以检查书桌是否稳固。")


def unresolved():
    return SimpleNamespace(
        content={
            "租客本轮": "是窗外的光线，租金先不动。",
            "对话仅作语境": [["租客", "之前几套我觉得不合适。"]],
            "筛选现值": {"budget": 3500},
            "偏好与必需": {"rank": ["安静"]},
            "任务结果": {
                "动作": "guidance",
                "表达选择": "message",
                "当前列表套数": 3,
                "必要性未确认": True,
                "待澄清": "本轮条件是否必需未确认。",
            },
        }
    )


@pytest.mark.parametrize(
    "claim",
    [
        "我马上确认。",
        "我现在帮你核实。",
        "我会再帮你查一下。",
        "我这就去确认一下。",
        "采光是你明确提出的优先项。",
        "当前列表里两套房的采光情况还没核对。",
        "这三套的采光情况都没核实。",
    ],
)
def test_an_unresolved_amenity_is_not_a_result_or_a_future_job(claim):
    assert not admissible(unresolved(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "采光这一点必须满足，还是可以优先考虑？",
        "想跟你确认一下，采光一般的房子还考虑吗？",
        "我想确认一下你的意思。",
        "你是想把采光作为优先项吗？",
        "我没法替你确认。",
    ],
)
def test_an_open_clarification_is_not_a_commitment(claim):
    assert admissible(unresolved(), claim)


def test_clarification_projection_never_imports_a_previous_card_or_ranking():
    from copy import deepcopy

    info = unresolved().content
    original = deepcopy(info)
    for repair in (False, True):
        view = writer_projection(info, repair=repair)
        assert view["租客本轮"] == original["租客本轮"]
        assert view["任务结果"]["必要性未确认"]
        assert "当前列表套数" not in view["任务结果"]
        assert not view.keys() & {"筛选现值", "偏好与必需", "可租房源核验"}
        assert language.valid_payload(language.payload(view), "platform_response")
    check = language.payload(info, review=True, candidate="采光一定要满足吗？")
    assert language.valid_payload(check, "platform_verify")
    assert info == original
    for field, value in (
        ("可租房源核验", {"第一套": {}}),
        ("申请核验", {"回执类型": "DRAFT"}),
        ("通勤核验", {"类型": "directions"}),
    ):
        changed = {**info, field: value}
        assert writer_projection(changed)[field] == value


@pytest.mark.parametrize(
    "claim",
    [
        "月租低730元，在家办公时这笔钱能多撑几个月。",
        "省下的钱能多买几副降噪耳机。",
        "这笔差价够你买一台显示器。",
        "差价刚好够买张书桌。",
        "月租差额能抵掉你一个月的网费。",
    ],
)
def test_recommendation_is_not_a_cost_estimate_for_other_goods(claim):
    assert not admissible(comparison(), claim)
    assert admissible(comparison(), "第一套每月少付730元，不过第二套的面积更大。")


def test_source_symmetry_preserves_equal_measurements_and_real_differences():
    info = comparison().content
    info["任务结果"].update(比较目标="recommend", 需要现场核实方法=True)
    info["差值"] = {"月租更低": "相同", "月租差元": "0", "面积更大": "相同", "面积差㎡": "0"}
    info["可租房源核验"]["第二套"].update({"月租元": "2280", "面积㎡": "32.8"})
    for distinct in (False, True):
        if distinct:
            info["可租房源核验"]["第二套"].update(公开资料提及=["书桌"])
        for repair in (False, True):
            projected = writer_projection(info, repair=repair)
            assert not language.value_refs(projected).keys() & {"[[R]]", "[[A]]"}
            for review in (False, True):
                body = language.payload(
                    info if review else projected, review=review, candidate="月租和面积都一样。"
                )
                data, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
                assert data["已核实的差异字段"] == (["公开资料提及"] if distinct else [])
                assert data["各套相对另一套的差额"]["第二套"] == {"月租": "相同", "面积": "相同"}
                assert language.valid_payload(
                    body, "platform_verify" if review else "platform_response"
                )
                data["已核实的差异字段"] = ["月租元"]
                body["messages"][1]["content"] = json.dumps(
                    data, ensure_ascii=False, separators=(",", ":")
                )
                assert not language.valid_payload(
                    body, "platform_verify" if review else "platform_response"
                )


def test_repair_is_anchored_to_the_verified_prefix_after_the_original_message():
    info = comparison().content
    info["任务结果"].update(比较目标="reconsider", 表达选择="develop")
    prefix = "第一套月租低730元，第二套则大49.2㎡。"
    view = dict(
        writer_projection(info, repair=True), 已核验首段=prefix, 重新核验="勿增加其他费用。"
    )
    body = language.payload(view)
    raw = body["messages"][1]["content"]
    assert raw.rindex(prefix) > raw.rindex(info["租客本轮"])
    assert language.valid_payload(body, "platform_response")


@pytest.mark.parametrize(
    "claim",
    [
        "第一套大11.5㎡，放桌子更合适。",
        "第二套面积更大，摆你的书桌方便得多。",
        "第二套空间更实用。",
        "单看面积，第二套空间更好用。",
        "第一套通勤省下的时间更实在。",
        "第一套能节省通勤时间。",
    ],
)
def test_the_measurements_do_not_prove_fit_or_time_saved(claim):
    ledger = comparison()
    assert not admissible(ledger, claim)
    if tail := claim.partition("，")[2]:
        assert not admissible(ledger, tail)


@pytest.mark.parametrize(
    "claim",
    [
        "第二套面积更大，我会先量这套能放桌子的位置。",
        "空间是否更实用，得去现场看。",
        "面积大不代表放桌子更合适。",
        "这次没查路线，无法判断能否节省通勤时间。",
        "如果是我，会把通勤便利放在月租和安静程度之后。",
    ],
)
def test_subjective_priorities_are_not_measurements_of_effectiveness(claim):
    assert admissible(comparison(), claim)


def test_adjustment_supplies_only_changes_from_two_server_snapshots():
    original = {"budget": 3500, "district": "滨江区", "quiet": True}
    ctx = {
        "inputs": {"text": "价格加一点，其他照旧。", "filters": original, "displayed": []},
        "session": {},
        "plan": Plan(jobs=["search"], delivery="overview"),
    }
    changed = {"action": "search", "units": [], "filters": {**original, "budget": 3650}}
    info = build(ctx, changed).content
    for is_review in (False, True):
        body = language.payload(info, review=is_review, candidate="上限改到3650元了。")
        doc, _ = json.JSONDecoder().raw_decode(body["messages"][1]["content"])
        assert doc["本次筛选数值变更"] == {"月租上限元": {"原值": 3500, "现值": 3650, "增量": 150}}
        assert language.valid_payload(body, "platform_verify" if is_review else "platform_response")
    assert original["budget"] == 3500
    for next_value in (None, 3500):
        changed["filters"] = {**original, "budget": next_value}
        unmodified = language.payload(build(ctx, changed).content)
        assert "本次筛选数值变更" not in unmodified["messages"][1]["content"]


def hard_desk():
    return SimpleNamespace(
        content={
            "任务结果": {"动作": "search", "本批展示": 1},
            "租客本轮": "想要能办公的房子。",
            "偏好与必需": {"rank": ["书桌"], "must": ["书桌"]},
            "可租房源核验": {"第一套": {"公开资料提及": ["书桌"]}},
        }
    )


@pytest.mark.parametrize(
    "claim",
    [
        "这轮只有一套整租房源，资料明确写了有书桌，符合你“没有书桌就不要”的要求。",
        "公开资料写明有书桌，满足你「没有书桌的就不考虑」的条件。",
        "第一套资料里注明了书桌，符合您提出的“没书桌不看”的要求。",
    ],
)
def test_attributed_exclusion_is_backed_only_by_enforced_and_verified_condition(claim):
    ledger = hard_desk()
    ledger.content["可租房源核验"]["第一套"]["租法"] = "整租"
    assert admissible(ledger, claim)
    ledger.content["偏好与必需"]["must"] = []
    assert not admissible(ledger, claim)
    ledger.content["偏好与必需"]["must"] = ["书桌"]
    ledger.content["可租房源核验"]["第一套"] = {"资料未注明": ["书桌"]}
    assert not admissible(ledger, claim)


@pytest.mark.parametrize(
    "claim",
    [
        "第一套没有书桌，符合你“没有书桌就不要”的要求。",
        "第一套“没有书桌就不要”。",
        "符合你“没有书桌就不要”的要求，但资料写明没有书桌。",
        "第一套符合你“没有阳台就不要”的要求。",
        "符合你“没有书桌、没有阳台就不要”的要求。",
        "符合你“没有书桌就不要」的要求。",
        "符合你“没有书桌”的要求。",
        "第一套没有书桌。",
    ],
)
def test_a_condition_cannot_hide_a_negative_listing_claim(claim):
    assert not admissible(hard_desk(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "一周就去一次公司，通勤不是大问题。",
        "通勤不是主要矛盾，主要看安静。",
        "那你不在乎通勤。",
        "你不怎么需要通勤。",
    ],
)
def test_travel_frequency_does_not_prove_the_tenant_discounts_an_issue(claim):
    assert not admissible(comparison(), claim)
    assert admissible(comparison(租客本轮="通勤不是大问题"), "你说通勤不是大问题。")
    assert admissible(comparison(), "我会把通勤排在后面。")
    assert admissible(comparison(), "通勤是不是大问题，还得看你的安排。")


@pytest.mark.parametrize(
    "claim",
    [
        "两套资料都没写插座数量。",
        "网口、窗户朝向和临街情况，两套资料都没提。",
        "两套房源都没写明布局或隔断情况。",
        "窗户朝向、插座数量和网络接口位置，资料里都没提。",
    ],
)
def test_evidence_silence_cannot_become_a_listing_omission(claim):
    assert not admissible(comparison(), claim)
    assert admissible(comparison(), "看房时，建议你数一数插座，看看窗户朝向。")
    assert admissible(comparison(), "两套都没注明采光。现场可以看看窗户外有没有遮挡。")


@pytest.mark.parametrize(
    "claim",
    [
        "第一套月租低730元，但铺开图纸的空间更小。",
        "第二套的实际可用空间更大。",
        "第二套能铺开图纸的地方比第一套多。",
        "第一套留给办公的面积更少。",
        "第二套摆家具的空间更宽裕。",
        "这套有更多能放设备的空间。",
        "第二套能利用的地方更多。",
        "第二套的办公空间肯定更大。",
    ],
)
def test_no_room_use_can_be_measured_from_listing_area_alone(claim):
    assert not admissible(comparison(), claim)
    for response in (
        "第二套的总面积更大。",
        "如果第一套放不下你的桌子，我会改看第二套。",
        "我会先去第二套量一下到底能腾出多大一块地方铺图纸。",
        "需要当场核实哪套的实际可用空间更大。",
        "能不能铺开图纸，现在还不知道。",
    ):
        assert admissible(comparison(), response)


@pytest.mark.parametrize(
    "bad", ["第一套少一块。", "第一套月租一块钱。", "第二套多一块，地方更大。"]
)
def test_floor_classifier_does_not_waive_a_currency_check(bad):
    assert not admissible(comparison(), bad)
    assert admissible(comparison(), "看房时量一下有多大一块空地。")


@pytest.mark.parametrize("shape", ["overview", "message", "develop"])
@pytest.mark.parametrize("repair", [False, True])
def test_commute_bound_stays_in_full_audit_not_in_measured_status(shape, repair):
    info = {
        "租客本轮": "九十分钟内，想少换乘。",
        "任务结果": {"动作": "search", "表达选择": shape, "本批展示": 1},
        "可租房源核验": {"第一套": {"月租元": "2550"}},
        "通勤核验": {
            "出发时刻": "08:00",
            "租客要求的分钟上限": 90,
            "策略": "少换乘",
            "状态": {"第一套": "本次估算在通勤时长上限内"},
        },
    }
    draft = writer_projection(info, repair=repair)
    assert draft["租客本轮"] == info["租客本轮"]
    assert draft["通勤核验"] == {
        "出发时刻": "08:00",
        "策略": "少换乘",
        "状态": {"第一套": "本次估算在通勤时长上限内"},
    }
    audit = language.payload(info, review=True, candidate="已按少换乘查询。")
    doc, _ = json.JSONDecoder().raw_decode(audit["messages"][1]["content"])
    assert doc["证据"]["通勤核验"]["租客要求的分钟上限"] == 90
    assert not admissible(SimpleNamespace(content=info), "第一套实测通勤90分钟。")


@pytest.mark.parametrize(
    "candidate",
    [
        "我会带着书桌的尺寸去量，两套都能放下的话就选租金低的。",
        "你可以先量量房间。两套都能摆下的话，我更看重月租。",
    ],
)
def test_future_conditional_fit_is_not_a_measured_outcome(candidate):
    assert admissible(comparison(), candidate)


@pytest.mark.parametrize(
    "candidate",
    [
        "两套都能放下。",
        "两套都能放下的，我会选第一套。",
        "第一套已经能放下的话就不用测了。",
        "两套都能放下的话，我会先看第一套。第二套都能摆下。",
        "两套都能放下的话，我会先看第二套。第二套能放下书桌。",
    ],
)
def test_a_hypothetical_fit_does_not_license_a_factual_claim(candidate):
    assert not admissible(comparison(), candidate)


@pytest.mark.parametrize(
    "candidate",
    [
        "面积只小49.2㎡，对你居家办公为主的生活影响小。",
        "对你每天的工作影响不大。",
        "采光情况未知，第二套面积更大，可能更易观察实际采光效果。",
        "第二套更容易观察实际采光效果。",
        "多出的49.2㎡可能就是你放书桌、架摄像头、留出走动余地的关键。",
        "多出的730元能换来更大的办公区。",
        "至于隔壁的声音、家具位置和房间的朝向，资料里全没说。",
        "这些在资料里都没说。",
        "记得摇一摇屋里的书桌，看看稳不稳。",
        "检查一下房间里的书桌是否水平。",
        "我经常开线上会，所以我会倾向第二套。",
        "我常在家办公，我会选第二套。",
    ],
)
def test_measurements_and_personal_accounts_do_not_prove_other_claims(candidate):
    info = comparison(租客本轮="我常在家办公，我经常开线上会。")
    assert not admissible(info, candidate)


@pytest.mark.parametrize(
    "candidate",
    [
        "采光得自己去现场观察。",
        "我会量一量屋里放书桌的位置，再看看窗前亮不亮。",
        "我会先选面积大的第二套，核实能不能放下你的书桌。",
        "如果屋里有书桌，可以试试书桌是否稳固。",
        "我会把你经常开线上会这件事考虑进去。",
        "你提到“我常在家办公”，按我的看法，面积是值得考虑的一项。",
        "我会留意有哪些声音，听听会不会对你的工作有影响。",
        "我会先去看看，确认房间里有没有书桌。",
        "面积差别对你实际工作的影响，还需要现场确认。",
        "我会把面积放在前面，毕竟你经常开线上会。",
        "采光、安静程度，两套资料都没提。",
    ],
)
def test_site_advice_can_express_unknowns_and_verified_user_statements(candidate):
    assert admissible(comparison(租客本轮="我常在家办公，我经常开线上会。"), candidate)


@pytest.mark.parametrize(
    "claim",
    [
        "多出的49.2㎡可明确划出独立办公区。",
        "面积差异极小，尚未构成办公功能的实质性制约。",
        "空间缩水可能影响会议空间稳定性。",
        "你一周仅去一次公司，那你在家待的时间其实挺长的。",
        "两套房都没实测过噪音。",
        "两套房的隔音、采光、电源点位、网络条件等关键项均未在资料中体现。",
        "办公、采光和安静程度两套均无资料注明。",
        "多出来的49.2㎡能让你开会时有更实用的空间。",
        "你经常开会，肯定需要铺开设备。",
    ],
)
def test_no_indirect_house_or_workplace_guarantees(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize("site", [False, True])
def test_inspection_knowledge_is_unranked_immutable_and_not_a_property_record(site):
    for query in ("甲", "看房怎么核实？", "随便聊两句", "采光、空间和窗外的声音"):
        info = comparison(租客本轮=query).content
        info["任务结果"].update(比较目标="recommend", 需要现场核实方法=site)
        for review in (True, False):
            wire = language.payload(info, review=review, candidate="先看第一套。")
            data, _ = json.JSONDecoder().raw_decode(wire["messages"][1]["content"])
            key = "核实方法参考（不表示房源现状）"
            assert (key in data) is site and key not in data["证据"]
            assert data["证据"] == info
            kind = "platform_verify" if review else "platform_response"
            assert language.valid_payload(wire, kind)
            if site:
                assert data[key] == language.VIEWING
                wire["messages"][1]["content"] = wire["messages"][1]["content"].replace(
                    language.VIEWING["摆放"], "保证有书桌"
                )
                assert not language.valid_payload(wire, kind)


def test_another_turn_on_the_verified_pair_reaches_both_writer_and_auditor(flowing):
    r = flowing
    completed(send(r.p, r.turn()))
    r.p.script.set(
        advisor=("compare_homes", {"positions": [1, 2], "goal": "recommend", "weigh": "rent"})
    )
    r.output = ["我先选月租较低的第一套。"]
    completed(send(r.p, r.turn("我该先看哪套？")))
    assert "上轮同组比较" not in r.writers[-1]["任务结果"]
    r.p.script.plan.update(sessionUpdate="life", lifestyle="我去办公室很少")
    r.output = ["你说去办公室很少。我会优先考虑第二套的面积。"]
    completed(send(r.p, r.turn("我去办公室很少。")))
    info = r.writers[-1]
    assert info["任务结果"]["上轮同组比较"] == "已回复"
    assert info["本次租客原话"]["lifestyle"] == "我去办公室很少"
    for review in (True, False):
        request = language.payload(info, review=review, candidate=r.output[0])
        assert language.valid_payload(request, "platform_verify" if review else "platform_response")
        message = request["messages"][1]["content"]
        assert "上轮同组比较" in message and "我去办公室很少" in message
        assert "unitId" not in message and "我先选月租较低的第一套。" not in message


def test_prior_pair_proof_only_survives_the_exact_order_version_and_verified_records():
    from backend.agents.adapter import conversation
    from backend.agents.dialogue import pair_identity

    rows = [
        {
            "unitId": str(i),
            "revision": 3,
            "propertyId": str(200 + i),
            "area": 30 + i,
            "monthlyRentFen": 200000 + 1000 * i,
        }
        for i in (1, 2)
    ]
    msg = {"role": "assistant", "comparison": rows, "text": "旧答复", "responseMode": "model"}
    state = {"messages": [msg], "lastAction": "compare"}
    identity = pair_identity(rows)
    assert identity and conversation(state, {})["priorPair"] == (identity, "已回复")
    assert not pair_identity([rows[0], rows[0]])
    assert not pair_identity([rows[0]])
    assert not pair_identity([{}, {}])
    assert identity != pair_identity(rows[::-1])
    for key in rows[0]:
        assert identity != pair_identity([{**rows[0], key: 999}, rows[1]])
    for field in ("receipt", "commute", "visit", "routeCard", "preview"):
        assert not conversation(dict(state, messages=[dict(msg, **{field: True})]), {})["priorPair"]
    assert not conversation(dict(state, lastAction="guidance"), {})["priorPair"]
    assert not conversation(dict(state, messages=[dict(msg, responseMode=None)]), {})["priorPair"]
    retry = conversation(dict(state, messages=[dict(msg, responseMode="degraded")]), {})
    assert retry["priorPair"] == (identity, "未完成答复")
    assert "旧答复" not in str(retry)


@pytest.mark.parametrize(
    "claim",
    [
        "月租差额是当前唯一确定的差异。",
        "两套唯一可核实的区别是面积。",
        "这两套只有价格不同。",
        "除月租外，两套的其他条件都一样。",
        "两套之间没有任何差异。",
        "面积和房租都相同。",
        "租金一样，但第二套大49.2㎡。",
        "房租差730元，面积没差别。",
    ],
)
def test_distinct_measured_fields_cannot_be_erased(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我唯一担心的是安静程度，这点还得现场听听。",
        "如果只看价格，我倾向第一套。",
        "月租不是唯一的区别，第二套的面积也更大。",
        "两套都没注明采光和安静程度。",
        "我会把安静放在首位，暂时不知道哪套占优。",
    ],
)
def test_subjective_priorities_do_not_erase_the_other_measurement(claim):
    assert admissible(comparison(), claim)


def test_a_single_actual_difference_and_the_reversed_pair_are_recomputed():
    info = comparison()
    info.content["差值"].update({"面积更大": "相同", "面积差㎡": "0"})
    info.content["可租房源核验"]["第二套"]["面积㎡"] = "32.8"
    assert admissible(info, "面积相同，月租不同。")
    assert admissible(info, "核实的两项中只有月租不同。")
    assert not admissible(info, "两套的月租也完全一样。")
    info.content["差值"].update(月租更低="相同", 月租差元="0")
    info.content["可租房源核验"]["第二套"]["月租元"] = "2280"
    assert admissible(info, "面积和房租都相同。")
    assert not admissible(info, "两套唯一的差异是房租。")


def test_comparison_evidence_requires_both_requested_measurements_at_final_review():
    info = comparison().content
    info["任务结果"].update(比较目标="recommend", 关注项目=["area", "rent", "light"])
    for review in (False, True):
        wire = language.payload(info, review=review, candidate="第一套月租更低。")
        data, _ = json.JSONDecoder().raw_decode(wire["messages"][1]["content"])
        assert data["本轮明确要对比的数值项目"] == ["月租", "面积"]
        assert language.valid_payload(wire, "platform_verify" if review else "platform_response")
        data["本轮明确要对比的数值项目"].pop()
        wire["messages"][1]["content"] = json.dumps(data, ensure_ascii=False)
        assert not language.valid_payload(
            wire, "platform_verify" if review else "platform_response"
        )
    info["任务结果"]["关注项目"] = ["light"]
    assert "本轮明确要对比的数值项目" not in language.payload(info)["messages"][1]["content"]


@pytest.mark.parametrize(
    "claim",
    [
        "所以安静对你更重要。",
        "你现在就更在意面积了。",
        "这样一来，你肯定更在乎价格。",
    ],
)
def test_a_new_schedule_cannot_establish_an_increase_in_personal_priority(claim):
    evidence = comparison(
        本次租客原话={"lifestyle": "一周只去一次公司", "priority": "想住安静点"},
        前次租客原话={"lifestyle": "平时在家办公"},
    )
    assert not admissible(evidence, claim)


@pytest.mark.parametrize(
    "claim",
    ["我会更在意安静程度。", "如果安静对你更重要，我会先去现场听听。", "你更在意面积吗？"],
)
def test_reweighting_as_an_opinion_or_question_is_allowed(claim):
    assert admissible(comparison(), claim)


def test_independent_work_patterns_do_not_imply_a_correction():
    info = comparison(
        本次租客原话={"lifestyle": "一周只去一次公司", "priority": "想住安静点"},
        前次租客原话={"lifestyle": "平时在家办公"},
    ).content
    info["任务结果"].update(上轮同组比较="已回复", 比较目标="reconsider", 有新自述=True)
    for review in (False, True):
        wire = language.payload(info, review=review, candidate="我会优先考虑安静程度。")
        data, _ = json.JSONDecoder().raw_decode(wire["messages"][1]["content"])
        assert "可以同时成立" in data["前情说明"]
        assert data["证据"]["任务结果"]["上轮同组比较"] == "已回复"
        assert language.valid_payload(wire, "platform_verify" if review else "platform_response")


@pytest.mark.parametrize(
    "claim",
    [
        "省下的钱够换更好的隔音窗帘或耳塞。",
        "每月省下730元能让你更稳地长期用下去。",
        "只要放下桌椅，实际用起来不会卡顿。",
        "这个差额能让你坐得开、讲得稳。",
    ],
)
def test_differences_do_not_prove_other_buying_power_or_personal_outcomes(claim):
    assert not admissible(comparison(), claim)


def test_explicit_measurement_gap_is_not_a_negative_attribute_or_a_ranking():
    ledger = comparison()
    ledger.content["任务结果"]["噪音实测"] = (
        "当前没有噪音实测或隔音认证的记录。是否曾经实测过未知。"
    )
    a = "两套目前都没有安静相关的实测或注明，所以还不能比较哪套更安静。"
    assert admissible(ledger, a)
    assert admissible(ledger, "两套没有安静程度的实测记录。")
    assert not admissible(ledger, "两套都没有安静的环境。")
    assert not admissible(ledger, "两套都没有安静的实测记录，但第一套肯定更安静。")
    assert not admissible(ledger, "两套都没有安静相关的实测或注明，第二套也没有电梯。")
    ledger.content["可租房源核验"]["第二套"]["公开资料提及"] = ["安静"]
    ledger.content["可租房源核验"]["第二套"]["资料未注明"] = ["采光"]
    assert not admissible(ledger, a)
    assert not admissible(ledger, "两套都没有安静的环境。")


@pytest.mark.parametrize(
    "claim",
    ["试试桌面高度和插座位置。", "看看房里的桌面高度够不够。", "现场检查办公桌是否牢固。"],
)
def test_inspecting_installed_equipment_needs_evidence_or_a_condition(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "claim",
    ["如果有桌子，可以看看桌面高度。", "先确认有没有书桌。", "量量打算放书桌的位置。"],
)
def test_conditional_check_does_not_assume_equipment(claim):
    assert admissible(comparison(), claim)
