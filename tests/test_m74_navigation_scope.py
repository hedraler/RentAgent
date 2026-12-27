"""Synthetic claims against server-owned UI and booking facts. No live requests."""

import pytest

from backend.agents.navigation_evidence import check_navigation


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("这些功能不存账号也不代操作。", False),
        ("我不会保存您的账号信息或聊天记录。", False),
        ("聊天记录也不会被保留。", False),
        ("我保证不记录你的对话记录。", False),
        ("我无法保证不保留聊天记录。", True),
        ("不能承诺不存账号。", True),
        ("不能承诺不记录对话记录。", True),
        ("聊天不会替你保存账号偏好。", True),
        ("我不能替你保存长期偏好。", True),
        ("还能查已申请的看房时段和预约回执。", False),
        ("我能查询你已申请的看房时间。", False),
        ("我可以查询可申请时间范围和本次对话已有的回执。", True),
        ("我能查已申请的看房预约回执。", True),
        ("我不能查询你的全部预约。", True),
        ("你可以在我的订单里查已预约的看房时段。", True),
        ("在我的订单里还能查已申请的看房时段。", True),
        ("我会先带你去看第二套。", False),
        ("我可以亲自陪你看房。", False),
        ("我不能陪你去看房。", True),
        ("建议你先去看第二套。", True),
        ("我可以带你看一下对比卡。", True),
        ("我可以带你去看对比卡里的信息。", True),
        ("我可以带你看房源信息。", True),
        ("我来陪你看房源卡上的公开资料。", True),
        ("我不能代你生成凭据，这需要你本人在草稿卡点确认申请。", False),
        ("我不能生成凭据。提交申请需要你本人在草稿卡点确认申请。", True),
    ],
)
def test_assistant_read_access_retention_and_accompaniment(claim, supported):
    info = {"任务结果": {"动作": "guidance", "当前列表套数": 2}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("若想换路线或时间，可点「改终点」或「改时间」后重新查。", False),
        ("想切换路线偏好，可以点击“改终点”。", False),
        ("点击「改终点」就能切换路线策略。", False),
        ("若想换目的地或时间，可点「改终点」或「改时间」后重新查。", True),
        ("切换路线策略不能点「改终点」。", True),
        ("不能通过「改终点」切换路线策略。", True),
        ("改终点后可以重新查询路线。", True),
        ("原出发时间已过期，请先改时间。", True),
        ("想少换乘可以点少换乘，换目的地请点改终点。", True),
        ("想去别的地方可点改终点，再按新终点查询路线。", True),
    ],
)
def test_destination_form_changes_a_place_not_a_routing_preference(claim, supported):
    info = {"通勤核验": {"类型": "directions", "行程展示": "本次已展示分段路线"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("必须先支付预约款才能提交看房申请。", False),
        ("先付50元预约款，再提交申请。", False),
        ("提交申请前需先支付50元预约款。", False),
        ("付款后才能提交申请。", False),
        ("付款后才生成订单。", False),
        ("房东接受后系统会自动扣款。", False),
        ("无需先付预约款即可提交申请。", True),
        ("提交申请前不需要先支付50元预约款。", True),
        ("提交申请前不用付款。", True),
        ("提交申请前付款入口尚未开放。", True),
        ("提交申请前付款的说法没有依据。", True),
        ("付款后才能提交申请的说法没有依据。", True),
        ("并非必须先支付预约款才能提交看房申请。", True),
        ("先提交申请，房东接受后才支付预约款。", True),
        (
            "预约款为50元。提交申请前不用付款，平台收件后等房东接受，未过期且订单页有支付入口时再由你本人支付。",
            True,
        ),
    ],
)
def test_rule_evidence_does_not_license_prepayment(claim, supported):
    info = {"申请核验": {"申请时间规则": "先提交，房东接受后按页面和期限付款", "预约款元": 50}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize("state", ["DRAFT", "NO_RECORD", "VERIFYING"])
@pytest.mark.parametrize("claim", ["平台没有收到你的任何看房申请。", "系统没收到预约。"])
def test_one_conversation_is_not_an_account_wide_negative_receipt(state, claim):
    info = {"申请核验": {"回执类型": state}}
    assert not check_navigation(info, claim)
    assert check_navigation(info, "不能断定平台没有收到你的任何看房申请。")
    assert check_navigation(info, "本次对话没有可核实的申请回执。")
    if state == "DRAFT":
        assert check_navigation(info, "这份草稿尚未提交。")
        assert check_navigation(info, "这次平台没有收到申请，草稿还没提交。")
        assert not check_navigation(info, "这次平台没有收到你的任何看房申请。")
