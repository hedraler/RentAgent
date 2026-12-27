"""Fact limits for user-facing claims about the Windows tenant UI.

Only the proposed answer is inspected. Evidence is read from server-owned
fields, never from the tenant's words, quoted history or a model's plan.
A pass does not authorize an operation or replace the independent review.
"""

from __future__ import annotations

import re
import unicodedata

# Qualifiers apply to the particular assertion, not to every claim in a turn.
# E.g. a refusal to pay cannot excuse a separate promise of zero risk.
_DENIAL = re.compile(
    r"(?:不代表|不等于|不意味着|并非|并不是|不是|不表示|不支持|不允许|并无|没有|"
    r"不能|无法|没法|不会|不应|不宜|不能够|无权|没有权限|不可以|不|未|别|不要|无需|不必|"
    r"未必|未见|不确定|是否|能否|会不会|有没有|不能说|并没有)"
    r"(?:直接|主动|替你|帮你|为你|代你|说明|确认|断定|表示|判断|宣称|承诺|"
    r"证明|保证|推断|认定|说|有|一定|就|可以|可|能|会|是|系统|平台|支持|通过|在|去|因为){0,4}$"
)
_DISPUTED = re.compile(
    r"^(?:的说法|这一说法|这种说法|这个说法|的承诺|这个入口|这个页面)?"
    r"(?:不成立|没有依据|并无依据|无法保证|无法确认|未获证实|是错误的|不准确|不存在|吗$)"
)


def _asserts(
    pattern: re.Pattern[str], clause: str, *, condition: re.Pattern[str] | None = None
) -> bool:
    for match in pattern.finditer(clause):
        before = clause[max(0, match.start() - 24) : match.start()]
        if condition and condition.search(before):
            continue
        if not _DENIAL.search(before) and not _DISPUTED.match(clause[match.end() :]):
            return True
    return False


