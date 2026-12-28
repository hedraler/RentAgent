"""Turn-scoped capabilities. No model-supplied identifiers or request destinations."""

from __future__ import annotations

import asyncio
import os
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

from fastapi import HTTPException

from ..parse import tenant_redacted
from ..telemetry import current_run

ROLES = frozenset({"search", "advisor", "route", "booking"})
ACTIONS = {
    "search": {"search_homes", "next_batch"},
    "advisor": {"compare_homes", "inspect_home", "read_rules"},
    "route": {"resolve_destination", "estimate_commute"},
    "booking": {"read_window", "read_my_status"},
}
LABELS = {
    "search": "检索与核验房源",
    "advisor": "比较已核实的条件",
    "route": "核对出发条件和公共交通",
    "booking": "核对看房申请信息",
}


class Denied(HTTPException):
    def __init__(self):
        super().__init__(403, "本轮操作超出助手权限，未执行该操作。请从已核验的卡片继续。")


class Unavailable(Exception):
    """Safe, bounded failure. Never include upstream bodies."""


@dataclass(frozen=True)
class Settings:
    flow: str = "legacy"
    model: str = "qwen-plus"
    subjects: frozenset[str] = frozenset()
    roles: frozenset[str] = ROLES
    maps: bool = False
    slots: int = 2
    joint_read: bool = True
    response: str = "controlled"
    housing_only: bool = False

    def housing(self):
        """An optional caller constraint can only subtract existing capabilities."""
        return replace(
            self, roles=self.roles & {"search", "advisor"}, maps=False, housing_only=True
        )

    @property
    def streaming(self):
        return self.flow == "supervised" and self.response == "stream"

    @classmethod
    def environment(cls, integrated=True):
        if not integrated:
            return cls()
        flow = os.getenv("RENT_AGENT_FLOW", "legacy")
        if flow not in {"legacy", "supervised"}:
            raise ValueError("Invalid flow")
        model = os.getenv("RENT_CHAT_MODEL", "qwen-plus")
        if model not in {"qwen-plus", "qwen-flash"}:
            raise ValueError("Invalid chat model")
        roles = frozenset(
            filter(None, os.getenv("RENT_AGENT_ROLES", "search,advisor,booking,route").split(","))
        )
        users = frozenset(filter(None, os.getenv("RENT_AGENT_SUBJECTS", "").split(",")))
        slots = int(os.getenv("RENT_AGENT_SLOTS", "2"))
        if (
            not 1 <= slots <= 12
            or roles - ROLES
            or not all(
                1 <= len(s) <= 18 and s[0] != "0" and s.isascii() and s.isdecimal() for s in users
            )
        ):
            raise ValueError("Invalid agent policy")
        response = os.getenv("RENT_AGENT_RESPONSE", "controlled")
        if response not in {"controlled", "stream"} or (
            response == "stream" and (model != "qwen-plus" or flow != "supervised")
        ):
            raise ValueError("Invalid response policy")
        return cls(
            flow,
            model,
            users,
            roles,
            os.getenv("RENT_AGENT_COMMUTE") == "1",
            slots,
            response=response,
        )

    def enabled(self, owner):
        return self.flow == "supervised" and owner in {f"enjoyrent:{s}:" for s in self.subjects}

    def allows(self, role):
        return role in self.roles and (role != "route" or self.maps)

    def describe(self):
        enabled = self.flow == "supervised" and bool(self.subjects)
        return dict(
            flow=self.flow,
            restricted=True,
            intent="model_function_calling" if enabled else "disabled",
            ruleFallback=False,
            enabled=enabled,
            model=self.model if enabled else None,
            roles=sorted(r for r in self.roles if self.allows(r)) if enabled else [],
            slots=self.slots,
            **(
                {"response": self.response, "streamFormat": "live"}
                if enabled and self.streaming
                else {}
            ),
        )


def scrub(text):
    """The model sees the same protected tenant spans as persisted history."""
    t = tenant_redacted(unicodedata.normalize("NFKC", text))
    return "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in t[:500])


def _safe_code(error):
    value = str(error)
    if 2 <= len(value) <= 32 and all(c == "_" or "a" <= c <= "z" or "0" <= c <= "9" for c in value):
        return value
    return "unavailable"


def tool_evidence(name, value):
    """The tool may finish without proving a destination or any journey.
    Emit only server-side categories. No place, route, identifier or tool payload is a trace field.
    """
    if name == "resolve_destination":
        status = getattr(value, "status", None)
        if type(status) is str and status in {"UNIQUE", "UNKNOWN", "AMBIGUOUS", "UNAVAILABLE"}:
            return {"evidence": status.lower()}
        return {"evidence": "invalid"}
    if name == "estimate_commute":
        if not isinstance(value, tuple) or len(value) != 2 or not isinstance(value[0], dict):
            return {"evidence": "invalid"}
        ok = sum(getattr(row, "status", None) == "OK" for row in value[0].values())
        return {
            "evidence": "unknown" if not ok else "verified" if ok == len(value[0]) else "partial"
        }
    return {}


