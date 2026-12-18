"""Request-scoped EnjoyRent adapter. The access token never enters graph state or storage."""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .constraints import ClarificationRequired
from .contracts import PublicUnit
from .parse import redacted

BASE = "/api/rent-assistant"
PROFILE = "enjoyrent"
live: ContextVar[EnjoyRent | None] = ContextVar("live", default=None)
UNAVAILABLE = "暂时无法核验享租客数据，请稍后重试。也可以返回享租客继续找房。"


def region_changes(text, inventory, changes, prior=None):
    """Resolve published cities/districts without silently turning an unknown location into a global search."""
    text = text.replace(changes.get("station") or "\0", "")
    patch = {}
    cities = {u["city"].removesuffix("市") for u in inventory.values()}
    cities.update(
        "北京 上海 杭州 苏州 成都 深圳 广州 南京 武汉 重庆 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水 长沙 西安 南昌 厦门 天津".split()
    )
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

    def public(self):
        label = self.title.strip()
        if self.rentalMode == "ROOM":
            label = f"{self.community} · {self.unitName}"
        description = redacted(self.description.strip())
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
            facing=(self.facing or "").removeprefix("朝"),
            layout=layout[0] if layout else "开间" if "开间" in label else "",
            bath=self.bath,
            petPolicy=policy,
            publicDescription=description,
            photoFileId=self.photoFileId,
            sourceRef=f"享租客房源 {self.propertyId} · 出租单元 {self.unitId}",
        ).model_dump(exclude_unset=True)


class EnjoyRent:
    """One verified bearer per HTTP request, kept apart from query text, traces and receipts."""

    def __init__(self, client: httpx.AsyncClient, authorization: str):
        self.client = client
        self._authorization = authorization
        self._inventory = None

    async def request(self, path, body=None):
        try:
            response = await self.client.request(
                "GET" if body is None else "POST",
                path,
                headers={"Authorization": self._authorization},
                json=body,
            )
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

    async def inventory(self):
        # Scan by increasing unit ID. No shared candidate cache can resurface a withdrawn listing.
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
                    checked[uid] = unit
                elif status in {"RENTED", "OFFLINE"}:
                    checked[uid] = {"unitId": uid, "availability": status}
                else:
                    raise ValueError
            return checked
        except (KeyError, TypeError, ValueError, ValidationError):
            raise HTTPException(503, UNAVAILABLE) from None

    async def recheck(self, cards):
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
            if card["propertyId"] != unit["propertyId"] or card["revision"] != unit["revision"]:
                raise HTTPException(409, f"{card['name']}资料已更新，请重新搜索并核对。")

    async def rule(self, question: str):
        window = await self.window()
        if re.search(r"退款|退钱|取消|撤销|撤回|临时有事|退订", question):
            return {
                "action": "rules",
                "citations": [],
                "answer": "请在「我的订单」打开对应预约，查看当前状态和取消说明。退款取决于付款状态和离看房还有多久。这里没有取消你的预约。",
            }
        if not re.search(r"约|看房|申请|付款|支付|费用|确认|R01", question, re.I):
            return {
                "action": "rules",
                "citations": [],
                "answer": "暂时没有可核验的对应条款，请在享租客向平台客服确认。",
            }
        text = f"看房时间由你提出，需提前 15 分钟至 60 天申请。预约款 {window['feeFen'] / 100:g} 元。{window['feeNote']}"
        return {
            "action": "rules",
            "answer": text,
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
