"""Common boundary for session reads, SSE and booking responses."""

_INTERNAL_FIELDS = frozenset({"routeMemo", "actions", "lastMessageId", "focus", "seenIds"})


def public_view(view: dict) -> dict:
    return {key: value for key, value in view.items() if key not in _INTERNAL_FIELDS}
