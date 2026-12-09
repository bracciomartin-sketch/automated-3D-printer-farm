"""
Colored flow logging for job scheduling/printing pipeline.
Use across Frontend, Queue API, LocalAPI, and Arm API to trace the flow.

Durable JSONL: use step() after configure_step_logging in main.
"""
from __future__ import annotations

from typing import Any, Optional

# ANSI color codes (_ prefixed only)
_R = "\033[0m"      # reset
_G = "\033[1;32m"   # bold green - success
_Y = "\033[1;33m"   # bold yellow - warning
_E = "\033[1;31m"   # bold red - error
_B = "\033[1;34m"   # bold blue - flow step
_C = "\033[1;36m"   # bold cyan - info
_M = "\033[1;35m"   # bold magenta - service name
_S = "\033[1;38;5;208m"  # bold orange - service banner


def step(
    service: str,
    phase: str,
    msg: str = "",
    *,
    success_code: str = "OK",
    trace_id: Optional[str] = None,
    user_id: Optional[Any] = None,
    indent: int = 0,
    **kwargs: Any,
) -> None:
    """Important step: JSONL via utils.step_logging + console."""
    try:
        from utils.step_logging import log_step as _log_step

        line = msg if msg else phase
        _log_step(
            line,
            phase=phase,
            success_code=success_code,
            trace_id=trace_id,
            user_id=user_id,
            service=service,
            details=kwargs if kwargs else None,
        )
    except Exception:
        pass
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_B}[STEP]{_R} {_M}[{service}]{_R} {_C}{phase}{_R}{detail}" + (f" — {msg}" if msg else ""))


def flow(service: str, step: str, msg: str = "", indent: int = 0, **kwargs) -> None:
    """Log a flow step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_B}[FLOW]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))


def ok(service: str, msg: str, indent: int = 0, **kwargs) -> None:
    """Log success."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_G}[OK]{_R} {_M}[{service}]{_R} {msg}{detail}")


def warn(service: str, msg: str, indent: int = 0, **kwargs) -> None:
    """Log warning."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_Y}[WARN]{_R} {_M}[{service}]{_R} {msg}{detail}")


def err(service: str, msg: str, indent: int = 0, **kwargs) -> None:
    """Log error."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_E}[ERR]{_R} {_M}[{service}]{_R} {msg}{detail}")


def serv(service: str, msg: str = "", indent: int = 0, **kwargs) -> None:
    """Log a service banner with optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_S}[SERVICE]{_R} {_M}[{service}]{_R} {msg}{detail}")


def serv_end(service: str, msg: str = "End", indent: int = 0, **kwargs) -> None:
    """Log a service banner end with optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_S}[SERVICE_END]{_R} {_M}[{service}]{_R} {msg}{detail}")

def flow_end(service: str, step: str = "End", msg: str = "", **kwargs) -> None:
    """Log a flow end step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[FLOW_END]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def api(method_endpoint: str, payload: str = "", indent: int = 0, **kwargs) -> None:
    """Log an API request."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_B}[API]{_R} {_C}{method_endpoint}{_R}{detail}" + (f" — {payload}" if payload else ""))

def api_end(status: str, msg: str = "", indent: int = 0, **kwargs) -> None:
    """Log an API response/end."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    prefix = "  " * indent
    print(f"{prefix}{_B}[API_END]{_R} {_C}{status}{_R}{detail}" + (f" — {msg}" if msg else ""))

