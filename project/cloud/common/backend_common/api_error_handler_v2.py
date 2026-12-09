import json as jsonlib

from fastapi import HTTPException
from datetime import datetime
from typing import Optional, Union, Dict, Any, List, Tuple, cast
from common.backend_common.custom_exceptions import (
    APIError,
    DBError,
    AppError,
    WorkflowError,
)
from common.backend_common.flow_log import flow, err, ok, flow_end, api, api_end
import httpx
from sqlalchemy.ext.asyncio import AsyncSession
import uuid
from fastapi import Request
from common.backend_common.trace_context import get_current_trace_id
from fastapi.responses import JSONResponse



DEFAULT_TIMEOUT = httpx.Timeout(connect=3.0, read=3.0, write=3.0, pool=3.0)
DEFAULT_RETRY = 1
TRACE_ID_HEADER = "X-Trace-ID"

"""async def api_error_handler(request: Request, exc: APIError):

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_type": exc.error_type,
            "error": exc.error_code,
            "message": exc.message,
            "trace_id": exc.trace_id,
            "path": str(request.url),
        },
    )"""
    
"""async def db_error_handler(request: Request, exc: DBError):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error_type": exc.error_type,
            "error": exc.error_code,
            "message": exc.message,
            "trace_id": exc.trace_id,
            "path": str(request.url),
        },
    )"""
def _trace_id(trace_id: Optional[Any]) -> str:
    if isinstance(trace_id, str) and trace_id:
        return trace_id
    if trace_id is not None and hasattr(trace_id, "headers"):
        try:
            header_value = trace_id.headers.get(TRACE_ID_HEADER)
            if header_value:
                return header_value
        except Exception:
            pass
        try:
            st = getattr(trace_id, "state", None)
            if st is not None and getattr(st, "trace_id", None):
                return st.trace_id
        except Exception:
            pass
    ctx = get_current_trace_id()
    if ctx:
        return ctx
    return str(uuid.uuid4())

def _build_headers(
    headers: Optional[Dict[str, str]],
    trace_id: str,
) -> Dict[str, str]:
    if headers is None:
        headers = {}
    headers[TRACE_ID_HEADER] = trace_id
    return headers


def _error_details_from_body(body: Any) -> Optional[Dict[str, Any]]:
    """Extract optional ``details`` from FastAPI-style ``{\"detail\": {...}}``."""
    if not isinstance(body, dict):
        return None
    detail = body.get("detail")
    if not isinstance(detail, dict):
        return None
    raw = detail.get("details")
    if isinstance(raw, dict):
        return cast(Dict[str, Any], raw)
    return None


def _http_error_body_to_message(body: Any) -> Tuple[str, str]:
    """Turn a JSON error body (e.g. FastAPI ``{\"detail\": ...}``) into (message, code)."""
    default_code = "API_ERROR_HTTP_STATUS"
    
    if isinstance(body, dict) and "detail" in body:
        detail = body["detail"]
        if isinstance(detail, str):
            return detail, default_code
        if isinstance(detail, dict):
            if "error_message" in detail:
                return str(detail["error_message"]), str(detail.get("error_code", default_code))
        try:
            return jsonlib.dumps(detail, default=str), default_code
        except Exception:
            return str(detail), default_code
            
    if isinstance(body, dict) and "error_message" in body:
        return str(body["error_message"]), str(body.get("error_code", default_code))

    try:
        return jsonlib.dumps(body, default=str), default_code
    except Exception:
        return str(body), default_code

"""async def _log_error(
    *,
    message: str,
    endpoint: str,
    method: str,
    error: Exception,
    trace_id: str,
    db_session: Optional["AsyncSession"],
    status_code: Optional[int] = None,
    request_body: Optional[Any] = None,
    response_text: Optional[str] = None,
):
    
    # 1. Log error in the Log file
    # 2. Log error in the database
    pass"""
   
   
   
    
