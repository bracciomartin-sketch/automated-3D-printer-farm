
# app/routers/admin.py
# Common Libraries
from common.backend_common import database_functions as COMMON_dbfunctions
from common.backend_common.tables import QueueStatus, Printer
from common.backend_common.flow_log import flow, ok, err, warn
from common.backend_common.step_logging import log_step, log_error, normalize_error_message
from common.backend_common.custom_exceptions import AppError
from common.backend_common.api_error_handler_v2 import _trace_id, get_current_trace_id

# Pip Libraries
from fastapi import APIRouter, Request, Depends, HTTPException, File, Form, UploadFile, Body
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse
from fastapi.encoders import jsonable_encoder
from fastapi.templating import Jinja2Templates
from starlette.status import HTTP_302_FOUND,HTTP_404_NOT_FOUND
import httpx
import json
from urllib.parse import quote, urlencode
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import NoResultFound

# APP Libraries
import utils.funct_database as DB_fnct
import utils.funct_local as to_Local_fnct
import utils.funct_queue as Queue_fnct
import endpoints.common_endpoint_functions as COM_ENDPOINT_functions
from config import AXIS_SPEED_MOVE, FILAMENT_DELTA_GRAMS, get_async_session, LOCAL_TZ 

#from common.backend_common.api_error_handler_v1 import APIHTTPStatusError
#from common.backend_common.api_error_handler_v1 import APIRequestError
# Flow logging






from sqlalchemy import select
from pydantic import BaseModel
templates = Jinja2Templates(directory="templates")
router = APIRouter(prefix="/admin/printer_dashboard")
from datetime import datetime, timedelta
#from common.backend_common.db_error_handler import DBRequestError

async def _redirect_with_result(request: Request, result: dict) -> RedirectResponse:
    redirect_url = result.get("redirect_url")
    status_code = result.get("status_code", HTTP_302_FOUND)
    if redirect_url:
        return RedirectResponse(redirect_url, status_code=status_code)
    status = result.get("status", "success")
    message = result.get("message", "")
    if message:
        return RedirectResponse(
            f"/admin/tools/farm-manager?{status}={quote(message)}",
            status_code=status_code,
        )
    return RedirectResponse("/admin/tools/farm-manager", status_code=status_code)
    
def _format_app_error_message(e: AppError) -> str:
    error_info = e.to_return_info()
    error_message = error_info.get("error_message") or "Unknown error"
    trace_id = error_info.get("trace_id") or ""
    timestamp = error_info.get("timestamp") or ""
    parts = [f"Error: {error_message}"]
    if trace_id:
        parts.append(f"Trace ID: {trace_id}")
    if timestamp:
        parts.append(f"Time: {timestamp}")
    return " | ".join(parts)

async def _redirect_app_error(request: Request, e: AppError) -> RedirectResponse:
    message = _format_app_error_message(e)
    return await _redirect_with_result(
        request,
        {"status": "error", "message": message, "status_code": HTTP_302_FOUND},
    )


def _redirect_exception(exc: Exception, status_code: int = 505) -> RedirectResponse:
    print("EXCEPTION ENDPOINT")
    print(exc)
    params = {
        "message": str(exc),
        "code": status_code,
        "trace_id": get_current_trace_id() or "",
    }
    return RedirectResponse(
        url=f"/error?{urlencode(params, quote_via=quote)}",
        status_code=HTTP_302_FOUND,
    )
def _format_dashboard_datetime(value: object) -> str:
    """Display datetimes as dd-mm-yy HH:MM:SS (accepts datetime or ISO-like strings)."""
    if value is None:
        return "—"
    if isinstance(value, datetime):
        return value.strftime("%d-%m-%y %H:%M:%S")
    s = str(value).strip()
    if not s:
        return "—"
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        if " " in s and "T" not in s and len(s) >= 19:
            s = s[:10] + "T" + s[11:19]
        dt = datetime.fromisoformat(s[:32] if len(s) > 26 else s)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt.strftime("%d-%m-%y %H:%M:%S")
    except Exception:
        pass
    if len(s) >= 19:
        return s[:19].replace("T", " ")
    return s


templates.env.filters["dash_dt"] = _format_dashboard_datetime



def _format_seconds_hms(seconds: object) -> str:
    """Format raw duration in seconds (from queue/OctoPrint) as hours, minutes, seconds."""
    if seconds is None:
        return "—"
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "—"
    if total < 0:
        total = 0
    hh = total // 3600
    mm = (total % 3600) // 60
    ss = total % 60
    return f"{hh}h {mm:02d}m {ss:02d}s"


def _build_dashboard_redirect_path(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    query: dict | None = None,
) -> str:
    # Dashboard is now single-version (v5 only): keep URLs clean.
    path = f"/admin/printer_dashboard/{octoprint_id}/{printer_id}"
    if query:
        return f"{path}?{urlencode(query)}"
    return path


def _normalize_axes(axes: list[str] | None) -> list[str]:
    normalized = [str(axis).strip().lower() for axis in (axes or [])]
    valid_axes = [axis for axis in normalized if axis in {"x", "y", "z"}]
    return valid_axes


def _localapi_json_success(resp: object) -> bool:
    """True when LocalAPI JSON indicates success: {ok: true, ...} or legacy {status: 'success'}."""
    if not isinstance(resp, dict) or not resp:
        return False
    if resp.get("ok") is False:
        return False
    if resp.get("ok") is True:
        return True
    return resp.get("status") == "success"


def _assign_agenda_lane_layout(enriched: list[dict]) -> None:
    """
    For each calendar day, assign non-overlapping horizontal lanes so concurrent jobs
    sit side-by-side instead of stacking on the same absolute position.
    """
    by_day: dict[int, list[dict]] = {}
    for item in enriched:
        for seg in item.get("segments") or []:
            by_day.setdefault(seg["day_index"], []).append(seg)

    for _day_index, segs in by_day.items():
        if not segs:
            continue
        sorted_segs = sorted(
            segs,
            key=lambda s: (s["day_start_minutes"], -((s["day_end_minutes"] - s["day_start_minutes"]) or 0)),
        )
        lane_ends: list[float] = []
        for seg in sorted_segs:
            s = float(seg["day_start_minutes"])
            e = float(seg["day_end_minutes"])
            placed = False
            for i in range(len(lane_ends)):
                if lane_ends[i] <= s:
                    seg["lane_index"] = i
                    lane_ends[i] = e
                    placed = True
                    break
            if not placed:
                seg["lane_index"] = len(lane_ends)
                lane_ends.append(e)
        lane_count = max(len(lane_ends), 1)
        for seg in segs:
            seg["lane_count"] = lane_count


