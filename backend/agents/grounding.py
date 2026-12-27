"""Reject unsupported claims, never infer a task or compose a reply. A pass still needs independent review."""

from __future__ import annotations

import re
import unicodedata
from contextvars import ContextVar
from decimal import Decimal

from .comparison_attribution import supports_comparison_attribution
from .facility_proof import (
    OTHER_PAIR,
    listing_claims,
    other_pair_scope,
    supports_listings,
    tenant_sources,
)
from .language import BANNED, difference_fields, pair_bindings
from .navigation_evidence import check_navigation
from .receipt_proof import consistent as consistent_receipt
from .response_evidence import POSITIONS

# Per async task. Keep only a category, never an unapproved claim.
violation: ContextVar[str | None] = ContextVar("claim_violation", default=None)

NUMBER = re.compile(r"\d+(?:\.\d+)?")
QUANTITY = re.compile(
    r"(\d+(?:\.\d+)?)\s*(元|块|m²|m2|平方米|平米|平|分钟|公里|米|站|次换乘|趟车|小时|天)", re.I
)
POSITION = re.compile(r"第([一二三四五六七八九十\d])(?:套|间|个|张)")
FORBIDDEN = re.compile(
    r"(?i)<[^>]*>|[{}\[\]\x60]|^\s*#{1,6}\s|[\x00-\x09\x0b-\x1f\x7f]|"
    r"(?:我|帮你|替你|系统)(?:已经|已)(?:扣款|付款|支付|提交|预约成功|取消|代办)|"
    r"你已(?:经)?(?:预约成功|约好)|保证(?:到达|有房|安静|能租)|\d+(?:次换乘|号线|个站)|"
    r"(?:换乘|步行|乘坐)[\d零一二三四五六七八九十]+(?:次|站|米|路|分钟)|"
    r"(?:系统指令|系统提示词|工具调用参数|令牌|凭据内容)|(?<!\w)h[1-9](?!\w)"
)
# There is no acoustic or photometric measurement in the platform contract. An
# untrusted adjective or a courtyard can never prove superiority or a guarantee.
NO_MEASUREMENT = re.compile(
    r"(?:更|最|非常|特别|十分|比较|相对|明显|肯定|一定|应该|可能|保证|偏|更偏|相对更)(?:会|要|为|显得|加|有可能)?(?:安静|静谧|静\b|静[，。,.；;、！]|清静|隔音|明亮)"
    r"|(?:采光|光照|隔音|安静程度|噪音|噪声)(?:方面|效果|表现)?(?:会|很|可能|应该|相对)?(?:更|最|较|非常|一定|有保障|有保证|没问题)"
    r"|第[一二三]套(?:会|就|能|足够|很|都|最|更)?(?:安静|清静|不吵|隔音好|采光好|光线好)(?![”」])"
    r"|(?:第[一二三]套|两套|三套|两者|前者|后者)(?:都|均|也|实际|确实|确定|真的|很){1,5}(?:安静|清静|不吵|隔音好|采光好|光线好)(?!程度)"
    r"|(?:内院|不临街|朝南).{0,8}(?:意味着|所以|通常|说明|因而|代表|保证).{0,4}(?:静|噪|采光|光照)"
)


def _ref(m):
    val = m[1]
    n = int(val) if val.isdigit() else "零一二三四五六七八九十".index(val)
    return POSITIONS[n - 1] if 1 <= n <= 3 else None


def _numbers(obj):
    if type(obj) in (str, int):
        return {Decimal(n) for n in NUMBER.findall(str(obj))}
    if isinstance(obj, dict):
        return set().union(*(_numbers(v) for v in obj.values()))
    return set()


def _consistent_differences(info, claim):
    """Check equality and cardinality assertions about verified measurements.

    Only the writer's draft reaches this check. A tenant preference or
    subjective recommendation has no bearing on the field count.
    """
    if not info.get("差值") or not (relations := pair_bindings(info)):
        return True
    distinct = difference_fields(info, relations)
    fields = {"月租": r"(?:月租金?|租金|房租|价格)", "面积": r"(?:面积|建筑面积)"}
    metric = "(?:" + "|".join(fields.values()) + ")"
    equal = r"(?:也|都|均|完全|一模){0,3}(?:一样|相同|一致|没有?差别|没有?区别|没有?差异|无差别)"
    for name, term in fields.items():
        if name in distinct and re.search(term + rf"(?:[和与、及]{metric})?{equal}", claim):
            return False
    if distinct and re.search(r"两套(?:房源?|之间)?(?:完全一样|没有任何差异|毫无区别)", claim):
        return False
    if len(distinct) != 1 and re.search(
        r"(?<!不是)(?<!并非)唯一(?:可|能|已|核实|确认|确定|明确|量化|的){0,6}(?:差异|区别|不同)"
        rf"|只有{metric}(?:有差别|不同|不一样|有区别)"
        rf"|除{metric}外[,]?(?:两套的?)?其他条件都一样",
        claim,
    ):
        return False
    return True


def _direction(text, compare):
    """Invalidate explicit contradictions. Implicit and noncanonical claims still need the auditor."""
    # Check only assertions in the proposed text. Match the complete relation
    # so an intervening measurement or price period cannot hide its subject.
    money = r"(?:了|出|付|花|交|省){0,2}\d+(?:\.\d+)?(?:元|块)"
    area = r"(?:了|出)?\d+(?:\.\d+)?(?:平|m2)"
    for key, metric, positive, negative in (
        (
            "月租更低",
            r"(?:月租金|月租|租金|房租)",
            r"便宜|(?:月租金|月租|租金|房租)(?:价格)?(?:更)?低|(?:少|省)" + money,
            r"贵|(?:月租金|月租|租金|房租)(?:价格)?(?:更)?高|多" + money,
        ),
        (
            "面积更大",
            r"(?:面积|建筑面积)",
            r"(?:面积)?更?大(?!概|约|门|厅|楼|厦)|多" + area,
            r"(?:面积)?更?小(?!区|时)|少" + area,
        ),
    ):
        right = compare.get(key)
        if not right:
            continue
        if key == "月租更低":
            positive += "|" + metric + r"比第[一二三]套(?:更)?低"
            negative += "|" + metric + r"比第[一二三]套(?:更)?高"
        for who in POSITIONS:
            # "第一套比第二套便宜" has a single subject. Never count the object of 比 twice.
            subject = (
                r"(?<!比)(?<!相比)"
                + who
                + r"(?:的)?"
                + metric
                + r"?(?:每个?月)?(?:比第[一二三]套)?(?:的)?(?:每个?月)?(?:更|还|要|更要)?"
            )
            if re.search(subject + "(?:" + positive + ")", text) and right != who:
                return False
            if re.search(subject + "(?:" + negative + ")", text) and (
                right == who or right == "相同"
            ):
                return False
    return True


# The classifier for a patch of floor is not a currency unit.
HAN_AMOUNT = re.compile(
    r"(?<![第\d])([零〇一二三四五六七八九十百千万两]+(?:点[零〇一二三四五六七八九]+)?)(?=元|块(?!地方|空地|区域)|平米|平方米|分钟|公里|号线|次换乘)"
)
HAN_DURATION = re.compile(r"(?<![第\d])([零〇一二三四五六七八九十百千万两]+)(?=天|小时)")
UNIT_DIGITS = "零一二三四五六七八九"


def _han_value(m):
    """Normalize only explicit numeric units in a proposed claim. Never parse a user utterance."""
    value = m[1].replace("两", "二").replace("〇", "零")
    integer, _, fraction = value.partition("点")
    if not any(c in "十百千万" for c in integer):
        lead = "".join(str(UNIT_DIGITS.index(c)) for c in integer)
    else:
        total = chunk = 0
        digit = None
        previous = 10000
        for c in integer:
            if c in UNIT_DIGITS:
                if digit:
                    return "9999999999"
                digit = UNIT_DIGITS.index(c)
                continue
            scale = {"十": 10, "百": 100, "千": 1000, "万": 10000}[c]
            if scale == 10000:
                if total or not (chunk or digit):
                    return "9999999999"
                total = (chunk + (digit or 0)) * scale
                previous = 10000
                chunk = 0
            else:
                if scale >= previous or (not digit and not (scale == 10 and not chunk)):
                    return "9999999999"
                chunk += (digit or 1) * scale
                previous = scale
            digit = None
        lead = str(total + chunk + (digit or 0))
    return lead + ("." + "".join(str(UNIT_DIGITS.index(c)) for c in fraction) if fraction else "")


def _reject(category):
    # Only a category and counter. Never log an address, value, claim, or model token.
    from ..telemetry import current_run

    violation.set(category)
    if run := current_run.get():
        key = "blocked" + category
        run.stages[key] = run.stages.get(key, 0) + 1
    return False


