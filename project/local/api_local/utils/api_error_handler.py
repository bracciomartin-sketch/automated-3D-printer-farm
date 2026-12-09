import json as jsonlib
import uuid
from typing import Optional, Union, Dict, Any, List
import httpx

from utils.local_common_exceptions import APIError
from utils.flow_log import err

DEFAULT_TIMEOUT = httpx.Timeout(connect=30.0, read=30.0, write=30.0, pool=30.0)
DEFAULT_RETRY = 1
TRACE_ID_HEADER = "X-Trace-ID"

def _get_current_trace_id() -> Optional[str]:
    # Placeholder for context-based trace ID if needed
    return None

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
    ctx = _get_current_trace_id()
    if ctx:
        return ctx
    return str(uuid.uuid4())

def _build_headers(headers: Optional[Dict[str, str]], trace_id: str) -> Dict[str, str]:
    if headers is None:
        headers = {}
    headers[TRACE_ID_HEADER] = trace_id
    return headers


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
    return_error_response: bool = False,
    trace_id: Optional[str] = None,
) -> Any:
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

    for attempt in range(DEFAULT_RETRY + 1):
        try:
            response = await client.request(method, endpoint, **request_kwargs)
            try:
                if not response.text and response.status_code < 400:
                    body = {"message": "Success", "status_code": response.status_code}
                else:
                    body = response.json()

            except jsonlib.JSONDecodeError:
                if response.status_code < 400:
                    body = {"message": response.text} if response.text else {}
                else:
                    snippet = (response.text or "")[:800]

                    raise APIError(
                        message=(
                            f"{method} {endpoint}: empty or non-JSON body (HTTP {response.status_code}): "
                            f"{snippet!r}"
                        ),
                        code="API_ERROR",
                        status_code=response.status_code if response.status_code >= 400 else 502,
                        trace_id=trace_id,
                    ) from None
            return body

        # --------------------------------------------------------
        # Timeout
        # --------------------------------------------------------
        except httpx.TimeoutException as e:
            err("API REQUEST", "TimeoutException", error=str(e), attempt=attempt + 1)

            if attempt < DEFAULT_RETRY:
                continue
            raise APIError(
                message=str(e),
                code="API_ERROR",
                status_code=408,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Connection Problems
        # --------------------------------------------------------
        except httpx.ConnectError as e:
            err("API REQUEST", "ConnectError", error=str(e), attempt=attempt + 1)

            if attempt < DEFAULT_RETRY:
                continue
            raise APIError(
                message=str(e),
                code="API_ERROR",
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

            raise APIError(
                message=str(e),
                code="API_ERROR",
                status_code=e.response.status_code,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Other request errors
        # --------------------------------------------------------
        except httpx.RequestError as e:
            err("API REQUEST", "RequestError", error=str(e))

            raise APIError(
                message=str(e),
                code="API_ERROR",
                status_code=500,
                error=e,
                trace_id=trace_id,
            ) from e
        # --------------------------------------------------------
        # Unexpected errors
        # --------------------------------------------------------
        except Exception as e:
            err("API REQUEST", "Unhandled request error", error=str(e))
            
            # Rethrow if it's already an APIError
            if isinstance(e, APIError):
                raise
                
            raise APIError(
                message=str(e),
                code="API_ERROR",
                status_code=500,
                error=e,
                trace_id=trace_id,
            ) from e

async def api_get(client: httpx.AsyncClient, endpoint: str, **kwargs):
    # Backward compatibility: remove unsupported kwargs
    kwargs.pop("raise_on_error", None)
    kwargs.pop("return_error_response", None)
    
    return await handle_api_request(
        client=client,
        method="GET",
        endpoint=endpoint,
        **kwargs,
    )

async def api_post(client: httpx.AsyncClient, endpoint: str, **kwargs):
    # Backward compatibility: remove unsupported kwargs
    kwargs.pop("raise_on_error", None)
    kwargs.pop("return_error_response", None)
    
    return await handle_api_request(
        client=client,
        method="POST",
        endpoint=endpoint,
        **kwargs,
    )
