"""Common boundary for session reads, SSE and booking responses."""

_INTERNAL_FIELDS = frozenset({"routeMemo", "actions", "lastMessageId", "focus", "seenIds"})


def public_view(view: dict) -> dict:
    result = {key: value for key, value in view.items() if key not in _INTERNAL_FIELDS}
    # Project old session snapshots onto the same usage fields as newly completed turns.
    run = result.get("lastRun")
    if isinstance(run, dict) and isinstance(run.get("usage"), dict):
        usage = {k: run["usage"].get(k, 0) for k in ("calls", "inputTokens", "outputTokens")}
        result["lastRun"] = {**run, "usage": usage}
    return result