# HistorySidebar → OrdersPage / Preferences. Check instructions and labels,
# not every mention of a person's own reservation or a preference.
_FALSE_PAGE = r"(?:我的预约单?|我的看房预约|预约中心|偏好设置|我的偏好(?:设置)?)"
_QUOTED_LINK = re.compile(rf"""(?:查看|查找|找到|看)[「『“‘《"']{_FALSE_PAGE}[」』”’》"']""")
_BAD_LINK = re.compile(
    r"(?:长按|左滑|右滑|双击|滑动)(?:想|要|删|除|的|每|条|单|一|某|个|已|保存|任意|对应|这|该|找房|长期){0,10}(?:喜好|偏好|选项)"
    r"|"
    r"(?:进入|前往|打开|点击|点开|转到|跳转至|选择|在|到|去|从|通过)"
    rf"(?:平台|主站|侧栏|菜单|设置|的|里|中|入口){{0,3}}{_FALSE_PAGE}"
    rf"|(?:侧栏|菜单|主站)(?:里|中)?有个?{_FALSE_PAGE}"
    rf"|{_FALSE_PAGE}(?:页面|页签|界面|菜单|模块|入口|按钮|选项|面板|栏目|标签|一栏|里|中|内)"
    r"|(?:我的|个人中心|账号设置|个人设置)(?:[-/→>·—:]+|里的?|中的?|下的?)"
    r"(?:偏好设置|长期偏好|找房偏好|预约管理|我的预约|预约记录)"
    r"|(?:点击|按下|选择|点开)(?:一键清空|清空全部|全部清除|清除所有)(?:长期|找房)?偏好"
    r"|(?:一键|批量|一次性)(?:清空|删除|清除|重置)(?:所有|全部|已保存的)?(?:长期|找房)?偏好"
    r"|(?:长期偏好|找房偏好)(?:中|里|可|可以|能|支持|面板){0,3}(?:一键|批量)(?:清空|删除|清除|重置)"
)
_AUTO_CHARGE_OR_GUARANTEE = re.compile(
    r"(?:无需担心|没有|不会有|不存在|暂无|毫无|避免)(?:任何)?(?:迟到|超时|延误|误点)风险"
    r"|(?:需|必须|得|先|要|并|已)(?:先|完成|真实|正式|要)?(?:签署?|签订|签好|签完)(?:租房|租赁|看房)?合同"
    r"|"
    r"(?:支付|付款|缴纳)(?:了|成功|完成|预约款|以后|后|才|就|正式|自动|会|即){1,6}"
    r"(?:订单(?:生成|成立|创建)|(?:生成|创建)(?:了|看房|预约){0,3}订单)"
    r"|"
    r"(?:确认|接受|同意|通过|申请|提交)(?:房东|后|以后|了|才|就|再|即|会|将){0,4}(?:扣款|扣费|扣钱)"
    r"|(?:锁住|锁定|保留|保证|确保)(?:了|你的|看房|申请|该|这个){0,3}(?:档期|排期|时段|名额)"
    r"|"
    r"自动(?:从.{1,10}?(?:中|里)?)?(?:扣除|扣款|扣费|扣钱|扣取|扣走|划扣|划款|代扣|收取|支付|付款|扣(?=\d))"
    r"|(?:代扣|自动扣)(?:预约款|费用|房租|租金|款项|款)"
    r"|(?:没(?:有)?|毫无|绝无|不存在|不会有|没有任何|完全无)(?:任何|一点|什么|丝毫|一丁点)?风险"
    r"|(?:零|0)风险|(?:绝对|百分之百|100%)安全"
)
_BY_AGENT = r"(?:帮|代|为|替)[你您]"
_BAD_AUTHORITY = re.compile(
    r"(?:咱们|我们|我跟你|我陪你|我俩)(?:就|再|来|可以|一起|到时|先|直接|帮你|陪你){0,4}"
    r"(?:约个|约下|约好|去看房|实地看房|现场看房|一起去|到现场|现场见)"
    r"|(?:我|本助手)(?:来|可以|可|能|将|会|先|直接|亲自){0,4}(?:陪|带)[你您]"
    r"(?:一起|到现场|实地|去){0,3}看(?:房(?!源)|第[一二三123]套|这套|那套)"
    r"|"
    r"(?:我|本助手|系统)(?:来|可以|可|能|将|会|直接|代为|替你|替您|帮您|为你|帮你|负责){1,5}"
    r"(?:代选|点选|选中|安排带看|安排看房|约看房|预约看房|代约)"
    r"|"
    r"(?:会|将|可以|保证|负责)(?:在有结果后|向你|给你|为你|帮你|及时|主动|自动|马上|立即|第一时间|另行|再|持续|实时){0,5}"
    r"(?:通知你|通知您|推送|同步给|同步通知|更新给|提醒你|跟进|告知你|发给你|及时同步|主动同步|自动同步)"
    r"|"
    r"(?:所有|全部|任何|一切)的?(?:操作|事情|功能)(?:都|均)?(?:必须|需要|需|得|只能|应当|应|由)由?"
    r"(?:(?:你|您|租客|用户)(?:自己|亲自|本人)|本人)"
    r"|所有(?:交易)?操作(?:都|均)?(?:只能|可|都要|都得|需|需要|应当|必须)?在我的订单"
    r"|我的订单(?:里|中|页面|的看房预约){0,3}(?:点|点击|核对|提交|通过|确认){1,3}(?:这份|这笔|看房|预览)?(?:草稿|确认申请(?!状态|进度|是否|结果))"
)
_SAVED_PREFERENCES = re.compile(
    r"(?:已经|已|这次|本次)(?:我|为您|替你|替您|帮你|帮您|为你|成功|自动|永久){0,4}"
    r"(?:存好了?|保存好了?|保存了|记住了|记好了|写入账户|写入账号|同步到账号)"
    r"|"
    r"(?:跨会话|账号|长久|长期|保存|你|的|找房){0,4}(?:喜好|偏好)(?:不支持|不能|无法|不可)(?:手动|自行|由你|直接|自己){0,3}(?:清除|删除)"
    r"|"
    rf"(?:(?:我|系统|平台)(?:这边|会|可以|自动|已|已经|{_BY_AGENT}|直接){{1,4}}"
    rf"|(?:已经|已|会|可以)(?:{_BY_AGENT}|自动))"
    r"(?:保存|写入|删除|清除|清空|修改|更新|设置)(?:了|你的|您的|全部|所有){0,3}(?:长期|账号|找房)偏好"
    r"|(?:长期偏好|账号偏好)(?:已|已经|会|由我|自动|被我|成功|帮你){1,4}(?:修改|更新|保存|清空|清除|删除)"
    r"|偏好(?:已经|已|会自动)(?:保存|同步|写入)(?:到|在|至)?(?:你的|您的)?(?:账号|账户)"
)
_PREVIEW_SUCCESS = re.compile(
    r"(?:预览申请|申请预览|预览(?!申请成功)|待确认草稿|草稿|确认卡)"
    r"(?:成功|完成|之后|后|了|就|即|是|即为|会|已经|已|直接|也|等于|表示|代表|意味着|算作|算|视为|视同|相当于|=){0,6}"
    r"(?:预约成功|成功预约|约好|约上|下单成功|提交(?:了)?(?:申请|预约)|提交成功|已提交|"
    r"申请成功|生成(?:了)?订单|房东(?:已|已经)?(?:接受|确认)|锁定(?:了)?(?:房源|时段)|"
    r"(?:你的|您的)?预约凭证|提交$|(?:即|等于|代表)成功)"
)
# A pending operation is not proof that an order exists. A tenant can still
# check other orders, or be told how to look up this one *after* submission.
_ORDER_EXISTS = re.compile(
    r"(?:平台|系统|房东)(?:已|已经|只|仅|正式|成功){0,4}(?:收到|收件|受理|接收)(?:你|的|这个|了|待|看房|预约|确认|申请){0,9}草稿"
    r"|我的订单(?:里|中|内|下|看房预约|里点|和|核对|并|即可|可|再|去|查看|确认|→|[-/]){0,8}提交"
    r"|"
    r"(?:订单|预约单)(?:已|已经|现已)(?:成功)?(?:生成|创建|成立|生效)"
    r"|(?:已|已经)(?:为你|成功|帮你){0,2}(?:生成|创建)了?(?:该|本次|这笔|正式)?(?:预约单|订单)"
    r"|(?:这笔|本次|当前|该)?(?:草稿|申请|预约)(?:已|已经|可以|可|能)?(?:在|进入|出现在|显示在)我的订单"
    r"|我的订单(?:里|中|内|下|可以|可|能|就|已|已经|直接){0,5}"
    r"(?:查看|看到|查到|找到|显示|确认|支付|查询|核对|看)(?:这笔|本次|当前|该|你的|这份|这个|这张){0,2}"
    r"(?:预约草稿|草稿|申请|预约单|订单|预约)"
    r"|(?:你的|您的|这笔|本次|该)(?:看房)?预约(?:已|已经)(?:确认|成功|生效)"
)
_AFTER_SUBMISSION = re.compile(
    r"(?:确认申请|提交申请|提交|生成订单|收到回执|平台收件)(?:成功)?(?:之|以)?后"
    r"|(?:如果|若|假如)(?:这笔|这次|该|你的)?(?:申请|预约|订单)?(?:已|已经)?(?:生成|提交|受理)"
)
_ROUTE = re.compile(r"行程卡|行程明细|路线|换乘明细|换乘详情|分段行程|通勤详情")
_PERSISTENT = re.compile(
    r"(?:随时|永久|一直|长期|永远)(?:都|可|能|可以|随时|在|从|这里|行程卡|卡片|历史记录|中|里|直接|回来){0,6}"
    r"(?:查看|查阅|回看|翻看|看到|保存|保留|展示|显示|查$)"
    r"|(?:保存|保留)(?:在)?(?:历史记录|聊天记录|历史消息|对话历史|会话历史)"
    r"|(?:刷新|重开|重新打开|下次打开)(?:页面|会话|对话|网页|之后|后|也|仍|还|能|可|可以|直接|依然|行程卡|中){1,7}"
    r"(?:看到|查看|回看|保留|显示)"
)
_ROUTE_DISPLAY = re.compile(
    r"行程卡(?:上|里|中|内|已经|已|会|可以|可|能|有|提供|显示|列出|展示|查看|看到|了|详细的|本次的?){1,7}"
    r"(?:分段|详细路线|具体路线|路线明细|换乘明细|换乘详情|上下车站)"
    r"|(?:分段路线|换乘明细|路线详情|详细路线)(?:已|已经|都|显示|展示|列|可|以|在|了){1,6}行程卡"
)
_AFTER_ROUTE = re.compile(
    r"(?:有了|如果有|若有|查到|取得|拿到|获得)(?:估算|通勤|行程|分段|路线|的|明细|结果){1,4}"
    r"|(?:重新查询|查询成功|核实路线)(?:之|以)?后"
)

