"""Validate platform-supplied leg details against the model's typed constraints."""

import re

KEYS = ("maxTransfers", "maxWalkMeters", "maxWalkSeconds", "metroLine")


def restricted(req):
    return bool(req.get("limit") or req.get("metro") or any(req.get(k) is not None for k in KEYS))


def verified(route, req):
    """No borrowed legs from other candidates and no optimistic missing data."""
    if (n := req.get("maxTransfers")) is not None and route.transfers > n:
        return False
    if (n := req.get("maxWalkMeters")) is not None and (route.meters is None or route.meters > n):
        return False
    if (n := req.get("maxWalkSeconds")) is not None:
        times = [leg.seconds for leg in route.legs if leg.mode == "walk"]
        if (not times and route.meters != 0) or None in times or sum(times) > n:
            return False
    line = req.get("metroLine")
    if not req.get("metro") and line is None:
        return True
    return any(
        leg.mode == "metro"
        and (
            line is None
            or re.fullmatch(
                rf"(?:(?:杭州)?(?:地铁|轨道交通))?{line}号线(?:[（(].*[）)])?", leg.line or ""
            )
        )
        for leg in route.legs
    )
