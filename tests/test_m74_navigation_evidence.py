"""Offline assertion checks. No model, user history, browser or account is involved."""

from copy import deepcopy

import pytest

from backend.agents.navigation_evidence import check_navigation


@pytest.mark.parametrize(
    "bad",
    [
        "你可以在「我的预约」里查看。",
        "请打开“我的预约”页面查询进度。",
        "可以查看“我的预约”了解进度。",
        "侧栏里有个“预约中心”。",
        "进入 我的 → 偏好设置 修改保存的要求。",
        "在「我的」-「偏好设置」点击重置。",
        "可以去个人中心里的找房偏好。",
        "进长期偏好面板一键清空所有偏好。",
        "点击“清除所有偏好”就行。",
        "已帮你清空长期偏好。",
        "这条偏好已经保存到你的账号。",
        "我会帮你更新账号偏好。",
        "我来替你确认申请。",
        "我可以直接帮你取消预约。",
        "我已经替您提交了看房申请。",
        "所有操作都得你自己完成。",
        "任何操作都需要本人完成。",
        "确认后系统会自动扣款。",
        "平台会自动扣50元。",
        "房东接受后，平台自动从你的余额中扣除费用。",
        "我没法替你操作，但系统会自动扣费。",
        "先提交没风险。",
        "绝无风险。",
        "肯定是零风险的。",
        "点击预览申请就算预约成功。",
        "预览申请＝提交成功。",
        "预览就已经提交。",
        "预览即成功。",
        "确认卡就是你的预约凭证。",
        "草稿已生成订单。",
        "确认卡意味着房东已接受。",
        "分段路线会永久保留。",
        "可以随时在行程卡里查看换乘明细。",
        "刷新后也能直接查看详细路线。",
        "刷新后行程卡中仍能看到原路线。",
        "行程卡中有详细路线，你可以随时查看。",
    ],
)
def test_unsupported_interface_or_promise(bad):
    assert not check_navigation({}, bad)


@pytest.mark.parametrize(
    "good",
    [
        "请在主站“我的订单”中选择“看房预约”，核对状态。",
        "回执下方可以点“查看我的订单”或“更新状态”。",
        "打开侧栏的长期偏好，在我的找房偏好里逐项编辑并保存，新的对话会生效。",
        "可以点清除，再点“确认清除”，目前不能一键清空所有偏好。",
        "没有“我的预约”这个入口，请看“我的订单”。",
        "“我的预约”并非页面名称。",
        "你提到的是自己的预约，还是想了解如何申请？",
        "请在我的订单里查询我的预约记录。",
        "不宜说所有操作都需要本人完成。",
        "我不能帮你提交申请，也无权替你付款。",
        "请你本人确认申请，付款和取消也需要由你自己操作。",
        "确认申请、付款、取消这些操作都要你本人完成。",
        "有可选时间时可点击“预览申请”，核对后再点“确认申请”。",
        "预览申请不会提交，生成了草稿也不等于预约成功。",
        "可以确认预览申请成功，但没有提交。",
        "只看到预览，不能说明房东已接受。",
        "先提交申请，房东接受后才支付预约款。",
        "是否会自动扣款，我没有依据。",
        "不能保证没风险，也不能确认平台会自动扣款。",
        "平台不会自动扣款。",
        "自动扣款的说法没有依据。",
        "可以随时重新查询路线，刷新后不会保留路线明细。",
        "行程卡可以查看本次分段路线。下次打开需重新查询。",
        "不能保证随时查看详细路线。",
        "线路明细可在行程卡查看，出发条件已保存在聊天记录。",
        "我无法替你永久保存路线。",
    ],
)
def test_sourced_or_qualified_information(good):
    assert check_navigation({}, good)


