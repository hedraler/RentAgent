"""Check explicit listing assertions in a draft against the per-card public ledger.

The three columns are disjoint. Absence from all columns means the attribute was
not checked in this projection. A tenant quote can establish its own source only.
"""

from __future__ import annotations

import re
import unicodedata

_FIELDS = {"yes": "公开资料提及", "no": "明确不具备", "missing": "资料未注明"}
_ALIASES = {
    "独卫": ("独卫", "独立卫生间", "独立卫浴", "独立洗手间"),
    "书桌": ("书桌", "办公桌", "写字桌", "写字台", "电脑桌", "桌面高度"),
    "电梯": ("电梯", "直梯", "升降梯"),
    "客厅": ("客厅",),
    "阳台": ("阳台",),
    "采光": ("采光", "采光好", "采光佳", "采光较好", "采光充足", "明亮", "阳光充足", "日照充足"),
    "安静": ("安静", "安静程度", "环境安静", "清静"),
    "地铁": ("地铁", "近地铁"),
    "绿地": ("绿地", "绿化", "花园景观"),
    "养猫": ("养猫", "允许养猫"),
    "隔音实测": ("隔音", "隔音实测", "隔音效果"),
    "网速实测": ("网速", "网速实测"),
}
_NAME = {alias: key for key, aliases in _ALIASES.items() for alias in aliases}
# Other common equipment has no ledger column. Including it in a conjunction
# must not silently validate the remaining words while dropping the unsupported item.
_UNPROJECTED = {
    "空调",
    "热水器",
    "洗衣机",
    "衣柜",
    "厨房",
    "冰箱",
    "停车位",
    "车位",
    "暖气",
    "插座数量",
    "插座位置",
    "网络接口位置",
    "网口",
    "临街情况",
    "窗户朝向",
    "窗户位置",
    "隔断情况",
    "布局",
    "实际布局",
    "家具布局",
    "家具位置",
}
_FEATURE = re.compile(
    "|".join(sorted((_NAME.keys() | _UNPROJECTED) - {"允许养猫"}, key=len, reverse=True))
)
_QUOTES = {"“": "”", "「": "」", "‘": "’", '"': '"', "": ""}
_QUOTED_CONDITION = re.compile(
    r"(?:符合|满足)了?[你您](?:提出的|说的|的)?(?P<open>[“「‘])(?:没有|没|无|不带)"
    r"(?P<item>" + _FEATURE.pattern + r")的?就?(?:不要|不看|不考虑)"
    r"(?P<close>[”」’])的?(?:要求|条件|标准)"
)
_MENTION = re.compile(
    r"(?:^|(?<=[,。!?;:\n]))(?:你|您)(?P<past>之前|此前|先前|上次|曾经|曾|前面)?"
    r"(?:刚才|刚刚|刚|也)?(?P<verb>提到|提及|提过)(?:过|了)?的?:?"
    r'(?P<opening>[“「‘"]?)(?P<topic>(?:'
    + _FEATURE.pattern
    + r")(?:[、和与及或](?:"
    + _FEATURE.pattern
    + r")){0,6}(?:优先)?)"
    r'(?P<closing>[”」’"]?)(?=[,。!?;\n]|$)'
)
_JOIN = re.compile(r"(?:的?(?:信息|情况|记录|标注))?(?:[、,和与及或/]|以及|还有|及其|还有无)+")
_POSITIONS = ("第一套", "第二套", "第三套")
OTHER_PAIR = re.compile(r"(?:其余|其他|另(?:外)?|剩下的?)两套")
_SUBJECT = re.compile(
    OTHER_PAIR.pattern
    + r"|第[一二三]套|所选房源|前者|后者|前两套|后两套|前后两套|两套|三套|两者|二者|两边|两处|双方|两个房源|"
    r"(?:所有|全部|每一?|这几)(?:房源|套)|这批房源"
)
_POSTPOSED_SOURCE = re.compile(r"^(?:明确)?写在(?:公开)?(?:资料|介绍)(?:里|中|上)的第[一二三]套")
_PREDICATE = (
    r"(?:(?P<missing>(?:没(?:有)?|并未|尚未|未|不曾)(?:明确|具体|清楚|直接)?"
    r"(?:在(?:第[一二三]套|两套|三套)?(?:公开)?(?:房源)?(?:资料|介绍)(?:里|中))?"
    r"(?:注明|标注|说明|说|提及|提到|提过|提|写明|写清|写到|写出|写|标明|标出|标|记载|记录|列出|披露|透露|给出|体现)"
    r"|(?:缺少|没有|暂无|无)(?:相关|明确|具体)?(?:信息|记录|介绍|标注|说明|资料))"
    r"|(?P<no>没有|缺少|不具备|不提供|不配备|未配备|未设置?|不带|不含|不允许|禁止|无(?!法|需|论))"
    r"|(?P<yes>提到|提及|注明|标注|标明|写明|写着|写有|写了|标有|记载|显示|配备|带有|提供|具备|自带|配有|齐全|允许|有|带))"
)
_BEFORE = re.compile(
    _PREDICATE
    + r"(?:了|过|为|是|有|的|:|关于|相关|有没有|是否带有?|是否有|有无|是否|其余|其他|例如|如|包括){0,6}"
    # The object of "not specified" can itself be a permission question.
    # Scope this suffix to that predicate only, never to a yes/no finding.
    + r"(?(missing)(?:是否允许|是否可以|能否|能不能|可不可以)?)$"
)
_AFTER = re.compile(
    r"^(?P<link>(?:"
    + _SUBJECT.pattern
    + r"|,|:|等|等项|其余|其他|这[几两三四五六七八]项|这|这些|设施|项目|相关|的|信息|情况|记录|在|公开|房源|房子|"
    r"资料|介绍|说明|详情|卡片|上|里|中|内|也|还|都|均|全|明确|均为|为|是|则|却|确实|方面|政策){0,18})"
    + _PREDICATE
)
_OPEN = re.compile(
    r"(?:如果|假如|要是|倘若|能否接受|是否接受|没有证据(?:表示|表明|证明))[^,]{0,12}$|"
    r"(?:是否|有没|有无|能否|会不会|确认|核实|看看|不代表|不等于|不说明|"
    r"不能说|不能确定|不能确认|不能证明|无法确定|无法确认|无法判断|未必|不一定|不确定|并非|并不是)"
    r"(?:这|那|两套|第一套|第二套|第三套|房源|房子|都|均|就|一定|真的|有){0,5}$"
)
_ELLIPSIS = re.compile(
    r"^[,、](?:而|但)?(?P<subject>"
    + _SUBJECT.pattern
    + r")(?:的|也|还|则|却|都|资料|介绍|明确|中|里){0,6}"
    + _PREDICATE
    + r"(?:了|过)?(?:,|$)"
)


