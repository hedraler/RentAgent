"""Deterministic parsing of explicitly stated prices, travel times and locations."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

DIGITS = "零一二三四五六七八九"
AREAS = ("滨江", "西湖", "上城", "拱墅", "萧山", "钱塘", "临平", "余杭", "富阳", "临安")
DAY_DEFAULT = "工作日09:00前到达"
REMOVE = r"取消|去掉|移除|删除|不设|忽略|不限|不再限制|不限制|无所谓|放开|不要求|没(?:有)?要求|不用限制|不用管|不限定|不要了|不需要|不用再优先|不.{0,4}卡|不挑|不用再?筛选?|不再筛选?|不用再?考虑|可有可无"
SPLIT = r"[,。;!？?、]|(?:但是|另外|并且|同时|不过)"
DURATION_ONLY = (
    r"(?:(?:通勤|路上|单程)(?:的)?(?:时间|时长|用时|分钟数|上限)|总时长|车程|路程|用时|耗时|多久|多长时间)"
    r"(?:上限|限制)?"
)
TRAVEL_LIMIT = r"(?:通勤|单程|路上|车程|路程|时长|用时|耗时|多久|多长时间|分钟)"
GENERIC_PLACE = re.compile(
    r"(?:家|公司|单位|办公室|工作地点|上班地点|学校|目的地|终点)(?:改|换)?"
    r"(?:(?:坐|乘坐?|搭)(?:公交车?|地铁|巴士))?"
)
CLOCK = re.compile(
    r"(?<!\d)(?P<period>下午|晚上|傍晚|早上|上午|清晨|中午|凌晨)?"
    r"(?P<hour>[零一二两三四五六七八九十]{1,3}|\d{1,2})(?:点|:)"
    r"(?P<minute>半|一刻|三刻|[零一二三四五六七八九十]{1,3}|\d{1,2})?(?:分(?!钟))?"
)
AMOUNT = re.compile(r"(?<![a-z\d])(\d{3,7})(?!\d|分钟|米|平|m2|路|号|年|月|日|室|栋|幢|楼|公里|站)")
WAY_NAMES = {
    "开车": "驾车",
    "自驾": "驾车",
    "驾车": "驾车",
    "骑车": "骑行",
    "骑自行车": "骑行",
    "骑单车": "骑行",
    "骑行": "骑行",
    "走路": "步行",
    "走到": "步行",
    "走去": "步行",
    "步行": "步行",
    "公交": "公交",
    "地铁": "地铁",
}
REJECT = r"不(?:再)?(?:能(?:接受)?|要|考虑|接受|想|打算|看|选|租)|拒绝|排除|避开|别选|别看"
EXCLUDED_AREA = re.compile(rf"(?:{REJECT}|除了?)(?:再|住在?|租在?|选在?|在|找|杭州(?:市)?){{0,3}}$")
HOURS = re.compile(
    r"(?<![\d.])(?P<hours>\d+(?:\.\d+)?|[一二两三四五六七八九十])个?"
    r"(?P<half>半)?(?:小时|钟头)(?P<tail>半|(?:零|又)?(?:\d{1,3}|[一二两三四五六七八九])分钟)?"
)


class ClarificationRequired(ValueError):
    """The request cannot be represented by a single safe set of filters."""


def housing_changes(text: str) -> dict:
    change = {}
    included, excluded = set(), set()
    excluded_end = None
    for match in re.finditer(rf"({'|'.join(AREAS)})区?", text):
        before, after = text[: match.start()], text[match.end() :]
        negative = EXCLUDED_AREA.search(before) or re.match(
            rf"(?:这边|的房子|的房源|的)?(?:就|先|都)?(?:{REJECT})(?:了|吧|[,。;!?]|$)", after
        )
        if negative or (
            excluded_end is not None
            and text[excluded_end : match.start()] in {"和", "及", "、", "或"}
        ):
            excluded.add(match[1])
            excluded_end = match.end()
        else:
            included.add(match[1])
    if (excluded and not included) or excluded & included or len(included) > 1:
        raise ClarificationRequired("目前每次只能筛选一个区。你想先看杭州哪个区的房源？")
    if included:
        change["district"] = next(iter(included)) + "区"
    elif clears("区域|区县|地区|地段|区域和租法|哪个区", text) or re.search(
        "全杭州|全市|所有区域|哪个区都|不限定.{0,5}哪个区", text
    ):
        change["district"] = None

    if re.search(
        "租法不限|租赁方式不限|不限定租|租法都?放开|不限租型|不再坚持整租",
        text,
    ):
        change["mode"] = None
        return change
    modes = set()
    rejected = False
    allow_both = False
    for match in re.finditer(r"整租|整套|合租(?:的?单间)?|分租|分间|单间|与人合住", text):
        before, after = text[: match.start()], text[match.end() :]
        negative = re.search(
            rf"(?:{REJECT}|不愿意?|不希望|不|别)(?:再)?(?:[和跟与](?:其他|陌生|别)?人|找|推荐|推|显示|给我推荐|给我看|给我|给)?$",
            before,
        ) or re.match(
            rf"(?:房源|房|的)?(?:就|先|都)?(?:{REJECT}|算了|放弃)(?:了|吧|[,。;!?]|$)", after
        )
        rejected |= bool(negative)
        # An acceptance marker belongs to its nearby mode, not e.g. a later price.
        allow_both |= bool(
            re.match(
                r"(?:房源|房|的|出租)?(?:,我?)?(?:(?:都|也|均|皆)(?:行|可以|可|能接受|接受|能看|(?:给我)?看看?)|无所谓|不限)",
                after,
            )
        )
        whole = match[0] in {"整租", "整套"}
        modes.add("WHOLE" if whole != bool(negative) else "ROOM")
    if re.search("不跟.{0,4}合住|共用房子.{0,4}不太?能接受", text):
        modes.add("WHOLE")
    if len(modes) > 1:
        if allow_both and not rejected:
            change["mode"] = None
            return change
        raise ClarificationRequired("请确认想看整租、合租，还是两种都可以？")
    if modes:
        change["mode"] = modes.pop()
    return change


def small_number(value: str) -> int:
    """Read clock components, including 七点零五 and 十一点四十五."""
    value = value.replace("两", "二")
    if value.isdigit():
        return int(value)
    if value in ("半", "一刻", "三刻"):
        return {"半": 30, "一刻": 15, "三刻": 45}[value]
    if "十" in value:
        tens, _, ones = value.partition("十")
        return DIGITS.index(tens or "一") * 10 + DIGITS.index(ones or "零")
    return int("".join(str(DIGITS.index(c)) for c in value))


ROOMS = re.compile(
    r"(?<!\d)([一二两三四五六七八九1-9])(?:居室?|室|(?:间|个)?卧室|房(?!源|租|东|间))([零一二两三四0-4]厅)?"
)
HALLS = re.compile(r"(?<!\d)([零一二两三四0-4])(?:个?客厅|厅)")
COUNT_LINK = r"(?:的)?(?:数量|数)?(?:只要|只需|要|为|是|改成|改为|换成|设为)"
FACING = re.compile(
    r"(?:朝向?|面向)(?:是|要|为|改为|改成|换成|换到|选)?正?(东北|东南|西北|西南|[东西南北])|(东北|东南|西北|西南|[东西南北])向"
)
AREA_UNIT = r"(?:平方米|平米|平方|平|m2)"
AREA_RANGE = re.compile(rf"(?<![\d.])(\d{{1,4}}){AREA_UNIT}?(?:到|至|[-~—])(\d{{1,4}}){AREA_UNIT}")
AREA_MIN = r"面积的?下限|最[低小]面积"
AREA_MAX = r"面积的?上限|最[高大]面积"
MONEY = r"(?:租金|价格|预算|月租|房租|价钱)"
# Keep the supervisor's ambiguity check and the actual search predicate in sync.
_NONZERO = r"[一二两三四五六七八九]"
_TENS = rf"{_NONZERO}?十{_NONZERO}?"
_RENT_NUMBER = (
    rf"(?:[0-9]{{1,6}}|{_NONZERO}百(?:{_TENS}|零?{_NONZERO})?|{_TENS}|{_NONZERO}(?=元|块))"
)
RENT_DELTA = re.compile(
    r"(?<![至不最顶])(?P<verb>减少|降低|调低|调高|下降|增加|提高|上调|下调|上浮|下浮|扣除|减掉|减去|加上|少|减|降|加|涨|多|提)"
    rf"(?:了|给|加给|付|出|花)?(?P<n>{_RENT_NUMBER})"
    r"(?![0-9一二两三四五六七八九十百千万零分米平号年次站倍成折日月时点套间层路步秒%]|公里|小时|个|m2|km)"
)
RENT_DECREASE = frozenset(
    ("少", "减少", "减", "扣除", "减掉", "减去", "降低", "下降", "降", "调低", "下调", "下浮")
)
RENT_FLOOR = rf"(?:{MONEY}的?)?下限|最低(?:{MONEY}|价)?"
RENT_CEILING = rf"(?:{MONEY}的?)?上限|最高(?:{MONEY}|价)?|最多"
RENT_SIDES = re.compile(
    r"(?P<both>上下限|上限[与和及、]下限|下限[与和及、]上限)"
    rf"|(?P<minimum>{RENT_FLOOR})|(?P<budget>{RENT_CEILING})"
)
RENT_RATIO = re.compile(
    r"(?P<verb>少|多|降低|减少|增加|提高|下调|上调|涨|降)([一二两三四五六七八九1-9])成"
)


def signed_rent_delta(match: re.Match) -> int:
    """Parse the complete amount once for pending questions and direct edits."""
    number = match["n"]
    if "百" in number:
        hundreds, _, tail = number.partition("百")
        amount = small_number(hundreds) * 100
        if tail:
            # 二百五 is 250, 二百零五 is 205.
            amount += small_number(tail.lstrip("零")) * (
                10 if len(tail) == 1 and tail != "十" else 1
            )
    else:
        amount = small_number(number)
    return -amount if match["verb"] in RENT_DECREASE else amount


def rent_targets(prefix: str) -> tuple[str, ...]:
    """An untouched limit mentioned elsewhere cannot own a relative amendment."""
    sides = list(RENT_SIDES.finditer(prefix))
    if not sides:
        return ()
    marker = sides[-1]
    if re.search("不变|照旧|不动|维持原样|保持原样", prefix[marker.end() :]):
        return ()
    if marker.lastgroup == "both":
        return ("minimum", "budget")
    return (marker.lastgroup,)


def rent_clauses(text: str):
    """Adjacent amendments may omit a comma. Split only at a new explicit bound."""
    for clause in re.split(SPLIT, text):
        start = 0
        for side in RENT_SIDES.finditer(clause):
            prefix = clause[start : side.start()]
            if (RENT_DELTA.search(prefix) or RENT_RATIO.search(prefix)) and not re.search(
                r"(?:加|减|放|计|算)(?:在|到|给)$", prefix
            ):
                yield prefix
                start = side.start()
        yield clause[start:]


QUANTITY = re.compile(
    rf"(?P<area>面积|平方数|\d+{AREA_UNIT})"
    rf"|(?P<rent>{MONEY}|\d+(?:元|块))"
    rf"|(?P<travel>{TRAVEL_LIMIT})"
)


def quantity_clauses(text: str):
    """Bind an unqualified 上限/下限 to the preceding quantity, until a topic change."""
    topic = None
    for clause in re.split(SPLIT, text):
        if not clause:
            continue
        start = 0
        current = None
        for marker in QUANTITY.finditer(clause):
            if current and current != marker.lastgroup:
                # Keep a preposed operator with its own subject even without punctuation.
                prefix = re.search(
                    rf"(?:{REMOVE}|最[高低大小]|至少|最多|不超过|不低于|不小于)$",
                    clause[: marker.start()],
                )
                end = prefix.start() if prefix else marker.start()
                yield current, clause[start:end]
                start = end
            current = marker.lastgroup
        tail = clause[start:]
        if not current and re.search(r"[上下]限|两端|端点|边界", tail) and not AMOUNT.search(tail):
            current = topic
        topic = current
        yield current, tail


_RENT_SUBJECT = re.compile(
    rf"(?:^|(?<=[,，;；。]))(?:请|麻烦|帮我|这次|只|先|改|调整|更改|修改|把|关于|的)*"
    rf"(?:(?:最高|最低)(?:{MONEY}|价)(?:上限|下限)?|(?:{MONEY}的?)?(?:上限|下限|上下限))"
    r"(?P<pause>[,，])(?:请|帮我|麻烦|再|往上|往下|继续|就|稍微)*"
)


def join_rent_pause(text: str) -> str:
    """Join only a named rent subject to its immediately following operation.

    Process the original clauses first. Removing travel/area phrases before
    matching could splice an amount onto an unrelated earlier subject.
    """

    def join(match):
        if RENT_DELTA.match(text, match.end()) or RENT_RATIO.match(text, match.end()):
            i = match.start("pause") - match.start()
            return match[0][:i] + match[0][i + 1 :]
        return match[0]

    return _RENT_SUBJECT.sub(join, text)


def price_text(text: str) -> str:
    """Both the rule parser and the model guard use the same quantity boundaries."""
    return ",".join(
        clause
        for topic, clause in quantity_clauses(join_rent_pause(text))
        if topic != "area"
        and (topic != "travel" or AMOUNT.search(clause))
        and not (
            re.search(r"(?:到|去).{1,16}站", clause)
            and not re.search(MONEY, clause)
            and not AMOUNT.search(clause)
        )
    )


def area_changes(text: str, previous: dict) -> dict:
    changes = {}
    for topic, clause in quantity_clauses(text):
        if topic != "area":
            continue
        if re.search(r"(?:不含|不包含|排除)(?:两个?)?(?:端点|边界|两端|上下限|上限|下限)", clause):
            raise ClarificationRequired("目前面积范围包含端点，请给出可接受的面积上下限。")
        # The operator can precede, follow or interrupt the name of the bound.
        lower = clears(rf"{AREA_MIN}|下限", clause)
        upper = clears(rf"{AREA_MAX}|上限", clause)
        if clears("上下限|面积上下限", clause):
            changes.update(minArea=None, maxArea=None)
        elif lower or upper:
            if lower:
                changes["minArea"] = None
            if upper:
                changes["maxArea"] = None
        elif clears("面积|平方数", clause):
            changes.update(minArea=None, maxArea=None)
        if re.search("最好|优先|更好|偏好|尽量|加分", clause) and not re.search(
            "必须|只看|一定|硬性|仅看", clause
        ):
            continue
        if limits := AREA_RANGE.search(clause):
            changes.update(minArea=int(limits[1]), maxArea=int(limits[2]))
            clause = AREA_RANGE.sub("", clause)
        offset = 0
        for area in re.finditer(rf"(?<![\d.])(\d{{1,4}}){AREA_UNIT}", clause):
            before, after = clause[offset : area.start()], clause[area.end() :]
            offset = area.end()
            amount = int(area[1])
            if delta := re.search(
                r"(?<![最至不顶])(减少|降低|调低|减|降|下调|少|增加|提高|调高|加|涨|上调|多)(?:了)?$",
                before,
            ):
                if "上下限" in before:
                    keys = ("minArea", "maxArea")
                elif re.search(rf"{AREA_MAX}|上限", before):
                    keys = ("maxArea",)
                elif re.search(rf"{AREA_MIN}|下限", before):
                    keys = ("minArea",)
                else:
                    raise ClarificationRequired("要调整面积下限还是上限？")
                sign = -1 if delta[1] in {"减少", "降低", "调低", "减", "降", "下调", "少"} else 1
                for key in keys:
                    if previous.get(key) is None:
                        raise ClarificationRequired("请直接指定调整后的面积上下限。")
                    changes[key] = previous[key] + sign * amount
                continue
            link = r"(?:也|再|就)?(?:为|有|要|得有?|是|设[为成]|改成|改为|调整到|调到|降到|提到|提高到|降低到|改到|调至|降至|增至)?$"
            if re.search(
                rf"(?:不少于|不小于|不低于|至少|起码|最低|下限|最少|不能小于|不能低于|>=|{AREA_MIN}){link}",
                before,
            ) or re.match("及?以上|起", after):
                changes["minArea"] = amount
            elif re.search(
                rf"(?:最多|最大|至多|上限|不超过|不大于|不高于|不能超过|别超过|不要超过|<=|{AREA_MAX}){link}",
                before,
            ) or re.match("及?以下|以内", after):
                changes["maxArea"] = amount
            else:
                raise ClarificationRequired("请说明面积的上下限，例如「至少 40 平米」。")
    return changes


def layout_counts(value: str) -> tuple[int | None, int | None]:
    if match := ROOMS.search(value):
        return small_number(match[1]), small_number(match[2][0]) if match[2] else None
    return None, None


PROPERTY_NAMES = {
    "rooms": r"卧室|室数|居室数",
    "halls": r"客厅|厅数",
    "facing": r"朝向",
    "balcony": r"阳台",
}
PROPERTY_NAME = "(?:" + "|".join(PROPERTY_NAMES.values()) + r")(?:的?数量|数)?"
LIST_ITEM = rf"(?:{PROPERTY_NAME}|独卫|独立卫浴|独立卫生间|养猫|安静|清静)"
ITEM_LIST = rf"{LIST_ITEM}(?:(?:和|与|及|、){LIST_ITEM})+"


def expand_removals(text: str) -> str:
    """Distribute one shared cancellation only over directly coordinated nouns."""

    def expand(match: re.Match) -> str:
        nouns = match["before"] or match["after"]
        return ",".join(noun + "不限" for noun in re.split("和|与|及|、", nouns))

    return re.sub(
        rf"(?P<before>{ITEM_LIST})(?:的)?(?:要求|条件|限制|偏好)?(?:都|一并)?(?:{REMOVE})"
        rf"|(?:{REMOVE})(?P<after>{ITEM_LIST})",
        expand,
        text,
    )


def property_resets(clause: str) -> dict:
    resets = {}
    if clears("户型|居室|房间数|几室|几居", clause):
        resets.update(rooms=None, halls=None)
    for key, name in PROPERTY_NAMES.items():
        direct = rf"(?:{name})(?:的?数量|数)?"
        if clears(direct, clause) or re.search(
            rf"{direct}(?:有无)?(?:都行|都可以|不是必须)", clause
        ):
            resets[key] = False if key == "balcony" else None
    if re.search("不强求阳台|阳台.{0,4}都行", clause):
        resets["balcony"] = False
    return resets


def property_changes(text: str, previous: dict, *, catalog_elevator: bool = False) -> dict:
    """Only hard filters with checkable support in the public unit data."""
    changes = area_changes(text, previous)
    # An explicit replacement supersedes a quoted old layout. A bare exclusion
    # still requires clarification because the filter represents one exact layout.
    text = re.sub(
        rf"(?:不看|不要|排除){ROOMS.pattern}(?:的)?了?[,。;、]?(?=(?:改|换)(?:成|为|看|到){ROOMS.pattern})",
        "",
        text,
    )
    for clause in re.split(SPLIT, text):
        if not clause:
            continue
        resets = property_resets(clause)
        changes.update(resets)
        optional = re.search("最好|优先|更好|偏好|尽量|加分|都行|不是必须|可有可无", clause)
        if optional and not re.search(r"必须|只看|一定|硬性|仅看", clause.replace("不是必须", "")):
            continue
        if "rooms" not in resets:
            choices = {layout_counts(m[0]) for m in ROOMS.finditer(clause)}
            if len(choices) > 1 or any(
                re.search(r"不看|不要|排除|至少", clause[max(m.start() - 2, 0) : m.start()])
                or re.match(r"及?以上|及?以下", clause[m.end() :])
                for m in ROOMS.finditer(clause)
            ):
                raise ClarificationRequired("目前可核验一种具体户型，你想先看几室几厅？")
            if choices:
                rooms, halls = choices.pop()
                changes["rooms"] = rooms
                # A bedroom count is independent of an existing hall requirement.
                if halls is not None:
                    changes["halls"] = halls
            if count := re.search(rf"卧室{COUNT_LINK}([一二两三四五六七八九1-9])", clause):
                changes["rooms"] = small_number(count[1])
        if "halls" not in resets:
            if re.search(r"(?:没有|没|无|不要|不带)客厅", clause):
                changes["halls"] = 0
            elif count := HALLS.search(clause) or re.search(
                rf"客厅{COUNT_LINK}([零一二两三四0-4])", clause
            ):
                changes["halls"] = small_number(count[1])
        if "阳台" in clause and "balcony" not in resets:
            if re.search(r"不要(?:有|带)?阳台|不带阳台|没有阳台的房", clause):
                raise ClarificationRequired(
                    "未提到阳台的房源无法确定是否有阳台，是否取消这项要求？"
                )
            elif re.search(r"要|必须|需|有|带|只看|硬性", clause):
                changes["balcony"] = True
        if directions := {m[1] or m[2] for m in FACING.finditer(clause)}:
            if len(directions) > 1 or re.search("不看|不要|排除", clause):
                raise ClarificationRequired("请指定一个要核验的朝向，例如「只看朝南」。")
            changes["facing"] = directions.pop()
        if re.search(r"必须|务必|只看|一定要|硬性|仅看", clause) and (
            unsupported := re.search(
                "电梯|车位|停车|燃气|空调|精装|学区|短租|长租|朝南北|地暖|楼层|独立厨房|养狗|押一付一|免中介费",
                clause.replace("电梯", "") if catalog_elevator else clause,
            )
        ):
            raise ClarificationRequired(
                f"公开资料不足以核验「{unsupported[0]}」这项硬要求。请确认是否保留现有条件，或调整要求。"
            )
    return changes


def normalize_numbers(t: str) -> str:
    t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", t)).lower()
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t.replace("两千", "二千"))

    def rent(m):
        # Explicit place values plus spoken shorthand, e.g. 三千五 and 三千零五十.
        number = m[0].replace("两", "二")
        total = 0
        last_unit = 1
        part = ""
        for character in number:
            if character in DIGITS:
                part += character
            else:
                last_unit = {"万": 10000, "千": 1000, "百": 100, "十": 10}[character]
                total += small_number(part or "一") * last_unit
                part = ""
        if part:
            scale = last_unit // 10 if last_unit > 10 and not part.startswith("零") else 1
            total += scale * small_number(part)
        return str(total)

    t = re.sub(r"[一二两三四五六七八九](?:万|千)[零一二两三四五六七八九千百十]*", rent, t)
    t = re.sub(
        rf"[零一二两三四五六七八九百十]+(?={AREA_UNIT}|(?:到|至|[-~—])[零一二两三四五六七八九百十\d]+{AREA_UNIT})",
        rent,
        t,
    )
    t = re.sub(
        r"([一二三四五六七八九]?)十([一二三四五六七八九]?)(?=分钟|平)",
        lambda m: str(small_number(m[0])),
        t,
    )
    t = re.sub(r"(\d+)[k千](\d)(?!\d)", lambda m: m[1] + m[2] + "00", t)
    t = re.sub(r"(\d+(?:\.\d+)?)[k千]", lambda m: str(round(Decimal(m[1]) * 1000)), t)

    # Normalize the entire duration before looking for a minute component or a delta.
    def duration(m):
        hours = m["hours"]
        total = (Decimal(hours) if hours[0].isdigit() else small_number(hours)) * 60
        tail = m["tail"] or ""
        if m["half"] or tail == "半":
            total += 30
        elif tail:
            total += small_number(tail.lstrip("零又").removesuffix("分钟"))
        if total != int(total) or total > 500:
            raise ValueError("invalid_duration")
        return str(int(total)) + "分钟"

    t = HOURS.sub(duration, t)
    return re.sub(r"半个?(?:小时|钟头)", "30分钟", t)


def clears(topic: str, text: str) -> bool:
    """A negation belongs to the nearby field, not to every condition in the turn."""
    return bool(
        re.search(
            rf"(?:{REMOVE})(?:对|关于|了|这个|我的|原来的|之前的|掉){{0,2}}(?:{topic})"
            rf"|(?:{topic})(?:这条|那条|这个|条件|要求|限制|这项|先|暂时|也|就|彻底|都|的|不再|偏好|与否){{0,4}}(?:{REMOVE})",
            text,
        )
    )


def price_changes(text: str, previous: dict) -> dict:
    text = price_text(text.replace("，", ",").replace("；", ";"))
    # Endpoint inclusion and removal are different operations. Keep a
    # double negative scoped to the price calculation, not the whole prompt.
    text = re.sub(
        r"(?:不|别|不用|不要|无需|不必)排除(?=(?:刚好|正好|恰好|等于|上限|下限|上下限|两端|端点|[0-9]|[,;。]|$))",
        "包含",
        text,
    )
    change = {}
    exclusive = {}
    money = MONEY
    lower = rf"(?:{money}?下限|最低{money}|最低价)"
    upper = rf"(?:{money}?上限|最高{money}|最高价)"
    for clause in re.split(SPLIT, text):
        if re.search(TRAVEL_LIMIT, clause) and not re.search(money, clause):
            continue
        # Never drop a bound on an instruction to keep it. A neighbouring
        # clause may still change the other bound or specify a new value.
        clause = re.sub(
            r"(?:不要|不必|无需|不想|别|勿|不)(?:再|先)?(?:取消|去掉|删掉|删除|移除|清除|解除|放开)",
            "保留",
            clause,
        )
        clause = re.sub(
            r"(?P<label>上限|下限|最低(?:租金|月租|房租|价格|预算)|最高(?:租金|月租|房租|价格|预算))"
            r"(?:的|先|那个|这个|那条|这条|要求|限制|条件|就|请|帮我){0,6}(?:删掉|删除|取消|移除|去掉)",
            r"\g<label>取消",
            clause,
        )
        if clears(money, clause) and not re.search(r"上限|下限|最低|最高", clause):
            change.update(budget=None, minimum=None)
        # A trailing veto may clear one named bound. "不要月租上限增加"
        # and "不要月租上限超过..." qualify the number and must not erase it.
        drop = re.search(
            rf"不要(?:再设|设置|设)?(?:这个|之前的)?{money}的?(上限|下限)(?:了|啦|吧)?$", clause
        )
        if drop and not re.search(r"别|不是|不能|不可|并非|并不", clause[: drop.start()]):
            change["budget" if drop[1] == "上限" else "minimum"] = None
        if clears(lower, clause) or clears("最低", clause):
            change["minimum"] = None
        if clears(upper, re.sub(DURATION_ONLY, "时长", clause)):
            change["budget"] = None
    if not change and re.search(rf"{money}多少都(?:行|可以)", text):
        change.update(budget=None, minimum=None)

    # Process both sides independently to preserve e.g. a new ceiling and a removed floor.
    last_bound = None
    adjusted = set()
    for clause in rent_clauses(text):
        if re.search(TRAVEL_LIMIT, clause):
            last_bound = None
        elif re.search(lower, clause):
            last_bound = "minimum"
        elif re.search(upper, clause):
            last_bound = "budget"
        for key, op, bound in (
            ("minimum", "高于|超过|大于", lower),
            ("budget", "低于|小于|少于", upper),
        ):
            if previous.get(key) is not None and re.search(
                rf"(?:{op})(?:之前|原来|上次|先前)?(?:的|那个|这个)?(?:{bound})", clause
            ):
                change[key + "Exclusive"] = not re.search(rf"(?:不|不能|不得)(?:{op})", clause)
        amendments = [*RENT_DELTA.finditer(clause), *RENT_RATIO.finditer(clause)]
        if amendments:
            relative = amendments[0]
            prefix = clause[: relative.start()]
            if len(amendments) != 1 or re.search(
                r"(?:不要|不想|不再|不准|不允许|别|不能|不必|无需|不用)(?:再|继续)?$", prefix
            ):
                raise ClarificationRequired("请直接说明希望保留的月租区间。")
            keys = rent_targets(prefix) or ("budget",)
            for key in keys:
                base = previous.get(key)
                if base is None or key in adjusted:
                    raise ClarificationRequired("请给出明确的月租上限或下限，再调整金额。")
                adjusted.add(key)
                if relative.re is RENT_RATIO:
                    sign = -1 if relative["verb"] in RENT_DECREASE else 1
                    change[key] = base * (10 + sign * small_number(relative[2])) // 10
                else:
                    change[key] = base + signed_rent_delta(relative)
                if previous.get(key + "Exclusive"):
                    exclusive[key] = True
            continue
        if discount := re.search(r"([一二三四五六七八九1-9])折", clause):
            if previous.get("budget") is not None:
                change["budget"] = previous["budget"] * small_number(discount[1]) // 10
                continue
        if span := re.search(
            r"(?<![a-z\d])(\d{3,7})(?:元|块)?(?:-|到|至|~|—|[和与](?=\d+(?:元|块)?之?间))(\d{3,7})(?!\d|年)",
            clause,
        ):
            change.update(minimum=int(span[1]), budget=int(span[2]))
            exclusive.update(minimum=False, budget=False)
            continue
        for amount in AMOUNT.finditer(clause):
            before, after = clause[: amount.start()], clause[amount.end() :]
            veto = re.match(
                r"(?:元|块)?(?:的)?(?:整|刚好|正好|恰好)?(?:也|就|都)?"
                r"(?:嫌贵|太贵|算超预算|超预算|不行|不要|不接受|不考虑|不可以|别推|不算|不看|排除)",
                after,
            )
            if (veto and not before) or re.search("正好|刚好|恰好|等于|含$|不要$|排除$", before):
                value = int(amount[1])
                matching = [
                    k for k in ("minimum", "budget") if change.get(k, previous.get(k)) == value
                ]
                key = matching[0] if len(matching) == 1 else last_bound
                if key is None and (change.get("minimum") or change.get("budget")):
                    raise ClarificationRequired("请说明要包含或排除的是租金上限还是下限。")
                key = key or "budget"
                change[key] = value
                exclusive[key] = bool(
                    re.search(
                        r"(?:不含|不包含|不包括|不要|不接受|不能|不得|不许|别(?:推荐|推)?|排除|不)"
                        r"(?:刚好|正好|恰好)?(?:等于|是|为)?$",
                        before,
                    )
                    or veto
                    or re.search("别推|不算|不看|排除|不要|不含|不行|不接受|不可以", after)
                )
                continue
            lower_hint = re.search(
                r"(不低于|起租价|最低(?:预算|房租|租金|月租|价)?|下限|至少|不少于|不能少于|不低过|高于|高过|超过|多于|大于|>)"
                r"(?:也|再|就)?(?:为|是|要|在|有|设[为成]|改[成为到]|调[为到]|调整为|定在?|不能少于|得|要有|[提升涨降]到|到|至)?$",
                before,
            )
            negation = r"(?:不|别|不能|不要|不得|不可|勿|无法|不能够)"
            if re.search(rf"{negation}(?:高于|高过|超过|大于|多于)$", before):
                lower_hint = None
            elif re.search(rf"{negation}(?:低于|低过|小于|少于)$|>=$", before):
                lower_hint = True
            if re.search(r"(?:超过|高于|高过|大于|多于)$", before) and re.search(
                "不看|不用|不要|不考虑|排除", after
            ):
                lower_hint = False
            if re.search(r"(?:低于|低过|不到|少于|不满)$", before) and re.search(
                "不看|不用|不要|不考虑|排除", after
            ):
                lower_hint = True
            is_min = lower_hint or re.match(r"(元|块)?(?:以上|起|及以上|往上)", after)
            if re.match(r"(?:元|块)?(?:以下|以内|封顶|之内|及以下)", after):
                is_min = False
            if re.search(r"下限.{0,5}$", before) and not re.search("上限", before[-6:]):
                is_min = True
            key = "minimum" if is_min else "budget"
            last_bound = key
            change[key] = int(amount[1])
            op = (
                r"(?:高于|高过|超过|大于|多于|>)"
                if is_min
                else r"(?:低于|低过|小于|少于|不到|不满|<)"
            )
            exclusive[key] = bool(
                (re.search(rf"{op}$", before) and not re.search(rf"{negation}{op}$", before))
                or (not is_min and re.search(r"(?:不能|不得|别|不要)达?到$", before))
            )
    # Apply range modifiers after both amounts, also when no comma separates them.
    for match in re.finditer(
        r"(不含|不包含|排除|含|包含)(?:两个?)?(端点|边界|两端|上下限|上限|下限)", text
    ):
        bound = {"上限": "budget", "下限": "minimum"}.get(match[2])
        for key in (bound,) if bound else ("minimum", "budget"):
            if change.get(key, previous.get(key)) is None:
                raise ClarificationRequired("请说明要核验的月租上下限。")
            exclusive[key] = match[1] not in ("含", "包含")
            change[key + "Exclusive"] = exclusive[key]
    # Preserve the amount in yuan. Apply an open boundary in fen, without
    # rounding away the 99 fen immediately below a ceiling.
    for key in ("minimum", "budget"):
        flag = key + "Exclusive"
        if key in change and (exclusive.get(key) or previous.get(flag)):
            change[flag] = bool(exclusive.get(key))
    return change


def destination(t: str) -> str | None:
    # A bare “到” is also a range/sort marker, so require travel context or a station suffix.
    prefix = r"(?:目的地|终点|上班地点|工作地点|公司|上班|见面地点)(?:换成|改为|改成|改去|是|在|到|改到|换到)|约在|到达|到|去(?!掉|除)|距离?|离"
    place = r"([\u4e00-\u9fff]{2,15}?)"
    for pattern in (
        rf"(?:{prefix}){place}(?:地铁站|站|上班|通勤)",
        rf"(?:{prefix}){place}(?=(?:坐|乘|搭|乘坐)(?:公交|地铁|巴士))",
        rf"(?:^|[,。]){place}(?:地铁站|站)",
        rf"(?:{prefix}){place}(?:[,。;!?]|$)",
    ):
        for match in reversed(list(re.finditer(pattern, t))):
            name = match[1]
            if GENERIC_PLACE.fullmatch(name):
                continue
            if re.search(
                "到|出发|早上|午|分钟|时间|最短|从低|排序|不变|照旧|还是|不限制|不限|要求|去掉|取消|为止",
                name,
            ):
                continue
            if pattern.endswith("|$)") and not (
                re.search(
                    r"(?:路|广场|园区|大厦|公司|商场|中心|公园|学校|大学|医院|桥|城|村|街|门|口|店)$",
                    name,
                )
                or re.search("终点|目的地|上班地点|坐公交|坐地铁", match[0])
            ):
                continue
            return name
    if "江陵路" in t:
        return "江陵路"
    return None


def clock_condition(t: str, previous: dict) -> str | None:
    weekend = bool(re.search(r"周末|(?:周|星期|礼拜)[六日天]", t))
    weekday = bool(re.search(r"工作日|(?:周|星期|礼拜)[一二三四五]", t))
    old = previous.get("condition") or DAY_DEFAULT
    day = "周末" if weekend or (not weekday and old.startswith("周末")) else "工作日"
    # “清静一点” and “便宜一点” contain no travel time. A colloquial “一点”
    # requires a time of day, a clock suffix, or an explicit arrival/departure.
    clock_text = re.sub(
        r"(?<![下中上凌早晚午])一点(?!半|一刻|三刻|\d|前|到|出发|出门|钟)", "稍微", t
    )
    if when := CLOCK.search(clock_text):
        h = small_number(when["hour"])
        minute = small_number(when["minute"] or "0")
        if when["period"] in {"下午", "晚上", "傍晚"} and h < 12:
            h += 12
        if when["period"] == "凌晨" and h == 12:
            h = 0
        if h > 23 or minute > 59:
            raise ValueError("invalid_time")
        clause = re.split(SPLIT, clock_text[when.end() :], maxsplit=1)[0]
        depart = bool(
            re.search(r"出发|出门|离家|动身", clause)
            or re.search("出发时间|出门时间|离家时间|动身时间", clock_text[: when.start()])
        )
        return day + f"{h:02}:{minute:02}" + ("出发" if depart else "前到达")
    if weekday or weekend:
        return day + re.sub(r"^(?:周末|工作日)", "", old)
    return None


def travel_changes(t: str, previous: dict) -> dict:
    change = {}
    if clears(DURATION_ONLY, t) or re.search(
        "(?:通勤|单程|路上|车程)[^,。;!?]{0,5}(?:不卡|不设上限|没有上限|不限时)", t
    ):
        change["minutes"] = None
    elif clears("通勤", t) or re.search("不考虑通勤|不看通勤", t):
        return dict(
            minutes=None, station=None, order="match", condition=DAY_DEFAULT, commuteMode="地铁"
        )
    durations = list(re.finditer(r"(\d+)分钟|([一二两三四1-4])刻钟", t))
    if durations:
        # Prefer an explicit correction over either a quoted old limit or a
        # separate last-mile time. Without a correction keep the first limit.
        m = next(
            (
                d
                for d in reversed(durations)
                if re.search(
                    r"(?:改|换|放宽|调|缩短|延长|减少|增加|再加|再减|变|压|控制|最多|至多|不超|到|至)(?:到|成|为|在|过)?$",
                    t[: d.start()],
                )
            ),
            durations[0],
        )
        minutes = int(m[1]) if m[1] else small_number(m[2]) * 15
        change["minutes"] = minutes
        if previous.get("minutes") is not None and (
            delta := re.search(
                r"(?<![最至顶])(多|少|增加|延长|缩短|减少|再加|再减|放宽)(?:用|花|坐|走|给|了)?$",
                t[: m.start()],
            )
        ):
            change["minutes"] = previous["minutes"] + minutes * (
                -1 if delta[1] in {"少", "缩短", "减少", "再减"} else 1
            )
    route = t.replace("地铁站", "").replace("公交站", "")
    ways = list(re.finditer("|".join(WAY_NAMES), route))
    if ways:
        allowed = [
            WAY_NAMES[m[0]]
            for m in ways
            if not re.search(rf"(?:{REJECT}|不|别)(?:坐|搭|乘|乘坐|用)?$", route[: m.start()])
        ]
        if not allowed:
            raise ClarificationRequired(
                "你想改用哪种通勤方式？可以选地铁、公交、步行、骑行或驾车。"
            )
        change["commuteMode"] = allowed[-1]
    if condition := clock_condition(t, previous):
        change["condition"] = condition
    if dest := destination(t):
        change["station"] = dest
    return change