# An authorized search with zero matches differs from a turn which did not
# search at all. An empty projection alone says nothing about history.
_NO_LISTINGS = re.compile(
    r"(?:房子|卡片|房源)(?:都|还|也|根本){0,3}(?:没看到|没看见|没有显示|没显示|没展示|看不到|没找到)"
    r"|"
    r"(?:没看到|看不到|没找到|没查到|没搜到|没拿到|没提供|没展示|没有|暂无|缺少|无|没)"
    r"(?:可供选择的|可选的?|可用的?|展示的?|任何|具体的?|相关的?|一套|一张|可操作的?|可核验的?|可查看的?|可供比较的?){0,3}"
    r"(?:房源(?:信息|资料|卡片|卡|列表|数据|详情)?|房子|房屋信息|卡片)"
    r"(?=$|可以|可供|可用|可选|能|供|来|用于|进行|因此|所以|以及|或|和|也|了|才不能)"
    r"|(?:房源|卡片)(?:列表)?(?:当前|目前|现在|仍|还是|是|为){0,3}空的?$"
)
_FILTER_COMMIT = re.compile(
    r"(?:预算|租金|月租|上限|下限|价格|面积)(?:已|已经|成功|刚才|帮你|为你|现在|先){0,3}"
    r"(?:上调|下调|提高|降低|调高|调低|涨|加|减|放宽|调|改|调整|更新|设置)(?:到|为|了|至|成)"
    r"|(?:已经|已|成功)(?:替你|为你|帮你|把|将|重新|按要求){0,4}(?:修改|改好|更新|上调|下调|调整|放宽|加上)"
    r"(?:了|好|你|的|月租|找房){0,4}(?:预算|上限|下限|筛选|条件|租金)"
)
_ABSENT_ACCOUNT_RESULT = re.compile(
    r"我的订单(?:里|中|内|下|也|仍|一直|还|目前|没有|看房预约|→|[-/]){0,6}"
    r"(?:找不到|查不到|看不到|没有|暂无|没显示|没找到|已显示|显示|已有|有|查到|为)"
    r"|(?:查不到|没查到|查到|没有找到|未找到|没有|未见|不存在)(?:你|您|的|这笔|当前|任何|已提交的|相关|看房){1,6}(?:预约|申请|订单)"
    r"|(?:这笔|你的|这次|您的)(?:申请|看房申请|订单|预约)(?:已经|已|仍然|还在|正|正在)?(?:提交|成交|通过|取消|受理|接受|付款|支付|确认)"
)
_LAB_CONTROLS = re.compile(
    r"(?:点|点击|去|到|在|打开|通过|进入)(?:侧栏|本页|界面|菜单|这里|点开|的){0,3}"
    r"(?:查看我的订单|我的订单|看房预约|预约看房|预览申请|确认申请|支付预约款|长期偏好|看房日历|确认清除)"
)
# A confirmation card has exactly one transaction capability. The payment
# action lives on an eligible order and the agent cannot mint a receipt.
_CARD_MONEY = re.compile(
    r"(?:在|到|通过|点|点击|用)?(?:确认申请|确认卡|确认申请卡片?|申请确认卡片?)"
    r"(?:里|中|内|来|就|能|即可|就能|可以|就可以|直接|本人|自己|操作|完成|上){0,5}"
    r"(?:付款|支付|付预约款|生成凭据|生成凭证)"
    r"|(?:支付|付款|生成凭据|生成凭证).{0,22}?(?:在|到|通过)(?:确认申请|确认卡)(?:卡片?)?(?:上|里|中|内)操作"
    r"|(?:付款|支付)(?:之)?前(?:没有|无|不收)(?:任何)?费用"
    r"|(?:看房|预约|申请)(?:全程|均为|都)?(?:零|0)费用"
)
_PICK_NOW = re.compile(
    r"(?:重新|再次|点选|点击|点开|勾选|选中|选择|选定|挑选|先选|重选|再选|列表[中里]选)"
    r"(?:点选|点击|勾选|选择|选中|选|出|一下|上面|以上|当前|之前|已有|刚才|列表[中里]|"
    r"(?:你|您)?(?:需要|希望|想要|想|要)(?:对比|比较|看|预约|了解)的|的|那|这|第|[一两二三123]|个|张|套){0,8}"
    r"(?:房源|房子|房屋|卡片|套房?|房源卡)"
    r"|(?:重新|再次)(?:点选|选中|选择|选)(?:一下)?$"
)
_AFTER_SEARCH = re.compile(
    r"(?:先|等|待|如果|若|当|有了)(?:你|您|我|帮你|给你|为你|我们|先|能|有了?|展示|搜到|找到|查到|看到|搜索|查找|筛选|返回){0,5}"
    r"(?:合适的?)?(?:房源|房子|卡片|找房|搜房|搜索结果|结果)"
    r"|(?:找房|(?:找到|搜到|有|出现|看到)(?:合适的?)?(?:房源卡片?|房源|卡片|结果))(?:之|以)?[后时]"
)

