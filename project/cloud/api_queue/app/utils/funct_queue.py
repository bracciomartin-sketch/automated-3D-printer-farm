
import os

# Common Libraries

from common.backend_common.custom_exceptions import WorkflowError, APIError, AppError
from common.backend_common.flow_log import flow, ok, err, warn, serv, flow_end, serv_end
from common.backend_common.step_logging import log_step, log_error
import common.backend_common.database_functions as Com_DB_fnct
from common.backend_common.tables import Queue, Printer, Job, CleanupTask, CleanupStatus, Raspberry, Arm,  QueueStatus, JobStatus, PrinterStatus, OctoPrintAPI, FilamentSpool, ArmStatus, PrinterBlockedReason, PrinterBlockedReason
from common.backend_common.tables import PrinterBlockedReason


# Pip libs
from fastapi import HTTPException   # For error handling
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select, update
from datetime import datetime, timedelta
import asyncio

# App Libraries
from config import UPLOAD_DIR, FILAMENT_DELTA_GRAMS, LOCAL_TZ, AsyncSessionLocal, PRUSASLICER_PATH, PROFILES_PATH
import utils.funct_database as DB_fnct
import utils.funct_local as to_Localapi_fnct
import utils.email_service as email_service
from models.frontend import NewJob, ResponseConfirmJob
from prusa_slicer import prusa_slicer as slicer
from ortools_scheduler.cp_live import (
    evaluate_and_schedule_new_job,
    live_schedule_lock,
    parse_user_type,
    reschedule_live_queue,
)


# ============================================================================
# QUEUE SERVICE FLOWS
# ============================================================================

# --- Slicing / file prep ---
async def prusaslicer_process(unique_stlfile_path: str, unique_gcodefile_path: str) -> dict:
    PROFILE_PATH = PROFILES_PATH / "prusa_mini.ini"
    try:
        width, depth, height = await asyncio.to_thread(
            slicer.get_stl_dimensions, unique_stlfile_path
        )
        success = await slicer.slice_with_prusaslicer(
            unique_stlfile_path, unique_gcodefile_path, PROFILE_PATH, PRUSASLICER_PATH
        )
        metadata = await slicer.extract_gcode_metadata(unique_gcodefile_path)
        if not success or metadata is None:
            raise WorkflowError(
                error_message="slicing failed",
                status_code=422,
                error_code="WORKFLOW_ERROR_SLICING_FAILED",
            )
        return width, depth, height, metadata
    except Exception as e:
        raise WorkflowError(
            error_message=str(e),
            status_code=500,
            error=e,
            error_code="WORKFLOW_ERROR_SLICING_FAILED",
        ) from e



# --- Event payload models ---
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

# --- Event handlers (Leo plugin) ---
async def job_status_start_service(localapi_ip: str, job_hook_data: LeoPluginEvent, db_session: AsyncSession) -> dict:
    await DB_fnct.update_job_event_start(job_hook_data.job_id, db_session, commit=True)
    ok("1.", "Update job event start", job_id=job_hook_data.job_id)
    await log_step(
        "physical_print_started",
        phase="leo_plugin",
        success_code="OK",
        details={"job_id": job_hook_data.job_id, "printer_id": job_hook_data.printer_id},
    )
    return True

async def job_status_done_service(localapi_ip: str, job_hook_data: LeoPluginEvent, db_session: AsyncSession) -> dict:
    job_id = job_hook_data.job_id
    details = job_hook_data.details
    
    # 1. Get queue row from job id
    queue_row = await DB_fnct.get_queue_row_from_job_id(job_id, db_session)


    # 2. 
    printer_id = queue_row.printer_id

    await DB_fnct.update_job_event_done(printer_id, job_id, details, db_session) # Update
    ok("1.", "Update job event done", job_id=job_id, printer_id=printer_id)
    await DB_fnct.create_cleanup_task(printer_id, job_id, db_session, commit=True) # Update 
    ok("2.", "Create cleanup task", job_id=job_id, printer_id=printer_id) 
    await DB_fnct.block_printer_for_cleanup(printer_id, db_session, commit=True) # Update
    ok("3.", "Block printer for cleanup", job_id=job_id, printer_id=printer_id)
    await _reschedule_cp_best_effort("job_done")
    await try_dispatch_idle_printers()
    arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
    if arm_row is None:
        # ==========================
        # BLOCK SYSTEM
        # ====================
        err("4.", "Arm row not found")
        raise WorkflowError(
            error_message="Arm row not found",
            error=None,
            status_code=500,
        )
    
    cleanup_task_position, cleanup_task_row = await DB_fnct.get_cleanup_task_position(job_id, db_session)
    # IS robot arm ready and this cleanup tas
    ok("4.", "Cleanup task position", cleanup_task_position=cleanup_task_position)
    #await DB_fnct.recalculate_queue_metrics_for_printer(printer_id, db_session)
    #ok("--Service", "Queue metrics recalculated")
    #await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
    #ok("--Service", "Filament metrics recalculated")
    
    if cleanup_task_position == 1 and arm_row.status == ArmStatus.ONLINE:
        ok("5.", "Arm is online and cleanup task position is 1")
        await DB_fnct.set_cleanup_task_to_arm(arm_row.arm_id, cleanup_task_row.cleanup_id, db_session)
        ok("6.", "Set cleanup task to arm", job_id=job_id, printer_id=printer_id)
        localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(printer_id, db_session)
        cleanup_payload = {"cleanup_id": cleanup_task_row.cleanup_id, "printer_id": printer_id}    
        print("cleanup_payload", cleanup_payload)
        try: 
            send_cleanup_resp = await to_Localapi_fnct.send_cleanup_job_to_arm(
                localapi_data["localapi_ip"],
                localapi_data["localapi_port"],
                cleanup_payload["cleanup_id"],
                cleanup_payload["printer_id"],
            )
            #print("send_cleanup_resp", send_cleanup_resp)
            ok("7.", "Send cleanup job to arm", job_id=job_id, printer_id=printer_id)
            await log_step(
                "print_done_cleanup_dispatched",
                phase="leo_plugin",
                success_code="OK",
                details={"job_id": job_id, "printer_id": printer_id},
            )
            return True
        except APIError as e:
            # Not able to contact Robot ARM. BLock System
            await DB_fnct.block_whole_localapi_on_arm_is_offline(arm_row.arm_id, arm_row.localapi_id, "Failed to send cleanup job to arm", db_session, commit=True)
            await log_error(
                step="API",
                error=e,
                source="funct_queue.job_status_done_service.send_cleanup_to_arm",
                details={"job_id": job_id, "printer_id": printer_id},
            )
            err("7.1", "Failed to send cleanup job to arm", error=e)
            raise AppError(error_message=str(e), status_code=500, error=e) from e
    else:
        ok("5.", "Arm is not online or cleanup task position is not 1")
        serv_end("JOB STATUS DONE", "End")
        await log_step(
            "print_done_no_immediate_cleanup",
            phase="leo_plugin",
            success_code="OK",
            details={"job_id": job_id, "printer_id": printer_id},
        )
        return True

async def job_status_failed_service(localapi_ip: str, job_hook_data: LeoPluginEvent, db_session: AsyncSession) -> dict:
    job_id = job_hook_data.job_id
    async with AsyncSessionLocal() as session1:
        async with session1.begin(): 
            queue_row = await DB_fnct.get_queue_row_from_job_id(job_id, session1)
            printer_id = queue_row.printer_id
            await DB_fnct.update_job_event_failed(printer_id, job_id, job_hook_data.details, session1, commit=False)
            ok("1.", "Update job event failed")
            await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, session1)
            
    async with AsyncSessionLocal() as session3:
        async with session3.begin():
            ok("3.", "Filament metrics recalculated")
            await DB_fnct.create_cleanup_task(printer_id, job_id, session3, commit=False) # Update 
            ok("4.", "Create cleanup task", job_id=job_id, printer_id=printer_id) 
            await DB_fnct.block_printer_for_cleanup(printer_id, session3, commit=False) # Update
            ok("5.", "Block printer for cleanup", job_id=job_id, printer_id=printer_id)

            arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, session3)

    await _reschedule_cp_best_effort("job_failed")
    await try_dispatch_idle_printers()
    
    if arm_row is None:
        # ==========================
        # BLOCK SYSTEM
        # ====================
        err("6.", "Arm row not found")
        raise WorkflowError(
            error_message="Arm row not found",
            error=None,
            status_code=500,
        )
        
    async with AsyncSessionLocal() as session2:
        async with session2.begin():
            cleanup_task_position, cleanup_task_row = await DB_fnct.get_cleanup_task_position(job_id, session2)
            if cleanup_task_position == 1 and arm_row.status == ArmStatus.ONLINE:
                ok("7.", "Arm is online and cleanup task position is 1")
                await DB_fnct.set_cleanup_task_to_arm(arm_row.arm_id, cleanup_task_row.cleanup_id, session2, commit=False)
                ok("8.", "Set cleanup task to arm", job_id=job_id, printer_id=printer_id)
                localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(printer_id, session2)
                cleanup_payload = {"cleanup_id": cleanup_task_row.cleanup_id, "printer_id": printer_id}    
                print("cleanup_payload", cleanup_payload)
                try: 
                    print("sending cleanup job to arm")
                    send_cleanup_resp = await to_Localapi_fnct.send_cleanup_job_to_arm(
                        localapi_data["localapi_ip"],
                        localapi_data["localapi_port"],
                        cleanup_payload["cleanup_id"],
                        cleanup_payload["printer_id"],
                    )
                    ok("9.", "Send cleanup job to arm", job_id=job_id, printer_id=printer_id)
                    await log_step(
                        "print_failed_cleanup_dispatched",
                        phase="leo_plugin",
                        success_code="OK",
                        details={"job_id": job_id, "printer_id": printer_id},
                    )
                    return True
                except APIError as e:
                    # Not able to contact Robot ARM. BLock System
                    await DB_fnct.block_whole_localapi_on_arm_is_offline(arm_row.arm_id, arm_row.localapi_id, "Failed to send cleanup job to arm", session2, commit=False)
                    await log_error(
                        step="API",
                        error=e,
                        source="funct_queue.job_status_failed_service.send_cleanup_to_arm",
                        details={"job_id": job_id, "printer_id": printer_id},
                    )
                    err("9.1", "Failed to send cleanup job to arm", error=e)
                    raise
            else:
                ok("7.", "Arm is not online or cleanup task position is not 1")
                await log_step(
                    "print_failed_no_immediate_cleanup",
                    phase="leo_plugin",
                    success_code="OK",
                    details={"job_id": job_id, "printer_id": printer_id},
                )
                return True
    
    """
    job_id = job_hook_data.job_id
    print("job_status_failed_service", job_hook_data)
    queue_row = await DB_fnct.get_queue_row_from_job_id(job_id, db_session)
    
    printer_id = queue_row.printer_id
    print("printer_id", printer_id)
    # 1. Update Job and Queue row that print failed
    await DB_fnct.update_job_event_failed(job_hook_data.printer_id, job_hook_data.job_id, job_hook_data.details, db_session, commit=True)
    ok("1.", "Update job event failed")
    await DB_fnct.recalculate_queue_metrics_for_printer(job_hook_data.printer_id, db_session)
    ok("2.", "Queue metrics recalculated")
    await DB_fnct.recalculate_filament_metrics_for_printer(job_hook_data.printer_id, db_session)
    ok("3.", "Filament metrics recalculated")
    await DB_fnct.create_cleanup_task(printer_id, job_id, db_session, commit=True) # Update 
    ok("4.", "Create cleanup task", job_id=job_id, printer_id=printer_id) 
    await DB_fnct.block_printer_for_cleanup(printer_id, db_session, commit=True) # Update
    ok("5.", "Block printer for cleanup", job_id=job_id, printer_id=printer_id)
    
    arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
    if arm_row is None:
        # ==========================
        # BLOCK SYSTEM
        # ====================
        err("5.1", "Arm row not found")
        raise WorkflowError(
            error_message="Arm row not found",
            error=None,
            status_code=500,
        )
    cleanup_task_position, cleanup_task_row = await DB_fnct.get_cleanup_task_position(job_id, db_session)

    # 2. Get cleanup task position and row
    if cleanup_task_position == 1 and arm_row.status == ArmStatus.ONLINE:
        ok("6.", "Arm is online and cleanup task position is 1")
        await DB_fnct.set_cleanup_task_to_arm(arm_row.arm_id, cleanup_task_row.cleanup_id, db_session)
        ok("7.", "Set cleanup task to arm", job_id=job_id, printer_id=printer_id)
        localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(printer_id, db_session)
        cleanup_payload = {"cleanup_id": cleanup_task_row.cleanup_id, "printer_id": printer_id}    
        try: 
            send_cleanup_resp = await to_Localapi_fnct.send_cleanup_job_to_arm(
                localapi_data["localapi_ip"],
                localapi_data["localapi_port"],
                cleanup_payload["cleanup_id"],
                cleanup_payload["printer_id"],
            )
            #print("send_cleanup_resp", send_cleanup_resp)
            ok("8.", "Send cleanup job to arm", job_id=job_id, printer_id=printer_id)
            await log_step(
                "print_failed_cleanup_dispatched",
                phase="leo_plugin",
                success_code="OK",
                details={"job_id": job_id, "printer_id": printer_id},
            )
            return True
        except APIError as e:
            # Not able to contact Robot ARM. BLock System
            await DB_fnct.block_whole_localapi_on_arm_is_offline(arm_row.arm_id, arm_row.localapi_id, "Failed to send cleanup job to arm", db_session, commit=True)
            await log_error(
                step="API",
                error=e,
                source="funct_queue.job_status_failed_service.send_cleanup_to_arm",
                details={"job_id": job_id, "printer_id": printer_id},
            )
            err("8", "Failed to send cleanup job to arm", error=e)
            raise AppError(error_message=str(e), status_code=500, error=e) from e
    else:
        ok("6.", "Arm is not online or cleanup task position is not 1")
        await log_step(
            "print_failed_no_immediate_cleanup",
            phase="leo_plugin",
            success_code="OK",
            details={"job_id": job_id, "printer_id": printer_id},
        )
        return True
    """
    