def _build_agenda_segments(
    items: list[dict], week_start: datetime, hour_height_px: int, num_days: int = 7
) -> list[dict]:
    week_start = DB_fnct._ensure_local_tz(week_start) or week_start
    week_end = week_start + timedelta(days=num_days)
    enriched: list[dict] = []
    for item in items:
        start_dt = DB_fnct._ensure_local_tz(item.get("estimated_start"))
        end_dt = DB_fnct._ensure_local_tz(item.get("estimated_finish"))
        if not start_dt or not end_dt or end_dt <= start_dt:
            continue
        segments: list[dict] = []
        for day_index in range(num_days):
            day_start = week_start + timedelta(days=day_index)
            day_end = day_start + timedelta(days=1)
            overlap_start = max(start_dt, day_start)
            overlap_end = min(end_dt, day_end)
            if overlap_end <= overlap_start:
                continue
            start_minutes = (overlap_start - day_start).total_seconds() / 60.0
            duration_minutes = (overlap_end - overlap_start).total_seconds() / 60.0
            if duration_minutes <= 0:
                continue
            top_px = (start_minutes / 60.0) * hour_height_px
            height_px = (duration_minutes / 60.0) * hour_height_px
            segments.append(
                {
                    "day_index": day_index,
                    "top_px": round(top_px, 2),
                    "height_px": round(height_px, 2),
                    "start_label": overlap_start.strftime("%H:%M"),
                    "end_label": overlap_end.strftime("%H:%M"),
                    "day_start_minutes": start_minutes,
                    "day_end_minutes": start_minutes + duration_minutes,
                    "lane_index": 0,
                    "lane_count": 1,
                }
            )
        item_copy = dict(item)
        item_copy["segments"] = segments
        item_copy["start_in_week"] = max(start_dt, week_start)
        item_copy["end_in_week"] = min(end_dt, week_end)
        enriched.append(item_copy)
    _assign_agenda_lane_layout(enriched)
    return enriched


class MoveHomeApiBody(BaseModel):
    axes: list[str]


async def _get_printer_api_payload(printer_id: int, db_session: AsyncSession) -> dict | None:
    """
    Resolve the printer communication payload expected by functions_LOCAL_API.
    """
    try:
        data = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except NoResultFound:
        return None
    return {
        "localapi_ip": data.get("localapi_ip", data.get("ip")),
        "localapi_port": data.get("localapi_port", data.get("port")),
        "printer_id": data["printer_id"],
    }


### --- PRINTER MONITORING DASHBOARD ---


def _telemetry_filament_status(result: object) -> tuple:
    """Parse LocalAPI telemetry JSON; supports top-level or nested ``data``."""
    if not isinstance(result, dict):
        return None, None
    fg = result.get("filament_grams")
    st = result.get("status")
    if fg is None and st is None:
        data = result.get("data")
        if isinstance(data, dict):
            fg = data.get("filament_grams")
            st = data.get("status")
    return fg, st


@router.get("/api/filament_resume_preview/{octoprint_id}/{printer_id}")
async def filament_resume_preview(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    """
    Read live filament (OctoPrint plugin via LocalAPI) and compare to the next queued job,
    using the same margin as the queue service. Used before \"Unblock & resume\" for filament blocks.
    """
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail=f"Admin access required (Trace ID: {trace_id})")

    try:
        row = await db_session.execute(
            select(Printer.printer_id).where(
                Printer.printer_id == printer_id,
                Printer.octoprint_id == octoprint_id,
            )
        )
        if row.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail=f"Printer not found for this OctoPrint (Trace ID: {trace_id})")
    except HTTPException:
        raise
    except Exception as exc:
        err("F->P", "filament_resume_preview DB error", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=500, detail=f"Database error (Trace ID: {trace_id})")

    next_job = await DB_fnct.get_next_queued_job_filament_for_printer(printer_id, db_session)
    next_grams = float(next_job["filament_grams"]) if next_job else None
    next_job_id = int(next_job["job_id"]) if next_job else None

    plugin_actif = False
    try:
        spool = await COMMON_dbfunctions.get_spool_by_octoprint_id(octoprint_id, db_session)
        plugin_actif = bool(getattr(spool, "plugin_actif", False))
    except Exception:
        plugin_actif = False

    try:
        la = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi_from_octoprint_id(octoprint_id, db_session)
    except Exception as exc:
        err("F->P", "filament_resume_preview localapi lookup failed", octoprint_id=octoprint_id, error=str(exc))
        return JSONResponse(
            status_code=200,
            content={
                "ok": False,
                "error": "Could not resolve LocalAPI for this printer",
                "plugin_filament_grams": None,
                "printer_status": None,
                "next_job_filament_grams": next_grams,
                "next_job_id": next_job_id,
                "plugin_actif": plugin_actif,
                "filament_delta_grams": FILAMENT_DELTA_GRAMS,
                "enough_for_next_job": False,
                "trace_id": trace_id,
            },
        )

    mode = 2 if plugin_actif else 1
    try:
        raw = await to_Local_fnct.get_printer_status_filament_grams(
            la["localapi_ip"], la["localapi_port"], octoprint_id, mode
        )
    except Exception as exc:
        err("F->P", "filament_resume_preview telemetry failed", printer_id=printer_id, error=str(exc))
        return JSONResponse(
            status_code=200,
            content={
                "ok": False,
                "error": f"LocalAPI telemetry failed: {exc}",
                "plugin_filament_grams": None,
                "printer_status": None,
                "next_job_filament_grams": next_grams,
                "next_job_id": next_job_id,
                "plugin_actif": plugin_actif,
                "filament_delta_grams": FILAMENT_DELTA_GRAMS,
                "enough_for_next_job": False,
                "trace_id": trace_id,
            },
        )

    p_grams, p_status = _telemetry_filament_status(raw)
    if isinstance(raw, dict) and raw.get("ok") is False:
        return JSONResponse(
            status_code=200,
            content={
                "ok": False,
                "error": (raw.get("error") or raw.get("message") or "Telemetry reported failure"),
                "plugin_filament_grams": p_grams,
                "printer_status": p_status,
                "next_job_filament_grams": next_grams,
                "next_job_id": next_job_id,
                "plugin_actif": plugin_actif,
                "filament_delta_grams": FILAMENT_DELTA_GRAMS,
                "enough_for_next_job": False,
                "trace_id": trace_id,
            },
        )

    try:
        plugin_f = float(p_grams) if p_grams is not None else None
    except (TypeError, ValueError):
        plugin_f = None

    if next_grams is None:
        enough = True
    elif plugin_f is None:
        enough = False
    else:
        enough = plugin_f > float(FILAMENT_DELTA_GRAMS) + float(next_grams)

    return JSONResponse(
        content={
            "ok": True,
            "plugin_filament_grams": plugin_f,
            "printer_status": p_status,
            "next_job_filament_grams": next_grams,
            "next_job_id": next_job_id,
            "plugin_actif": plugin_actif,
            "filament_delta_grams": FILAMENT_DELTA_GRAMS,
            "enough_for_next_job": enough,
            "trace_id": trace_id,
        }
    )


