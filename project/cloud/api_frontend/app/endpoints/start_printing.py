# COMMON LIBS
from common.backend_common.flow_log import flow, flow_end, ok, err, warn, serv, serv_end
from common.backend_common.step_logging import log_step
from common.backend_common.utils import format_datetime_dd_mm_yy_hh_mm
from common.backend_common.custom_exceptions import AppError, DBError, WorkflowError
from common.backend_common.api_error_handler_v2 import _trace_id

# APP LIBS
import utils.funct_database as DB_fnct
import utils.funct_queue as to_Queue_funct
import utils.funct_frontend as Frontend_fnct
from config import get_httpx_client, get_async_session, templates, UPLOAD_DIR, AsyncSessionLocal, LOCAL_TZ

# PIP LIBS
from urllib.parse import urlencode
from typing import Optional
import os
import re
from datetime import datetime, timedelta, time
from fastapi import APIRouter, Request, Depends, UploadFile, File, Form, HTTPException
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse, FileResponse
from fastapi.encoders import jsonable_encoder
from fastapi.templating import Jinja2Templates
import json
from sqlalchemy.ext.asyncio import AsyncSession
from pathlib import Path as FilePath
from uuid import uuid4
from starlette.status import HTTP_303_SEE_OTHER, HTTP_302_FOUND
from urllib.parse import quote, urlencode

router = APIRouter(prefix="/create-job")
ANY_OPTION_VALUE = "__any__"
CONFIRMATION_WINDOW_S = 5 * 60
_JOB_TYPE_LABELS = {
    "on_site": "On-site",
    "vip": "VIP",
    "normal": "Normal",
    "failed": "Failed reprint",
}


def _filament_display_name(value: Optional[str]) -> str:
    text = (value or "").strip()
    if not text or text == ANY_OPTION_VALUE:
        return "Any"
    return text


def _format_print_length_dhm(print_time: Optional[str], seconds: Optional[int] = None) -> str:
    total_seconds = 0
    try:
        if seconds is not None:
            total_seconds = int(seconds)
    except (TypeError, ValueError):
        total_seconds = 0
    if total_seconds <= 0 and print_time:
        text = str(print_time)
        days = int(re.search(r"(\d+)\s*d", text).group(1)) if re.search(r"(\d+)\s*d", text) else 0
        hours = int(re.search(r"(\d+)\s*h", text).group(1)) if re.search(r"(\d+)\s*h", text) else 0
        minutes = int(re.search(r"(\d+)\s*m", text).group(1)) if re.search(r"(\d+)\s*m", text) else 0
        secs = int(re.search(r"(\d+)\s*s", text).group(1)) if re.search(r"(\d+)\s*s", text) else 0
        total_seconds = (days * 86400) + (hours * 3600) + (minutes * 60) + secs
    if total_seconds <= 0:
        return "—"
    days = total_seconds // 86400
    hours = (total_seconds % 86400) // 3600
    minutes = (total_seconds % 3600) // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def _parse_result_datetime(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is not None:
        return dt.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return dt