# --- New job flow ---
"""async def step1_setup_new_job(new_job: dict, db_session: AsyncSession) -> tuple:

    
    

    # 1. Insert new job row for user
    job_row = await DB_fnct.insert_new_job_row(new_job, db_session)
    ok("Step1", "1. Job row created")

    # 2. Find a suitable printer for this job.
    suitable_printers = await DB_fnct.get_suitable_printers(job_row.job_id, db_session)
    
    # 3. Queue the job temporarily for the suitable printer.
    ok(
        "Step1",
        f"2. Suitable printer found. Id: {suitable_printers[0].printer_id} Name: {suitable_printers[0].name}",
    )
    queue_row, spool_row = await DB_fnct.insert_temporary_queue_row(job_row, suitable_printers[0], db_session)
    if queue_row is None or spool_row is None:
        err("Step1", "3. Failed to create temp queue row")
        raise HTTPException(
            status_code=500,
            detail="failed to create queue row",
        )

    ok(
        "Step1",
        "3. Temp queue row created",
        estimated_start=queue_row.estimated_start,
        estimated_finish=queue_row.estimated_finish,
    )

    return {
        "ok": True,
        "error": None,
        "job_row": job_row,
        "queue_row": queue_row,
        "spool_row": spool_row,
        "message": "job created successfully",
    }"""
async def new_job_service(new_job: NewJob) -> dict:
    await log_step(
        "new_job_pipeline_started",
        phase="queue_new_job",
        success_code="OK",
        details={"file_id": new_job.file_id, "user_id": new_job.user_id},
    )
    # OK
    # 1. Get the important informations:
    async with AsyncSessionLocal() as session1:
        file_row = await DB_fnct.get_file_by_id(new_job.file_id, session1)
        if file_row is None:
            raise WorkflowError(error_message="file not found", error=None, status_code=404)
        file_path = file_row.path
        file_name = file_row.filename
        
    ok("1.", "File row found")
    unique_stlfile_path, unique_gcodefile_path = await get_file_paths(file_path, file_name)
    job_type = parse_user_type(new_job.job_type)
    use_earliest_deadline = bool(getattr(new_job, "use_earliest_deadline", False))
    created_at = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    deadline_at = new_job.deadline_at
    if use_earliest_deadline:
        deadline_at = created_at + timedelta(days=365)
    elif deadline_at is None:
        raise WorkflowError(
            error_message="Deadline is required unless you choose the earliest possible deadline.",
            status_code=422,
            error_code="WORKFLOW_ERROR_DEADLINE_REQUIRED",
            error=None,
        )
    if deadline_at.tzinfo is not None:
        deadline_at = deadline_at.astimezone(LOCAL_TZ).replace(tzinfo=None)
    if job_type.value == "on_site":
        from ortools_scheduler.new_cp_solver import is_on_site_upload_allowed
        if not is_on_site_upload_allowed(created_at):
            raise WorkflowError(
                error_message="On-site jobs can only be submitted Monday–Friday between 08:00 and 17:00.",
                status_code=422,
                error_code="WORKFLOW_ERROR_ON_SITE_WINDOW",
                error=None,
            )

    # 2. Slice the STL file to GCODE
    width, depth, height, metadata = await prusaslicer_process(unique_stlfile_path, unique_gcodefile_path)
    ok("2.", "Slicing done")
    new_job_data = {
            "file_id": new_job.file_id,
            "user_id": new_job.user_id,
            "filament_type_id": new_job.filament_type_id,
            "filament_color_id": new_job.filament_color_id,
            "filament_grams": float(metadata["filament_weight_g"]),
            "estimated_time": metadata["print_time"],              
            "x": int(width),
            "y": int(depth),
            "z": int(height),
            "job_type": job_type.value,
            "submitted_job_type": job_type.value,
            "deadline_at": deadline_at,
            "requested_deadline_at": deadline_at,
            "created_at": created_at,
        } 


    async with live_schedule_lock:
        async with AsyncSessionLocal() as session2:
            async with session2.begin():
                """
                Create job, check hardware fit, then run the CP (normal) scheduler.
                """

                # 1. Insert new job row (sliced dimensions + filament from new_job_data, not request NewJob)
                job_row = await DB_fnct.insert_new_job_row(new_job_data, session2)
                ok("3.", "Job row created", job_id=job_row.job_id)
                # 2. Hardware filter: at least one compatible printer must exist.
                ok("2.", "Finding suitable printer")
                suitable_printers = await DB_fnct.get_suitable_printers(job_row.job_id, session2)
                ok("3.", "Suitable printer found", printer_id=suitable_printers[0].printer_id, printer_name=suitable_printers[0].name)
                schedule = await evaluate_and_schedule_new_job(
                    session2,
                    job_row.job_id,
                    None if use_earliest_deadline else deadline_at,
                    use_earliest_deadline=use_earliest_deadline,
                )
                queue_row = schedule.queue_row
                spool_row = schedule.spool_row
                job_row.job_type = schedule.job_type
                job_row.submitted_job_type = schedule.submitted_job_type
                job_row.deadline_at = schedule.deadline_at
                job_row.requested_deadline_at = schedule.requested_deadline_at

                ok("4.", "CP schedule applied", estimated_start=queue_row.estimated_start, estimated_finish=queue_row.estimated_finish)

                await log_step(
                    "new_job_sliced_and_staged",
                    phase="queue_new_job",
                    success_code="OK",
                    details={
                        "job_id": job_row.job_id,
                        "printer_id": queue_row.printer_id,
                        "estimated_finish": str(queue_row.estimated_finish),
                        "deadline_adjusted": schedule.deadline_adjusted,
                        "deadline_adjust_reason": schedule.deadline_adjust_reason,
                        "on_site_downgraded": schedule.on_site_downgraded,
                    },
                )
                payload = {
                    "metadata": metadata,
                    "job_row": job_row,
                    "queue_row": queue_row,
                    "spool_row": spool_row,
                    "schedule": schedule,
                    "message": "job created successfully",
                }
    await try_dispatch_idle_printers()
    return payload
    
    






# -----------------------------------------------------------------------------
# Exception-based error handling (for _test variants)
# Use these instead of returning None/error dicts - parent functions catch once
# -----------------------------------------------------------------------------
# --- Confirm job flow helpers ---




async def get_file_paths(path: str, filename: str) -> tuple[str, str]:
    """
    Get the STL and GCODE file paths for a given file.
    path: directory under UPLOAD_DIR (e.g. "Supermarket1_808d69ff")
    filename: STL filename (e.g. "Supermarket1.stl")
    """
    try: 
        unique_stlfile_path = os.path.join(UPLOAD_DIR, path, filename)
        unique_gcodefile_path = os.path.join(UPLOAD_DIR, path, filename.replace(".stl", ".gcode"))
        return unique_stlfile_path, unique_gcodefile_path
    except Exception as e:
        raise WorkflowError(
            error_message=f"failed to get file paths: {e}",
            status_code=500,
            error=e,
        ) from e


async def _reschedule_cp_best_effort(reason: str) -> None:
    try:
        await reschedule_live_queue(reason=reason)
    except Exception as e:
        warn("CP", "Reschedule failed", reason=reason, error=str(e))


async def try_dispatch_idle_printers() -> None:
    """Send the CP-assigned next QUEUED job on any idle online printer."""
    async with AsyncSessionLocal() as session:
        stmt = select(Printer).where(
            Printer.status == PrinterStatus.ONLINE,
            Printer.queue_enabled == True,
        )
        printer_ids = [row.printer_id for row in (await session.execute(stmt)).scalars().all()]
    for printer_id in printer_ids:
        try:
            async with AsyncSessionLocal() as session:
                printer_row = await Com_DB_fnct.get_printer_row(printer_id, session)
                next_queue_row = await DB_fnct.get_next_queue_row_for_printer(printer_id, session)
                if printer_row is None or next_queue_row is None:
                    continue
                job_row = await Com_DB_fnct.get_job_row(next_queue_row.job_id, session)
            if job_row is None or job_row.status != JobStatus.QUEUED:
                continue
            data = await print_checks_service(printer_row, next_queue_row)
            if data.get("ok"):
                await send_job_to_printer_service(job_row)
        except Exception as e:
            warn("CP", "Idle printer dispatch skipped", printer_id=printer_id, error=str(e))


        
