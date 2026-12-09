"""
Structured step logging (JSON lines). Local API copy — no dependency on cloud/common.

Call configure_step_logging() once at app startup (main.py).
Use log_step() for important pipeline steps; include trace_id (or rely on ContextVar),
success_code (OK / ERR_* / WARN_*), and user_id when available.

Env: APP_NAME or FABLAB_SERVICE sets default service label when log_step(service=...) is omitted.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from utils.trace_context import get_current_trace_id, get_current_user_id

_lock = threading.Lock()
_log_path: Optional[Path] = None
_default_service: str = "unknown"


def configure_step_logging(
    log_path: Path | str | None = None,
    *,
    default_service: str | None = None,
) -> None:
    """Set the JSONL file path and optional default service name for records.

    If ``log_path`` is omitted, uses env ``FABLAB_STEP_LOG_FILE``.
    """
    global _log_path, _default_service
    if log_path is not None:
        p = Path(log_path)
    elif os.environ.get("FABLAB_STEP_LOG_FILE"):
        p = Path(os.environ["FABLAB_STEP_LOG_FILE"])
    else:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    _log_path = p
    if default_service:
        _default_service = default_service.strip()
    elif os.environ.get("APP_NAME"):
        _default_service = os.environ["APP_NAME"].strip()
    elif os.environ.get("FABLAB_SERVICE"):
        _default_service = os.environ["FABLAB_SERVICE"].strip()


def get_step_log_path() -> Optional[Path]:
    return _log_path


def _json_dumps(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, default=str, ensure_ascii=True)


def log_step(
    step: str,
    *,
    phase: str = "step",
    success_code: str = "OK",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    service: Optional[str] = None,
    source: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    **extra: Any,
) -> None:
    """
    Append one JSON line with: timestamp, service, trace_id, success_code, phase, step,
    user_id (explicit, else ContextVar), optional source, details, extra.
    """
    if _log_path is None:
        return
    tid = trace_id if trace_id is not None else get_current_trace_id()
    if not tid:
        tid = str(uuid.uuid4())
    uid = user_id if user_id is not None else get_current_user_id()
    srv = (service or _default_service).strip() or "unknown"
    now = datetime.now(timezone.utc)
    record: Dict[str, Any] = {
        "timestamp": now.isoformat(),
        "service": srv,
        "trace_id": tid,
        "success_code": success_code,
        "phase": phase,
        "step": step,
        "user_id": uid,
    }
    if source:
        record["source"] = source
    if details:
        record["details"] = details
    if extra:
        record["extra"] = extra
    line = _json_dumps(record) + "\n"
    try:
        with _lock:
            with _log_path.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception as e:
        print("Error writing step log")
        print("Error: ", e)
        pass
