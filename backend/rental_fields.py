"""Typed observations only. Free text is never an authority for a filter or a claim."""

from __future__ import annotations

from .proof_mode import references_active

# The keys are the model tool's closed enum values, never substrings of a sentence.
FEATURES = {
    "阳台": ("balcony", "阳台"),
    "书桌": ("desk", "书桌"),
    "采光": ("light", "采光较好"),
    "地铁": ("metro", "近地铁"),
    "绿地": ("green", "绿化"),
    "电梯": ("lift", "电梯"),
    "安静": ("quiet", "安静"),
}
FACING = frozenset(("东", "南", "西", "北", "东南", "东北", "西南", "西北"))


def fields(unit):
    data = unit.get("attributes")
    return data if isinstance(data, dict) else {}


def counts(unit):
    data = fields(unit)
    rooms, halls = data.get("rooms"), data.get("halls")
    return (
        rooms if type(rooms) is int and 1 <= rooms <= 9 else None,
        halls if type(halls) is int and 0 <= halls <= 4 else None,
    )


def layout(unit):
    rooms, halls = counts(unit)
    return ("" if rooms is None else f"{rooms}室") + ("" if halls is None else f"{halls}厅")


def pet_policy(unit):
    if references_active() or unit.get("attributes") is not None:
        value = fields(unit).get("petPolicy")
        return value if value in ("CAT_ALLOWED", "NO_CATS", "NO_PETS") else "UNKNOWN"
    return unit.get("petPolicy", "UNKNOWN")


def declaration(unit, feature):
    """Return True/False/None. A qualitative claim is not a measurement."""
    if feature == "客厅":
        halls = counts(unit)[1]
        return (halls > 0 if halls is not None else None), "客厅"
    if feature not in FEATURES:
        return None, ""
    key, label = FEATURES[feature]
    value = fields(unit).get(key)
    return (value if type(value) is bool else None), label