@router.get('/{octoprint_id}/{printer_id}',
            responses={
                200: {"description": "Printer dashboard v5 page"},
                409: {"description": "Forbidden role access"},
                500: {"description": "Internal server error"},
            })
async def printer_profile_v5(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    try:
        trace_id = _trace_id(trace_id=None) 
    except Exception as e:
        err("F->P", "printer_profile_v5 FAILED to get trace id", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}", status_code=HTTP_302_FOUND)
    
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
    except Exception as e:
        err("F->P", "printer_profile_v5 FAILED to get user", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}&trace_id={trace_id}", status_code=HTTP_302_FOUND)

        
    try: 
        res_v1 = await DB_fnct.get_printer_dashboard_web_data_v1(octoprint_id=octoprint_id, printer_id=printer_id, db_session=db_session, trace_id=trace_id)
        items_v1 = jsonable_encoder(res_v1)
    except AppError as exc:
        err("UPLOAD JOB", "Failed to get filament options", error=str(exc))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote('Failed to get filament options')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    
    try:
        statuses_to_print = {QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING, QueueStatus.BLOCKED}
        total_filament_grams_queued = 0
        if res_v1 and res_v1.printer and res_v1.printer.queues:
            for q in res_v1.printer.queues:
                if q.status in statuses_to_print and q.job:
                    grams = getattr(q.job, "filament_grams", None)
                    total_filament_grams_queued += float(grams) if grams is not None else 0.0
    except Exception as e:
        err("UPLOAD JOB", "Failed to get total filament grams queued", error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote('Failed to get total filament grams queued')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    try:
        filament_depletion_before_index = None
        if res_v1 and res_v1.printer and res_v1.printer.queue_groups:
            pending_queued = res_v1.printer.queue_groups.get("pending_queued") or []
            remaining_grams = float(getattr(res_v1.spool, "filament_grams", None) or 0) if res_v1.spool else 0.0
            cumulative = 0.0
            for i, q in enumerate(pending_queued):
                if not q.job:
                    continue
                grams = float(getattr(q.job, "filament_grams", None) or 0)
                if cumulative + grams > remaining_grams:
                    filament_depletion_before_index = i + 1  # 1-based index for template loop.index
                    break
                cumulative += grams
    except Exception as e:
        err("UPLOAD JOB", "Failed to get filament depletion before index", error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote('Failed to get filament depletion before index')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)

    return templates.TemplateResponse(
        "printer_dashboard_v5.html",
        {
            "request": request,
            "items": items_v1,
            "user": user,
            "total_filament_grams_queued": total_filament_grams_queued,
            "filament_depletion_before_index": filament_depletion_before_index,
            "format_seconds_hms": _format_seconds_hms,
        },
        status_code=200,
    )

    # --- Unreachable: legacy duplicate branch (return above) ---
    # try:
    #     try:
    #         results = await DB_fnct.get_printer_dashboard_web_data(
    #             octoprint_id=octoprint_id,
    #             printer_id=printer_id,
    #             db_session=db_session
    #         )
    #     except DBRequestError as exc:
    #         err("UPLOAD JOB", "Failed to get filament options", error=str(exc))
    #         raise exc.to_http_exception() from exc
    #
    #     items = jsonable_encoder(results)
    #     ok("Admin", "printer_profile_v5 legacy branch", octoprint_id=octoprint_id, printer_id=printer_id)
    #     request.session["printer_id"] = printer_id
    #     request.session["octoprint_id"] = octoprint_id
    #     # new data
    #
    #
    #     # Sum filament (grams) required for all queued jobs that should still be printed
    #     statuses_to_print = {QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING, QueueStatus.BLOCKED}
    #     total_filament_grams_queued = 0
    #     if res_v1 and res_v1.printer and res_v1.printer.queues:
    #         for q in res_v1.printer.queues:
    #             if q.status in statuses_to_print and q.job:
    #                 grams = getattr(q.job, "filament_grams", None)
    #                 total_filament_grams_queued += float(grams) if grams is not None else 0.0
    #     ok("Admin", "total_filament_grams_queued (legacy branch)", grams=total_filament_grams_queued)
    #
    #     # Find the 1-based index of the first job where filament depletion will occur (red line before this row)
    #     filament_depletion_before_index = None
    #     if res_v1 and res_v1.printer and res_v1.printer.queue_groups:
    #         pending_queued = res_v1.printer.queue_groups.get("pending_queued") or []
    #         remaining_grams = float(getattr(res_v1.spool, "filament_grams", None) or 0) if res_v1.spool else 0.0
    #         cumulative = 0.0
    #         for i, q in enumerate(pending_queued):
    #             if not q.job:
    #                 continue
    #             grams = float(getattr(q.job, "filament_grams", None) or 0)
    #             if cumulative + grams > remaining_grams:
    #                 filament_depletion_before_index = i + 1  # 1-based index for template loop.index
    #                 break
    #             cumulative += grams
    #
    #     return templates.TemplateResponse(
    #         "printer_dashboard_v5.html",
    #         {
    #             "request": request,
    #             "items": items_v1,
    #             "user": user,
    #             "total_filament_grams_queued": total_filament_grams_queued,
    #             "filament_depletion_before_index": filament_depletion_before_index,
    #             "format_seconds_hms": _format_seconds_hms,
    #         },
    #         status_code=200,
    #     )
    # except Exception:
    #     import traceback
    #     traceback.print_exc()
    #     user = request.session.get("user")
    #     return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=505)

@router.get('/{octoprint_id}/{printer_id}/queue_agenda',
            responses={
                200: {"description": "Printer queue agenda page"},
                409: {"description": "Forbidden role access"},
                500: {"description": "Internal server error"},
            })
async def printer_queue_agenda(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    week_offset: int = 0,
    days: int = 7,
    db_session: AsyncSession = Depends(get_async_session),
):
    try:
        trace_id = _trace_id(trace_id=None)
    except Exception as e:
        err("F->P", "printer_queue_agenda FAILED to get trace id", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}", status_code=HTTP_302_FOUND)

    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
    except Exception as e:
        err("F->P", "printer_queue_agenda FAILED to get user", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote(str(e))}&trace_id={trace_id}", status_code=HTTP_302_FOUND)

    now_local = datetime.now(LOCAL_TZ)
    days = DB_fnct.parse_agenda_days(days)
    week_start, week_end = DB_fnct.agenda_period_bounds(now_local, week_offset, days)
    week_end_display = (week_end - timedelta(days=1)).strftime("%d %b %Y")
    if days == 1:
        period_label = week_start.strftime("%A %d %b %Y")
    elif days == 7:
        period_label = f"Week of {week_start.strftime('%d %b %Y')} – {week_end_display}"
    else:
        period_label = f"{week_start.strftime('%d %b %Y')} – {week_end_display}"
    hour_height_px = 96
    now_marker = None
    if week_start <= now_local < week_end:
        day_index = (now_local.date() - week_start.date()).days
        minutes = now_local.hour * 60 + now_local.minute
        now_marker = {
            "day_index": day_index,
            "top_px": (minutes / 60) * hour_height_px,
            "label": now_local.strftime("%H:%M"),
        }

    try:
        agenda_items = await DB_fnct.get_printer_queue_agenda(printer_id, week_start, week_end, db_session)
    except AppError as exc:
        err("F->P", "printer_queue_agenda FAILED to get agenda items", error=str(exc))
        return RedirectResponse(f"/admin/global_dashboard/v4?error={quote('Failed to get printer agenda')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    for item in agenda_items:
        queue_status = (item.get("status") or "").strip().lower()
        job_status = (item.get("job_status") or "").strip().lower()
        if job_status == "stored":
            display_status = "stored"
        else:
            display_status = queue_status or job_status or "queued"
        item["display_status"] = display_status
    for item in agenda_items:
        seconds = int(item.get("estimated_print_time_s") or 0)
        if seconds <= 0:
            item["estimated_print_time_label"] = "—"
        else:
            hours = seconds // 3600
            minutes = (seconds % 3600) // 60
            if hours:
                item["estimated_print_time_label"] = f"{hours}h {minutes:02d}m"
            else:
                item["estimated_print_time_label"] = f"{minutes}m"

    day_labels = [
        {
            "label": (week_start + timedelta(days=i)).strftime("%A"),
            "date": (week_start + timedelta(days=i)).strftime("%d %b"),
        }
        for i in range(days)
    ]
    hour_labels = [f"{h:02d}:00" for h in range(24)]
    agenda_rows = _build_agenda_segments(agenda_items, week_start, hour_height_px, days)

    return templates.TemplateResponse(
        "printer_queue_agenda.html",
        {
            "request": request,
            "user": user,
            "octoprint_id": octoprint_id,
            "printer_id": printer_id,
            "week_offset": week_offset,
            "days": days,
            "week_start": week_start,
            "week_end": week_end,
            "week_end_display": week_end_display,
            "period_label": period_label,
            "day_labels": day_labels,
            "hour_labels": hour_labels,
            "hour_height_px": hour_height_px,
            "agenda_rows": agenda_rows,
            "now_marker": now_marker,
        },
        status_code=200,
    )

"""@router.get("/printer_dashboard_data", response_class=JSONResponse, 
            responses={
                200: {"description": "Printer dashboard data"},
                403: {"description": "Forbidden role access"},
                500: {"description": "Internal server error"},
            })
async def get_printer_status_api(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session)
):
    try:
        # 1. Verify if the user is an admin
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
        
        
        # 1. Get printer_id from session if not provided in query params

        
        # 3. Get the printer dashboard data
        results = await DB_fnct.get_printer_dashboard_web_data(
            octoprint_id=octoprint_id,
            printer_id=printer_id,
            db_session=db_session
        )
        # (debug logging removed — use flow/ok with small payloads if needed)
        if not results:
            raise HTTPException(status_code=404, detail="Printer not found")
        
        
        return jsonable_encoder(results)
    except Exception as e:
        import traceback
        raise HTTPException(status_code=500, detail=str(e))
"""

@router.post('/move_axis/{octoprint_id}/{printer_id}')
async def move_axis(request:Request, octoprint_id: int, printer_id: int,db_session: AsyncSession = Depends(get_async_session)):
    try:
        trace_id = _trace_id(trace_id=None) 
    except Exception as e:
        err("F->P", "move_axis FAILED to get trace id", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/printer_dashboard/{octoprint_id}/{printer_id}?error={quote('Get trace id failed')}", status_code=HTTP_302_FOUND)
    
    #flow("F->P", "move_axis RECEIVED from Cloud", octoprint_id=octoprint_id, printer_id=printer_id, trace_id=trace_id)
    
    # Verify if the user is an admin
    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            
            return COM_ENDPOINT_functions._redirect_to_home(request, user)
    except Exception as e:
        return COM_ENDPOINT_functions._redirect_with_result(request, {"error": "Get user properties failed", "status_code": HTTP_302_FOUND})

    # Get the form data
    try:
        form_data = await request.form()
        axis = form_data.get("axis")
        direction = form_data.get("direction")
        axis_value_raw = form_data.get("axis_value")
        axis_value = float(axis_value_raw) if axis_value_raw is not None else None
    except Exception as exc:
        err("F->P", "move_axis FAILED to parse form data", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Invalid form data", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    try:        
        if axis not in {"x", "y", "z"}:
            err("F->P", "move_axis INVALID axis", printer_id=printer_id, axis=axis)
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": "Invalid axis value", "trace_id": trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )
    except Exception as e:
        err("F->P", "move_axis FAILED to validate axis", printer_id=printer_id, axis=axis, error=str(e))
        return RedirectResponse(f"/admin/printer_dashboard/{octoprint_id}/{printer_id}?error={quote('Validate axis failed')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    
    try:        
        if direction not in {"up", "down"} or axis_value is None:
            err("F->P", "move_axis INVALID input", printer_id=printer_id, axis=axis, direction=direction)
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": "Invalid axis movement input", "trace_id": trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )

        if direction == "down":
            axis_value = -axis_value

        # Set the value of the axis to move on the correct key of the command_dict
        # If it's x, set the value in x, other 2 to 0, etc for y and z
        command_dict = {
            "command": "jog",
            "x" : axis_value if axis == "x" else 0,
            "y" : axis_value if axis == "y" else 0,
            "z" : axis_value if axis == "z" else 0,
            "speed" : AXIS_SPEED_MOVE
        }
    except Exception as e:
        err("F->P", "move_axis FAILED to set command dict", printer_id=printer_id, axis=axis, error=str(e))
        return RedirectResponse(f"/admin/printer_dashboard/{octoprint_id}/{printer_id}?error={quote('Validate axis movement input failed')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)

    """await log_step(
        "admin_move_axis_command",
        phase="frontend_admin_printer",
        success_code="OK",
        user_id=user.get("id"),
        details={
            "octoprint_id": octoprint_id,
            "printer_id": printer_id,
            "axis": axis,
            "direction": direction,
            "axis_value": axis_value,
        },
    )"""

    # Get the Data required to send API request from DB
    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session, trace_id=trace_id)
        localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
        localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    except AppError as exc:
        err("F->P", "move_axis DB error", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Database error while resolving printer", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )


    """if not localapi_ip or not localapi_port:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI address is missing", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )"""
    # Send to localapi to move axis
    try:
        resp = await to_Local_fnct.move_axis(localapi_ip, localapi_port, printer_id, command_dict, trace_id=trace_id)
        await log_step(
            "admin_move_axis_localapi_ok",
            phase="frontend_admin_printer",
            success_code="OK",
            trace_id=trace_id,
            user_id=user.get("id"),
            details={"octoprint_id": octoprint_id, "printer_id": printer_id},
        )
    except AppError as exc:
        error_type = exc.__class__.__name__
        api_message = normalize_error_message(getattr(exc, "message", None) or str(exc))
        warn("F->P", "move_axis APIRequestError", printer_id=printer_id, error=api_message, trace_id=getattr(exc, "trace_id", trace_id))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"{error_type} - {api_message}", "trace_id": getattr(exc, "trace_id", None) or trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    except Exception as exc:
        warn("F->P", "move_axis LocalAPI exception", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"{exc.__class__.__name__} - LocalAPI request failed", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )

    """if not resp:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI did not respond", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )"""
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)

# ---------------------------------------------------------------------------
# OLD form-based move_home endpoint (replaced by move_home_api JSON endpoint)
# ---------------------------------------------------------------------------
# @router.post('/move_home/{octoprint_id}/{printer_id}')
# async def move_home(request: Request, octoprint_id: int, printer_id: int,db_session: AsyncSession = Depends(get_async_session)):
#     flow("F->P", "move_home RECEIVED from Cloud", octoprint_id=octoprint_id, printer_id=printer_id)
#     trace_id = _trace_id(request)
#     print("trace_id of move_home", trace_id)
#     user = request.session.get("user")
#     if not user or user.get("type") != "admin":
#         return templates.TemplateResponse("home.html", {"request": request, "user": user})
#
#     # Get form data
#     try:
#         form_data = await request.form()
#         axis = form_data.get("axis")
#     except Exception as exc:
#         err("F->P", "move_home FAILED to parse form data", printer_id=printer_id, error=str(exc))
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "Invalid form data", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#
#     if axis not in {"x", "y", "z", "all"}:
#         warn("F->P", "move_home INVALID axis", printer_id=printer_id, axis=axis)
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "Invalid axis value", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#
#     # Get the Data required to send API request from DB
#     try:
#
#         localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
#     except Exception as exc:
#         err("F->P", "move_home DB error", printer_id=printer_id, error=str(exc))
#         await log_db_error(
#             message="Database error while resolving printer",
#             trace_id=trace_id,
#             error=exc,
#             db_session=db_session,
#             source="admin_monitor_printer_dashboard.move_home",
#         )
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "Database error while resolving printer", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#
#     if not localapi_ip_port_printer_id:
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "Printer communication data not found", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#     localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
#     localapi_port = localapi_ip_port_printer_id.get("localapi_port")
#     if not localapi_ip or not localapi_port:
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "LocalAPI address is missing", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#     # Send to localapi to move home
#     try:
#         resp = await to_Local_fnct.move_home(localapi_ip, localapi_port, printer_id, axis, trace_id=trace_id)
#         print("resp of move_home endpoint", resp)
#     except Exception as exc:
#         err("F->P", "move_home LocalAPI exception", printer_id=printer_id, error=str(exc))
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "LocalAPI request failed", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#     if not resp:
#         err("F->P", "move_home LocalAPI no response", printer_id=printer_id)
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": "LocalAPI did not respond", "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#     if not resp.get("ok"):
#         api_error = resp.get("error") or {}
#         api_message = normalize_error_message(api_error.get("message") or "LocalAPI error")
#         err("F->P", "move_home LocalAPI error", printer_id=printer_id, error=api_message)
#         return RedirectResponse(
#             _build_dashboard_redirect_path(
#                 request,
#                 octoprint_id,
#                 printer_id,
#                 {"error": api_message, "trace_id": trace_id},
#             ),
#             status_code=HTTP_302_FOUND,
#         )
#
#     return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)


@router.post("/api/printers/{printer_id}/actions/home", response_class=JSONResponse)
async def move_home_api(
    request: Request,
    printer_id: int,
    body: MoveHomeApiBody,
    db_session: AsyncSession = Depends(get_async_session),
):
    trace_id = _trace_id(trace_id=None) 
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
    #raise HTTPException(status_code=403, detail="Admin access required")
    axes = _normalize_axes(body.axes)
    if not axes:
        raise HTTPException(status_code=400, detail="axes must contain one or more of x, y, z")

    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except Exception as exc:
        err("F->P", "move_home API DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.move_home_api",
        )
        raise HTTPException(status_code=500, detail=f"Database error while resolving printer (Trace ID: {trace_id})")

    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail=f"Printer communication data not found (Trace ID: {trace_id})")
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    if not localapi_ip or not localapi_port:
        raise HTTPException(status_code=500, detail=f"LocalAPI address is missing (Trace ID: {trace_id})")

    try:
        resp = await to_Local_fnct.move_home(localapi_ip, localapi_port, printer_id, axes, trace_id=trace_id)
    except Exception as exc:
        err("F->P", "move_home API LocalAPI exception", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"LocalAPI request failed (Trace ID: {trace_id})")

    if not _localapi_json_success(resp):
        api_error = (resp or {}).get("error") or {}
        api_message = normalize_error_message(api_error.get("message") or "LocalAPI did not respond or returned an error")
        raise HTTPException(status_code=502, detail=f"{api_message} (Trace ID: {trace_id})")

    return JSONResponse(content={"ok": True, "data": (resp or {}).get("data") or {}, "trace_id": trace_id})

@router.post('/enable_printer/{octoprint_id}/{printer_id}')
async def enable_printer(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})


    # Fetch Octoprint/printer usefull data
    #octoprint_id_session = request.session.get("octoprint_id")
    #printer_id_session = request.session.get("printer_id")

    # Get the Data required to send API request from DB
    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except Exception as exc:
        err("F->P", "enable_printer DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.enable_printer",
        )
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Database error while resolving printer", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    if not localapi_ip_port_printer_id:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Printer communication data not found", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    if not localapi_ip or not localapi_port:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI address is missing", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    try:
        resp = await to_Local_fnct.enable_printer_motors(localapi_ip, localapi_port, printer_id, trace_id=trace_id)
    except Exception as exc:
        err("F->P", "enable_printer LocalAPI exception", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI request failed", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    if not _localapi_json_success(resp):
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI did not respond", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)


@router.post('/disable_printer/{octoprint_id}/{printer_id}')
async def disable_printer(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})


    # Get the Data required to send API request from DB
    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except Exception as exc:
        err("F->P", "disable_printer DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.disable_printer",
        )
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Database error while resolving printer", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    if not localapi_ip_port_printer_id:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "Printer communication data not found", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    if not localapi_ip or not localapi_port:
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI address is missing", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    try:
        resp = await to_Local_fnct.disable_printer_motors(localapi_ip, localapi_port, printer_id, trace_id=trace_id)
    except Exception as exc:
        err("F->P", "disable_printer LocalAPI exception", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI request failed", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    if not _localapi_json_success(resp):
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": "LocalAPI did not respond", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)


@router.post('/unblock_printer/{octoprint_id}/{printer_id}')
async def unblock_printer_endpoint(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})

    try:
        success = await Queue_fnct.unblock_printer_queue(printer_id)
        if not success:
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": "Failed to unblock printer in Queue API", "trace_id": trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )
    except Exception as exc:
        err("F->P", "unblock_printer queue error", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"Queue error while unblocking printer: {str(exc)}", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )

    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id, {"success": "Printer unblocked and queue resumed successfully"}), status_code=HTTP_302_FOUND)


@router.post("/manual_complete_cleanup/{octoprint_id}/{printer_id}")
async def manual_complete_cleanup_endpoint(request: Request, octoprint_id: int, printer_id: int):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})

    try:
        success = await Queue_fnct.manual_complete_cleanup_queue(printer_id)
        if not success:
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": "Manual cleanup completion failed in Queue API", "trace_id": trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )
    except Exception as exc:
        err("F->P", "manual_complete_cleanup queue error", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"Queue error while completing cleanup: {str(exc)}", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )

    return RedirectResponse(
        _build_dashboard_redirect_path(
            request,
            octoprint_id,
            printer_id,
            {"success": "Cleanup marked complete; queue resumed"},
        ),
        status_code=HTTP_302_FOUND,
    )