@dataclass
class TurnBudget:
    settings: Settings
    deadline: float
    notify: Callable[[str], None]
    calls: int = 0
    retried: bool = False
    tools: int = 0
    attempted: set = field(default_factory=set)
    ledger: list = field(default_factory=list)
    response_calls: int = 0

    async def expression(self, purpose, fn, *, final_repair_audit=False):
        """Separate read-only budget. Never spend a response slot on a tool or a plan."""
        if (
            not self.settings.streaming
            or self.settings.model != "qwen-plus"
            or purpose not in {"generate_response", "verify_response"}
        ):
            raise Denied()
        # Only the final review of a replacement tail may borrow one unused
        # planning slot. Never spend the extra slot on prose or a business call.
        allowed = 5 if final_repair_audit and purpose == "verify_response" else 4
        if self.response_calls >= allowed or self.calls + self.response_calls >= 10:
            raise Unavailable("response_limit")
        self.response_calls += 1
        start = time.monotonic()
        status = "error"
        try:
            timeout = self.remaining(10 if purpose == "generate_response" else 4)
            async with asyncio.timeout(timeout) as timer:
                value = await fn()
            if timer.expired() or time.monotonic() - start >= timeout:
                raise TimeoutError
            status = "ok"
            return value
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except TimeoutError:
            status = "timeout"
            raise Unavailable("response_timeout") from None
        except Unavailable as e:
            status = _safe_code(e)
            raise
        finally:
            self.event("supervisor", self.settings.model, "chat", start, status, selection=purpose)

    def remaining(self, cap=8.0):
        seconds = min(cap, self.deadline - time.monotonic())
        if seconds < 0.08:
            raise Unavailable("deadline")
        return seconds

    def event(self, role, name, kind, start, status, **info):
        item = dict(
            role=role,
            name=name,
            kind=kind,
            ms=round((time.monotonic() - start) * 1000, 2),
            status=status,
            **info,
        )
        self.ledger.append(item)
        if trace := current_run.get():
            trace.agents.append(item)

    async def chat(self, role, fn):
        if role != "supervisor" and not self.settings.allows(role):
            raise Denied()
        if self.calls >= 6:
            raise Unavailable("chat_limit")
        self.calls += 1
        start = time.monotonic()
        result = "error"
        info = {}
        try:
            allowance = self.remaining(5.5)
            async with asyncio.timeout(allowance) as timer:
                response = await fn()
            # A driver may consume cancellation or finish during a delayed
            # timer tick. A late result cannot become a new authorization.
            if timer.expired() or time.monotonic() - start >= allowance:
                raise TimeoutError
            # The adapter has validated these enum values. Never persist the source span.
            from .model import Call

            if isinstance(response, Call):
                info["selection"] = response.name
                for field_name in (
                    "jobs",
                    "decision",
                    "basis",
                    "order",
                    "priority",
                    "scope",
                    "maps",
                    "missing",
                    "delivery",
                    "sessionUpdate",
                    "goal",
                    "weigh",
                    "siteAdvice",
                ):
                    if (
                        field_name in response.args.model_fields_set
                        # Only compare_homes has an enum priority. Plan uses
                        # the same key for a private, free-text tenant quote.
                        and (field_name != "priority" or response.name == "compare_homes")
                        and (v := getattr(response.args, field_name, None)) is not None
                    ):
                        info[field_name] = v
            result = "ok"
            return response
        except asyncio.CancelledError:
            result = "cancelled"
            raise
        except TimeoutError:
            result = "timeout"
            info.update(
                limitMs=round(1000 * allowance, 2),
                overdueMs=round(1000 * max(0.0, time.monotonic() - start - allowance), 2),
            )
            raise Unavailable("chat_timeout") from None
        except Denied:
            result = "blocked"
            raise
        except Unavailable as e:
            result = _safe_code(e)
            raise
        finally:
            self.event(role, self.settings.model, "chat", start, result, **info)

    async def read(self, role, name, fn: Callable[[], Awaitable[Any]], *, batch=0):
        if (
            not self.settings.allows(role)
            or name not in ACTIONS.get(role, set())
            or self.settings.housing_only
            and name not in {"search_homes", "inspect_home", "compare_homes"}
            or batch not in (0, 1)
            or (batch and name not in {"next_batch", "estimate_commute"})
            or (
                batch
                and name == "estimate_commute"
                and ("route", "estimate_commute", 0) not in self.attempted
            )
            or (batch and any(previous for _, _, previous in self.attempted))
        ):
            raise Denied()
        ticket = (role, name, batch)
        if self.tools >= 6 or ticket in self.attempted:
            raise Unavailable("no_progress")
        self.attempted.add(ticket)
        self.tools += 1
        start = time.monotonic()
        result = "error"
        facts = {}
        try:
            allowance = self.remaining(11)
            async with asyncio.timeout(allowance) as timer:
                value = await fn()
            # A driver may consume cancellation or finish during a delayed
            # timer tick. A late result cannot become a new authorization.
            if timer.expired() or time.monotonic() - start >= allowance:
                raise TimeoutError
            facts = tool_evidence(name, value)
            result = "ok"
            return value
        except asyncio.CancelledError:
            result = "cancelled"
            raise
        except TimeoutError:
            result = "timeout"
            facts.update(
                limitMs=round(1000 * allowance, 2),
                overdueMs=round(1000 * max(0.0, time.monotonic() - start - allowance), 2),
            )
            raise Unavailable("tool_timeout") from None
        except HTTPException as e:
            result = "blocked" if e.status_code in (401, 403, 409) else "unavailable"
            if e.status_code < 500:
                raise
            raise Unavailable("tool_unavailable") from None
        except ConnectionError:
            raise Unavailable("tool_unavailable") from None
        finally:
            self.event(role, name, "tool", start, result, **facts)