def _groups(sentence):
    """Collect the entire conjunction before interpreting its shared predicate."""
    start, last, features = 0, 0, set()
    for match in _FEATURE.finditer(sentence):
        if not features or not _JOIN.fullmatch(sentence[last : match.start()]):
            if features:
                yield start, last, features
            start, features = match.start(), set()
        features.add(_NAME.get(match[0], match[0]))
        last = match.end()
    if features:
        yield start, last, features


def other_pair_scope(source: str, homes: dict, task: dict) -> set[str]:
    """Resolve a prefix ending at the complement, only inside one verified preview.

    No earlier sentence, tenant message, implicit focus or separate comparison
    supplies the missing ordinal. All three positions must be accounted for.
    """
    if (
        task.get("本批展示") != 3
        or task.get("当前列表套数", 3) != 3
        or task.get("差值对象")
        or task.get("动作", "search") not in ("search", "search_more")
        or set(homes) != set(_POSITIONS)
        or any(not isinstance(row, dict) or not row for row in homes.values())
    ):
        return set()
    # A period separates assertions unless it is inside a decimal amount.
    sentence = re.split(r"[。;!?\r\n]|(?<!\d)\.|\.(?!\d)", source)[-1]
    subjects = list(_SUBJECT.finditer(sentence))
    if (
        len(subjects) != 2
        or subjects[0][0] not in _POSITIONS
        or not OTHER_PAIR.fullmatch(subjects[1][0])
        or subjects[1].end() != len(sentence)
        or re.search(r"(?:最后一|第[零〇两四五六七八九十百0-9]+)[套间张个]", sentence)
        or re.search(r"(?:上|前|另|下)一?[批轮页次]|之前|先前|旧列表|历史房源", sentence)
    ):
        return set()
    return set(_POSITIONS) - {subjects[0][0]}


