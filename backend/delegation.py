"""Gateway-only trust boundary. A platform request never forwards a browser access token."""
from __future__ import annotations

import logging
import os
import time
from collections import OrderedDict
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from threading import Lock
from uuid import UUID

import jwt
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import HTTPException

request_id = ContextVar("gateway_request_id", default="-")
logger = logging.getLogger("uvicorn.error")
_used: OrderedDict[str, float] = OrderedDict()
_lock = Lock()


@lru_cache(maxsize=2)
def _authority(directory):
    key = load_pem_public_key((Path(directory) / "public/gateway.pem").read_bytes())
    if getattr(key, "key_size", 0) < 2048:
        raise ValueError("弱密钥")
    return key


def _uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError
    return value


def verify(request):
    env = os.getenv("RENT_ENV")
    keys = os.getenv("MS_KEY_DIR")
    if env not in ("dev", "test", "bench", "exercise", "prod") or not keys:
        raise HTTPException(503, "助手身份校验未配置。")
    try:
        raw = request.headers.getlist("x-er-delegation")
        if len(raw) != 1 or len(raw[0]) > 6144 or request.headers.get("authorization"):
            raise ValueError
        token = raw[0]
        if jwt.get_unverified_header(token).get("kid") != "gateway":
            raise ValueError
        claims = jwt.decode(
            token,
            _authority(keys),
            algorithms=["RS256"],
            issuer=f"erms/{env}/gateway",
            audience=f"erms/{env}/agent",
            options={"require": ["iat", "exp", "sub", "jti", "sid", "scope", "requestId"]},
        )
        path = request.scope["raw_path"].decode("ascii")
        trace = _uuid(claims["requestId"])
        jti = _uuid(claims["jti"])
        _uuid(claims["sid"])
        if (
            claims.get("token_use") != "delegate"
            or claims["scope"] != f"{request.method} {path}"
            or not 0 < claims["exp"] - claims["iat"] <= 90
            or trace != request.headers.get("x-request-id")
            or int(claims["sub"]) <= 0
            or "TENANT" not in claims.get("roles", [])
        ):
            raise ValueError
        with _lock:
            cutoff = time.monotonic() - 92
            while _used and next(iter(_used.values())) < cutoff:
                _used.popitem(last=False)
            if jti in _used or len(_used) >= 50000:
                raise ValueError
            _used[jti] = time.monotonic()
        request.state.delegate_until = time.monotonic() + max(0, claims["exp"] - time.time())
        return f"enjoyrent:{int(claims['sub'])}:", token, trace
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, UnicodeError):
        raise HTTPException(401, "请从享租客登录后重新进入。") from None
    except OSError:
        raise HTTPException(503, "助手身份校验暂不可用。") from None
