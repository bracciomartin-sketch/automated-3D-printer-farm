


# Common Libraries
from operator import truediv
from typing import Optional
from common.backend_common.tables import Job, JobStatus, JobType, Printer, PrinterModel, FilamentSpool, OctoPrintAPI, Queue, QueueStatus, File, CleanupTask, CleanupStatus
from common.backend_common.tables import PrinterStatus, PrinterBlockedReason
from common.backend_common.tables import Arm, ArmStatus, CleanupTask, CleanupStatus
from common.backend_common.tables import LocalAPI, Raspberry, OctoPrintAPI
from common.backend_common.tables import FilamentType, FilamentColor
import common.backend_common.database_functions as Com_DB_fnct
from common.backend_common.flow_log import flow, ok, err, warn
# Pip libs
import re
import os

from sqlalchemy.ext.asyncio import AsyncSession 
from sqlalchemy import and_, insert, update, delete, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload, joinedload, load_only
from datetime import datetime, timedelta
from fastapi import HTTPException
from typing import List, Optional, Dict, Any
# App Libraries
from config import LOCAL_TZ, USER_CONFIRMATION_MAX, TIME_PREHEAT, TIME_ROBOT_ARM, FILAMENT_DELTA_GRAMS, UPLOAD_DIR
from common.backend_common.flow_log import flow, ok, err, warn
from common.backend_common.custom_exceptions import DBError, AppError, WorkflowError
import shutil


# ============================================================================
# HELPERS
# ============================================================================

def _parse_print_time_to_seconds(print_time: str | None) -> int:
    if not print_time:
        return 0
    hours = int(re.search(r"(\d+)h", print_time).group(1)) if "h" in print_time else 0
    minutes = int(re.search(r"(\d+)m", print_time).group(1)) if "m" in print_time else 0
    seconds = int(re.search(r"(\d+)s", print_time).group(1)) if "s" in print_time else 0
    return (hours * 3600) + (minutes * 60) + seconds




# ============================================================================
# NEW JOB SETUP (STEP 1)
# ============================================================================
async def insert_new_job_row(
    new_job: dict, db_session: AsyncSession, commit: bool = False
):
    """
    Insert a new job row into the database.
    """
    
    confirmation_time = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None) + timedelta(minutes=USER_CONFIRMATION_MAX)

    try:
        stmt = (
            insert(Job)
            .values(
                file_id=new_job["file_id"],
                user_id=new_job["user_id"],
                filament_type_id=new_job["filament_type_id"],
                filament_color_id=new_job["filament_color_id"],
                filament_grams=float(new_job["filament_grams"]),
                status=JobStatus.PENDING,
                dimension_x_mm=int(new_job["x"]),
                dimension_y_mm=int(new_job["y"]),
                dimension_z_mm=int(new_job["z"]),
                estimated_print_time_s=_parse_print_time_to_seconds(new_job.get("estimated_time")),
                job_accepted=False,
                job_accepted_expires=confirmation_time,
                created_at=new_job.get("created_at") or datetime.now(tz=LOCAL_TZ).replace(tzinfo=None),
                job_type=new_job.get("job_type") or "normal",
                submitted_job_type=new_job.get("submitted_job_type") or new_job.get("job_type") or "normal",
                deadline_at=new_job.get("deadline_at"),
                requested_deadline_at=new_job.get("requested_deadline_at") or new_job.get("deadline_at"),
            )
            .returning(Job)
        )
        result = await db_session.execute(stmt)
        job_row = result.scalar_one_or_none()
        if job_row is None:
            raise DBError(
                error_message="No job row returned",
                status_code=500,
                error=None,
                error_code="DB_ERROR",
            )
        
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return job_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed creating job row",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e
    
async def get_suitable_printers(job_id:int, db_session: AsyncSession):
    
    # 1. Select the Job data
    try: 
        stmt = (
            select(Job)
            .where(Job.job_id == job_id)          
        )

        result = await db_session.execute(stmt)
        job_row = result.scalar_one_or_none()
        if job_row is None:
            return []

        # 2. Find suitable printers
        # When filament_type_id/filament_color_id is None ("Any"), skip that filter
        # Exclude printers whose LocalAPI has a robot arm with status offline or blocked
        localapi_excluded = select(Arm.localapi_id).where(
            Arm.localapi_id.isnot(None),
            Arm.status.in_([ArmStatus.OFFLINE, ArmStatus.BLOCKED]),
        )
        conditions = [
            and_(
                Printer.queue_enabled == True,
                or_(
                    Printer.status.in_(
                        [
                            PrinterStatus.ONLINE,
                            PrinterStatus.PRINTING,
                            PrinterStatus.PREPARING,
                            PrinterStatus.CLEANING,
                        ]
                    ),
                    and_(
                        Printer.status == PrinterStatus.BLOCKED,
                        Printer.blocked_reason.in_(
                            [
                                PrinterBlockedReason.FILAMENT_CHECK_ERROR,
                                PrinterBlockedReason.CLEANUP,
                            ]
                        ),
                    ),
                ),
            ),
            PrinterModel.max_x_mm >= job_row.dimension_x_mm,
            PrinterModel.max_y_mm >= job_row.dimension_y_mm,
            PrinterModel.max_z_mm >= job_row.dimension_z_mm,
        ]
        if job_row.filament_type_id is not None:
            conditions.append(FilamentSpool.filament_type_id == job_row.filament_type_id)
        if job_row.filament_color_id is not None:
            conditions.append(FilamentSpool.filament_color_id == job_row.filament_color_id)

        stmt = (
            select(Printer)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .join(FilamentSpool, OctoPrintAPI.octoprint_id == FilamentSpool.octoprint_id)
            .join(Printer.model)
            .options(selectinload(Printer.model))
            .where(
                and_(*conditions),
                Raspberry.localapi_id.notin_(localapi_excluded),
            )
            .order_by(Printer.end_queue.asc())
        )
        result = await db_session.execute(stmt)
        printers = result.scalars().all()
        if not printers:
            dx = float(job_row.dimension_x_mm or 0)
            dy = float(job_row.dimension_y_mm or 0)
            dz = float(job_row.dimension_z_mm or 0)
            raise WorkflowError(
                error_message="",
                status_code=409,
                error_code="WORKFLOW_ERROR_NO_SUITABLE_PRINTER_FOUND",
                error=None,
                details={
                    "dimension_x_mm": dx,
                    "dimension_y_mm": dy,
                    "dimension_z_mm": dz,
                },
            )
        return printers
    except SQLAlchemyError as e:
        raise DBError(
            error_message = "Failed getting suitable printers",
            status_code=500,
            error=e,
            error_code="DB_ERROR",
            details={"job_id": job_id},
        ) from e
 
    
