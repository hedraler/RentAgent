"""Cross-session preferences require affirmative user action. No free text is indexed."""

from __future__ import annotations

import re
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import contracts
from .identity import request_owner
from .parse import Filters, local_changes

KEYS = {
    "cat": "可养猫",
    "quiet": "安静",
    "bathroom": "独卫",
    "district": "区域",
    "mode": "租赁方式",
    "budget": "预算",
}
PreferenceKey = Literal["cat", "quiet", "bathroom", "district", "mode", "budget"]

PREFERENCE_NAMES = {
    "quiet": r"安静|隔音|清静",
    "bathroom": r"独卫|独立卫生间|卫生间",
    "cat": r"(?:可|允许|能)?养猫|猫|宠物",
    "mode": r"整租|分间|合租|租赁方式|租法",
    "district": r"区域|区县|滨江区?|西湖区?",
    "budget": r"(?:预算|房租|月租|租金)(?:上限)?",
}


def preference_names(phrase: str) -> set[str] | None:
    """Only complete noun phrases can authorize a permanent deletion."""
    result = set()
    for part in re.split(r"、|和|以及|与|及", phrase):
        part = re.sub(r"^(?:我的|我保存的|我记住的)?(?:长期)?", "", part)
        part = re.sub(r"(?:的)?(?:长期)?偏好$", "", part)
        key = next(
            (k for k, pattern in PREFERENCE_NAMES.items() if re.fullmatch(pattern, part)), None
        )
        if key is None:
            return None
        result.add(key)
    return result


def deletion_keys(text: str, prefs: dict) -> list[str]:
    # Resolve the object of the verb, never every keyword in the whole sentence.
    # A mixed or contradictory request leaves all preferences intact.
    text = re.sub(r"\s+", "", text).rstrip("。！!")
    request = re.fullmatch(
        r"(?:请|麻烦|帮我|替我|现在|直接|只)*(?:删除|清除|忘记|忘掉|不再记住)(.+)", text
    )
    if not request:
        return []
    target, *clauses = re.split(r"[，,；;。]", request[1])
    if re.fullmatch(r"(?:我的)?(?:全部|所有)(?:的)?(?:长期)?偏好", target):
        return [] if clauses else [key for key in KEYS if key in prefs]
    if re.fullmatch(r"(?:这个|这条|我的)?(?:长期)?偏好", target) and len(prefs) == 1:
        return [] if clauses else list(prefs)
    requested = preference_names(target)
    if not requested:
        return []
    for label, key, value in (
        ("滨江", "district", "滨江区"),
        ("西湖", "district", "西湖区"),
        ("整租", "mode", "WHOLE"),
        ("分间", "mode", "ROOM"),
        ("合租", "mode", "ROOM"),
    ):
        if label in target and (prefs.get(key) or {}).get("value") != value:
            return []
    for clause in clauses:
        keep = re.fullmatch(r"(?:请)?(?:保留|别动|不要动|不改动)(.+)", clause)
        keep = keep or re.fullmatch(r"(.+?)(?:保持不变|不变|照旧|不动|别动|不改)", clause)
        protected = preference_names(keep[1]) if keep else None
        if not protected or protected & requested:
            return []
    return [key for key in KEYS if key in requested and key in prefs]


def prompt_context(view: dict) -> dict:
    """Compress old turns into authoritative fields. Never pass a draft token or a transcript."""
    return {
        "filters": {
            k: v
            for k, v in view["filters"].items()
            if v is not False and v is not None and v != "match"
        },
        "displayedUnitIds": [u["unitId"] for u in view.get("focus", view["units"][:3])],
        "selectedUnitId": (view.get("draft") or {}).get("unitId"),
        "bookingStatus": (view.get("booking") or {}).get("status"),
        "recentActions": view.get("actions", [])[-3:],
    }