@router.post('/test/{octoprint_id}/{printer_id}')
async def test(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    trace_id = _trace_id(trace_id=None) 
    flow("Admin", "printer_dashboard test", trace_id=trace_id)
    try:
        
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user})
    except Exception as e:
        err("F->P", "test FAILED to get user", octoprint_id=octoprint_id, printer_id=printer_id, error=str(e))
        return RedirectResponse(f"/admin/printer_dashboard/{octoprint_id}/{printer_id}?error={quote('Get user failed')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    
    try:
        form_data = await request.form()
        error_nmb_raw = form_data.get("error_nmb")
        error_nmb = int(error_nmb_raw) if error_nmb_raw is not None else None
    except Exception as exc:
        warn("F->P", "test INVALID form data", printer_id=printer_id, error=str(exc))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"ValidationError - Invalid test input", "trace_id": trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    try:
        if error_nmb is None:
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": f"ValidationError - Missing error number", "trace_id": trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )
    except Exception as exc:
        err("F->P", "test FAILED to validate error number", printer_id=printer_id, error=str(exc))
        return RedirectResponse(f"/admin/printer_dashboard/{octoprint_id}/{printer_id}?error={quote('Validate error number failed')}&trace_id={trace_id}", status_code=HTTP_302_FOUND)
    
    try:
        #printer_id = 9
        resp = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except AppError as exc:
        error_type = exc.__class__.__name__
        err("F->P", "test DBRequestError", printer_id=printer_id, error=str(exc), trace_id=getattr(exc, "trace_id", trace_id))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,
                printer_id,
                {"error": f"{error_type} - {str(exc)}", "trace_id": getattr(exc, "trace_id", None) or trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
    
    
    try:
        resp = await Queue_fnct.test_command1(error_nmb, trace_id=trace_id)
        ok("Admin", "Queue test_command1 response", resp=resp)
        if resp and resp.get("ok") is False:
            error = resp.get("error")
            if isinstance(error, dict):
                error_type = error.get("code") or "APIError"
                error_message = error.get("message") or str(error)
            else:
                error_type = "APIError"
                error_message = str(error) if error else "Queue request failed"
            return RedirectResponse(
                _build_dashboard_redirect_path(
                    request,
                    octoprint_id,
                    printer_id,
                    {"error": f"{error_type} - {error_message}", "trace_id": resp.get("trace_id") or trace_id},
                ),
                status_code=HTTP_302_FOUND,
            )
    except AppError as exc:
        error_type = exc.__class__.__name__
        warn("F->P", "test APIRequestError", printer_id=printer_id, error=str(exc), trace_id=getattr(exc, "trace_id", trace_id))
        return RedirectResponse(
            _build_dashboard_redirect_path(
                request,
                octoprint_id,   
                printer_id,
                {"error": f"{error_type} - {getattr(exc, 'message', None) or str(exc)}", "trace_id": getattr(exc, "trace_id", None) or trace_id},
            ),
            status_code=HTTP_302_FOUND,
        )
        
    
    
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)


@router.post('/enable_printer_queue/{octoprint_id}/{printer_id}')
async def enable_printer_queue(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    
    # Save change of queue in the database
    await DB_fnct.enable_printer_queue(printer_id, db_session)
    
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)
@router.post('/disable_printer_queue/{octoprint_id}/{printer_id}')
async def disable_printer_queue(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    
    await DB_fnct.disable_printer_queue(printer_id, db_session)

    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)

@router.get('/api/blocked_queues/{octoprint_id}/{printer_id}', response_class=JSONResponse)
async def get_printer_blocked_queues_api(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    """Return the list of blocked queues/jobs for this printer."""
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    queues = await DB_fnct.get_printer_blocked_queues(printer_id, db_session)
    return JSONResponse(content={"blocked_queues": queues})


@router.get('/api/queue_count/{octoprint_id}/{printer_id}', response_class=JSONResponse)
async def get_printer_queue_count(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    """Return the number of queues still in the printer's queue (pending, queued, printing, blocked)."""
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    count = await DB_fnct.get_printer_pending_queue_count(printer_id, db_session)
    return JSONResponse(content={"queue_count": count})


@router.post('/enable_printer_queue_api/{octoprint_id}/{printer_id}')
async def enable_printer_queue_api(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    except Exception:
        body = {}
    delete_blocked = body.get("delete_blocked", False)

    updated = await DB_fnct.enable_printer_queue(printer_id, db_session, delete_blocked=delete_blocked)
    if not updated:
        raise HTTPException(status_code=404, detail="Printer not found")

    try:
        await Queue_fnct.resume_printer_queue(printer_id)
    except Exception as exc:
        warn("F->P", "resume_printer_queue failed (queue metrics may need manual refresh)", printer_id=printer_id, error=str(exc))

    return JSONResponse(content={
        "success": True,
        "queue_enabled": True,
        "octoprint_id": octoprint_id,
        "printer_id": printer_id,
    })

@router.post('/disable_printer_queue_api/{octoprint_id}/{printer_id}')
async def disable_printer_queue_api(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    updated = await DB_fnct.disable_printer_queue(printer_id, db_session)
    if not updated:
        raise HTTPException(status_code=404, detail="Printer not found")

    return JSONResponse(content={
        "success": True,
        "queue_enabled": False,
        "octoprint_id": octoprint_id,
        "printer_id": printer_id,
    })

@router.post('/pause_print/{octoprint_id}/{printer_id}')
async def pause_print(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    
    localapi_ip_port_printer_id = await _get_printer_api_payload(printer_id, db_session)
    if not localapi_ip_port_printer_id:
        return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_404_NOT_FOUND)

    await to_Local_fnct.send_raw_command(localapi_ip_port_printer_id, {"command": "M25"}, trace_id=_trace_id(trace_id=None))
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)

@router.post('/resume_print/{octoprint_id}/{printer_id}')
async def resume_print(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    
    localapi_ip_port_printer_id = await _get_printer_api_payload(printer_id, db_session)
    if not localapi_ip_port_printer_id:
        return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_404_NOT_FOUND)

    await to_Local_fnct.send_raw_command(localapi_ip_port_printer_id, {"command": "M24"}, trace_id=_trace_id(trace_id=None))
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)

@router.post('/start_print/{octoprint_id}/{printer_id}')
async def start_print(request: Request, octoprint_id: int, printer_id: int, db_session: AsyncSession = Depends(get_async_session)):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})
    
    localapi_ip_port_printer_id = await _get_printer_api_payload(printer_id, db_session)
    if not localapi_ip_port_printer_id:
        return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_404_NOT_FOUND)

    await to_Local_fnct.send_raw_command(localapi_ip_port_printer_id, {"command": "M24"}, trace_id=_trace_id(trace_id=None))
    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)