async def verify_printer_status_and_filament_grams(localapi_ip: str, localapi_port: int, octoprint_id: int, job_row: Job, db_session: AsyncSession):
    # 0. Get spool row from octoprint id
    spool_row = await Com_DB_fnct.get_spool_by_octoprint_id(octoprint_id, db_session)
    
    # 0.1 Verify if spool is plugin actif or not
    
    # 1.2 Get printer status and filament grams
    result = await to_Localapi_fnct.get_printer_status_filament_grams(localapi_ip, localapi_port, octoprint_id, 2 if spool_row.plugin_actif else 1)
    
    print("get printer status and filament grams result", result)
    
    if (result["filament_grams"] is None) or (result["status"] is None):
        raise WorkflowError(
            error_message="Failed to get filament grams from LocalAPI",
            status_code=502,
            error=result,
            error_code="WORKFLOW_ERROR_LOCALAPI_INVALID_RESPONSE",
        )
    
    printer_status = result["status"]
    plugin_filament = float(result["filament_grams"])

    def check_printer_status_and_filament_grams(printer_status: str, plugin_filament):
        # Verifies if printer status good and enough filament for job
        job_grams = float(job_row.filament_grams)
        delta_filament = plugin_filament - job_grams
        if (printer_status == "online") :
            if (plugin_filament > FILAMENT_DELTA_GRAMS + job_grams):
            
                return {"printer_status": True,
                        "filament": True,
                        "data": {"remaining_filament_after_job": delta_filament}}
            else:
                return {"printer_status": True,
                        "filament": False,
                        "data": {"remaining_filament_after_job": delta_filament}}
        else:
            delta_filament = plugin_filament - job_grams
            if (plugin_filament > FILAMENT_DELTA_GRAMS + job_grams):
                return {"printer_status": True,
                        "filament": True,
                        "data": {"remaining_filament_after_job": delta_filament}}
            else:
                return {"printer_status": True,
                        "filament": False,
                        "data": {"remaining_filament_after_job": delta_filament}}

    return check_printer_status_and_filament_grams(printer_status, plugin_filament)  



async def send_job_to_printer_service(job_row: Job):
    async with AsyncSessionLocal() as db_session4:
        async with db_session4.begin():
            # 0. Get printer_id and octoprint_id from job
            queue_row = await DB_fnct.get_queue_row_from_job_id(job_row.job_id, db_session4)
            printer_row = await Com_DB_fnct.get_printer_row(queue_row.printer_id, db_session4)
            printer_id = queue_row.printer_id
            octoprint_id = printer_row.octoprint_id

            localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(printer_id, db_session4)
            await DB_fnct.update_job_queue_printer_printing(job_row.job_id, db_session4, commit=False)
            ok("1.", "Update job queue printer printing", job_id=job_row.job_id, printer_id=printer_id)
            file_path, file_contents = await DB_fnct.get_file(job_row.job_id, db_session4)
    try:        
        send_result = await to_Localapi_fnct.send_job_to_printer_v1(
                    localapi_data["localapi_ip"],
                    localapi_data["localapi_port"],
                    octoprint_id,
                    job_row.job_id,
                    file_path,
                    file_contents,
                )
    except APIError as e:
        # Block the corresponding printer
        async with AsyncSessionLocal() as block_db_session:
            async with block_db_session.begin():
                await DB_fnct.block_printer_on_error(
                    printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                )
        await log_error(
            step="API",
            error=e,
            source="funct_queue.send_job_to_printer_service",
            details={"job_id": job_row.job_id, "printer_id": printer_id},
        )
        err("2.", "Failed to send job to printer", error=e)
        raise WorkflowError(error_message="Failed to send job to printer", error=e, status_code=500, error_code="WORKFLOW_ERROR_FAILED_TO_SEND_JOB_TO_PRINTER") from e
    except Exception as e:
        # Block the corresponding printer
        async with AsyncSessionLocal() as block_db_session:
            async with block_db_session.begin():
                await DB_fnct.block_printer_on_error(
                    printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                )
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_queue.send_job_to_printer_service",
            details={"job_id": job_row.job_id, "printer_id": printer_id, "context": "send_job_unexpected"},
            error=e,
        )
        err("2.", "Unexpected error sending job to printer", error=e)
        raise WorkflowError(error_message="Unexpected error sending job to printer", error=e, status_code=500, error_code="WORKFLOW_ERROR_UNEXPECTED_ERROR_SENDING_JOB_TO_PRINTER") from e
    ok("2.", "Send job to printer result", send_result=send_result)
        
    #await DB_fnct.update_job_queue_printer_printing(job_row.job_id, db_session)
    return True

async def cancel_job_service(job_id: int):
    async with AsyncSessionLocal() as db_session5:
        async with db_session5.begin():
            queue_row = await DB_fnct.get_queue_row_from_job_id(job_id, db_session5)
            printer_id = queue_row.printer_id
            await DB_fnct.delete_file_and_folder(job_id, db_session5)
            delete_result = await DB_fnct.delete_job_file_queue_row(job_id, db_session5)
            ok("1.", "Delete file and folder result")
            await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session5)
            ok("2.", "Update filament on job cancelled")
            return True

# async def step2_cancel_job(job_id: int, db_session: AsyncSession):
    # 0. Get printer_id from queue before deleting (Job has no printer_id; Queue does)
#     queue_row = await DB_fnct.get_queue_row_from_job_id(job_id, db_session)
#     if queue_row is None:
#         return {"ok": False, "error": "No queue row found for job"}
#     printer_id = queue_row.printer_id

#     delete_result = await DB_fnct.delete_job_file_queue_row(job_id, db_session)
#     if delete_result is False:
#         return {"ok": False, "error": "Failed to delete job file queue row"}
    
    # refresh printer end_queue and filament depletaion
#     await update_printer_and_filament_on_job_cancelled(db_session, printer_id)
    
#     return {"ok": True, "error": None, "data": {"message": "Job cancelled"}}

# --- Queue/filament updates ---
# UNUSED (auto-commented): update_printer_and_filament_on_job_cancelled
# async def update_printer_and_filament_on_job_cancelled(
    # db_session: AsyncSession,
    # printer_id: int,
# ) -> None:
    # """
    # Recompute printer.end_queue and filament spool's estimated_filament_depletion_time
    # when a job is cancelled. Call this AFTER the job and queue row have been deleted.
#
    # - Printer end_queue: same logic as rearrange_queue_times_for_printer - chain remaining
      # PENDING jobs and set end_queue to the last finish (or None if no jobs left).
    # - Filament depletion: recompute based on remaining queued jobs.
    # """
    # 1. Recompute printer end_queue from remaining PENDING jobs (like rearrange_queue_times_for_printer)
    # baseline_time = datetime.now(LOCAL_TZ).replace(tzinfo=None)
    # q_stmt = (
        # select(Queue)
        # .join(Job, Queue.job_id == Job.job_id)
        # .where(Queue.printer_id == printer_id)
        # .where(Job.status == JobStatus.QUEUED)
        # .where(Queue.status == QueueStatus.PENDING)
        # .order_by(Queue.estimated_start.asc())
    # )
    # res = await db_session.execute(q_stmt)
    # queue_rows = list(res.scalars().all())
#
    # last_finish = None
    # for row in queue_rows:
        # if row.estimated_start is None or row.estimated_finish is None:
            # continue
        # duration = row.estimated_finish - row.estimated_start
        # new_start = baseline_time if last_finish is None else last_finish
        # new_finish = new_start + duration
        # await db_session.execute(
            # update(Queue)
            # .where(Queue.printer_id == printer_id)
            # .where(Queue.job_id == row.job_id)
            # .values(estimated_start=new_start, estimated_finish=new_finish)
        # )
        # last_finish = new_finish
#
    # await db_session.execute(
        # update(Printer).where(Printer.printer_id == printer_id).values(end_queue=last_finish)
    # )
#
    # 2. Recompute filament depletion for this printer's spool (canonical)
    # try:
        # await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
    # except WorkflowError as e:
        # if e.error_code == "WORKFLOW_ERROR_NO_SPOOL_FOUND_FOR_PRINTER":
            # await db_session.commit()
            # return
        # raise
#
    # await db_session.commit()
# --- Printer event updates ---



def _normalize_cleanup_error_level(error_code: int) -> int:
    """
    Accept both 0/1/2 and legacy 1/2/3 payloads.
    Returns normalized level 0/1/2.
    """
    if error_code in (0, 1, 2):
        return error_code
    if error_code in (1, 2, 3):
        return error_code - 1
    raise HTTPException(status_code=400, detail=f"Unsupported cleanup error code: {error_code}")


def _cleanup_error_level_description(level: int) -> str:
    return {
        0: "Level 0 (minor): workflow may continue; next cleanup and printer job may proceed.",
        1: "Level 1: this printer is blocked; other cleanup tasks may continue.",
        2: "Level 2: entire LocalAPI / arm scope is blocked.",
    }.get(level, "Unknown level")


async def _job_id_for_cleanup_id(cleanup_id: int, db_session: AsyncSession) -> Optional[int]:
    res = await db_session.execute(
        select(Queue.job_id)
        .join(CleanupTask, CleanupTask.queue_id == Queue.queue_id)
        .where(CleanupTask.cleanup_id == cleanup_id)
        .limit(1)
    )
    return res.scalar_one_or_none()


async def _notify_admin_insufficient_filament(printer_id: int, job_id: Optional[int], context: str) -> None:
    await email_service.send_admin_alert_email_best_effort(
        subject="Queue: Insufficient filament on printer",
        text_body=(
            "The printer does not have enough filament to run the job (or filament could not be verified).\n\n"
            f"context: {context}\n"
            f"printer_id: {printer_id}\n"
            f"job_id: {job_id}\n"
        ),
    )


async def _send_user_job_ready_pickup_email(cleanup_id: int, printer_id: int, db_session: AsyncSession) -> None:
    """After successful cleanup: notify the job owner they can pick up the part the next day at 9:00."""
    job_id = await _job_id_for_cleanup_id(cleanup_id, db_session)
    if job_id is None:
        return
    job_row = await Com_DB_fnct.get_job_row(job_id, db_session)
    if job_row is None:
        return
    user = await Com_DB_fnct.get_user_by_id(job_row.user_id, db_session)
    if user is None or not user.email:
        return
    now = datetime.now(tz=LOCAL_TZ)
    pickup_day = now.date() + timedelta(days=1)
    pickup_label = pickup_day.strftime("%A %d %B %Y")
    text_body = (
        "Hello,\n\n"
        "Your print job has been removed from the printer and stored.\n"
        f"Job ID: {job_id}\n"
        f"Printer ID: {printer_id}\n\n"
        f"You can collect it at the Fablab the next day from 9:00 AM "
        f"(pick-up day: {pickup_label}).\n\n"
        "Thank you.\n"
    )
    await email_service.send_email_to_recipient_best_effort(
        user.email,
        subject="Your print is ready — pick-up at the Fablab",
        text_body=text_body,
    )