def memory_action(text: str, prefs: dict):
    if re.search("不要记|别记|仅这次|只限本次|这次先|本次不", text):
        return None
    forget = re.search("忘掉|忘记|删除.*偏好|清除.*偏好|不再记住", text)
    # Mentioning a command in a question, negation or example is not approval.
    question = re.search("[?？]|怎么|怎样|如何|哪里|为什么|能否|是否|会不会|吗|有什么", text)
    if forget and question:
        return {
            "action": "memory",
            "answer": "没有删除任何偏好。可以在「长期偏好」中选中要删除的项目。",
        }
    if (
        re.search("查看偏好|记住了什么|长期偏好有哪些|我的偏好", text)
        and not forget
        and "请记住" not in text
    ):
        values = [
            KEYS[key]
            + (
                "（是）"
                if item["value"] is True
                else "（否）"
                if item["value"] is False
                else str(item["value"]).replace("WHOLE", "整租").replace("ROOM", "分间")
            )
            for key, item in prefs.items()
            if key in KEYS
        ]
        return {
            "action": "memory",
            "answer": "记住的偏好有" + "、".join(values) + "。"
            if values
            else "还没有保存长期偏好。",
        }
    if forget:
        keys = deletion_keys(text, prefs)
        return {
            "action": "memory",
            "answer": ("已删除长期偏好中的" + "、".join(KEYS[k] for k in keys) + "。")
            if keys
            else "没有删除任何偏好。请单独说明要删除的项目，例如「忘记安静偏好」。",
            "forget": keys,
        }
    if re.search(r"^(?:麻烦|以后|请|帮我|请帮我|请一直|你要|帮我长期)*记住", text):
        if question:
            return {
                "action": "memory",
                "answer": "没有修改长期偏好。需要保存时请明确说「请记住我喜欢安静」。",
            }
        patch = Filters.model_validate(local_changes(text)).model_dump(exclude_unset=True)
        if patch.get("preferCat") or patch.get("preferBath"):
            return {
                "action": "memory",
                "answer": "目前长期偏好只支持把可养猫和独卫设为必选条件。这次没有保存，你可以在找房时说明哪些条件只需优先考虑。",
            }
        if any(k not in KEYS and v is not None and v is not False for k, v in patch.items()):
            return {
                "action": "memory",
                "answer": "这次没有保存。长期偏好支持区域、租法、含等号的预算上限、优先安静、必须独卫或可养猫。请单独说明要记住的项目。",
            }
        values = {k: v for k, v in patch.items() if k in KEYS and v is not None}
        if not values:
            return {"action": "memory", "answer": "请说明要保存的偏好，例如「请记住我喜欢安静」。"}
        return {
            "action": "memory",
            "remember": values,
            "answer": "已记住"
            + "、".join(KEYS[k] for k in values)
            + "偏好，新对话会自动使用。本次筛选保持不变。可以在长期偏好中修改或删除。",
        }
    return None


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0, strict=True)


class Preference(Version):
    value: str | bool | int


def install_preferences(app, store, prefix):
    def identity(db, owner, sid):
        view = store.read(db, owner, sid)
        return owner + view["profile"]

    @app.get(prefix + "/preferences", responses=contracts.responses(contracts.Preferences))
    def get(sessionId: str, ra_device: str = Depends(request_owner)):
        with store.transaction() as db:
            user = identity(db, ra_device, sessionId)
            return {
                "preferences": [
                    {"key": k, **row} for k, row in store.preferences(db, user).items() if k in KEYS
                ]
            }

    @app.put(
        prefix + "/preferences/{key}", responses=contracts.responses(contracts.PreferenceValue)
    )
    def put(
        key: PreferenceKey,
        sessionId: str,
        body: Preference,
        ra_device: str = Depends(request_owner),
    ):
        try:
            value = Filters.model_validate({key: body.value}).model_dump()[key]
            if key == "district" and not re.fullmatch(r"[\u4e00-\u9fff]{1,8}[区县]", value):
                raise ValueError
        except (ValueError, TypeError):
            raise HTTPException(422, "请检查偏好值与单位。") from None
        with store.transaction() as db:
            user = identity(db, ra_device, sessionId)
            return store.put_preference(db, user, key, value, body.version)

    @app.delete(
        prefix + "/preferences/{key}", responses=contracts.responses(contracts.PreferenceValue)
    )
    def delete(
        key: PreferenceKey, sessionId: str, body: Version, ra_device: str = Depends(request_owner)
    ):
        with store.transaction() as db:
            user = identity(db, ra_device, sessionId)
            return store.delete_preference(db, user, key, body.version)