@router.post("/upload_file/{octoprint_id}/{printer_id}", response_class=HTMLResponse)
async def upload_file(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    gcode_file: UploadFile = File(..., alias="gcode_file"),
    session: AsyncSession = Depends(get_async_session)
):
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        return templates.TemplateResponse("home.html", {"request": request, "user": user})

    # Get localapi_ip_port_printer_id for the upload
    localapi_ip_port_printer_id = await _get_printer_api_payload(printer_id, session)
    
    
    try:
        result = await to_Local_fnct.upload_file(localapi_ip_port_printer_id, gcode_file, trace_id=_trace_id(trace_id=None))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload file: {str(e)}")

    return RedirectResponse(_build_dashboard_redirect_path(request, octoprint_id, printer_id), status_code=HTTP_302_FOUND)


    #await to_Local_fnct.test_command1(localapi_ip,localapi_port,octoprint_ip,octoprint_port, httpx_client)
    #await to_Local_fnct.test_command2(localapi_ip,localapi_port,octoprint_ip,octoprint_port)


@router.post("/send_command/{octoprint_id}/{printer_id}")
async def send_command_to_printer(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    command: str = Body(..., embed=True),
    db_session: AsyncSession = Depends(get_async_session)
):
    """
    Endpoint to send a command to OctoPrint.
    Takes the command text and prints it to the terminal.
    """
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail=f"Admin access required (Trace ID: {trace_id})")
    
    command_dict = {"command": command}
    
    # 1. Get the localapi_ip_port_printer_id
    try:
        localapi_ip_port_printer_id = await _get_printer_api_payload(printer_id, db_session)
    except Exception as exc:
        err("F->P", "send_command DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.send_command_to_printer",
        )
        raise HTTPException(status_code=500, detail=f"Database error while resolving printer (Trace ID: {trace_id})")
    
    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail=f"Printer communication data not found (Trace ID: {trace_id})")
    
    # 2. Send the command to the printer
    try:
        resp = await to_Local_fnct.send_raw_command(localapi_ip_port_printer_id, command_dict, trace_id=trace_id)
    except Exception as exc:
        err("F->P", "send_command LocalAPI exception", printer_id=printer_id, error=str(exc))
        raise HTTPException(status_code=502, detail=f"LocalAPI request failed (Trace ID: {trace_id})")
    
    if not _localapi_json_success(resp):
        api_error = (resp or {}).get("error") or {}
        api_message = normalize_error_message(api_error.get("message") or "LocalAPI did not respond or returned an error")
        raise HTTPException(status_code=502, detail=f"{api_message} (Trace ID: {trace_id})")
    
    # 3. Return the response
    return JSONResponse(content={
        "success": True,
        "message": f"Command received: {command}",
        "octoprint_id": octoprint_id
    })

