"""Cross-session preferences require affirmative user action. No free text is indexed."""

from __future__ import annotations

import re
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import contracts
from .constraints import AREAS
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


_SAVED_VALUE = (
    r"安静|整租|合租|分间|独卫|独立卫生间|能养猫|可养猫|"
    r"(?:月租|租金|房租|预算)上限[0-9零一二两三四五六七八九十百千万]{2,9}(?:元|块)?"
)


def _scoped_consent(text: str) -> str | None:
    """Match only a single, affirmative value and its own consent clause.

    Returning the captured value (rather than the whole sentence) prevents
    secondary conditions being interpreted as additional long-term edits.
    """
    text = text.rstrip("！!。")
    if match := re.fullmatch(
        rf"(?:请|麻烦|帮我|请帮我)?把(?:我)?(?P<strength>喜欢|需要|想要|想)(?P<item>{_SAVED_VALUE})"
        r"(?:这点|这项|这一点|这件事)?记(?:成|作|为)(?:我的)?(?:长期|默认)偏好(?:吧)?",
        text,
    ):
        if match["strength"] == "喜欢" and re.fullmatch(_RANKABLE, match["item"]):
            return "优先" + match["item"]
        return match["item"]
    match = re.fullmatch(
        r"(?:我)?(?P<future>今后|以后)?(?:看房|找房|租房|帮我)?"
        r"(?P<strength>优先考虑|偏向|偏好|需要|按|必须|喜欢)"
        rf"(?P<item>{_SAVED_VALUE})(?:找房?)?[，,](?:麻烦|请|帮我|请帮我)?"
        r"(?:记住(?:我的?)?(?P<name>这(?:个|项)(?:预算|偏好)|(?:安静|合租|整租|分间|独卫|独立卫生间|养猫)的?偏好)"
        r"|把(?P<ref>这(?:个|项)(?:偏好|预算))记住)(?:吧)?",
        text,
    )
    if not match:
        return None
    item = match["item"]
    expected = "预算" if "上限" in item else "偏好"
    target = match["name"] or match["ref"]
    if target.startswith("这"):
        if not target.endswith(expected) or not match["future"]:
            return None
    elif expected != "偏好" or target.removesuffix("偏好").removesuffix("的") != item.removeprefix(
        "能"
    ).removeprefix("可"):
        return None
    if item in {"能养猫", "可养猫", "独卫", "独立卫生间"} and match["strength"] not in {
        "必须",
        "需要",
    }:
        return None
    return item


_POLITE = r"(?:麻烦|请|帮忙|帮我|请帮我|请替我|麻烦帮我)?"
_FUTURE = r"(?:以后|今后|往后|将来|未来)"
_AMOUNT = r"[0-9零一二两三四五六七八九十百千万]{2,9}(?:元|块)?"
_RENT = r"(?:月租|房租|租金)"
_RANKABLE = r"(?:可(?:以)?养猫|能养猫|允许养猫|(?:有|带)?(?:独卫|独立卫生间))"
_SINGLE = rf"(?:安静|整租|合租|分间|{_RANKABLE})"
_SAVE_AS = r"(?:保存为|存为|写进|写入|存入|记入|记成|记为)(?:我的)?(?:长期|默认)(?:租房)?偏好"


