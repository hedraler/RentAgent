"""FastAPI routes for simulated appointments. Identity comes only from the session."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Cookie, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from .. import catalog, contracts
from ..messages import card
from .provider import DemoBookings
from .service import BookingService

Version = Annotated[int, Field(strict=True, ge=1)]
Token = Annotated[str, Field(min_length=20, max_length=120, pattern="^[a-zA-Z0-9_-]+$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Preview(Body):
    messageId: str | None = Field(None, max_length=80)
    unitId: str = Field(min_length=1, max_length=64)
    slot: str = Field(min_length=1, max_length=48)
    version: int = Field(strict=True, ge=0)


class LegacyDecision(Body):
    draftId: UUID
    confirmationToken: Token
    draftVersion: Version | None = None


class Dismiss(Body):
    draftVersion: Version
    confirmationToken: Token | None = None


class Confirm(Dismiss):
    confirmationToken: Token


class Withdraw(Body):
    confirmed: StrictBool

    @field_validator("confirmed")
    @classmethod
    def explicit_confirmation(cls, value):
        if not value:
            raise ValueError("请明确确认撤回申请。")
        return value


def _valid_slots(times) -> bool:
    """Validate the entire MCP batch before matching published slots by exact string."""
    if not isinstance(times, list) or len(times) > 4:
        return False
    for value in times:
        if not isinstance(value, str):
            return False
        try:
            slot = datetime.fromisoformat(value)
        except ValueError:
            return False
        if slot.tzinfo != catalog.SHANGHAI or value != slot.isoformat(timespec="seconds"):
            return False
    return len(set(times)) == len(times)


def install_booking(app, store, prefix, *, clock=None, provider=None):
    provider = provider or DemoBookings(clock or (lambda: datetime.now(catalog.SHANGHAI)))
    service = BookingService(store, provider)
    app.state.booking = service

    @app.get(
        prefix + "/sessions/{sid}/slots/{uid}",
        responses=contracts.responses(contracts.Slots, booking=True),
    )
    async def slots(sid: str, uid: str, ra_device: str = Cookie(""), messageId: str | None = None):
        def read_slots(published=None):
            with store.transaction() as db:
                view = store.read(db, ra_device, sid)
                if messageId:
                    card(view, messageId, uid)
                elif uid not in {u["unitId"] for u in view["units"]}:
                    raise HTTPException(409, "请先选择当前列表里的房源。")
                if published is not None:
                    return provider.available(db, ra_device + view["profile"], uid, published)

        # Never hold a transaction over an MCP call. Recheck the session on return.
        await asyncio.to_thread(read_slots)
        kwargs = {"now_iso": clock().isoformat()} if clock else {}
        try:
            times = await asyncio.wait_for(
                catalog.read_tool("list_viewing_slots", unit_id=uid, **kwargs),
                timeout=5,
            )
        except (TimeoutError, ConnectionError) as exc:
            raise HTTPException(503, "时段暂时无法核验，请稍后重试。") from exc
        if not _valid_slots(times):
            raise HTTPException(503, "时段暂时无法核验，请稍后重试。")
        return {
            "slots": await asyncio.to_thread(read_slots, times),
            "timezone": "Asia/Shanghai",
            "simulated": True,
        }

    @app.get(
        prefix + "/sessions/{sid}/calendar",
        responses=contracts.responses(contracts.Calendar, booking=True),
    )
    def calendar(sid: str, ra_device: str = Cookie("")):
        return service.calendar(ra_device, sid)

    @app.post(
        prefix + "/sessions/{sid}/drafts",
        responses=contracts.responses(contracts.SessionView, booking=True),
    )
    def preview(sid: str, body: Preview, ra_device: str = Cookie("")):
        return service.preview(ra_device, sid, body)

    @app.post(
        prefix + "/sessions/{sid}/bookings/{request_id}/withdraw",
        responses=contracts.responses(contracts.Withdrawal, booking=True),
    )
    def withdraw(sid: str, request_id: UUID, body: Withdraw, ra_device: str = Cookie("")):
        return service.withdraw(ra_device, sid, request_id)

    @app.post(
        prefix + "/sessions/{sid}/drafts/{action}",
        responses=contracts.responses(contracts.SessionView, booking=True, pending=True),
    )
    def decide(
        sid: str,
        action: Literal["confirm", "dismiss"],
        body: LegacyDecision,
        ra_device: str = Cookie(""),
    ):
        return service.decide(
            ra_device,
            str(body.draftId),
            action,
            body.confirmationToken,
            body.draftVersion,
            sid,
        )

    @app.post(
        prefix + "/booking-drafts/{draft_id}/confirm",
        responses=contracts.responses(contracts.SessionView, booking=True, pending=True),
    )
    def confirm(draft_id: UUID, body: Confirm, ra_device: str = Cookie("")):
        return service.decide(
            ra_device,
            str(draft_id),
            "confirm",
            body.confirmationToken,
            body.draftVersion,
        )

    @app.post(
        prefix + "/booking-drafts/{draft_id}/dismiss",
        responses=contracts.responses(contracts.SessionView, booking=True),
    )
    def dismiss(draft_id: UUID, body: Dismiss, ra_device: str = Cookie("")):
        return service.decide(
            ra_device,
            str(draft_id),
            "dismiss",
            body.confirmationToken,
            body.draftVersion,
        )

    @app.get(
        prefix + "/booking-operations/{op_id}",
        responses=contracts.responses(contracts.Operation, booking=True),
    )
    def operation(op_id: UUID, ra_device: str = Cookie("")):
        return service.operation(ra_device, str(op_id))

    return service