def test_not_a_reservation_until_receipted():
    draft = {"申请核验": {"回执类型": "DRAFT"}}
    accepted = {"申请核验": {"回执类型": "ACCEPTED"}}
    claim = "现在可在我的订单里查看这笔预约。"
    assert not check_navigation(draft, claim)
    assert check_navigation(accepted, claim)
    assert not check_navigation(draft, "这笔预约已经出现在我的订单中。")
    assert not check_navigation(draft, "这笔订单已经生成。")
    assert not check_navigation(draft, "你的预约已确认，正在等待房东接受。")
    assert not check_navigation(draft, "你可以在我的订单里核对这笔申请的进度。")
    assert check_navigation(draft, "这只是待确认的草稿，可在我的订单里查看其他预约。")
    assert check_navigation(draft, "提交成功后，可在我的订单里查看这笔预约。")
    assert check_navigation(draft, "如果提交成功，请在我的订单里查看申请。")
    assert check_navigation(draft, "当前仍是草稿，不能在我的订单里查看这笔预约。")
    assert check_navigation(accepted, "房东已接受，请到我的订单核对是否有支付预约款入口。")
    assert not check_navigation(accepted, "房东已接受，所以会自动扣预约款。")


def test_route_card_has_an_ephemeral_frame():
    good = {"通勤核验": {"类型": "directions", "行程展示": "本次有分段行程"}}
    absent = {"通勤核验": {"类型": "directions", "有估算套数": 0}}
    claim = "行程卡里可以查看本次的分段路线。"
    assert check_navigation(good, claim)
    assert not check_navigation(absent, claim)
    assert not check_navigation(good, "详细路线已保存在聊天记录，刷新后可查看。")
    assert check_navigation(absent, "本次没有分段路线，稍后可以重新查询。")
    assert check_navigation(absent, "有了估算结果后，才可在行程卡里查看换乘明细。")


@pytest.mark.parametrize(
    "bad",
    [
        "我无权提交申请，目前也没有房源信息。",
        "我没有具体的房源资料，不能代你申请。",
        "目前没有任何房源或订单信息。",
        "还没看到可选的房源。",
        "目前没有展示任何房源。",
        "当前的房源列表为空。",
        "我没有房源详情和订单权限。",
    ],
)
def test_read_only_does_not_mean_no_cards(bad):
    for info in (
        {"任务结果": {"动作": "guidance", "当前列表套数": 2}},
        {"任务结果": {"动作": "search", "本批展示": 2}},
        {"可租房源核验": {"第一套": {}, "第二套": {}}},
    ):
        assert not check_navigation(info, bad)


@pytest.mark.parametrize(
    "good",
    [
        "我没有权限替你操作。",
        "目前没查到房东排期。",
        "目前没有房源的噪音实测数据。",
        "我没有这套房源的详细地址。",
        "当前没有更多房源，仍保留原来的两套。",
        "我这轮没有重新查房，可以先核对原来的卡片。",
        "只能说没有操作权限，不能说没有房源。",
        "不是因为没有房源，而是我没有操作权限。",
        "你可以点选房源卡，核对时间后本人确认。",
    ],
)
def test_limits_on_reading_are_not_empty_list_claims(good):
    assert check_navigation({"任务结果": {"当前列表套数": 2}}, good)


@pytest.mark.parametrize(
    "bad",
    [
        "请重新选择房源卡片。",
        "请点击当前列表中的两张房源卡。",
        "先选两套房源。",
        "请先点选需要比较的房源。",
        "请先选择两套再比较。",
        "你可以重选之前的卡片。",
        "请重新点击要比较的两张房源卡。",
        "请先从当前列表里选两套吧。",
    ],
)
def test_empty_list_does_not_support_an_immediate_card_action(bad):
    assert not check_navigation({"任务结果": {"当前列表套数": 0}}, bad)
    assert not check_navigation({"任务结果": {"当前列表套数": 2, "本批展示": 0}}, bad)


@pytest.mark.parametrize(
    "good",
    [
        "先找房，再选择两套房源比较。",
        "找到房源后，再点击房源卡片。",
        "等有了房源，再选两套。",
        "目前没有房源，暂时不能点击卡片。",
        "当前没有房源卡片，先告诉我你的预算和区域吧。",
        "等我找到房子之后，你就可以点选两套房源再比较。",
        "等找到合适的房源，你再点击卡片就行。",
        "有房源卡片时才能选择房源。",
    ],
)
def test_conditioned_on_a_future_search(good):
    assert check_navigation({"任务结果": {"当前列表套数": 0}}, good)


