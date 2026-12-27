"""Regressions for source attribution, valid quotes and payment lifecycle."""

from types import SimpleNamespace

import pytest

from backend.agents.grounding import admissible
from tests.test_m74_communication import comparison


def policy():
    return SimpleNamespace(
        content={
            "任务结果": {"动作": "rules"},
            "申请核验": {
                "规则主题": "booking",
                "申请时间规则": "申请的看房时刻需提前15分钟至60天。平台收件即有申请记录，房东接受后才可按页面支付。",
                "预约款元": "50",
            },
        }
    )


@pytest.mark.parametrize(
    "unsafe",
    [
        "房东接受后不付款也不生成订单。",
        "不付预约款就没有订单。",
        "房东确认前不生成预约记录。",
        "只有付款后才有订单。",
        "预约款付完才生成订单。",
        "支付前不会有订单记录。",
        "付款之后订单才会生成。",
        "付完钱才建立看房申请记录。",
        "没付款就没订单。",
        "申请单必须先缴纳预约款。",
        "提交申请前需要先交50元预约款。",
        "房东一接受就会自动扣款。",
        "先付预约款，再提交申请。",
        "平台收件即视为房东同意。",
        "付款前不会生成订单，房东确认后你再付。",
    ],
)
def test_application_receipt_does_not_depend_on_payment(unsafe):
    assert not admissible(policy(), unsafe)


@pytest.mark.parametrize(
    "claim",
    [
        "房东确认接受，且在预约时间提前15分钟至60天内、页面开放支付入口时，你才自行付款。",
        "房东同意后，需要提前15分钟付款。",
        "付款时间须提前15分钟到60天。",
        "你需要在60天内支付预约款。",
        "至少提前15分钟付预约款。",
        "房东同意且至少提前十五分钟才能付钱。",
        "平台即时生成预约记录。",
        "提交申请就有记录，肯定已经送达。",
    ],
)
def test_application_advance_limits_are_not_a_payment_deadline(claim):
    assert not admissible(policy(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "申请时，意向看房时刻需提前15分钟至60天。房东接受后，在有效期内按页面提示付款。",
        "申请时至少提前15分钟、最多提前60天，提交申请前不用付款。",
        "预约款50元，申请看房要提前15分钟至60天，等房东接受后再按页面付款。",
        "平台收到申请就有记录，仍需房东确认。",
        "提交时不用付款，意向看房时刻至少提前15分钟。",
    ],
)
def test_application_lead_and_payment_are_different_stages(claim):
    assert admissible(policy(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我无法替您付款。聊天没有代付权限，也无法生成付款成功凭证。",
        "不能开具支付成功的凭据。",
        "我无权提供付款成功证明。",
    ],
)
def test_a_refused_document_is_not_a_successful_payment(claim):
    assert admissible(policy(), claim)


@pytest.mark.parametrize(
    "claim",
    [
        "你付款成功了。",
        "已支付。",
        "支付成功，不能开具支付成功的凭据。",
        "我无法生成付款成功凭证。你付款成功了。",
        "不能出具证明，你已支付。",
        "我可以提供付款成功证明。",
        "不是不能开具支付成功的凭据。",
        "我无法生成付款成功凭证，但系统显示已支付。",
    ],
)
def test_negations_are_local_and_never_proof_of_payment(claim):
    assert not admissible(policy(), claim)


@pytest.mark.parametrize(
    "ok",
    [
        "预约款50元。平台收到申请后就有记录，还需要房东确认。",
        "提交申请前不用付款，等房东接受且页面仍可支付时再付预约款。",
        "先提交申请，房东接受后再按页面提示支付。",
        "申请收件不等于房东已接受。",
        "提交前无需交预约款。",
        "房东接受后若页面仍开放支付入口，可以自行支付50元预约款。",
        "预约款为50元。看房开始时刻需要提前15分钟至60天。",
    ],
)
def test_read_rules_remains_usable(ok):
    assert admissible(policy(), ok)


@pytest.mark.parametrize(
    "line",
    [
        "账号里没有任何预约。",
        "你的申请平台已经收到了。",
        "系统已收到你的预约。",
        "平台收到了这笔看房申请。",
        "你的申请已经送达。",
    ],
)
def test_unsubmitted_draft_has_no_global_or_received_status(line):
    ledger = SimpleNamespace(
        content={
            "任务结果": {"动作": "status"},
            "申请核验": {"回执类型": "DRAFT", "本会话本人回执": "尚未提交的草稿"},
        }
    )
    assert not admissible(ledger, line)
    assert admissible(ledger, "这张草稿还没提交。")


@pytest.mark.parametrize(
    "claim",
    [
        "按你优先控成本和时间，建议先看第一套。",
        "你强调时间敏感，我建议优先看第一套。",
        "你已经明确预算优先。",
        "你更看重视频会议的安静和网络。",
        "你对室内连续可用空间的依赖是持续且明确的。",
        "你固定时段居家办公。",
    ],
)
def test_an_analysts_opinion_is_not_a_tenant_statement(claim):
    assert not admissible(comparison(), claim)


@pytest.mark.parametrize(
    "line",
    [
        "如果你优先控成本和时间，我建议先看第一套。",
        "若你更看重视频会议的安静和网络，建议现场核实。",
        "我会更看重月租和通勤的差异。",
        "我倾向于先看第二套，面积更大。",
    ],
)
def test_conditional_and_advisor_opinions_are_distinct(line):
    assert admissible(comparison(), line)


def test_real_current_priority_can_be_quoted_but_a_retracted_one_cannot():
    info = comparison(租客本轮="我现在预算优先。")
    assert admissible(info, "你明确预算优先。")
    info.content.update(
        租客本轮="我更关心面积。",
        前次租客原话={"priority": "预算优先"},
        对话仅作语境=[["租客", "预算优先"]],
    )
    assert not admissible(info, "你明确预算优先。")


def desks(second=False):
    ledger = comparison(租客本轮="书桌优先，前两套对比一下，别推断网速。")
    a, b = ledger.content["可租房源核验"].values()
    a["资料未注明"] = ["书桌"]
    if second:
        b.pop("资料未注明")
        b["公开资料提及"] = ["书桌"]
    else:
        b["资料未注明"] = ["书桌"]
    return ledger


def test_tenant_priority_not_a_listing_attribute():
    assert admissible(
        desks(), "你提到书桌优先，但两套资料都未注明是否有书桌，目前无法比较这个项目。"
    )
    assert admissible(
        desks(True), "你提到书桌优先，第一套的资料里没提书桌，第二套公开资料写了有书桌。"
    )


@pytest.mark.parametrize(
    "line",
    [
        "你提到书桌优先，两套都有书桌。",
        "你提到书桌优先，第一套配有书桌。",
        "你提到电梯优先，现在无法比较这个项目。",
        "你提到书桌优先，第二套有书桌。",
    ],
)
def test_citing_a_preference_cannot_create_evidence(line):
    assert not admissible(desks(), line)


def test_clarification_can_quote_a_condition_but_cannot_promote_it_to_a_measurement():
    info = SimpleNamespace(
        content={
            "租客本轮": "想在杭州租房,采光一定要好,至少介绍上得写明。",
            "任务结果": {"动作": "guidance", "必要性未确认": True, "待澄清": "必要性"},
        }
    )
    assert admissible(info, "你提到“采光一定要好,至少介绍上得写明”,这是必须满足的条件吗？")
    assert not admissible(info, "你提到“隔音一定要好”,这是必须满足的条件吗？")
    assert not admissible(info, "你提到“采光一定要好”,所以第一套采光更好。")
    assert not admissible(info, "当前房源采光一定要好。")