def _future_consent(text: str) -> str | None:
    """Return a canonical clause, never an unscoped part of a user message.

    The leading or trailing command binds exactly one first-person value.
    A desired amenity can only affect ranking, even in the next session.
    """
    text = text.rstrip("！!。")
    if match := re.fullmatch(
        rf"(?:我(?:的)?)?(?:长期|默认){_RENT}(?:预算|上限)(?:为|是)?(?P<n>{_AMOUNT})"
        rf"[，,]{_POLITE}(?:记住|记下|记下来)这(?:个|项)(?:上限|预算)(?:吧)?",
        text,
    ):
        return "月租上限" + match["n"]
    if match := re.fullmatch(
        rf"{_FUTURE}(?:每次|每回)?{_POLITE}(?:记住|记下|记下来)[，,]?我"
        rf"(?:(?:最高|最多)(?:能|可以)?(?:承受|接受|承担)的{_RENT}|"
        rf"(?:能|可以)?(?:承受|接受|承担)的最高{_RENT})"
        rf"(?:为|是)?(?P<n>{_AMOUNT})",
        text,
    ):
        return "月租上限" + match["n"]
    # Prefix and suffix commands share the same grammar for the value.
    before = re.fullmatch(
        rf"{_POLITE}(?:记下|记住|记下来)(?P<value>[^，,]+)[，,]"
        r"(?:下次|下回|以后|今后)也(?:要|请)?(?:考虑到|考虑|按这个找|按这个来)",
        text,
    )
    wrapped = re.fullmatch(
        rf"{_POLITE}把(?P<value>[^，,]+?)(?:这点|这项|这一点|这件事)?{_SAVE_AS}(?:吧)?",
        text,
    )
    ending = re.fullmatch(
        rf"(?P<value>[^，,]+)[，,](?:这点|这一点|这项|这个要求)?{_POLITE}{_SAVE_AS}(?:吧)?",
        text,
    )
    pointed = re.fullmatch(
        rf"(?P<value>[^，,]+)[，,]{_POLITE}把这(?:个|项)(?:租房|找房)?偏好"
        r"(?:记下来|记下|记住)(?:吧)?",
        text,
    )
    request = before or wrapped or ending or pointed
    if not request:
        return None
    clause = request["value"]
    if pointed and not re.search(_FUTURE, clause):
        return None
    if match := re.fullmatch(
        rf"(?:我)?希望{_FUTURE}(?:我)?(?:找|租|选)(?:到)?的(?:房子|房源)(?P<item>{_RANKABLE})",
        clause,
    ):
        return "优先" + match["item"]
    match = re.fullmatch(
        rf"(?:我{_FUTURE}|{_FUTURE}我?|我)?(?:每次|每回)?"
        r"(?:(?:看房|找房|租房)(?:的时候|时)?)?(?:都)?"
        r"(?P<strength>只接受|必须|一定要|需要|要求|只要|"
        r"优先考虑|优先|倾向于|倾向|偏好|偏爱|喜欢|想要|想|最好|希望)"
        rf"(?P<item>{_SINGLE})(?:的|房|房子|的房子)?",
        clause,
    )
    if not match:
        return None
    item, strength = match["item"], match["strength"]
    required = strength in {"只接受", "必须", "一定要", "需要", "要求", "只要"}
    if item == "安静" and required:
        return None  # A hard noise threshold cannot be verified by the catalog.
    if re.fullmatch(_RANKABLE, item):
        return ("必须" if required else "优先") + item
    return item


def scoped_consent(text: str) -> str | None:
    compact = re.sub(r"\s+", "", text)
    return _future_consent(compact) or _scoped_consent(compact)


_COMMAND_PREFIX = (
    r"(?:麻烦|(?:以后|今后)(?:(?:找房|租房)(?:的时候|时)?)?|请一直|请|帮忙|帮我长期|帮我|你要)*"
)

_DIRECT = re.compile(
    rf"^{_COMMAND_PREFIX}"
    r"记住[，,]?(?P<clause>.+)"
)
_PLACE = "(?:" + "|".join(re.escape(a) for a in AREAS) + ")区?"
_DIRECT_ITEM = re.compile(
    rf"(?:我(?:的)?|以后我|今后我)?(?:{_FUTURE})?(?:每次|每回)?"
    r"(?:(?:租房|找房|看房)(?:时|的时候)?)?(?:都)?"
    r"(?:也)?(?:是)?(?P<strength>只想租|只想|只找|只接受|只要|想租|想要|想|找|租|要|需要|要求|必须要?|一定要|最喜欢|喜欢|偏爱|优先考虑|优先|偏好|最好|希望)?"
    rf"(?:(?P<rent>(?:月租预算|预算|月租|房租|租金)(?:上限)?(?:是|为|不超过|最多)?{_AMOUNT})"
    rf"|(?P<mode>整租|合租|分间)|(?P<district>{_PLACE})|(?P<quiet>安静|清静)"
    rf"|(?P<amenity>{_RANKABLE}))(?:的房子|的房源|的|房|优先|是我(?:租房|找房)?的要求)?"
)