def _scope(source, homes, task):
    subjects = list(_SUBJECT.finditer(source))
    pair = task.get("差值对象") or list(homes)
    if not subjects:
        return set(pair)
    last = subjects[-1]
    name = last[0]
    if OTHER_PAIR.fullmatch(name):
        return other_pair_scope(source[: last.end()], homes, task)
    if name in _POSITIONS or name == "所选房源":
        labels = {name}
        for prior in reversed(subjects[:-1]):
            if prior[0] not in _POSITIONS or not _JOIN.fullmatch(
                source[prior.end() : last.start()]
            ):
                break
            labels.add(prior[0])
            last = prior
        return labels
    if name in ("前者", "后者"):
        return {pair[int(name == "后者")]} if len(pair) == 2 else set()
    if name in ("两套", "两者", "二者", "两边", "双方", "两处", "前后两套", "两个房源"):
        return set(pair) if len(set(pair)) == 2 else set()
    if name == "三套":
        return set(_POSITIONS)
    if name == "前两套":
        return set(_POSITIONS[:2])
    size = task.get("本批展示") or task.get("当前列表套数") or len(homes)
    if name == "后两套":
        return set(_POSITIONS[size - 2 : size]) if size in (2, 3) else set()
    return set(homes) if len(homes) == size else set()


def _backed(homes, labels, features, state):
    if not labels or not labels <= homes.keys():
        return False
    for label in labels:
        row = homes[label]
        for feature in features:
            found = {
                key
                for key, column in _FIELDS.items()
                if any(_NAME.get(value) == feature for value in row.get(column, ()))
            }
            if found != {state}:
                return False
    return True


def tenant_sources(info: dict):
    """Previous versions of changed fields cannot corroborate current claims."""
    yield info.get("租客本轮", "")
    yield from info.get("本次租客原话", {}).values()
    for who, text in info.get("对话仅作语境", ()):
        if who == "租客":
            # The same superseded excerpt can also appear in the recent turns.
            for prior in info.get("前次租客原话", {}).values():
                if prior:
                    text = text.replace(prior, "\n")
            yield text


def listing_claims(info: dict, text: str) -> str | None:
    """Disambiguate a tenant's mention without removing the topic or its predicates."""
    draft = unicodedata.normalize("NFKC", text).replace(" ", "")
    # A negative conditional inside a citation of an enforced requirement
    # is not an assertion of absence. Only a positive, per-card record AND
    # the already enforced filter can substantiate this particular claim.
    # Never read user text to classify a request or grant a permission here.
    for quoted in _QUOTED_CONDITION.finditer(draft):
        feature = _NAME.get(quoted["item"])
        homes = info.get("可租房源核验", {})
        if (
            _QUOTES[quoted["open"]] != quoted["close"]
            or feature not in info.get("偏好与必需", {}).get("must", ())
            or not _backed(homes, set(homes), {feature}, "yes")
        ):
            return None
    draft = _QUOTED_CONDITION.sub("所要求的条件", draft)
    parts = []
    offset = 0
    for mention in _MENTION.finditer(draft):
        if _QUOTES[mention["opening"]] != mention["closing"]:
            return None
        sources = list(tenant_sources(info))
        if mention["past"]:
            sources.extend(info.get("前次租客原话", {}).values())
        if not any(mention["topic"] in source for source in sources):
            return None
        after = draft[mention.end() :]
        if after.startswith(",") and not mention["topic"].endswith("优先"):
            # Do not relax the original checks for an unresolved card predicate.
            clause = re.split(r"[,。!?;\n]", after[1:], maxsplit=1)[0]
            if _SUBJECT.search(clause) and not _AFTER.match(after):
                continue
            if not info.get("可租房源核验") and _AFTER.match(after):
                return None
        # Leave the actual feature in place so a following “两套都没写”
        # is still checked against each card. Never rewrite the delivered text.
        parts.append(draft[offset : mention.start("verb")])
        offset = mention.end("verb")
    return "".join(parts) + draft[offset:]


def supports_grouped(info: dict, text: str) -> bool:
    draft = listing_claims(info, text)
    return draft is not None and supports_listings(info, draft)


