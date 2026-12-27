"""Request-scoped EnjoyRent adapter. The access token never enters graph state or storage."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import time
from contextvars import ContextVar
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import delegation, rental_fields
from .constraints import ClarificationRequired
from .contracts import PublicUnit, RentalAttributes
from .parse import redacted
from .proof_mode import references_active

BASE = "/api/rent-assistant"
PROFILE = "enjoyrent"
live: ContextVar[EnjoyRent | None] = ContextVar("live", default=None)
UNAVAILABLE = "暂时无法核验享租客数据，请稍后重试。也可以返回享租客继续找房。"


def _published_cities(inventory):
    cities = {u["city"].removesuffix("市") for u in inventory.values()}
    cities.update(
        "北京 上海 杭州 苏州 成都 深圳 广州 南京 武汉 重庆 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水 长沙 西安 南昌 厦门 天津".split()
    )
    return cities


def region_changes(text, inventory, changes, prior=None):
    """Resolve published cities/districts without silently turning an unknown location into a global search."""
    text = text.replace(changes.get("station") or "\0", "")
    patch = {}
    cities = _published_cities(inventory)
    mentioned = {city for city in cities if city and city in text.replace("上海时间", "")}
    if len(mentioned) > 1:
        raise ClarificationRequired("想先看哪个城市？请一次指定一个。")
    if re.search("城市不限|不限城市|所有城市|全国", text):
        patch.update(city=None, district=None)
    elif mentioned:
        patch["city"] = next(iter(mentioned))
        previous = prior or {}
        previous_city = previous.get("city")
        old_district = previous.get("district")
        # A new city invalidates the old district, but a repeated city does not.
        if (
            "district" not in changes
            and old_district
            and (
                (previous_city and previous_city != patch["city"])
                or not any(
                    u["city"].removesuffix("市") == patch["city"] and u["district"] == old_district
                    for u in inventory.values()
                )
            )
        ):
            patch["district"] = None
    elif re.search(r"(?<![全城本超夜菜集])市(?!场)", text):
        raise ClarificationRequired("暂时无法确定这个城市，请说出具体城市和区县。")
    areas = {u["district"] for u in inventory.values()}
    found = {
        area
        for area in areas
        if area in text or (area.endswith(("区", "县")) and len(area) >= 3 and area[:-1] in text)
    }
    if "district" not in changes:
        if len(found) > 1:
            raise ClarificationRequired("想先看哪个区？请一次指定一个，或说「不限区域」。")
        if found:
            area = next(iter(found))
            if re.search(
                r"(?:不要|别看|排除|不考虑|不想住|避开)" + re.escape(area.rstrip("区县")), text
            ):
                raise ClarificationRequired("请说出想看的区县，或说「不限区域」。")
            patch["district"] = area
        elif re.search(r"[\u4e00-\u9fff]{2}(?<!小|地|市|城|社|分)[区县](?!域|别|间)", text):
            raise ClarificationRequired(
                "当前库存里没有识别到这个区县，可以换一个区或说「不限区域」。"
            )
    if "mode" not in changes and re.search(r"带独卫的房间|想租一间|单独租一间|合租房间", text):
        patch["mode"] = "ROOM"
    return patch


def platform_url():
    url = os.getenv("ENJOY_RENT_URL", "").rstrip("/")
    target = urlsplit(url)
    if (
        target.scheme not in {"https", "http"}
        or (os.getenv("RENT_ENV") == "prod" and target.scheme != "https")
        or not target.hostname
        or target.username is not None
        or target.password is not None
        or target.query
        or target.fragment
        or target.path
        or (target.scheme == "http" and target.hostname not in {"127.0.0.1", "localhost", "::1"})
    ):
        raise ValueError("ENJOY_RENT_URL 需要明确指定享租客的 HTTPS 地址或本机 HTTP 地址")
    return url


class Published(BaseModel):
    """Fail closed on malformed money, unit identity, availability or missing public fields."""

    model_config = ConfigDict(extra="forbid", strict=True)
    propertyId: int = Field(gt=0)
    unitId: int = Field(gt=0)
    revision: int = Field(ge=0)
    title: str
    unitName: str
    community: str
    city: str
    district: str
    rentalMode: Literal["WHOLE", "ROOM"]
    monthlyRentFen: int = Field(gt=0)
    area: float = Field(gt=0)
    facing: str | None = None
    bath: bool | None = None
    description: str
    photoFileId: int | None = Field(default=None, gt=0)

    attributes: RentalAttributes | None = None

    def public(self):
        label = self.title.strip()
        if self.rentalMode == "ROOM":
            label = f"{self.community} · {self.unitName}"
        description = redacted(self.description.strip())
        attrs = (
            self.attributes.model_dump(exclude_none=True) if self.attributes is not None else None
        )
        typed = references_active() or attrs is not None
        if typed:
            row = {"attributes": attrs}
            layout_text = rental_fields.layout(row)
            policy = rental_fields.pet_policy(row)
        else:
            layout = re.search(
                r"[\d一二三四五六七八九两]+[室居](?:[0-9零一二三四五两]+厅)?(?:[0-9一二三四两]+卫)?",
                f"{self.unitName} {self.title} {self.description}",
            )
            # A generic "可养宠物" or the absence of a prohibition is not evidence for cats.
            policy = "UNKNOWN"
            if denied := re.search(
                r"(?:不允许|禁止|不能|不可|谢绝|不可以)(?:饲)?养(猫|宠物)", description
            ):
                policy = "NO_PETS" if denied[1] == "宠物" else "NO_CATS"
            elif re.search(
                r"(?:^|[，。；、,\s])(?:允许|可以|可)(?:饲)?养猫(?:[，。；、,\s]|$)", description
            ):
                policy = "CAT_ALLOWED"
            layout_text = layout[0] if layout else "开间" if "开间" in label else ""
        facing = (self.facing or "").removeprefix("朝")
        return PublicUnit(
            unitId=str(self.unitId),
            propertyId=str(self.propertyId),
            revision=self.revision,
            availability="AVAILABLE",
            city=self.city,
            district=self.district,
            name=redacted(label),
            rentalMode=self.rentalMode,
            monthlyRentFen=self.monthlyRentFen,
            area=self.area,
            facing=facing if not typed or facing in rental_fields.FACING else "",
            layout=layout_text,
            **({"attributes": attrs} if attrs is not None else {}),
            bath=self.bath,
            petPolicy=policy,
            publicDescription=description,
            photoFileId=self.photoFileId,
            sourceRef=f"享租客房源 {self.propertyId} · 出租单元 {self.unitId}",
        ).model_dump(exclude_unset=True)


class EnjoyRent:
    """One verified bearer per HTTP request, kept apart from query text, traces and receipts."""

    def __init__(
        self, client: httpx.AsyncClient, authorization: str, *, delegated=False, verified_owner=None
    ):
        self.delegated = delegated
        self.rpc = None
        self.allow_joint_read = False
        # Only the gateway-verified account participates. Never use a token, request ID, cookie or header.
        self.vector_bucket = None
        if delegated and verified_owner is not None:
            env = os.environ["RENT_ENV"]
            digest = hashlib.sha256(f"rent-vector-v1:{env}:{verified_owner}".encode()).digest()
            self.vector_bucket = int.from_bytes(digest[:8], "big") % 100
        self.calls = 0
        self.client = client
        self._authorization = authorization
        self._inventory = None
        self.check_retry_until = 0.0

    async def request(self, path, body=None):
        if self.delegated and not path.startswith(BASE + "/"):
            raise HTTPException(403, "不在助手委托范围内。")
        self.calls += 1
        trace = delegation.request_id.get()
        start = time.perf_counter()
        headers = {
            "X-Er-Agent-Callback" if self.delegated else "Authorization": self._authorization
        }
        if self.delegated:
            headers["X-Request-ID"] = trace
        try:
            use_rpc = False
            if self.delegated and self.rpc is not None:
                from .tool_rpc import operation

                use_rpc = operation(path, body) is not None
            if use_rpc:
                response = await self.rpc.request(path, body, self._authorization, trace)
            else:
                response = await self.client.request(
                    "GET" if body is None else "POST",
                    path,
                    headers=headers,
                    json=body,
                )
            if self.delegated:
                delegation.logger.info(
                    "request=%s child=%s callback=%s ms=%.2f status=%d protocol=%s",
                    trace,
                    response.headers.get("X-Request-ID")
                    if re.fullmatch("[0-9a-f-]{36}", response.headers.get("X-Request-ID", ""))
                    else "-",
                    path.split("?", 1)[0].split("/")[-1]
                    if path
                    in (
                        BASE + "/candidates",
                        BASE + "/units/check",
                        BASE + "/window",
                        BASE + "/preview",
                        BASE + "/vector-context",
                        BASE + "/vector-candidates",
                        BASE + "/destinations/resolve",
                        BASE + "/commutes/estimate",
                    )
                    else "booking",
                    1000 * (time.perf_counter() - start),
                    response.status_code,
                    "grpc" if use_rpc else "http",
                )
            from .telemetry import current_run

            if (run := current_run.get()) and self.delegated:
                name = path.rsplit("/", 1)[-1]
                if name not in {
                    "check",
                    "window",
                    "preview",
                    "candidates",
                    "vector-context",
                    "vector-candidates",
                    "resolve",
                    "estimate",
                }:
                    name = "booking"
                run.callbacks.append(
                    dict(
                        name=name,
                        status=response.status_code,
                        ms=round(1000 * (time.perf_counter() - start), 2),
                    )
                )
            # One retry across the entire supervised request. Only this fixed,
            # idempotent read can be repeated, with the same tenant and batch.
            # Never retry 4xx, malformed data, previews or booking writes here.
            if (
                self.delegated
                and path == BASE + "/units/check"
                and response.status_code in (502, 503, 504)
                and self.check_retry_until - time.monotonic() > 1.8
            ):
                self.check_retry_until = 0.0
                if run:
                    run.steps.append({"name": "短暂故障后重新核验房源", "ms": 0})
                await asyncio.sleep(0.08)
                return await self.request(path, body)
            if response.status_code == 401:
                raise HTTPException(401, "登录已过期，请重新登录。")
            if response.status_code == 403:
                raise HTTPException(403, "当前账号无权操作该房源或预约。")
            if response.status_code in (400, 409, 422):
                detail = response.json().get("message")
                raise HTTPException(
                    response.status_code, detail if isinstance(detail, str) else "请重新核对条件。"
                )
            response.raise_for_status()
            payload = response.json()
            if payload["code"] != 0:
                raise ValueError
            return payload.get("data")
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            raise HTTPException(503, UNAVAILABLE) from None

    async def authenticate(self):
        if not self._authorization.lower().startswith("bearer "):
            raise HTTPException(401, "请先登录享租客。")
        profile = await self.request("/api/me")
        uid = profile.get("id") if isinstance(profile, dict) else None
        if type(uid) is not int or uid <= 0:
            raise HTTPException(503, UNAVAILABLE)
        return f"enjoyrent:{uid}:"

    async def window(self, selection=None):
        path = "/preview" if selection is not None else "/window"
        data = await self.request(BASE + path, selection)
        try:
            earliest, latest = (datetime.fromisoformat(data[k]) for k in ("earliest", "latest"))
            if not earliest.tzinfo or not latest.tzinfo or earliest >= latest:
                raise ValueError
            if type(data["feeFen"]) is not int or data["feeFen"] <= 0:
                raise ValueError
            if not isinstance(data["feeNote"], str) or not data["feeNote"].strip():
                raise ValueError
            return {k: data[k] for k in ("earliest", "latest", "feeFen", "feeNote")}
        except (TypeError, KeyError, ValueError):
            raise HTTPException(503, UNAVAILABLE) from None

    async def current_regions(self, text, regions, changes):
        """Validate an explicit new city/district via ES before its first vector refresh."""
        if not self.delegated or "district" in changes or changes.get("station"):
            return regions
        cities = [city for city in _published_cities(regions) if city and city in text]
        if len(cities) != 1 or re.search("排除|不考虑|不要|避开|别看|不想住", text):
            return regions
        city = cities[0]
        typed = re.findall(
            re.escape(city) + r"市?\s*([\u4e00-\u9fff]{2,8}?[区县])(?!域|间|别)", text
        )
        if len(typed) != 1 or typed[0].endswith(("小区", "社区", "地区")):
            return regions
        district = typed[0]
        if any(row["district"] == district for row in regions.values()):
            return regions
        # No user text, credentials or model request. Repeated calls do not grant visibility.
        if await self.candidates("", {"city": city, "district": district}, limit=1):
            return {**regions, "current": {"city": city, "district": district}}
        return regions

    async def vector_context(self):
        if not self.delegated:
            raise HTTPException(403, "需要助手查询委托。")
        return await self.request(BASE + "/vector-context")

    async def vector_candidates(self, body):
        if not self.delegated:
            raise HTTPException(403, "需要助手查询委托。")
        return await self.request(BASE + "/vector-candidates", body)

    async def candidates(self, query, hard, *, limit=200):
        rows = await self.request(BASE + "/candidates", dict(hard, text=query, limit=limit))
        return self.validated_candidates(rows, limit)

    @staticmethod
    def validated_candidates(rows, limit=200):
        if not isinstance(rows, list) or len(rows) > limit:
            raise HTTPException(503, UNAVAILABLE)
        seen = set()
        for row in rows:
            if (
                not isinstance(row, dict)
                or set(row) != {"unitId", "propertyId", "version", "monthlyRentFen", "score"}
                or any(
                    type(row[k]) is not int or row[k] <= 0
                    for k in ("unitId", "propertyId", "monthlyRentFen")
                )
                or type(row["version"]) is not int
                or row["version"] < 0
                or type(row["score"]) not in (int, float)
                or not 0 <= row["score"] < math.inf
                or row["unitId"] in seen
            ):
                raise HTTPException(503, UNAVAILABLE)
            seen.add(row["unitId"])
        return rows

    async def inventory(self):
        # Only the in-memory legacy HTTP contract harness implements this endpoint.
        if self.delegated:
            raise HTTPException(403, "平台搜索不允许扫描房源快照。")
        if self._inventory is not None:
            return self._inventory
        items = {}
        after = 0
        while True:
            page = await self.request(f"{BASE}/inventory?after={after}")
            try:
                if not isinstance(page["items"], list):
                    raise ValueError
                previous = after
                for row in page["items"]:
                    unit = Published.model_validate(row)
                    if unit.unitId <= previous:
                        raise ValueError
                    previous = unit.unitId
                    items[str(previous)] = unit.public()
                cursor = page.get("next")
                if cursor is None:
                    break
                if type(cursor) is not int or cursor <= after or cursor < previous:
                    raise ValueError
                after = cursor
            except (KeyError, TypeError, ValueError, ValidationError):
                raise HTTPException(503, UNAVAILABLE) from None
        self._inventory = items
        return items

    async def check(self, ids):
        rows = await self.request(BASE + "/units/check", [int(uid) for uid in ids])
        try:
            if not isinstance(rows, list) or len(rows) != len(ids):
                raise ValueError
            checked = {}
            for uid, row in zip(ids, rows, strict=True):
                if str(row["unitId"]) != uid:
                    raise ValueError
                status = row["availability"]
                if status == "AVAILABLE":
                    unit = Published.model_validate(row["unit"]).public()
                    if unit["unitId"] != uid:
                        raise ValueError
                    if (place := row.get("publicPlaceId")) is not None:
                        if place != f"hz-{unit['propertyId']}-v{unit['revision']}":
                            raise ValueError
                        unit["publicPlaceId"] = place
                    checked[uid] = unit
                elif status in {"RENTED", "OFFLINE"}:
                    checked[uid] = {"unitId": uid, "availability": status}
                else:
                    raise ValueError
            return checked
        except (KeyError, TypeError, ValueError, ValidationError):
            raise HTTPException(503, UNAVAILABLE) from None

    async def recheck(self, cards, *, check_origins=False):
        if not cards:
            return
        current = await self.check([card["unitId"] for card in cards])
        for card in cards:
            unit = current[card["unitId"]]
            if unit["availability"] != "AVAILABLE":
                reason = "已出租" if unit["availability"] == "RENTED" else "已下架或不再可租"
                raise HTTPException(409, f"{card['name']}{reason}，请重新搜索。")
            if card["monthlyRentFen"] != unit["monthlyRentFen"]:
                value = unit["monthlyRentFen"]
                raise HTTPException(
                    409,
                    f"{card['name']}月租已调整为 {value // 100}.{value % 100:02d} 元，请重新搜索并核对。",
                )
            if references_active() and any(
                card.get(field) != unit.get(field)
                for field in (
                    "attributes",
                    "area",
                    "rentalMode",
                    "bath",
                    "facing",
                    "layout",
                    "petPolicy",
                )
            ):
                raise HTTPException(409, "房源核验信息已变更，请重新搜索。")
            if card["propertyId"] != unit["propertyId"] or card["revision"] != unit["revision"]:
                raise HTTPException(409, f"{card['name']}资料已更新，请重新搜索并核对。")

            # Public access may be withdrawn without a price or version change.
            # A different journey must never inherit the previous entrance.
            if check_origins and card.get("publicPlaceId") != unit.get("publicPlaceId"):
                raise HTTPException(409, "小区公共入口已变化，请重新搜索并核对房源。")

    async def rule(self, question: str):
        # Legacy standalone adapter. The supervised service only accepts a typed topic.
        topic = (
            "withdrawal"
            if re.search(r"退款|退钱|取消|撤销|撤回|临时有事|退订", question)
            else (
                "booking"
                if re.search(r"约|看房|申请|付款|支付|费用|确认|R01", question, re.I)
                else "other"
            )
        )
        return await self.rule_by_topic(topic)

    async def rule_by_topic(self, topic):
        if topic == "withdrawal":
            return {
                "action": "rules",
                "citations": [],
                "answer": "请在「我的订单」打开对应预约，查看当前状态和取消说明。退款取决于付款状态和离看房还有多久。这里没有取消你的预约。",
            }
        if topic != "booking":
            return {
                "action": "rules",
                "citations": [],
                "answer": "暂时没有可核验的对应条款，请在享租客向平台客服确认。",
            }
        window = await self.window()
        text = f"看房时间由你提出，需提前 15 分钟至 60 天申请。预约款 {window['feeFen'] / 100:g} 元。{window['feeNote']}"
        return {
            "action": "rules",
            "answer": text,
            "ruleFee": window["feeFen"],
            "citations": [
                {
                    "id": "ER-BOOKING",
                    "version": 1,
                    "title": "看房申请与预约款",
                    "text": text,
                    "source": "/orders?kind=bookings",
                    "scope": PROFILE,
                    "active": True,
                }
            ],
        }
