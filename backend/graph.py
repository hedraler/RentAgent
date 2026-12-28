"""One bounded Agent. State contains structured facts; services live outside the graph."""

from __future__ import annotations

import re
import time
import unicodedata
from contextvars import ContextVar
from datetime import datetime
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import rental_fields, route_provider
from .cache import TransientCache
from .catalog import SHANGHAI, UNITS, read_tool
from .constraints import ClarificationRequired, layout_counts
from .contracts import InventoryFilters
from .enjoy import live, region_changes
from .facility_facts import facility_fact
from .memory import memory_action
from .messages import yuan
from .parse import Filters, extract, redacted
from .proof_mode import references_active
from .retrieval import Retriever, is_rule_query
from .retrieval.platform import PlatformRetriever
from .search_policy import (
    inventory_bounds,
    outside_city,
    require_inventory_evidence,
    tour_with_filters,
)
from .telemetry import current_run, issue
from .tools import execute

retriever: ContextVar[Retriever | PlatformRetriever] = ContextVar("retriever")
cache: ContextVar[TransientCache] = ContextVar("cache")


class Turn(TypedDict, total=False):
    text: str
    filters: dict
    displayed: list[dict]
    seen_ids: list[str]
    comparison: list[dict]
    explained: dict
    explicit_selection: bool
    protected_search: bool
    route_memo: dict
    parser: str
    units: list[dict]
    note: str
    answer: str
    action: str
    context: dict
    preferences: dict
    remember: dict
    preferred: list[str]
    forget: list[str]
    citations: list[dict]
    plan: list[str]
    candidates: list[str]
    remaining: list[str]
    proofs: dict
    reviewed_catalog: bool
    cloud_ranked: bool
    verified: list[dict]
    target: str
    booking_status: str
    replan: bool
    partial: bool
    limited_empty: bool
    clarify: bool
    query: str
    route_cache_key: str


def empty_view() -> dict:
    return {
        "filters": Filters().model_dump(),
        "units": [],
        "messages": [],
        "version": 0,
        "listVersion": 0,
        "draft": None,
        "booking": None,
        "parser": "local",
    }


HISTORICAL_BATCH = re.compile(
    r"(?:上|前)(?:一|个|一个|那一|那)?(?:批|组|页|份列表|列表)|"
    r"(?:上次|之前|刚才|最早)(?:的|那|那一|的那一)?(?:批|组|页|列表)|旧列表"
)
OLD_LIST = re.compile(r"原来|上次|之前|上[一个]*版|上一轮|刚开始|" + HISTORICAL_BATCH.pattern)


def booking_unit_ids(text: str) -> set[str]:
    """Keep off-screen references too, so a conflicting ordinal cannot replace them."""
    requested = set(re.findall(r"U\d+", text.upper()))
    if live.get():
        return requested
    requested.update(uid for uid, u in UNITS.items() if u["name"].split(" · ")[-1] in text)
    return requested


def named_references(text: str, visible: list[dict]) -> tuple[set[str], str]:
    """Match the longest displayed names first, retaining ties for clarification."""
    if not live.get() or not visible:
        return set(), text
    aliases: dict[str, set[str]] = {}
    for item in visible:
        name = re.sub(r"[\s·]+", "", item["name"])
        community, _, room = item["name"].partition(" · ")
        labels = [name, community]
        if item["rentalMode"] == "ROOM":
            labels.extend([room, community + "的" + room])
        for label in labels:
            key = re.sub(r"[\s·]+", "", label)
            if len(key) >= 2:
                aliases.setdefault(key, set()).add(item["unitId"])
    if not aliases:
        return set(), text
    pattern = "|".join(map(re.escape, sorted(aliases, key=len, reverse=True)))
    matched = set()

    def consume(match):
        matched.update(aliases[match[0]])
        return " "

    remaining = re.sub(pattern, consume, re.sub(r"[\s·]+", "", text))
    return matched, remaining


def tour_target(state: Turn) -> Turn:
    """Only choose an ID or request clarification. No model may mutate a booking."""
    question, visible = state["text"], state["displayed"]
    _, remainder = named_references(question, visible)
    if tour_with_filters(remainder):
        return {
            "action": "guidance",
            "answer": "请先单独发送新的筛选条件，列表更新后再选择要约看的房源。"
            "本次没有更改条件或提交申请。",
            "clarify": True,
        }
    try:
        requested = _unit_references(state, compare=False) or set()
    except ValueError as exc:
        return {"action": "guidance", "answer": str(exc), "clarify": True}
    if len(requested) > 1:
        return {
            "action": "guidance",
            "answer": "你提到了不同的房源，请明确要约看哪一套。",
            "clarify": True,
        }
    if not live.get() and requested and not visible and re.search(r"U\d+", question.upper()):
        return {"action": "search_slots", "target": next(iter(requested))}
    target = next((u for u in visible if u["unitId"] in requested), None)
    if not requested and len(visible) == 1 and state.get("explicit_selection"):
        target = visible[0]
    if not target:
        return {
            "action": "guidance",
            "answer": "请说明当前列表中的房源名称或序号，也可以点击对应的「预约看房」。",
            "clarify": True,
        }
    return {
        "action": "slots/" + target["unitId"],
        "answer": (
            f"想什么时候看{target['name']}？请选一个方便的时间，提交后还需房东确认。"
            if live.get()
            else f"已打开{target['name']}的可选时段。请选时间并核对确认卡，尚未提交申请。"
        ),
    }


