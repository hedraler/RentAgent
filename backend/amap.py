"""Opt-in AMap transit estimates, limited to reviewed public Hangzhou places."""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType

import httpx

from .budget import BudgetExceeded

SHANGHAI = timezone(timedelta(hours=8))
ENDPOINT = "https://restapi.amap.com/v5/direction/transit/integrated"
CITY = "0571"


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError
    return result


def _coordinate(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{3}(?:\.[0-9]{1,6})?,[0-9]{2}(?:\.[0-9]{1,6})?", value
    ):
        raise ValueError
    lon, lat = map(float, value.split(","))
    # A coarse local bound catches swapped axes and placeholders, not public-place consent.
    if not (118 <= lon <= 121 and 29 <= lat <= 31):
        raise ValueError
    return f"{lon:.6f},{lat:.6f}"


def load_places(path: Path):
    """Bind only reviewed building-level references to the bundled public inventory."""
    try:
        units = Path(__file__).resolve().parents[1] / "fixtures" / "units.json"
        references = {
            u["unitId"]: u.get("publicPlaceId") or u["propertyId"]
            for u in json.loads(units.read_text("utf8"))
            if u["city"] == "杭州市"
        }
        raw = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)
        if (
            not isinstance(raw, dict)
            or set(raw) != {"verified", "citycode", "origins", "stations"}
            or raw["verified"] is not True
            or raw["citycode"] != CITY
            or not all(isinstance(raw[k], dict) and raw[k] for k in ("origins", "stations"))
            or not set(raw["origins"]) <= set(references.values())
            or not all(re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9·]{1,32}", k) for k in raw["stations"])
        ):
            raise ValueError
        origins = {k: _coordinate(v) for k, v in raw["origins"].items()}
        stations = {k: _coordinate(v) for k, v in raw["stations"].items()}
        return MappingProxyType(
            {
                "origins": MappingProxyType(
                    {uid: origins[ref] for uid, ref in references.items() if ref in origins}
                ),
                "stations": MappingProxyType(stations),
            }
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ValueError("Invalid or unverified public places")


def departure(condition: str, now: datetime | None = None) -> datetime | None:
    match = re.fullmatch(r"(工作日|周末)([01][0-9]|2[0-3]):([0-5][0-9])出发", condition)
    if not match:
        return None
    current = now or datetime.now(SHANGHAI)
    current = current.astimezone(SHANGHAI) if current.tzinfo else current.replace(tzinfo=SHANGHAI)
    target = current.replace(hour=int(match[2]), minute=int(match[3]), second=0, microsecond=0)
    while target <= current or (target.weekday() >= 5) != (match[1] == "周末"):
        target += timedelta(days=1)
    return target


def _has_subway(transit):
    for segment in transit.get("segments", []):
        bus = segment.get("bus") or {}
        for line in bus.get("buslines", []):
            if line.get("type") in ("地铁线路", "地铁", "市内地铁"):
                return True
            if not line.get("type") and re.match(r"^(?:杭州)?地铁[0-9]+号线", line.get("name", "")):
                return True
    return False


def _minutes(body, mode):
    data = json.loads(body, object_pairs_hook=_unique)
    if data["status"] != "1" or data.get("infocode", "10000") != "10000":
        raise ValueError
    options = data["route"]["transits"]
    if not isinstance(options, list):
        raise ValueError
    durations = []
    for option in options:
        duration = option["cost"]["duration"]
        if not re.fullmatch(r"[1-9][0-9]{0,4}", str(duration)) or int(duration) > 86400:
            raise ValueError
        if mode == "公交" or _has_subway(option):
            durations.append((int(duration) + 59) // 60)
    return min(durations, default=None)


@contextmanager
def _private_transport():
    # HTTPX's high-level client logs GET URLs. Use the transport directly and
    # also exclude HTTP-core debug data (e.g. redirect headers) in this task.
    private = ContextVar("amap_private", default=False)
    token = private.set(True)

    def public_record(_record):
        return not private.get()

    loggers = [
        logging.getLogger(name) for name in ("httpx", "httpcore.connection", "httpcore.http11")
    ]
    for logger in loggers:
        logger.addFilter(public_record)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(public_record)
        private.reset(token)


async def _query(client, params, mode, before_call):
    request = httpx.Request("GET", ENDPOINT, params=params, headers={"Accept-Encoding": "identity"})
    before_call()
    response = await client.handle_async_request(request)
    try:
        if response.status_code != 200:
            raise ValueError
        content = bytearray()
        async for data in response.aiter_bytes():
            if len(content) + len(data) > 2_000_000:
                raise ValueError
            content.extend(data)
        return _minutes(content, mode)
    finally:
        await response.aclose()


async def estimate(
    ids: list[str],
    station: str,
    condition: str,
    mode: str,
    *,
    places,
    key: str,
    before_call: Callable[[], None],
    now: datetime | None = None,
    transport=None,
) -> dict[str, int | None]:
    result = dict.fromkeys(ids)
    when = departure(condition, now)
    if when is None or mode not in ("地铁", "公交"):
        return result
    destination = places["stations"].get(station)
    origins = {uid: places["origins"].get(uid) for uid in result}
    if not destination or not any(origins.values()):
        return result
    if not isinstance(key, str) or not key.strip():
        raise ConnectionError
    params = {
        "key": key,
        "city1": CITY,
        "city2": CITY,
        "destination": destination,
        "strategy": "7" if mode == "地铁" else "0",
        "date": when.date().isoformat(),
        "time": f"{when.hour}-{when.minute:02d}",
        "show_fields": "cost",
    }
    try:
        with _private_transport():
            client = transport or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
            async with asyncio.timeout(3.5), client:
                cache = {}
                for uid, origin in origins.items():
                    if not origin:
                        continue
                    if origin not in cache:
                        cache[origin] = await _query(
                            client, {**params, "origin": origin}, mode, before_call
                        )
                    result[uid] = cache[origin]
        return result
    except BudgetExceeded:
        raise
    except Exception:  # noqa: BLE001 - discard transport, billing and payload details
        pass
    # Raise outside the handler so even exception context cannot reveal the request.
    raise ConnectionError