_RANKING_VERBS = {"喜欢", "最喜欢", "偏爱", "优先考虑", "优先", "偏好", "最好", "希望"}


def _direct_values(clause: str) -> dict[str, bool] | None:
    """Validate the entire grant, binding each amenity to its own strength.

    Explicit conjunctions may share one modifier, as in "偏好独卫和能养猫".
    A conflicting suffix or repeated field invalidates the whole request.
    """
    seen = set()
    amenities = {}
    shared: bool | None = None
    for part in re.split(r"([，,、]|以及|和)", clause.rstrip("。！!")):
        if part in {"，", ","}:
            shared = None
            continue
        if part in {"、", "以及", "和"}:
            continue
        if not (match := _DIRECT_ITEM.fullmatch(part)):
            return None
        key = match.lastgroup
        if key == "amenity":
            key = "cat" if "猫" in match["amenity"] else "bathroom"
            strength = match["strength"]
            rank = strength in _RANKING_VERBS if strength else None
            if part.endswith(("优先", "的要求")):
                suffix = part.endswith("优先")
                if rank is not None and suffix != rank:
                    return None
                rank = suffix
            if rank is None and shared is not None:
                rank = shared
            shared = rank
            amenities[key] = bool(rank)
        else:
            shared = None
        if key in seen:
            return None
        seen.add(key)
    return amenities


