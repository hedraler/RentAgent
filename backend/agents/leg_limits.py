"""Validate platform-supplied leg details against the model's typed constraints."""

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
    if line is None:
        return any(leg.mode == "metro" for leg in route.legs)
    if type(line) is not int or not 1 <= line <= 99:
        return False
    # The platform has already separated the direction and terminal names.
    # Match only a complete public service identifier in a typed metro leg.
    code = f"{line}号线"
    identities = {code, f"地铁{code}", f"轨道交通{code}", f"杭州地铁{code}", f"杭州轨道交通{code}"}
    return any(leg.mode == "metro" and leg.line in identities for leg in route.legs)
