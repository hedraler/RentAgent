"""Enforce inventory scope and the units of the search contract before ranking."""

import re

from .constraints import (
    AMOUNT,
    AREAS,
    FACING,
    HALLS,
    MONEY,
    REJECT,
    ROOMS,
    SPLIT,
    TRAVEL_LIMIT,
    ClarificationRequired,
    normalize_numbers,
    price_text,
    small_number,
)
from .parse import HARD, SOFT, redacted

# The demo only has listings in Hangzhou. Do not interpret unrecognized cities
# as a request for *all* local listings. Preserve common non-city uses of 市.
ELSEWHERE = re.compile(
    r"北京|上海|成都|深圳|广州|南京|苏州|武汉|重庆|宁波|温州|嘉兴|湖州|绍兴|金华|衢州|舟山|台州|丽水"
    r"|[\u4e00-\u9fff]{2}(?<!杭州)(?<![超全城集夜本菜早])市(?!场)"
)


def outside_city(text: str) -> bool:
    return bool(ELSEWHERE.search(text.replace("上海时间", "")))


def tour_with_filters(text: str) -> bool:
    """Dates, times, unit IDs and ordinal references are valid in a slot request."""
    text = re.sub(r"\s+|[uU]\d+|\d{4}(?=[年./-])", "", text)
    return bool(
        re.search(
            rf"{MONEY}|{TRAVEL_LIMIT}|预算|上限|下限|千|元|块|整租|分间|合租|独卫|养猫|宠物|"
            rf"安静|清静|临街|地铁|面积|平米|平方米|[0-9]平|阳台|户型|{'|'.join(AREAS)}",
            text,
        )
        or AMOUNT.search(text)
        or ROOMS.search(text)
        or HALLS.search(text)
        or FACING.search(text)
    )


STREET = r"(?:临街|靠(?:近)?(?:大?马路|主路))"
DURATION = r"(?:\d+分钟|[一二两三四1-4]刻钟)"
STRICT = re.compile(rf"(?:少于|小于|低于|不到|<)({DURATION})")
LOWER_BOUND = re.compile(
    rf"(?:不(?:能|得|可)?(?:少于|低于|小于)|至少|(?<![不能得可别])(?:大于|高于|>=?))({DURATION})"
)
EXACT_RENT = re.compile(
    r"(?:正好|恰好|刚好|只能是|必须等于|固定为)(?:是|为|要)?(\d{3,7})(?:元|块)?"
    r"(?=$|[,。;!?、]|的(?:才|房源|房子|整租)|才(?:行|看|要))"
)


def require_inventory_evidence(text: str) -> None:
    """A quiet courtyard is insufficient evidence that the building is off-street."""
    for clause in re.split(SPLIT, text):
        if not re.search(STREET, clause):
            continue
        if re.search(r"不要求|不强求|取消|去掉|无所谓|不限", clause):
            continue
        if re.search(SOFT, clause) and not re.search(HARD, clause):
            continue
        if re.search(
            rf"(?:{REJECT}|不|别|不能|拒绝|远离)(?:选|租|住|要|是)?{STREET}"
            rf"|{STREET}.{{0,5}}(?:{REJECT}|不行|不可以|不能接受)",
            clause,
        ):
            raise ClarificationRequired(
                "资料无法核实房源是否临街或靠马路，内院朝向也不能证明这一点。"
                "可以改用「安静优先」重新找，或保留原来的条件。"
            )


def inventory_bounds(text: str, changes: dict) -> dict:
    """Map strict commute caps and fixed monthly rent to closed inventory intervals."""
    clean = normalize_numbers(redacted(text))
    result = changes.copy()
    if LOWER_BOUND.search(clean):
        raise ClarificationRequired("目前只能限制通勤时间上限。请说明最多接受多少分钟。")
    if limit := STRICT.search(clean):
        if len(re.findall(DURATION, clean)) != 1:
            raise ClarificationRequired("请给出一个明确的通勤分钟数上限。")
        value = limit[1]
        minutes = int(value[:-2]) if value.endswith("分钟") else small_number(value[0]) * 15
        if minutes <= 1 or changes.get("minutes") != minutes:
            raise ClarificationRequired("路线按整分钟估算，请确认可接受的通勤分钟数上限。")
        result["minutes"] = minutes - 1

    prices = price_text(clean)
    exact = EXACT_RENT.search(prices)
    if (
        exact
        and re.search(r"租金|月租|房租|每月", prices)
        and not re.search(r"上限|下限|不含|不要|排除|也能接受|也可以|也行|不等于", prices)
    ):
        value = int(exact[1])
        if len(AMOUNT.findall(prices)) != 1 or result.get("budget") != value:
            raise ClarificationRequired("请确认要找固定月租，还是给一个可接受的租金范围。")
        result.update(minimum=value, budget=value, budgetExclusive=False, minimumExclusive=False)
    return result