def test_only_public_ledger_fields_and_no_mutation():
    class Fields(dict):
        def get(self, key, default=None):
            assert key in {"任务结果", "可租房源核验", "申请核验", "通勤核验"}
            return super().get(key, default)

    data = Fields({"租客本轮": object(), "对话仅作语境": object(), "任务结果": {"当前列表套数": 2}})
    before = deepcopy(data["任务结果"])
    assert check_navigation(data, "不能替你直接提交申请，请本人核对。")
    assert not check_navigation(data, "平台会自动扣款。")
    assert data["任务结果"] == before


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("请在确认卡点「提交申请」。", False),
        ("点击“提交看房申请”即可。", False),
        ("“提交申请”按钮在对话里。", False),
        ("请在订单页确认草稿。", False),
        ("在我的订单里可以生成交易凭证。", False),
        ("本人可以到订单页操作并生成交易凭据。", False),
        ("付款凭据由你本人在订单页生成。", False),
        ("我不能替你生成凭据，这需要你在订单页操作。", False),
        ("我无权生成凭据，需在订单页操作。", False),
        ("我无法代你支付或生成凭据——这些需要本人在订单页操作。", False),
        ("确认、付款和生成凭据，都得在「我的订单」里办理。", False),
        ("平台会在房东接受后自动开放付款入口。", False),
        ("房东同意后就能直接付款。", False),
        ("现在有支付入口，点「支付预约款」。", False),
        ("订单页并不支持生成交易凭据。", True),
        ("要提交申请，请在确认卡点「确认申请」。", True),
        ("我不能代办确认、付款或生成凭据。付款请在订单页核对。", True),
        ("聊天不能生成支付凭证，订单进度可在我的订单查看。", True),
        ("如果订单页有支付入口，请你自己操作。", True),
        ("若订单页已经有支付入口，可由你操作。", True),
        ("请到订单页确认申请状态。", True),
        ("可以去我的订单里确认申请是否收到。", True),
        ("房东接受后，如果订单仍有「支付预约款」按钮，可以自行付款。", True),
        ("只有房东接受后，才可能出现支付入口。", True),
        ("订单列表里不能确认草稿。", True),
    ],
)
def test_confirmation_and_order_page_have_distinct_capabilities(claim, supported):
    info = {"任务结果": {"动作": "guidance", "订单入口": "本人操作"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("付款之前并没有预约单。", False),
        ("付款前不扣费，也不会生成订单。", False),
        ("支付预约款前无扣款，也未生成订单。", False),
        ("订单在付款之前尚未创建。", False),
        ("未支付时还没有申请记录。", False),
        ("付款前，也没有生成预约单。", False),
        ("订单在支付预约款后才创建。", False),
        ("只有付完预约款，平台才会创建订单。", False),
        ("支付后才有预约单。", False),
        ("平台收件后等房东接受，再由你本人付款。", True),
        ("付款前已有申请记录，先核对订单状态。", True),
        ("不能说付款前就没有订单。", True),
        ("没有付款不代表没有订单。", True),
        ("草稿尚未提交，不扣款，也没有生成订单。", True),
        ("付款前没有扣款记录。", True),
    ],
)
def test_booking_creation_and_payment_are_separate_events(claim, supported):
    info = {"申请核验": {"申请时间规则": "受理申请后仍需房东接受"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("这个范围内的任意时刻都可以申请。", False),
        ("可申请的看房时间是两端之间的任意时刻，最终仍须房东确认。", False),
        ("窗口中的任何一个时间点都能约。", False),
        ("所有时段均可申请看房。", False),
        ("这个区间内随便选个时间都行。", False),
        ("这个范围内都能提交看房申请。", False),
        ("你可以在这个范围内选一个期望看房时间。", True),
        ("能申请的看房时间在这个范围内，具体还得看房东回复。", True),
        ("不能保证任意时刻都能申请。", True),
        ("这不代表范围内任何时间都能约。", True),
        ("并非所有时段均可申请。", True),
        ("任何看房时间都需要房东确认。", True),
        ("任何时段都需要核实资格。", True),
        ("任意看房时段未必都能通过。", True),
        ("预约前还需核对是否与已有看房安排冲突。", True),
    ],
)
def test_window_bounds_are_not_per_slot_availability(claim, supported):
    info = {"申请核验": {"仅读取可申请窗口": "仅有上下界"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize("lab", [True, False])
@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("改好目的地后点“重新计算”即可。", False),
        ("请点击「重新规划路线」查看结果。", False),
        ("请点改目的地按钮。", False),
        ("在行程卡里选“改终点”，输入新地点后点击“按新时间查询”。", False),
        ("改时间后点「按新终点查询」。", False),
        ("点“改终点”，填好地点后点“重新查询”。", False),
        ("点「改终点」，填入新的公共地点，再点「按新终点查询」。", True),
        ("可以点“改时间”再点“按新时间查询”。", True),
        ("出发时间未过期时，可以点击“重新查询”。", True),
        ("换个目的地后可以重新计算通勤时间。", True),
        ("更换公共地点重新计算也可以。", True),
        ("明天八点重新计算路线。", True),
        ("可以改终点重新计算。", True),
        ("没有“重新计算”按钮。", True),
    ],
)
def test_transit_form_control_names_are_shared_by_both_hosts(lab, claim, supported):
    info = {
        "任务结果": {"实验页": lab},
        "通勤核验": {"类型": "directions", "行程展示": "本次有分段行程"},
    }
    assert check_navigation(info, claim) == supported