async def get_active_queues_of_printer_asc(printer_id: int, db_session: AsyncSession):
    # Get the last queue of a printer (highest position) for appending a new job.
    # Returns list with one element, or empty list if no queues.
    try:
        stmt = (
            select(Queue)
            .where(Queue.printer_id == printer_id,
                Queue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
            .order_by(Queue.position.desc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        queues = result.scalars().all()
        if not queues:
            return None

        return queues
    except SQLAlchemyError as e:
        raise DBError(
            error_message = "Failed getting active queues of printer",
            status_code=500,
            error=e,
            error_code="DB_ERROR",
            details={"printer_id": printer_id},
        ) from e
    
async def insert_temporary_queue_row(job_row: Job, suggested_printer: Printer, db_session: AsyncSession):
    # 0. Prepare the times
    try: 
        time_preheat = TIME_PREHEAT # 5 minutes
        time_robot_arm = TIME_ROBOT_ARM # 10 seconds
        time_user_confirmation_max = USER_CONFIRMATION_MAX # 5 minutes
        now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
        job_print_time = int((job_row.estimated_print_time_s or 0) // 60)
    except Exception as e:
        raise WorkflowError(
            error_message = "Failes preparing the times",
            status_code=500,
            error=e,
            error_code="WORKFLOW_ERROR_FAILED_PREPARING_TIMES",
            details={"job_id": job_row.job_id},
        ) from e

    # 1. Get all queues of a printer and calculate estimated start and finish times of the new job.
    queues = await get_active_queues_of_printer_asc(suggested_printer.printer_id, db_session)
    try:
        if queues is None: 
            last_queue = None
            next_position = 1
            estimated_start_datetime = now + timedelta(minutes=time_user_confirmation_max) + timedelta(minutes=time_preheat)
            estimated_finish_datetime = estimated_start_datetime + timedelta(minutes=job_print_time) + timedelta(minutes=time_robot_arm)
        else:
            last_queue = queues[-1]
            next_position = last_queue.position + 1
            estimated_start_datetime = last_queue.estimated_finish + timedelta(minutes=time_preheat)
            estimated_finish_datetime = estimated_start_datetime + timedelta(minutes=job_print_time) + timedelta(minutes=time_robot_arm)
    except Exception as e:
        err("Step1", "Failed getting active queues of printer", error=e)
        raise WorkflowError(
            error_message = "Failed getting active queues of printer",
            status_code=500,
            error=e,
            error_code="WORKFLOW_ERROR_FAILED_GETTING_ACTIVE_QUEUES_OF_PRINTER",
            details={"job_id": job_row.job_id},
        ) from e
    try:
        # 2. Insert temporary queue row
        queue_row = Queue(
            job_id=job_row.job_id,
            printer_id=suggested_printer.printer_id,
            position=next_position,
            estimated_start=estimated_start_datetime,
            estimated_finish=estimated_finish_datetime,
            status=QueueStatus.PENDING,
            blocked_reason="",
            percentage_done=0.0,
        )
        db_session.add(queue_row)
        await db_session.flush()
    except SQLAlchemyError as e:
        err("Step1", "Queue position conflict", error=e)
        raise DBError(
            error_message="Queue position conflict",
            status_code=409,
            error=e,
            error_code="DB_ERROR",
            details={"job_id": job_row.job_id, "printer_id": suggested_printer.printer_id},
        ) from e
    try:
        # 2.1 Update new printer end queue
        suggested_printer.end_queue = estimated_finish_datetime
        # 2.2 Flush so new queue row is visible for subsequent queries
        await db_session.flush()
    except SQLAlchemyError as e:
        raise DBError(
            error_message = "Failed updating printer end queue",
            status_code=500,
            error=e,
            error_code="DB_ERROR",
            details={"job_id": job_row.job_id, "printer_id": suggested_printer.printer_id},
        ) from e
        
    response = await get_filament_depletion_job_info(suggested_printer.printer_id, db_session)
    try:
        # 3. Get filament depletion info (includes spool_row for response)
        if response.get("depletion_job"):
            warn("INFO", "Futur Filament depletion at job", job_id=response["depletion_job"].get("job_id"))
        else:
            ok("INFO", "No filament depletion with this job extra")

    except Exception as e:
        err("Step1", "Failed getting filament depletion job info", error=e)
        raise
        
    return queue_row, response.get("spool_row")

      
    

async def _get_spool_for_printer(printer_id: int, db_session: AsyncSession) -> FilamentSpool:
    try:
        stmt_spool = (
            select(FilamentSpool)
            .join(OctoPrintAPI, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
            .where(Printer.printer_id == printer_id)
        )
        res_spool = await db_session.execute(stmt_spool)
        spool_row = res_spool.scalar_one_or_none()
        if spool_row is None:
            raise WorkflowError(
                error_message="No spool row found",
                status_code=500,
                error_code="WORKFLOW_ERROR_NO_SPOOL_ROW_FOUND",
                details={"printer_id": printer_id},
            )
        return spool_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting filament spool row",
            status_code=500,
            error=e,
            error_code="DB_ERROR",
            details={"printer_id": printer_id},
        ) from e


async def _fetch_filament_depletion_rows(
    printer_id: int,
    db_session: AsyncSession,
    spool_row: FilamentSpool,
    *,
    match_spool: bool,
    allow_any: bool,
    filter_job_status: bool,
    order_by_position: bool,
) -> list[tuple[Job, Queue]]:
    try:
        stmt = (
            select(Job, Queue)
            .join(Queue, Job.job_id == Queue.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
        )
        if filter_job_status:
            stmt = stmt.where(Job.status.in_([JobStatus.PENDING, JobStatus.QUEUED, JobStatus.PRINTING]))
        if match_spool:
            if allow_any:
                stmt = stmt.where(
                    or_(
                        Job.filament_type_id.is_(None),
                        Job.filament_type_id == spool_row.filament_type_id,
                    )
                ).where(
                    or_(
                        Job.filament_color_id.is_(None),
                        Job.filament_color_id == spool_row.filament_color_id,
                    )
                )
            else:
                stmt = stmt.where(Job.filament_type_id == spool_row.filament_type_id).where(
                    Job.filament_color_id == spool_row.filament_color_id
                )
        stmt = stmt.order_by(Queue.position.asc() if order_by_position else Queue.estimated_start.asc())
        result = await db_session.execute(stmt)
        return result.all()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting filament depletion job info",
            status_code=500,
            error=e,
            error_code="DB_GET_FILAMENT_DEPELATION_JOB_INFO_FAILED",
            details={"printer_id": printer_id},
        ) from e


def _calculate_filament_depletion_summary(
    rows: list[tuple[Job, Queue]],
    spool_filament_grams: float,
    safety_delta: float | None,
) -> dict:
    cumulative_filament = 0.0
    depletion_job = None
    last_job = None

    for job_row, queue_row in rows:
        job_filament = job_row.filament_grams or 0
        cumulative_after = cumulative_filament + job_filament
        threshold = spool_filament_grams - (safety_delta or 0)

        if cumulative_after > threshold:
            depletion_job = {
                "job_id": job_row.job_id,
                "position": queue_row.position,
                "estimated_start": queue_row.estimated_start,
                "estimated_finish": queue_row.estimated_finish,
            }
            break

        cumulative_filament = cumulative_after
        last_job = {
            "job_id": job_row.job_id,
            "position": queue_row.position,
            "estimated_start": queue_row.estimated_start,
            "estimated_finish": queue_row.estimated_finish,
        }

    remaining = spool_filament_grams - cumulative_filament
    total_jobs = sum((j.filament_grams or 0) for j, _ in rows)
    depletion_time = None
    if depletion_job:
        depletion_time = depletion_job["estimated_start"] or depletion_job["estimated_finish"]

    return {
        "depletion_job": depletion_job,
        "last_queued_job": last_job,
        "remaining_filament_grams": remaining,
        "total_jobs_filament_grams": total_jobs,
        "depletion_time": depletion_time,
    }


async def get_filament_depletion_job_info(printer_id: int, db_session: AsyncSession) -> dict | None:
    """
    Find the exact job where filament will run out (or last job if no depletion).
    Returns job position, estimated_start, estimated_finish, and remaining filament.

    - If depletion: the job that will not have enough filament (start, end, position).
    - If no depletion: last queued job + remaining filament that should stay (>= FILAMENT_DELTA_GRAMS).
    """
    spool_row = await _get_spool_for_printer(printer_id, db_session)
    spool_filament_grams = spool_row.filament_grams or 0

    rows = await _fetch_filament_depletion_rows(
        printer_id,
        db_session,
        spool_row,
        match_spool=False,
        allow_any=False,
        filter_job_status=False,
        order_by_position=True,
    )

    if not rows:
        return {
            "message": "No jobs queued for this printer",
            "depletion_job": None,
            "last_queued_job": None,
            "position": None,
            "estimated_start": None,
            "estimated_finish": None,
            "remaining_filament_grams": spool_filament_grams,
            "spool_filament_grams": spool_filament_grams,
            "total_jobs_filament_grams": 0,
            "spool_row": spool_row,
        }

    try:
        summary = _calculate_filament_depletion_summary(rows, spool_filament_grams, FILAMENT_DELTA_GRAMS)
    except Exception as e:
        raise WorkflowError(
            error_message="Failed getting filament depletion job info",
            status_code=500,
            error=e,
            error_code="WORKFLOW_ERROR_FAILED_GETTING_FILAMENT_DEPELATION_JOB_INFO",
            details={"printer_id": printer_id},
        ) from e

    depletion_job = summary["depletion_job"]
    last_job = summary["last_queued_job"]
    remaining = summary["remaining_filament_grams"]
    total_jobs = summary["total_jobs_filament_grams"]

    if depletion_job:
        return {
            "message": "Filament depletion job found",
            "depletion_job": depletion_job,
            "last_queued_job": last_job,
            "position": depletion_job["position"],
            "estimated_start": depletion_job["estimated_start"],
            "estimated_finish": depletion_job["estimated_finish"],
            "remaining_filament_grams": remaining,
            "spool_filament_grams": spool_filament_grams,
            "total_jobs_filament_grams": total_jobs,
            "spool_row": spool_row,
        }

    return {
        "message": "No filament depletion job found",
        "depletion_job": None,
        "last_queued_job": last_job,
        "position": last_job["position"] if last_job else None,
        "estimated_start": last_job["estimated_start"] if last_job else None,
        "estimated_finish": last_job["estimated_finish"] if last_job else None,
        "remaining_filament_grams": remaining,
        "spool_filament_grams": spool_filament_grams,
        "total_jobs_filament_grams": total_jobs,
        "spool_row": spool_row,
    }

# ============================================================================
# CONFIRM / QUEUE FINALIZATION (STEP 2)
# ============================================================================




    
async def get_queue_row_from_job_id(job_id: int, db_session: AsyncSession):
    """Get the queue row for a job. Returns None if not found."""
    try:
        
        stmt = select(Queue).where(Queue.job_id == job_id).limit(1)
        result = await db_session.execute(stmt)
        queue_row = result.scalar_one_or_none()
        if queue_row is None:
            raise DBError(
                error_message="Queue row not found",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
        return queue_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting queue row from job id",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e


async def get_file_by_id(file_id: int, db_session: AsyncSession):
    """Get file row by file_id. Returns None if not found."""
    try:
        
        stmt = select(File).where(File.file_id == file_id).limit(1)
        result = await db_session.execute(stmt)
        file_row = result.scalar_one_or_none()
        if file_row is None:
            raise DBError(
                error_message="File row not found",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
        return file_row

    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting file by id",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e


async def get_job_row(job_id: int, db_session: AsyncSession):
    """Get job row by job_id. Returns None if not found."""
    try:
        stmt = select(Job).where(Job.job_id == job_id).limit(1)
        result = await db_session.execute(stmt)
        job_row = result.scalar_one_or_none()  
        if job_row is None:
            raise DBError(
                error_message="Job row not found",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
        return job_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting job row",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e


async def get_file(job_id: int, db_session: AsyncSession):
    """Get GCODE file path and contents from /uploads directory. Returns (file_path, file_contents) or (None, None)."""
    job_row = await get_job_row(job_id, db_session)

    file_row = await get_file_by_id(job_row.file_id, db_session)
    try:
        file_path = os.path.join(UPLOAD_DIR, file_row.path, file_row.filename.replace(".stl", ".gcode"))
        if not os.path.exists(file_path):
            return None, None
        with open(file_path, "rb") as f:
            file_contents = f.read()
        return file_path, file_contents
    except Exception as e:
        raise WorkflowError(
            error_message="Failed getting file",
            error=e,
            error_code="WORKFLOW_ERROR_FAILED_GETTING_FILE",
            status_code=500,
        ) from e



    
# ============================================================================
# PRINTER EVENT UPDATES (STEP 3)
# ============================================================================
def _get_detail(details, key):
    """Get value from details (Pydantic model or dict)."""
    if hasattr(details, key):
        return getattr(details, key)
    if isinstance(details, dict):
        return details.get(key)
    return None


async def update_job_queue_printer_printing(job_id: int, db_session: AsyncSession, commit: bool = False):
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)

    # 0. Get printer_id from Queue (job_id -> Queue has printer_id)
    try:
        
        res = await db_session.execute(select(Queue.printer_id).where(Queue.job_id == job_id).limit(1))
        printer_id = res.scalar_one_or_none()
        if printer_id is None:
            raise DBError(
                error_message="Queue row not found for job_id",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting printer id from queue row",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e
        
    try:
           
        # 1. Update job status to PRINTING
        await db_session.execute(
            update(Job)
            .where(Job.job_id == job_id)
            .values(status=JobStatus.PRINTING)
        )
        # 2. Update queue row status to PRINTING
        await db_session.execute(
            update(Queue)
            .where(Queue.job_id == job_id)
            .values(status=QueueStatus.PRINTING, real_start=now)
        )
        # 3. Update printer status to PRINTING
        await db_session.execute(
            update(Printer)
            .where(Printer.printer_id == printer_id)
            .values(status=PrinterStatus.PRINTING,
                    )
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
            return True

    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating job queue printer printing",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e


async def update_job_event_done(printer_id:int, job_id:int, details, db_session: AsyncSession):
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    try:
        
        # 1. Update Job. status to "COMPLETED"  
        stmt = update(Job
                    ).where(Job.job_id == job_id
                            ).values(status=JobStatus.COMPLETED)
        await db_session.execute(stmt)
    except SQLAlchemyError as e:
        err("ERROR", "DB_UPDATE_JOB_EVENT_DONE_FAILED")
        raise DBError(
            error_message="Failed updating job event done",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e
    try: 
        
        # 2. Update queue row status to "COMPLETED"
        await db_session.execute(
                update(Queue)
                .where(Queue.job_id == job_id)
                .values(
                    status=QueueStatus.COMPLETED,
                    real_finish=now,
                    position=None,
                    real_print_time_s=_get_detail(details, "print_time"),
                    print_time=_get_detail(details, "print_time"),
                    print_time_left=_get_detail(details, "print_time_left"),
                    percentage_done=_get_detail(details, "percentage_done"),
                )
            )
    except SQLAlchemyError as e:
        err("ERROR", "DB_UPDATE_QUEUE_ROW_EVENT_DONE_FAILED")
        raise DBError(
            error_message="Failed updating queue row event done",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e
     
        

    # 3. Update filament 
    try:
        stmt_spool = (
                    select(FilamentSpool)
                    .join(OctoPrintAPI, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
                    .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
                    .where(Printer.printer_id == printer_id)
                )
        
        res_spool = await db_session.execute(stmt_spool)
        spool_row = res_spool.scalar_one_or_none()
        if spool_row is None:
            raise DBError(
                error_message="Filament spool row not found",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting filament spool row",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e
    
    filament_remaining = _get_detail(details, "filament_remaining")
    spool_row.filament_grams = filament_remaining
    try:
        
        await db_session.execute(
            update(FilamentSpool)
            .where(FilamentSpool.filament_spool_id == spool_row.filament_spool_id)
            .values(filament_grams=filament_remaining)
        )
        await db_session.flush()
        return True
    except Exception as e:
        raise DBError(
            error_message="Failed updating filament spool row event done",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e

 
async def update_job_event_failed(printer_id:int, job_id:int, details:dict, db_session: AsyncSession, commit: bool = False):
    """First failure: convert to a FAILED reprint (once). Second failure: terminal fail."""
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)

    try:
        job_row = (
            await db_session.execute(select(Job).where(Job.job_id == job_id))
        ).scalar_one_or_none()
        if job_row is None:
            raise WorkflowError(
                error_message="Job not found",
                error=None,
                status_code=404,
                error_code="WORKFLOW_ERROR_JOB_NOT_FOUND",
            )
        already_reprinted = (
            (job_row.job_type or "").strip().lower() == JobType.FAILED.value
            or getattr(job_row, "failed_at", None) is not None
        )
        if already_reprinted:
            await db_session.execute(
                update(Job).where(Job.job_id == job_id).values(status=JobStatus.FAILED)
            )
            await db_session.execute(
                update(Queue)
                .where(Queue.job_id == job_id)
                .values(status=QueueStatus.FAILED, position=None, real_finish=now)
            )
            ok("CP", "Failed reprint used; job is terminal", job_id=job_id)
        else:
            submitted = job_row.submitted_job_type or job_row.job_type or JobType.NORMAL.value
            await db_session.execute(
                update(Job)
                .where(Job.job_id == job_id)
                .values(
                    status=JobStatus.QUEUED,
                    job_type=JobType.FAILED.value,
                    submitted_job_type=submitted,
                    failed_at=now,
                )
            )
            await db_session.execute(
                update(Queue)
                .where(Queue.job_id == job_id)
                .values(
                    status=QueueStatus.QUEUED,
                    position=None,
                    real_start=None,
                    real_finish=None,
                    percentage_done=0.0,
                    print_time_left=None,
                    blocked_reason="",
                )
            )
            ok("CP", "Job queued as one-time FAILED reprint", job_id=job_id, printer_id=printer_id)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating job event failed",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e

    
async def create_cleanup_task(printer_id:int, job_id:int, db_session: AsyncSession, commit: bool = True):
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    
    # 0. Get queue row id from job_id
    try:
        stmt = select(Queue).where(Queue.job_id == job_id)
        result = await db_session.execute(stmt)
        queue_row = result.scalar_one_or_none()
        if queue_row is None:
            raise WorkflowError(
                error_message="Queue row not found",
                error=None,
                status_code=404,
                error_code="WORKFLOW_ERROR_QUEUE_ROW_NOT_FOUND",
            )
            
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting queue row from job id",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e   
    try:
        # 1. Create cleanup task
        cleanup_task = CleanupTask(
            printer_id=printer_id,
            queue_id=queue_row.queue_id,
            status=CleanupStatus.QUEUED,
            requested_at=now,
        )
        db_session.add(cleanup_task)
        #
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()  
        
        return True# Flush so new cleanup task is visible for subsequent queries
    except SQLAlchemyError as e:
        err("ERROR", "DB_CREATE_CLEANUP_TASK_FAILED")
        raise DBError(
            error_message="Failed creating cleanup task",
            error=e,
            error_code="DB_ERROR",
        ) from e
    
async def block_printer_for_cleanup(printer_id:int, db_session: AsyncSession, commit: bool = True):
    try:
        # Preserve existing error blocks: if printer is already blocked for a non-cleanup
        # reason, keep status/blocked_reason unchanged and only mark requires_cleanup.
        current_printer_stmt = select(Printer).where(Printer.printer_id == printer_id).limit(1)
        current_printer_res = await db_session.execute(current_printer_stmt)
        current_printer = current_printer_res.scalar_one_or_none()
        if current_printer is None:
            raise DBError(
                error_message="Printer not found",
                error=None,
                error_code="DB_PRINTER_NOT_FOUND",
                status_code=404,
            )

        already_error_blocked = (
            current_printer.status == PrinterStatus.BLOCKED
            and current_printer.blocked_reason not in (None, PrinterBlockedReason.CLEANUP)
        )

        await db_session.execute(
            update(Printer)
            .where(Printer.printer_id == printer_id)
            .values(
                status=current_printer.status if already_error_blocked else PrinterStatus.BLOCKED,
                blocked_reason=current_printer.blocked_reason if already_error_blocked else PrinterBlockedReason.CLEANUP,
                requires_cleanup=True,
            )
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed blocking printer for cleanup",
            error=e,
            error_code="DB_ERROR",
        ) from e  
    
# --- Cleanup task queue ---
async def get_cleanup_task_position(
    job_id: int, db_session: AsyncSession
) -> tuple[Optional[int], Optional[CleanupTask]]:
    """
    Get the position of the cleanup task for a job and return the CleanupTask row.
    Position is 1-based: 1 = next to be used (first in queue).
    Based on requested_at ascending (earliest first).
    Returns (position, cleanup_task_row) or (None, None) if not found.
    """
    # 1. Get our cleanup task via job_id -> Queue -> CleanupTask
    try:
        stmt_ours = (
            select(CleanupTask)
            .join(Queue, CleanupTask.queue_id == Queue.queue_id)
            .where(Queue.job_id == job_id)
            .limit(1)
        )
        res_ours = await db_session.execute(stmt_ours)
        our_cleanup = res_ours.scalar_one_or_none()
        if our_cleanup is None:
            err("ERROR", "DB_CLEANUP_TASK_NOT_FOUND")
            raise DBError(
                error_message="Cleanup task not found",
                error=None,
                error_code="DB_ERROR",
                status_code=404,
            )
    except SQLAlchemyError as e:
        err("ERROR", "DB_GET_CLEANUP_TASK_POSITION_FAILED")
        raise DBError(
            error_message="Failed getting cleanup task position",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e

    # 2. Get all cleanup tasks that are QUEUED or CLEANING, ordered by requested_at
    try:
        stmt_queued = (
            select(CleanupTask)
            .where(
                or_(
                    CleanupTask.status == CleanupStatus.QUEUED,
                    CleanupTask.status == CleanupStatus.CLEANING,
                )
            )
            .order_by(CleanupTask.requested_at.asc())
        )
        res_queued = await db_session.execute(stmt_queued)
        queued_cleanup_tasks = res_queued.scalars().all()

        # 3. Find position (1-based) by cleanup_id (compare by id, not object identity)
        for i, ct in enumerate(queued_cleanup_tasks):
            if ct.cleanup_id == our_cleanup.cleanup_id:
                return i + 1, our_cleanup
    except SQLAlchemyError as e:
        err("ERROR", "DB_GET_CLEANUP_TASK_POSITION_FAILED")
        raise DBError(
            error_message="Failed getting cleanup task position",
            error=e,
            error_code="DB_ERROR",
            status_code=500,
        ) from e

    
# --- Cleanup queue selection ---
async def get_next_cleanup_task_row(db_session: AsyncSession):
    """
    Get the next cleanup task to process (first QUEUED by requested_at).
    Returns CleanupTask or None.
    """
    try:
        stmt = (
            select(CleanupTask)
            .where(CleanupTask.status == CleanupStatus.QUEUED)
            .order_by(CleanupTask.requested_at.asc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        next_cleanup_row = result.scalar_one_or_none()
        if next_cleanup_row is None:
            return None
        return next_cleanup_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting next cleanup task row",
            error=e,
            error_code="DB_ERROR",
        ) from e

async def get_next_queue_row_for_printer(printer_id: int, db_session: AsyncSession):
    """
    Get the next queue row for a printer (first QUEUED by estimated_start).
    Used after cleanup to find the next job to send. Returns Queue or None.
    """
    try:
        stmt = (
            select(Queue)
            .join(Job, Queue.job_id == Job.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status == QueueStatus.QUEUED)
            .where(Job.status == JobStatus.QUEUED)
            .order_by(Queue.estimated_start.asc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting next queue row for printer",
            error=e,
            error_code="DB_ERROR",
        ) from e


# UNUSED: Never called.
# UNUSED (auto-commented): is_cleanuptask_for_job_the_next_one
# async def is_cleanuptask_for_job_the_next_one(job_id: int, db_session: AsyncSession) -> dict:
    # """
    # Check if the cleanup task for this job is the next one to be used.
    # job_id -> Queue (1:1) -> CleanupTask. Next = first QUEUED by requested_at.
    # Returns {"ok": True, "is_next": bool, "cleanup_task": CleanupTask|None} or {"ok": False, "error": str}.
    # """
    # 1. Get our cleanup task via job_id -> Queue -> CleanupTask
    # try:
#
        # stmt_ours = (
            # select(CleanupTask)
            # .join(Queue, CleanupTask.queue_id == Queue.queue_id)
            # .where(Queue.job_id == job_id)
            # .where(CleanupTask.status == CleanupStatus.QUEUED, or_(CleanupTask.status == CleanupStatus.CLEANING))
            # .order_by(CleanupTask.requested_at.desc())  # Most recent for this job
            # .limit(1)
        # )
        # res_ours = await db_session.execute(stmt_ours)
        # our_cleanup = res_ours.scalar_one_or_none()
        # if our_cleanup is None:
            # return {"ok": False, "error": "Cleanup task not found for job", "is_next": False, "cleanup_task": None}
#
        # 2. Get the next cleanup task (first QUEUED by requested_at)
        # stmt_next = (
            # select(CleanupTask)
            # .where(CleanupTask.status == CleanupStatus.QUEUED)
            # .order_by(CleanupTask.requested_at.asc())
            # .limit(1)
        # )
        # res_next = await db_session.execute(stmt_next)
        # next_cleanup = res_next.scalar_one_or_none()
    # except SQLAlchemyError as e:
        # raise DBError(
            # error_message="Failed getting next cleanup task",
            # error=e,
            # error_code="DB_ERROR",
            # status_code=500,
        # ) from e
#
    # is_next = next_cleanup is not None and next_cleanup.cleanup_id == our_cleanup.cleanup_id
    # return {"ok": True, "is_next": is_next, "cleanup_task": our_cleanup}


async def set_cleanup_task_to_arm(arm_id: int, cleanup_id: int, db_session: AsyncSession, commit: bool = True) -> dict:
    # Update Arm table
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    try:
        
        await db_session.execute(
            update(Arm)
            .where(Arm.arm_id == arm_id)
            .values(current_cleanup_id=cleanup_id,
                    status=ArmStatus.BUSY)
        )

        # Update CleanupTask table
        await db_session.execute(
            update(CleanupTask)
            .where(CleanupTask.cleanup_id == cleanup_id)
            .values(status=CleanupStatus.CLEANING,
                    start=now)
        )

        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed setting cleanup task to arm",
            error=e,
            error_code="DB_SET_CLEANUP_TASK_TO_ARM_FAILED",
        ) from e

# UNUSED: Never called.
# UNUSED (auto-commented): update_current_cleanup_task
# async def update_current_cleanup_task(cleanup_id:int, db_session: AsyncSession, commit: bool = True):
    # now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)    
    # try:
        # await db_session.execute(
            # update(CleanupTask)
            # .where(CleanupTask.cleanup_id == cleanup_id)
            # .values(status=CleanupStatus.CLEANING,
                    # start=now    ))
        # if commit:
            # await db_session.commit()
#
            # return {"ok": True, "error": None}
        # else:
            # return {"ok": True, "error": None}
    # except SQLAlchemyError as e:
        # raise DBError(
            # error_message="Failed updating current cleanup task",
            # error=e,
            # error_code="UPDATING_CURRENT_CLEANUP_TASK_FAILED",
            # status_code=500,
        # ) from e



# UNUSED (auto-commented): update_cleanup_task_completed
# async def update_cleanup_task_completed(cleanup_id:int, db_session: AsyncSession, commit: bool = False):
    # try:
        # now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
        # await db_session.execute(
            # update(CleanupTask)
            # .where(CleanupTask.cleanup_id == cleanup_id)
            # .values(status=CleanupStatus.COMPLETED, 
                    # finish=now,
                    # errors=None)
        # )
        # if commit:
            # await db_session.commit()
        # else:
            # await db_session.flush()
        # return True
    # except SQLAlchemyError as e:
        # raise DBError(
            # error_message="Failed updating cleanup task",
            # error=e,
            # status_code=500,
            # error_code="DB_UPDATE_CLEANUP_TASK_COMPLETED_FAILED",
        # ) from e
# ============================================================================
# CLEANUP COMPLETION
# ============================================================================



async def update_cleanup_task_as_completed_v1(cleanup_id: int, stock_position: str, db_session: AsyncSession, commit: bool = False) -> None:
    """try:
        now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
        # 0.1 Verify clenaup task exists
     res = await db_session.execute(
            select(CleanupTask.cleanup_id)
            .where(CleanupTask.cleanup_id == cleanup_id)
            .where(CleanupTask.status == CleanupStatus.CLEANING)
            .limit(1)
        )
        result = res.scalar_one_or_none()
        if result is None:
            raise WorkflowError(error_message="Cleanup task not found", 
                                error=None, 
                                error_code="WORKFLOW_CLEANUP_TASK_NOT_FOUND", 
                                status_code=404)
    except Exception as e:
        raise DBError(
            error_message="Failed verifying cleanup task",
            error=e,
            error_code="DB_VERIFY_CLEANUP_TASK_FAILED",
        ) from e"""
    
    try:
        now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
        # 0.2 Get job_id from CleanupTask -> Queue
        res = await db_session.execute(
            select(Queue.job_id)
            .join(CleanupTask, CleanupTask.queue_id == Queue.queue_id)
            .where(CleanupTask.cleanup_id == cleanup_id)
            .limit(1)
        )
        job_id = res.scalar_one_or_none()
        if job_id is None:
            raise WorkflowError(error_message="CleanupTask or Queue not found", 
                                error=None, 
                                error_code="WORKFLOW_CLEANUP_TASK_OR_QUEUE_NOT_FOUND", 
                                status_code=404)
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting job id from cleanup task",
            error=e,
            error_code="DB_GET_JOB_ID_FROM_CLEANUP_TASK_FAILED",
        ) from e
    try:
        # 1. Update Cleanup task
        await db_session.execute(
            update(CleanupTask)
            .where(CleanupTask.cleanup_id == cleanup_id)
            .values(status=CleanupStatus.COMPLETED, 
                    finish=now, 
                    errors=None)
        )
        
        # 2. Free Robot Arm
        """await db_session.execute(
            update(Arm)
            .where(Arm.current_cleanup_id == cleanup_id)
            .values(status=ArmStatus.ONLINE,
                    current_cleanup_id=None,
                    last_activity=datetime.now(tz=LOCAL_TZ).replace(tzinfo=None))
        )"""
        
        # 3. Update Job if status is not "failed"
        res = await db_session.execute(
            select(Job.status)
            .where(Job.job_id == job_id)
            .limit(1)
        )
        job_status = res.scalar_one_or_none()
        if job_status in {
            JobStatus.FAILED,
            JobStatus.QUEUED,
            JobStatus.PRINTING,
            JobStatus.PENDING,
        }:
            # Scrap cleanup after a fail: leave a FAILED reprint (or terminal fail) alone.
            pass
        
        else:      
            await db_session.execute(
                update(Job)
                .where(Job.job_id == job_id)
                .values(status=JobStatus.STORED, 
                        stock_position=stock_position)
            )
            # 4. Update Queue
            await db_session.execute(
                update(Queue)
                .where(Queue.job_id == job_id)
                .values(status=QueueStatus.COMPLETED, 
                        position=None)
            )
        
        
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating cleanup task as completed",
            error=e,
            error_code="DB_UPDATE_CLEANUP_TASK_AS_COMPLETED_FAILED",
            status_code=500,
        ) from e
    

   
async def free_robot_arm_v1(cleanup_id: int, db_session: AsyncSession, commit: bool = False) -> None:
    try:
        
        await db_session.execute(
            update(Arm)
            .where(Arm.current_cleanup_id == cleanup_id)
            .values(status=ArmStatus.ONLINE,
                    current_cleanup_id=None,
                    last_activity=datetime.now(tz=LOCAL_TZ).replace(tzinfo=None))
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed freeing robot arm",
            error=e,
            status_code=500,	
            error_code="DB_FREE_ROBOT_ARM_FAILED",
        ) from e


async def update_cleanup_task_as_failed(cleanup_id: int, error_message: str, db_session: AsyncSession, commit: bool = False) -> None:   

    try:
        now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
        await db_session.execute(
            update(CleanupTask)
            .where(CleanupTask.cleanup_id == cleanup_id)
            .values(status=CleanupStatus.FAILED, 
                    finish=now, 
                    errors=error_message)
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating cleanup task as failed",
            error=e,
            error_code="DB_UPDATE_CLEANUP_TASK_AS_FAILED_FAILED",
        ) from e
# UNUSED: Never called.
# async def run_printer_completion_logic_v1(cleanup_id: int, db_session: AsyncSession) -> None:
#     # 0. Get printer_id from cleanup_id -> CleanupTask -> Queue
#     res = await db_session.execute(
#         select(Printer.printer_id)
#         .join(CleanupTask, Printer.printer_id == CleanupTask.printer_id)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#         .limit(1)
#     )
#     printer_id = res.scalar_one_or_none()
#     if printer_id is None:
#         raise HTTPException(status_code=404, detail="CleanupTask or Printer not found")
#
#     #


async def clear_printer_manual_unblock(printer_id: int, db_session: AsyncSession) -> None:
    """
    Admin unblock: clear error/cleanup block, re-enable queue. Used before resuming work
    (unlike free_printer_idle_status, which preserves non-cleanup error blocks).
    """
    try:
        await db_session.execute(
            update(Printer)
            .where(Printer.printer_id == printer_id)
            .values(
                status=PrinterStatus.ONLINE,
                blocked_reason=None,
                queue_enabled=True,
                requires_cleanup=False,
                end_queue=None,
            )
        )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed clearing printer manual unblock",
            error=e,
            error_code="DB_ERROR",
        ) from e


async def get_printing_queue_row_for_printer(printer_id: int, db_session: AsyncSession):
    """Next queue row stuck in PRINTING (e.g. send failed after job was marked printing)."""
    try:
        stmt = (
            select(Queue)
            .join(Job, Queue.job_id == Job.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status == QueueStatus.PRINTING)
            .where(Job.status == JobStatus.PRINTING)
            .order_by(Queue.estimated_start.asc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting printing queue row for printer",
            error=e,
            error_code="DB_ERROR",
        ) from e


async def free_printer_idle_status(printer_id: int, db_session: AsyncSession) -> None:
    try:
        # Do not overwrite an existing non-cleanup block reason.
        current_printer_stmt = select(Printer).where(Printer.printer_id == printer_id).limit(1)
        current_printer_res = await db_session.execute(current_printer_stmt)
        current_printer = current_printer_res.scalar_one_or_none()
        if current_printer is None:
            raise DBError(
                error_message="Printer not found",
                error=None,
                error_code="DB_PRINTER_NOT_FOUND",
                status_code=404,
            )

        already_error_blocked = (
            current_printer.status == PrinterStatus.BLOCKED
            and current_printer.blocked_reason not in (None, PrinterBlockedReason.CLEANUP)
        )

        await db_session.execute(
            update(Printer)
            .where(Printer.printer_id == printer_id)
            .values(status=current_printer.status if already_error_blocked else PrinterStatus.ONLINE,
                    blocked_reason=current_printer.blocked_reason if already_error_blocked else None,
                    requires_cleanup=False,
                    end_queue=None)
        )
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed freeing printer idle status",
            error=e,
            error_code="DB_ERROR",
        ) from e

# UNUSED: Only called from step3_cleanup_success which is commented out.
# async def update_cleanup_task_as_completed(cleanup_id: int, stock_position: str, db_session: AsyncSession) -> None:
#     # 0. Verify cleanup task exists
#     res = await db_session.execute(
#         select(CleanupTask.cleanup_id)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#         .where(CleanupTask.status == CleanupStatus.CLEANING)
#         .limit(1)
#     )
#     result = res.scalar_one_or_none()
#     if result is None:
#         raise HTTPException(status_code=404, detail="Cleanup task not found")
#
#     # 1. update cleanup task
#     await db_session.execute(
#         update(CleanupTask)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#         .values(status=CleanupStatus.COMPLETED,
#                 finish=datetime.now(tz=LOCAL_TZ).replace(tzinfo=None),
#                 errors=None)
#     )
#
#     # 2.0 Get job_id from CleanupTask -> Queue
#     res = await db_session.execute(
#         select(Queue.job_id)
#         .join(CleanupTask, CleanupTask.queue_id == Queue.queue_id)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#     )
#     job_id = res.scalar_one_or_none()
#     if job_id is None:
#         raise HTTPException(status_code=404, detail="CleanupTask or Queue not found")
#     # 2. Update job
#     await db_session.execute(
#         update(Job)
#         .where(Job.job_id == job_id)
#         .values(status=JobStatus.STORED,
#                 stock_position=stock_position)
#     )
#
#     # 3. Update Queue
#     await db_session.execute(
#         update(Queue)
#         .where(Queue.job_id == job_id)
#         .values(status=QueueStatus.COMPLETED, position=None)
#     )
#
#     await db_session.flush()
#
#     return True
#
#     # also update Job -> STORED, Queue -> COMPLETED etc (your existing logic)


# UNUSED: Only called from step3_cleanup_success which is commented out.
# async def free_cleanup_components(cleanup_id: int, db_session: AsyncSession) -> tuple[int, int | None]:
#     # 0.1 Get printer_id from CleanupTask
#     res_ct = await db_session.execute(
#         select(CleanupTask.printer_id).where(CleanupTask.cleanup_id == cleanup_id)
#     )
#     printer_id = res_ct.scalar_one_or_none()
#     if printer_id is None:
#         raise HTTPException(status_code=404, detail="CleanupTask not found")
#
#     # 0.2 Get localapi_id from printer_id
#     localapi_id = await get_localapi_id_from_printer_id(printer_id, db_session)
#     if localapi_id is None:
#         raise HTTPException(status_code=404, detail="LocalAPI not found for printer")
#
#     # 0.3 Get arm_id from LocalAPI (fallback to current cleanup)
#     res_arm = await db_session.execute(
#         select(Arm.arm_id).where(Arm.localapi_id == localapi_id)
#     )
#     arm_id = res_arm.scalar_one_or_none()
#     if arm_id is None:
#         res_arm = await db_session.execute(
#             select(Arm.arm_id).where(Arm.current_cleanup_id == cleanup_id)
#         )
#         arm_id = res_arm.scalar_one_or_none()
#     print(f"Arm id: {arm_id}")
#     # 1. Free printer
#     await db_session.execute(
#         update(Printer)
#         .where(Printer.printer_id == printer_id)
#         .values(
#             status=PrinterStatus.ONLINE,
#             blocked_reason=None,
#             requires_cleanup=False,
#         )
#     )
#
#     # 4. Free ARM
#     if arm_id is not None:
#         await db_session.execute(
#             update(Arm)
#             .where(Arm.arm_id == int(arm_id))
#             .values(current_cleanup_id=None,
#                     status=ArmStatus.ONLINE)
#         )
#     else:
#         print(f"No Arm found for cleanup_id={cleanup_id}; arm not freed")
#
#     await db_session.flush()
#     return True


# UNUSED: step3_cleanup_failed does its own updates inline.
# async def update_cleanup_task_failed_error_one(cleanup_id: int, error_code: int, error_message: str, db_session: AsyncSession, commit: bool = True) -> dict:
#     """
#     Mark cleanup as failed, update Job (STORED), Queue (FAILED).
#     Gets job_id from CleanupTask -> Queue.
#     """
#     now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
#     # 0. Get job_id from CleanupTask -> Queue
#     res = await db_session.execute(
#         select(Queue.job_id)
#         .join(CleanupTask, CleanupTask.queue_id == Queue.queue_id)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#     )
#     job_id = res.scalar_one_or_none()
#     if job_id is None:
#         return {"ok": False, "error": "CleanupTask or Queue not found"}
#
#     # 1. Update CleanupTask status to FAILED
#     await db_session.execute(
#         update(CleanupTask)
#         .where(CleanupTask.cleanup_id == cleanup_id)
#         .values(status=CleanupStatus.FAILED,
#                 finish=now,
#                 errors=error_message)
#     )
#
#
# UNUSED: step3_cleanup_failed does its own updates inline.
# async def update_cleanup_task_failed_error_two(cleanup_id: int, error_code: int, error_message: str, db_session: AsyncSession, commit: bool = True) -> dict:
#     """
#     Mark cleanup as failed, update Job (STORED), Queue (FAILED).
#     Gets job_id from CleanupTask -> Queue.
#     """
#     pass
#
# async def update_cleanup_task_failed_error_three(cleanup_id: int, error_code: int, error_message: str, db_session: AsyncSession, commit: bool = True) -> dict:
#     """
#     Mark cleanup as failed, update Job (STORED), Queue (FAILED).
#     Gets job_id from CleanupTask -> Queue.
#     """
#     pass


# --- Lookup helpers ---
async def get_printer_id_from_cleanup_id(cleanup_id: int, db_session: AsyncSession) -> int:
    try:
        stmt = select(Printer.printer_id).join(CleanupTask, Printer.printer_id == CleanupTask.printer_id).where(CleanupTask.cleanup_id == cleanup_id).limit(1)
        result = await db_session.execute(stmt)
        printer_id = result.scalar_one_or_none()
        if printer_id is None:
            raise DBError(
                error_message="Printer not found",
                error=None,
                error_code="DB_PRINTER_NOT_FOUND",
                status_code=404,
            )
        return printer_id
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting printer id from cleanup id",
            error=e,
            error_code="DB_GET_PRINTER_ID_FROM_CLEANUP_ID_FAILED",
            status_code=500,
        ) from e


async def get_active_cleanup_id_for_printer(printer_id: int, db_session: AsyncSession) -> Optional[int]:
    """Cleanup task still waiting on or assigned to the arm (queued / cleaning)."""
    try:
        stmt = (
            select(CleanupTask.cleanup_id)
            .where(CleanupTask.printer_id == printer_id)
            .where(CleanupTask.status.in_([CleanupStatus.QUEUED, CleanupStatus.CLEANING]))
            .order_by(CleanupTask.requested_at.desc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting active cleanup id for printer",
            error=e,
            error_code="DB_GET_ACTIVE_CLEANUP_FOR_PRINTER_FAILED",
            status_code=500,
        ) from e


async def get_printer_id_from_job_id(job_id: int, db_session: AsyncSession) -> int:
    try:
        stmt = select(Printer.printer_id).join(Queue, Printer.printer_id == Queue.printer_id).join(Job, Queue.job_id == Job.job_id).where(Job.job_id == job_id).limit(1)
        result = await db_session.execute(stmt)
        printer_id = result.scalar_one_or_none()
        if printer_id is None:
            raise DBError(
                error_message="Printer not found",
                error=None,
                error_code="DB_PRINTER_NOT_FOUND",
                status_code=404,
            )
        return printer_id
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting printer id from job id",
            error=e,
            error_code="DB_GET_PRINTER_ID_FROM_JOB_ID_FAILED",
            status_code=500,
        ) from e

# UNUSED (auto-commented): get_localapi_id_from_printer_id
# async def get_localapi_id_from_printer_id(printer_id: int, db_session: AsyncSession) -> Optional[int]:
    # """Get the localapi_id for a given printer_id. Returns None if not found."""
    # try:
        # stmt = (
            # select(LocalAPI.localapi_id)
            # .join(Raspberry, LocalAPI.localapi_id == Raspberry.localapi_id)
            # .join(OctoPrintAPI, Raspberry.raspberry_id == OctoPrintAPI.raspberry_id)
            # .join(Printer, OctoPrintAPI.octoprint_id == Printer.octoprint_id)
            # .where(Printer.printer_id == printer_id)
            # .limit(1)
        # )
        # result = await db_session.execute(stmt)
        # localapi_id = result.scalar_one_or_none()
        # if localapi_id is None:
            # raise DBError(
                # error_message="Localapi not found",
                # error=None,
                # error_code="DB_LOCALAPI_NOT_FOUND",
                # status_code=404,
            # )
        # return localapi_id
    # except SQLAlchemyError as e:
        # raise DBError(
            # error_message="Failed getting localapi id from printer id",
            # error=e,
            # error_code="DB_GET_LOCALAPI_ID_FROM_PRINTER_ID_FAILED",
            # status_code=500,
        # ) from e


# --- Metrics recalculation ---
async def recalculate_queue_metrics_for_printer(printer_id: int, db_session: AsyncSession, commit: bool = False) -> None:
    """
    Recalculate queue metrics after a job completed cleanup:
    1. position, estimated_start, estimated_finish for remaining queued rows
    2. printer end_queue = max estimated_finish
    3. filament spool estimated_filament_depletion_time
    """
    now = datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)
    try:
        
    # 1) Remaining queue rows
        stmt = (
            select(Queue)
            .join(Job, Queue.job_id == Job.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
            # Keep unconfirmed uploads in ordering so an earlier pending job
            # stays ahead of later jobs confirmed earlier.
            .where(Job.status.in_([JobStatus.PENDING, JobStatus.QUEUED, JobStatus.PRINTING]))
            .order_by(Queue.estimated_start.asc())
        )
        res = await db_session.execute(stmt)
        queue_rows = list(res.scalars().all())
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting queue rows for printer",
            error=e,
            error_code="DB_GET_QUEUE_ROWS_FOR_PRINTER_FAILED",
            status_code=500,
        ) from e

    max_finish = None

    if not queue_rows:
        try:
            await db_session.execute(
                update(Printer).where(Printer.printer_id == printer_id).values(end_queue=None)
            )
            await db_session.flush()
            return True
        except SQLAlchemyError as e:
            raise DBError(
                error_message="Failed updating printer end queue",
                error=e,
                error_code="DB_UPDATE_PRINTER_END_QUEUE_FAILED",
                status_code=500,
            ) from e
    else:
        baseline_time = now
        try:
            # IMPORTANT (SQLite): avoid UNIQUE(printer_id, position) collisions while renumbering.
            # We clear all positions first (NULLs don't conflict in UNIQUE constraints),
            # then assign new sequential positions in a second pass.
            await db_session.execute(
                update(Queue)
                .where(Queue.printer_id == printer_id)
                .where(Queue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
                .values(position=None)
            )
            await db_session.flush()

            for position, queue_row in enumerate(queue_rows, start=1):
                # If you want stricter correctness, don't "continue" silently.
                # Either compute duration from job estimated_print_time_s or raise.
                if queue_row.estimated_start is None or queue_row.estimated_finish is None:
                    raise HTTPException(status_code=400, detail=f"Estimated start or finish for queue id {queue_row.queue_id} is None")

                duration = queue_row.estimated_finish - queue_row.estimated_start
                new_start = baseline_time
                new_finish = new_start + duration

                # Update queue rows
                await db_session.execute(
                    update(Queue)
                    .where(Queue.queue_id == queue_row.queue_id)
                    .values(
                        position=position,
                        estimated_start=new_start,
                        estimated_finish=new_finish,
                    )
                )

                baseline_time = new_finish
                max_finish = new_finish

            await db_session.execute(
                update(Printer).where(Printer.printer_id == printer_id).values(end_queue=max_finish)
            )
            await db_session.flush()
        except SQLAlchemyError as e:
            raise DBError(
                error_message="Failed updating printer end queue",
                error=e,
                error_code="DB_UPDATE_PRINTER_END_QUEUE_FOR_FAILED",
                status_code=500,
            ) from e
    if commit:
        await db_session.commit()
    else:
        await db_session.flush()
    return True


async def recalculate_filament_metrics_for_printer(printer_id: int, db_session: AsyncSession) -> None:
    """
    Recalculate filament spool estimated_filament_depletion_time for the given printer.
    Walks queued jobs (matching spool type/color or "Any") in order, subtracts filament_grams,
    and sets depletion_time to the depletion job's estimated_start when remaining <= 0
    (falls back to estimated_finish if start is missing).
    """
    try:
        spool = await _get_spool_for_printer(printer_id, db_session)
    except WorkflowError as e:
        if e.error_code == "WORKFLOW_ERROR_NO_SPOOL_ROW_FOUND":
            raise WorkflowError(
                error_message="No spool found for printer",
                error=None,
                error_code="WORKFLOW_ERROR_NO_SPOOL_FOUND_FOR_PRINTER",
            ) from e
        raise

    rows = await _fetch_filament_depletion_rows(
        printer_id,
        db_session,
        spool,
        match_spool=True,
        allow_any=True,
        filter_job_status=True,
        order_by_position=False,
    )

    try:
        summary = _calculate_filament_depletion_summary(
            rows,
            float(spool.filament_grams or 0),
            safety_delta=None,
        )
        depletion_time = summary["depletion_time"]
    except Exception as e:
        raise WorkflowError(
            error_message="Failed recalculating filament metrics for printer",
            error=e,
            error_code="WORKFLOW_ERROR_FAILED_RECALCULATE_FILAMENT_METRICS_FOR_PRINTER",
        ) from e
        
    try:
        await db_session.execute(
            update(FilamentSpool)
            .where(FilamentSpool.filament_spool_id == spool.filament_spool_id)
            .values(estimated_filament_depletion_time=depletion_time)
        )
        await db_session.flush()
    except SQLAlchemyError as e:
        raise DBError(
            error_message = "Failed recalculating filament metrics for printer",
            error=e,
            error_code="DB_RECALCULATE_FILAMENT_METRICS_FOR_PRINTER_FAILED"
        ) from e

#
    
async def delete_file_and_folder(job_id: int, db_session: AsyncSession):
    #Get folder path from job id
    job_row = await get_job_row(job_id, db_session)
    file_row = await get_file_by_id(job_row.file_id, db_session)
    folder_path = os.path.join(UPLOAD_DIR, file_row.path)
    if folder_path and os.path.exists(folder_path):
        try:
            shutil.rmtree(folder_path)
        except Exception as e:
            err("UPLOAD JOB", "Failed to delete upload folder during cleanup", error=str(e))
            raise WorkflowError(
                error_message="Failed to delete upload folder during cleanup",
                error=e,
                error_code="WORKFLOW_ERROR_FAILED_DELETING_UPLOAD_FOLDER",
            ) from e

# --- Delete / lookup helpers ---
async def delete_job_file_queue_row(job_id: int, db_session: AsyncSession, commit: bool = False):
    # Delete in FK order: Queue (child of Job) → Job (child of File) → File
    # Get file_id before deleting Job (needed for File delete)
    try:
        job_result = await db_session.execute(select(Job.file_id).where(Job.job_id == job_id))
        file_id = job_result.scalar_one_or_none()
        await db_session.execute(delete(Queue).where(Queue.job_id == job_id))
        await db_session.execute(delete(Job).where(Job.job_id == job_id))
        if file_id is not None:
            await db_session.execute(delete(File).where(File.file_id == file_id))
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed deleting job file queue row",
            error=e,
            error_code="DB_DELETE_JOB_FILE_QUEUE_ROW_FAILED",
        ) from e

# --- Queue finalize ---
async def queue_job_finalize(job_id: int, db_session: AsyncSession, commit: bool = False):
    """
    Finalize job queue: get queue row, update queue and job to QUEUED, return queue/job/printer rows.
    Returns (queue_row, job_row, printer_row) or (None, None, None) on failure.
    """
    # 1. Get queue row from job id
    try:
        stmt = select(Queue).where(Queue.job_id == job_id).limit(1)
        result = await db_session.execute(stmt)
        queue_row = result.scalar_one_or_none()
        if queue_row is None:
            raise DBError(
                error_message="Queue row not found",
                error=None,
                error_code="DB_QUEUE_ROW_NOT_FOUND",
                status_code=404,
            )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting queue row",
            error=e,
            error_code="DB_GET_QUEUE_ROW_FAILED",
            status_code=500,
        ) from e

    # 2. Update queue status to QUEUED and linked job status to QUEUED
    try:
        await db_session.execute(
            update(Queue).where(Queue.queue_id == queue_row.queue_id).values(status=QueueStatus.QUEUED)
        )
        await db_session.execute(
            update(Job).where(Job.job_id == job_id).values(status=JobStatus.QUEUED, job_accepted_expires=None, job_accepted=True)
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating queue and job status",
            error=e,
            error_code="DB_UPDATE_QUEUE_AND_JOB_STATUS_FAILED",
            status_code=500,
        ) from e

    # 3. Get job row from job id
    try:
        stmt = select(Job).where(Job.job_id == job_id)
        result = await db_session.execute(stmt)
        job_row = result.scalar_one_or_none()
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        if job_row is None:
            raise DBError(
                error_message="Job row not found",
                error=None,
                error_code="DB_JOB_ROW_NOT_FOUND",
                status_code=404,
            )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting job row",
            error=e,
            error_code="DB_GET_JOB_ROW_FAILED",
            status_code=500,
        ) from e

    # 4. Get printer row from queue's printer_id
    try:
        stmt = select(Printer).where(Printer.printer_id == queue_row.printer_id)
        result = await db_session.execute(stmt)
        printer_row = result.scalar_one_or_none()
        if printer_row is None:
            raise DBError(
                error_message="Printer row not found",
                error=None,
                error_code="DB_PRINTER_ROW_NOT_FOUND",
                status_code=404,
            ) from e
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting printer row",
            error=e,
            error_code="DB_GET_PRINTER_ROW_FAILED",
            status_code=500,
        ) from e
    return queue_row, job_row, printer_row

async def update_job_event_start(job_id: int, db_session: AsyncSession, commit: bool = True):
    try:
        await db_session.execute(update(Job
                        ).where(Job.job_id == job_id
                            ).values(status=JobStatus.PRINTING))
        await db_session.execute(update(Queue
                        ).where(Queue.job_id == job_id
                            ).values(status=QueueStatus.PRINTING))
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed updating job event start",
            error=e,
            error_code="DB_UPDATE_JOB_EVENT_START_FAILED",
        ) from e
     
   
        
async def block_whole_localapi_on_arm_is_offline(arm_id: int, localapi_id: int, blocked_reason: str, db_session: AsyncSession, commit: bool = True):
    # Block the LocalAPI,  
    try:
        await db_session.execute(update(Arm).where(Arm.arm_id == arm_id
                                    ).values(status=ArmStatus.BLOCKED))
        # Block all printers from the LocalAPI -> Raspberry -> OctoPrint -> Printer
        octoprint_ids_stmt = (
            select(OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(Raspberry.localapi_id == localapi_id)
        )
        await db_session.execute(
            update(Printer)
            .where(Printer.octoprint_id.in_(octoprint_ids_stmt))
            .values(
                status=PrinterStatus.BLOCKED,
                blocked_reason=blocked_reason,
                queue_enabled=False,
            )
        )
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed blocking whole localapi on arm is offline",
            error=e,
            error_code="DB_BLOCK_WHOLE_LOCALAPI_ON_ARM_IS_OFFLINE_FAILED",
        ) from e

async def block_printer_on_error(printer_id: int, blocked_reason: PrinterBlockedReason, db_session: AsyncSession, commit: bool = True):
    try:
        await db_session.execute(update(Printer
                    ).where(Printer.printer_id == printer_id
                        ).values(status=PrinterStatus.BLOCKED,
                                 blocked_reason=blocked_reason,
                                 queue_enabled=False))
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed blocking printer on error",
            error=e,
            error_code="DB_BLOCK_PRINTER_ON_ERROR_FAILED",
        ) from e
     

async def is_printer_error_blocked(printer_id: int, db_session: AsyncSession) -> bool:
    # Verifies if printer is not in status BLOCKED and blocked_reason different from CLEANUP
    
    try:
        stmt = select(Printer).where(Printer.printer_id == printer_id).limit(1)
        result = await db_session.execute(stmt)
        printer_row = result.scalar_one_or_none()
        if printer_row is None:
            raise DBError(
                error_message="Printer row not found",
                error=None,
                error_code="DB_PRINTER_ROW_NOT_FOUND",
                status_code=404,
            ) from e
        
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed verifying printer not in blocked status",
            error=e,
            error_code="DB_VERIFY_PRINTER_NOT_IN_BLOCKED_STATUS_FAILED",
            status_code=500,
        ) from e

    try:
        if printer_row.status == PrinterStatus.BLOCKED:
            if printer_row.blocked_reason in [
                PrinterBlockedReason.CLEANUP_ERROR_1,
                PrinterBlockedReason.CLEANUP_ERROR_2,
                PrinterBlockedReason.FILAMENT_CHECK_ERROR,
                PrinterBlockedReason.STATUS_CHECK_ERROR,
                PrinterBlockedReason.OFFLINE,
                PrinterBlockedReason.ARM_FAILURE,
                PrinterBlockedReason.SEND_JOB_ERROR,
            ]:
                return True, printer_row.blocked_reason
            if printer_row.blocked_reason in [
                PrinterBlockedReason.CLEANUP,
            ]:
                return False, printer_row.blocked_reason
            return False, printer_row.blocked_reason
        elif printer_row.status == PrinterStatus.OFFLINE:
            return True, None
        elif printer_row.status in (PrinterStatus.ONLINE, PrinterStatus.PRINTING, PrinterStatus.CLEANING, PrinterStatus.PREPARING):
            return False, None
        
        else:
            return True, None
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed verifying printer not in blocked status",
            error=e,
            error_code="DB_VERIFY_PRINTER_NOT_IN_BLOCKED_STATUS_FAILED",
            status_code=500,
        ) from e
        
        
async def is_arm_error_blocked(arm_id: int, db_session: AsyncSession) -> bool:
    try:
        arm_row = await Com_DB_fnct.get_arm_row_by_id(arm_id, db_session)
        if arm_row is None:
            raise WorkflowError(
                error_message="Arm not found",
                error=None,
                error_code="WORKFLOW_ARM_NOT_FOUND",
                status_code=404,
            )
        if arm_row.status in [ArmStatus.BLOCKED, ArmStatus.OFFLINE]:
            return True
        else:
            return False
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed verifying arm not in blocked status",
            error=e,
            error_code="DB_VERIFY_ARM_NOT_IN_BLOCKED_STATUS_FAILED",    
            status_code=500,
        ) from e

async def unblock_localapi_components(arm_id: int, localapi_id: int, db_session: AsyncSession, commit: bool = True):
    try:
        # Unblock arm
        await db_session.execute(update(Arm).where(Arm.arm_id == arm_id).values(status=ArmStatus.IDLE))
        
        # Unblock printers associated with the arm's localapi
        octoprint_ids_stmt = (
            select(OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(Raspberry.localapi_id == localapi_id)
        )
        
        # Only unblock printers that were blocked specifically because of CLEANUP_ERROR or similar issues
        await db_session.execute(
            update(Printer)
            .where(Printer.octoprint_id.in_(octoprint_ids_stmt))
            .where(Printer.status == PrinterStatus.BLOCKED)
            .values(
                status=PrinterStatus.ONLINE,
                blocked_reason=None,
                queue_enabled=True,
            )
        )
        
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to unblock localapi components",
            error=e,
            error_code="DB_UNBLOCK_LOCALAPI_COMPONENTS_FAILED",
        ) from e

async def get_highest_priority_pending_cleanup_task(arm_id: int, db_session: AsyncSession):
    try:
        # Find the oldest pending or failed cleanup task for this arm
        stmt = (
            select(CleanupTask)
            .where(
                CleanupTask.arm_id == arm_id,
                CleanupTask.status.in_([CleanupStatus.PENDING, CleanupStatus.FAILED])
            )
            .order_by(CleanupTask.created_at.asc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        return result.scalar_one_or_none()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get pending cleanup task",
            error=e,
            error_code="DB_GET_PENDING_CLEANUP_TASK_FAILED",
        ) from e


async def get_job_queue_status_from_cleanup_id(
    cleanup_id: int, db_session: AsyncSession
) -> Dict[str, Optional[str]]:
    """
    Return the job_status and queue_status of the last completed-or-failed queue
    entry for the printer linked to the given cleanup task.

    Returns {"job_status": str|None, "queue_status": str|None}.
    """
    try:
        printer_id = await get_printer_id_from_cleanup_id(cleanup_id, db_session)

        stmt = (
            select(Queue.status, Job.status)
            .join(Job, Queue.job_id == Job.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status.in_([QueueStatus.COMPLETED, QueueStatus.FAILED]))
            .order_by(Queue.queue_id.desc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            return {"job_status": None, "queue_status": None}
        return {"job_status": row[1], "queue_status": row[0]}
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get jobs status from cleanup id",
            error=e,
            error_code="DB_GET_JOBS_STATUS_FROM_CLEANUP_ID_FAILED",
        ) from e