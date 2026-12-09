from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from utils.trace_context import (
    TRACE_ID_HEADER,
    reset_trace_id_token,
    set_trace_id_token,
    trace_id_for_incoming_request,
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
