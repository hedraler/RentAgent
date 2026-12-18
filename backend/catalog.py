"""Public, read-only MCP server. No dependency on the app, a vector index or credentials."""

from __future__ import annotations

import json
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field

from . import route_provider

ROOT = Path(__file__).resolve().parents[1]
SHANGHAI = timezone(timedelta(hours=8))
UNITS = {u["unitId"]: u for u in json.loads((ROOT / "fixtures/units.json").read_text("utf8"))}
PUBLIC_FIELDS = frozenset(
    """unitId propertyId revision name publicDescription city district monthlyRentFen
    rentalMode availability area layout facing bath petPolicy sourceRef publicPlaceId""".split()
)
mcp = FastMCP("RentAgent Demo", log_level="ERROR")
client_session = ContextVar("client_session", default=None)
Identifier = Annotated[str, Field(pattern=r"^U\d{3,6}$")]
Batch = Annotated[list[Identifier], Field(min_length=1, max_length=5)]


def public(unit: dict) -> dict:
    return {k: v for k, v in unit.items() if k in PUBLIC_FIELDS}


def list_unit_changes(cursor=0, limit=50):
    """Cursor over the immutable demo release. Unavailable units publish tombstones."""
    if not (0 <= cursor <= len(UNITS) and 1 <= limit <= 100):
        raise ValueError("invalid cursor")
    rows = list(UNITS.values())[cursor : cursor + limit]
    return {
        "items": [
            public(u)
            if u["availability"] == "AVAILABLE"
            else dict(unitId=u["unitId"], revision=u["revision"], tombstone=True)
            for u in rows
        ],
        "next": cursor + len(rows) if cursor + len(rows) < len(UNITS) else None,
    }


@mcp.tool(structured_output=False)
def check_units(ids: Batch) -> str:
    """核验 1 至 5 个公开单元的最新租金、资料和可租状态。"""
    return json.dumps(
        {
            uid: public(UNITS[uid]) if uid in UNITS else {"unitId": uid, "availability": "MISSING"}
            for uid in ids
        },
        ensure_ascii=False,
    )


@mcp.tool(structured_output=False)
async def estimate_routes(
    ids: Batch,
    station: Annotated[str, Field(min_length=1, max_length=32)],
    ctx: Context,
    condition: str = "工作日09:00前到达",
    mode: str = "地铁",
) -> str:
    """按公开小区、终点、交通方式和时间条件批量查询路线。来源由服务端指定。"""
    if route_provider.enabled():
        return json.dumps(
            await route_provider.from_mcp(
                ids, station, condition, mode, meta=ctx.request_context.meta
            )
        )
    supported = mode == "地铁" and condition == "工作日09:00前到达"
    return json.dumps(
        {
            uid: UNITS[uid]["routes"].get(station) if uid in UNITS and supported else None
            for uid in ids
        }
    )


def upcoming_slots(uid: str, now: datetime) -> list[str]:
    if uid not in UNITS or UNITS[uid]["availability"] != "AVAILABLE":
        return []
    first = now + timedelta(days=(5 - now.weekday()) % 7)
    candidates = [
        (first + timedelta(days=offset)).replace(hour=hour, minute=0, second=0, microsecond=0)
        for offset in (0, 7, 14)
        for hour in (14, 16)
    ]
    return [item.isoformat() for item in candidates if item > now + timedelta(minutes=15)][:4]


@mcp.tool(structured_output=False)
def list_viewing_slots(unit_id: Identifier, now_iso: str | None = None) -> str:
    """列出房东发布的周六可选时段。此调用不会创建申请。"""
    now = (
        datetime.fromisoformat(now_iso).astimezone(SHANGHAI) if now_iso else datetime.now(SHANGHAI)
    )
    return json.dumps(upcoming_slots(unit_id, now))


async def read_tool(name: str, **args):
    """Transport is selected by the server. Do not silently fall back on stdio failure."""
    if name not in {"check_units", "estimate_routes", "list_viewing_slots"}:
        raise ValueError("unknown read tool")
    try:
        if session := client_session.get():
            blocks = await session.invoke(name, args)
        else:
            blocks = await mcp.call_tool(name, args)
        return json.loads(blocks[0].text)
    except (TimeoutError, ConnectionError):
        raise
    except Exception:  # noqa: BLE001 - sanitize remote protocol, validation and decoding failures
        raise ConnectionError("MCP tool failed") from None


if __name__ == "__main__":
    mcp.run(transport="stdio")
