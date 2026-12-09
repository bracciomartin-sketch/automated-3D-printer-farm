from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from common.backend_common.trace_context import (
    TRACE_ID_HEADER,
    reset_trace_id_token,
    set_trace_id_token,
    trace_id_for_incoming_request,
    reset_user_id_token,
    set_user_id_token,
)


class TraceIdMiddleware(BaseHTTPMiddleware):
    """
    Assigns one trace id per request (header X-Trace-ID or new UUID),
    stores it on request.state.trace_id and in a ContextVar for the whole call stack.
    Echoes the id on the response as X-Trace-ID.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        tid = trace_id_for_incoming_request(request)
        request.state.trace_id = tid
        token = set_trace_id_token(tid)
        try:
            response = await call_next(request)
            response.headers[TRACE_ID_HEADER] = tid
            return response
        finally:
            reset_trace_id_token(token)


class UserIdMiddleware(BaseHTTPMiddleware):
    """Expose the session user_id to ContextVar for logging."""

    async def dispatch(self, request: Request, call_next) -> Response:
        user_id = None
        token = set_user_id_token(None)
        try:
            if hasattr(request, "session"):
                user = request.session.get("user")
                if isinstance(user, dict):
                    user_id = user.get("id") or user.get("user_id")
            request.state.user_id = user_id
            reset_user_id_token(token)
            token = set_user_id_token(user_id)
            response = await call_next(request)
            return response
        finally:
            reset_user_id_token(token)
