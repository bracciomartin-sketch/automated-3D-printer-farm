# ============================================================================
# SQL alchemy custom exceptions
# ============================================================================

import inspect
import traceback
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from common.backend_common.trace_context import get_current_trace_id




def _redact_headers(headers: Dict[str, Any]) -> Dict[str, Any]:
    redacted: Dict[str, Any] = {}
    for key, value in headers.items():
        if key.lower() in {"x-api-key","authorization","proxy-authorization",}:
            redacted[key] = "[redacted]"
        else:
            redacted[key] = value
    return redacted




def _get_caller_location() -> Dict[str, Any]:
    # """Get the exact location where the AppError is raised/created."""
    try:
        stack = inspect.stack()
        for frame_info in stack:
            # Skip this file and python core internals
            if "custom_exceptions.py" not in frame_info.filename and "logging" not in frame_info.filename:
                return {
                    "file": frame_info.filename,
                    "line": frame_info.lineno,
                    "function": frame_info.function,
                    "line_text": frame_info.code_context[0].strip() if frame_info.code_context else "",
                }
    except Exception:
        pass
    return {}



class AppError(Exception):
    def __init__(
        self,
        error_message: str = "App Error", # message of the error
        error_code: str = "APP_ERROR", # code of the error
        status_code: int = 500, # status code of the error
        error_type: str = "APP_ERROR", # type of the error
        error: Exception | None = None, # original exception
        trace_id: Optional[str] = None,
        notify_admin: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(error_message)
        self.error_message = error_message
        self.error_code = error_code
        self.error_type = error_type
        self.status_code = status_code
        self.error = error
        self.notify_admin = notify_admin
        self.details = details
        self.trace_id = trace_id if trace_id else get_current_trace_id()
        self.timestamp = datetime.now(timezone.utc)
        # Location where the error was instantiated    
        self.location = _get_caller_location()
        #print("Location: ", self.location)

    def __str__(self) -> str:
        return self.error_message or self.error_code or super().__str__()

    # -------------------------
    # Serialization
    # -------------------------
    def to_error_popup(self) -> dict:
        payload = {
            "error_code": self.error_code,
            "error_message": self.error_message,
            "error_type": self.error_type,
            "trace_id": self.trace_id,
            "timestamp": self.timestamp.isoformat(),
            "notify_admin": self.notify_admin,
        }
        return payload
    
    def to_return_info(self) -> dict:
        payload = {
            "error_code": self.error_code,
            "error_message": self.error_message,
            "trace_id": self.trace_id,
            "timestamp": self.timestamp.isoformat(),
        }
        return payload
 

class DBError(AppError):
    def __init__(
        self,
        error_message: str,
        error_code: str = "DB_ERROR",
        status_code: int = 500,
        error: Exception | None = None,
        trace_id: Optional[str] = None,
        notify_admin: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ):
        self.error_type = "DB_ERROR"
        self.db_transaction_info = None
        
        # Pass a single `code` to AppError — callers use specific codes like
        # DB_INSERT_TEMPORARY_QUEUE_ROW_FAILED; forwarding **kwargs alongside
        # a literal code= duplicates the keyword and raises TypeError.
        super().__init__(
            error_message=error_message,
            error_code=error_code,
            status_code=status_code,
            error_type=self.error_type,
            error=error,
            trace_id=trace_id,
            notify_admin=notify_admin,
            details=details,
        )

        if error:
            duration_ms = None
            resp = getattr(error, "response", None)
            if resp is not None:
                elapsed = getattr(resp, "elapsed", None)
                if elapsed is not None:
                    try:
                        duration_ms = int(elapsed.total_seconds() * 1000)
                    except Exception:
                        duration_ms = None
            self.db_transaction_info = {
                "query": getattr(error, "statement", None),
                "params": getattr(error, "params", None),
                "duration_ms": duration_ms,
                "error_type": type(error).__name__,
                "root_error": str(getattr(error, "orig", error)),
            }
            #print("DB transaction info: ", self.db_transaction_info)
            #print("Location: ", self.location)

        


        
class APIError(AppError):
    def __init__(
        self,
        error_message: str,
        error_code: str = "API_ERROR",
        status_code : int = 500,
        error: Exception | None = None,
        trace_id: Optional[str] = None,
        notify_admin: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ):
        self.error_type = "API_ERROR"
        self.api_request_info = None
        super().__init__(
            error_message=error_message,
            error_code=error_code,
            error_type=self.error_type,
            status_code=status_code,
            error=error,
            trace_id=trace_id,
            notify_admin=notify_admin,
            details=details,
        )
        # Get API request data (timeouts/connect errors have request but no response)
        if error and hasattr(error, "request") and error.request is not None:
            resp = getattr(error, "response", None)
            self.api_request_info = {
                "method": error.request.method,
                "url": str(error.request.url),
                "request_headers": _redact_headers(dict(error.request.headers)),
                "error_type": type(error).__name__,
            }
            if resp is not None:
                self.api_request_info.update(
                    {
                        "status_code": resp.status_code,
                        "response_headers": _redact_headers(dict(resp.headers)),
                        "response_body": (resp.text or "")[:1000],
                        "duration_ms": int(resp.elapsed.total_seconds() * 1000),
                    }
                )
            else:
                self.api_request_info["status_code"] = None
                self.api_request_info["response_headers"] = None
                self.api_request_info["response_body"] = None
                self.api_request_info["duration_ms"] = None
            #print("API request info: ", self.api_request_info)
            #print("Location: ", self.location)
            
        
            

class WorkflowError(AppError):
    def __init__(
        self,
        error_message: str,
        error_code: str = "WORKFLOW_ERROR",
        status_code : int = 500,
        error: Exception | None = None,
        trace_id: Optional[str] = None,
        notify_admin: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ):
        self.error_type = "WORKFLOW_ERROR"
        super().__init__(
            error_message=error_message,
            error_code=error_code,
            status_code=status_code,
            error_type=self.error_type,
            error=error,
            trace_id=trace_id,
            notify_admin=notify_admin,
            details=details,
        )
        #print("Location: ", self.location)
        self.workflow_info = None