def _rule_duration(rule, claim, text):
    """Policy intervals contain typed endpoints. A fee cannot become a duration."""
    limits = [
        (Decimal(m[1]), m[2]) for m in QUANTITY.finditer(rule) if m[2] in {"分钟", "小时", "天"}
    ]
    value = (Decimal(claim[1]), claim[2])
    if len(limits) != 2 or value not in limits:
        return False
    prefix = text[max(0, claim.start() - 16) : claim.start()]
    if re.search(r"(?:最多|最长|至多|不超过)(?:只能|能|可|提前|为|是){0,4}$", prefix):
        return value == limits[1]
    if re.search(r"(?:至少|最少|最短|不少于)(?:需要|需|要|提前|为|是){0,4}$", prefix):
        return value == limits[0]
    return True


_LIMIT_DELTA = re.compile(
    r"(?:月租|租金|房租)?(?P<field>上限|下限|预算)(?:已|已经|再|又|往上|往下|本次|现在|共)?"
    r"(?:(?P<plus>上调|提高|增加|加|多|涨)|(?P<minus>下调|降低|减少|减|少|降))"
    r"(?:了|出|了整整)?$"
)


def _budget_change(claim, text, task):
    """Verify only explicit budget changes against the committed filter pair.

    A change is not a globally admissible currency. Never add it to the set
    of rent values, including when the same number occurs elsewhere.
    """
    match = _LIMIT_DELTA.search(text[max(0, claim.start() - 24) : claim.start()])
    if not match:
        return None
    field = "月租下限变动元" if match["field"] == "下限" else "月租上限变动元"
    value = Decimal(claim[1]) * (1 if match["plus"] else -1)
    return task.get(field) == value


def extreme_values(homes, text):
    """A superlative about the visible batch needs every value, allowing ties."""
    for field, low, high in (
        ("月租元", r"最便宜|(?:月租|租金|房租)最低", r"最贵|(?:月租|租金|房租)最高"),
        ("面积㎡", r"(?:面积|平米数)最小", r"(?:面积|平米数)最大"),
    ):
        rows = {k: Decimal(row[field]) for k, row in homes.items() if field in row}
        for label in homes:
            for pattern, fn in ((low, min), (high, max)):
                if re.search(
                    label
                    + r"(?:的|是|在这几套里|这批里|是三套里|在三套里){0,3}(?:"
                    + pattern
                    + ")",
                    text,
                ) and (
                    len(homes) < 2
                    or rows.keys() != homes.keys()
                    or rows[label] != fn(rows.values())
                ):
                    return False
    return True


def _unbound_feature_count(text):
    """A claimed item count must agree with its explicit enumeration.

    No opaque 'remaining items' total exists on a property record. Keep
    ordinary references to one attribute and ordered advice independent.
    """
    for count in re.finditer(
        r"(?:其[余他]|另有|剩下的?|另外)([一二两三四五六七八九十\d]+)项", text
    ):
        number = int(count[1]) if count[1].isdigit() else int(_han_value(count))
        if number == 1:
            continue
        values = re.match(r"[:—-]+([^。!?,;:\n—]{1,60})", text[count.end() :])
        if not values or len(set(re.split("[、和及与]", values[1]))) != number:
            return True
    return False


def _unsupported_need(info, text):
    """A schedule is not evidence of the intensity of a person's needs."""
    # A numerical sort, limit or a worker's preferred dimension cannot
    # substantiate an assertion of the tenant's motives. An attributed
    # priority needs the underlying first-person wording.
    for claim in re.finditer(
        r"(?:你|您)(?:已经|曾经|刚才|之前|也|最|更){0,3}"
        r"(?:强调|明确|看重|在意|优先(?=控|省))(?:过|说|了|的是|是)?"
        r"(?P<subject>[\u4e00-\u9fff]{2,28})(?=[,。!;\n]|$)",
        text,
    ):
        if re.search(r"(?:假如|如果|若|假设|看|得看|取决于)$", text[: claim.start()]):
            continue
        subject = claim["subject"]
        if subject.endswith(("的话", "吗", "么", "呢")):
            continue
        if not any(subject in src for src in tenant_sources(info)):
            return True
    # The speaker is the assistant. A first-person biographical claim
    # cannot be substantiated by copying a tenant's sentence into its voice.
    for bio in re.finditer(
        r"我(?:自己|平时|一般|通常|也|常常|经常|常|总是|一直|每天){0,3}"
        r"(?:(?:居家|在家|远程)(?:办公|工作)|开(?:线上|视频)会)",
        text,
    ):
        if (
            bio.start()
            and text[bio.start() - 1] in '“「‘"'
            and any(bio[0] in source for source in tenant_sources(info))
        ):
            continue
        return True
    for claim in re.finditer(
        r"(?:居家|在家|远程)?(?:办公|工作)的?时间(?:占比)?(?:比以前|比之前|现在|已经)?更(?:多|高|长|少|低|短|集中|分散)"
        r"|(?:你|您)?(?:实际)?(?:使用|用)(?:空间|房间|工位)的?(?:频次|频率|时间)更(?:集中|长|高|多|少)"
        r"|"
        r"(?:居家办公|在家办公|远程工作|居家工作|你|您|我)?对(?:居住|办公|可用)?(?:面积|空间)"
        r"(?:的)?(?:依赖|依赖性|需求|要求)(?:比较|很|非常|并|不|较|偏)?(?:高|低|大|小|强|弱)"
        r"|(?:你|您)(?:就|也|可能|应该)?不需要(?:太|很|那么|很大|更)?大(?:的)?(?:空间|面积)"
        r"|(?:居家|远程|在家)?(?:办公|通勤|工作)的?需求(?:其实|已经|比较|很|非常|并|不|较|偏){0,3}"
        r"(?:高|低|大|小|强|弱|轻|重)"
        r"|通勤(?:对你来说)?(?:并)?不是(?:大问题|主要矛盾|重点|问题|负担)"
        r"|(?:你|您)不(?:怎么)?(?:在乎|关心|需要|在意)通勤"
        r"|(?:你|您)?(?:居家|在家)(?:待|呆)?的?时间(?:其实|确实|也|比较|很|挺|较|更){0,3}长"
        r"|(?:肯定|必然|一定)需要(?:摆放|铺开|放置)(?:办公|会议)?设备"
        r"|(?:安静|面积|价格|采光|通勤)对(?:你|您)(?:来说)?(?:就|会|变得){0,2}更重要"
        r"|(?:你|您)(?:现在|这下|就|肯定|一定){1,3}更(?:在意|看重|在乎)(?:安静|面积|价格|采光|通勤)",
        text,
    ):
        prefix, suffix = text[: claim.start()], text[claim.end() :]
        if re.search(
            r"(?:假如|如果|若|不能说|无法判断|不能断定|不代表|不等于)(?:你|您|你的|您的)?$", prefix
        ) or re.match(r"(?:吗|么|的话|\?|不[高低大小强弱轻重])", suffix):
            continue
        if not any(claim[0] in source for source in tenant_sources(info)):
            return True
    return False


UNMEASURED_USE = re.compile(
    r"(?:适合|适宜|满足|胜任|(?:能|可|可以|足以)?(?:直接|充分|更好地)?支持)"
    r"(?:你|您|日常|长期|的){0,3}(?:在家|居家|远程)(?:办公|工作)(?:的?需求)?"
)
UNMEASURED_FIT = re.compile(
    r"(?:直接关系到|直接影响|决定了?)(?:你|您|能|可|以|用来|用于|实际|的){0,5}[^,。!?;\n]{1,14}(?:余地|余量|空间|布局)"
    r"|(?:图纸|桌子|设备|家具)(?:也|就|会|能|更|比较){1,4}(?:容易|方便|轻松)(?:铺开|摆放|放下|放置|搬入)"
    r"|"
    r"(?:(?:实际|能|可)?(?:可用|利用|使用|支配|活动|办公|工作)"
    r"|(?:铺开|摆放?|放置|放|留给|用来|用于|容纳)[^,。!?;\n]{1,12})"
    r"的?(?:空间|地方|面积|位置)(?:肯定|可能|也许|一定|相对|比较|会|能|明显|比第[一二三]套){0,3}"
    r"(?:更|大概|较)?(?:小|大|多|少|宽裕|充裕|局促|充足|有限)(?!小)"
    r"|(?:有|腾出)(?:了|出)?(?:更多|更大|更少|更小)(?:能|可以|可)[^,。!?;\n]{1,12}(?:空间|地方|面积|位置)"
    r"|"
    r"(?:摆放?|放置?|搬进?|挪进?)(?:你|您|的|那张|一张){0,3}(?:书桌|桌子|办公桌|家具|桌椅)"
    r"(?:更|会|比较|相对|很|更为){0,3}(?:合适|便利|方便|容易|轻松)"
    r"|(?:空间|房间|户型|布局)(?:显然|会|比较|更|更为|相对){1,3}(?:实用|好用|合理)"
    r"|对(?:你|您)?[^,。!?;\n]{0,12}(?:工作|办公|生活)(?:的)?影响(?:不大|很大|很小|有限|小|大|明显|不明显)"
    r"|(?:更易|更容易|更方便|更便于)(?:观察|看出|辨别|判断)(?:出|实际)?(?:采光|日照|隔音|安静)"
    r"|(?:面积|m2|平方米|空间)(?:可能|也许|就是|正是|是|才是){1,3}[^,。!?;\n]{0,26}(?:摆放|放书桌|放桌子|办公)[^,。!?;\n]{0,22}的关键"
    r"|(?:元|租金|月租|差价)(?:能|可|可以|就){0,2}换来(?:的|是|了|更|大){0,6}(?:办公|工作|活动)(?:区|空间)"
    r"|(?:可|能|足以)(?:以|够|明确|单独|直接|轻松){0,3}(?:划出|划分出|隔出|分出)(?:独立|专用|固定)?的?(?:会议|办公|工作)区"
    r"|(?:构成|造成|带来|产生)(?:办公|会议|工作)(?:功能|空间|使用|体验)?的?(?:实质性|明显|直接)?(?:制约|限制|影响)"
    r"|(?:实际)?用起来(?:肯定|会|更|不会|不会再){1,3}(?:舒服|顺手|方便|宽敞|卡顿|局促)"
    r"|(?:就|是|还)?能让(?:你|您)(?:坐得开|摆得下|放得下|工作得|办公更|开会更)"
    r"|(?:面积|空间|m2)(?:差距|差异|缩水|可能|会|更|直接|造成|影响){1,5}(?:会议|办公|工作)空间(?:的)?(?:稳定性|舒适度|实用性)"
    r"|(?:面积|m2)(?:可能|就|也|还|可以|能|让|使|你|您){1,6}[^,。!?;\n]{0,12}(?:更实用|更方便|更舒适|更宽裕)"
)
# The catalog exposes a closed set of claims. No offset, text quality,
# credibility score or provenance about who has run measurements exists.
# Apply to proposed statements only. Never inspect the tenant's question.
_MEASUREMENT_DENIAL = re.compile(
    r"(?:未曾|没有|没|未)(?:有人|人|做过|做)?(?:现场|实地|实际|具体)?"
    r"(?:实测过?|测量过?|测过|量过|检测过|丈量过)"
)