# -----------------------------------------------------------------------------
# ACCEPT CONFIRMATION
# -----------------------------------------------------------------------------

async def main_confirm_job_service(job_id: int, accept: bool) -> dict:
    await log_step(
        "confirm_job_service_started",
        phase="queue_confirm",
        success_code="OK",
        details={"job_id": job_id, "accept": accept},
    )

    if accept:
        ok("Response", f"{accept}")
        # A. Check if job is expired
        expired = await check_job_expiration_service(job_id)
        if expired:
            err("1.", " Job expired", job_id=job_id)
            await log_step(
                "confirm_job_expired",
                phase="queue_confirm",
                success_code="ERR_EXPIRED",
                details={"job_id": job_id},
            )
            return JSONResponse({"error": "job expired", "job_id": job_id}, status_code=409)
        ok("1.", "Job not expired")
        # B. Confrm the job/queue
        queue_row, job_row, printer_row = await confirm_accept_service(job_id)
            
        if queue_row.position == 1 and printer_row.status == PrinterStatus.ONLINE:
            serv("Print checks service", "=================")
            data = await print_checks_service(printer_row, queue_row)
            serv_end("Print checks service", "=================")
            if data.get("ok") and isinstance(data.get("data"), dict):
                rem = data["data"].get("remaining_filament_after_job")
                if rem is not None:
                    print("Remaining filament after job", rem)
            if data.get("ok"):
                ok("ACCEPT", " Job ready to print", job_id=job_id, printer_id=printer_row.printer_id)
                serv("Send job to printer service", "=================")
                resp = await send_job_to_printer_service(job_row)
                serv_end("Send job to printer service", "=================")
                print("Send job to printer response", resp)
                await log_step(
                    "job_sent_to_printer",
                    phase="queue_confirm",
                    success_code="OK",
                    details={"job_id": job_id, "printer_id": printer_row.printer_id},
                )
            else:
                err_msg = data.get("error") or ""
                if err_msg == "Printer status is not good":
                    async with AsyncSessionLocal() as db_session:
                        async with db_session.begin():
                            await DB_fnct.block_printer_on_error(printer_row.printer_id, PrinterBlockedReason.STATUS_CHECK_ERROR,  db_session)
                    return ResponseConfirmJob(
                        job_id=job_id,
                        status="queued",
                        estimated_start_datetime=queue_row.estimated_start,
                        estimated_finish_datetime=queue_row.estimated_finish,
                    )
                if err_msg == "Filament is not good":
                    await _notify_admin_insufficient_filament(
                        printer_row.printer_id, job_id, "job accept / print checks (position 1)",
                    )
                    async with AsyncSessionLocal() as db_session:
                        async with db_session.begin():
                            await DB_fnct.block_printer_on_error(printer_row.printer_id, PrinterBlockedReason.FILAMENT_CHECK_ERROR,  db_session)
                    return ResponseConfirmJob(
                        job_id=job_id,
                        status="queued",
                        estimated_start_datetime=queue_row.estimated_start,
                        estimated_finish_datetime=queue_row.estimated_finish,
                    )
                warn("ACCEPT", " Job not ready to print", job_id=job_id, printer_id=printer_row.printer_id, reason=err_msg)
                return ResponseConfirmJob(
                    job_id=job_id,
                    status="queued",
                    estimated_start_datetime=queue_row.estimated_start,
                    estimated_finish_datetime=queue_row.estimated_finish,
                )
        else:
            ok("ACCEPT", " Job not next in the printer queue", job_id=job_id, printer_id=printer_row.printer_id, position=queue_row.position)
            
            return ResponseConfirmJob(
                job_id=job_id,
                status="queued",
                estimated_start_datetime=queue_row.estimated_start,
                estimated_finish_datetime=queue_row.estimated_finish,
            )
        
        return ResponseConfirmJob(
            job_id=job_id,
            status="queued",
            estimated_start_datetime=queue_row.estimated_start,
            estimated_finish_datetime=queue_row.estimated_finish,
        )

        
    else:
        serv("Cancel job service", "=================")
        await cancel_job_service(job_id)
        await _reschedule_cp_best_effort("job_cancelled")
        await try_dispatch_idle_printers()
        serv_end("Cancel job service", "=================")
        await log_step(
            "job_cancelled_by_user",
            phase="queue_confirm",
            success_code="OK",
            details={"job_id": job_id},
        )
        return JSONResponse({"job_id": job_id, "status": "cancelled_by_user"}, status_code=200)

        
async def check_job_expiration_service(job_id: int) -> bool:
    # OK
    async with AsyncSessionLocal() as db_session1:
        async with db_session1.begin():
            expired = await check_job_expiration_test(job_id, db_session1)
            if expired:
                # Delete File and Folder
                printer_id = await DB_fnct.get_printer_id_from_job_id(job_id, db_session1)

                await DB_fnct.delete_file_and_folder(job_id, db_session1)
                await DB_fnct.delete_job_file_queue_row(job_id, db_session1)
                await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session1)
                warn("--Service", "File and folder deleted")
            else:
                return False
    if expired:
        await _reschedule_cp_best_effort("job_expired")
        await try_dispatch_idle_printers()
        return True
    return False
async def check_job_expiration_test(job_id: int, db_session: AsyncSession) -> bool:

    job_row = await Com_DB_fnct.get_job_row(job_id, db_session)

    if job_row.job_accepted_expires is None:
        return False
    now_naive = datetime.now(LOCAL_TZ).replace(tzinfo=None)
    if job_row.job_accepted_expires < now_naive:
        return True
    return False
   

async def confirm_accept_service(job_id: int) -> dict:
    async with AsyncSessionLocal() as db_session2:
        async with db_session2.begin():
            queue_row, job_row, printer_row = await DB_fnct.queue_job_finalize(job_id, db_session2)
            ok("1.", "Queue job finalized")
            # Keep CP start/finish; only refresh filament remaining on the assigned printer.
            await DB_fnct.recalculate_filament_metrics_for_printer(printer_row.printer_id, db_session2)
            ok("2.", "Filament metrics recalculated")
            return queue_row, job_row, printer_row

    
# --- Printer checks / send / cancel flow ---

async def print_checks_service(printer_row: Printer, queue_row: Queue) -> dict:
    async with AsyncSessionLocal() as db_session3:
        async with db_session3.begin():
            
            octoprint_id = printer_row.octoprint_id
            localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_octoprint_id(octoprint_id, db_session3)
            localapi_ip, localapi_port = localapi_data["localapi_ip"], localapi_data["localapi_port"]

            job_row = await Com_DB_fnct.get_job_row(queue_row.job_id, db_session3)
            if job_row is None:
                return {"ok": False, "error": "Job not found", "data": None}

            # 1. Verify printer status and filament grams
            ready = await verify_printer_status_and_filament_grams(localapi_ip, localapi_port, octoprint_id, job_row, db_session3)
            
            # 1.1 Get filament spool
            if ready["printer_status"] is False:
                print("Printer status is not good")
                return {"ok": False, "error": "Printer status is not good", "data": None}
            
            if ready["filament"] is False:
                print("Filament is not good")
                return {"ok": False, "error": "Filament is not good", "data": None}
            
            ok("1.", "Job can be send directly to printer",
            job_id=queue_row.job_id, printer_id=queue_row.printer_id,
            remaining_filament=ready.get("data", {}).get("remaining_filament_after_job"))
            return {"ok": True, "error": None, "data": ready.get("data")}


