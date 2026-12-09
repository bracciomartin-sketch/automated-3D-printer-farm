
# App Specific
import utils.funct_queue as Queue_fnct
from config import get_async_session  # UPLOAD_DIR, PROFILES_PATH, PRUSASLICER_PATH UNUSED here


# Custom Common 
from common.backend_common.api_error_handler_v2 import _trace_id
from common.backend_common.flow_log import ok, err, flow, warn, flow_end, serv, serv_end
from common.backend_common.step_logging import log_step, log_error
import common.backend_common.database_functions as COMMONFNCT
from common.backend_common.custom_exceptions import AppError
# PIP libs

from fastapi import HTTPException, APIRouter, Request, Depends
from fastapi.responses import JSONResponse

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import time
from pydantic import BaseModel, Field
from typing import Optional, Any
import traceback

router = APIRouter(prefix="/queue")

# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================
class EventError(BaseModel):
    """Error info for error events."""
    reason: str

class EventDetails(BaseModel):
    """Details for start, done, and error events."""
    filament_remaining: Optional[int] = None
    print_time_left: Optional[int] = None
    print_time: Optional[int] = None
    percentage_done: Optional[float] = None
    error: Optional[EventError] = None  # Some events send error: None inside details


class LeoPluginEvent(BaseModel):
    """Leo Plugin event payload: start, done, or error."""
    printer_id: int
    job_id: int
    event: str
    details: EventDetails
    error: Optional[EventError] = None
    
@router.post("/system/job-status")
async def queue_status(
    request: Request,
    job_hook_data: LeoPluginEvent,
    db_session: AsyncSession = Depends(get_async_session),
):
    trace_id = _trace_id(request)
    #flow("JOB STATUS", "job_hook_data", payload=job_hook_data.model_dump_json())
    localapi_ip = request.client.host
    flow("STEP3 JOB STATUS","==========================")
    await log_step(
        "http_job_status_event",
        phase="queue_localapi",
        success_code="OK",
        trace_id=trace_id,
        details={
            "event": job_hook_data.event,
            "job_id": job_hook_data.job_id,
            "printer_id": job_hook_data.printer_id,
            "localapi_ip": localapi_ip,
        },
    )
    # Job status Function service
    if job_hook_data.event == "start":
        flow("EVENT START", f"Job id: {job_hook_data.job_id}")
        # ================
        # START
        # ================
        try:
            serv("JOB STATUS START", "=================")
            resp = await Queue_fnct.job_status_start_service(localapi_ip, job_hook_data, db_session)
            serv_end("JOB STATUS START", "=================")

            if resp:
                flow_end("STEP3 JOB STATUS", "==========================")
                return JSONResponse(
                    status_code=200,
                    content={"ok": True},
                )

        except AppError as e:
            await log_error(step="job start status", success_code="ERR", message="Error start status", error=e)
            return JSONResponse(
                status_code=e.status_code,
                content={"ok": False, "data": {"error": e.error_message}, "trace_id": trace_id},
            )  
        except Exception as e:
            await log_error(step="job start status", success_code="ERR", message="Error start status", error=e)
            return JSONResponse(
                status_code=500,
                content={"ok": False, "data": {"error": "Internal server error"}, "trace_id": trace_id},
            )
    elif job_hook_data.event == "done": 
        flow("EVENT DONE", f"Job id: {job_hook_data.job_id}")
        # ================
        # DONE
        # ================
        try:
            serv("JOB STATUS DONE", "=================")
            res =  await Queue_fnct.job_status_done_service(localapi_ip, job_hook_data, db_session)
            serv_end("JOB STATUS DONE", "=================")
            if res:
                flow_end("STEP3 JOB STATUS", "==========================")
                return JSONResponse(
                    status_code=200,
                    content={"ok": True},
                )
            else:
                flow_end("STEP3 JOB STATUS", "==========================")
                return JSONResponse(
                    status_code=200,
                    content={"ok": False},
                )
        except AppError as e:
            await log_error(step="job done status", success_code="ERR", message="Error done status", error=e)
            return JSONResponse(
                status_code=e.status_code,
                content={"ok": False, "data": {"error": e.error_message}, "trace_id": trace_id},
            )
        except Exception as e:
            await log_error(step="job done status", success_code="ERR", message="Error done status", error=e)
            return JSONResponse(
                status_code=500,
                content={"ok": False, "data": {"error": "Internal server error"}, "trace_id": trace_id},
            )
    elif job_hook_data.event == "failed":
        flow("EVENT FAILED", f"Job id: {job_hook_data.job_id}")
        # ================
        # FAILED
        # ================
        try:
            serv("JOB STATUS FAILED", "=================")
            resp = await Queue_fnct.job_status_failed_service(localapi_ip, job_hook_data, db_session)
            serv_end("JOB STATUS FAILED", "=================")
            if resp:
                flow_end("STEP3 JOB STATUS", "==========================")
                return JSONResponse(
                    status_code=200,
                    content={"ok": True},
                )
            else:
                flow_end("STEP3 JOB STATUS", "==========================")
                return JSONResponse(
                    status_code=200,
                    content={"ok": False},
                )
        except AppError as e:
            await log_error(step="job failed status", success_code="ERR", message="Error failed status", error=e)
            return JSONResponse(
                status_code=e.status_code,
                content={"ok": False, "data": {"error": e.error_message}, "trace_id": trace_id},
            )
        except Exception as e:
            await log_error(step="job failed status", success_code="ERR", message="Error failed status", error=e)
            return JSONResponse(
                status_code=500,
                content={"ok": False, "data": {"error": "Internal server error"}, "trace_id": trace_id},
            )
    else:
        # ================
        # INVALID EVENT
        # ================
        return JSONResponse(
            status_code=400,
            content={"ok": False, "data": {"error": "Invalid event"}, "trace_id": trace_id},
        )
    
 



