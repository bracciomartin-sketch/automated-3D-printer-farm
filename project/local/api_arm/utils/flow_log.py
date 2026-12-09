"""
Colored flow logging for job scheduling/printing pipeline.
Use across Frontend, Queue API, LocalAPI, and Arm API to trace the flow.
"""
# ANSI color codes (_ prefixed only)
_R = "\033[0m"      # reset
_G = "\033[1;32m"   # bold green - success
_Y = "\033[1;33m"   # bold yellow - warning
_E = "\033[1;31m"   # bold red - error
_B = "\033[1;34m"   # bold blue - flow step
_C = "\033[1;36m"   # bold cyan - info
_M = "\033[1;35m"   # bold magenta - service name
_S = "\033[1;38;5;208m"  # bold orange - service banner

def flow(service: str, step: str, msg: str = "", **kwargs) -> None:
    """Log a flow step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[FLOW]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))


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


def err(service: str, msg: str, **kwargs) -> None:
    """Log error."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_E}[ERR]{_R} {_M}[{service}]{_R} {msg}{detail}")

def flow_end(service: str, step: str = "End", msg: str = "", **kwargs) -> None:
    """Log a flow end step with service tag and optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_B}[FLOW_END]{_R} {_M}[{service}]{_R} {_C}{step}{_R}{detail}" + (f" — {msg}" if msg else ""))

def serv_end(service: str, msg: str = "End", **kwargs) -> None:
    """Log a service banner end with optional details."""
    extra = " | ".join(f"{k}={v}" for k, v in kwargs.items()) if kwargs else ""
    detail = f" {extra}" if extra else ""
    print(f"{_S}[SERVICE_END]{_R} {_M}[{service}]{_R} {msg}{detail}")