def comparison_facts(unit: dict, text: str) -> str:
    """Answer attribute questions from the displayed snapshot, including unknowns."""
    facts = []
    if re.search("猫|宠物", text):
        facts.append(
            {"CAT_ALLOWED": "允许养猫", "NO_PETS": "禁止养宠物", "NO_CATS": "禁止养猫"}.get(
                unit.get("petPolicy"), "宠物政策未知，无法确认能否养猫"
            )
        )
    if re.search("独卫|卫生间|卫浴", text):
        bath = unit.get("bath")
        facts.append("有独卫" if bath is True else "无独卫" if bath is False else "独卫情况未知")
    if re.search("户型|几室|几厅|卧室数", text):
        facts.append(unit.get("layout") or "户型未知")
    if re.search("面积|多大|几平|平方", text):
        facts.append(f"面积 {unit['area']:g} 平方米" if unit.get("area") else "面积未知")
    if "朝向" in text or re.search("朝[东西南北]", text):
        facts.append("朝" + unit["facing"] if unit.get("facing") else "朝向未知")
    if "阳台" in text:
        facts.append("资料明确标注阳台" if balcony_evidence(unit) else "缺少阳台证据")
    if live.get() and re.search("安静|隔音|噪音|噪声", text):
        facts.append(
            "房源描述提到了较安静的环境，未实测噪声"
            if quiet_evidence(unit)
            else "没有可靠的安静或隔音信息，建议看房时再确认"
        )
    if re.search("通勤|分钟|路上", text):
        minutes = unit.get("minutes")
        facts.append(
            ("高德估算通勤" if unit["route"]["source"].startswith("高德") else "模拟通勤")
            + f" {minutes} 分钟"
            if type(minutes) is int and unit.get("route")
            else "通勤时间未知"
        )
    return "，".join(facts) + "。" if facts else ""


def compare_answer(units: list[dict], text: str = "") -> str:
    if len(units) < 2:
        return "当前不足两套，无法对比。"
    first, second = units[:2]
    if live.get():
        facts = [
            f"{u['name']}：{comparison_facts(u, text)}"
            for u in units[:2]
            if comparison_facts(u, text)
        ]
        qualifier = "间" if all(u["rentalMode"] == "ROOM" for u in units) else "套"
        return (
            " ".join(facts)
            or f"这两{qualifier}的租金和可租状态都已核对。可以先看月租和面积的差别。"
        )
    diff = abs(first["monthlyRentFen"] - second["monthlyRentFen"]) / 100
    lower = min((first, second), key=lambda u: u["monthlyRentFen"])
    price = f"{lower['name']}每月少 {diff:g} 元。" if diff else "两套月租相同。"
    facts = " ".join(
        f"{u['name']}（{u['unitId']}）{comparison_facts(u, text)}资料写明「{u['publicDescription']}」"
        for u in units[:2]
    )
    return f"{price}{facts} 安静程度未经实测。"


COMPARE = re.compile(
    r"比较(?!安静|便宜|清静|宽敞|近|远)|对比|有什么区别|哪(?:一|1)?(?:套|间|个(?=房源|有|能|可以|更|允许|通勤))"
)


def comparison_changes_search(text: str) -> bool:
    """Only a separate search instruction may change filters during a comparison."""
    if not COMPARE.search(text):
        return False
    text = re.sub(r"U\d+", "", text, flags=re.I)
    if re.search(
        r"重新找|重置|全部房源|清空条件|改[成为到]|调[到整]|放宽|取消限制|只看|筛选|排序",
        text,
    ):
        return True
    # A criterion preceding the comparison can start a new search. A question
    # about an existing pair ("哪套通勤在35分钟内") must not become a filter.
    prefix = COMPARE.split(text, maxsplit=1)[0]
    return bool(
        re.search(
            r"预算|上限|下限|以内|不超|找房|帮我找|推荐|\d{3,}|滨江|西湖|只要|必须|优先|喜欢|偏好",
            prefix,
        )
        or re.search(r"(?:安静|便宜|独卫|养猫|整租|合租|分钟)[，,。；;]", prefix)
    )


def attribute_question(text: str) -> bool:
    """Keep listing attribute questions separate from new filters."""
    return bool(
        re.search(
            r"猫|宠物|独卫|卫生间|卫浴|通勤|分钟|租金|月租|安静|阳台|户型|几室|几厅|面积|多大|几平|平方|朝向|朝[东西南北]",
            text,
        )
        and re.search(r"吗|呢|能不能|有没有|是否|多少|多久|几分钟|[？?]", text)
    )


ORDINAL = re.compile(
    r"(倒数)?第([一二三四五六七八九十\d]+)(?=套|间|个(?!周|月|小时|工作日|时段|星期)|和|与|及|、|，|,|$)"
)
LAST_UNIT = re.compile(r"(?:最后|末尾)(?:的)?(?:那|这)?[一1]?(?:套|间|个(?!周|月|时段|星期))")
LAST_PAIR = re.compile(r"(?:最后|后)[两二2](?:套|间|个(?!周|月|时段|星期))")
FIRST_PAIR = re.compile(
    r"(?:最?前面?的?|头|最先的?)[两二2](?:套|间|个(?!周|月|时段|星期|工作日|小时|站|车站|地铁站|换乘))"
)