@router.post("/connect_printer/{octoprint_id}/{printer_id}")
async def connect_printer_endpoint(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session)
):
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    # 1. Get the localapi_ip_port_printer_id
    localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_localapi_from_printer_id(printer_id, db_session)
    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail="Printer not found")
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    # 2. Connect the printer
    try:
        resp = await to_Local_fnct.connect_printer(localapi_ip, localapi_port, printer_id, trace_id=trace_id)
        if not _localapi_json_success(resp):
            raise HTTPException(status_code=502, detail="LocalAPI did not return success. Check printer connection and LocalAPI status.")
        return JSONResponse(content={
            "success": True,
            "message": "Printer connected successfully",
            "octoprint_id": octoprint_id
        })
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to connect printer: {str(e)}")

@router.post("/disconnect_printer/{octoprint_id}/{printer_id}")
async def disconnect_printer_endpoint(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session)
):
    trace_id = _trace_id(trace_id=None)
    flow("Admin", "disconnect_printer_endpoint", octoprint_id=octoprint_id, printer_id=printer_id)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    # 1. Get the localapi_ip_port_printer_id
    localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    
    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail="Printer not found")
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    # 2. Disconnect the printer
    try:
        resp = await to_Local_fnct.disconnect_printer(localapi_ip, localapi_port, printer_id, trace_id=trace_id)
        if not _localapi_json_success(resp):
            raise HTTPException(status_code=502, detail="LocalAPI did not return success. Check LocalAPI status.")
        return JSONResponse(content={
            "success": True,
            "message": "Printer disconnected successfully",
            "octoprint_id": octoprint_id
        })
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to disconnect printer: {str(e)}")