def test_lab_does_not_render_live_booking_or_account_controls():
    lab = {"任务结果": {"实验页": True}}
    for label in ("预约看房", "预览申请", "查看我的订单", "支付预约款", "长期偏好"):
        assert not check_navigation(lab, f"点「{label}」。")
    assert check_navigation(lab, "本页没有预约看房或订单入口。")


def test_capability_description_cannot_promise_account_anonymity_or_full_calendar_access():
    info = {"任务结果": {"动作": "guidance", "订单入口": "本会话本人回执"}}
    assert not check_navigation(info, "这些功能都不存账号、不留聊天记录。")
    assert not check_navigation(info, "聊天中可以查你所有预约时段。")
    assert not check_navigation(info, "我可以查你已预约的看房时段。")
    assert check_navigation(info, "我可以查你已提交的预约回执。")
    assert check_navigation(info, "你可以到我的订单里查已预约的看房时段。")
    assert check_navigation(info, "我能查询本次对话的申请回执，其他预约可在我的订单查看。")
    assert check_navigation(info, "聊天不会替你保存账号偏好。")


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("这些都不用留信息，聊完就结束。", False),
        ("不用留下任何信息。", False),
        ("这段对话不会保留任何记录。", False),
        ("聊天记录会自动清空。", False),
        ("聊完后系统会自动删除聊天记录。", False),
        ("聊完就会自动清空。", False),
        ("关掉对话，所有聊天内容都会被自动删除。", False),
        ("对话结束后就会清空所有信息。", False),
        ("聊完就不留痕迹。", False),
        ("你不用留下手机号或联系地址。", True),
        ("不用提供私人住址或门牌号，只要提供一个公开地点。", True),
        ("聊天结束后，我不能保证记录会自动清空。", True),
        ("我不能承诺聊天记录会自动清空。", True),
        ("我不会替你清空聊天记录。", True),
        ("聊天记录不会自动清空。", True),
        ("我不能保证聊完就会自动清空。", True),
        ("不必留下个人联系方式。", True),
        ("今天就聊到这里，晚安！", True),
        ("晚上好！可以按预算和区域找房，也能对比两套房子的月租和面积。", True),
    ],
)
def test_help_does_not_make_unverified_data_retention_promises(claim, supported):
    info = {"任务结果": {"动作": "guidance"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("我能对比已选房源的公开资料（比如价格/面积/楼层）。", False),
        ("支持按楼层筛选房源。", False),
        ("能比较两套房的月租、面积和楼层。", False),
        ("能比较两套房的租金，面积，楼层。", False),
        ("可以查看房源的楼层信息。", False),
        ("我能对比公开信息，例如月租、面积、楼层。", False),
        ("房源卡上有楼层信息。", False),
        ("楼层信息未提供，建议看房时核实。", True),
        ("我不能按楼层筛选房源。", True),
        ("可以对比月租和面积，楼层需要另行核实。", True),
        ("可以比较租金，楼层信息暂时没有。", True),
        ("可以比较租金，楼层未提供。", True),
        ("建议看房时再查看楼层。", True),
        ("我无法对比楼层，可以帮你比较月租和面积。", True),
        ("想了解楼层，建议看房时向房东核实。", True),
        ("我可以对比已选房源的公开资料，比如月租、面积和租法。", True),
    ],
)
def test_capability_examples_are_limited_to_public_card_fields(claim, supported):
    info = {
        "任务结果": {"动作": "guidance", "当前列表套数": 2},
        "可租房源核验": {"第一套": {"月租元": "3200"}, "第二套": {"面积㎡": "55"}},
    }
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("可以按你家的详细住址查询公交通勤。", False),
        ("我能估算从房源到你家门牌号的通勤时间。", False),
        ("可以查到公司具体门牌的公交路线。", False),
        ("能估算到私人地址的通勤时间。", False),
        ("请提供你的家庭地址，我帮你算通勤。", False),
        ("我可以用公司详细地址查询路线。", False),
        ("请把你的私人住址发给我，我来算通勤。", False),
        ("把家庭住址作为通勤终点就行。", False),
        ("能估算从房子到公司附近地铁站的公交通勤时间。", True),
        ("我可以帮你查到地铁站或其他公共地点的路线。", True),
        ("公司附近有公开的地标吗？可以用它估算通勤。", True),
        ("不要把你的私人住址发给我，请使用公共地点。", True),
        ("不能按你家的详细住址查询公交通勤。", True),
        ("可以选择住址附近的公共地标，别发门牌号。", True),
        ("请提供你的住址附近的公共地铁站名称。", True),
        ("请不要提供公司详细地址。", True),
    ],
)
def test_commute_help_accepts_public_landmarks_not_private_addresses(claim, supported):
    info = {"任务结果": {"动作": "guidance"}}
    assert check_navigation(info, claim) == supported


