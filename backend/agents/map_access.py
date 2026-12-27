"""Map capability and privacy checks, independent of language understanding."""

import re

from ..constraints import ClarificationRequired
from .policy import scrub


def validate_destination(name, district, original):
    # Literal provenance protects against fabricated/exfiltrated places. This cannot
    # add a task, select a tool, extract a place, or reinterpret a tenant's request.
    if name and (
        name not in original
        or scrub(name) != name
        or not re.fullmatch(r"[一-龥a-zA-Z0-9()·-]{2,26}", name)
        or not re.search("[一-龥a-zA-Z]", name)
        or re.search(
            r"住址|地址|我家|家住|单元|门牌|栋|幢|号楼|[0-9]{6}|[0-9零一二三四五六七八九十百]+(?:室|楼|号(?!线)|弄)",
            name,
        )
    ):
        raise ClarificationRequired("请在本轮提供一个可公开查询的具体地标，不要填写私人地址。")
    if district and (district not in original or not re.fullmatch("[一-龥]{1,6}区", district)):
        raise ClarificationRequired("请核对公共目的地所在的区县。")