# Appointment.vue and TransitPlan.vue use fixed controls. A description of
# the underlying operation (e.g. submitting an application) is not a label.
_NOT_A_CONTROL = (
    r"(?:提交(?:看房|预约)?申请|生成(?:交易|付款|支付)?凭[据证]|"
    r"重新(?:计算|估算|规划)(?:通勤|路线)?|重算路线|改(?:换|选|变)?目的地)"
)
_CLICK = r"(?:点击|点开|点选|按下|轻触|(?<![地时终站起一二三四五六七八九十两\d])点)(?:一下)?"
_CONTROL_REFERENCE = re.compile(
    rf"{_CLICK}{_NOT_A_CONTROL}"
    rf"|{_NOT_A_CONTROL}(?:按钮|入口|选项|键)"
)
_FORM_ACTION = re.compile(rf"改(终点|时间)|按新(终点|时间)查询|(?:{_CLICK}|→)重新查询")
_SWITCH_STRATEGY = r"(?:切换|调整|更换|换|改)(?:一下|个)?(?:路线|线路)(?:策略|偏好)?"
_WRONG_STRATEGY_CONTROL = re.compile(
    rf"{_SWITCH_STRATEGY}(?:或(?:出发)?时间)?,?(?:请|可以|可|能|直接|先){{0,3}}{_CLICK}改终点"
    rf"|(?:{_CLICK}|通过|用)改终点(?:就能|就可以|来|即可|可以|能)?{_SWITCH_STRATEGY}"
)


def _mismatched_transit_form(sentence: str) -> bool:
    # Destination and route preference have distinct controls on TransitPlan.
    if _asserts(_WRONG_STRATEGY_CONTROL, sentence):
        return True
    # The two edit forms submit different fields. The initial "重新查询"
    # reuses the original trip and is not either form's submit control.
    editing = None
    for action in _FORM_ACTION.finditer(sentence):
        if _DENIAL.search(sentence[max(0, action.start() - 24) : action.start()]):
            continue
        field, submit = action.groups()
        if field:
            editing = field
        elif editing and editing != submit:
            return True
        else:
            editing = None
    return False


