"""The standalone demo supports two tenants per browser and no production logins."""

from __future__ import annotations

import re
import secrets
from contextvars import ContextVar

from fastapi import HTTPException, Request, Response

active_profile: ContextVar[str | None] = ContextVar("active_profile", default=None)
PROFILES = {"a": "甲", "b": "乙"}


def request_owner(request: Request) -> str:
    """In platform mode only a subject verified by /api/me is trusted."""
    if request.app.state.source == "enjoyrent":
        return request.state.platform_owner
    return request.cookies.get("ra_device", "")


def require_active(profile: str) -> None:
    active = active_profile.get()
    if active is not None and active != profile:
        raise HTTPException(404, "找不到当前会话，请重新开始。")


def set_device(
    response: Response, value: str, *, profile: str | None = None, secure: bool = False
) -> str:
    """Select an isolated synthetic identity, never accept an owner in a request body."""
    device = (
        value if re.fullmatch(r"[\w-]{43}", value, flags=re.ASCII) else secrets.token_urlsafe(32)
    )
    if profile is None and active_profile.get() is not None and device != value:
        raise HTTPException(409, "设备身份已失效，请重新选择租客。")
    options = dict(
        httponly=True, secure=secure, samesite="strict", max_age=604800, path="/api/agent/v1"
    )
    # An earlier session POST may finish after another tab has activated
    # a different tenant. A read of a valid owner must not rewrite that cookie.
    if profile is not None or device != value:
        response.set_cookie("ra_device", device, **options)
    if profile is not None:
        response.set_cookie("ra_profile", "a" if profile == "甲" else "b", **options)
    return device
