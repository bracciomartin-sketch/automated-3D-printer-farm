"""
Structured JSONL logging: pipeline steps and errors share one file.

Call configure_step_logging() once at app startup (each API main.py).
- log_step() for pipeline steps (success_code OK / WARN_* / …).
- log_error() appends a structured error line with phase "error" and ERR success_code.

Env: FABLAB_STEP_LOG_TZ or TZ (IANA, e.g. Europe/Brussels) for timestamps; default Europe/Brussels.
"""

from __future__ import annotations
import inspect
import json
import os
import threading
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from zoneinfo import ZoneInfo

from common.backend_common.trace_context import get_current_trace_id, get_current_user_id
from common.backend_common.custom_exceptions import APIError, DBError, WorkflowError, AppError
_lock = threading.Lock()
_log_path: Optional[Path] = None



def configure_step_logging(
    log_path: Path | str | None = None,
) -> None:
    """Set the JSONL file path for records.

    If ``log_path`` is omitted, uses env ``FABLAB_STEP_LOG_FILE`` (absolute path inside containers).
    """
    global _log_path
    if log_path is not None:
        p = Path(log_path)
    elif os.environ.get("FABLAB_STEP_LOG_FILE"):
        p = Path(os.environ["FABLAB_STEP_LOG_FILE"])
    else:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    _log_path = p


def log_data_in_file(data: Dict[str, Any]) -> None:
    if _log_path is None:
        return
    try:
        with _lock:
            with _log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(data) + "\n")
    except Exception:
        pass



def get_step_log_path() -> Optional[Path]:
    return _log_path


def _step_log_tz() -> ZoneInfo:
    name = ("Europe/Brussels").strip()
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _json_dumps(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, default=str, ensure_ascii=True)


def _write_record(record: Dict[str, Any]) -> None:
    if _log_path is None:
        return
    line = _json_dumps(record) + "\n"
    try:
        with _lock:
            with _log_path.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def get_source(stack_depth: int = 2) -> str:
    """
    Resolve the filename.function where the log function was called.

    stack_depth=2 returns the caller of log_step/log_error:
    get_source -> log_* -> call_site.
    """
    frame = inspect.currentframe()
    for _ in range(max(stack_depth, 0)):
        if frame is None or frame.f_back is None:
            break
        frame = frame.f_back
    if frame is None:
        return ""
    filename = os.path.basename(frame.f_code.co_filename)
    function_name = frame.f_code.co_name
    return f"{filename}.{function_name}"


async def log_step(
    step: Optional[str] = None,
    phase: Optional[str] = None,
    success_code: Optional[str] = "OK",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    source: Optional[str] = None,
    message: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Append one JSON line with: timestamp, trace_id, success_code, phase, step,
    user_id (explicit, else ContextVar), optional source.
    """
    
    """
    step: 
    
    """
    # 01. Check if the log path is set for API service (Done at start with config function)
    if _log_path is None:
        return
    
    # 1. Get folder and file name where the log_step function was called
    if source is None:
        source = get_source(stack_depth=3)
        
    # 2. Get trace id 
    tid = trace_id if trace_id is not None else get_current_trace_id()
    if not tid:
        tid = str(uuid.uuid4())
    # 3. Get user id
    uid = user_id if user_id is not None else get_current_user_id()
    
    
    

    #G 4.et right UTC timezone
    tz = _step_log_tz()
    now = datetime.now(tz)
    
    
    
    
    record: Dict[str, Any] = {
        "success_code": success_code,
        "time_stamp": now.isoformat(),
        "source": source,
        "step": step,
        "phase": phase,
        
        "trace_id": tid,      
        "user_id": uid,  
        "message": message,
    }
    if details:
        record["details"] = details

    _write_record(record)


# --- Error logging (same JSONL file via log_step) + ErrorLog table ---


def normalize_error_message(raw: Any) -> str:
    if raw is None:
        return ""
    text = str(raw)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            detail = parsed.get("detail")
            if isinstance(detail, str):
                text = detail
            elif detail is not None:
                text = json.dumps(detail, default=str)
            else:
                text = json.dumps(parsed, default=str)
    except Exception:
        pass
    text = text.replace("\\\\n", "\n")
    text = text.replace("\\\\\"", "\"")
    if text.startswith("\"") and text.endswith("\""):
        text = text[1:-1]
    return text.strip()

"""
    source: Optional[str] = None,
    step: Optional[str] = None,
    success_code: Optional[str] = "OK",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    message: Optional[str] = None,
"""


async def log_error(
    source: Optional[str] = None,
    step: Optional[str] = None,
    success_code: Optional[str] = "ERR",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    message: Optional[str] = None,
    error: Optional[BaseException] = None,
    details: Optional[Dict[str, Any]] = None,
) -> str:
    
    # 0. Check if the log path is set for API service (Done at start with config function)
    if _log_path is None:
        return
       
    # 1. Get folder and file name where the log_step function was called
    source = get_source(stack_depth=3)
        
    # 2. Get trace id 
    tid = trace_id if trace_id is not None else get_current_trace_id()
    if not tid:
        tid = str(uuid.uuid4())
    # 3. Get user id
    uid = user_id if user_id is not None else get_current_user_id()
    

    #G 4.et right UTC timezone
    tz = _step_log_tz()
    now = datetime.now(tz)
    
    record: Dict[str, Any] = {
        "success_code": success_code,
        "time_stamp": now.isoformat(),
        "source": source,
        "step": step,
        
        "trace_id": tid,      
        "user_id": uid,  
        "message": message,
    }
    # 5. Get corresponding error data
    if isinstance(error, AppError):
        error_data = {
            "error_code": error.error_code,
            "error_message": error.error_message,
            "error_type": error.error_type,  
            "status_code": error.status_code,
            "notify_admin": error.notify_admin,
            "location": error.location,
        }
    elif isinstance(error, Exception):
        error_data = {
            "error_code": "EXCEPTION",
            "error_message": str(error),
            "error_type": type(error).__name__,
            "status_code": 500,
            "notify_admin": False,
            "location": get_source(stack_depth=3),
        }
        # Location + where error was instantiated
    else:
        error_data = {
            "error_code": "UNKNOWN",
            "error_message": "Unknown error",
            "error_type": "UNKNOWN",
            "status_code": 500,
            "notify_admin": False,
            "location": get_source(stack_depth=3),
        }
    location = getattr(error, "location", None)
    
    
    if isinstance(error, APIError):
        # Get api request info
        api_request_info = getattr(error, "api_request_info", None)
        error_data["api_request_info"] = api_request_info
        
    elif isinstance(error, DBError):
        # Get db transaction info
        db_transaction_info = getattr(error, "db_transaction_info", None)
        error_data["db_transaction_info"] = db_transaction_info
        
    elif isinstance(error, WorkflowError):
        # Get workflow info or simple error
        workflow_info = getattr(error, "workflow_info", None)
        error_data["workflow_info"] = workflow_info
    

        
    
    record["error_data"] = error_data
    if details:
        record["details"] = details
    elif isinstance(error, AppError) and getattr(error, "details", None):
        record["details"] = error.details

    _write_record(record)
    
    return True