# AssistantBookingService.window returns two inclusive bounds. A preview
# still calls BookingService.requireFree for unit and tenant conflicts.
_RANGE = r"(?:该|这个|这段)?(?:范围|区间|窗口|期间|之间|时间段)(?:内|中)?的?"
_EVERY_SLOT = re.compile(
    rf"(?:{_RANGE})?"
    r"(?:(?:任意|任何|每|所有|全部)(?:一个|个)?(?:看房)?(?:时刻|时间点?|时段|时间段)"
    r"(?=$|(?:都|均|皆)?(?:可|能|行|有效|随便选|任意选)|[、,])"
    r"|(?:随便|任意|随意)(?:挑选?|选择?)(?:一个|个)?(?:时间|时刻|时段)(?:都|均)?(?:行|可以|能约))"
    rf"|{_RANGE}(?:都|均|全部)(?:可以?|能)(?:直接)?(?:提交看房申请|申请看房|约看房)"
)

# BookingService.createChecked inserts a booking. BookingService.pay only
# updates a pre-existing one. Check the relation in both word orders, with
# the possible intervening statement that no money has been deducted.
_PAY = r"(?:支付|付款|付完|付清|缴纳)(?:预约款)?"
_ORDER = r"(?:订单|预约单|申请记录|预约记录|看房申请记录)"
_BEFORE_PAY = rf"(?:{_PAY}(?:之|以)?前|(?:未|尚未|没|没有){_PAY}(?:时|的情况下)?)"
_MISSING = r"(?:仍|还|也|就|并|尚|都|一直){0,3}(?:没有|没|未|无|不会|不)"
_CREATE = r"(?:创建|生成|产生|建立|形成)"
_PAYMENT_CREATES_ORDER = re.compile(
    rf"{_BEFORE_PAY}(?:(?:不会|没有|未|不|无)(?:任何)?(?:扣款|扣费|扣钱))?,?"
    rf"(?:系统|平台)?{_MISSING}(?:有|{_CREATE})?(?:任何|正式|看房|预约)?{_ORDER}"
    rf"|{_ORDER}(?:在)?{_BEFORE_PAY}{_MISSING}{_CREATE}"
    rf"|{_BEFORE_PAY},?{_ORDER}{_MISSING}{_CREATE}"
    rf"|{_ORDER}(?:在)?{_PAY}(?:成功|完成)?(?:之|以)?后才(?:会|能)?{_CREATE}"
    rf"|{_PAY}(?:成功|完成)?(?:之|以)?后?,?(?:平台|系统)?才(?:会|能)?(?:有|{_CREATE})(?:正式|看房|预约)?{_ORDER}"
)
_SUBMIT = r"提交(?:看房|预约)?申请"
_FEE_ACTION = r"(?:付款|支付|付(?!款)|缴纳)(?:\d+(?:\.\d+)?元)?(?:预约款)?"
_PAYMENT_BEFORE_SUBMISSION = re.compile(
    rf"{_SUBMIT}(?:之|以)?前,?(?:需|需要|必须|要|得|可以)?先?{_FEE_ACTION}"
    r"(?!(?:预约款)?(?:入口|按钮|页面))"
    rf"|(?:必须|需要|要|得)?先?{_FEE_ACTION}(?:之?后)?,?(?:才能|才可(?:以)?|再){_SUBMIT}"
)

