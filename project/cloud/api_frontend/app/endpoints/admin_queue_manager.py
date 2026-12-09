from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_302_FOUND

from common.backend_common.api_error_handler_v2 import _trace_id
from common.backend_common.custom_exceptions import AppError
from common.backend_common.flow_log import err
from config import LOCAL_TZ, get_async_session, templates
import utils.funct_database as DB_fnct

router = APIRouter(prefix="/admin/tools/queue-manager")

DAY_START_HOUR = 8
DAY_END_HOUR = 17


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=LOCAL_TZ)
    return parsed.astimezone(LOCAL_TZ)


def _print_time_label(seconds: Any) -> str:
    try:
        total = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    if total <= 0:
        return "—"
    hours = total // 3600
    minutes = (total % 3600) // 60
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def _display_status(job: Dict[str, Any]) -> str:
    job_status = str(job.get("job_status") or "").strip().lower()
    queue_status = str(job.get("status") or "").strip().lower()
    if job_status == "stored":
        return "stored"
    return queue_status or job_status or "queued"


def _day_segments(
    start_dt: datetime,
    end_dt: datetime,
    period_start: datetime,
    num_days: int,
) -> List[Dict[str, Any]]:
    start_dt = start_dt.astimezone(LOCAL_TZ) if start_dt.tzinfo else start_dt.replace(tzinfo=LOCAL_TZ)
    end_dt = end_dt.astimezone(LOCAL_TZ) if end_dt.tzinfo else end_dt.replace(tzinfo=LOCAL_TZ)
    period_start = period_start.astimezone(LOCAL_TZ) if period_start.tzinfo else period_start.replace(tzinfo=LOCAL_TZ)
    segments: List[Dict[str, Any]] = []
    for day_index in range(num_days):
        day_start = period_start + timedelta(days=day_index)
        day_end = day_start + timedelta(days=1)
        overlap_start = max(start_dt, day_start)
        overlap_end = min(end_dt, day_end)
        if overlap_end <= overlap_start:
            continue
        start_minutes = (overlap_start - day_start).total_seconds() / 60.0
        duration_minutes = (overlap_end - overlap_start).total_seconds() / 60.0
        left_pct = (start_minutes / 1440.0) * 100.0
        width_pct = (duration_minutes / 1440.0) * 100.0
        if width_pct <= 0:
            continue
        if left_pct + width_pct > 100:
            width_pct = max(0.0, 100.0 - left_pct)
        segments.append(
            {
                "day_index": day_index,
                "left_pct": round(left_pct, 4),
                "width_pct": round(width_pct, 4),
                "start_label": overlap_start.strftime("%H:%M"),
                "end_label": overlap_end.strftime("%H:%M"),
                "lane_index": 0,
                "lane_count": 1,
            }
        )
    return segments


def _assign_farm_lane_layout(printers: List[Dict[str, Any]], num_days: int) -> None:
    """Stack overlapping jobs into vertical lanes inside each printer/day cell."""
    for printer in printers:
        by_day: Dict[int, List[Dict[str, Any]]] = {i: [] for i in range(num_days)}
        for job in printer.get("jobs") or []:
            for seg in job.get("segments") or []:
                by_day.setdefault(int(seg["day_index"]), []).append(seg)
        day_lane_counts = [1] * num_days
        for day_index, segs in by_day.items():
            if not segs:
                continue
            sorted_segs = sorted(segs, key=lambda s: (s["left_pct"], -s["width_pct"]))
            lane_ends: List[float] = []
            for seg in sorted_segs:
                start = float(seg["left_pct"])
                visual_end = start + float(seg["width_pct"])
                placed = False
                for i, end in enumerate(lane_ends):
                    if end <= start + 0.01:
                        seg["lane_index"] = i
                        lane_ends[i] = visual_end
                        placed = True
                        break
                if not placed:
                    seg["lane_index"] = len(lane_ends)
                    lane_ends.append(visual_end)
            lane_count = max(len(lane_ends), 1)
            for seg in segs:
                seg["lane_count"] = lane_count
            if 0 <= day_index < num_days:
                day_lane_counts[day_index] = lane_count
        printer["day_lane_counts"] = day_lane_counts


