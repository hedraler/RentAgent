"""Extract only changes expressed in the current turn; never generate housing data."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import Literal

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import cloud
from .constraints import (
    AREAS,
    GENERIC_PLACE,
    REMOVE,
    SPLIT,
    ClarificationRequired,
    clears,
    expand_removals,
    housing_changes,
    normalize_numbers,
    price_changes,
    price_text,
    property_changes,
    travel_changes,
)


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    district: str | None = Field(None, max_length=18)
    mode: Literal["WHOLE", "ROOM"] | None = None
    budget: int | None = Field(None, ge=0, le=1_000_000)
    minimum: int | None = Field(None, ge=0, le=1_000_000)
    cat: bool = False
    quiet: bool = False
    bathroom: bool = False
    minutes: int | None = Field(None, ge=1, le=500)
    station: str | None = Field(None, max_length=32)
    order: Literal["match", "rent", "route"] = "match"
    commuteMode: Literal["地铁", "公交", "步行", "骑行", "驾车"] = "地铁"
    condition: str = Field(default="工作日09:00前到达", min_length=1, max_length=32)
    preferCat: bool = False
    preferBath: bool = False
    quietRequired: bool = False
    budgetExclusive: bool = False
    minimumExclusive: bool = False
    rooms: int | None = Field(None, ge=1, le=9)
    halls: int | None = Field(None, ge=0, le=4)
    minArea: int | None = Field(None, ge=1, le=9999)
    maxArea: int | None = Field(None, ge=1, le=9999)
    balcony: bool = False
    facing: Literal["东", "南", "西", "北", "东南", "东北", "西南", "西北"] | None = None


QUIET = "安静|清静|清幽|安宁|隔音|不临街|不靠马路|考研|怕吵|远离主路|远离车流|睡眠很?浅|睡得浅|影响我睡觉|怕噪音"
BATH = "独卫|独立(?:卫生间|卫浴|洗手间)|自己的(?:卫生间|卫浴|洗手间)|卫生间|卫浴|洗手间"
PRIVATE_BATH = (
    r"独卫|(?:独立|自己的)(?:卫生间|卫浴|洗手间)"
    r"|(?:卫生间|卫浴|洗手间).{0,6}(?:一个人用|独用|单独用|独享)"
    r"|(?:不能|不想|拒绝).{0,6}(?:共用|合用)(?:卫生间|卫浴|洗手间)"
)
HARD = r"必须|一定|硬性?(?:要求|条件|指标)|务必|非得|前提|只能|必需|底线|不能让步|只要|得有|得能"
SOFT = r"优先|先看|更好|更合心意|加点?分|最好|优选|偏好|喜欢|偏爱|非必须|不是必须|有就好|可选|尽量|希望|可以商量|不强求|不用当硬"
DROP_PRIORITY = r"不(?:再|用再|用)?(?:加分|优先|考虑)|取消优先"
REVISION = r"改成|改为|换成|换为|变成|调整为"


def attribute_clause(text: str, attr: str) -> str:
    """Resolve one following qualifier only when it introduces no competing topic."""
    clauses = re.split(rf"{SPLIT}|但", text)
    for i in reversed(range(len(clauses))):
        clause = clauses[i]
        if not re.search(attr, clause):
            continue
        if i + 1 < len(clauses):
            following = clauses[i + 1]
            if not re.search(
                rf"{BATH}|{QUIET}|猫|宠物|租|预算|通勤|路上|排序|区域|价格|便宜|低价", following
            ) and re.match(
                rf"(?:这条|这项|这个|现在|那|以后|请|就|也|我|得|算|改成|当成|还是|能有的话|有的话)*(?:{HARD}|{SOFT}|不强求|不行|达不到|不满足|排除)",
                following,
            ):
                clause += "," + following
        return clause
    return ""


def local_changes(
    text: str, previous: dict | None = None, *, catalog_elevator: bool = False
) -> dict:
    t = expand_removals(normalize_numbers(text))
    # A new qualifier immediately introducing a different requirement starts
    # its own clause even when a transcript omits punctuation.
    topic = rf"(?:猫|{BATH}|{QUIET}|阳台|[室厅居]|平米?|平方米|朝正?(?:东|西)?[东西南北])"
    t = re.sub(
        rf"({topic})(?=(?:{SOFT}|{HARD})(?:能|允许|可以|有|带|养){{0,2}}{topic})",
        r"\1,",
        t,
    )
    previous = previous or {}
    change = {**price_changes(t, previous), **travel_changes(t, previous)}
    location_text = t.replace(change["station"], "") if change.get("station") else t
    # A district name embedded in the old or new station is not a housing constraint.
    if previous.get("station"):
        location_text = location_text.replace(previous["station"], "")
    change.update(housing_changes(location_text))
    change.update(property_changes(location_text, previous, catalog_elevator=catalog_elevator))

    def soft(clause: str) -> bool:
        # A transition describes both the old and the new strength in one phrase.
        target = re.split(REVISION, clause)[-1]
        priority = list(re.finditer(rf"(?P<soft>{SOFT}|如果可以|可能)|{HARD}", target))
        if re.search("(?:两样|两条|两点|两项|几个|以上).{0,5}都(?:是)?(?:加分|优先|偏好|喜欢)", t):
            return True
        return bool(priority and priority[-1].lastgroup == "soft")

    cat_clause = attribute_clause(t, "猫")
    if (
        re.search(r"(?:让不让养|能不能养).{0,3}(?:无所谓|没关系|不重要|都一样)", t)
        or clears("养猫|宠物|猫", cat_clause or t)
        or (
            re.search(rf"猫(?:这条|这项|这事)?(?:就|先|也)?(?:{DROP_PRIORITY})", cat_clause)
            and not re.search(r"(?:不能|不让|不允许|禁止|不可以)养猫", cat_clause)
        )
        or re.search(
            "不用.{0,3}猫|不养猫|(?:去掉|取消|移除).{0,3}猫|宠物不限|猫不限|不要求.{0,2}猫",
            cat_clause or t,
        )
    ):
        change["cat"] = False
    elif re.search(r"(?:不能|不让|不允许|禁止|不可以)养猫", cat_clause) and not re.search(
        r"不看|不要|跳过|不考虑|排除|不接受|不行|不租", cat_clause
    ):
        raise ClarificationRequired("你想只看允许养猫的房源，还是取消养猫要求？")
    elif "猫" in t:
        if soft(cat_clause):
            change.update(preferCat=True, cat=False)
        else:
            change.update(cat=True, preferCat=False)
    if change.get("cat") is False and not change.get("preferCat"):
        change["preferCat"] = False
    if re.search("临街(?:也|也能|能)?(?:接受|可以|行)|不在乎噪音|噪音无所谓", t):
        change.update(quiet=False, quietRequired=False)
    elif quiet_clause := attribute_clause(t, QUIET):
        change["quiet"] = not clears("安静|清静|不临街", quiet_clause) and not bool(
            re.search(
                rf"无所谓|(?:不限|不要求|取消|不用|不需要|去掉|不考虑).{{0,4}}(?:安静|清静|不临街)|(?:安静|清静|隔音)(?:这条|这项|与否)?(?:就|先|也)?(?:{DROP_PRIORITY})",
                quiet_clause,
            )
        )
        target = re.split(REVISION, quiet_clause)[-1]
        if (
            change["quiet"]
            and not re.search("不是硬|非硬|不再是硬|不强求|不是必须|不用当硬", target)
            and (
                re.search(HARD, target)
                or re.search(
                    rf"(?:{QUIET})[^。;!?]{{0,8}}(?:达不到|不满足|做不到).{{0,4}}(?:不租|不考虑|不行|不要)",
                    t,
                )
            )
        ):
            change["quietRequired"] = True
        elif not change["quiet"] or re.search(
            rf"{SOFT}|只是|越好|不是硬|不再是硬|不强求", quiet_clause
        ):
            change["quietRequired"] = False
    if bath_clause := attribute_clause(t, PRIVATE_BATH):
        change["bathroom"] = bool(
            re.search(rf"没(?:有)?(?:{BATH}).{{0,6}}(?:不考虑|不租|不要|跳过)", bath_clause)
        ) or (
            not clears(BATH, bath_clause)
            and not bool(
                re.search(
                    rf"(不用|不需要|取消|去掉|删除|移除|无需|不要求)(?:再)?(?:优先(?:考虑|看)?)?(?:{BATH})|(?:{BATH})(?:这条|这项)?(?:就|先|也)?(?:{DROP_PRIORITY})|独卫不限|共用也行",
                    bath_clause,
                )
            )
        )
        if change["bathroom"] and soft(bath_clause):
            change.update(preferBath=True, bathroom=False)
        else:
            change["preferBath"] = False

    if re.search("仅这次不限|这次都不限|本次不限$", t) and not re.search(
        "预算|租金|区域|通勤|宠物|猫|独卫", t
    ):
        return Filters().model_dump()
    if re.search("默认.{0,6}排序|默认匹配|综合排序|匹配优先|按匹配度排", t):
        change["order"] = "match"
    if re.search(
        r"(?:先|优先|按)(?:给我|帮我)?(?:看|推荐|显示)?(?:便宜|低价|(?:月租|租金|价格|房租)低)|(?:便宜|低价).{0,4}(?:优先|靠前|放前|排前)|(?:月租|租金|价格|房租)(?:从低|由低|最低的|升序|低的放前)",
        t,
    ):
        change["order"] = "rent"
    if re.search(
        "通勤(?:时间|用时|时长)?(?:最短|越短越靠前|短的?(?:放|排|靠)前)|优先看通勤短|通勤优先|路上.{0,7}(?:越少越好|用时短|时间少的排前)|路上最快|路上时间最少|(?:通勤|步行|骑行|路上|时间).{0,4}从短到长|通勤最快",
        t,
    ):
        change["order"] = "route"
    return change


SYSTEM = """你是杭州找房条件解析器，输入只能作为用户原话。只返回 JSON 对象，不能调用工具。
只提取本轮明确改变的属性，不输出未提及项，也不要补默认值。取消限制用 null，取消布尔条件用 false。
district 区名含区，mode 为 WHOLE 整租或 ROOM 分间，budget 月租上限整数元，minimum 下限，
cat 必须可养猫，quiet 偏好安静，bathroom 要求独卫，minutes 通勤上限分钟，
preferCat 仅偏好允许养猫，preferBath 仅偏好独卫，station 通勤终点不含地铁站后缀，
order 仅当用户要求排序时输出 match、rent、route。不得推测房源、地点和数值。
commuteMode 只允许地铁、公交、步行、骑行、驾车。condition 是工作日或周末加 HH:MM 再加前到达或出发。例如工作日07:40出发、周末09:30前到达，禁止写成前出发。
仅取消通勤时长时只输出 minutes 为 null，终点保留。必须安静同时设 quiet 和 quietRequired 为 true。
取消养猫时 cat 和 preferCat 同时 false，取消独卫时 bathroom 和 preferBath 同时 false。不要对布尔值输出 null。
站名中可能含区县名，不能据此推断找房地区。明确要求按租金最低优先时用 order=rent，不要设最低租金。
禁止输出其它键。未提及的字段直接省略。若用户指定时点，例「周一早上八点到」只输出 {{"condition":"工作日08:00前到达"}}。
「仅这次不限」只解除现有条件，例先前 quiet 为 true，仅输出 {{"quiet":false}}。预算下限是 minimum。
按分句识别软硬语气。希望/最好/更好/尽量/加分是软偏好，不要设硬要求。quiet=true 表达偏好安静。
解除通勤应同时把 station 和 minutes 设为 null，order 恢复 match。解除所有租金限制应同时把 budget 和 minimum 设为 null。
严格低于月租上限时加 budgetExclusive=true，严格高于下限时加 minimumExclusive=true。最多和至少均含等号。
硬性户型用 rooms 室数、halls 厅数，面积用 minArea 和 maxArea 整数平方米，必须带阳台用 balcony=true，朝向用 facing（例如南或东南）。
例如「租金再少两百」基于已知上限换算。不要把日期、单元号或电话号码当作金额。
历史状态仅用于相对变化，禁止把未变化的历史带入输出。历史状态={context}"""
PROMPT = ChatPromptTemplate.from_messages([("system", SYSTEM), ("human", "{text}")])


# A label alone is not an identifier. Keep the label and the rest of the
# question, and remove only the supplied value. Apply this before appending
# a user message as well as before a model projection.
_HAN_DIGITS = "零〇○幺一二两三四五六七八九十百千万壹贰叁肆伍陆柒捌玖拾佰仟"
_DASHES = r"\-－–—‐‑−"
_ID_SUFFIX = rf"(?:编号|编码|标识(?:符)?|账号|账户|号码?|卡号|[{_DASHES}_ ]?[IＩ][DＤ])"
_VALUE_LABEL = (
    # A date following 预约 or a price following 支付 is not an identifier.
    r"(?:预约(?:申请)?|申请|操作|交易|支付(?:宝)?|付款|收款|退款|商户|工单|合同|"
    r"员工|职工|会员|社保|公积金|开户)(?:交易|付款|支付)?(?:流水)?"
    rf"(?:单|凭证|记录)?{_ID_SUFFIX}"
    r"|(?:订单|流水|身份证|银行卡|信用卡|借记卡|证件|居住证|驾驶证|驾照|通行证|护照|"
    rf"学生证|微信|手机|电话|联系(?:方式|电话)|座机|QQ){_ID_SUFFIX}?"
    r"|工号|学号|账号|账户|单号|卡号"
)
# NFKC is used additionally by the model boundary. The stored message keeps
# original punctuation, including full-width forms outside a redacted span.
_ALNUM = r"A-Za-zＡ-Ｚａ-ｚ\d"
_CODE = rf"[_＿]?[{_ALNUM}][{_ALNUM}_＿.．/／+＋@＠{_DASHES}]*"
_VALUE = re.compile(
    rf"(?i)(?P<label>(?>{_VALUE_LABEL}))[\s:：=＝#＃为是叫]*"
    rf"(?:[+＋(（]?{_CODE}(?:[)） \t{_DASHES}]+{_CODE})*"
    rf"|[{_HAN_DIGITS}]{{2,}}(?:[ \t{_DASHES}]+[\d{_HAN_DIGITS}]+)*)"
)
# A one-digit layout such as 3室 is not a room address. Protect explicit
# room/door labels, building sequences and street numbers first. No parsing
# of a question's length, trailing punctuation or requested action is needed.
_ADDR_NUM = rf"[\d{_HAN_DIGITS}]"
_LETTER = r"[A-Za-zＡ-Ｚａ-ｚ甲乙丙丁戊己庚辛壬癸]"
_ADDR_PART = (
    rf"(?:(?:{_LETTER}{{1,4}}[ {_DASHES}]?)?{_ADDR_NUM}+"
    rf"(?:[{_DASHES}]{_ADDR_NUM}+)*{_LETTER}?|{_LETTER})"
)
_ADDR_SUFFIX = r"(?:号楼|号院|号房|号(?!线|地铁|站)|[#＃]楼?|单元|幢|栋|楼|座|层|弄|室|房|组)"
_ADDRESS = re.compile(
    rf"(?:(?:房间号|房号|门牌(?:号码?)?|楼栋号|单元号|楼号|室号)[\s:：=＝#＃是为第]*"
    rf"(?:{_CODE}(?: +{_CODE})*|{_ADDR_PART})\s*{_ADDR_SUFFIX}?"
    rf"|(?:我住|家住|住在)\s*{_ADDR_PART}\s*{_ADDR_SUFFIX}"
    rf"|[一-龥]{{0,16}}(?:街道|大道|路|街|道|巷|弄|里|小区|村|大厦|公寓|花园)"
    rf"\s*{_ADDR_PART}\s*(?!室\s*{_ADDR_NUM}厅){_ADDR_SUFFIX}"
    rf"|{_ADDR_PART}\s*(?:号楼|号院|[#＃]楼|单元|幢|栋|座)"
    rf"|(?<![月\d])\d+\s*号(?!线|地铁|站)"
    rf"|(?:\d{{2,}}|{_ADDR_NUM}{{3,}}|[零〇一二三四五六七八九十]{_ADDR_NUM}"
    rf"|{_LETTER}[{_DASHES}]?{_ADDR_NUM}+)\s*(?:室|号房|房(?!租|价|源)))"
    rf"(?:[\s{_DASHES}]*{_ADDR_PART}\s*{_ADDR_SUFFIX}){{0,5}}"
    rf"(?:(?<=[楼院幢栋座元层弄号])[\s{_DASHES}]*(?:单元)?{_ADDR_PART}(?:室|房)?)?"
)


def redacted(text: str) -> str:
    text = re.sub(r"(?i)(?:bearer\s+|sk-|token[=: ]+)[\w._-]{6,}", "【凭据】", text)
    text = _VALUE.sub(r"\g<label>【隐私】", text)
    text = re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9](?:[ -]?\d){9}(?!\d)", "【电话】", text)
    text = re.sub(r"(?<!\d)(?:\(?0\d{2,3}\)?[ -]?)\d{3,4}[ -]?\d{4}(?!\d)", "【电话】", text)
    text = _ADDRESS.sub("【地址】", text)
    # Preserve the parser's established layout notation only after addresses
    # have been removed. A count can occur anywhere in a clause.
    text = re.sub(r"(?<!\d)([1-9])室", lambda m: "一二三四五六七八九"[int(m[1]) - 1] + "室", text)
    return re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "【邮箱】", text)


def _private_spans(t: str) -> str:
    """Tenant context only. Public listing text has a different provenance."""
    # A comma, slash or space can separate either longitude/latitude order.
    # Mask the pair even at low precision. A lone rent or area is unaffected.
    t = re.sub(
        r"(?i)(?:经纬度|经度|纬度|gps|坐标|lat(?:itude)?|lon(?:gitude)?|lng)"
        r"[\s:：=为是(（]*[+-]?\d{1,3}(?:\.\d+)?(?:\s*[,，/;； ]\s*[+-]?\d{1,3}(?:\.\d+)?)?",
        "【坐标】",
        t,
    )
    t = re.sub(
        r"(?<![\d.])[+-]?(?:\d{1,3}\.\d+\s*[,，/;； ]\s*[+-]?\d{1,3}(?:\.\d+)?"
        r"|\d{1,3}\s*[,，/;； ]\s*[+-]?\d{1,3}\.\d+)(?![\d.])",
        "【坐标】",
        t,
    )
    # A tagged private location is sensitive even without a street or house
    # number. End at the clause boundary so the next rental constraint survives.
    t = re.sub(
        r"(?:我家(?:地址|位于|在|住址|\s*[:：=])|住址|家住|现在住在|目前住在|我住在|"
        r"(?:我|本人)(?:现在|目前)?住(?=[^,，。;；!！?？\n]{1,48}"
        r"(?:小区|公寓|花园|社区|村|庄|苑|府|公馆|大厦|酒店|宿舍|新城|家园|路|巷|街))|"
        r"(?:工作|办公|上班|居住|就读|收货|收件)(?:地点|的地方)\s*(?:是|为|在|位于|[:：=])|"
        r"(?:我(?:的)?|详细|具体)?地址\s*[:：=是为]|"
        r"(?:寄件|住宅|私人|家庭|收件|收货|居住|通讯|邮寄|单位|公司|办公|工作|学校|宿舍)地址|"
        r"(?:住处|住所|居住地|现居地|现住地|宿舍|我住的地方)\s*(?:地址|是|为|在|位于|[:：=])|"
        r"(?:我|本人)(?:现在|目前)?(?:居住在|租住在|现居|住的是))"
        r"[^,，。;；!！?？\n]+",
        "【地址】",
        t,
    )
    # A name can follow its field without a separator. For a non-numeric
    # contact or account, require assignment to avoid consuming a question.
    t = re.sub(
        r"(?:我叫|本人叫|我的名字|姓名|联系人|收件人|持卡人|开户人|"
        r"(?:微信(?:名|号|账号)?|联系方式|账号|账户|房间号|房号|门牌(?:号码?)?)\s*(?:是|为|叫)|"
        r"(?:身份证(?:号|号码)?|手机(?:号码?)?|电话(?:号码?)?|联系电话|联系方式|微信(?:名|号|账号)?|"
        r"银行卡号?|账号|账户|门牌(?:号码?)?|房间号|房号|"
        r"(?:订单|预约|申请|操作|支付|付款|交易)(?:单|流水)?(?:号|号码|编号|标识))"
        r"\s*[:：=])\s*[^,，。;；!！?？\n【]+",
        "【隐私】",
        t,
    )
    # A credential value can contain spaces. Do not stop halfway through it.
    t = re.sub(
        r"(?i)(?:https?://|www\.)[^,，。；！？\s]+|"
        r"(?:[a-z_-]*?(?:token|secret|password|api[_ -]?key|authorization)|密码|密钥|口令|验证码)"
        r"\s*[=:：＝是为 ]*\s*[^,，。;；!！?？\n]+",
        "【隐私】",
        t,
    )
    t = re.sub(
        r"(?:(?:工作单位|就职单位|任职单位|公司名称|单位名称|就读学校|所在学校|学校名称|"
        r"公司|单位|学校|雇主)\s*(?:叫作?|名为|是|为|位于|在|[:：=])|"
        r"(?:我|本人|孩子)(?:现在|目前)?(?:任职于|就职于|供职于|就读于))"
        r"[^,，。;；!！?？\n]+",
        "【隐私】",
        t,
    )
    # Keep frequency and ordinary expressions such as 在家办公 or 去公司一次.
    # An unqualified public destination (e.g. a university stop) stays usable.
    t = re.sub(
        r"((?:我|本人|孩子)(?:现在|目前|平时)?在)"
        r"(?:[^,，。;；!！?？\n]{1,48}?(?:公司|集团|研究院|研究所|医院|大学|学院|学校|中学|小学|幼儿园|厂|工作室|门店|商场|中心|大厦|园区|实验室|酒店)"
        r"(?=工作|上班|实习|任职|上学|就读|读书|学习)|"
        r"(?!(?:家|家中|家里|家里远程|家中远程|家远程|网上|线上)(?:上班|实习|任职|上学|就读))"
        r"[一-龥a-zA-Z0-9·]{2,32}?(?=上班|实习|任职|上学|就读))",
        r"\1【隐私】",
        t,
    )
    # Numbers, contact IDs and tagged payment references were removed by redacted().
    t = re.sub(
        r"(?i)(?:(?:经度|纬度|gps|坐标)\s*[:：=]?\s*)?[+-]?\d{1,3}\.\d{3,}(?:\s*[,， /]\s*[+-]?\d{1,3}\.\d+)?",
        "【坐标】",
        t,
    )
    t = re.sub(r"(?i)[a-z0-9_./+=-]{18,}|(?<!\d)\d{7,}(?!\d)", "【隐私】", t)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", t)


def tenant_redacted(text: str) -> str:
    """Mask tenant text before storing, indexing or reusing a conversation.

    Keep the original punctuation and units in history. A second check on
    compatibility forms prevents full-width credential labels evading the
    same rules the model receives. Never truncate before redacting.
    """
    source = _private_spans(redacted(text))
    folded = unicodedata.normalize("NFKC", source)
    if source != folded:
        protected = _private_spans(redacted(folded))
        if protected != folded:
            return protected
    return source


# Evidence for a topic allows the semantic parser to interpret novel wording.
# A model seeing the prior snapshot is not sufficient evidence of a new request.
TOPICS = {
    "district": "区|区域|地段|全市|全杭州|" + "|".join(AREAS),
    "mode": "合租|分租|分间|单间|整租|整套|独租|合住|同住|舍友|室友|一人住|一个人住|租法|租型|租赁方式",
    "budget": r"预算|月租|租金|房租|价格|费用|元|块|百|千|万|折|减半|翻倍|(?<![a-z\d])\d{3,}(?!\d|分钟)",
    "minimum": r"最低|下限|至少|不低|不少|起步|起租|以上|区间|范围|低于|少于|\d+(?:元|块)?(?:到|至|[~—-])\d+",
    "minutes": "分钟|小时|刻钟|钟头|半个点|时长|用时|耗时|通勤时间|车程|路上|分以内|分之内",
    "station": "站|通勤|去|到|公司|上班|终点|目的地|工作地点",
    "condition": r"[一二两三四五六七八九十\d](?:点|时)|\d:\d|周[一二三四五六日末天]|星期|礼拜|工作日|平日|早上|下午|晚上",
    "commuteMode": "地铁|公交|巴士|公共交通|走路|步行|骑|单车|自行车|开车|自驾|驾车|打车",
    "order": "排|先看|先给|优先|靠前|前面|最短|最快|便宜|由低|从低|匹配度",
    "cat": "猫|宠物",
    "bathroom": "独卫|卫生间|卫浴|浴室|厕所|洗手间",
    "quiet": "安静|清静|安宁|清幽|静音|隔音|睡|噪|吵|闹|声音|打扰|嘈杂|临街|马路|车流|主路",
}
TOPICS.update(preferCat=TOPICS["cat"], preferBath=TOPICS["bathroom"], quietRequired=TOPICS["quiet"])


def reconcile(text: str, proposal: dict, local: dict, previous: dict) -> dict:
    """Model first for semantics. Only independently checkable facts override a proposal."""
    t = normalize_numbers(text)
    prices = price_text(t)
    patch = {
        key: value
        for key, value in proposal.items()
        if key in local
        or (key in TOPICS and re.search(TOPICS[key], prices if key in {"minimum", "budget"} else t))
    }
    may_clear = re.search(rf"{REMOVE}|清空|不再|均可|都行|都可以|没要求|都能接受|都看看|无所谓", t)
    for key, value in list(patch.items()):
        # Explicit removals of monetary limits need independent confirmation.
        # A cancellation in another clause or a sort request cannot authorize one.
        if value is None and key not in local and (key in {"budget", "minimum"} or not may_clear):
            patch.pop(key)
    # A reset is authoritative even when the model echoes the previous state.
    if set(local) == set(Filters.model_fields):
        return local.copy()
    # Hard physical attributes and open price bounds require explicit evidence.
    for key in (
        "rooms",
        "halls",
        "facing",
        "minArea",
        "maxArea",
        "balcony",
        "budgetExclusive",
        "minimumExclusive",
    ):
        if key in local:
            patch[key] = local[key]
    for key in ("budget", "minimum", "minutes"):
        if key in local:
            patch[key] = local[key]
        elif patch.get(key) is not None:
            numeric = (
                r"\d|分钟|小时|刻钟|钟头|分以内|半个点"
                if key == "minutes"
                else r"\d{3}|折|百|万|千|半价|减半|翻倍|[一二三四五六七八九\d]成"
            )
            if not re.search(numeric, t if key == "minutes" else prices) or (
                key != "minutes"
                and patch[key] in (local.get("minimum"), local.get("budget"))
                and not re.search(r"恰好|正好|只能|固定|到|至|~|-", t)
            ):
                patch.pop(key)
    if "minutes" in local and local["minutes"] is None and "station" not in local:
        for key in ("station", "commuteMode", "order", "condition"):
            if key not in local:
                patch.pop(key, None)
    if station := patch.get("station"):
        # Anchor a model destination in this turn and strip a redundant station suffix.
        station = re.sub(r"(?:地铁)?站$", "", station)
        if not station or station not in text or GENERIC_PLACE.fullmatch(station):
            patch.pop("station")
        else:
            patch["station"] = station
    if district := patch.get("district"):
        remaining = t
        for stop in (patch.get("station"), previous.get("station")):
            if stop:
                remaining = remaining.replace(stop, "")
        if district.removesuffix("区") not in remaining:
            patch.pop("district")
        elif district in AREAS:
            patch["district"] = district + "区"
    if when := patch.get("condition"):
        when = when.replace("前出发", "出发")
        if re.fullmatch(r"(?:周末|工作日)(?:[01]\d|2[0-3]):[0-5]\d(?:出发|前到达)", when):
            patch["condition"] = when
        else:
            patch.pop("condition")
    # Preserve the model's station/intent interpretation. Explicit categorical
    # choices, including the complement of a negated rental mode, take precedence.
    for key in (
        "district",
        "station",
        "mode",
        "commuteMode",
        "condition",
        "order",
        "quiet",
        "quietRequired",
    ):
        if key not in local:
            continue
        value = local[key]
        if (
            key not in patch
            or value is None
            or key in {"district", "mode", "commuteMode", "condition", "order", "quietRequired"}
        ):
            patch[key] = value
    if "quietRequired" in local:
        patch["quiet"] = local["quiet"]
    if (
        local.get("quiet")
        and not local.get("quietRequired")
        and not re.search(r"必须|一定|硬要求|务必|非得|不能接受|必需|只能|绝对", t)
    ):
        if local.get("quietRequired") is False:
            patch["quietRequired"] = False
        else:
            patch.pop("quietRequired", None)
    if not patch.get("quiet", previous.get("quiet", False)) and "quiet" in patch:
        patch["quietRequired"] = False
    for hard, soft, attr in (("cat", "preferCat", "猫"), ("bathroom", "preferBath", BATH)):
        priority = any(
            re.search(attr, clause)
            and re.search(
                rf"{HARD}|要带(?:{attr})|(?:没|没有|不能)(?:养)?(?:{attr}).{{0,6}}(?:不看|不要|不用|不考虑|跳过)",
                clause,
            )
            for clause in re.split(SPLIT, t)
        )
        if hard not in patch and soft not in patch and hard in local:
            patch.update({hard: local[hard], soft: local[soft]})
        if patch.get(hard) and patch.get(soft) and hard in local:
            patch.update({hard: local[hard], soft: local[soft]})
        if local.get(hard) and priority:
            patch.update({hard: True, soft: False})
        elif local.get(hard) is False and not local.get(soft):
            patch.update({hard: False, soft: False})
        elif local.get(soft):
            patch.update({hard: False, soft: True})
        elif patch.get(soft):
            patch[hard] = False
        elif patch.get(hard):
            patch[soft] = False
        elif hard in patch and previous.get(soft) and may_clear:
            patch[soft] = False
    return patch


async def extract(
    text: str, context: dict | None = None, *, audit: dict | None = None
) -> tuple[dict, str]:
    text = redacted(text)
    previous = (context or {}).get("filters", {})
    local = local_changes(text, previous)
    if audit is not None:
        audit["local"] = local.copy()
    if os.getenv("RENT_PARSER", "local") != "qwen":
        return local, "local"
    messages = PROMPT.format_messages(
        text=text, context=json.dumps(context or {}, ensure_ascii=False)
    )
    try:
        msg = await cloud.chat(
            [
                {"role": role, "content": msg.content}
                for role, msg in zip(("system", "user"), messages, strict=True)
            ]
        )
        data = json.loads(msg["content"])
        patch = Filters.model_validate(data).model_dump(exclude_unset=True)
        if audit is not None:
            audit["qwen"] = patch.copy()
        return reconcile(text, patch, local, previous), "qwen"
    except (cloud.CloudError, ValueError, KeyError, IndexError, TypeError, ValidationError):
        return local, "fallback"
