from fastapi import APIRouter, Request, Depends, HTTPException
from models.frontend import NewJob, ConfirmJob, ResponseNewJob, ResponseConfirmJob

from common.backend_common.flow_log import flow, ok, warn, err, serv, serv_end, flow_end
from common.backend_common.step_logging import log_step
from prusa_slicer import prusa_slicer as slicer
from fastapi.responses import JSONResponse
import os
from config import UPLOAD_DIR, PROFILES_PATH, PRUSASLICER_PATH, get_async_session
from config import AsyncSessionLocal  # already exported from common.backend_common.db
#from common.backend_common.api_error_handler_v1 import _trace_id, APIRequestError, APITimeoutError, APIConnectionError, APIHTTPStatusError
#from common.backend_common.db_error_handler import DBRequestError
from common.backend_common.api_error_handler_v2 import _trace_id
from common.backend_common.custom_exceptions import AppError
router = APIRouter(prefix="/frontend")

from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel
from datetime import datetime
from typing import Any

from common.backend_common.custom_exceptions import AppError
# NEW FILES
import utils.funct_queue as Queue_fnct
import utils.funct_database as DB_fnct
import utils.funct_local as to_Local_fnct
import common.backend_common.database_functions as Com_DB_fnct
from common.backend_common.tables import PrinterStatus

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


# UNUSED (auto-commented): serialize_datetime
# def serialize_datetime(obj: Any) -> Any:
    # """Recursively convert datetime objects to ISO format strings."""
    # if isinstance(obj, datetime):
        # return obj.isoformat()
    # elif isinstance(obj, dict):
        # return {key: serialize_datetime(value) for key, value in obj.items()}
    # elif isinstance(obj, list):
        # return [serialize_datetime(item) for item in obj]
    # else:
        # return obj


"""@router.get("/queue_status")
async def queue_status(request: Request):
    
    return {"queue_status": "All systems operational"}"""


@router.post("/new_job",
             response_model=ResponseNewJob, 
             responses={
                201: {"description": "Job created (pending user confirmation)"},
                409: {"description": "No suitable printer found"},
                422: {"description": "Invalid STL file (empty, corrupted, or not found)"},
                500: {"description": "Slicing or metadata extraction failed"},
            })
async def new_job(request: Request, new_job : NewJob):
    """
    Process a new job request from the frontend.
    
    Flow:
        pass
    1. Slice the STL file to GCODE
    2. Extract metadata (print time, filament weight, dimensions)
    3. Find a suitable printer for this job
    4. Estimate when the job can be finished (estimated_finish_datetime)
    5. Return this information to frontend WITHOUT queuing the job yet
    6. Frontend will show finish time to user and wait for confirmation
    """
    flow("STEP1", "========== New JOB ==========")
    trace_id = _trace_id(request)
    await log_step(
        "http_new_job_request",
        phase="queue_http",
        success_code="OK",
        trace_id=trace_id,
        details={"file_id": new_job.file_id, "user_id": new_job.user_id},
    )
    PROFILE_PATH = PROFILES_PATH / "prusa_mini.ini"
    
    
    
    try: 
        serv("New job", "=================")
        result = await Queue_fnct.new_job_service(new_job)
        serv_end("New job", "=================")
        metadata = result["metadata"]
        job_row = result["job_row"]
        queue_row = result["queue_row"]
        spool_row = result["spool_row"]
        schedule = result.get("schedule")
        flow_end("New job service", "=================")
        await log_step(
            "http_new_job_ok",
            phase="queue_http",
            success_code="OK",
            trace_id=trace_id,
            details={"job_id": job_row.job_id, "suggested_printer_id": queue_row.printer_id},
        )
        response = ResponseNewJob(
            print_time=metadata["print_time"] or "",
            filament_weight_g=metadata.get("filament_weight_g") or 0.0,
            job_id=job_row.job_id,
            filament_type_id=spool_row.filament_type_id,
            filament_color_id=spool_row.filament_color_id,
            estimated_finish_datetime=queue_row.estimated_finish,
            estimated_start_datetime=queue_row.estimated_start,
            suggested_printer_id=queue_row.printer_id,
            confirmation_required=True,
            job_type=getattr(schedule, "job_type", None) or getattr(job_row, "job_type", None),
            submitted_job_type=getattr(schedule, "submitted_job_type", None) or getattr(job_row, "submitted_job_type", None),
            deadline_at=getattr(schedule, "deadline_at", None) or getattr(job_row, "deadline_at", None),
            requested_deadline_at=getattr(schedule, "requested_deadline_at", None) or getattr(job_row, "requested_deadline_at", None),
            earliest_possible_at=getattr(schedule, "earliest_possible_at", None),
            deadline_adjusted=bool(getattr(schedule, "deadline_adjusted", False)),
            deadline_adjust_reason=getattr(schedule, "deadline_adjust_reason", None),
            on_site_downgraded=bool(getattr(schedule, "on_site_downgraded", False)),
            use_earliest_deadline=bool(getattr(schedule, "use_earliest_deadline", False)),
            confirmation_expires_at=getattr(job_row, "job_accepted_expires", None),
        )
        #ok("NEW JOB Q", "END", response=response)
        return response
    except AppError as e:
        await log_step(
            "http_new_job_failed",
            phase="queue_http",
            success_code=f"ERR_{e.error_code}" if getattr(e, "error_code", None) else "ERR_APP",
            trace_id=trace_id,
            details={"message": str(e)},
        )
        err("NEW JOB Q", "AppError", error=e)
        print("error code: ", e.error_code)
        #flow("NEW JOB Q", "AppError detail", detail=e.to_dict())
        print("alle error details: ", e.to_error_popup())
        raise HTTPException(status_code=e.status_code, detail=e.to_error_popup())
    except Exception as e:
        await log_step(
            "http_new_job_failed",
            phase="queue_http",
            success_code="ERR_EXCEPTION",
            trace_id=trace_id,
            details={"message": str(e)},
        )
        err("Exception NEW JOB Q", "Exception", error=e)

        raise HTTPException(status_code=500, detail=str(e))


