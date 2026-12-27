"""Common boundary for session reads, SSE and booking responses."""

_INTERNAL_FIELDS = frozenset(
    {"routeMemo", "actions", "lastMessageId", "focus", "seenIds", "assistantContext"}
)


def public_view(view: dict) -> dict:
    result = {key: value for key, value in view.items() if key not in _INTERNAL_FIELDS}
    # Project old session snapshots onto the same usage fields as newly completed turns.
    run = result.get("lastRun")
    if isinstance(run, dict) and isinstance(run.get("usage"), dict):
        usage = {k: run["usage"].get(k, 0) for k in ("calls", "inputTokens", "outputTokens")}
        result["lastRun"] = {**run, "usage": usage}
    if isinstance(run, dict) and run.get("agents") is not None:
        # Do not expose planning quotes through diagnostic fields from older
        # snapshots. The original saved state remains intact for rollback.
        result["lastRun"] = {
            **result["lastRun"],
            "agents": [
                {
                    k: v
                    for k, v in step.items()
                    if k not in {"lifestyle", "requiredAmenities"}
                    and (
                        k != "priority"
                        or step.get("selection") == "compare_homes"
                        and v in ("balanced", "sun", "office", "rent", "space")
                    )
                }
                for step in (run["agents"] if isinstance(run["agents"], list) else ())
                if isinstance(step, dict)
            ],
        }
    return result
