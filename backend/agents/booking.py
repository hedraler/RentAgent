"""Read-only booking worker. Draft creation, confirmation and retries stay in the booking API."""

from __future__ import annotations

from datetime import date, datetime

from ..catalog import SHANGHAI
from ..enjoy import live
from ..telemetry import issue
from .contracts import child_graph, unavailable
from .policy import Unavailable


def day_hint(day, limits):
    start, end = (
        datetime.fromisoformat(limits[k]).astimezone(SHANGHAI) for k in ("earliest", "latest")
    )
    when = date.fromisoformat(day) if day else None
    if when and not (start.date() <= when <= end.date()):
        return "那一天不在当前可申请日期内。"
    if when:
        return f"你提到的是北京时间 {when:%Y-%m-%d}。"
    return f"当前可申请范围为北京时间 {start:%m月%d日 %H:%M} 至 {end:%m月%d日 %H:%M}。"


async def invoke(s):
    w = s["worker"]
    name = s["call"].name

    async def read():
        if name == "read_my_status":
            note, receipt = await w.data["read_status"]()
            return dict(action="status", answer=note, latest_booking=receipt, readStatus=True)
        unit = w.data["displayed"][0]
        await live.get().recheck([unit])
        limits = await live.get().window()
        return dict(
            action="slots/" + unit["unitId"],
            displayed=[unit],
            windowEvidence={k: limits[k] for k in ("earliest", "latest", "feeFen") if k in limits},
            requestedDay=s["call"].args.day,
            answer=day_hint(s["call"].args.day, limits)
            + "请在可申请范围内选一个具体时刻，再核对预约卡。申请尚未提交，房东是否接受以回执为准。",
        )

    try:
        result = await w.read(name, read)
    except Unavailable:
        issue("booking_read_unavailable")
        result = unavailable(
            "暂时无法核对申请，未提交新请求。请稍后查询原操作。"
            if name == "read_my_status"
            else "暂时无法核实申请窗口，请稍后重试。"
        )
    return dict(result=result)


agent = child_graph("booking", invoke)