def save_request(text: str) -> bool:
    """An affirmative imperative may introduce the value or end the command."""
    if re.search(
        r"(?:临时|仅作|这一次|这一回|这次|本次|这回|本轮|这轮|说说|玩笑|还是|或者|还没想好|待定)"
        r"|(?:朋友|家人|亲戚|同事|同学|舍友|男友|女友|丈夫|妻子|爱人|妹妹|弟弟|哥哥|姐姐|父母|妈妈|爸爸|别人|他|她)"
        r"|(?:不|别|不用|不要|无需)(?:再|帮我)?(?:记下|记录|写入|写进|存为)"
        r"|[“”‘’\"「」『』]|记住(?:了|过|吗)|(?:不|别|不用|无需|不要)(?:再|帮我)?(?:保存|存下|存|记录|记住)"
        r"|(?:仅|只)(?:限|对|在|是)?(?:这|本)(?:次|回|一轮|轮)|例如|比如|假设|如果|举例|例子|例句|示例|他说|她说|说过|之前说|曾经|以前|上次"
        r"|(?:同事|室友|同学|朋友|我爸|我妈|家人|房东|别人)(?:说|偏好|喜欢|希望|打算|倾向|想|需要|要)",
        text,
    ):
        return False
    # Keep trailing consent narrower than a free-form sentence so a quoted
    # preference, a description or a second person's words cannot authorize it.
    value = (
        r"(?:安静(?:优先)?|优先安静|整租|合租|分间|独卫|独立卫生间|可养猫|"
        r"(?:月租|预算|租金|房租)(?:上限)?(?:为|是|不超过)?[0-9零一二两三四五六七八九十百千万]{2,9}(?:元|块)?)"
    )
    return bool(
        _DIRECT.fullmatch(text)
        or re.fullmatch(
            _COMMAND_PREFIX
            + rf"把(?:我的)?{value}(?:作为|当作|设为)(?:我的)?(?:长期|默认)偏好记住[。！!]*",
            text,
        )
        or re.fullmatch(
            rf"(?:以后|今后)(?:找房|租房)?默认{value}[，,](?:请|帮忙|帮我)?记住[。！!]*", text
        )
    )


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
                "（优先，不作硬性筛选）"
                if item.get("preferred")
                else "（是）"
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
    # A narrow imperative with an explicit value may put 记住 after
    # the preference. Never infer consent from a quote or a past statement.
    named = re.fullmatch(
        r"(?:麻烦|请|帮我|请帮我|以后)*把(?:我的)?(?:月租|房租|租金|预算)(?:上限)?(?:长期)?记住[，,。 ]*(?:(?:月租|房租|租金|预算)(?:上限)?)?(?:为|是|设为|不超过)?[0-9零一二两三四五六七八九十百千万]{2,9}(?:元|块)?[。！! ]*",
        text,
    )
    compact = re.sub(r"\s+", "", text)
    scoped = scoped_consent(compact)
    if named or scoped or save_request(compact):
        if question:
            return {
                "action": "memory",
                "answer": "没有修改长期偏好。需要保存时请明确说「请记住我喜欢安静」。",
            }
        amenities = {}
        if not scoped and (direct := _DIRECT.fullmatch(compact)):
            amenities = _direct_values(direct["clause"])
            if amenities is None:
                return {
                    "action": "memory",
                    "answer": "这次没有保存。请为自己说明要长期使用的条件，每项只给一个值。例如「请记住我喜欢安静，月租上限3200元」。",
                }
        patch = Filters.model_validate(local_changes(scoped or text)).model_dump(exclude_unset=True)
        preferred = []
        for key, rank in amenities.items():
            # A second amenity may have a different modifier. Do not let
            # the general search parser transfer it to the previous field.
            patch.pop("preferCat" if key == "cat" else "preferBath", None)
            patch[key] = True
            if rank:
                preferred.append(key)
        if scoped and scoped.startswith("优先"):
            for attr, key in (("preferCat", "cat"), ("preferBath", "bathroom")):
                if patch.pop(attr, False):
                    preferred.append(key)
                    patch[key] = True
        if patch.get("preferCat") or patch.get("preferBath"):
            return {
                "action": "memory",
                "answer": "这次没有保存。请在长期偏好中选择「优先」或「必须」，也可以明确说「我租房优先考虑独卫，请保存为长期偏好」。",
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
            **({"preferred": preferred} if preferred else {}),
            "answer": "已记住"
            + "、".join(
                ("优先考虑" if k in preferred else "必须" if k in {"cat", "bathroom"} and v else "")
                + KEYS[k]
                + ("（不作硬性筛选）" if k in preferred else "")
                for k, v in values.items()
            )
            + "。新对话会自动使用，本次筛选保持不变。可以在长期偏好中修改或删除。",
        }
    return None


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0, strict=True)


class Preference(Version):
    value: str | bool | int
    preferred: bool = Field(False, strict=True, description="仅允许养猫和独卫设为排序偏好。")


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
            if body.preferred and (key not in {"cat", "bathroom"} or body.value is not True):
                raise ValueError
            if key in {"cat", "bathroom", "quiet"} and type(body.value) is not bool:
                raise ValueError
            if key == "budget" and type(body.value) is not int:
                raise ValueError
            value = Filters.model_validate({key: body.value}).model_dump()[key]
            if key == "district" and not re.fullmatch(r"[\u4e00-\u9fff]{1,8}[区县]", value):
                raise ValueError
        except (ValueError, TypeError):
            raise HTTPException(422, "请检查偏好值与单位。") from None
        with store.transaction() as db:
            user = identity(db, ra_device, sessionId)
            preferred = body.preferred
            if (
                key in {"cat", "bathroom"}
                and value is True
                and "preferred" not in body.model_fields_set
            ):
                # An older editor echoing "yes" cannot silently turn priority into exclusion.
                preferred = store.preferences(db, user).get(key, {}).get("preferred", False)
            return store.put_preference(db, user, key, value, body.version, preferred=preferred)

    @app.delete(
        prefix + "/preferences/{key}", responses=contracts.responses(contracts.PreferenceValue)
    )
    def delete(
        key: PreferenceKey, sessionId: str, body: Version, ra_device: str = Depends(request_owner)
    ):
        with store.transaction() as db:
            user = identity(db, ra_device, sessionId)
            return store.delete_preference(db, user, key, body.version)
