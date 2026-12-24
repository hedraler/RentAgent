"""A map provider is explicitly enabled by the launcher, never by a conversation."""

import hashlib
import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from . import amap

PLACES = Path(__file__).resolve().parents[1] / "runtime" / "public-places.json"


def enabled() -> bool:
    return os.getenv("RENT_AMAP_ACTIVE") == "1"


def activate(config: Mapping[str, str | None]) -> None:
    key = config.get("AMAP_WEB_SERVICE_KEY") or ""
    if not key.strip():
        raise ValueError("Missing map key")
    places_hash = hashlib.sha256(PLACES.read_bytes()).hexdigest()
    amap.load_places(PLACES)
    os.environ.update(
        RENT_AMAP_ACTIVE="1",
        RENT_AMAP_PLACESET=places_hash,
        AMAP_WEB_SERVICE_KEY=key,
    )


def child_environment() -> dict[str, str]:
    # Never forward Qwen, Langfuse, MySQL, Redis or arbitrary interactive settings.
    if not enabled():
        return {}
    passed = {
        k: os.environ[k]
        for k in (
            "RENT_AMAP_ACTIVE",
            "RENT_AMAP_PLACESET",
            "AMAP_WEB_SERVICE_KEY",
        )
    }
    return passed


def cache_scope(condition: str, now: datetime) -> str:
    if not enabled():
        return "samples-v1"
    departure = amap.departure(condition, now)
    return f"amap-v1:{os.environ['RENT_AMAP_PLACESET']}:{departure.isoformat() if departure else 'unsupported'}"


def description(mode: str, condition: str, now: datetime) -> str:
    if not enabled():
        return "模拟地铁路线样本"
    departure = amap.departure(condition, now)
    if departure is None:
        raise ValueError("Unsupported route time")
    method = "含地铁" if mode == "地铁" else "公共交通"
    return f"高德公交估算（{method}，{departure:%Y-%m-%d %H:%M} 出发）"


async def from_mcp(ids, station, condition, mode, *, meta):
    """The caller, not the model, supplies the correlation ID and clock."""
    run_id = getattr(meta, "rentagentRun", None)
    clock = getattr(meta, "rentagentClock", None)
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ConnectionError("Map context missing")
    if type(clock) not in (float, int):
        raise ConnectionError("Map time missing")
    now = datetime.fromtimestamp(clock, amap.SHANGHAI)
    if abs((datetime.now(amap.SHANGHAI) - now).total_seconds()) > 60:
        raise ConnectionError("Expired route context")
    places_hash = os.environ["RENT_AMAP_PLACESET"]
    if hashlib.sha256(PLACES.read_bytes()).hexdigest() != places_hash:
        raise ConnectionError("Restart after changing places")
    places = amap.load_places(PLACES)
    return await amap.estimate(
        ids,
        station,
        condition,
        mode,
        places=places,
        now=now,
        key=os.environ["AMAP_WEB_SERVICE_KEY"],
    )