async def cleanup_next_cleanup_task_service_v1(cleanup_id: int, localapi_ip: str, db_session: AsyncSession) -> dict:
    output_dict = {
        "ok": True,
        "next_to_cleanup": False,
        "error": None,
    }
    
    # 1. VErify Robot Arm not blocked
    arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
    if arm_row is None:
        err("--", "Arm row not found")
        return output_dict  

    is_arm_error_blocked = await DB_fnct.is_arm_error_blocked(arm_row.arm_id, db_session)
    if is_arm_error_blocked is True:
        warn("1.", f"Arm is not available for cleanup. Status: {arm_row.status}")
        output_dict["error"] = "ARM_NOT_AVAILABLE_FOR_CLEANUP"
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Arm not available for cleanup",
            text_body=(
                f"Cleanup flow cannot continue.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"arm_id: {arm_row.arm_id}\n"
                f"arm_status: {arm_row.status}\n"
                f"localapi_ip: {localapi_ip}\n"
            ),
        )
        raise WorkflowError(
            error_message="Arm is not available",
            error_code="WORKFLOW_ARM_NOT_AVAILABLE",
            status_code=500,
            notify_admin=True,
        )
    ok("1.", "Arm is available for cleanup")
    # 2. Verify if there is a next cleanup task
    next_cleanup_row = await DB_fnct.get_next_cleanup_task_row(db_session)
    if next_cleanup_row is None:
        ok("2.", "No next cleanup task row found")
        await DB_fnct.free_robot_arm_v1(cleanup_id, db_session, commit=False)
        ok("3.", "Robot arm freed")
        #await db_session.commit()
        return output_dict
    
    ok("2.", "Next cleanup task found", cleanup_id=next_cleanup_row.cleanup_id)
    output_dict["next_to_cleanup"] = True

    # 3. Send cleanup task to arm
    # 3.1 Send cleanup task to arm
    await DB_fnct.set_cleanup_task_to_arm(
        arm_row.arm_id,
        next_cleanup_row.cleanup_id,
        db_session,
        commit=True,# False before
    )
    ok("3.", "Cleanup task set to arm", cleanup_id=next_cleanup_row.cleanup_id)
    # 3.2 Send cleanup task to Arm
    localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(
            next_cleanup_row.printer_id, db_session
        )
    try:
        await to_Localapi_fnct.send_cleanup_job_to_arm(
            localapi_data["localapi_ip"],
            localapi_data["localapi_port"],
            next_cleanup_row.cleanup_id,
            next_cleanup_row.printer_id,
        )
        ok("4.", "Cleanup task sent to arm", cleanup_id=next_cleanup_row.cleanup_id, printer_id=next_cleanup_row.printer_id)
        return output_dict
    except APIError as e:
        await log_error(
            step="API",
            error=e,
            source="funct_queue.cleanup_next_cleanup_task_service_v1.send_cleanup_to_arm",
            details={
                "cleanup_id": next_cleanup_row.cleanup_id,
                "printer_id": next_cleanup_row.printer_id,
            },
        )
        err("4.", "Failed to send new cleanup task to arm", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send cleanup task to arm",
            text_body=(
                f"Failed sending cleanup task to LocalAPI.\n"
                f"cleanup_id: {next_cleanup_row.cleanup_id}\n"
                f"printer_id: {next_cleanup_row.printer_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise 
    except Exception as e:
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_queue.cleanup_next_cleanup_task_service_v1.send_cleanup_to_arm",
            details={
                "cleanup_id": next_cleanup_row.cleanup_id,
                "printer_id": next_cleanup_row.printer_id,
                "context": "send_cleanup_unexpected",
            },
            error=e,
        )
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send cleanup task to arm",
            text_body=(
                f"Unexpected error sending cleanup task to LocalAPI.\n"
                f"cleanup_id: {next_cleanup_row.cleanup_id}\n"
                f"printer_id: {next_cleanup_row.printer_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new cleanup task to arm",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_CLEANUP_TASK_TO_ARM",
            status_code=500,
            notify_admin=True,
        ) from e

async def cleanup_next_printer_job_service_v1(printer_id: int, db_session: AsyncSession) -> dict:
    output_dict = {
        "ok": True,
        "next_to_printer": False,
        "error": None,
    }
    # 1. Verify printer not blocked for error
    printer_blocked, blocked_reason = await DB_fnct.is_printer_error_blocked(printer_id, db_session)
    if printer_blocked is True:
        err("1.", "Printer is blocked by error", printer_id=printer_id, blocked_reason=blocked_reason)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Printer blocked for error",
            text_body=(
                f"Printer is blocked for error.\n"
                f"printer_id: {printer_id}\n"
                f"blocked_reason: {blocked_reason}\n"
            ),
        )
        raise WorkflowError(
            error_message="Printer is blocked for error",
            error=None,
            error_code="WORKFLOW_PRINTER_IS_BLOCKED_FOR_ERROR",
            status_code=500,
            notify_admin=True,
        )
        
    # 2. Verify printer has next job in queue 
    ok("1.", "Printer is available", printer_id=printer_id)
    next_queue_row = await DB_fnct.get_next_queue_row_for_printer(printer_id, db_session)
    if next_queue_row is None:
        ok("2.", "No next job in queue", printer_id=printer_id)
        await DB_fnct.free_printer_idle_status(printer_id, db_session)
        ok("3.", "Printer freed idle status", printer_id=printer_id)
        await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
        ok("4.", "Filament metrics recalculated", printer_id=printer_id)

        return output_dict
    
    printer_row = await Com_DB_fnct.get_printer_row(printer_id, db_session)
    check_data = await print_checks_service(printer_row, next_queue_row)
    if not check_data.get("ok"):
        err_msg = (check_data.get("error") or "").strip()
        if err_msg == "Filament is not good":
            await _notify_admin_insufficient_filament(
                printer_id, next_queue_row.job_id, "cleanup error level 0 — next job print checks",
            )
            await DB_fnct.block_printer_on_error(
                printer_id, PrinterBlockedReason.FILAMENT_CHECK_ERROR, db_session, commit=True
            )
            raise WorkflowError(
                error_message="Insufficient filament for next job",
                error=None,
                error_code="WORKFLOW_FILAMENT_CHECK_FAILED_AFTER_CLEANUP",
                status_code=500,
                notify_admin=False,
            )
        if err_msg == "Printer status is not good":
            await DB_fnct.block_printer_on_error(
                printer_id, PrinterBlockedReason.STATUS_CHECK_ERROR, db_session, commit=True
            )
            raise WorkflowError(
                error_message="Printer status check failed for next job",
                error=None,
                error_code="WORKFLOW_STATUS_CHECK_FAILED_AFTER_CLEANUP",
                status_code=500,
                notify_admin=False,
            )
        raise WorkflowError(
            error_message=err_msg or "Print checks failed for next job",
            error=None,
            error_code="WORKFLOW_PRINT_CHECKS_FAILED_AFTER_CLEANUP",
            status_code=500,
            notify_admin=False,
        )

    # 3. Send job to printer
    ok("2.", "Next job in queue found", job_id=next_queue_row.job_id)
    output_dict["next_to_printer"] = True
    
    localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(printer_id, db_session)
    file_path, file_contents = await DB_fnct.get_file(next_queue_row.job_id, db_session)
    await DB_fnct.update_job_queue_printer_printing(next_queue_row.job_id, db_session)
    ok("3.", "Job updated to printing", job_id=next_queue_row.job_id, printer_id=printer_id)
    await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
    ok("4.", "Filament metrics recalculated", job_id=next_queue_row.job_id, printer_id=printer_id)
    await db_session.commit()
    
    
    try:
        await to_Localapi_fnct.send_job_to_printer_v1(
            localapi_data["localapi_ip"],
            localapi_data["localapi_port"],
            printer_row.octoprint_id,
            next_queue_row.job_id,
            file_path,
            file_contents,
        )
        ok("5.", "Job sent to printer", job_id=next_queue_row.job_id, printer_id=printer_id)
    except APIError as e:
        await log_error(
            step="API",
            error=e,
            source="funct_queue.cleanup_next_printer_job_service_v1.send_job_to_printer",
            details={"printer_id": printer_id, "job_id": next_queue_row.job_id},
        )
        err("5.", "Failed to send new job to printer", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send job to printer",
            text_body=(
                f"Failed sending job to LocalAPI.\n"
                f"printer_id: {printer_id}\n"
                f"job_id: {next_queue_row.job_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new job to printer",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
            status_code=500,
            notify_admin=True,
        ) from e
    except Exception as e:
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_queue.cleanup_next_printer_job_service_v1.send_job_to_printer",
            details={"printer_id": printer_id, "job_id": next_queue_row.job_id, "context": "send_job_unexpected"},
            error=e,
        )
        err("5.", "Unexpected error sending job to printer", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send job to printer",
            text_body=(
                f"Unexpected error sending job to LocalAPI.\n"
                f"printer_id: {printer_id}\n"
                f"job_id: {next_queue_row.job_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new job to printer",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
            status_code=500,
            notify_admin=True,
        ) from e   
    
    
    return output_dict


async def cleanup_next_cleanup_task_service(cleanup_id: int, localapi_ip: str, db_session: AsyncSession) -> dict:
    output_dict = {
        "ok": True,
        "next_to_cleanup": False,
        "error": None,
    }
    # 1. Look if there is a next cleanup task
    next_cleanup_row = await DB_fnct.get_next_cleanup_task_row(db_session)
    if next_cleanup_row is None:
        ok("1.", "No next cleanup task row found")
        await DB_fnct.free_robot_arm_v1(cleanup_id, db_session)
        await db_session.commit()
        return output_dict
    ok("1.", "Next cleanup task found")
    output_dict["next_to_cleanup"] = True

    # 2. Get arm row from localapi ip
    arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
    if arm_row is None:
        ok("2.", "Arm row not found")
        return output_dict  
    ok("2.", "Arm row found")
    
    # 3. Verify if arm is blocked for error
    if arm_row.status in (ArmStatus.BLOCKED, ArmStatus.OFFLINE):
        err("3.", f"Arm is not available for cleanup. Status: {arm_row.status}")
        output_dict["error"] = "ARM_NOT_AVAILABLE_FOR_CLEANUP"
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Arm not available for cleanup",
            text_body=(
                f"Cleanup flow cannot continue.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"arm_id: {arm_row.arm_id}\n"
                f"arm_status: {arm_row.status}\n"
                f"localapi_ip: {localapi_ip}\n"
            ),
        )
        raise WorkflowError(
            error_message="Arm is not available",
            error_code="WORKFLOW_ARM_NOT_AVAILABLE",
            status_code=500,
            notify_admin=True,
        )

    ok("3.", "Arm is available")
    await DB_fnct.set_cleanup_task_to_arm(
        arm_row.arm_id,
        next_cleanup_row.cleanup_id,
        db_session,
        commit=True,# False before
    )
    localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(
        next_cleanup_row.printer_id, db_session
    )
    try:
        await to_Localapi_fnct.send_cleanup_job_to_arm(
            localapi_data["localapi_ip"],
            localapi_data["localapi_port"],
            next_cleanup_row.cleanup_id,
            next_cleanup_row.printer_id,
        )
        ok("4.", "Cleanup task sent to arm", cleanup_id=next_cleanup_row.cleanup_id, printer_id=next_cleanup_row.printer_id)
        return output_dict
    except APIError as e:
        await log_error(
            step="API",
            error=e,
            source="funct_queue.cleanup_next_cleanup_task_service.send_cleanup_to_arm",
            details={
                "cleanup_id": next_cleanup_row.cleanup_id,
                "printer_id": next_cleanup_row.printer_id,
            },
        )
        err("4.", "Failed to send new cleanup task to arm", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send cleanup task to arm",
            text_body=(
                f"Failed sending cleanup task to LocalAPI.\n"
                f"cleanup_id: {next_cleanup_row.cleanup_id}\n"
                f"printer_id: {next_cleanup_row.printer_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new cleanup task to arm",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_CLEANUP_TASK_TO_ARM",
            status_code=500,
            notify_admin=True,
        ) from e
    except Exception as e:
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_queue.cleanup_next_cleanup_task_service.send_cleanup_to_arm",
            details={
                "cleanup_id": next_cleanup_row.cleanup_id,
                "printer_id": next_cleanup_row.printer_id,
                "context": "send_cleanup_unexpected",
            },
            error=e,
        )
        err("4.", "Unexpected error sending cleanup task to arm", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send cleanup task to arm",
            text_body=(
                f"Unexpected error sending cleanup task to LocalAPI.\n"
                f"cleanup_id: {next_cleanup_row.cleanup_id}\n"
                f"printer_id: {next_cleanup_row.printer_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new cleanup task to arm",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_CLEANUP_TASK_TO_ARM",
            status_code=500,
            notify_admin=True,
        ) from e


async def cleanup_next_printer_job_service(printer_id: int, db_session: AsyncSession) -> dict:
    # 1. Check if there is another printer job in queue for the freed printer.
    next_queue_row = await DB_fnct.get_next_queue_row_for_printer(printer_id, db_session)
    result = await DB_fnct.is_printer_error_blocked(printer_id, db_session)
    if next_queue_row is None:
        ok("1.", "Queue empty", printer_id=printer_id)
        # 1.1 Verify printer not in blocked status
        
        if result[0] is True:
            warn("2.", "Printer BLOCKED for error", printer_id=printer_id, blocked_reason=result[1])
            await email_service.send_admin_alert_email_best_effort(
                subject="Queue: Printer blocked after cleanup",
                text_body=(
                    f"Printer is blocked for error.\n"
                    f"printer_id: {printer_id}\n"
                    f"blocked_reason: {result[1]}\n"
                ),
            )
            raise WorkflowError(
                error_message="Printer is blocked for error",
                error=None,
                error_code="WORKFLOW_PRINTER_IS_BLOCKED_FOR_ERROR",
                status_code=500,
                notify_admin=True,
            )
        ok("2.", "Printer is not blocked for error", printer_id=printer_id)
        await DB_fnct.free_printer_idle_status(printer_id, db_session)
        ok("3.", "Printer freed idle status", printer_id=printer_id)
        await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
        ok("4.", "Filament metrics recalculated", printer_id=printer_id)
        await db_session.commit()
        return {"ok": True, "next_job": False, "error": None}

    ok("1.", f"Next printer job found {next_queue_row.job_id}")
    if result[0] is True:
        warn("2.", "Printer BLOCKED for error", printer_id=printer_id, blocked_reason=result[1])
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Printer blocked before next job",
            text_body=(
                f"Printer is blocked before sending next job.\n"
                f"printer_id: {printer_id}\n"
                f"job_id: {next_queue_row.job_id}\n"
                f"blocked_reason: {result[1]}\n"
            ),
        )
        raise WorkflowError(
            error_message="Printer is blocked for error",
            error=None,
            error_code="WORKFLOW_PRINTER_IS_BLOCKED_FOR_ERROR",
            status_code=500,
            notify_admin=True,
        )

    printer_row = await Com_DB_fnct.get_printer_row(printer_id, db_session)
    check_data = await print_checks_service(printer_row, next_queue_row)
    if not check_data.get("ok"):
        err_msg = (check_data.get("error") or "").strip()
        if err_msg == "Filament is not good":
            await _notify_admin_insufficient_filament(
                printer_id, next_queue_row.job_id, "after cleanup — next job print checks",
            )
            await DB_fnct.block_printer_on_error(
                printer_id, PrinterBlockedReason.FILAMENT_CHECK_ERROR, db_session, commit=True
            )
            raise WorkflowError(
                error_message="Insufficient filament for next job after cleanup",
                error=None,
                error_code="WORKFLOW_FILAMENT_CHECK_FAILED_AFTER_CLEANUP",
                status_code=500,
                notify_admin=False,
            )
        if err_msg == "Printer status is not good":
            await DB_fnct.block_printer_on_error(
                printer_id, PrinterBlockedReason.STATUS_CHECK_ERROR, db_session, commit=True
            )
            raise WorkflowError(
                error_message="Printer status check failed for next job after cleanup",
                error=None,
                error_code="WORKFLOW_STATUS_CHECK_FAILED_AFTER_CLEANUP",
                status_code=500,
                notify_admin=False,
            )
        raise WorkflowError(
            error_message=err_msg or "Print checks failed after cleanup",
            error=None,
            error_code="WORKFLOW_PRINT_CHECKS_FAILED_AFTER_CLEANUP",
            status_code=500,
            notify_admin=False,
        )

    localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(printer_id, db_session)
    ok("3.", "Printer is not blocked", printer_id=printer_id)
    file_path, file_contents = await DB_fnct.get_file(next_queue_row.job_id, db_session)
    await DB_fnct.update_job_queue_printer_printing(next_queue_row.job_id, db_session)
    ok("4.", "Job updated to printing", job_id=next_queue_row.job_id, printer_id=printer_id)
    await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
    ok("5.", "Filament metrics recalculated", job_id=next_queue_row.job_id, printer_id=printer_id)
    await db_session.commit()
    try:
        await to_Localapi_fnct.send_job_to_printer_v1(
            localapi_data["localapi_ip"],
            localapi_data["localapi_port"],
            printer_row.octoprint_id,
            next_queue_row.job_id,
            file_path,
            file_contents,
        )
        ok("6.", "Job sent to printer", job_id=next_queue_row.job_id, printer_id=printer_id)    
    except APIError as e:
        await log_error(
            step="API",
            error=e,
            source="funct_queue.cleanup_next_printer_job_service.send_job_to_printer",
            details={"printer_id": printer_id, "job_id": next_queue_row.job_id},
        )
        err("6.", "Failed to send new job to printer", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send job to printer",
            text_body=(
                f"Failed sending job to LocalAPI.\n"
                f"printer_id: {printer_id}\n"
                f"job_id: {next_queue_row.job_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new job to printer",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
            status_code=500,
            notify_admin=True,
        ) from e
    except Exception as e:
        await log_error(
            step="WORKFLOW",
            message=str(e),
            source="funct_queue.cleanup_next_printer_job_service.send_job_to_printer",
            details={"printer_id": printer_id, "job_id": next_queue_row.job_id, "context": "send_job_unexpected"},
            error=e,
        )
        err("6.", "Unexpected error sending job to printer", error=e)
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Failed to send job to printer",
            text_body=(
                f"Unexpected error sending job to LocalAPI.\n"
                f"printer_id: {printer_id}\n"
                f"job_id: {next_queue_row.job_id}\n"
                f"localapi_ip: {localapi_data.get('localapi_ip')}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Failed to send new job to printer",
            error=e,
            error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
            status_code=500,
            notify_admin=True,
        ) from e

    return {"ok": True, "next_job": True, "error": None, "job_id": next_queue_row.job_id}


def _normalize_manual_unblock_reason(prior: Optional[str]) -> str:
    if prior is None:
        return ""
    return str(prior).strip().lower()


async def resume_printer_after_manual_unblock(
    printer_id: int,
    prior_blocked_reason: Optional[str],
    db_session: AsyncSession,
) -> dict:
    """
    After clear_printer_manual_unblock: resume the workflow that failed, based on why the printer was blocked.
    """
    r = _normalize_manual_unblock_reason(prior_blocked_reason)

    cleanup_like = {
        PrinterBlockedReason.CLEANUP_ERROR_1.value,
        PrinterBlockedReason.CLEANUP_ERROR_2.value,
        "cleanup_error",
    }
    if r in cleanup_like:
        return await cleanup_next_printer_job_service(printer_id, db_session)

    if r == PrinterBlockedReason.SEND_JOB_ERROR.value:
        queue_row = await DB_fnct.get_printing_queue_row_for_printer(printer_id, db_session)
        if queue_row is None:
            ok("unblock", "No PRINTING job after send failure; dispatch next queued", printer_id=printer_id)
            return await cleanup_next_printer_job_service(printer_id, db_session)

        localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(printer_id, db_session)
        file_path, file_contents = await DB_fnct.get_file(queue_row.job_id, db_session)
        printer_row = await Com_DB_fnct.get_printer_row(printer_id, db_session)
        await db_session.execute(
            update(Printer)
            .where(Printer.printer_id == printer_id)
            .values(status=PrinterStatus.PRINTING)
        )
        await db_session.commit()
        try:
            await to_Localapi_fnct.send_job_to_printer_v1(
                localapi_data["localapi_ip"],
                localapi_data["localapi_port"],
                printer_row.octoprint_id,
                queue_row.job_id,
                file_path,
                file_contents,
                timeout=to_Localapi_fnct.UNBLOCK_PRINT_JOB_TIMEOUT,
                retries=0,
            )
            ok("unblock", "Job resent after send_job_error", job_id=queue_row.job_id, printer_id=printer_id)
        except APIError as e:
            async with AsyncSessionLocal() as block_db_session:
                async with block_db_session.begin():
                    await DB_fnct.block_printer_on_error(
                        printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                    )
            await log_error(
                step="API",
                error=e,
                source="funct_queue.resume_printer_after_manual_unblock.resend_after_send_error",
                details={"printer_id": printer_id, "job_id": queue_row.job_id},
            )
            err("unblock", "Resend failed after unblock", error=e, printer_id=printer_id)
            raise WorkflowError(
                error_message="Failed to send job to printer after unblock",
                error=e,
                error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
                status_code=500,
                notify_admin=True,
            ) from e
        except Exception as e:
            async with AsyncSessionLocal() as block_db_session:
                async with block_db_session.begin():
                    await DB_fnct.block_printer_on_error(
                        printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                    )
            await log_error(
                step="WORKFLOW",
                message=str(e),
                source="funct_queue.resume_printer_after_manual_unblock.resend_after_send_error",
                details={"printer_id": printer_id, "job_id": queue_row.job_id, "context": "resend_unexpected"},
                error=e,
            )
            err("unblock", "Unexpected resend error after unblock", error=e, printer_id=printer_id)
            raise WorkflowError(
                error_message="Failed to send job to printer after unblock",
                error=e,
                error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
                status_code=500,
                notify_admin=True,
            ) from e

        return {"ok": True, "next_job": True, "error": None, "job_id": queue_row.job_id, "resume": "send_retry"}

    if r in (
        PrinterBlockedReason.STATUS_CHECK_ERROR.value,
        PrinterBlockedReason.FILAMENT_CHECK_ERROR.value,
    ):
        next_queue_row = await DB_fnct.get_next_queue_row_for_printer(printer_id, db_session)
        if next_queue_row is None:
            await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
            await db_session.commit()
            return {"ok": True, "next_job": False, "error": None, "resume": "checks_no_job"}

        printer_row = await Com_DB_fnct.get_printer_row(printer_id, db_session)
        data = await print_checks_service(printer_row, next_queue_row)
        if not data.get("ok"):
            err_msg = (data.get("error") or "").strip()
            if err_msg == "Printer status is not good":
                await DB_fnct.block_printer_on_error(
                    printer_id, PrinterBlockedReason.STATUS_CHECK_ERROR, db_session, commit=True
                )
            elif err_msg == "Filament is not good":
                await _notify_admin_insufficient_filament(
                    printer_id, next_queue_row.job_id, "resume after manual unblock / print checks",
                )
                await DB_fnct.block_printer_on_error(
                    printer_id, PrinterBlockedReason.FILAMENT_CHECK_ERROR, db_session, commit=True
                )
            else:
                await DB_fnct.block_printer_on_error(
                    printer_id, PrinterBlockedReason.STATUS_CHECK_ERROR, db_session, commit=True
                )
            raise WorkflowError(
                error_message=err_msg or "Print checks still failing after unblock",
                error=None,
                error_code="WORKFLOW_PRINT_CHECKS_STILL_FAILING",
                status_code=500,
                notify_admin=False,
            )

        localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(printer_id, db_session)
        file_path, file_contents = await DB_fnct.get_file(next_queue_row.job_id, db_session)
        await DB_fnct.update_job_queue_printer_printing(next_queue_row.job_id, db_session)
        await DB_fnct.recalculate_queue_metrics_for_printer(printer_id, db_session)
        await db_session.commit()
        try:
            await to_Localapi_fnct.send_job_to_printer_v1(
                localapi_data["localapi_ip"],
                localapi_data["localapi_port"],
                printer_row.octoprint_id,
                next_queue_row.job_id,
                file_path,
                file_contents,
                timeout=to_Localapi_fnct.UNBLOCK_PRINT_JOB_TIMEOUT,
                retries=0,
            )
            ok("unblock", "Job sent after status/filament checks", job_id=next_queue_row.job_id, printer_id=printer_id)
        except APIError as e:
            async with AsyncSessionLocal() as block_db_session:
                async with block_db_session.begin():
                    await DB_fnct.block_printer_on_error(
                        printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                    )
            await log_error(
                step="API",
                error=e,
                source="funct_queue.resume_printer_after_manual_unblock.send_after_checks",
                details={"printer_id": printer_id, "job_id": next_queue_row.job_id},
            )
            err("unblock", "Failed to send new job to printer", error=e)
            raise WorkflowError(
                error_message="Failed to send new job to printer",
                error=e,
                error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
                status_code=500,
                notify_admin=True,
            ) from e
        except Exception as e:
            async with AsyncSessionLocal() as block_db_session:
                async with block_db_session.begin():
                    await DB_fnct.block_printer_on_error(
                        printer_id, PrinterBlockedReason.SEND_JOB_ERROR, block_db_session, commit=False
                    )
            await log_error(
                step="WORKFLOW",
                message=str(e),
                source="funct_queue.resume_printer_after_manual_unblock.send_after_checks",
                details={"printer_id": printer_id, "job_id": next_queue_row.job_id, "context": "send_job_unexpected"},
                error=e,
            )
            err("unblock", "Unexpected error sending new job to printer", error=e)
            raise WorkflowError(
                error_message="Failed to send new job to printer",
                error=e,
                error_code="WORKFLOW_FAILED_TO_SEND_NEW_JOB_TO_PRINTER",
                status_code=500,
                notify_admin=True,
            ) from e

        return {"ok": True, "next_job": True, "error": None, "job_id": next_queue_row.job_id, "resume": "checks_then_send"}

    return await cleanup_next_printer_job_service(printer_id, db_session)


async def cleanup_success_service(cleanup_id: int, stock_position: str, localapi_ip: str, db_session: AsyncSession):
    printer_id = await DB_fnct.get_printer_id_from_cleanup_id(cleanup_id, db_session)
    ok("1.", "Printer id resolved from cleanup id", cleanup_id=cleanup_id, printer_id=printer_id)

    # 1. Finalize finished cleanup task
    await DB_fnct.update_cleanup_task_as_completed_v1(cleanup_id, stock_position, db_session, commit=True)
    ok("2.", "Cleanup marked completed", cleanup_id=cleanup_id, printer_id=printer_id)

    # Get jobs status to see if email must be sent.
    statusses = await DB_fnct.get_job_queue_status_from_cleanup_id(cleanup_id, db_session)
    if statusses["queue_status"] == QueueStatus.COMPLETED:
        await _send_user_job_ready_pickup_email(cleanup_id, printer_id, db_session)

    errors: list[AppError] = []

    # 2. Trigger next cleanup task (arm)
    try:
        serv("NEXT CLEANUP TASK", "=================")
        await cleanup_next_cleanup_task_service(cleanup_id, localapi_ip, db_session)
        serv_end("NEXT CLEANUP TASK", "=================")
    except AppError as e:
        errors.append(e)
    except Exception as e:
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Cleanup flow error",
            text_body=(
                f"Unexpected error while triggering next cleanup task.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"printer_id: {printer_id}\n"
                f"localapi_ip: {localapi_ip}\n"
                f"error: {e}\n"
            ),
        )
        errors.append(
            WorkflowError(
                error_message="Unexpected error while triggering next cleanup task",
                error=e,
                error_code="WORKFLOW_NEXT_CLEANUP_TASK_FAILED",
                status_code=500,
                notify_admin=True,
            )
        )

    # 3. Re-solve so this printer is free again, then start the CP-assigned next job.
    await _reschedule_cp_best_effort("cleanup_done")
    try:
        serv("NEXT PRINTER JOB", "=================")
        await cleanup_next_printer_job_service(printer_id, db_session)
        serv_end("NEXT PRINTER JOB", "=================")
    except AppError as e:
        errors.append(e)
    except Exception as e:
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Cleanup flow error",
            text_body=(
                f"Unexpected error while triggering next printer job.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"printer_id: {printer_id}\n"
                f"localapi_ip: {localapi_ip}\n"
                f"error: {e}\n"
            ),
        )
        errors.append(
            WorkflowError(
                error_message="Unexpected error while triggering next printer job",
                error=e,
                error_code="WORKFLOW_NEXT_PRINTER_JOB_FAILED",
                status_code=500,
                notify_admin=True,
            )
        )

    await DB_fnct.recalculate_filament_metrics_for_printer(printer_id, db_session)
    ok("4.", "Filament metrics recalculated", printer_id=printer_id)
    await db_session.commit()

    if errors:
        combined = "; ".join(f"{err.error_code}: {err.error_message}" for err in errors)
        raise WorkflowError(
            error_message=f"Cleanup success flow completed with errors: {combined}",
            error_code="WORKFLOW_CLEANUP_SUCCESS_WITH_ERRORS",
            status_code=500,
            notify_admin=any(getattr(err, "notify_admin", False) for err in errors),
        )

    await log_step(
        "cleanup_success_completed",
        phase="cleanup",
        success_code="OK",
        details={"cleanup_id": cleanup_id, "printer_id": printer_id},
    )
    return True