class ErrorCleanupBody(BaseModel):
    cleanup_id: int
    error_message: str
    error_code: int = Field(..., ge=0, le=2)




@router.post("/arm/error_cleanup")
async def error_cleanup(
    request: Request,
    body: ErrorCleanupBody,
    db_session: AsyncSession = Depends(get_async_session),
):
    """Receive error cleanup notification from LocalAPI (robot arm failed)."""
    localapi_ip = request.client.host
    trace_id = _trace_id(request)
    flow("STEP4 Cleanup", "==================Error==========================")
    await log_step(
        "http_cleanup_failed",
        phase="queue_localapi",
        success_code="OK",
        trace_id=trace_id,
        details={"cleanup_id": body.cleanup_id, "error_code": body.error_code},
    )
    try:
        serv("CLEANUP", "==========================")
        resp = await Queue_fnct.cleanup_failed_service(
            cleanup_id=body.cleanup_id,
            error_code=body.error_code,
            error_message=body.error_message,
            localapi_ip=localapi_ip,
            db_session=db_session,
        )
        serv_end("CLEANUP", "==========================")
        
    except AppError as e:
        # Print error code
        await log_error(step="cleanup failed", success_code="ERR", message="Error cleanup failed", error=e)
        return JSONResponse(
            status_code=e.status_code,
            content={"ok": False, "data": {"error": e.error_message}, "trace_id": trace_id},
        )
    except Exception as e:
        # Print error details
        await log_error(step="cleanup failed", success_code="ERR", message="Error cleanup failed", error=e)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "data": {"error": "Internal server error"}, "trace_id": trace_id},
        )
    

class CompleteCleanupBody(BaseModel):
    cleanup_id: int
    stock_position: str


@router.post("/arm/complete_cleanup")
async def complete_cleanup(
    request: Request,
    body: CompleteCleanupBody,
    db_session: AsyncSession = Depends(get_async_session),
):
    localapi_ip = request.client.host
    trace_id = _trace_id(request)
    
    flow("STEP4 CLEANUP SUCCESS", "==========================")
    await log_step(
        "http_cleanup_complete",
        phase="queue_localapi",
        success_code="OK",
        trace_id=trace_id,
        details={"cleanup_id": body.cleanup_id, "stock_position": body.stock_position},
    )
    try:
        # ================
        # COMPLETE CLEANUP
        # ================
        serv("CLEANUP SUCCESS", "=================")
        resp = await Queue_fnct.cleanup_success_service(
            cleanup_id=body.cleanup_id,
            stock_position=body.stock_position,
            localapi_ip=localapi_ip,
            db_session=db_session,
        )
        serv_end("CLEANUP SUCCESS", "=================")
        if resp:
            flow_end("STEP4 CLEANUP SUCCESS", "==========================")
            return JSONResponse(
                status_code=200,
                content={"ok": True},
            )
        else:
            flow_end("STEP4 CLEANUP SUCCESS", "==========================")
            return JSONResponse(
                status_code=200,
                content={"ok": False},
            )
        
    except AppError as e:
        return JSONResponse(
            status_code=e.status_code,
            content={"ok": False, "data": {"error": e.message}, "trace_id": trace_id},
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"ok": False, "data": {"error": "Internal server error"}, "trace_id": trace_id},
        )