@router.post("/set_fan_speed/{octoprint_id}/{printer_id}")
async def set_fan_speed_endpoint(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session)
):
    """
    Endpoint to set the fan speed (0-100%).
    """
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail=f"Admin access required (Trace ID: {trace_id})")
    
    # Parse JSON body
    try:
        body = await request.json()
        speed = int(body.get("speed", 0))
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid request body: {str(e)} (Trace ID: {trace_id})")
    
    # Validate speed range
    if speed < 0 or speed > 100:
        raise HTTPException(status_code=400, detail=f"Speed must be between 0 and 100 (Trace ID: {trace_id})")
    
    # 1. Get the localapi_ip_port_printer_id
    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except Exception as exc:
        err("F->P", "set_fan_speed DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.set_fan_speed",
        )
        raise HTTPException(status_code=500, detail=f"Database error while resolving printer (Trace ID: {trace_id})")
    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail=f"Printer communication data not found (Trace ID: {trace_id})")
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    if not localapi_ip or not localapi_port:
        raise HTTPException(status_code=500, detail=f"LocalAPI address is missing (Trace ID: {trace_id})")
    # 2. Set fan speed
    try:
        resp = await to_Local_fnct.set_fan_speed(localapi_ip, localapi_port, printer_id, speed, trace_id=trace_id)
        if not _localapi_json_success(resp):
            api_error = (resp or {}).get("error") or {}
            api_message = normalize_error_message(api_error.get("message") or "LocalAPI did not respond or returned an error")
            raise HTTPException(status_code=502, detail=f"{api_message} (Trace ID: {trace_id})")
        return JSONResponse(content={
            "success": True,
            "message": f"Fan speed set to {speed}%",
            "octoprint_id": octoprint_id
        })
    except HTTPException:
        raise
    except Exception as e:
        message = normalize_error_message(str(e))
        raise HTTPException(status_code=500, detail=f"Failed to set fan speed: {message} (Trace ID: {trace_id})")