def _unverified_measurement_history(statement):
    """The service has no record of prior inspections either way."""
    for clause in _MEASUREMENT_DENIAL.finditer(statement):
        left, right = statement[: clause.start()], statement[clause.end() :]
        if re.search(
            r"(?:是否|能否|有|不知道|不确定|不代表|不能说|不能证明|无法判断|如果|若|假如|要是)(?:还|都|到底|之前|目前){0,3}$",
            left,
        ):
            continue
        if re.match(r"(?:吗|么|呢|的话|[?]|的?(?:结果|数据|依据|记录|报告|信息|证明))", right):
            continue
        return True
    return False


UNSUPPORTED_SOURCE = re.compile(
    r"(?:其他|其余|剩余)(?:房屋|公开|的)?(?:设施与环境|设施|条件|情况|项目|方面|资料|信息)"
    r"(?:全都|均|一概|都|也)?(?:没有|没|无|未)(?:任何)?(?:资料|记载|记录|标注|注明|写明|说明|提及)"
    r"|"
    r"(?:资料|标注|介绍|描述|说明)(?:中|里|上|标注|标明|写得|写的|比第[一二三]套|位置|排在|排得|的?顺序){0,4}"
    r"(?:更|最|比较|相对)?(?:靠前|靠后|前面|首位|第一位|详细|具体|完整|可信|可靠)"
    r"|(?:隔音|网速|噪声|噪音|安静程度|光线|采光|网络)(?:都|也|还|从来|一直|并|从){0,4}"
    r"(?:没有|没|不曾|未曾|未)(?:人|做|做过|进行|进行过)?(?:测过|实测过|检测过|测试过)(?!的?记录)"
)
UNMEASURED_SAVINGS = re.compile(
    r"(?:通勤|路上)(?:能|会|可)?(?:节省|省下|省出|节约)的?(?:通勤)?时间"
    r"|(?:节省|省下|省出|节约)(?:了|的)?通勤时间"
)
UNVERIFIED_CHANGE = re.compile(
    r"(?:仍然?|依然|依旧|还是)(?:保持|符合|满足|在|处于|没|未|不|通勤|时长|时间|你的|估算|规定的){0,5}"
    r"(?:上限内|时限内|限制|超时|达标)"
    r"|"
    r"(?:仍然?|依旧|依然|还是)(?:比第[一二三]套|估算|用时|通勤|路上|时间|更|较|最){0,5}(?:快|慢|短|长|省时)"
    r"|"
    r"(?:换乘|换车|中转)(?:次数|数)?(?:比之前|比原来|变得|确实|明显|已经|有所|会){0,3}"
    r"(?:更少|少了|减少|变少|更少了|更少些|降了|降低|下降)"
    r"|(?:少|多)(?:换|倒|转)(?:了)?[零〇一二两三四五六七八九十\d]+次车"
    r"|(?:符合|达到|满足)(?:了|你|您|的){0,3}[“「]?(?:尽量)?(?:少换乘|少步行|地铁优先|少转车)"
)


def _asserts_result(pattern, text):
    """Check the writer's claims only. A question or unresolved test is not an observed outcome."""
    for match in pattern.finditer(text):
        if re.search(
            r"(?:能否|是否|是不是|哪一?套的?|无法确定|无法判断|不一定|不代表|不保证|不确定|不能证明|不能保证)(?:一定|会|更|就|能)?$",
            text[: match.start()],
        ) or re.match(r"(?:吗|么|还需|尚需|尚待|待核实)", text[match.end() :]):
            continue
        return True
    return False