@router.post("/confirm_job", 
             response_model=ResponseConfirmJob)
async def confirm_job(request: Request, body: ConfirmJob):
    """
    Process user's confirmation decision for a job.
    
    Flow:
        pass
    - User saw the estimated finish time and clicked "Yes" or "No"
    - Frontend sends the user's answer here
    - If accept=True: Queue the job (add to print queue)
    - If accept=False: Cancel the job (mark as cancelled_by_user)
    """
    trace_id = _trace_id(request)

    flow("STEP1", "========== Confirm Job ==========")
    job_id = body.job_id
    await log_step(
        "http_confirm_job_request",
        phase="queue_http",
        success_code="OK",
        trace_id=trace_id,
        details={"job_id": job_id, "accept": body.accept},
    )
    try:
        return await Queue_fnct.main_confirm_job_service(job_id, body.accept)
    except AppError as e:
        
        if e.error_code == "WORKFLOW_ERROR_NO_SUITABLE_PRINTER_FOUND":
            print("No suitable printer found")
            return JSONResponse(content={"error": "No suitable printer found"}, status_code=409)
        print(e.to_error_popup())
        if e.error:
            print(e.error)
        else:
            print("No error exception")
        err("CONFIRM JOB Q", "AppError", error=e)
        raise HTTPException(status_code=e.status_code, detail=e.to_error_popup())
    except Exception as e:
        print(e)
        err("CONFIRM JOB Q", "Exception", error=e)
        raise HTTPException(status_code=500, detail=str(e))

class ResumePrinterQueueBody(BaseModel):
    printer_id: int





class UnblockPrinterBody(BaseModel):
    printer_id: int


class ManualCompleteCleanupBody(BaseModel):
    printer_id: int
    stock_position: str = "manual"


@router.post("/manual_complete_cleanup")
async def manual_complete_cleanup(body: ManualCompleteCleanupBody, db_session: AsyncSession = Depends(get_async_session)):
    flow("Frontend -> Queue", "Manual complete cleanup", printer_id=body.printer_id)
    await log_step(
        "http_manual_complete_cleanup",
        phase="queue_http",
        success_code="OK",
        details={"printer_id": body.printer_id, "stock_position": body.stock_position},
    )
    try:
        await Queue_fnct.manual_complete_cleanup_for_printer_service(
            body.printer_id, body.stock_position, db_session
        )
        return {"ok": True}
    except AppError as e:
        err("F->Q", "manual_complete_cleanup failed", printer_id=body.printer_id, error=str(e))
        raise HTTPException(status_code=e.status_code, detail=e.error_message)


