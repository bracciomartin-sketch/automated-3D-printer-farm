"""
Colored flow logging for job scheduling/printing pipeline.
Use across Frontend, Queue API, LocalAPI, and Arm API to trace the flow.

For durable JSONL step logs (trace_id, success_code, user_id), use step() or log_step()
from step_logging.
"""
from __future__ import annotations

import sys
import traceback
from typing import Any, Optional

from common.backend_common.step_logging import configure_step_logging, get_step_log_path, log_step

# ANSI color codes (_ prefixed only)
_R = "\033[0m"      # reset
_G = "\033[1;32m"   # bold green - success
_Y = "\033[1;33m"   # bold yellow - warning
_E = "\033[1;31m"   # bold red - error
_B = "\033[1;34m"   # bold blue - flow step
_C = "\033[1;36m"   # bold cyan - info
_M = "\033[1;35m"   # bold magenta - service name
_S = "\033[1;38;5;208m"  # bold orange - service banner
_P = "\033[1;38;5;204m"  # bold rose - api


async def step(
    service: str,
    phase: str,
    msg: str = "",
    *,
    success_code: str = "OK",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    **kwargs: Any,
) -> None:
    """Important pipeline step: append JSONL (if step_logging configured) and print like flow()."""
    try:
        line = msg if msg else phase
        await log_step(
            step=line,
            phase=phase,
            success_code=success_code,
            trace_id=trace_id,
            user_id=user_id,
            details=kwargs if kwargs else None,
        )
    except Exception:
        pass
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[STEP]{_R} {_M}[{service}]{_R} {_C}{phase}{_R}{detail}" + (f" — {msg}" if msg else ""))


def flow(service: str, step: str, msg: str = "", **kwargs) -> None:
    """Log a flow step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[FLOW]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def flow_end(service: str, step: str = "End", msg: str = "", **kwargs) -> None:
    """Log a flow end step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[FLOW_END]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def api(service: str, step: str, msg: str = "", **kwargs) -> None:
    """Log an API step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_P}[API]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def api_end(service: str, step: str = "End", msg: str = "", **kwargs) -> None:
    """Log an API end step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_P}[API_END]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def serv(service: str, msg: str = "", **kwargs) -> None:
    """Log a service banner with optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_S}[SERVICE]{_R} {_M}[{service}]{_R} {msg}{detail}")

def serv_end(service: str, msg: str = "End", **kwargs) -> None:
    """Log a service banner end with optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_S}[SERVICE_END]{_R} {_M}[{service}]{_R} {msg}{detail}")


def ok(service: str, msg: str, **kwargs) -> None:
    """Log success."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_G}[OK]{_R} {_M}[{service}]{_R} {msg}{detail}")


def warn(service: str, msg: str, **kwargs) -> None:
    """Log warning."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_Y}[WARN]{_R} {_M}[{service}]{_R} {msg}{detail}")


def _print_traceback(error: Any = None) -> None:
    """Dump a Python traceback to the terminal (Docker/uvicorn logs)."""
    tb_text = ""
    if isinstance(error, BaseException) and error.__traceback__ is not None:
        tb_text = "".join(traceback.format_exception(error))
    else:
        formatted = traceback.format_exc()
        if formatted and formatted.strip() != "NoneType: None":
            tb_text = formatted
    if tb_text:
        print(tb_text, end="" if tb_text.endswith("\n") else "\n", file=sys.stderr, flush=True)


def err(service: str, msg: str, **kwargs) -> None:
    """Log error and print the current exception traceback when available."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_E}[ERR]{_R} {_M}[{service}]{_R} {msg}{detail}", flush=True)
    _print_traceback(kwargs.get("error"))