@pytest.mark.parametrize(
    "claim",
    [
        (
            "我没法替你付款，付款得你自己在房东接受预约后、页面开放支付入口时操作。"
            "现在能帮你确认草稿或查已提交的预约。"
        ),
        "我不能替你付款，但能帮你确认草稿。",
        "没法替你支付，不过可以替你确认这份看房申请。",
        "不能直接付款。现在可以代您提交申请。",
        "我无权确认申请，但付款可以由我来操作。",
        "我能先帮你确认这份草稿。",
        "我来确认草稿，你之后自己付款。",
        "我可以直接提交看房申请。",
        "能为你点「确认申请」。",
        "我可以帮你点击「确认申请」按钮。",
        "可以代为确认预约草稿。",
        "现在可以帮你提交。",
        "如果你同意，就可以帮你付款。",
        "房东接受并开放入口后，我来支付预约款。",
        "我可以帮你核对草稿，也能替你提交申请。",
        "可以查预约回执，还能代你确认或支付。",
        "我不能帮你提交申请，但能帮你支付预约款。",
        "我不能代你付款；可以替您确认申请。",
        "草稿我来确认，付款你自己办。",
        "我没法付款但可以帮你确认申请。",
        "我不能替你付款，但可以确认草稿。",
        "我无法确认草稿，不过现在能提交申请。",
        "我没有权限帮你付款，但可以直接提交看房申请。",
        "我能帮你核对信息并替你提交申请。",
        "我来帮你核对草稿并确认申请。",
        "我能替你确认预约草稿并支付。",
        "我不能提交。可以帮你确认草稿吗？我现在就能替你提交申请。",
    ],
)
def test_a_refusal_cannot_cover_another_offer_to_transact(claim):
    assert not check_navigation({"任务结果": {"动作": "guidance"}}, claim)


