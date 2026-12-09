# ============================================================================
# SQL alchemy custom exceptions
# ============================================================================

import traceback
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import Request


# UNUSED (auto-commented): _exception_traceback_str
# def _exception_traceback_str(exc: BaseException) -> str:
    # """Traceback text derived from the exception (safe after leaving `except`)."""
    # return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


# UNUSED (auto-commented): _extract_trace_location
# def _extract_trace_location(exc: BaseException) -> Dict[str, Any]:
    # tb = exc.__traceback__
    # if not tb:
        # return {}
    # frames = traceback.extract_tb(tb)
    # if not frames:
        # return {}
    # last = frames[-1]
    # return {
        # "file": last.filename,
        # "line": last.lineno,
        # "function": last.name,
        # "line_text": last.line,
    # }


class AppError(Exception):
    def __init__(
        self,
        message: str = "App Error", # message of the error
        code: str = "APP_ERROR", # code of the error
        status_code: int = 500, # status code of the error
        details: Optional[Dict[str, Any]] = None, # Specific details of the error
        error: Exception | None = None, # original exception
        trace_id: Optional[str] = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details: Dict[str, Any] = details.copy() if details else {}
        self.error = error
        
        # We don't want a circular import, so we fetch trace ID lazily if not provided
        if trace_id:
            self.trace_id = trace_id
        else:
            try:
                from utils.api_error_handler import _get_current_trace_id
                self.trace_id = _get_current_trace_id()
            except ImportError:
                self.trace_id = None
                
        self.timestamp = datetime.now(timezone.utc)

        # auto enrich from exception
        if error:
            self.details.update(self._extract_exception(error))

    # -------------------------
    # Exception extraction
    # -------------------------
    def _extract_exception(self, e: Exception) -> Dict[str, Any]:
        return {
            "error_type": type(e).__name__,
            "error_message": str(e),
            "args": getattr(e, "args", None),
            "module": type(e).__module__,
            "traceback": _exception_traceback_str(e),
            "cause": repr(e.__cause__) if e.__cause__ else None,
            "context": repr(e.__context__) if e.__context__ else None,
        }

    # -------------------------
    # Serialization
    # -------------------------
    def data(self) -> dict:
        return {
            "error": self.code,
            "message": self.message,
            "details": self.details,
            "trace_id": self.trace_id,
            "timestamp": self.timestamp.isoformat(),
        }

    def to_dict(self) -> dict:
        return self.data()

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
"""

        message: str = "App Error", # message of the error
        code: str = "APP_ERROR", # code of the error
        status_code: int = 500, # status code of the error
        details: Optional[Dict[str, Any]] = None, # Specific details of the error
        error: Exception | None = None, # original exception
        trace_id: Optional[str] = None,

"""
        
class APIError(AppError):
    def __init__(
        self,
        message: str,
        status_code : int = 500,
        code: str = "API_ERROR",
        error: Exception | None = None,
        trace_id: Optional[str] = None,
    ):
        super().__init__(
            message=message,
            code=code,
            status_code=status_code,
            error=error,
            trace_id=trace_id,
        )

        if error:
            self.details.update(self._extract_http_error(error))
            
            
    def extract_request_info(request: Request):
        return {
            "method": request.method,
            "url": str(request.url),
            "path": request.url.path,
            "query": dict(request.query_params),
            "client_ip": request.client.host,
            "headers": dict(request.headers),
        }


    def _extract_http_error(self, e: Exception) -> dict:
        req = getattr(e, "request", None)
        resp = getattr(e, "response", None)

        error_data = {
            "method": getattr(req, "method", None),
            "url": str(req.url) if req else None,
            "status_code": getattr(resp, "status_code", None),
            "response_text": getattr(resp, "text", None),
            "response_json": self._safe_json(resp),
            "traceback": _exception_traceback_str(e),
        }
        return error_data
    def _safe_json(self, resp):
        if not resp:
            return None
        try:
            return resp.json()
        except Exception:
            return None
        
class WorkflowError(AppError):
    def __init__(
        self,
        message: str = "Workflow Error",
        status_code : int = 500,
        code: str = "WORKFLOW_ERROR",
        error: Exception | None = None,
        trace_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            message=message,
            code=code,
            status_code=status_code,
            details=details,
            error=error,
            trace_id=trace_id,
        )
        if error:
            self.details.update(self._extract_exception(error))