async def manual_complete_cleanup_for_printer_service(
    printer_id: int,
    stock_position: str,
    db_session: AsyncSession,
) -> bool:
    """
    Mark this printer's active cleanup as completed (same DB flow as arm complete_cleanup),
    without requiring the robot arm to finish the task.
    """
    cleanup_id = await DB_fnct.get_active_cleanup_id_for_printer(printer_id, db_session)
    if cleanup_id is None:
        raise WorkflowError(
            error_message="No active cleanup task for this printer (nothing in queued or cleaning state)",
            error=None,
            error_code="WORKFLOW_NO_ACTIVE_CLEANUP_TASK",
            status_code=404,
        )
    localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(
        printer_id, db_session
    )
    localapi_ip = localapi_data["localapi_ip"]
    return await cleanup_success_service(cleanup_id, stock_position, localapi_ip, db_session)


async def error_level_0_service(localapi_ip: str, cleanup_id: int, error_message: str, db_session: AsyncSession):
    # CLEANUPTASKS AND JOBS ON PRINTER CAN CONTINUE
    
    # 1. Logic for Robot ARM
    printer_id = await DB_fnct.get_printer_id_from_cleanup_id(cleanup_id, db_session)

    errors: list[AppError] = []
    try:
        serv("NEXT CLEANUP TASK", "=================")
        await cleanup_next_cleanup_task_service_v1(cleanup_id, localapi_ip, db_session)
        serv_end("NEXT CLEANUP TASK", "=================")
    except AppError as e:
        errors.append(e)
    except Exception as e:
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Cleanup flow error",
            text_body=(
                f"Unexpected error while triggering next cleanup task.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"printer_id: {printer_id}\n"
                f"localapi_ip: {localapi_ip}\n"
                f"error: {e}\n"
            ),
        )
        errors.append(
            WorkflowError(
                error_message="Unexpected error while triggering next cleanup task",
                error=e,
                error_code="WORKFLOW_NEXT_CLEANUP_TASK_FAILED",
                status_code=500,
                notify_admin=True,
            )
        )
        
    try:
        serv("NEXT PRINTER JOB", "=================")
        await cleanup_next_printer_job_service_v1(printer_id, db_session)
        serv_end("NEXT PRINTER JOB", "=================")
    except AppError as e:
        errors.append(e)
    except Exception as e:
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Cleanup flow error",
            text_body=(
                f"Unexpected error while triggering next printer job.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"printer_id: {printer_id}\n"
                f"localapi_ip: {localapi_ip}\n"
                f"error: {e}\n"
            ),
        )
        errors.append(
            WorkflowError(
                error_message="Unexpected error while triggering next printer job",
                error=e,
                error_code="WORKFLOW_NEXT_PRINTER_JOB_FAILED",
                status_code=500,
                notify_admin=True,
            )
        )
    
    return True
    
    
    
    
    
    

