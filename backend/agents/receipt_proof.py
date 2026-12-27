"""Check claims about the order lifecycle, never interpret a request.

The read-only worker supplies either a rule or a receipt in this session.
Neither states that payment creates a record or that a draft was received.
"""

import re

_ORDER = r"(?:订单|预约单|(?:看房)?(?:申请|预约)记录)"
_PAY_DEPENDENCY = re.compile(
    rf"(?:没(?:有)?|不|未)(?:付款|支付|付钱|交钱|付预约款)(?:也|就|则|都|不会|没有|不|没|有|会|生成|建立|创建|产生){{1,6}}{_ORDER}"
    rf"|(?:付款|支付|房东确认|房东接受)(?:之|以)?前(?:不会|不|没|没有)(?:生成|建立|创建|产生|有)?{_ORDER}"
    rf"|(?:付完钱|付完款|支付|付款|预约款付完)(?:之|以)?后?{_ORDER}?才(?:会|能|算)?(?:生成|建立|创建|产生|有)"
    r"|(?:申请单|提交申请前|提交前)(?:必须|需要|要)(?:先)?(?:交|付|缴纳|支付)(?:\d+元)?(?:预约款|款|钱)"
    r"|(?<!不必)(?<!无需)(?<!不用)先(?:支付|缴纳|交|付)预约款,?再提交"
    r"|(?:房东|平台)(?:一|已)?(?:同意|接受|收件)(?:后|就|会){0,3}自动扣款"
    r"|平台(?:收件|收到申请)(?:即|就|相当于|等于|视为|是){1,4}房东(?:已)?(?:接受|同意|确认)"
)
_UNSUBMITTED = re.compile(
    r"(?:平台|系统)(?:已经|已)?收到(?:了)?(?:你的|这笔|该)?(?:看房)?(?:申请|预约)?"
    r"|(?:预约|申请)(?:已经|已)(?:送达|收件|被接收|提交)"
    r"|(?:账号|账户|系统|平台)(?:里|中|内)?(?:没有|不存在)(?:其他|任何)?(?:申请|预约|订单)"
)

# No observation of a landlord's inbox, and a single lookup cannot prove
# continuity or a lack of change. Only examine the outgoing assertion.
_UNVERIFIED_PROGRESS = re.compile(
    r"(?:还没|未|尚未|没(?:有)?)收到(?:那边|对方|房东|平台|业主)?的?(?:确认消息|回复|答复|回应|通知)"
    r"|(?:状态|进展|进度)(?:暂时|目前|依然|还是|仍然|还)?(?:没(?:有)?|未|无)(?:新|任何)?(?:变化|更新|变动)"
    r"|(?:房东|业主)(?:那边)?(?:还|仍|暂时|目前)?(?:没(?:有)?|尚未|未)(?:确认|答复|回复|回应|处理|同意)"
    r"|(?:还在等|正在等|等待|待)(?:房东|业主)(?:的)?(?:确认|答复|回复|处理|同意)"
)

# Lead time applies to the desired start of the visit only. A numeral
# with the correct unit but attached to a payment is still an invalid fact.
_DURATION = r"\d+(?:分钟|小时|天)"
_PAYMENT = r"(?:付钱|付款|支付|付预约款|交预约款|交钱|缴费)"
_WRONG_STAGE = re.compile(
    rf"{_PAYMENT}(?:时间|时限|期限|最迟|至少|必须|在|需|要|得|应|须|提前|为|是|不超过|不能超过){{0,6}}{_DURATION}"
    rf"|{_DURATION}(?:内|以后|之后|前|后|才|你|方可|可以|需要|再|能|自行|完成|必须){{0,7}}{_PAYMENT}"
    rf"|{_DURATION}内[、,](?:订单|页面|开放|有|支付入口|时|后|且|你|才|自行|再|,|可以){{0,12}}{_PAYMENT}"
    rf"|(?:平台|系统)(?:当场|马上|立刻|即时|立即)(?:生成|创建|建立){_ORDER}"
    r"|(?:提交|发出)申请(?:就|即|肯定|一定|立即){1,3}(?:有记录|送达|已送达|成功)"
)


def consistent(receipt: dict, statement: str) -> bool:
    if receipt.get("回执类型") in {
        None,
        "VERIFYING",
        "NO_RECORD",
        "UNCONFIRMED",
        "DRAFT",
        "DRAFT_EXPIRED",
    } and _UNVERIFIED_PROGRESS.search(statement):
        return False
    if _PAY_DEPENDENCY.search(statement):
        return False
    if receipt.get("申请时间规则") and _WRONG_STAGE.search(statement):
        return False
    if receipt.get("回执类型") in {"DRAFT", "DRAFT_EXPIRED", "NO_RECORD", "UNCONFIRMED"}:
        return not _UNSUBMITTED.search(statement)
    return True