# 两类省略表达。无“第”时必须有“两套”等标记，以免把金额、日期、户型识别成卡片。
SPOKEN_PAIR = re.compile(
    r"(?<!倒数)第([一二三四五六七八九1-9])(?:和|与|及|、|,|，)([一二三四五六七八九1-9])(?=套|间|个房源)"
    r"|(?<![第零一二三四五六七八九十\d])([一二三四五六七八九1-9])(?:和|与|及|、|,|，)?([一二三四五六七八九1-9])(?=两(?:套|间|个房源))"
)


def requires_list_version(text: str) -> bool:
    """Every position resolved against an old screen needs its version."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    if (
        SPOKEN_PAIR.search(text)
        or ORDINAL.search(text)
        or LAST_UNIT.search(text)
        or LAST_PAIR.search(text)
    ):
        return True
    if FIRST_PAIR.search(text):
        # "Search again and compare the top two" refers to a future result.
        return not comparison_changes_search(text) or bool(booking_unit_ids(text))
    return bool(re.search(r"[这那](?:[两二2])?(?:套|间|个房源)", text))


def _unit_references(state: Turn, *, compare: bool) -> set[str] | None:
    """Resolve positions against the displayed order, never against hidden search hits."""
    text, visible = state["text"], state["displayed"]
    if OLD_LIST.search(text):
        raise ValueError("之前的展示顺序可能已有变化，请在当前列表中按名称选择。")
    if re.search(
        r"前后|左边|右边|上面|下面|中间|(?:前|后|另)[一1]?(?:套|间|个)",
        text.replace("最后", ""),
    ):
        raise ValueError("请按当前展示的名称或序号指定房源。")
    requested = booking_unit_ids(text)
    named, text = named_references(text, visible)
    requested.update(named)
    positions = ORDINAL.findall(text)
    for pair in SPOKEN_PAIR.finditer(text):
        positions.extend(("", n) for n in pair.groups() if n)
    if LAST_UNIT.search(text):
        positions.append(("倒数", "一"))
    if LAST_PAIR.search(text):
        positions.extend([("倒数", "二"), ("倒数", "一")])
    if FIRST_PAIR.search(text):
        if compare and not requested and not positions:
            # A combined search must choose the first two *after* verification and sorting.
            return None
        positions.extend([("", "一"), ("", "二")])
    for reverse, number in positions:
        if number not in ("一", "二", "三", "1", "2", "3"):
            raise ValueError("当前展示中没有这个序号，请按名称重新选择。")
        index = "一二三123".index(number) % 3
        if index >= len(visible):
            raise ValueError("当前展示中没有这个序号，请按名称重新选择。")
        requested.add(visible[-index - 1 if reverse else index]["unitId"])
    return requested


def resolve_units(state: Turn, *, compare: bool) -> list[dict] | None:
    text, visible = state["text"], state["displayed"]
    requested = _unit_references(state, compare=compare)
    if requested is None:
        return None
    if not requested:
        if compare:
            if re.search("这[两二2]|那[两二2]", text) or len(visible) > 2:
                if len(visible) != 2:
                    raise ValueError("请勾选两套房源，或告诉我要比较的名称或序号。")
                return visible
            return None
        if len(visible) > 1:
            selected = state.get("context", {}).get("selectedUnitId")
            if not selected or not re.search("这套|这个|这间|那套|那间", text):
                raise ValueError("请说明要解释的房源名称或序号。")
            requested.add(selected)
        else:
            return visible[:1]
    units = [u for u in visible if u["unitId"] in requested]
    if len(units) != len(requested):
        raise ValueError("当前展示中没有指定房源，请按名称重新选择。")
    if len(units) != (2 if compare else 1):
        raise ValueError("请明确要对比的两套房源。" if compare else "请明确要解释的一套房源。")
    return units


def _withdrawal_intent(text: str) -> str | None:
    """Route commands and negations before they can be treated as requests for slots."""
    compact = re.sub(r"\s+", "", text)
    if not re.search("预约|约看|看房|申请|帮我约", compact):
        return None
    if re.search(r"(?:不要|别|不想|不用|暂不|先不).{0,8}(?:预约|约看|看房|帮我约)", compact):
        return "guidance"
    if not re.search("撤回|取消|撤销", compact):
        return None
    if re.search(
        r"(能|可以|允许|如何|怎么|怎样|可否).{0,8}(撤回|取消|撤销)|可以吗|允许吗|规则|退款|条款",
        compact,
    ):
        return "rules"
    if re.search(r"(撤回|取消|撤销)(了吗|了没|成功|了[？?])|是否已?(撤回|取消|撤销)", compact):
        return "status"
    return "guidance"


def is_booking_status(text: str) -> bool:
    if withdrawal := _withdrawal_intent(text):
        return withdrawal == "status"
    if re.search(r"规则|退款|条款", text):
        return False
    return bool(
        re.search(
            r"我的(申请|预约|看房)|我(约上了吗|约好了吗)|刚才(提交|预约).{0,4}(成功|状态)"
            r"|(查|我的).{0,16}(预约|申请)([？?。]|$)|房东.{0,4}(同意|接受|确认)了吗"
            r"|(预约|申请|看房|约看).{0,10}(状态|进度|结果|提交了吗|成功了吗|怎么样了|是否成功)",
            re.sub(r"\s+", "", text),
        )
    )


def preserve_search(state: Turn) -> Turn | None:
    """A legacy turn must not start discovery for new-graph conditions it cannot carry."""
    if state.get("protected_search") and not re.search(
        "重新找|重置|清空条件|全部房源", state["text"]
    ):
        return {
            "action": "guidance",
            "clarify": True,
            "plan": ["保留已有条件"],
            "answer": "当前为基础找房模式，无法沿用之前的偏好或通勤条件。原列表已保留，可继续查看卡片，或说「重新找」并给出新的筛选条件。",
        }
    return None


async def interpret(state: Turn) -> Turn:
    text = state["text"]
    platform = live.get()
    if platform and re.fullmatch(
        r"(?:请|帮我)?(?:换一?批|下一批|再看(?:看|几套|几间|三套|三间)|还有(?:别的|其他的|更多)(?:房源)?吗)[。？！?!]*",
        re.sub(r"\s+", "", text),
    ):
        if not state.get("seen_ids"):
            return {
                "action": "guidance",
                "answer": "先告诉我想住的区域、租法或预算，我来找合适的房源。",
            }
        return {"action": "search_more", "filters": state["filters"]}
    if re.fullmatch(r"(?:你好|您好|嗨|早上好|下午好|晚上好|hello|hi)[，。！!？?~]*", text, re.I):
        return {
            "action": "guidance",
            "answer": "你好！想在哪个区域住？告诉我每月预算、整租还是分间，我来帮你找。",
        }
    withdrawal = _withdrawal_intent(text)
    if withdrawal == "rules":
        return {"action": "rules"}
    if withdrawal == "guidance":
        return {
            "action": "guidance",
            "answer": (
                "未更改预约。请在「我的订单」找到对应的看房申请，核对状态后操作。"
                if platform
                else "未更改预约或草稿。如需撤回，请在看房日历中选择待房东确认的模拟申请，再次确认撤回。"
            ),
        }
    if is_booking_status(text):
        return {
            "action": "status",
            "answer": state.get("booking_status") or "当前会话没有已提交的申请。",
        }
    try:
        if memory := memory_action(text, state.get("preferences", {})):
            return memory
    except ValueError:
        return {"action": "guidance", "answer": "偏好值超出可保存范围，请检查后重试。"}
    question = attribute_question(text)
    compare = bool(
        COMPARE.search(text) or (question and re.search(r"[这那前后][两二2](?:套|间|个)", text))
    )
    named, remainder = named_references(text, state.get("displayed", []))
    check_unit = question and bool(
        re.search(r"第|最后|这套|那套|这间|那间", text) or booking_unit_ids(text) or named
    )
    # “宠物政策” alone is a rule topic. With a card reference it can be a
    # question about the listing; keep explicit platform rules and IDs intact.
    rule_text = (
        re.sub("宠物政策|养猫政策", "", text)
        if check_unit or (compare and state.get("displayed"))
        else text
    )
    if (
        re.search(
            "规则|条款|预约款|预约费|退款|退钱|撤回|取消预约|临时有事|支付|待确认是什么意思|约上了吗|能取消|取消吗",
            rule_text,
        )
        if platform
        else is_rule_query(rule_text)
    ):
        return {"action": "rules"}
    if not platform and outside_city(text):
        return {
            "action": "guidance",
            "answer": "这里仅有杭州的模拟房源，暂时不能核验其他城市。请明确是否要看杭州。",
            "clarify": True,
        }
    if re.search("分贝|实测噪音|实测噪声", text):
        return {
            "action": "guidance",
            "answer": ("公开" if platform else "模拟")
            + "资料没有实测分贝，无法按这个硬条件核验。是否改用朝向内院和远离主路作为偏好？",
            "clarify": True,
        }
    if platform and re.search(r"(?:约|看房).{0,5}(?:费用|收费|多少钱|怎么付|要钱|免费)", text):
        return {"action": "rules"}
    if re.search("预约|约看|看房|帮我约|直接下单|约一下|约第二|约第一", text):
        return tour_target(state)
    position = bool(ORDINAL.search(text) or LAST_UNIT.search(text)) and not re.search(
        "重新找|预算|调到|降到|改成|换成|筛选", text
    )
    explain = not compare and (
        re.search("为什么|推荐理由|依据|解释", text) or check_unit or position
    )
    units = None
    if compare or explain:
        try:
            units = resolve_units(state, compare=compare)
        except ValueError as exc:
            return {"action": "guidance", "answer": str(exc), "clarify": True}
    if compare and not comparison_changes_search(remainder):
        units = units or state["displayed"][:2]
        return {"action": "compare", "answer": compare_answer(units, text), "comparison": units}
    if explain:
        if not units:
            return {"action": "guidance", "answer": "当前展示中没有这套，请按名称重新选择。"}
        lead = units[0]
        if platform:
            facts = comparison_facts(lead, remainder)
            rent = yuan(lead["monthlyRentFen"])
            if not facts:
                facts = f"位于{lead['city']}{lead['district']}，面积 {lead['area']:g} ㎡。"
                description = lead.get("publicDescription", "").strip()
                if description:
                    sentences = re.split(r"(?<=[。！？])", description)
                    detail = "".join(sentences[:2]).strip()
                    if 0 < len(detail) <= 130:
                        facts += f"房源介绍写道「{detail.rstrip('。')}」。"
            return {
                "action": "explain",
                "explained": lead,
                "answer": f"{lead['name']}，月租 {rent} 元。{facts}",
            }
        return {
            "action": "explain",
            "answer": f"{lead['name']}月租 {lead['monthlyRentFen'] / 100:g} 元。"
            f"{comparison_facts(lead, text)}"
            f"模拟资料（{lead['sourceRef']}）写明「{lead['publicDescription']}」安静程度未做实测，建议看房时再确认。",
        }
    if keep := preserve_search(state):
        return keep
    try:
        reset = bool(re.search("重新找|重置|清空条件|全部房源", text))
        require_inventory_evidence(text)
        changes, parser = await extract(text, {} if reset else state.get("context"))
        if parser == "fallback":
            issue("local_parser")
        changes = inventory_bounds(text, changes)
        if platform:
            changes.update(
                region_changes(
                    text,
                    await platform.current_regions(
                        text, await retriever.get().regions_for(platform), changes
                    )
                    if platform.delegated
                    else await platform.inventory(),
                    changes,
                    {} if reset else state["filters"],
                )
            )
        initial = Filters().model_dump() if reset else state["filters"]
        filters = (InventoryFilters if platform else Filters).model_validate({**initial, **changes})
        if (
            filters.minimum is not None
            and filters.budget is not None
            and (
                filters.minimum > filters.budget
                or (
                    filters.minimum == filters.budget
                    and (filters.minimumExclusive or filters.budgetExclusive)
                )
            )
        ):
            return {
                "action": "guidance",
                "answer": "租金上下限没有重叠，请重新给一个区间。",
                "clarify": True,
            }
        if filters.minArea and filters.maxArea and filters.minArea > filters.maxArea:
            raise ClarificationRequired("面积下限超过了上限，请重新给一个区间。")
    except ClarificationRequired as exc:
        return {"action": "guidance", "answer": str(exc), "clarify": True}
    except (ValueError, OverflowError):
        return {
            "action": "guidance",
            "answer": "请检查月租与通勤时间，例如「3200 元以内，通勤 35 分钟」。",
            "clarify": True,
        }
    if not changes and not re.search(
        "找房|房源|杭州|推荐|重置|清空条件|重新找|采光|朝南|阳台|绿地|重试", text
    ):
        return {
            "action": "guidance",
            "answer": "这句话里没有识别出可筛选的条件。可以试试「滨江整租，3200 以内」。",
            "parser": parser,
            "clarify": True,
        }
    f = filters.model_dump()
    previous = (
        state.get("route_memo", {})
        if all(f[k] == state["filters"].get(k) for k in ("station", "condition", "commuteMode"))
        else {}
    )
    return {
        "filters": f,
        "parser": parser,
        "route_memo": previous,
        "action": "search_compare" if compare else "search",
        "comparison": units or [],
    }


def plan(state: Turn) -> Turn:
    action = state["action"]
    if action == "rules":
        steps = ["检索生效条款", "核对适用范围与出处"]
    elif action.startswith("search"):
        # Covers early search_more / direct node entry as well.
        if keep := preserve_search(state):
            return keep
        f = InventoryFilters(**state["filters"])
        if (f.minutes or f.order == "route") and not f.station:
            return {
                "plan": ["补充通勤终点"],
                "units": [],
                "clarify": True,
                "answer": "想通勤到哪里？请告诉我终点和到达时刻，例如「江陵路地铁站，工作日早上九点前到」。",
            }
        steps = ["按硬条件筛选", "检索出租单元", "核验租金与可租性"]
        if f.station:
            if run := current_run.get():
                run.route_plan = (f.station, f.condition, f.commuteMode)
            steps.append("只补查缺少的路线")
        if action == "search_compare":
            steps.append("复核指定对比房源" if state.get("comparison") else "对比前两套")
        else:
            steps.append("列出证据与取舍")
    else:
        steps = [
            {
                "memory": "处理本人偏好",
                "explain": "核对公开资料",
                "compare": "核对已展示单元",
                "status": "核对申请记录",
            }.get(action, "定位当前单元" if action.startswith("slots/") else "确认需求")
        ]
    return {"plan": steps}


async def rules(state: Turn) -> Turn:
    query = redacted(state["text"])
    if platform := live.get():
        return await platform.rule(query)
    if _withdrawal_intent(query) == "rules" and not is_rule_query(query):
        query += " 取消预约"
    hit = await retriever.get().rule(query)
    current_run.get().index(hit["trace"])
    if not (rule := hit["rule"]):
        return {"answer": "没有找到适用的有效条款，暂时无法核实。请向平台确认。", "citations": []}
    return {
        "answer": f"模拟规则 {rule['id']} v{rule['version']} · {rule['text']} 这里只提供说明，未更改预约。",
        "citations": [{k: v for k, v in rule.items() if k != "topics"}],
    }


def quiet_evidence(u: dict) -> bool:
    return facility_fact(u, "安静").state == "listed"


def quiet_preference(u: dict) -> bool:
    # Keep the standalone demo's soft location clues out of hard filters and evidence.
    if references_active() or live.get():
        return quiet_evidence(u)
    return bool(re.search("内院|安静|远离主路|不临街", u.get("publicDescription", "")))


def balcony_evidence(u: dict) -> bool:
    return facility_fact(u, "阳台").state == "listed"


def matches(u: dict, f: Filters) -> bool:
    rooms, halls = (
        rental_fields.counts(u)
        if references_active() or u.get("attributes") is not None
        else layout_counts(u.get("layout", ""))
    )
    return (
        u.get("availability") == "AVAILABLE"
        and (
            (not f.city or u.get("city", "").removesuffix("市") == f.city.removesuffix("市"))
            if live.get()
            else u.get("city") == "杭州市"
        )
        and (not f.district or u["district"] == f.district)
        and (not f.mode or u["rentalMode"] == f.mode)
        and (f.budget is None or u["monthlyRentFen"] <= f.budget * 100 - int(f.budgetExclusive))
        and (f.minimum is None or u["monthlyRentFen"] >= f.minimum * 100 + int(f.minimumExclusive))
        and (f.rooms is None or f.rooms == rooms)
        and (f.halls is None or f.halls == halls)
        and (f.facing is None or f.facing == u.get("facing"))
        and (f.minArea is None or u.get("area", 0) >= f.minArea)
        and (f.maxArea is None or 0 < u.get("area", 0) <= f.maxArea)
        and (not f.balcony or balcony_evidence(u))
        and (not f.cat or rental_fields.pet_policy(u) == "CAT_ALLOWED")
        and (not f.quietRequired or quiet_evidence(u))
        and (not f.bathroom or u["bath"] is True)
    )


async def retrieve(state: Turn, *, priority=None) -> Turn:
    f = InventoryFilters(**state["filters"])
    platform = live.get()
    skip = set(state.get("seen_ids", [])) if state["action"] == "search_more" else set()
    run = current_run.get()
    if platform and (platform.delegated or references_active()):
        cloud_ranked = False
        if platform.delegated:
            cloud_ranked = getattr(retriever.get(), "cloud_only", False) is True
            match = matches
            if cloud_ranked:
                from .agents.interests import Interests

                interests = Interests.load(state.get("interests"))

                def match(row, request):
                    return matches(row, request) and interests.accepts(row)

            result = await retriever.get().candidates(
                platform,
                state.get("descriptors", ()),
                f,
                skip,
                state.get("target"),
                match,
                **({"priority": priority} if priority and not cloud_ranked else {}),
            )
        else:
            # The explicit in-memory contract should exercise the same reviewed
            # fields as the platform, without building a query from user text.
            from .retrieval.verified import select_verified

            start = time.perf_counter()
            result = select_verified(
                await platform.inventory(), f, skip, state.get("target"), matches, priority,
                start=start, timings={},
            )
        run.index(result["trace"])
        return dict(
            candidates=result["ids"],
            remaining=result["ids"],
            units=[],
            verified=[],
            proofs=result.get("proofs", {}),
            cloud_ranked=cloud_ranked,
            reviewed_catalog=cloud_ranked or result["trace"].get("indexVersion") == "reviewed-catalog-v1",
            note=result["note"],
            partial=bool(result["note"]),
            limited_empty=result.get("limited_empty", False),
        )
    inventory = await platform.inventory() if platform else UNITS
    eligible = [
        uid
        for uid, u in inventory.items()
        if uid not in skip and matches(u, f) and (not state.get("target") or uid == state["target"])
    ]
    prefs = " ".join(
        s
        for flag, s in [
            (f.quiet, "安静 远离主路"),
            (f.preferCat, "允许养猫"),
            (f.preferBath, "独卫"),
        ]
        if flag
    )
    query = (redacted(state["text"]) + " " + prefs).strip()
    if platform:
        # Explicit MockTransport harness only. Isolated from the live platform and the demo data.
        result = await retriever.get().contract_search(query, eligible, inventory)
    else:
        result = await retriever.get().cached_units(query, eligible, cache.get(), run.cache_scope)
    candidates = [uid for uid in result["ids"] if uid in eligible]
    if platform and f.order == "rent":
        candidates = sorted(eligible, key=lambda uid: (inventory[uid]["monthlyRentFen"], uid))
    if priority and platform:
        candidates.sort(key=lambda uid: priority(inventory[uid]))
        result["trace"]["rankedIds"] = candidates
    run.index(result["trace"])
    return {"candidates": candidates, "remaining": candidates, "units": [], "verified": []}


async def verify(state: Turn) -> Turn:
    f = InventoryFilters(**state["filters"])
    run = current_run.get()
    batch = state["remaining"][:5]
    rest = state["remaining"][5:]
    verified = []
    if batch:
        try:
            if platform := live.get():
                checked = await platform.check(batch)
                run.tools.append(
                    {"name": "check_units", "source": "platform", "ids": batch, "status": "ok"}
                )
            else:
                checked = await execute(
                    "check_units",
                    {"ids": batch},
                    dispatch=read_tool,
                    use_model=state.get("parser") == "qwen",
                )
        except (ConnectionError, TimeoutError):
            issue("verify_unavailable")
            return {
                "remaining": [],
                "verified": [],
                "note": "房源服务暂时无法核验，请稍后重试。",
                "partial": True,
            }
        for uid in batch:
            unit = checked.get(uid)
            expected = state.get("proofs", {}).get(uid)
            identity = (
                tuple(unit.get(k) for k in ("propertyId", "revision", "monthlyRentFen"))
                if unit
                else None
            )
            if (
                unit
                and unit.get("unitId") == uid
                and matches(unit, f)
                and (not expected or identity == tuple(expected))
            ):
                verified.append(unit)
                run.prices[uid] = unit["monthlyRentFen"]
            else:
                if state.get("reviewed_catalog"):
                    from .retrieval.verified import withdrawn

                    if withdrawn(uid, unit):
                        run.rejected[uid] = "unavailable"
                        continue
                    run.rejected[uid] = "catalog_changed"
                    issue("catalog_changed")
                    return dict(remaining=[], verified=[], partial=True, note="房源信息已变化，请重新查询。")
                run.rejected[uid] = (
                    "unavailable"
                    if not unit or unit.get("availability") != "AVAILABLE"
                    else "hard_filter"
                )
    return {"remaining": rest, "verified": verified}


def needs_route(state: Turn) -> str:
    return "commute" if state.get("verified") and state["filters"].get("station") else "collect"


async def commute(state: Turn) -> Turn:
    f, run, temp = InventoryFilters(**state["filters"]), current_run.get(), cache.get()
    if live.get():
        return {
            "verified": [] if f.minutes or f.order == "route" else state["verified"],
            "partial": True,
            "note": "暂时无法核验实际通勤时间。可以说「取消通勤」，保留其他条件继续找。",
        }
    checked_at = time.time()
    run.route_clock = checked_at
    when = datetime.fromtimestamp(checked_at, SHANGHAI)
    provider = route_provider.cache_scope(f.condition, when)
    memo = {
        uid: item
        for uid, item in state.get("route_memo", {}).items()
        if isinstance(item, dict)
        and type(item.get("routeCheckedAt")) in (float, int)
        and 0 <= checked_at - item["routeCheckedAt"] < 300
    }
    routes = {}
    missing = []
    keys = {}
    for unit in state["verified"]:
        uid = unit["unitId"]
        key = temp.key(
            "routes", provider, uid, unit["revision"], f.station, f.condition, f.commuteMode
        )
        keys[uid] = key
        item = memo.get(uid) or await temp.get(key)
        if (
            isinstance(item, dict)
            and item.get("scope") == key
            and item.get("revision") == unit["revision"]
            and type(item.get("minutes")) is int
            and 0 < item["minutes"] <= 1440
            and type(item.get("routeCheckedAt")) in (float, int)
            and 0 <= checked_at - item.get("routeCheckedAt", 0) < 300
        ):
            run.route_hits["session" if uid in memo else "redis"].append(uid)
            memo[uid] = item
            routes[uid] = item["minutes"]
        else:
            missing.append(uid)
    note = state.get("note", "")
    if missing:
        try:
            result = await execute(
                "estimate_routes",
                {
                    "ids": missing,
                    "station": f.station,
                    "condition": f.condition,
                    "mode": f.commuteMode,
                },
                dispatch=read_tool,
                use_model=state.get("parser") == "qwen",
            )
            routes.update({uid: m for uid, m in result.items() if type(m) is int and 0 < m <= 1440})
        except (TimeoutError, ConnectionError) as exc:
            issue("route_timeout" if isinstance(exc, TimeoutError) else "route_unavailable")
            note = "部分路线查询超时或服务不可用，未将未知路线计为达标。请重试。"
    items = []
    for unit in state["verified"]:
        uid = unit["unitId"]
        minutes = routes.get(uid)
        if minutes is None:
            note = note or (
                "没有可核验的高德路线，通勤时间未知。请使用已收录站点、地铁或公交并指定出发时刻。"
                if route_provider.enabled()
                else "该终点、时点或方式没有可用模拟路线，通勤时间未知。可调整终点或取消通勤限制。"
            )
            if f.minutes or f.order == "route":
                run.rejected[uid] = "no_route_evidence"
                continue
            items.append({**unit, "minutes": None})
            continue
        if uid in missing:
            memo[uid] = {
                "scope": keys[uid],
                "revision": unit["revision"],
                "minutes": minutes,
                "routeCheckedAt": checked_at,
            }
            await temp.put(keys[uid], memo[uid])
        if f.minutes and minutes > f.minutes:
            run.rejected[uid] = "over_time"
            continue
        route = {
            "source": route_provider.description(f.commuteMode, f.condition, when),
            "origin": unit["name"].split(" · ")[0] + "（小区级）",
            "condition": f.condition,
            "checkedAt": datetime.fromtimestamp(memo[uid]["routeCheckedAt"], SHANGHAI).isoformat(),
        }
        items.append({**unit, "minutes": minutes, "route": route})
    return {"verified": items, "note": note, "route_memo": memo, "partial": bool(note)}


def collect(state: Turn) -> Turn:
    run = current_run.get()
    items = state["units"] + state["verified"]
    # Finish the tiny eight-unit demo snapshot so explicit sorting stays globally correct.
    again = bool(
        state["remaining"]
        and (len(items) < 3 or len(state["candidates"]) <= 10)
        and run.replans < 1
        and len(run.tools) < 5
    )
    if again:
        run.replans += 1
    return {"units": items, "replan": again}


def rank(state: Turn, *, evidence_only=False) -> Turn:
    f = InventoryFilters(**state["filters"])
    positions = {uid: i for i, uid in enumerate(state["candidates"])}
    semantic = (
        bool(state.get("descriptors"))
        if references_active() or "descriptors" in state
        else bool(
            re.search("阳台|采光|绿地|朝南|南向|向阳|客厅|窗|朝向|大一点|宽敞", state["text"])
        )
    )

    ranked_interests = (state.get("interests") or {}).get("rank", [])
    spacious = "宽敞" in ranked_interests and f.order == "match"
    semantic = semantic or bool(ranked_interests)

    def key(u: dict):
        if state.get("cloud_ranked"):
            position = positions[u["unitId"]]
            if f.order == "rent":
                return u["monthlyRentFen"], position
            if f.order == "route":
                return u.get("minutes", 9999), position
            return (position,)
        boost = (
            int(f.quiet and quiet_preference(u))
            + int(f.preferCat and rental_fields.pet_policy(u) == "CAT_ALLOWED")
            + int(bool(f.preferBath and u["bath"]))
        )
        primary = (
            u["monthlyRentFen"]
            if f.order == "rent"
            else u.get("minutes", 9999)
            if f.order == "route"
            else -boost
        )
        return (
            primary,
            -u["area"] if spacious else 0,
            positions[u["unitId"]] if semantic or (live.get() and live.get().delegated) else 0,
            u["monthlyRentFen"],
            u["unitId"],
        )

    units = sorted(state["units"], key=key)
    if evidence_only:
        return {"units": units, "answer": ""}
    answer = state.get("note", "")
    scope = ""
    if state.get("limited_empty") and not units:
        scope, answer = answer, ""
    if state["action"] == "search_more" and not units and not state["remaining"] and not answer:
        return {
            "action": "guidance",
            "answer": scope
            + "符合当前条件的房源都看过了。可以放宽预算或换个区域，也可以继续问上一组。",
        }
    if live.get() and units:
        shown = units[:3]
        cities = list(dict.fromkeys(u["city"].removesuffix("市") for u in shown))
        place = cities[0] if len(cities) == 1 else "、".join(cities)
        kind = "间房" if all(u["rentalMode"] == "ROOM" for u in shown) else "套房源"
        rents = [u["monthlyRentFen"] for u in shown]
        low, high = min(rents) / 100, max(rents) / 100
        price = f"{low:,.2f}".rstrip("0").rstrip(".")
        if high != low:
            price += " 至 " + f"{high:,.2f}".rstrip("0").rstrip(".")
        opening = (
            "再看" if state["action"] == "search_more" else "先看" if len(units) > 3 else "找到了"
        )
        answer = (
            f"在{place}{opening} {len(shown)} {kind}，月租 {price} 元。"
            + ("已按月租从低到高排列。" if f.order == "rent" else "已核对可租状态。")
            + answer
        )
    elif units:
        lead = units[0]
        answer = (
            f"找到 {len(units)} 套。先看{lead['name']}，月租 {lead['monthlyRentFen'] / 100:g} 元。"
            + "公开资料写明「"
            + lead["publicDescription"]
            + "」"
            + answer
        )
        if f.quietRequired:
            answer += "安静仅有描述依据，未经实测。"
    elif not answer:
        answer = "没有同时符合这些条件的房源。要调整预算或区域吗？其他条件可以保留。"
        if live.get():
            change = (
                "取消养猫"
                if f.cat
                else "取消独卫"
                if f.bathroom
                else "不限区域"
                if f.district
                else "不限预算"
                if f.budget or f.minimum
                else "不限城市"
                if f.city
                else "租法不限"
                if f.mode
                else "全部房源"
            )
            answer = scope + f"暂时没有同时符合条件的可租房源。可以说「{change}」再找一次。"
            if f.cat:
                answer += "宠物政策未注明的房源没有计入，建议先向房东确认。"
    if state["remaining"]:
        answer += "本轮仅核验了部分候选，请缩小范围后继续。"
    if state["action"] == "search_compare":
        requested = {u["unitId"] for u in state.get("comparison", [])}
        pair = [u for u in units[:3] if u["unitId"] in requested] if requested else units[:2]
        if requested and len(pair) != 2:
            return {
                "units": units,
                "answer": answer + " 指定房源已不在当前展示中，请重新选择两套房源对比。",
                "comparison": [],
                "clarify": True,
            }
        return {
            "units": units,
            "answer": answer + " " + compare_answer(pair, state["text"]),
            "comparison": pair,
        }
    if state["action"] == "search_slots" and units:
        answer += "请在可选时段里选择时间，核对确认卡后才能提交。"
    return {"units": units, "answer": answer}


def after_plan(state: Turn):
    if state.get("clarify"):
        return END
    if state["action"].startswith("search"):
        return "retrieve"
    return "rules" if state["action"] == "rules" else END


def compile_agent(*, route_node=commute, compare_node=None):
    """Evaluation can substitute nodes at construction, never through an HTTP request."""
    flow = StateGraph(Turn)
    for name, node in (
        ("interpret", interpret),
        ("plan", plan),
        ("rules", rules),
        ("retrieve", retrieve),
        ("verify", verify),
        ("commute", route_node),
        ("collect", collect),
        ("rank", rank),
    ):
        flow.add_node(name, node)
    flow.add_edge(START, "interpret")
    flow.add_edge("interpret", "plan")
    if compare_node:
        flow.add_node("compare", compare_node)
        flow.add_conditional_edges(
            "plan",
            lambda s: "compare" if s["action"] == "compare" else after_plan(s),
            ["retrieve", "rules", "compare", END],
        )
        flow.add_edge("compare", END)
        flow.add_conditional_edges(
            "rank",
            lambda s: "compare" if s["action"] == "search_compare" else END,
            ["compare", END],
        )
    else:
        flow.add_conditional_edges("plan", after_plan, ["retrieve", "rules", END])
        flow.add_edge("rank", END)
    flow.add_edge("rules", END)
    flow.add_edge("retrieve", "verify")
    flow.add_conditional_edges("verify", needs_route, ["commute", "collect"])
    flow.add_edge("commute", "collect")
    flow.add_conditional_edges(
        "collect", lambda s: "verify" if s["replan"] else "rank", ["verify", "rank"]
    )
    return flow.compile()


agent = compile_agent()
