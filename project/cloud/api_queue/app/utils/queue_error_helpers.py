"""
Queue API: service-layer notifications and consistent JSON error payloads.
Endpoints log briefly; admin email is sent from here when AppError.notify_admin is set.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from common.backend_common.custom_exceptions import AppError
from common.backend_common.flow_log import err
import utils.email_service as email_service


# UNUSED (auto-commented): notify_app_error_best_effort
# async def notify_app_error_best_effort(exc: AppError, context: str) -> None:
    # if not getattr(exc, "notify_admin", False):
        # return
    # try:
        # await email_service.send_admin_alert_email_best_effort(
            # subject=f"Queue API: {context}",
            # text_body=(
                # f"context: {context}\n"
                # f"error_code: {exc.error_code}\n"
                # f"error_message: {exc.error_message}\n"
                # f"trace_id: {exc.trace_id}\n"
            # ),
        # )
    # except Exception:
        # pass


# UNUSED (auto-commented): log_service_error
# def log_service_error(context: str, exc: Exception) -> None:
    # err(context, "Service error", error=str(exc))


# UNUSED (auto-commented): localapi_error_payload
# def localapi_error_payload(exc: AppError, trace_id: Optional[str]) -> Dict[str, Any]:
    # return {
        # "ok": False,
        # "data": {"error": exc.error_message, "error_code": exc.error_code},
        # "trace_id": trace_id,
    # }
