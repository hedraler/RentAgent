"""Immutable process ceiling and an optional, narrower operator-controlled per-turn policy."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path

from .policy import Settings


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate key")
    return values


@dataclass(frozen=True)
class TurnPolicy:
    base: Settings
    location: Path | None = None

    @classmethod
    def environment(cls, integrated):
        ceiling = Settings.environment(integrated)
        path = os.getenv("RENT_AGENT_SCOPE_FILE") if ceiling.flow == "supervised" else None
        return cls(ceiling, Path(path) if path else None)

    async def snapshot(self) -> Settings | None:
        """Only active turns keep their previous decision. Never go to legacy on a read error."""
        if self.location is None:
            return self.base
        return await asyncio.to_thread(self._read)

    def _read(self) -> Settings | None:
        path = self.location
        if not path or not path.is_absolute() or not hasattr(os, "O_NOFOLLOW"):
            return None
        try:
            # Single open sees either complete version when an operator atomically replaces
            # the file. Never follow a symlink or wait on a non-regular file.
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                    return None
                raw = os.read(fd, 2049)
            finally:
                os.close(fd)
            if len(raw) > 2048:
                return None
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            ceiling = self.base
            if (
                not isinstance(value, dict)
                or set(value) - {"jointRead"} != {"flow", "roles", "model", "slots"}
                or type(value.get("jointRead", True)) is not bool
            ):
                return None
            roles = value["roles"]
            if (
                ceiling.flow != "supervised"
                or value["flow"] not in ("supervised", "legacy")
                or type(value["slots"]) is not int
                or value["slots"] != ceiling.slots
                or value["model"] != ceiling.model
                or not isinstance(roles, list)
                or any(not isinstance(role, str) for role in roles)
                or len(set(roles)) != len(roles)
            ):
                return None
            if value["flow"] == "legacy":
                return replace(ceiling, flow="legacy", roles=frozenset(), maps=False)
            if not all(ceiling.allows(r) for r in roles):
                return None
            return replace(
                ceiling,
                roles=frozenset(roles),
                maps=ceiling.maps and "route" in roles,
                joint_read=ceiling.joint_read and value.get("jointRead", True),
            )
        except (OSError, ValueError, RecursionError, TypeError):
            # The caller must fail closed for the cohort, never leak configuration.
            return None