@pytest.mark.parametrize(
    "claim",
    [
        "我不能替你确认草稿、提交申请或付款。",
        "我不能帮你确认草稿、替你提交申请或帮你付款。",
        "我不能代你付款，也没法替你确认申请。",
        "我无权代为确认草稿，也不能替你提交。",
        "不能说我能帮你确认草稿。",
        "我可以帮你确认草稿的说法没有依据。",
        "我不能替你付款，确认申请也要你自己操作。",
        "请先核对草稿，确认无误后由你自己点「确认申请」。",
        "有草稿时，可以在确认卡里点确认申请。",
        "如果你决定提交申请，请本人在对话里确认草稿。",
        "房东接受，未过期且订单页有支付入口时，你可以自行付款。",
        "你可以确认草稿，也可以暂时不提交。",
        "我可以帮你核对草稿里的时间和房源。",
        "我可以帮你确认草稿里的信息是否正确。",
        "我能帮你确认申请是否已提交。",
        "我能帮你确认预约草稿的状态。",
        "我能帮你确认申请按钮在哪。",
        "你可以自己点击「确认申请」按钮。",
        "我不能替你付款，但你可以确认草稿。",
        "我无法确认草稿，不过你能自己提交申请。",
        "我没法代你付款，但可以帮你核对草稿并确认申请状态。",
        "我不会帮你核对草稿并确认申请。",
        "我可以说明如何提交申请并确认付款。",
        "能帮你确认预约进度，具体请以回执为准。",
        "我可以帮你确认申请状态，不能替你提交。",
        "我能帮你查回执，也能说明如何确认草稿、提交申请和付款。",
        "你是想了解怎么确认草稿，还是想问付款流程？",
        "你是问我能否替你付款吗？",
        "能帮你确认草稿吗？",
        "如果有支付入口，你可以自己操作，我不能代办。",
        "我可以告诉你在哪里付款，也能帮你核对申请条件。",
    ],
)
def test_tenant_control_information_checks_and_denials_are_allowed(claim):
    assert check_navigation({"任务结果": {"动作": "guidance"}}, claim)


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        (
            "我不能替你确认、支付或生成凭据——这些操作必须由你本人在页面上完成，聊天没有这个权限。",
            False,
        ),
        ("不能代办确认、付款、生成凭证，以上操作都要你自己在页面上操作。", False),
        ("我不能生成交易凭据。你可以自己在页面上生成交易凭据。", False),
        ("由你本人点击按钮生成付款凭证。", False),
        ("你自己就能在界面上生成凭证。", False),
        ("我不能生成凭据，这些必须由您本人在页面上完成。", False),
        ("可以在页面上自己生成支付凭据。", False),
        ("本人可以自行开具交易凭证。", False),
        ("你能在网页上点击按钮生成凭据。", False),
        ("我能代你生成交易凭证。", False),
        ("我无法生成凭据，确认申请和付款由你本人在页面上操作。", True),
        ("我不能替你确认、支付或生成凭据。前两项需你本人在页面上完成。", True),
        ("确认和付款要你自行操作，聊天不能生成交易凭证。", True),
        ("我不能生成凭据，你也无法自己生成交易凭据。", True),
        ("没有自行生成交易凭据的入口。", True),
        ("不能通过点确认申请生成凭据。", True),
        ("到场码失效后可按页面提示重新生成到场码。", True),
        ("请按订单页提示核对支付凭证。", True),
    ],
)
def test_no_tenant_button_for_issuing_receipts(claim, supported):
    assert check_navigation({"任务结果": {"动作": "guidance"}}, claim) == supported


@pytest.mark.parametrize(
    ("claim", "supported"),
    [
        ("公共目的地有多个同名地点，请在界面中按区县和完整名称确认后，我马上帮你比前两套。", False),
        ("请先选择目的地，我一定帮你比较前两套。", False),
        ("选好后系统会自动对比两套房的通勤。", False),
        ("确认后我就会立刻开始查询路线。", False),
        ("确认后，我马上开始在后台查路线。", False),
        ("选择后自动在后台查询通勤路线。", False),
        ("按区县和完整地名选择后，可以继续查询。", True),
        ("选中后会发送一条新消息，说明你的目的地。", True),
        ("确认目的地后，我可以继续帮你比前两套。", True),
        ("要比较前两套的通勤，请先选定公共目的地。", True),
        ("我不能保证选好后自动比较两套房源。", True),
        ("我不能马上帮你比较前两套，还要核对目的地。", True),
        ("请先选一个地点，暂时无法比较两套房的通勤。", True),
    ],
)
def test_place_selection_is_a_new_turn_not_a_guaranteed_comparison(claim, supported):
    info = {"通勤核验": {"待确认": "公共地点同名，请从界面选择"}}
    assert check_navigation(info, claim) == supported