def supports_listings(info: dict, text: str) -> bool:
    """Every asserted item needs the same state on every card in its own scope."""
    homes = info.get("可租房源核验") or {}
    if not homes and not (OTHER_PAIR.search(text) and _FEATURE.search(text)):
        return True
    task = info.get("任务结果", {})
    draft = re.sub(r'[ \t“”「」‘’"《》()]', "", text)
    draft = re.sub(
        r"第([123一二三])(?:套|间|张)",
        lambda m: _POSITIONS[int(m[1]) - 1] if m[1].isdigit() else "第" + m[1] + "套",
        draft,
    )

    # Expand contracted ordinals only in the internal claim under review.
    # A statement about cards 1 and 2 neither proves nor requires card 3.
    def expand_ordinals(match):
        digits = "一二三"
        positions = re.findall("[一二三123]", match[0])
        return "、".join(
            _POSITIONS[int(ch) - 1 if ch.isdigit() else digits.index(ch)] for ch in positions
        )

    draft = re.sub(
        r"第[一二三123](?:[、和与及]第?[一二三123]){1,2}(?:套|间|张)", expand_ordinals, draft
    )
    for sentence in re.split(r"[。;!\n]", draft):
        # Disclaimers about unspecified fields need evidence too. Bind
        # each negative predicate to the enumerated and verified fields.
        unbound = {
            m.start("negative")
            for m in re.finditer(
                r"(?:资料|房源说明|介绍)(?:中|里|上)?(?:都|全|均)?"
                r"(?P<negative>没(?:有)?|未)(?:提|写|说|注明|标注|记录)",
                sentence,
            )
        }
        unbound.update(
            m.start()
            for m in re.finditer(
                r"(?:没(?:有)?|未)在(?:公开)?(?:房源)?资料(?:里|中)(?:体现|写明|注明|提到|显示)"
                r"|无资料(?:注明|显示|说明)",
                sentence,
            )
        )
        for start, end, features in _groups(sentence):
            before, after = sentence[:start], sentence[end:]
            prefix = _BEFORE.search(before)
            suffix = _AFTER.match(after)
            if prefix:
                if _OPEN.search(before[: prefix.start()]) or re.match(
                    r"(?:[^,?]{0,18}(?:吗|么|呢))?\?", after
                ):
                    continue
                state = prefix.lastgroup
                if state != "missing" and before.endswith(("有无", "有没有")):
                    continue
                if state == "no" and re.match(
                    r"的?(?:相关)?(?:信息|记录|说明|标注|资料|实测依据)", after
                ):
                    state = "missing"
                if (
                    state == "no"
                    and features == {"安静"}
                    and task.get("噪音实测")
                    and re.match(r"(?:相关)?的?实测(?:记录|或注明)(?=[,。;!?]|$)", after)
                ):
                    # Absence of a test record says nothing about how quiet it is.
                    # A simultaneous absence-of-label claim needs both sources.
                    state = "missing"
                scope = before
                rest = after
            elif postposed := _POSTPOSED_SOURCE.match(after):
                # The independently asserted source belongs to the following
                # ordinal. Missing evidence on the other two cannot prove it.
                state = "yes"
                scope = before + after[: postposed.end()]
                rest = after[postposed.end() :]
            elif suffix:
                state = suffix.lastgroup
                if after[suffix.end() :].startswith(("吗", "么", "?")):
                    continue
                scope = before + after[: suffix.end()]
                rest = after[suffix.end() :]
            elif "书桌" in features and (
                re.match(r"^(?:是否稳固|稳不稳|是否牢固|牢不牢)", after)
                or re.search(r"(?:房间|屋|室|房子)(?:里|内)的$", before)
                or "桌面高度" in sentence[start:end]
                and re.search(r"(?:试试|检查|看看|房里的)", before)
            ):
                # Advice to test installed equipment presupposes it is there.
                # A conditional check carries no such claim.
                if re.search(r"(?:若|如果|要是|假如)[^。;!?\n]{0,30}$", before):
                    continue
                state, scope, rest = "yes", before, ""
            else:
                continue
            if re.search(r",(?:这)?两套(?:情况|资料)?(?:都|均)?(?:一样|相同|如此)", after):
                scope = "两套"
            if not _backed(homes, _scope(scope, homes, task), features, state):
                return False
            if state == "missing":
                # A coordinated term with no ledger column cannot borrow
                # its neighbour's recorded absence, e.g. X、A和B都未注明.
                if suffix and not prefix and before.endswith("、"):
                    return False
                if prefix and prefix.lastgroup == "missing":
                    unbound.discard(prefix.start("missing"))
                elif suffix and suffix.lastgroup == "missing":
                    unbound.discard(end + suffix.start("missing"))
            # An immediately contrasted card may omit the shared object.
            if other := _ELLIPSIS.match(rest):
                scope = other["subject"]
                offset = len(sentence) - len(rest)
                if OTHER_PAIR.fullmatch(scope):
                    scope = sentence[: offset + other.end("subject")]
                if not _backed(homes, _scope(scope, homes, task), features, other.lastgroup):
                    return False
                if other.lastgroup == "missing":
                    unbound.discard(offset + other.start("missing"))
        if unbound:
            return False
    return True