async def error_level_1_service(localapi_ip: str, cleanup_id: int, error_message: str, db_session: AsyncSession):
    # CLEANUPTASKS CAN CONTINUE, PRINTER IS BLOCKED
    printer_id = await DB_fnct.get_printer_id_from_cleanup_id(cleanup_id, db_session)

    # 1. BLock printer. 
    await DB_fnct.block_printer_on_error(printer_id, PrinterBlockedReason.CLEANUP_ERROR_1, db_session, commit=True)
    
    #2. Trigger next cleanup task
    try:
        await cleanup_next_cleanup_task_service_v1(cleanup_id, localapi_ip, db_session)
    except AppError as e:
        raise
    except Exception as e:
        await email_service.send_admin_alert_email_best_effort(
            subject="Queue: Cleanup flow error",
            text_body=(
                f"Unexpected error while triggering next cleanup task.\n"
                f"cleanup_id: {cleanup_id}\n"
                f"printer_id: {printer_id}\n"
                f"localapi_ip: {localapi_ip}\n"
                f"error: {e}\n"
            ),
        )
        raise WorkflowError(
            error_message="Unexpected error while triggering next cleanup task",
            error=e,
            error_code="WORKFLOW_NEXT_CLEANUP_TASK_FAILED",
            status_code=500,
            notify_admin=True,
        ) from e
    return True
    
async def error_level_2_service(localapi_ip: str, cleanup_id: int, error_message: str, db_session: AsyncSession):
    # CLEANUPTASKS AND PRINTER ARE BLOCKED
    arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
    if arm_row is None:
        raise WorkflowError(
            error_message="Arm not found",
            error_code="WORKFLOW_ARM_NOT_FOUND",
            status_code=404,
            notify_admin=True,
        )
    localapi_id = await Com_DB_fnct.get_localapi_id_by_ip(localapi_ip, db_session)
    if localapi_id is None:
        raise WorkflowError(
            error_message="LocalAPI not found",
            error_code="WORKFLOW_LOCALAPI_NOT_FOUND",
            status_code=404,
            notify_admin=True,
        )
    # Block whole localapi
    await DB_fnct.block_whole_localapi_on_arm_is_offline(arm_row.arm_id, localapi_id, PrinterBlockedReason.CLEANUP_ERROR_2, db_session, commit=True)
    return True
    
      
async def cleanup_failed_service(cleanup_id: int, error_code: int, error_message: str, localapi_ip: str, db_session: AsyncSession):
    await log_step(
        "cleanup_failed_reported",
        phase="cleanup",
        success_code="OK",
        details={"cleanup_id": cleanup_id, "error_code": error_code, "localapi_ip": localapi_ip},
    )
    level = _normalize_cleanup_error_level(error_code)
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    
    cleanup_row = await Com_DB_fnct.get_cleanup_task_by_id(cleanup_id, db_session, commit=False)
    job_id_for_mail: Optional[int] = None
    if cleanup_row.queue_id is not None:
        res_q = await db_session.execute(select(Queue.job_id).where(Queue.queue_id == cleanup_row.queue_id))
        job_id_for_mail = res_q.scalar_one_or_none()

    level_desc = _cleanup_error_level_description(level)
    await email_service.send_admin_alert_email_best_effort(
        subject=f"Queue: Cleanup failed (error level {level})",
        text_body=(
            "Robot arm reported a cleanup failure.\n\n"
            f"Normalized error level: {level}\n"
            f"{level_desc}\n\n"
            f"Raw error_code from device: {error_code}\n"
            f"error_message: {error_message}\n\n"
            f"cleanup_id: {cleanup_id}\n"
            f"printer_id: {cleanup_row.printer_id}\n"
            f"queue_id: {cleanup_row.queue_id}\n"
            f"job_id: {job_id_for_mail}\n"
            f"localapi_ip (sender): {localapi_ip}\n"
        ),
    )

    # 1. Update cleanup task as failed
    await DB_fnct.update_cleanup_task_as_failed(cleanup_id, error_message, db_session, commit=False)
    await DB_fnct.recalculate_filament_metrics_for_printer(cleanup_row.printer_id, db_session)

    ok("1.", "Cleanup task updated as failed", cleanup_id=cleanup_id)
    
    # 2. Logic based on error level
    if level == 0:
        
        #1. Verify if robot arm not blocked
        serv("ERROR LEVEL 0", "=================")
        await error_level_0_service(localapi_ip, cleanup_id, error_message, db_session)
        
        serv_end("ERROR LEVEL 0", "=================")
        pass
    elif level == 1:
        serv("ERROR LEVEL 1", "=================")
        await error_level_1_service(localapi_ip, cleanup_id, error_message, db_session)
        serv_end("ERROR LEVEL 1", "=================")
    elif level == 2:
        serv("ERROR LEVEL 2", "=================")
        await error_level_2_service(localapi_ip, cleanup_id, error_message, db_session)
        serv_end("ERROR LEVEL 2", "=================")
    else:
        raise WorkflowError(
            error_message="Invalid error level",
            error_code="WORKFLOW_INVALID_ERROR_LEVEL",
            status_code=500,
            notify_admin=True,
        )
    if level != 0:
        await _reschedule_cp_best_effort("cleanup_failed")
        await try_dispatch_idle_printers()
    
    
        