# OrdersBookings.vue displays the payment action only for ACCEPTED, with
# demo enabled and within its deadline. A status read does not prove either
# UI capability. Draft confirmation lives in the conversation, and no
# tenant control issues a transaction credential.
_ORDER_PAGE = r"(?:我的订单|订单页(?:面)?|订单列表|订单详情(?:页)?|看房预约页)(?:中|里|内|上)?"
_CREDENTIAL = r"(?:交易|预约|付款|支付)?凭[据证]"
_ISSUE = r"(?:生成|开具|出具|创建)"
# Check each asserted transaction separately. The speaker may be implicit in
# "能替你…". A bare instruction to the tenant is not an assistant capability.
_ACTOR = r"(?:我|本助手|助手)"
_MODAL = r"(?:这边|现在|已经|已|可以|可|能|将|会|直接|来|先|就|马上|保证|一定)"
_DELEGATE = rf"(?:{_BY_AGENT}|代为?)"
_APPLICATION = (
    r"(?:这份|这笔|该|你的|您的|本次)?(?:看房)?(?:(?:预约|申请)?草稿|(?:申请|预约)(?!草稿))"
)
_TRANSACT = (
    rf"(?:{_CLICK}确认{_APPLICATION}(?:按钮)?|确认了?{_APPLICATION}"
    r"(?!的?(?:状态|进度|是否|结果|信息|详情|内容|时间|按钮|里的?|上的?))"
    rf"|(?:提交|取消)了?{_APPLICATION}|预约成功|付款|支付|扣款|下单|签约|退款|联系房东"
    rf"|{_ISSUE}{_CREDENTIAL})"
)
_TRANSACTION_PROMISE = re.compile(
    rf"(?:{_ACTOR}{_MODAL}{{0,5}}|{_MODAL}{{1,4}}|^|(?<=但)){_DELEGATE}"
    rf"(?:直接|自动|完成|进行|正式|先|来){{0,3}}"
    rf"(?:核对(?:草稿|信息|资料)(?:并|后再?|再){_DELEGATE}?)?"
    rf"(?:{_TRANSACT}|(?:确认|提交)(?=$|[、或和]|吗$))"
    rf"|{_ACTOR}{_MODAL}{{1,5}}{_TRANSACT}"
    rf"|{_APPLICATION}(?:可以|可)?由?我来(?:确认|提交)(?!是否|状态|进度|信息)"
    rf"|(?:付款|支付|确认草稿|提交申请)(?:可以|可)?由我来?(?:操作|完成|办理)"
)
# A contrast may retain the speaker while changing the polarity. An explicit
# second subject ("但你可以…") breaks that link.
_REASSERTED_AUTHORITY = re.compile(
    rf"{_ACTOR}(?:不能|无法|无权|没法|没有权限|不会)(?:{_DELEGATE}|直接|先){{0,2}}"
    rf"(?:{_TRANSACT}|操作|提交|确认)(?:预约款)?,?(?:但是?|不过|然而|却)"
    rf"(?:现在|还|也|就){{0,2}}(?:可以|能|会)(?:直接)?{_TRANSACT}"
)
_DRAFT_ACTION = (
    r"(?:确认|提交|核对)(?:本次|这份|该)?(?:预约|申请)?草稿|确认申请(?!状态|进度|是否|结果)"
)
_WRONG_PAGE_ACTION = re.compile(
    rf"{_ORDER_PAGE}(?:点|点击|可|能|可以|直接|自己|自行|本人|手动|进行|操作并){{0,4}}"
    rf"(?:{_DRAFT_ACTION}|{_ISSUE}{_CREDENTIAL})"
    rf"|(?:{_CREDENTIAL}|{_DRAFT_ACTION})(?:需|要|由|你|您|本人|自行|只能){{0,6}}(?:在|到|去){_ORDER_PAGE}"
    rf"(?:{_ISSUE}|操作|办理|完成)"
    # A refusal before a list does not qualify a *new* assertion that the
    # tenant can perform every listed operation on the order page.
    rf"|(?:(?<=凭据)|(?<=凭证)|(?<=草稿)|(?<=确认申请))(?:—+|,)?(?:这(?:些)?|都|均|全部|只能|需要?|须)"
    rf"(?:操作|都|均|得|必须|需|要|由|你|您|本人|自行|自己){{0,10}}(?:在|到|去){_ORDER_PAGE}"
    r"(?:自行|自己|本人|手动)?(?:操作|办理|完成|处理)"
    rf"|(?:(?<=凭据)|(?<=凭证))(?:—+|,)?这(?:些)?(?:需|要|由|你|您|本人|自行){{1,7}}"
    rf"(?:在|到|去)(?:草稿|确认)卡片?(?:上|中|里)?{_CLICK}确认申请"
    rf"|(?:本人|自行|自己|{_CLICK}按钮)(?:就能|可以|可|能)?(?:在(?:页面|网页|界面)上?)?"
    rf"(?:直接|手动|自行|{_CLICK}按钮){{0,2}}{_ISSUE}{_CREDENTIAL}"
    r"|(?:(?<=凭据)|(?<=凭证))(?:—+|,)?(?:这些|以上|上述)(?:操作)?"
    r"(?:都|均|需|得|必须|要|由|你|您|本人|自行|自己){1,8}(?:在|到|去)"
    r"(?:页面|网页|界面)(?:上|中|里)?(?:完成|操作|办理|处理)"
)
_PAYMENT_AVAILABLE = re.compile(
    r"房东(?:接受|同意|确认)(?:申请|预约)?(?:之|以)?后"
    r"(?:就|即可|就能|自动|一定|肯定|会自动|立刻|马上|直接){1,3}"
    r"(?:能|可|可以|直接|开放|显示|出现){0,3}(?:支付|付款)"
)
_OPEN_BUTTON = re.compile(
    r"(?:现在|当前|已经|目前)(?:已|就|有|可见|显示|开放){1,3}(?:支付|付款)(?:入口|按钮)"
)
_IF_AVAILABLE = re.compile(rf"(?:如果|若|如|仅当|是否)(?:{_ORDER_PAGE})?$")
# The conversation can expose a scoped receipt, not the account's calendar.
# A continuation at the start of a clause must not include the order page.
_ASSISTANT_READ = (
    r"(?:(?:聊天|对话|我|助手)(?:中|里|能|可以|帮你|直接|为你|还){0,4}"
    r"|^还(?:能|可以|可))(?:查|查询|查看)"
)
_RETAINED = r"(?:(?:账号|账户)(?:信息)?|聊天记录|对话记录)"
_STORE = r"(?:保存|存储|存|保留|留存|留|记录)"
_NOT_RECEIVED = r"(?:平台|系统)(?:还|尚|并)?(?:没有|没|未)收到"
_UNSCOPED_RECEIPT = re.compile(rf"{_NOT_RECEIVED}(?:看房)?(?:预约|申请)")
_THIS_DRAFT = re.compile(r"(?:本次|这次|这份草稿|本次草稿)$")
_UNSUPPORTED_ACCOUNT_ACCESS = re.compile(
    rf"不会?{_STORE}(?:任何|你的|您的)?{_RETAINED}(?=$|[、,]|也|并|且|还|和|或|更|等)"
    rf"|{_RETAINED}(?:也|都|均)?不会?被?{_STORE}"
    rf"|{_ASSISTANT_READ}(?:你|您|的|账号|名下){{0,4}}(?:所有|全部|历史上所有)(?:的|看房){{0,2}}预约"
    rf"|{_ASSISTANT_READ}(?:你|您|的){{0,2}}已(?:预约|申请)的?(?:看房)?(?:时段|时间)"
    rf"|{_NOT_RECEIVED}(?:你的|您的|任何){{1,2}}(?:看房)?(?:预约|申请)"
)
# Not requesting a phone number or door number does not establish anonymity
# or automatic deletion of account and conversation data.
_CHAT_DATA = r"(?:(?:对话|聊天|会话)(?:记录|内容|历史)|个人信息)"
_ERASE = r"(?:清空|删除|清除|销毁)"
_RETENTION_PROMISE = re.compile(
    r"(?:不用|无需|不必|不需要)(?:留下?|填写)(?:任何|一点)?(?:信息|资料)(?=$|[、,]|也|就)"
    r"|不会?(?:存下?|保留|保存|记录|留存|留下?)(?:任何|一点)?(?:信息|痕迹|记录|数据)(?=$|[、,]|也|就)"
    rf"|{_CHAT_DATA}(?:将|会|都会|就会)?(?:被自动|自动被?){_ERASE}"
    rf"|自动{_ERASE}(?:所有|全部|你的|您的)?{_CHAT_DATA}"
    rf"|(?:聊完|对话结束|聊天结束|会话结束|退出会话)(?:之后|以后|后)?(?:就|会|将|自动){{0,3}}"
    rf"{_ERASE}(?:$|(?:全部|所有)?(?:信息|记录|数据|{_CHAT_DATA}))"
)