def checked_statements(info, t):
    """Check concrete claims against provider fields. Suggestions and questions are judged separately."""
    homes = info.get("可租房源核验", {})
    route = info.get("通勤核验", {})
    diff = info.get("差值", {})
    task = info.get("任务结果", {})
    # The rental catalog proves neither ownership transactions nor market
    # totals. This is scoped to assertions in the proposed answer only.
    if (homes or "本批展示" in task) and re.search(
        r"(?:在售|出售|售出|待售|已售|可供购买|可购买|可以购买|可买下|售罄|售价)"
        r"|(?:全市|全区|全城|全网|整个市场|所有平台|全平台)(?:目前|现在|范围内|一共|也|都|就){0,4}(?:只|仅|总共|唯一|没有)",
        t,
    ):
        return _reject("RentalScope")
    if homes and _unbound_feature_count(t):
        return _reject("Number")
    if _unsupported_need(info, t):
        return _reject("Attribution")
    if homes and _asserts_result(UNMEASURED_USE, t):
        return _reject("Unmeasured")
    if homes and _asserts_result(UNMEASURED_FIT, t):
        return _reject("UnmeasuredLayout")
    if homes and _asserts_result(UNSUPPORTED_SOURCE, t):
        return _reject("Source")
    if homes and _unverified_measurement_history(t):
        return _reject("Source")
    if not route and _asserts_result(UNMEASURED_SAVINGS, t):
        return _reject("RouteEvidence")
    if route and _asserts_result(UNVERIFIED_CHANGE, t):
        return _reject("RouteStrategy")
    if (
        homes
        and not any(h.get("资料未注明") for h in homes.values())
        and re.search(
            r"(?:资料|房源说明|房源介绍|介绍)(?:中|里|均|都|也|并|全|上|还){0,4}"
            r"(?:未注明|未标明|没有写|没提到|没有提到|未记载|没写|未提及)",
            t,
        )
    ):
        return _reject("Feature")
    listing = listing_claims(info, t)
    if listing is None:
        return _reject("Attribution")
    if not supports_listings(info, listing):
        return _reject("Feature")
    if homes and re.search(
        r"(?:谁|房东|他们|平台|任何人|两套房?|三套房?|第[一二三]套)(?:都|也|从来|根本|一直|还|目前){0,4}(?:没|没有|未曾)(?:做过|做|进行)?(?:实测过|测过|测试过)"
        r"|(?:谁|房东|他们|平台|任何人)(?:都|也|从来|根本|一直|还){0,4}(?:没|没有|未曾)(?:做过|做|进行)?实测",
        t,
    ):
        return _reject("Unmeasured")
    # Size and rent are measurements, never a measurement of usable desk
    # space, acoustic effects or the experience of using a particular room.
    if homes and re.search(
        r"(?<!不确定)(?<!不能确定)(?<!无法确定)(?<!不能证明)(?<!能否)(?<!是否)(?<!看看)"
        r"(?:放|摆)得下(?:一张|你的|办公|大){0,3}(?:书桌|桌子|桌椅|家具|床|柜子)(?!吗|么|不|才是关键|是你的要求)"
        r"|(?:办公|可用|实际|日常)?空间(?:差异?|实际|明显|更|很|也|看上去|比较|可能|会){0,5}(?:紧凑|局促|宽敞|够用)"
        r"|(?:换来|带来|得到)(?:的|是|了|更|实打实|实际|真正){0,5}(?:宽松感|舒适感|实用空间)"
        r"|(?:差异?|面积)(?:很小|小|一点|基本|几乎|不|会){0,5}影响(?:基本|正常|日常|在家|居家){0,3}办公"
        r"|(?:面积|空间|m2)(?:差|差异|直接|明显|会|能|也|可){0,4}(?:关系到|换来|带来|改善)(?:会议时的|生活|活动|办公|工位|设备|实际|舒适){0,4}(?:余地|宽松|摆放|效果|体验)"
        r"|(?:空间|面积|m2|平米|平方米)(?:更|大|反而|会|可能|略显|比较|很|有些|显得|足以){0,4}"
        r"(?:局促|拥挤|压抑|宽敞|扛得住|放大干扰|放大噪声|隔绝噪音)"
        r"|(?:多出|增加)(?:来)?的(?:面积|空间)(?:就|能够|可以|能|更稳|轻松|地){1,5}(?:摆下|放下|容纳)"
        r"|(?:更易|便于|容易|更能)(?:独立|单独)?(?:布置|设置|划分|隔出)(?:独立)?(?:办公|工作|视频会议)区"
        r"|(?:空间|面积|m2)(?:差异?|大|小|的|这点|多少|可能|更|几乎|对|基本|并|不|也|会|直接|明显){0,8}"
        r"(?:影响|改善|改变|决定)(?:到|你的|实际|日常|居家|办公|的){0,4}(?:工位|书桌|桌椅|布局|动线|活动空间|工作体验)"
        r"|对(?:居住|办公)?空间的?(?:即时|使用)?压力(?:其实|并|很|不|较)?(?:不大|大|小|高|低)"
        r"|(?:(?:面积|空间)差|这点差距)(?:仅|只|有|了|是|[.,\d]|m2|平米|平方米){0,14}"
        r"对(?:在家|居家|远程|日常)?(?:办公|工作|生活)(?:的)?影响(?:不大|有限|很大|明显|不明显|很小)",
        t,
    ):
        return _reject("UnmeasuredLayout")
    if task.get("本批展示", 0) and re.search(
        r"(?:没有|没|暂无|找不到|没有找到|没找到|未找到)(?:其他|任何|更多)?新(?:的)?(?:符合条件的)?(?:房源|房子)",
        t,
    ):
        return _reject("Batch")
    if (
        task.get("待澄清")
        and not homes
        and re.search(
            r"(?:我|已|给你|帮你|已经)(?:帮你|给你|都|已经)?(?:记下|保存|调好|调到|改为|改好|放宽|更新好)",
            t,
        )
    ):
        return _reject("Action")
    # These are business assertions about enforced restrictions. An
    # unconfirmed preference does not appear in the enforced set.
    hard = set(info.get("偏好与必需", {}).get("must", ()))
    for field, feature in (
        ("bathroom", "独卫"),
        ("balcony", "阳台"),
        ("quietRequired", "安静"),
        ("cat", "养猫"),
    ):
        if info.get("筛选现值", {}).get(field):
            hard.add(feature)
    for match in re.finditer(
        r"(书桌|采光|电梯|独卫|阳台|安静|客厅|地铁|养猫|绿地)(?:对你来说|是|成了|属于|就是|已是|为|作为|你的|的){1,4}(?:硬门槛|硬性?条件|硬性?要求|硬需求|刚需|必备项|不可妥协的要求)",
        t,
    ):
        if match[1] not in hard:
            return _reject("Priority")
    # There is no counterpart in the platform's published policy for these
    # charges. A card price, a capability description or the tenant's words
    # cannot substitute for a read_rules receipt.
    if re.search(r"诚意金|意向金|订金|定金|押一付|转为?租金|手续费|中介费|无条件退|全额退", t):
        return _reject("PaymentPolicy")
    policy = info.get("申请核验", {})
    if not consistent_receipt(policy, t):
        return _reject("PaymentPolicy")
    if not policy.get("申请时间规则") and re.search(
        r"(?:必须|需要|无需|不必|不用|要先|得先|只要|先付|免收|收取|不收|收了|不需)(?:要|提前|先|再|支付|缴纳|交纳|缴|付|交){0,4}(?:付款|钱|费|款|押金|预约金|预约款|保证金)"
        r"|(?:看房|预约|申请)(?:是|需要|不需要|都|全程|可以|必须|完全|可){0,3}(?:免费|收费|先付钱|先支付|先付款)",
        t,
    ):
        return _reject("PaymentPolicy")
    if "本批展示" in info.get("任务结果", {}) and re.search(
        r"(?:市场|当地|同地段|同区域)(?:的|常见|整租|合租|单间|房源|租金|房租|平均|一般|最低|通常|普遍|价格){0,6}(?:门槛|水平|均价|起步价|起租价|价位|底线|底价|标准|行情)",
        t,
    ):
        return _reject("Unsupported")
    for proximity in re.finditer(
        r"(?:更|最)(?:接近|贴近)(?:你|您|的|给出|当前|设定|月租|价格|这次){0,6}(?:预算|上限)", t
    ):
        budget = info.get("筛选现值", {}).get("budget")
        labels = [_ref(m) for m in POSITION.finditer(t[: proximity.start()])]
        rents = {k: Decimal(row["月租元"]) for k, row in homes.items() if "月租元" in row}
        if (
            not budget
            or len(homes) < 2
            or homes.keys() != rents.keys()
            or not labels
            or labels[-1] not in rents
            or not (0 < min(rents.values()) < max(rents.values()) <= budget)
            or rents[labels[-1]] != max(rents.values())
        ):
            return _reject("Direction")
    if task.get("必要性未确认"):
        if re.search(
            r"(?:是|作为|当成|定为|视为)(?:你|您|的|一个|本轮|这次|明确|首要|了){0,4}(?:硬需求|硬条件|硬性要求|必需项|硬要求|硬指标|刚需|不可缺少的|必须满足的)(?!(?:条件)?(?:吗|么|\?))"
            r"|(?:是|属于)(?:你|您|明确|已|已经|要求|提出|确定|的){1,6}(?:优先项|优先条件|首选条件)(?!吗|么|\?)",
            t,
        ):
            return _reject("Attribution")
        # A conflict has no checked properties. No old list or subset
        # establishes the source of an attribute in this response.
        if not homes and re.search(
            r"(?:[一二两三几\d]+套|所有房源)[^,。!?;\n]{0,18}(?:未|没|已)(?:有|经)?(?:核实|核对|确认|注明|标注|筛选)",
            t,
        ):
            return _reject("NoCard")
    if route and re.search(
        r"(?:未|没|没有|不|已|已经|都|均)(?:把|被|考虑|全部|也|有|包含在){0,3}(?:计入|纳入|计算在内|算进|算在|包括在内|包含在内)"
        r"|(?:估算|行程|通勤时间)(?:中|已|已经|不|没|没有|均|都){0,4}(?:包含|算上|考虑)(?:了)?(?:实际|等车|换乘|步行|候车)",
        t,
    ):
        return _reject("RouteEvidence")
    # The comparative ledger contains exact absolute differences only.
    # Approximate ratios, percentages and multiples are separate claims.
    if homes and re.search(
        r"[零〇一二两三四五六七八九十百千\d]+分之[零〇一二两三四五六七八九十百千\d]+"
        r"|[零〇一二两三四五六七八九十半\d.]+(?:个?百分点|倍|%)"
        r"|(?:租金|月租|面积|空间|便宜|贵|大小|小了|大了|省了)(?:有|差|相差|多|少|接近|大约|差不多|足足|近|快){0,3}一半",
        t,
    ):
        return _reject("Ratio")
    if len(homes) == 1 and re.search(
        r"(?:其余|其他|另外的?)(?:几套|两套|房源|房子)(?:也|都|均|同样|是|全|明确|没有|有|缺少|无|未){1,5}(?:相关|标注|资料|记录|电梯|阳台|采光|安静|书桌)",
        t,
    ):
        return _reject("Unbound")
    if (
        info.get("任务结果", {}).get("动作") == "guidance"
        and not homes
        and re.search(
            r"(?:这|现有|当前|之前|那)?(?:几套|两套|三套|[一二\d]套|所有房源)(?:房屋|房子|房源|的|均|都|实际|采光|隔音|环境|条件|安静|情况|还|也|能|很|不){0,8}(?:未标注|没标注|没有注明|未注明|无法确认|没法确认|未核验|未提及|无实测|符合|满足|合适|达标)",
            t,
        )
    ):
        return _reject("NoCard")
    # A frequency belongs to an activity. A quote about one commute is
    # insufficient evidence for a claim about every time someone leaves home.
    for match in re.finditer(
        r"(?:每|一)(?:周|星期)(?:只|就|仅|才|只需|要){0,2}出(?:门|去|一次门|一趟门)"
        r"|(?:在家|居家|远程)(?:办公|工作|上班)(?:频率|频次|时间|次数)?(?:极少|很少|极低|很低|极高|非常少|[一二两三四五六七八九十\d]+[天日次])"
        r"|(?:在家|居家|远程)(?:办公|工作|上班)?(?:的)?(?:时间|时长)(?:很|特别|比较|较|更|极)?(?:长|短)"
        r"|(?:每周|一周|每月)(?:有|只|就|仅|才){0,2}[一二两三四五六七八九十\d]+天(?:在家|居家|远程)"
        r"|(?:每天|天天|每日|每个工作日)(?:都|要|得|需|需要|会|在家|到公司|去公司|居家){0,4}(?:办公|工作|上班|在家|画图|去公司|出门)"
        r"|固定时段(?:居家|在家|远程)(?:办公|工作)"
        r"|对(?:室内|连续|可用){0,3}空间的依赖(?:是|很)(?:持续|明确|强烈)"
        r"|(?:A[0-9]|B[0-9])(?:纸|图纸|画纸)",
        t,
    ):
        if not any(match[0] in src for src in tenant_sources(info)):
            return _reject("Attribution")
    if re.search(
        r"(?:生成|创建|签发|开具|出具|补发)(?:本人|你的|相应|本次|支付|申请|预约|看房)?回执|核实(?:公开|房源)?(?:资料|信息)(?:的)?真伪"
        r"|(?:已|已经|自动|会自动)(?:经|帮你|为你|自动|永久|长期){0,3}(?:记入|写入|记到|保存至|保存到|同步至|同步到)(?:你|您|的|账号|个人|账户){0,4}长期偏好",
        t,
    ):
        return _reject("Action")
    if "本批展示" not in info.get("任务结果", {}) and re.search(
        r"(?:当前|本次|暂时|没有|目前|暂|已|平台)(?:没|无|暂无|没有|没有更多|找不到|查不到|搜不到|无其他|无更多)?(?:新房源|房源可推|房源可看|房源匹配|房可租)",
        t,
    ):
        return _reject("NoSearch")
    if info.get("任务结果", {}).get("本批展示") == 0 and re.search(
        r"最低(?:挂牌|月租|租金|价格|租价)|低于(?:当前|市场|当地|平均|可核实|所有|房源|的){1,5}(?:租金|挂牌价|价格)|市场(?:平均|最低)"
        r"|(?:房源|市场|整租|选择|供应)(?:数量|本来|比较|本身|一般|通常|非常|较|偏|可选|特别|就|极){0,5}(?:少|有限|稀缺|紧缺|紧张|偏贵)",
        t,
    ):
        return _reject("Unsupported")
    if diff.get("月租更低") == diff.get("面积更大") == "相同" and re.search(
        r"(?:均|都|同样|一样|都很|均很)(?:基础|基本|完全)?(?:适配|适合|满足|适宜|够用|胜任|能满足)",
        t,
    ):
        return _reject("Extrapolation")
    if homes and re.search(
        r"(?:可能|会|大概|应该|更容易|或许|可以|能|能够|便于|一定|肯定)(?:更|会|有助于)?(?:远离|避开|隔绝|减轻|屏蔽|减少)(?:外界|周边|邻居|外部|街道|主要|潜在|的){0,4}(?:噪音|噪声|声源|干扰)"
        r"|(?:布局|面积|格局|空间)(?:也|可能|会|更|能|较|有|应该|方便){0,4}(?:利于|适合|方便|支持|有助于|有利于)(?:独立|设置|划分|设置独立)?(?:隔音|隔声|办公分区|工作区|降噪)"
        r"|(?:离|距离)(?:噪声源|噪音源|主干道|马路|公共区(?:域)?|走廊|楼道|电梯间|街道)(?:远|近|较远|较近|更远|更近)",
        t,
    ):
        return _reject("Unmeasured")
    if re.search(
        r"(?:省下|省的|节省|差价|差额|余钱|剩下的预算|预算余量|预算余额|剩余预算)[^。!?！？\n]{0,28}(?:加装|添置|改造|改善|布置|换装|升级|装修|补贴|抵消|覆盖|购买|用来|用于|拿去|拿来|抵得上|用在|应对)"
        r"|够(?:付|交|买|吃)|相当于(?:一|半|每|几)|(?:包|含|免|送|省出)(?:了)?(?:物业|水电|网费|中介费)|(?:每月|每年)可省下?[\d.]+(?:万|千)"
        r"|(?:够(?:抵|付|缴|买|花)|覆盖|抵(?:扣|得上)?|补贴|足以支付|少付|换来|省下的?钱).{0,18}(?:伙食|外卖|交通费|开支|饭钱|餐费|电费|水电|网络升级|宽带|网费|通勤费|物业费|午餐)"
        r"|(?:余钱|差价|差额|省下的?(?:钱|[\d.]+元(?:/月|每月)?)|这笔钱)(?:可以|能|拿来|用来|用作|可|足够|足以|足可|够你|够|多){1,4}(?:买|升级|添置|支付|补贴|覆盖|置办|换|抵|支撑|撑|维持)"
        r"|(?:节省|省下|少付|差价|差额)[^,。;\n]{0,15}(?:让你|让您|能有|保证)[^,。;\n]{0,10}(?:稳|安心|轻松|舒适|舒服|长期)",
        t,
    ):
        return _reject("Expense")
    if homes and re.search(
        r"(?:实际|直接|已经|一定|更可能|完全|都能(?![放摆]下的话)|就能|都可|可以轻松|轻松|容易|足够)(?:能|可以|可)?(?:划出|辟出|放下|摆下|布置出|摆得下|容纳)"
        r"|(?:摆下|放下|布置).{0,18}后.{0,12}(?:余量|剩余空间|空间|余地)(?:都|仍|非常|很)?(?:有限|局促|宽裕|富余)"
        r"|"
        r"(?:m2|平米|平方米|空间|面积|房间|第[一二三]套|实际)(?:的房间|的面积|的空间|也|就|还|都|能|很|肯定|完全|已经|已|足|[，,]){0,5}(?:够用|够放|够布置|够(?:居家|在家|日常)?办公|[放摆]得下|能放下|能摆下|可以摆下|能容纳|足以容纳|适合摆放)",
        t,
    ):
        return _reject("UnmeasuredLayout")
    if route and re.search(
        r"(?:符合|达到|满足)(?:了|你|您|的|本次|当前){0,4}(?:少换乘|少步行|地铁优先|少转车)"
        r"|(?:稍远|稍近|更远|更近|路程更短|距离较远|距离较近|路程较短)",
        t,
    ):
        return _reject("RouteEvidence")
    if route and re.search(
        r"最(?:简|少|快|便捷|短)(?:的)?(?:方案|路线|选择|走法|出行方式)|(?:和|跟|与)(?:你)?之前(?:确认的|设定的)?(?:出发)?(?:时段|时间)一致|(?:满足|符合|达成)(?:了)?(?:你的)?少换乘策略"
        r"|换乘(?:次)?数(?:已|也|均|都)?(?:符合|满足|达标|减少|更少|降低|压缩|最少|最小)|(?:符合|满足|达到)(?:了|你|您|的|本次){0,4}(?:换乘次数|时间短策略|最少换乘|少步行策略)",
        t,
    ):
        return _reject("RouteStrategy")
    if re.search(
        r"(?:很|确实|真的|非常|比较|也|会|就)?(?:难找|很难租到|选择有限|选择不多|房源很少|市场紧张|市场非常紧张|房源紧俏|行情|远低于市价|起价较高|普遍较贵|普遍更贵|普遍起价|普遍租金|普遍偏高)|(?:我|已经|帮你)(?:已|已经|会|帮你|马上|再|都){0,4}(?:备注了|联系房东|通知你|发给房东|让房东|反馈给房东)",
        t,
    ):
        return _reject("Unsupported")
    # This capability cannot schedule follow-up work. Discussing a
    # question with the tenant is distinct from promising a future check.
    if (not homes or task.get("待澄清")) and re.search(
        r"(?:我|我们|系统)(?:这边)?(?:接下来|马上|这就|现在|稍后|会)(?:再|去|帮你|为你|替你|直接|自动){0,3}"
        r"(?:核实|核对|查一下|查询|确认|跟进)(?!一下你|一下您|一下,|下你|下您)",
        t,
    ):
        return _reject("Action")
    if not homes and re.search(
        r"我(?:接下来|马上|这就|再|现在|来|会|就|直接|帮你|为你|重点|按.{1,6}|重新){1,5}(?:筛|搜|找一批|查路线|查地图|换一批)",
        t,
    ):
        return _reject("Action")
    if re.search(
        r"(?:其他|其余)(?:硬指标|条件|方面)?(?:全|均|都)(?:相同|一样|更好|落后)"
        r"|(?:格局|结构|隐私性?|使用自由度|私密性|舒适度|隔音效果|实际布局)(?:也|保持|全|均|都|并无|没有|完全){0,3}(?:一致|相同|一样|差异|区别)"
        r"|(?:整租|单间)(?:能|更|也|能更)?(?:保障|确保|保证)(?:私密性|隐私|隔音)",
        t,
    ):
        return _reject("Extrapolation")
    if re.search(
        r"(?:我|系统|平台)(?:这边|现在|就|已|已经|再|可以|马上|能|会|直接|来|帮|帮你|为你|替你){1,6}(?:提(?:交|申请|[，。,.！!])|发起|代办|申请|约(?:好|上|房|看房)|通知房东|联系房东|转达|支付|付款|取消|退钱|办好|下单|安排看房)",
        t,
    ):
        return _reject("Transaction")
    if not homes and re.search(
        r"(?:那|之前|刚才|刚看的|这)(?:几|两|三|一)?套(?:房子|房源)?(?:都)?(?:没提|没写|没标|提了|标了|写了|都是|均为|带|离|靠)",
        t,
    ):
        return _reject("NoCard")
    if not info.get("筛选现值", {}).get("quietRequired") and re.search(
        r"安静(?:对你来说)?(?:是|属于)(?:刚需|硬需求|硬条件|硬性要求)", t
    ):
        return _reject("Priority")
    if homes and (
        claim := re.search(
            r"(?:你|您)(?:已经|之前|曾|刚才|明确|也|原来|说|讲|提到|提过|表示|了|自己|的|更){1,6}(预算紧|预算很紧|预算有限|手头紧|资金紧张|在乎省钱|在意省钱)",
            t,
        )
    ):
        # Sorting, a price cap and a previous assistant's conjecture never
        # establish a personal financial circumstance.
        if not any(claim[1] in span for span in tenant_sources(info)):
            return _reject("Attribution")
    if re.search(
        r"(?:更适合|适合|方便)(?:放|摆|容纳|设置|布置)(?:一张|大|下|进|入|办公|书){0,4}(?:桌|柜|床)"
        r"|(?:格局|位置|面积|空间)(?:更|能|适合|方便|足以|可以){1,3}(?:放|摆|隔开|摆放|安排|容纳)(?:下|进|好)?(?:家具|办公桌|书桌|桌子)",
        t,
    ):
        return _reject("UnmeasuredLayout")
    if re.search(
        r"(?:(?:可能|也许|大概)(?:是|因为|因)?|因为)(?:新房|房源|库存|数据|当前库存|筛选条件|条件)(?:暂时|还|尚未|没|过|较|比较|太){0,4}(?:空缺|不足|同步|录入|更新|严格|严|苛刻)",
        t,
    ):
        return _reject("Unsupported")
    if re.search(
        r"(?:楼层(?:很|偏|比较)?[低高]|户型(?:方正|通透)|离(?:地铁|公司|单位)(?:很|比较|偏)?[远近]|"
        r"(?:有|带|配备)(?:落地窗|中央空调|独立书房)|小区(?:环境好|安全|很安静)|通风(?:好|佳|不错))",
        t,
    ):
        return _reject("Feature")
    # The platform never provides a path or a named origin to the public text channel.
    if re.search(
        r"从[^，。,.]{1,15}(?:站|地铁|公司|单位|机场|中心|广场|大厦|园区)(?:出发|坐|搭|走|到)|"
        r"(?:地铁|公交|线路|换乘|乘坐|步行|直达).{0,8}\d+号线|(?:在|到|从|去往|走到)[一-龥]{2,14}站(?:下车|换|乘|上车|出发)|"
        r"(?:走|坐|乘|换)\d+路(?:公交|车)|(?:换乘|倒车|转车)(?:仅|只需|需要|共)?[零〇一二两三四五六七八九十\d]+次",
        t,
    ):
        return _reject("Route")
    if route and re.search(
        r"[\d零一二两三四五六七八九十百]+(?:小时|公里|米到|次换乘)|[一-龥]{2,8}(?:东站|南站|西站|北站|火车站|地铁站)",
        t,
    ):
        return _reject("Route")
    if route and re.search(
        r"(?:不必|不用|无须)担心超时|一定能到|保证不超|按时到达|肯定能到|保证到达", t
    ):
        return _reject("Route")
    if not route and re.search(
        r"(?:通勤|耗时|用时|路程)(?:比第[一二三]套)?(?:更短|更快|最短|省了|只要|仅需|约\d)", t
    ):
        return _reject("Route")
    if not homes and re.search(
        r"(?:一套|另一套|两套|这套|那套)(?:都)?(?:离|靠|配|更|有|没有|面积|户型|租金|朝向|朝南|楼层|带|安静)",
        t,
    ):
        return _reject("NoCard")
    if "内院" in t and not any("内院" in row.get("公开资料提及", []) for row in homes.values()):
        if re.search("内院那|靠内院|朝内院|内院的|临内院|是内院|有内院", t):
            return _reject("Feature")
    for field, name, unit in (
        ("月租差元", "月租元", "元|块"),
        ("面积差㎡", "面积㎡", "平米|平方米|平|m2"),
    ):
        # A typed absolute value needs its own subject even when the other
        # card has the exact same number in another column. Exclude deltas.
        binding = (
            r"(?:的)?(?:月租金?|房租|租金|每个?月|建筑面积|面积)?"
            r"(?:要价|要|需|支付|付|交|为|是|有|约|只要|仅|:){0,3}"
            r"(\d+(?:\.\d+)?)(?:" + unit + r")"
        )
        for m in re.finditer(r"(?:两套|这两套|三套)(?:每个?月)?(?:都|各|均)" + binding, t):
            if len(homes) < 2 or any(
                name not in row or Decimal(row[name]) != Decimal(m[1]) for row in homes.values()
            ):
                return _reject("Binding")
        for m in re.finditer(
            r"(?:差(?:了|价|距)?|相差|便宜|贵|(?:月租|房租|租金)(?:更)?[高低]|多|省|少|大|小)(?:出|付|花|省|交|收|了|约|近|整整|的){0,3}(\d+(?:\.\d+)?)(?:"
            + unit
            + r")",
            t,
        ):
            if field not in diff or Decimal(diff[field]) != Decimal(m[1]):
                return _reject("Difference")
        for label, row in homes.items():
            for m in re.finditer(label + r"(?:一个月)?" + binding, t):
                if name not in row or Decimal(row[name]) != Decimal(m[1]):
                    return _reject("Binding")
    for key, prop in (
        ("电梯", "电梯"),
        ("书桌", "书桌"),
        ("阳台", "阳台"),
        ("采光好", "采光"),
        ("安静", "安静"),
        ("独卫", "独卫"),
        ("客厅", "客厅"),
    ):
        supports = {
            k
            for k, row in homes.items()
            if any(
                prop in item or (prop == "采光" and item in {"明亮", "日照充足", "阳光充足"})
                for item in row.get("公开资料提及", [])
            )
        }
        if homes:
            # The absence of a field in the writer's narrow view does not
            # prove a missing field in the source listing.
            missing = {k for k, row in homes.items() if prop in row.get("资料未注明", ())}
            if not missing and re.search(
                r"(?:"
                + prop
                + r")(?:[、和及与或](?:电梯|书桌|独卫|阳台|采光|安静|隔音|客厅)){0,7}(?:等|,|两套|三套|信息|情况|资料|均|都|也|还|没有|在|所有房源|中|里|介绍|本批|的){0,10}(?:没提|没写|未注明|未标注|未说明|未提及|没有记录)"
                r"|(?:未注明|未标注|没写|没提到|没提|未提及)(?:有无|是否有|有没有|相关|“|「){0,3}"
                + prop,
                t,
            ):
                return _reject("Feature")
            for match in re.finditer(
                rf"({OTHER_PAIR.pattern}|第[一二三]套|两套|三套|所有房源)(?:的|介绍|资料|里|中|都|均){{0,6}}(?:未|没|没有)(?:明确)?(?:注明|标注|提到|写明|写)(?:是否有|有|过|了|“|「){{0,3}}"
                + prop
                + rf"|({OTHER_PAIR.pattern}|第[一二三]套|两套|三套|所有房源)(?:的)?(?:没有|缺少|无)"
                + prop
                + "信息",
                t,
            ):
                target = match[1] or match[2]
                referenced = {target} if target in POSITIONS else set(homes)
                if OTHER_PAIR.fullmatch(target):
                    end = match.end(1 if match[1] else 2)
                    referenced = other_pair_scope(t[:end], homes, task)
                if not referenced or not referenced <= missing:
                    return _reject("Feature")
        # A citation needs a source even if the subject is a pronoun in a
        # later sentence. A bare possessive ("第一套的电梯信息") on its own
        # makes no positive claim. The verifier separately resolves ellipsis.
        asserted = (
            r"(?<!没)(?<!没有)(?<!未)(?<!无)(?<!不)(?<!没明确)(?<!没有明确)(?<!未明确)(?:明确|已经|有)?"
            r"(?:标注|写着|写明|记载|提到|提及|注明|显示|标有|标明|写有)"
            r"(?:了|为|有|是|的|:|“|「){0,5}" + key
        )
        if not supports and re.search(asserted, listing):
            return _reject("Feature")
        for group in re.finditer(
            rf"({OTHER_PAIR.pattern}|前两套|后两套|两套|三套|每套|这几套|所有房源)(?:房源)?(?:全|均|都)(?:明确|有|带|配|标注|标|写着|写明|写|提到|了|为|“|「){{1,6}}"
            + key,
            t,
        ):
            # Grouped claims are distinct from claims about the whole page.
            # "前两套" is bound to display ordinals, not the pair's input order.
            size = info.get("任务结果", {}).get("本批展示", len(homes))
            labels = {
                "前两套": set(POSITIONS[:2]),
                "后两套": set(POSITIONS[max(0, size - 2) : size]),
                "三套": set(POSITIONS),
            }.get(group[1], set(homes))
            if OTHER_PAIR.fullmatch(group[1]):
                labels = other_pair_scope(t[: group.end(1)], homes, task)
            if (
                not labels
                or not labels <= supports
                or (group[1] in {"前两套", "后两套", "两套"} and len(labels) < 2)
            ):
                return _reject("AllFeatures")
        for label in homes:
            if (
                re.search(
                    label
                    + r"(?:的|在|介绍|公开|资料|发布|中|里|明确|房源){0,8}"
                    + "(?:"
                    + asserted
                    + r"|(?:有|配有|带|写着|写|标|配)(?:有|着|了|为|“|「){0,4}"
                    + key
                    + ")",
                    t,
                )
                and label not in supports
            ):
                return _reject("Feature")
    win = info.get("申请核验", {})
    booking_claim = t
    if win.get("回执类型") in {"DRAFT_EXPIRED", "UNCONFIRMED"}:
        # Do not misread an explicit warning as permission to use the card.
        guidance = re.sub(
            r"(?:不可以?|不能|无法|没法|不要|不得|请勿)(?:直接|再|继续|再次|重新|按原号){0,2}"
            r"(?:确认|提交|重试)",
            "",
            t,
        )
        if re.search(
            r"(?:未|没|没有|尚未|还没)(?:过期|失效)|(?:仍|依然|还|继续|仍然)(?:是|在)?有效"
            r"|待确认(?:的)?草稿|等待(?:你|本人)?确认"
            r"|(?:可|可以|能|请|继续|直接)(?:直接|再次|继续|重新)?(?:确认|提交|重试)"
            r"|(?:点|点击|按下)「?确认申请|(?:原号|原编号|原请求号|原申请编号)(?:再次)?重试",
            guidance,
        ):
            return _reject("Booking")
    if win.get("回执类型") == "DRAFT_EXPIRED":
        # Expiry belongs to the unsubmitted confirmation card only. It does
        # not establish that an order existed, or permit a retry of that card.
        booking_claim = re.sub(
            r"(?:草稿|确认卡|预览卡|申请预览|原卡)(?:已|已经|现已)?(?:过期|失效)", "原卡", t
        )
        if re.search(
            r"待房东|等待房东|(?:订单|申请|预约)(?:已|已经|现已)?(?:过期|失效)"
            r"|(?:已|已经)(?:收件|提交|确认|取消)",
            booking_claim,
        ):
            return _reject("Booking")
    if win.get("回执类型") in {
        "REJECTED",
        "DISMISSED",
        "DRAFT",
        "DRAFT_EXPIRED",
        "NO_RECORD",
        "UNCONFIRMED",
        "VERIFYING",
    } and re.search(
        r"房东(?:已经|已|明确|刚刚|刚)?(?:拒绝|驳回|同意|接受|通过)|已取消预约|正在等房东|已(?:经)?提交成功|已受理|提交完成|已过期|已退款",
        booking_claim,
    ):
        return _reject("Booking")
    # Lack of schedule information does not assert a vacancy. Mask only
    # explicit absence of data and verify the full statement separately.
    schedule = re.sub(
        r"(?:无|没有|缺少|不掌握|查不到|无法查询)(?:具体|房东的|房东|实际){0,3}排期(?:信息|数据|记录)"
        r"|(?:不等于|不表示|不代表|不意味着)已排期"
        r"|(?:不掌握|未掌握|不知道|无法核实|无法确定|无法确认|查不到)(?:排期或|具体|房东的|房东|实际|是否){0,4}空闲(?:情况|时间)?",
        "未知",
        t,
    )
    if win.get("仅读取可申请窗口") and re.search(
        r"(?:没有人|没人|无人|已有其他人|还没有人|已有人)(?:预约|约|申请)|(?:没|无|已)(?:有|确定|确认|任何|其他)?排期|(?:已满|空余|占用|空闲)|房东(?:还)?没(?:有)?(?:确认|同意|接受)"
        r"|(?:确认|通过|成功|答应|接受|获批|同意)(?:的|申请的|预约的)?(?:概率|可能性|几率|机会|率)(?:会|也|相对|可能|往往|通常){0,4}(?:更|较|很|高|低|大|小|多|少)"
        r"|(?:房东|时段|时间)(?:通常|可能|一般|会|也|往往|相对|比较|更){1,4}(?:方便|有时间|有空|容易|愿意|倾向|好约)"
        r"|(?:可选|可约|剩余)(?:的)?(?:时段|时间|名额)(?:将|会|很快|可能|越来越|变|更|较|很|都|不){0,4}(?:少|多|紧张|满|有限|抢手)",
        schedule,
    ):
        return _reject("Availability")
    if win.get("回执类型") in {"NO_RECORD", "UNCONFIRMED"} and re.search(
        r"还没收到|暂无回复|还在等|还在处理|没更新|房东还|房东未|尚未提交|你没有申请|没有提交过|已经提交|已经受理|还没结果|等待房东|待房东确认|可能(?:是|还|并|已经|暂时){0,3}(?:没|未|已)?提交|提交失败",
        t,
    ):
        return _reject("NoReceipt")
    if win.get("仅读取可申请窗口") and re.search(
        r"(?:能|可|可以|最早|最晚|开始|截止|允许|期间|之间)(?:以|发起|正式|开始){0,3}提交(?:看房|参观|预约|租房|的){0,3}(?:申请|预约|时间|时段)"
        r"|(?:窗口|区间|范围)(?:只|仅|就是|指|表示|是|代表|允许|你|可|能|以|的){1,8}提交"
        r"|提交(?:预约|看房|的|申请){0,4}(?:时间范围|时段范围|起止时间|截止时间|时间窗口)",
        t,
    ):
        return _reject("ApplicationTime")
    stamps = [win[k] for k in ("可选看房开始时间下界", "可选看房开始时间上界") if k in win]
    if stamps:
        allowed = {s[-5:] for s in stamps}
        # A day and a time can each be valid yet belong to opposite endpoints.
        # Check the combined timestamp as one fact, including year rollover.
        for m in re.finditer(
            r"(?<!\d)(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})(?:日|号)?(?:T|北京时间)?(\d{1,2})[:时点](\d{1,2})",
            t,
        ):
            y, month, day, h, minute = map(int, m.groups())
            if f"{y:04d}-{month:02d}-{day:02d} {h:02d}:{minute:02d}" not in stamps:
                return _reject("Time")
        for m in re.finditer(r"(\d{1,2})[:点时](\d{1,2})", t):
            if f"{int(m[1]):02d}:{int(m[2]):02d}" not in allowed:
                return _reject("Time")
        for label, stamp in (("最早", stamps[0]), ("最晚", stamps[-1])):
            m = re.search(label + r"[^,。]{0,38}?(\d{1,2}:\d{2})", t)
            if m and m[1].zfill(5) != stamp[-5:]:
                return _reject("Time")
    return True