def _parse_deadline(raw: str) -> datetime:
    text = (raw or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise WorkflowError(
        error_message="Deadline is required and must be a valid date and time.",
        error_code="INVALID_DEADLINE",
        status_code=422,
    )


def _enrich_job_result(result: dict | None) -> dict | None:
    if not isinstance(result, dict):
        return result
    result["estimated_finish_formatted"] = format_datetime_dd_mm_yy_hh_mm(
        result.get("estimated_finish_datetime")
    )
    result["deadline_formatted"] = format_datetime_dd_mm_yy_hh_mm(result.get("deadline_at"))
    result["requested_deadline_formatted"] = format_datetime_dd_mm_yy_hh_mm(
        result.get("requested_deadline_at")
    )
    result["earliest_possible_formatted"] = format_datetime_dd_mm_yy_hh_mm(
        result.get("earliest_possible_at") or result.get("deadline_at")
    )
    job_type = result.get("job_type") or ""
    result["job_type_label"] = _JOB_TYPE_LABELS.get(job_type, job_type)
    result["filament_type_name"] = _filament_display_name(result.get("filament_type_name"))
    result["filament_color_name"] = _filament_display_name(result.get("filament_color_name"))
    result["print_length_label"] = _format_print_length_dhm(
        result.get("print_time"),
        result.get("estimated_print_time_s"),
    )
    if result.get("use_earliest_deadline") or result.get("deadline_adjust_reason") == "earliest":
        result["requested_deadline_display"] = "Earliest possible"
    else:
        result["requested_deadline_display"] = (
            result.get("requested_deadline_formatted")
            or result.get("deadline_formatted")
            or "—"
        )
    result["deadline_too_early"] = bool(result.get("deadline_adjusted"))
    expires = _parse_result_datetime(
        result.get("confirmation_expires_at") or result.get("job_accepted_expires")
    )
    now = datetime.now(LOCAL_TZ).replace(tzinfo=None)
    if expires is not None:
        remaining = int((expires - now).total_seconds())
    else:
        remaining = CONFIRMATION_WINDOW_S
    result["confirmation_remaining_s"] = max(0, remaining)
    return result


async def _serve_owner_job_file(
    request: Request,
    job_id: int,
    db_session: AsyncSession,
    kind: str,
):
    user = request.session.get("user")
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required")
    if kind == "stl":
        meta = await DB_fnct.get_job_stl_path_for_owner(job_id, user["id"], db_session)
        missing = "STL file not found or access denied"
        media_type = "model/stl"
    else:
        meta = await DB_fnct.get_job_gcode_path_for_owner(job_id, user["id"], db_session)
        missing = "G-code not found or access denied"
        media_type = "text/plain"
    if not meta:
        raise HTTPException(status_code=404, detail=missing)
    path_str, filename = meta
    return FileResponse(
        path=path_str,
        filename=filename,
        media_type=media_type,
    )


@router.get("/download-gcode/{job_id}")
async def download_job_gcode(
    request: Request,
    job_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    """Serve the sliced G-code for a job; only the owning logged-in user may download."""
    return await _serve_owner_job_file(request, job_id, db_session, "gcode")


@router.get("/download-stl/{job_id}")
async def download_job_stl(
    request: Request,
    job_id: int,
    db_session: AsyncSession = Depends(get_async_session),
):
    """Serve the uploaded STL for a job; only the owning logged-in user may download."""
    return await _serve_owner_job_file(request, job_id, db_session, "stl")


# ============================================================================
#LAAAAAAAAAAAAAAAST VERSION
# ============================================================================

@router.get("", responses={
                200: {"description": "Start printing page"},
                303: {"description": "User not connected. Redirect to home page"},
                500: {"description": "Internal server error"},
            })
async def create_job(request: Request, db_session: AsyncSession = Depends(get_async_session)):
    """
        Home page to start a create a new print job
    """
    # 1. Verify user is logged in
    try:
        user = request.session.get("user")  
        if not user :
            return RedirectResponse(url="/", status_code=HTTP_303_SEE_OTHER)
            #return templates.TemplateResponse("home.html", {"request": request, "user": user})
        
        # 2. Get active filament types for initial page load
        filament_options = await DB_fnct.get_available_filament_options(db_session)
        printers_with_filament = await DB_fnct.get_printers_with_filament_for_display(db_session)

        # 3. Render start printing page
        can_upload = bool(printers_with_filament)
    except AppError as e:
        err("CREATE JOB", "Page load failed", error=e)
        params = urlencode({
            "message": e.error_message,
            "code": e.status_code,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    except Exception as e:
        err("CREATE JOB", "Page load failed", error=str(e))
        params = urlencode({
            "message": str(e),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    return templates.TemplateResponse("start_printing.html", {
        "request": request, 
        "result": None, 
        "user": user,
        "filament_types": filament_options["types"],
        "filament_options": filament_options,
        "printers_with_filament": printers_with_filament,
        "can_upload": can_upload,
    })



@router.post("/upload-job", responses={
                200: {"description": "Start printing page"},
                303: {"description": "User not connected. Redirect to home page"},
                500: {"description": "Internal server error"},}
             , response_class=HTMLResponse )
async def upload_job(
    request: Request, #request is the request object from the client
    stl_file: UploadFile = File(...),
    filament_type: str = Form(ANY_OPTION_VALUE),
    filament_color: str = Form(ANY_OPTION_VALUE),
    job_type: str = Form(...),
    deadline: Optional[str] = Form(None),
    use_earliest_deadline: Optional[str] = Form(None),
):
    """
    Step 1: User uploads STL file
    - Save the STL file to disk
    - Send API request to Queue API to process the new job
    - Queue API will slice, get metadata, and find suitable printer
    - Queue API returns when the job can be finished (estimated_finish_datetime)
    - Frontend displays this information to the user for confirmation
    """
    flow("STEP1","Upload form",
        stl_file=stl_file.filename,
        filament_type=filament_type,
        filament_color=filament_color,
        job_type=job_type,
        deadline=deadline,
        use_earliest_deadline=use_earliest_deadline,
    )
    try:
        trace_id = _trace_id(request)
        #flow("NEW JOB F", "trace", trace_id=trace_id)
        user = request.session.get("user")
        if not user:
            return templates.TemplateResponse("home.html", {"request": request, "user": user})
        user_id = user["id"]
        #flow("NEW JOB F", "user", user_id=user_id)
        ok("1.", "User found", user_id=user_id)
    except Exception as e:
        err("UPLOAD JOB", "User lookup failed", error=str(e))
        params = urlencode({
            "message": str(e),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    await log_step(
        "upload_job_page_started",
        phase="frontend_print",
        success_code="OK",
        trace_id=trace_id,
        user_id=user_id,
        details={"stl_file": stl_file.filename, "filament_type": filament_type, "filament_color": filament_color},
    )

    try:    
        serv("Upload job", "=================")
        name = (stl_file.filename or "").strip()
        if not name.lower().endswith(".stl"):
            raise WorkflowError(
                error_message="Only STL files are allowed. Please use a file with the .stl extension.",
                error_code="INVALID_STL_EXTENSION",
                status_code=422,
            )
        use_earliest = str(use_earliest_deadline or "").strip().lower() in {"1", "true", "on", "yes"}
        deadline_at = None if use_earliest else _parse_deadline(deadline or "")
        result = await Frontend_fnct.upload_job_service(
            request,
            stl_file,
            filament_type,
            filament_color,
            job_type,
            deadline_at,
            use_earliest_deadline=use_earliest,
        )
        if isinstance(result, dict):
            result["filament_type_name"] = filament_type
            result["filament_color_name"] = filament_color
        result = _enrich_job_result(result)
        result = await Frontend_fnct.attach_job_preview_files(result, user_id)
        serv_end("Upload job", "=================")
        jid = None
        if isinstance(result, dict):
            jid = result.get("job_id")
        await log_step(
            "upload_job_queued_for_confirmation",
            phase="frontend_print",
            success_code="OK",
            trace_id=trace_id,
            user_id=user_id,
            details={"job_id": jid},
        )
        # get new db session
        async with  AsyncSessionLocal() as new_db_session:
            printers = await DB_fnct.get_printers_with_filament_for_display(new_db_session)
            filament_options = await DB_fnct.get_available_filament_options(new_db_session)
            can_upload = bool(printers)
        
    except AppError as exc:
        print("Custom error code: ", exc.error_code)
        print("alle error details: ", exc.to_error_popup())
        async with AsyncSessionLocal() as err_db:
            filament_options = await DB_fnct.get_available_filament_options(err_db)
            printers_with_filament = await DB_fnct.get_printers_with_filament_for_display(err_db)
            can_upload = bool(printers_with_filament)
        err_text = Frontend_fnct.user_visible_message_for_app_error(exc)
        return templates.TemplateResponse(
            "start_printing.html",
            {
                "user": user,
                "request": request,
                "filament_types": filament_options["types"],
                "filament_options": filament_options,
                "printers_with_filament": printers_with_filament,
                "can_upload": can_upload,
                "result": {
                    "error": err_text,
                    "error_code": exc.error_code,
                    "trace_id": exc.trace_id,
                },
            },
            status_code=exc.status_code,
        )
    except Exception as e:
        err("Upload job", "Unhandled exception", error=e)
        params = urlencode({
            "message": str(e),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
        

    
    flow_end("Upload job", "=================")
    return templates.TemplateResponse(
        "start_printing.html",
        {
            "request": request,
            "user": user,
            "result": result,
            "printers_with_filament": printers,
            "filament_types": filament_options["types"],
            "filament_options": filament_options,
            "can_upload": can_upload,
        },
    )
    
    

@router.post("/confirm", response_class=HTMLResponse)
async def confirm_job(
    request: Request,
    job_id: int = Form(...),
    decision: str = Form(...),
    db_session: AsyncSession = Depends(get_async_session)
):
    """
    Step 2: User confirms or rejects the proposed finish time
    - User clicks "Yes" (accept) or "No" (reject) button
    - Frontend sends the user's answer back to Queue API
    - Queue API will queue the job if accepted, or cancel it if rejected
    """
    flow("STEP1", "========== Confirm Job ==========")
    trace_id = _trace_id(request)
    await log_step(
        "confirm_job_page_started",
        phase="frontend_print",
        success_code="OK",
        trace_id=trace_id,
        details={"job_id": job_id, "decision": decision},
    )
    def _popup_redirect(message_code: str, message: str, message_type: str = "error"):
            params = {
                "popup": "1",
                "popup_type": message_type,
                "popup_message": message,
                "popup_code": message_code
            }
            if trace_id:
                params["popup_trace_id"] = trace_id
            return RedirectResponse(
                url=f"/auth/register?{urlencode(params, quote_via=quote)}",
                status_code=HTTP_302_FOUND
            ) 
    try:
        #flow("CONFIRM JOB", "trace", trace_id=trace_id)
        user = request.session.get("user")
        if not user:
            return templates.TemplateResponse("home.html", {"request": request, "user": user})
        ok("1.", "User found", user_id=user["id"])
        accept = str(decision).lower() in ["yes", "accept", "true", "1", "ok"]
    except AppError as e:
        err("CONFIRM JOB", "Failed to get user", error=e)
        params = urlencode({
            "message": e.error_message,
            "code": e.status_code,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    except Exception as e:
        err("CONFIRM JOB", "Failed to get user", error=str(e))
        params = urlencode({
            "message": str(e),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
  
    try:
        serv("Confirm job service", "=================")
        resp = await Frontend_fnct.confirm_job_service(job_id, accept)
        resp = _enrich_job_result(resp)
        #resp=await to_Queue_funct.confirm_job(job_id, accept)
        serv_end("Confirm job service", "=================")
        await log_step(
            "confirm_job_finished",
            phase="frontend_print",
            success_code="OK",
            trace_id=trace_id,
            user_id=user["id"],
            details={"job_id": job_id, "accept": accept, "status": resp.get("status")},
        )
    except AppError as e:
        err("CONFIRM JOB", "Failed to confirm job", error=str(e))
        params = urlencode({
            "message": str(e),
            "code": e.status_code,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    except Exception as e:
        flow_end("STEP1", "========== Confirm Job ==========")
        params = urlencode({
            "message": str(e),
            "code": 500,
            "trace_id": _trace_id(request) or "",
        })
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
        
        

    if resp["status"] == "cancelled_by_user":
        ok("2.", "Job cancelled by user", job_id=job_id)
        # Keep backend status for logic, but show a user-friendly success message in UI.
        resp["status_message"] = "Cancelled confirmation"
        resp["status_variant"] = "success"
        # return message with cancel confirmation on confirm job page
        flow_end("STEP1", "========== Confirm Job ==========")
        return templates.TemplateResponse(
            "start_printing.html",
            {
                "request": request,
                "result": resp,
                "user": user,
            },
            status_code=200,
        )         
    elif resp["status"] == "queued":
        ok("2.", "Job queued", job_id=job_id)
        printers_with_filament = []
        filament_options = {
            "types": [],
            "colors": [],
            "type_to_colors": {},
            "color_to_types": {},
            "type_name_to_id": {},
            "color_name_to_id": {},
            "pairs": [],
        }
        can_upload = False
        try:
            printers_with_filament, filament_options, can_upload, resp = await Frontend_fnct.display_data_service(
                job_id, resp, user["id"], user_email=user.get("email")
            )
        except Exception as e:
            err("CONFIRM JOB", "Failed to build display data", error=e)
            resp.setdefault("user_email", user.get("email"))
            try:
                async with AsyncSessionLocal() as err_db:
                    filament_options = await DB_fnct.get_available_filament_options(err_db)
                    printers_with_filament = await DB_fnct.get_printers_with_filament_for_display(err_db)
                    can_upload = bool(printers_with_filament)
            except Exception as load_e:
                err("CONFIRM JOB", "Failed to load fallback filament options", error=load_e)
        flow_end("STEP1", "========== Confirm Job ==========")
        return templates.TemplateResponse(
            "start_printing.html",
            {
                "request": request,
                "result": resp,
                "user": user,
                "filament_types": filament_options.get("types") or [],
                "filament_options": filament_options,
                "printers_with_filament": printers_with_filament,
                "can_upload": can_upload,
            },
        )
    elif resp["status"] == "expired":
        err("2. Job expired", job_id=job_id)
        flow_end("STEP1", "========== Confirm Job ==========")
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)
    else:
        flow_end("STEP1", "========== Confirm Job ==========")
        return RedirectResponse(url=f"/error?{params}", status_code=HTTP_303_SEE_OTHER)

    # display_data_service
    

   