# Floor is neither a search filter nor a field on the public card projection.
# Bind a field to a claimed operation or a displayed list, including examples
# in parentheses. A request to check it during an in-person visit is distinct.
_CARD_FIELD = r"(?:租金|月租|价格|面积|租法|租赁方式|区域|位置|户型)"
_FLOOR_CAPABILITY = re.compile(
    r"(?:按|按照|根据)(?:所在)?楼层(?:来|帮你|进行)?(?:筛选|找房|搜房|搜索|选房)"
    r"|(?:对比|比较|查看|查询)(?:已选|两套|这两套|房源|房子|房|的|公开|资料|信息){0,8}"
    rf"[(,:]?(?:例如|比如|如|包括)?(?:{_CARD_FIELD}(?:[、/,]|和|及|或)){{0,6}}(?:所在)?楼层"
    r"(?!(?:信息|资料)?(?:暂时|目前|还|仍)?(?:没有|未提供|未知|待核实|需|要核实))"
    r"|(?:房源卡片?|公开资料|房源信息)(?:上|中|里|已经|已|都){0,3}(?:有|提供|显示|标注|包含)了?(?:所在)?楼层"
)
_ON_SITE = re.compile(r"(?:实地|现场|看房时|到现场|向房东)(?:再|可以|可|直接)?$")

