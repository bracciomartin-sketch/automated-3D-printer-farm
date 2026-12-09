"""
Request-scoped trace ID (asyncio-safe via contextvars).

Set once per HTTP request by TraceIdMiddleware; read with get_current_trace_id().
Outbound HTTP clients should pass explicit trace_id or rely on this context.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from typing import Any, Optional

from starlette.requests import Request

TRACE_ID_HEADER = "X-Trace-ID"

_trace_id_var: ContextVar[Optional[str]] = ContextVar("request_trace_id", default=None)
_user_id_var: ContextVar[Optional[Any]] = ContextVar("request_user_id", default=None)


def get_current_trace_id() -> Optional[str]:
    return _trace_id_var.get()


def set_trace_id_token(trace_id: str) -> Token[Optional[str]]:
    """Returns a token for reset_trace_id_token (use in middleware try/finally)."""
    return _trace_id_var.set(trace_id)


def reset_trace_id_token(token: Token[Optional[str]]) -> None:
    _trace_id_var.reset(token)


def get_current_user_id() -> Optional[Any]:
    """Set per-request from auth (e.g. Depends) via set_user_id_token / reset_user_id_token."""
    return _user_id_var.get()


def set_user_id_token(user_id: Optional[Any]) -> Token[Optional[Any]]:
    return _user_id_var.set(user_id)


def reset_user_id_token(token: Token[Optional[Any]]) -> None:
    _user_id_var.reset(token)


def trace_id_for_incoming_request(request: Request) -> str:
    """Header if present, else a new UUID (call once at request entry)."""
    h = request.headers.get(TRACE_ID_HEADER)
    if h and str(h).strip():
        return str(h).strip()
    return str(uuid.uuid4())
