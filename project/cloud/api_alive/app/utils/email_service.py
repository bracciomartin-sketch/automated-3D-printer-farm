# ============================================================================
# UNUSED: Entire module - no active imports in api_alive.
# ============================================================================
# import os
# import smtplib
# import ssl
# from email.message import EmailMessage
# from datetime import datetime, timezone, tzinfo
# from typing import Any, Iterable
#
# # UNUSED: send_printer_inactive_email, send_components_offline_email, _fmt_dt
# async def send_printer_inactive_email(to_email: str, printer_name: str, octoprint_ip: str, octoprint_port: int):
#     ...
#
# def _fmt_dt(dt: datetime | None, *, assume_tz: tzinfo, display_tz: tzinfo) -> str:
#     if dt is None:
#         return "None"
#     if dt.tzinfo is None:
#         dt = dt.replace(tzinfo=assume_tz)
#     return dt.astimezone(display_tz).isoformat()
#
# async def send_components_offline_email(
#     to_email: str,
#     offline_components: Iterable[dict[str, Any]],
#     *,
#     inactivity_seconds: int,
#     threshold_utc: datetime,
#     now_utc: datetime,
#     display_tz: tzinfo,
#     assume_naive_tz: tzinfo,
# ):
#     """Send a consolidated email when one or more components transition to OFFLINE."""
#     ... (full implementation commented out)
