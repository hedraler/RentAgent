"""Bind signed, measured deltas to their subject in the current proposed fragment."""

from __future__ import annotations

import re
from decimal import Decimal

from .language import pair_bindings

# Input has already been normalized by grounding.admissible. Unsigned gaps
# need no owner. A direction with an omitted metric must bind its value too.
_DELTA = re.compile(
    r"(?<!最)(便宜|贵|省|[高低大小多少])(?:出|付|花|交|了|约|近|整整){0,3}"
    r"(\d+(?:\.\d+)?)(元|块|平方米|平米|平|m2)"
)
# A standalone predicate following a named subject, never a modifier of
# another noun (面积更大的那套) or an expression of tenant preference.
_CONTINUATION = re.compile(
    r"[,、:](?:因(?:为)?|但|而|不过)?(月租金?|房租|租金|面积)(?:也|却|则)?更([高低大小])(?=$|[,、])"
)
_RENT = {"低": "低", "便宜": "低", "省": "低", "少": "低", "高": "高", "贵": "高", "多": "高"}
_AREA = {"大": "大", "多": "大", "小": "小", "少": "小"}
_CARD = re.compile(r"第([一二三])(?:套|间|个|张)|前者|后者|另一套")
_POSTPOSED = re.compile(r"的(?:是)?第([一二三])套")


def _subject(prefix, pair):
    """Do not steal the subject when a second label is the object of 比."""
    owner = None
    mentions = []
    end = 0
    for ref in _CARD.finditer(prefix):
        gap = prefix[end : ref.start()]
        end = ref.end()
        if ref[1]:
            card = "第" + ref[1] + "套"
            mentions.append(card)
        elif ref[0] == "另一套":
            card = next((k for k in pair if owner and k != owner), None)
        else:
            order = mentions[-2:] if set(mentions[-2:]) == set(pair) else pair
            card = order[0 if ref[0] == "前者" else 1]
        if gap.endswith("比") and not gap.endswith("对比"):
            # With exactly two verified cards, an explicit comparator also
            # identifies its sole counterpart. Self-comparison proves no gap.
            if card not in pair or card == owner:
                owner = None
            else:
                owner = next(k for k in pair if k != card)
        elif gap in {"和", "与", "跟", "、", "及"} and owner:
            # A list of both cards does not designate a single owner.
            if not prefix.startswith("相比", end):
                owner = None
        else:
            owner = card
    return owner


def supports_comparison_attribution(info: dict, text: str) -> bool:
    """Check only a signed monetary or area difference against the verified pair.

    A comma can continue a subject across measurements. A new independent
    assertion must bind its own subject, even after an earlier recommendation.
    """
    if not info.get("差值") or not info.get("任务结果", {}).get("差值对象"):
        return True
    bindings = pair_bindings(info)
    pair = tuple(bindings)
    for statement in re.split(r"[。;!?\n]", text):
        for claim in _CONTINUATION.finditer(statement):
            if len(pair) != 2:
                return False
            owner = _subject(statement[: claim.start()], pair)
            field = "面积" if claim[1] == "面积" else "月租"
            if not bindings.get(owner, {}).get(field, "").startswith(claim[2]):
                return False
        for delta in _DELTA.finditer(statement):
            if len(pair) != 2:
                return False
            field, signs = ("月租", _RENT) if delta[3] in {"元", "块"} else ("面积", _AREA)
            # A postposed label (面积大…的是第二套) binds the same relation.
            tail = _POSTPOSED.match(statement, delta.end())
            owner = "第" + tail[1] + "套" if tail else _subject(statement[: delta.start()], pair)
            relation = bindings.get(owner, {}).get(field)
            if (
                not relation
                or relation[0] != signs.get(delta[1])
                or Decimal(relation[1:-1]) != Decimal(delta[2])
            ):
                return False
    return True