@router.post("/unblock_printer")
async def unblock_printer(body: UnblockPrinterBody, db_session: AsyncSession = Depends(get_async_session)):
    flow("Frontend -> Queue", "Unblock printer", printer_id=body.printer_id)
    await log_step(
        "http_unblock_printer",
        phase="queue_http",
        success_code="OK",
        details={"printer_id": body.printer_id},
    )
    try:
        printer_row = await Com_DB_fnct.get_printer_row(body.printer_id, db_session)
        if printer_row is None:
            raise HTTPException(status_code=404, detail="Printer not found")
        prior_reason = printer_row.blocked_reason

        await DB_fnct.clear_printer_manual_unblock(body.printer_id, db_session)
        await db_session.commit()

        result = await Queue_fnct.resume_printer_after_manual_unblock(
            body.printer_id, prior_reason, db_session
        )
        return {"ok": True, "result": result}
    except Exception as e:
        err("F->Q", "Unblock printer failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))

class UnblockArmBody(BaseModel):
    arm_id: int
    localapi_ip: str
    localapi_id: int

@router.post("/unblock_arm")
async def unblock_arm(body: UnblockArmBody, db_session: AsyncSession = Depends(get_async_session)):
    flow("Frontend -> Queue", "Unblock arm", arm_id=body.arm_id)
    await log_step(
        "http_unblock_arm",
        phase="queue_http",
        success_code="OK",
        details={"arm_id": body.arm_id, "localapi_id": body.localapi_id},
    )
    try:
        # 1. Unblock arm and its printers in the DB
        await DB_fnct.unblock_localapi_components(body.arm_id, body.localapi_id, db_session)
        
        # 2. Get highest priority pending cleanup task
        stuck_task = await DB_fnct.get_highest_priority_pending_cleanup_task(body.arm_id, db_session)
        if stuck_task:
            await Queue_fnct.cleanup_next_cleanup_task_service(stuck_task.cleanup_id, body.localapi_ip, db_session)
        return {"ok": True, "resumed_task": stuck_task.cleanup_id if stuck_task else None}
    except Exception as e:
        err("F->Q", "Unblock arm failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
class TestErrorBody(BaseModel):
    error_nmb: int


@router.post("/test")
async def test(body: TestErrorBody, request: Request):
    """
    Test endpoint to simulate different error scenarios.
    Use JSON body {"error_nmb": <int>} to trigger a case.
    """
    flow("Queue API", "Test endpoint called")
    trace_id = _trace_id(request)
    flow("Queue API", "test trace", trace_id=trace_id)
    error_nmb = body.error_nmb

    if error_nmb == 1:
        flow("Queue API", "test raising AppError case 1")
        custom_error_message = "Failed to find OctoPrint instance: 1"
        details = {"custom_error_message": custom_error_message}
        raise AppError(
            message="Test error",
            code="http_404",
            status_code=404,
            retry=False,
            details=details
        )
    elif error_nmb == 2:
        flow("Queue API", "test raising AppError case 2")
        raise AppError(
            message="Test error",
            code="http_404",
            status_code=404,
            retry=False,
        )
    elif error_nmb == 3:
        raise AppError(
            code="http_404",
            message="Test error",
            status_code=404,
            retry=False,
        )
    elif error_nmb == 4:
        raise AppError(
            code="http_409",
            message="Test error",
            status_code=409,
        )
    elif error_nmb == 5:
        raise AppError(
            code="http_422",
            message="Test error",
            status_code=422,
            retry=False,
        )
    elif error_nmb == 6:
        raise AppError(
            code="http_401",
            message="Test error",
            status_code=401,
            retry=False,
        )
    elif error_nmb == 7:
        return JSONResponse(
            content={"ok": False, "error": {"code": "http_429", "message": "Test error"}},
            status_code=429,
        )
    elif error_nmb == 9:
        return JSONResponse(
            content={"ok": False, "error": {"code": "http_502", "message": "Test error"}},
            status_code=502,
        )
    elif error_nmb == 10:
        return JSONResponse(
            content={"ok": False, "error": {"code": "http_503", "message": "Test error"}},
            status_code=503,
        )
    elif error_nmb == 11:
        return JSONResponse(
            content={
                "ok": False,
                "error": {
                    "code": "timeout",
                    "message": "Simulated timeout",
                    "status_code": 504,
                    "retry": True,
                    "details": {"simulated": True},
                },
                "trace_id": "test-trace-id",
            },
            status_code=504,
        )
    elif error_nmb == 12:
        return JSONResponse(
            content={
                "ok": False,
                "error": {
                    "code": "connection_error",
                    "message": "Simulated connection error",
                    "status_code": 502,
                    "retry": True,
                    "details": {"simulated": True},
                },
                "trace_id": "test-trace-id",
            },
            status_code=502,
        )
    elif error_nmb == 13:
        return JSONResponse(
            content={
                "ok": False,
                "error": {
                    "code": "request_error",
                    "message": "Simulated request error",
                    "status_code": 502,
                    "retry": True,
                    "details": {"simulated": True},
                },
                "trace_id": "test-trace-id",
            },
            status_code=502,
        )
    elif error_nmb == 14:
        raise RuntimeError("Simulated unhandled exception")
    elif error_nmb == 15:
        return JSONResponse(
            content={
                "ok": False,
                "error": {
                    "code": "custom_json_error",
                    "message": "Simulated JSON error body",
                    "details": {"field": "example", "reason": "invalid"},
                },
            },
            status_code=500,
        )

    return JSONResponse(
        content={
            "ok": False,
            "error": {
                "code": "invalid_error_nmb",
                "message": "Unknown error_nmb. Use 1-15.",
                "details": {"supported": list(range(1, 16))},
            },
        },
        status_code=400,
    )
        





    