def _build_farm_rows(
    printers: List[Dict[str, Any]],
    jobs: List[Dict[str, Any]],
    period_start: datetime,
    num_days: int,
    week_offset: int,
) -> List[Dict[str, Any]]:
    by_printer: Dict[int, List[Dict[str, Any]]] = {int(p["printer_id"]): [] for p in printers}
    for job in jobs:
        start_dt = _parse_iso(job.get("estimated_start"))
        end_dt = _parse_iso(job.get("estimated_finish"))
        if not start_dt or not end_dt or end_dt <= start_dt:
            continue
        printer_id = int(job.get("printer_id") or 0)
        enriched = dict(job)
        enriched["display_status"] = _display_status(job)
        enriched["estimated_print_time_label"] = _print_time_label(job.get("estimated_print_time_s"))
        enriched["segments"] = _day_segments(start_dt, end_dt, period_start, num_days)
        enriched["filament_label"] = (
            f"{job.get('filament_type_name') or '—'} {job.get('filament_color_name') or ''}".strip()
            + f" · {round(float(job.get('filament_grams') or 0))} g"
        )
        by_printer.setdefault(printer_id, []).append(enriched)

    rows: List[Dict[str, Any]] = []
    for printer in printers:
        printer_id = int(printer["printer_id"])
        rows.append(
            {
                **printer,
                "jobs": by_printer.get(printer_id, []),
                "agenda_url": (
                    f"/admin/printer_dashboard/{printer['octoprint_id']}/{printer_id}/queue_agenda"
                    f"?week_offset={week_offset}&days={num_days}"
                    if printer.get("octoprint_id")
                    else ""
                ),
            }
        )
    _assign_farm_lane_layout(rows, num_days)
    return rows


@router.get("")
@router.get("/")
async def farm_queue_schedule(
    request: Request,
    week_offset: int = 0,
    days: int = 7,
    db_session: AsyncSession = Depends(get_async_session),
):
    try:
        trace_id = _trace_id(trace_id=None)
    except Exception as e:
        err("QUEUE MANAGER", "Failed to get trace id", error=str(e))
        return RedirectResponse(f"/admin/tools?error={quote(str(e))}", status_code=HTTP_302_FOUND)

    try:
        user = request.session.get("user")
        if not user or user.get("type") != "admin":
            return templates.TemplateResponse("home.html", {"request": request, "user": user}, status_code=409)
    except Exception as e:
        err("QUEUE MANAGER", "Failed to get user", error=str(e))
        return RedirectResponse(
            f"/admin/tools?error={quote(str(e))}&trace_id={trace_id}",
            status_code=HTTP_302_FOUND,
        )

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

    try:
        schedule = await DB_fnct.get_farm_queue_schedule(week_start, week_end, db_session)
    except AppError as exc:
        err("QUEUE MANAGER", "Failed to load farm schedule", error=str(exc))
        return RedirectResponse(
            f"/admin/tools?error={quote('Failed to load farm schedule')}&trace_id={trace_id}",
            status_code=HTTP_302_FOUND,
        )

    day_labels = [
        {
            "label": (week_start + timedelta(days=i)).strftime("%A"),
            "date": (week_start + timedelta(days=i)).strftime("%d %b"),
            "weekend": (week_start + timedelta(days=i)).weekday() >= 5,
            "night_am_pct": round(DAY_START_HOUR / 24 * 100, 3),
            "night_pm_left_pct": round(DAY_END_HOUR / 24 * 100, 3),
            "night_pm_width_pct": round((24 - DAY_END_HOUR) / 24 * 100, 3),
        }
        for i in range(days)
    ]
    now_marker = None
    if week_start <= now_local < week_end:
        day_index = (now_local.date() - week_start.date()).days
        minutes = now_local.hour * 60 + now_local.minute
        now_marker = {
            "day_index": day_index,
            "left_pct": round((minutes / 1440.0) * 100.0, 3),
            "label": now_local.strftime("%H:%M"),
        }

    printers = _build_farm_rows(
        schedule["printers"], schedule["jobs"], week_start, days, week_offset
    )

    return templates.TemplateResponse(
        "farm_queue_schedule.html",
        {
            "request": request,
            "user": user,
            "week_offset": week_offset,
            "days": days,
            "week_start": week_start,
            "week_end_display": week_end_display,
            "period_label": period_label,
            "job_count": len(schedule["jobs"]),
            "printer_count": len(printers),
            "day_labels": day_labels,
            "now_marker": now_marker,
            "printers": printers,
        },
        status_code=200,
    )