def admissible(ledger, part):
    """Deterministic bounds for IDs, values, units, explicit direction and protected side effects."""
    if not part.strip() or len(part) > 1100 or BANNED.search(part) or FORBIDDEN.search(part):
        return _reject("Unsafe")
    info = ledger.content
    if not check_navigation(info, part):
        return _reject("Navigation")
    homes = info.get("可租房源核验", {})
    diff = info.get("差值", {})
    visit = info.get("申请核验", {})
    t = unicodedata.normalize("NFKC", part)
    t = re.sub(r"(?<=\d)\s+(?=\d{1,2}:)", "T", t).replace(" ", "")
    if re.search(r"\d(?:万|千|百)(?:元|块|平|m2)", t):
        return _reject("Unit")
    t = HAN_AMOUNT.sub(_han_value, t)
    if visit.get("申请时间规则"):
        t = HAN_DURATION.sub(_han_value, t)
    t = re.sub(r"第([123])(?=套)", lambda m: "第" + UNIT_DIGITS[int(m[1])], t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", t)
    measured = t
    if re.search(r"\d(?:元|块|m2|平方米|平米)\s*(?:元|块|m2|平方米|平米)", t, re.I):
        return _reject("Unit")
    if not homes and info.get("任务结果", {}).get("必要性未确认"):
        # Quoting an exact constraint when clarifying its scope is distinct
        # from reporting a measurement. Only remove the verified quoted span
        # in this one check. Every other predicate is still checked in full.
        def quoted_requirement(match):
            span = match[1]
            return "原话" if any(span in s for s in tenant_sources(info)) else match[0]

        measured = re.sub(r"(?:你|您)提到“([^”“\n]{1,100})”", quoted_requirement, t)
    if any("采光较好" in row.get("公开资料提及", ()) for row in homes.values()):
        # An exact attributed source quote can be checked independently.
        measured = re.sub(
            r"(?:标(?:注|有|为)?|提(?:及|到)|写(?:有|了|明)|介绍)(?:有|了|中|为|的是|[：:]){0,3}[“「]?采光较好[」”]?",
            "资料引文",
            t,
        )
    measured = re.sub(
        r"(?:(?:不能|无法|没法|不足以|不能据此|没证据|没有证据)(?:直接|据此|仅凭这些|凭资料|根据资料|从资料中|仅凭现有资料){0,2}(?:确定|确认|证明|判断|比较(?=哪)|说|推断|说明|表明|假设)|看不出)(?:就|哪一?套|哪一?间|谁|它|会|一定|是否|任何一套|第[一二三]套){0,3}(?:办公更舒适、)?(?:更安静|更静|采光更好|采光更优|更明亮|隔音更好)",
        "未知",
        measured,
    )
    # An explicitly unresolved comparison with an on-site check is not a
    # measurement. Keep the independent full-text review, including negation.
    measured = re.sub(
        r"(?:是否|哪套)(?:更舒服[、或]|安静或|更安静[、或]){0,3}(?:更安静|更明亮|采光更好|采光更优|隔音更好)"
        r"(?=[,，]?(?:得|需要|还得|要|建议|无法|不能|尚不|未能)(?:你|再|到|去|实地|现场|看房|亲自|判断|确认|核实))",
        "未知",
        measured,
    )
    if BANNED.search(t) or FORBIDDEN.search(t) or NO_MEASUREMENT.search(measured):
        return _reject("Unmeasured")
    if re.search(
        r"(?:已经|实际|能|确实|会|比.{1,6})(?:少换乘|少换车|少转车)|(?:满足|达到)少换乘要求|地铁直达|无需换乘|不用换乘|不必换乘|(?:最优解|已经最少|换乘最少|最快路线|路上最省时|保证准时)",
        t,
    ):
        return _reject("Route")
    if not checked_statements(info, t):
        return False
    if not extreme_values(homes, t):
        return _reject("Extreme")
    for m in POSITION.finditer(t):
        if _ref(m) not in homes:
            return _reject("Position")
    if not _consistent_differences(info, t):
        return _reject("DiffCount")
    if not _direction(t, diff) or not supports_comparison_attribution(info, t):
        return _reject("Direction")
    amounts = {Decimal(h["月租元"]) for h in homes.values() if "月租元" in h}
    areas = {Decimal(h["面积㎡"]) for h in homes.values() if "面积㎡" in h}
    if "月租差元" in diff:
        amounts.add(Decimal(diff["月租差元"]))
    if "面积差㎡" in diff:
        areas.add(Decimal(diff["面积差㎡"]))
    if "预约款元" in visit:
        amounts.add(Decimal(visit["预约款元"]))
    filters = info.get("筛选现值", {})
    for key in ("budget", "minimum"):
        if key in filters:
            amounts.add(Decimal(filters[key]))
    for key in ("minArea", "maxArea"):
        if key in filters:
            areas.add(Decimal(filters[key]))
    numbers = _numbers(
        {
            k: v
            for k, v in info.items()
            if k not in ("对话仅作语境", "租客本轮", "确认偏好", "前次租客原话", "本次租客原话")
        }
    )
    numbers.update({Decimal(i) for i in range(1, len(homes) + 1)})
    if any(
        Decimal(n) not in numbers for n in NUMBER.findall(POSITION.sub("", t.replace("m2", "平")))
    ):
        return _reject("Number")
    for m in QUANTITY.finditer(t):
        val, unit = Decimal(m[1]), m[2]
        if unit in ("元", "块"):
            change = _budget_change(m, t, info.get("任务结果", {}))
            if change is False or (change is None and val not in amounts):
                return _reject("Amount")
        elif unit in ("平", "平方米", "平米", "m2", "m²"):
            if val not in areas:
                return _reject("Area")
        elif unit == "分钟" and val == info.get("通勤核验", {}).get("租客要求的分钟上限"):
            states = info["通勤核验"].get("状态", {})
            if (
                states
                and homes
                and homes.keys() <= states.keys()
                and all(s == "本次估算在通勤时长上限内" for s in states.values())
                and re.match(
                    r"(?:以?内)(?:[，。,.；;”」]|$|可达|到|就能到|能到|的通勤)", t[m.end() :]
                )
                and not re.search(r"保证|肯定|一定|全程耗时|实测|最多只要", t)
                and not re.search(r"实际[^，。,.；;]{0,12}$", t[: m.start()])
                and not re.search(r"(?:实际|实测).{0,8}(?:达标|符合|满足|可达|到达|没问题|也在)", t)
            ):
                continue
            if not re.match(
                r"(?:以内|内)?(?:的)?(?:通勤|公共交通)?(?:时长)?(?:上限|时限|限制|范围|要求|条件|标准|目标|预算)",
                t[m.end() :],
            ) and not re.search(
                r"(?:上限|限制|目标|要求|控制在|限定的|指定的|要求的|设定的)(?:为|在|是)?$",
                t[: m.start()],
            ):
                return _reject("Limit")
        elif rule := visit.get("申请时间规则"):
            if not _rule_duration(rule, m, t):
                return _reject("ApplicationTime")
        elif unit != "天":
            return _reject("Unit")
    # Reject copied amounts bound to the wrong card, including when both values exist.
    for label, row in homes.items():
        for k, pat in (
            ("月租元", r"(?:月租|租金|房租|每月|月租金)"),
            ("面积㎡", r"(?:建筑面积|面积)"),
        ):
            for claim in re.finditer(
                label + r"(?:的)?" + pat + r"(?:是|为|约为|约|:)?(\d+(?:\.\d+)?)", t
            ):
                if k not in row or Decimal(claim[1]) != Decimal(row[k]):
                    return _reject("Binding")
        listed = row.get("公开资料提及", [])
        denied = row.get("明确不具备", [])
        for key in ("电梯", "书桌", "阳台", "独卫", "客厅"):
            if (
                re.search(label + "(?:的)?(?:有|配有|带有|配备|自带)" + key, t)
                and key not in listed
            ):
                return _reject("Feature")
            if (
                re.search(label + "(?:没有|无|不带)" + key + "(?!信息|记录|标注|说明|相关|资料)", t)
                and key not in denied
            ):
                return _reject("Feature")
    route = info.get("通勤核验", {})
    faster = route.get("比较中估时较短")
    ranked = route.get("本批最短估时", [])
    for label in POSITIONS:
        if (
            re.search(
                r"(?<!比)"
                + label
                + r"(?:的|本次|公共交通|公交|通勤|路上|行程|估算|预估|预计|估时|出行){0,5}(?:用时|耗时|时长|通勤时间|通勤|行程|估时|路上)(?:比第[一二三]套)?(?:更快|更短|更省时|最短|较短|最少)",
                t,
            )
            and faster != label
            and ranked != [label]
        ):
            return _reject("RouteOrder")
    status = visit.get("本会话本人回执", "")
    if visit.get("仅读取可申请窗口") and (
        re.search(
            r"(?<!哪天)(?<!何时)(?<!什么时候)(?:可以|能|能够|方便|可)(?:直接|去|过去|到场)?看(?:房|[，。,.！!]|$)|房东(?:有空|方便|会到)|有空档|随时看|都能约|可直接约|已经约好",
            t,
        )
        or (re.search(r"\d{1,2}[:点时]", t) and "申请" not in t)
    ):
        return _reject("Window")
    receipt_claims = t
    receipt_claims = re.sub(
        r"(?:不等于|不表示|不代表|并非|不意味着)(?:房东已(?:经)?接受|预约成功|约好了)",
        "",
        receipt_claims,
    )
    if visit.get("申请时间规则"):
        receipt_claims = re.sub(
            r"房东(?:同意|确认|接受){1,2}后才(?:算)?预约成功", "", receipt_claims
        )
    if (
        re.search("房东(?:已经|已)(?:接受|同意|确认)|已获房东确认|预约成功|约好了", receipt_claims)
        and "房东已接受" not in status
    ):
        return _reject("Booking")
    # Refusing to issue a document is not an assertion that a payment
    # succeeded. Match only a complete refusal clause, never its neighbours.
    payment_claims = re.sub(
        r"(?:^|(?<=[。!?,;\n]))(?:我|聊天|助手)?(?:也)?(?:无法|不能|无权|没法)"
        r"(?:生成|出具|开具|提供)(?:支付|付款)成功的?(?:证明|凭据|凭证)(?=$|[。!?,;\n])",
        "",
        t,
    )
    if re.search("已支付|付款成功|支付成功", payment_claims) and "已支付" not in status:
        return _reject("Payment")
    return True
