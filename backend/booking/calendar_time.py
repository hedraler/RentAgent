"""Resolve a calendar lookup in Shanghai time, without rounding to the nearest slot."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..catalog import SHANGHAI
from ..constraints import CLOCK, small_number

DATE = re.compile(r"(?<!\d)(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})(?!\d)")
RELATIVE = re.compile(
    r"前天|昨天|今天|明天|后天|(?:本|这|上|下)?(?:周|星期|礼拜)[一二三四五六日天]"
)
PERIODS = {
    "凌晨": (0, 6),
    "清晨": (4, 9),
    "早上": (5, 12),
    "上午": (0, 12),
    "中午": (11, 14),
    "下午": (12, 18),
    "傍晚": (17, 20),
    "晚上": (18, 24),
}


@dataclass(frozen=True)
class CalendarTime:
    day: str = ""
    minute: str = ""
    weekday: int | None = None
    hours: tuple[int, int] | None = None

    def matches(self, slot: str) -> bool:
        if not slot:
            return False
        local = datetime.fromisoformat(slot).astimezone(SHANGHAI)
        return (
            local.date().isoformat().endswith(self.day)
            and (not self.minute or local.strftime("%H:%M") == self.minute)
            and (self.weekday is None or local.weekday() == self.weekday)
            and (not self.hours or self.hours[0] <= local.hour < self.hours[1])
        )


def calendar_time(text: str, now: datetime) -> CalendarTime:
    # Keep numeric IDs separate from the year or hour next to them.
    compact = re.sub(r"[Uu]\d+", " ", text).replace("：", ":")
    compact = re.sub(r"\s*([点:])\s*", r"\1", compact)
    compact = re.sub(r"(" + "|".join(PERIODS) + r")\s+", r"\1", compact)
    compact = re.sub(r"(?<=[\d一二两三四五六七八九十])时(?!间|段|候|长)", "点", compact)
    days = list(DATE.finditer(compact))
    relative = RELATIVE.findall(compact)
    clocks = list(CLOCK.finditer(compact))
    if len(days) + len(relative) > 1 or len(clocks) > 1:
        raise ValueError("multiple calendar references")
    day = minute = ""
    weekday = hours = None
    if days:
        year, month, number = days[0].groups()
        # A yearless leap day can still match a receipt from a leap year.
        day = date(int(year or 2000), int(month), int(number)).isoformat()
        if not year:
            day = day[5:]
    elif relative:
        label = relative[0]
        today = now.astimezone(SHANGHAI).date()
        offsets = {"前天": -2, "昨天": -1, "今天": 0, "明天": 1, "后天": 2}
        if label in offsets:
            day = (today + timedelta(days=offsets[label])).isoformat()
        else:
            weekday = "一二三四五六日".index(label[-1].replace("天", "日"))
            if label[0] in "本这上下":
                weeks = {"上": -1, "下": 1}.get(label[0], 0)
                day = (today + timedelta(weeks=weeks, days=weekday - today.weekday())).isoformat()
    if clocks:
        match = clocks[0]
        hour = small_number(match["hour"])
        value = small_number(match["minute"] or "0")
        if re.match(r"[\d零一二两三四五六七八九十半刻:]|多|左右", compact[match.end() :]):
            raise ValueError("ambiguous time")
        if ":" in match[0] and not re.fullmatch(r"\d{2}", match["minute"] or ""):
            raise ValueError("invalid minutes")
        if hour > 23 or value > 59:
            raise ValueError("invalid time")
        period = match["period"]
        if period in {"下午", "晚上", "傍晚", "中午"} and 0 < hour < 12:
            hour += 12
        if period in {"上午", "凌晨"} and hour == 12:
            hour = 0
        if period:
            hours = PERIODS[period]
        minute = f"{hour:02}:{value:02}"
    elif period := re.search("|".join(PERIODS), compact):
        hours = PERIODS[period[0]]
    return CalendarTime(day, minute, weekday, hours)