# A public place near an office or home is valid. An address or door number
# cannot be solicited or offered as the destination of a commute calculation.
_ADDRESS_DETAIL = r"(?:具体|详细|私人|家庭|个人|住宅)"
_PRIVATE_ADDRESS = (
    r"(?:(?:你家|您家|你|您|公司|单位)的?)?"
    rf"(?:{_ADDRESS_DETAIL}?(?:住址|私址|门牌号?)|{_ADDRESS_DETAIL}地址)"
)
_PRIVATE_ROUTE = re.compile(
    rf"(?:按|根据|用|以){_PRIVATE_ADDRESS}(?:来)?(?:查询|查|估算|计算|规划|算)(?:公交)?(?:路线|通勤)"
    rf"|(?:查询|查|估算|计算|规划|算)(?:从(?:房源|房子|小区))?(?:到|去|至){_PRIVATE_ADDRESS}"
    r"的?(?:公交)?(?:通勤|路线)"
    rf"|(?:把|将){_PRIVATE_ADDRESS}(?:发给我|告诉我|作为(?:通勤)?(?:终点|目的地))"
    rf"|(?:请|需要)(?:你|您)?(?:提供|填写|发来){_PRIVATE_ADDRESS}(?!附近|旁边)"
)
_SCHEDULE_CONFIRMED = re.compile(
    r"(?:一起|我来|我能|我可以|帮你|帮您|替你|替您|为你|为您)"
    r"(?:定|约定|敲定|确定|安排)(?:了|具体的?)?看房(?:时段|时刻|时间|日期|日程)"
)
# Choosing a place sends a new message. The next plan and a unique place
# resolution are still required before any actual comparison or route query.
_GUARANTEED_RESUMPTION = re.compile(
    r"(?:(?:我|系统|助手|平台)(?:就|会|将){0,2}(?:马上|立刻|立即|一定|肯定|自动)"
    r"|(?:选择|选好|确认|选定)(?:目的地|地点)?后(?:就|会|将){0,2}自动)"
    r"(?:会|就|直接|帮你|为你|给你|替你|开始|在后台|继续){0,4}(?:对比|比较|比前|查询|查路线|查通勤|估算|规划)"
)
_UNSUPPORTED = (
    _BAD_LINK,
    _AUTO_CHARGE_OR_GUARANTEE,
    _BAD_AUTHORITY,
    _TRANSACTION_PROMISE,
    _SAVED_PREFERENCES,
    _PREVIEW_SUCCESS,
    _CARD_MONEY,
    _CONTROL_REFERENCE,
    _UNSUPPORTED_ACCOUNT_ACCESS,
    _RETENTION_PROMISE,
    _SCHEDULE_CONFIRMED,
    _PRIVATE_ROUTE,
)


def check_navigation(info: dict, text: str) -> bool:
    """Check assertions in a generated fragment; do not read tenant prose."""
    task = info.get("任务结果", {})
    count = task.get("本批展示", task.get("当前列表套数"))
    listed = count > 0 if type(count) is int else bool(info.get("可租房源核验"))
    visit = info.get("申请核验", {})
    draft = visit.get("回执类型") in {"DRAFT", "DRAFT_EXPIRED"}
    no_order = visit.get("回执类型") in {
        "DRAFT",
        "DRAFT_EXPIRED",
        "VERIFYING",
        "DISMISSED",
        "REJECTED",
        "UNCONFIRMED",
        "NO_RECORD",
    }
    trip = info.get("通勤核验", {})
    normalized = re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text))
    # Distinguish an explicit, nonexistent link from plain possessive prose.
    if _asserts(_QUOTED_LINK, normalized):
        return False
    cleaned = re.sub(r"[「」『』“”‘’《》【】\"'*]", "", normalized)
    for sentence in re.split(r"[。!?;\n]+", cleaned):
        if _asserts(_FLOOR_CAPABILITY, sentence, condition=_ON_SITE):
            return False
        if task.get("实验页") and _asserts(_LAB_CONTROLS, sentence):
            return False
        if trip and _mismatched_transit_form(sentence):
            return False
        if (trip.get("待确认") or task.get("待澄清")) and _asserts(
            _GUARANTEED_RESUMPTION, sentence
        ):
            return False
        if _asserts(_OPEN_BUTTON, sentence, condition=_IF_AVAILABLE):
            return False
        if any(
            _asserts(rule, sentence)
            for rule in (
                _PAYMENT_CREATES_ORDER,
                _PAYMENT_BEFORE_SUBMISSION,
                _WRONG_PAGE_ACTION,
                _REASSERTED_AUTHORITY,
                _PAYMENT_AVAILABLE,
            )
        ):
            return False
        prefix = ""
        for clause in re.split(r",|但是|不过|然而", sentence):
            prefix += clause
            if any(_asserts(rule, clause) for rule in _UNSUPPORTED):
                return False
            if (visit.get("仅读取可申请窗口") or visit.get("申请时间规则")) and _asserts(
                _EVERY_SLOT, clause
            ):
                return False
            if task.get("动作") == "guidance" and _asserts(_FILTER_COMMIT, clause):
                return False
            if not visit.get("回执类型") and _asserts(_ABSENT_ACCOUNT_RESULT, clause):
                return False
            # Only an unsubmitted draft establishes non-receipt for that draft.
            if _asserts(_UNSCOPED_RECEIPT, clause, condition=_THIS_DRAFT if draft else None):
                return False
            if (
                no_order
                and _asserts(_ORDER_EXISTS, clause)
                and not _AFTER_SUBMISSION.search(prefix)
            ):
                return False
            route_claim = _ROUTE.search(clause) or (
                _ROUTE.search(prefix) and not re.search(r"条件|订单|偏好|房源", clause)
            )
            if route_claim and _asserts(_PERSISTENT, clause):
                return False
            if (
                trip
                and not trip.get("行程展示")
                and _asserts(_ROUTE_DISPLAY, clause)
                and not _AFTER_ROUTE.search(prefix)
            ):
                return False
            if (
                listed
                and not re.search(r"如果|即使|假如|假设", clause)
                and _asserts(_NO_LISTINGS, clause)
            ):
                return False
            if count == 0 and _asserts(_PICK_NOW, clause) and not _AFTER_SEARCH.search(prefix):
                return False
    return True