async def handle_api_request(
    client: httpx.AsyncClient,
    method: str,
    endpoint: str,
    *,
    json: Optional[Union[Dict[str, Any], List[Any]]] = None,
    data: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    files: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: Optional[httpx.Timeout] = None,
    retries: Optional[int] = None,
    return_error_response: bool = False,
    trace_id: Optional[str] = None,
    db_session: Optional["AsyncSession"] = None,
) -> Any:
    """If ``return_error_response`` is False (default), ``APIError`` is raised for HTTP 4xx/5xx.
    If True, the parsed JSON body is returned so the caller can inspect errors (e.g. LocalAPI bridges).
    """
    method = method.upper()
    trace_id = _trace_id(trace_id)

    request_kwargs = {
        "headers": _build_headers(headers, trace_id),
        "timeout": timeout or DEFAULT_TIMEOUT,
        "params": params,
        "json": json,
        "data": data,
        "files": files,
    }

    # Remove None values (httpx cleaner request)
    request_kwargs = {k: v for k, v in request_kwargs.items() if v is not None}
    retry_count = DEFAULT_RETRY if retries is None else retries

    for attempt in range(retry_count + 1):
        try:
            api(f"{method} {endpoint}", "-----")
            print("Method:", method)
            print("Endpoint:", endpoint)
            response = await client.request(method, endpoint, **request_kwargs)
            try:
                body = response.json()
                # Log success vs error clearly (JSON parses for both; status decides outcome).
                if response.status_code >= 400:
                    err("Response", "HTTP error body", status_code=response.status_code, body=body)
                else:
                    ok("Response", "", body=body)
                api_end(f"Status response:{response.status_code}")

            except jsonlib.JSONDecodeError:
                snippet = (response.text or "")[:800]
                api_end(f"Status response:{response.status_code}")

                raise APIError(
                    error_message=(
                        f"{method} {endpoint}: empty or non-JSON body (HTTP {response.status_code}): "
                        f"{snippet!r}"
                    ),
                    error_code="API_ERROR",
                    status_code=response.status_code if response.status_code >= 400 else 502,
                    trace_id=trace_id,
                ) from None
            if response.status_code >= 400:
                if return_error_response:
                    return body
                msg, code = _http_error_body_to_message(body)
                err_details = _error_details_from_body(body)
                if not (msg and str(msg).strip()):
                    if not code or code == "API_ERROR_HTTP_STATUS":
                        msg = f"Upstream request failed (HTTP {response.status_code})"
                        code = code or "API_ERROR_HTTP_STATUS"
                    else:
                        msg = ""
                log_detail = msg[:500] if msg else code
                err(
                    "API REQUEST",
                    "HTTP error response",
                    status_code=response.status_code,
                    detail=log_detail,
                )
                raise APIError(
                    error_message=msg,
                    error_code=code,
                    status_code=response.status_code,
                    trace_id=trace_id,
                    details=err_details,
                ) from None
            return body
        # --------------------------------------------------------
        # Timeout
        # --------------------------------------------------------
        except httpx.TimeoutException as e:
            err("API REQUEST", "TimeoutException", error=str(e), attempt=attempt + 1)
            api_end("Status response: (timeout, no response)")

            if attempt < retry_count:
                continue
            raise APIError(
                error_message=str(e),
                error_code="API_ERROR",
                status_code=408,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Connection Problems
        # --------------------------------------------------------
        except httpx.ConnectError as e:
            err("API REQUEST", "ConnectError", error=str(e), attempt=attempt + 1)
            api_end("Status response: (connect error, no response)")

            if attempt < retry_count:
                continue
            raise APIError(
                error_message=str(e),
                error_code="API_ERROR",
                status_code=500,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # HTTP Errors (4xx / 5xx)
        # --------------------------------------------------------
        except httpx.HTTPStatusError as e:
            try:
                detail = e.response.json()
            except Exception:
                detail = (e.response.text or "")[:500]
            err("API REQUEST", "HTTPStatusError", status_code=e.response.status_code, detail=detail)
            api_end(f"Status response:{response.status_code}")
            
            raise APIError(
                error_message=str(e),
                error_code="API_ERROR",
                status_code=e.response.status_code,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Other request errors
        # --------------------------------------------------------
        except httpx.RequestError as e:
            err("API REQUEST", "RequestError", error=str(e))
            api_end("Status response: (request error, no response)")

            raise APIError(
                error_message=str(e),
                error_code="API_ERROR",
                status_code=500,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Unexpected errors (must not swallow APIError raised above)
        # --------------------------------------------------------
        except APIError:
            raise
        except Exception as e:
            err(
                "API REQUEST",
                "Unhandled request error",
                error=str(e) or repr(e),
            )
            sc = getattr(locals().get("response", None), "status_code", None)
            api_end(f"Status response:{sc}")

            raise APIError(
                error_message=str(e) or repr(e),
                error_code="API_ERROR",
                status_code=500,
                error=e,
                trace_id=trace_id,
            ) from e
        
async def api_get(client: httpx.AsyncClient, endpoint: str, **kwargs):
    return await handle_api_request(
        client=client,
        method="GET",
        endpoint=endpoint,
        **kwargs,
    )


async def api_post(client: httpx.AsyncClient, endpoint: str, **kwargs):
    return await handle_api_request(
        client=client,
        method="POST",
        endpoint=endpoint,
        **kwargs,
    )