# async def step3_cleanup_failed(
#     cleanup_id: int,
#     error_code: int,
#     error_message: str,
#     localapi_ip: str,
#     db_session: AsyncSession,
# ):
#     flow("Queue", "3. Queue gets failed of arm", cleanup_id=cleanup_id, error_code=error_code, error_message=error_message)
#     level = _normalize_cleanup_error_level(error_code)
#     now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)

#     next_cleanup_payload: dict | None = None
#     next_job_payload: dict | None = None

#     async with db_session.begin():
        # 0) Resolve cleanup row and linked queue/job
#         cleanup_row = await Com_DB_fnct.get_cleanup_task_by_id(cleanup_id, db_session, commit=False)
        #cleanup_row = await db_session.get(CleanupTask, cleanup_id)
        #if cleanup_row is None:
        #    raise HTTPException(status_code=404, detail=f"CleanupTask {cleanup_id} not found")

#         if cleanup_row.queue_id is None:
#             raise HTTPException(status_code=404, detail=f"CleanupTask {cleanup_id} has no queue_id")
#         res_q = await db_session.execute(select(Queue).where(Queue.queue_id == cleanup_row.queue_id))
#         queue_row = res_q.scalar_one_or_none()
#         if queue_row is None:
#             raise HTTPException(status_code=404, detail=f"Queue row not found for queue_id={cleanup_row.queue_id}")
        #if queue_row is None:
        #    raise HTTPException(status_code=404, detail=f"Queue row not found for cleanup_id={cleanup_id}")

#         printer_id = cleanup_row.printer_id
#         job_id = queue_row.job_id

        # 1) Verify sender LocalAPI matches the cleanup->printer chain
#         expected_localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(printer_id, db_session)
        
#         expected_localapi_ip = expected_localapi_data["localapi_ip"]
#         if expected_localapi_ip != localapi_ip:
#             raise WorkflowError(
#                 error_message=f"LocalAPI link mismatch for cleanup_id={cleanup_id}: sender={localapi_ip}, expected={expected_localapi_ip}",
#                 error_code="WORKFLOW_LOCALAPI_LINK_MISMATCH",
#                 status_code=409,
#                 notify_admin=True,
#             )

        # 2. Change DB on error type


        # 2) Common failure updates for incoming cleanup task/job
#         await DB_fnct.update_cleanup_task_as_failed(cleanup_id, error_message, db_session, commit=False)
#         """await db_session.execute(
#             update(Job)
#             .where(Job.job_id == job_id)
#             .values(status=JobStatus.FAILED)
#         )
#         await db_session.execute(
#             update(Queue)
#             .where(Queue.queue_id == queue_row.queue_id)
#             .values(status=QueueStatus.FAILED, blocked_reason="cleanup_error", real_finish=now, position=None)
#         )"""

        # Always detach current cleanup from arm first.
#         arm_row = await Com_DB_fnct.get_arm_row_from_localapi_ip(localapi_ip, db_session)
#         if arm_row is None:
#             raise HTTPException(status_code=404, detail=f"Arm not found for sender LocalAPI ip={localapi_ip}")
#         await db_session.execute(
#             update(Arm)
#             .where(Arm.arm_id == arm_row.arm_id)
#             .values(current_cleanup_id=None, status=ArmStatus.ONLINE)
#         )

        # 3) Level-specific state transitions
#         if level == 0:
            
            
            
            
            # Keep system operational: try next cleanup and next printer job.
#             next_cleanup_row = await DB_fnct.get_next_cleanup_task_row(db_session)
#             if next_cleanup_row is not None:
#                 await DB_fnct.set_cleanup_task_to_arm(arm_row.arm_id, next_cleanup_row.cleanup_id, db_session, commit=False)
#                 next_cleanup_payload = {
#                     "cleanup_id": next_cleanup_row.cleanup_id,
#                     "printer_id": next_cleanup_row.printer_id,
#                 }

#             next_queue_row = await DB_fnct.get_next_queue_row_for_printer(printer_id, db_session)
#             if next_queue_row is None:
#                 await DB_fnct.free_printer_idle_status(printer_id, db_session)
#             else:
#                 printer_row = await Com_DB_fnct.get_printer_row(printer_id, db_session)
#                 if printer_row is None:
#                     raise HTTPException(status_code=404, detail=f"Printer row not found for printer_id={printer_id}")
#                 file_path, file_contents = await DB_fnct.get_file(next_queue_row.job_id, db_session)
#                 if file_path is None or file_contents is None:
#                     raise HTTPException(status_code=404, detail=f"Gcode file not found for next job_id={next_queue_row.job_id}")

#                 update_result = await DB_fnct.update_job_queue_printer_printing(next_queue_row.job_id, db_session, commit=False)
#                 if update_result.get("ok") is False:
#                     raise HTTPException(status_code=400, detail=update_result.get("error", "Failed to set next job PRINTING"))
#                 await DB_fnct.recalculate_queue_metrics_for_printer(printer_id, db_session)

#                 next_job_payload = {
#                     "printer_id": printer_id,
#                     "octoprint_id": printer_row.octoprint_id,
#                     "job_id": next_queue_row.job_id,
#                     "file_path": file_path,
#                     "file_contents": file_contents,
#                 }

#         elif level == 1:
            # Block only the impacted printer, keep arm/system available.
#             await db_session.execute(
#                 update(Printer)
#                 .where(Printer.printer_id == printer_id)
#                 .values(
#                     status=PrinterStatus.BLOCKED,
#                     blocked_reason="cleanup_error",
#                     queue_enabled=False,
#                     requires_cleanup=True,
#                 )
#             )
#             next_cleanup_row = await DB_fnct.get_next_cleanup_task_row(db_session)
#             if next_cleanup_row is not None:
#                 await DB_fnct.set_cleanup_task_to_arm(arm_row.arm_id, next_cleanup_row.cleanup_id, db_session, commit=False)
#                 next_cleanup_payload = {
#                     "cleanup_id": next_cleanup_row.cleanup_id,
#                     "printer_id": next_cleanup_row.printer_id,
#                 }

#         else:  # level == 2
            # Block complete LocalAPI scope + arm.
#             localapi_id = await Com_DB_fnct.get_localapi_id_by_ip(localapi_ip, db_session)
#             if localapi_id is None:
#                 raise HTTPException(status_code=404, detail=f"LocalAPI not found for ip={localapi_ip}")

#             printer_ids_stmt = (
#                 select(Printer.printer_id)
#                 .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
#                 .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
#                 .where(Raspberry.localapi_id == localapi_id)
#             )
#             printer_ids_subquery = printer_ids_stmt.subquery()

#             await db_session.execute(
#                 update(Printer)
#                 .where(Printer.printer_id.in_(select(printer_ids_subquery.c.printer_id)))
#                 .values(
#                     status=PrinterStatus.BLOCKED,
#                     blocked_reason="cleanup_error",
#                     queue_enabled=False,
#                 )
#             )
#             await db_session.execute(
#                 update(Queue)
#                 .where(Queue.printer_id.in_(select(printer_ids_subquery.c.printer_id)))
#                 .where(Queue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
#                 .values(status=QueueStatus.FAILED, blocked_reason="cleanup_error", real_finish=now, position=None)
#             )
#             await db_session.execute(
#                 update(Job)
#                 .where(Job.job_id.in_(select(Queue.job_id).where(Queue.printer_id.in_(select(printer_ids_subquery.c.printer_id)))))
#                 .where(Job.status.in_([JobStatus.PENDING, JobStatus.QUEUED, JobStatus.PRINTING]))
#                 .values(status=JobStatus.FAILED)
#             )
#             await db_session.execute(
#                 update(Arm)
#                 .where(Arm.arm_id == arm_row.arm_id)
#                 .values(status=ArmStatus.BLOCKED, current_cleanup_id=None)
#             )

    # 4) External actions only after DB commit
#     cleanup_dispatch = {"sent": False, "error": None}
#     job_dispatch = {"sent": False, "error": None}

#     if next_cleanup_payload is not None:
#         cleanup_localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi_from_printer_id(
#             next_cleanup_payload["printer_id"], db_session
#         )
#         if cleanup_localapi_data is None:
#             cleanup_dispatch["error"] = "LocalAPI for next cleanup task not found"
#         else:
#             send_cleanup_resp = await to_Localapi_fnct.send_cleanup_job_to_arm(
#                 cleanup_localapi_data["localapi_ip"],
#                 cleanup_localapi_data["localapi_port"],
#                 next_cleanup_payload["cleanup_id"],
#                 next_cleanup_payload["printer_id"],
#             )
#             if send_cleanup_resp and send_cleanup_resp.get("ok"):
#                 cleanup_dispatch["sent"] = True
#             else:
#                 cleanup_dispatch["error"] = "Failed to dispatch /control/arm/clear-printer"

#     if next_job_payload is not None:
#         localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_printer(next_job_payload["printer_id"], db_session)
#         if localapi_data is None:
#             job_dispatch["error"] = "LocalAPI for next printer job not found"
#         else:
#             send_job_resp = await to_Localapi_fnct.send_job_to_printer_v1(
#                 localapi_data["localapi_ip"],
#                 localapi_data["localapi_port"],
#                 next_job_payload["octoprint_id"],
#                 next_job_payload["job_id"],
#                 next_job_payload["file_path"],
#                 next_job_payload["file_contents"],
#             )
#             if send_job_resp:
#                 job_dispatch["sent"] = True
#             else:
#                 job_dispatch["error"] = "Failed to dispatch /control/print-job"

#     return {
#         "ok": True,
#         "level": level,
#         "cleanup_id": cleanup_id,
#         "cleanup_dispatch": cleanup_dispatch,
#         "job_dispatch": job_dispatch,
#     }       
 