@router.post("/preheat/{octoprint_id}/{printer_id}")
async def preheat_endpoint(
    request: Request,
    octoprint_id: int,
    printer_id: int,
    db_session: AsyncSession = Depends(get_async_session)
):
    """
    Endpoint to preheat bed or nozzle.
    """
    trace_id = _trace_id(trace_id=None)
    user = request.session.get("user")
    if not user or user.get("type") != "admin":
        raise HTTPException(status_code=403, detail=f"Admin access required (Trace ID: {trace_id})")
    
    # Parse JSON body
    try:
        body = await request.json()
        temperature = int(body.get("temperature", 0))
        target = body.get("target", "").lower()  # "bed" or "nozzle"
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid request body: {str(e)} (Trace ID: {trace_id})")
    
    # Validate temperature range
    if temperature < 0 or temperature > 300:
        raise HTTPException(status_code=400, detail=f"Temperature must be between 0 and 300°C (Trace ID: {trace_id})")
    
    # Validate target
    if target not in ["bed", "nozzle"]:
        raise HTTPException(status_code=400, detail=f"Target must be 'bed' or 'nozzle' (Trace ID: {trace_id})")
    
    # 1. Get the localapi_ip_port_printer_id
    try:
        localapi_ip_port_printer_id = await COMMON_dbfunctions.fetch_apirequestdata_to_printer(printer_id, db_session)
    except Exception as exc:
        err("F->P", "preheat DB error", printer_id=printer_id, error=str(exc))
        await log_error(
            step="DB",
            message="Database error while resolving printer",
            trace_id=trace_id,
            error=exc,
            source="admin_monitor_printer_dashboard.preheat",
        )
        raise HTTPException(status_code=500, detail=f"Database error while resolving printer (Trace ID: {trace_id})")
    if not localapi_ip_port_printer_id:
        raise HTTPException(status_code=404, detail=f"Printer communication data not found (Trace ID: {trace_id})")
    localapi_ip = localapi_ip_port_printer_id.get("localapi_ip")
    localapi_port = localapi_ip_port_printer_id.get("localapi_port")
    if not localapi_ip or not localapi_port:
        raise HTTPException(status_code=500, detail=f"LocalAPI address is missing (Trace ID: {trace_id})")
    # 2. Preheat
    try:
        resp = await to_Local_fnct.preheat(localapi_ip, localapi_port, printer_id, temperature, target, trace_id=trace_id)
        if not _localapi_json_success(resp):
            api_error = (resp or {}).get("error") or {}
            api_message = normalize_error_message(api_error.get("message") or "LocalAPI did not respond or returned an error")
            raise HTTPException(status_code=502, detail=f"{api_message} (Trace ID: {trace_id})")
        target_name = "Bed" if target == "bed" else "Nozzle"
        return JSONResponse(content={
            "success": True,
            "message": f"{target_name} preheated to {temperature}°C",
            "octoprint_id": octoprint_id
        })
    except HTTPException:
        raise
    except Exception as e:
        message = normalize_error_message(str(e))
        raise HTTPException(status_code=500, detail=f"Failed to preheat: {message} (Trace ID: {trace_id})")

    
