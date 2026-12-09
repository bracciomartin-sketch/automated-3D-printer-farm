# COMMON LIBS
from math import e
from common.backend_common.custom_exceptions import DBError, WorkflowError
from common.backend_common.tables import QueueStatus, OctoPrintAPI, Raspberry, LocalAPI, PrinterModel, Printer, User, Job, Queue, FilamentType, FilamentColor, FilamentSpool, PrinterStatus, OctoPrintAPIStatus, File, Arm, ArmStatus, CleanupTask, JobStatus
import common.backend_common.database_functions as Com_DB_fnct
from common.backend_common.tables import FilamentSpoolStatus
# APP LIBS
from config import LOCAL_TZ, DATABASE_URL_ASYNC, UPLOAD_DIR
import utils.auth as auth
from models.web import GlobalDashboardLocalAPI, PrinterDashboard, QueueManagerData

# PIP LIBS
from fastapi.encoders import jsonable_encoder
from fastapi import Depends, status
from sqlalchemy import create_engine, and_, or_, outerjoin, func
from sqlalchemy.orm import sessionmaker, selectinload,contains_eager, load_only, joinedload
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.future import select
from sqlalchemy import update, insert, delete
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from typing import List, Optional, Dict, Any, Tuple
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import json
import os


# ============================================================================
# AUTH FUNCTIONS
# ============================================================================

async def register_user(newuser:User,db_session:AsyncSession, commit: bool = False):
    user_existing = await Com_DB_fnct.get_user_by_email(newuser.email, db_session)
    if user_existing :
        raise WorkflowError(error_message="User already exists", 
                            error_code="DB_USER_ALREADY_EXISTS",
                            status_code=409)
    try: 
        newuser.hashed_password = auth.hash_password(newuser.hashed_password)    
        db_session.add(newuser)   
    except Exception as e:
        raise WorkflowError(error_message="Failed to hash password", 
                            error_code="DB_FAILED_TO_HASH_PASSWORD", 
                            status_code=500,
                            error=e)
    
    if commit:
        await db_session.commit()
    else:
        await db_session.flush()
    await db_session.refresh(newuser)
    return newuser

async def delete_user_row(user_id: int, db_session: AsyncSession, commit: bool = False):
    try:
        await db_session.execute(delete(User).where(User.user_id == user_id).limit(1))
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(error_message="Failed to delete user row", 
                      error=e, 
                      error_code="DB_DELETE_USER_ROW_FAILED",
                      status_code=500) from e







# ============================================================================

# ============================================================================
# START PRINTING FUNCTIONS
# ============================================================================

async def get_available_filament_options(db_session: AsyncSession, trace_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Build all available filament type/color combinations from active printers that
    currently have a mounted filament spool.
    Includes printers that are blocked with reason "cleanup" (waiting for robot arm)
    so users can still pick them and jobs can be queued.
    Excludes printers whose LocalAPI has a robot arm with status offline or blocked.
    """
    # LocalAPIs whose robot arm is offline or blocked - printers under these are not available for selection
    try:
        localapi_excluded = select(Arm.localapi_id).where(
            Arm.localapi_id.isnot(None),
            Arm.status.in_([ArmStatus.OFFLINE, ArmStatus.BLOCKED]),
        )
        stmt = (
            select(
                FilamentType.filament_type_id,
                FilamentType.name,
                FilamentColor.filament_color_id,
                FilamentColor.name,
            )
            .join(FilamentSpool, FilamentSpool.filament_type_id == FilamentType.filament_type_id)
            .join(FilamentColor, FilamentSpool.filament_color_id == FilamentColor.filament_color_id)
            .join(OctoPrintAPI, OctoPrintAPI.octoprint_id == FilamentSpool.octoprint_id)
            .join(Printer, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(
                Printer.queue_enabled == True,
                or_(
                    Printer.status.in_(["printing", "online", "cleaning", "preparing"]),
                    and_(Printer.status == PrinterStatus.BLOCKED, Printer.blocked_reason == "cleanup"),
                ),
                Raspberry.localapi_id.notin_(localapi_excluded),
                FilamentSpool.filament_spool_id.isnot(None),
                FilamentSpool.filament_grams > 0,
            )
            .distinct()
            .order_by(FilamentType.name, FilamentColor.name)
        )
        result = await db_session.execute(stmt)
        rows = result.all()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get available filament options",
            error=e,
            error_code="DB_GET_AVAILABLE_FILAMENT_OPTIONS_FAILED",
            status_code=500,
        ) from e
        
        
    try:
        type_to_colors: Dict[str, set[str]] = {}
        color_to_types: Dict[str, set[str]] = {}
        type_name_to_id: Dict[str, int] = {}
        color_name_to_id: Dict[str, int] = {}
        pairs: list[dict[str, Any]] = []

        for filament_type_id, filament_type_name, filament_color_id, filament_color_name in rows:
            if not filament_type_name or not filament_color_name:
                continue
            type_to_colors.setdefault(filament_type_name, set()).add(filament_color_name)
            color_to_types.setdefault(filament_color_name, set()).add(filament_type_name)
            type_name_to_id[filament_type_name] = int(filament_type_id)
            color_name_to_id[filament_color_name] = int(filament_color_id)
            pairs.append(
                {
                    "type": filament_type_name,
                    "color": filament_color_name,
                    "type_id": int(filament_type_id),
                    "color_id": int(filament_color_id),
                }
            )

        types = sorted(type_to_colors.keys())
        colors = sorted(color_to_types.keys())
        return {
            "types": types,
            "colors": colors,
            "type_to_colors": {k: sorted(v) for k, v in type_to_colors.items()},
            "color_to_types": {k: sorted(v) for k, v in color_to_types.items()},
            "type_name_to_id": type_name_to_id,
            "color_name_to_id": color_name_to_id,
            "pairs": pairs,
        }
    except Exception as e:
        raise WorkflowError(error_message="Failed to get available filament options",
                            error_code="DB_GET_AVAILABLE_FILAMENT_OPTIONS_FAILED",
                            status_code=500,
                            error=e) from e

async def get_printers_with_filament_for_display(db_session: AsyncSession) -> List[Dict[str, Any]]:
    # OK
    """
    Get all printers with their model name, filament type and color for display on start_printing page.
    Returns list of dicts: printer_name, model_name, filament_type_name, filament_color_name.
    Uses the same printer/spool availability rules as get_available_filament_options (active status,
    mounted spool with filament, arm not offline/blocked on LocalAPI).
    """
    # LocalAPIs whose robot arm is offline or blocked - printers under these are not available for selection
    try: 
        localapi_excluded = select(Arm.localapi_id).where(
            Arm.localapi_id.isnot(None),
            Arm.status.in_([ArmStatus.OFFLINE, ArmStatus.BLOCKED]),
        )
        query = (
            select(
                Printer.name.label("printer_name"),
                PrinterModel.name.label("model_name"),
                FilamentType.name.label("filament_type_name"),
                FilamentColor.name.label("filament_color_name"),
            )
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .join(FilamentSpool, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(FilamentType, FilamentSpool.filament_type_id == FilamentType.filament_type_id)
            .join(FilamentColor, FilamentSpool.filament_color_id == FilamentColor.filament_color_id)
            .outerjoin(PrinterModel, Printer.printer_model_id == PrinterModel.printer_model_id)
            .where(
                Printer.queue_enabled == True,
                or_(
                    Printer.status.in_(["printing", "online", "cleaning", "preparing"]),
                    and_(Printer.status == PrinterStatus.BLOCKED, Printer.blocked_reason == "cleanup"),
                ),
                Raspberry.localapi_id.notin_(localapi_excluded),
                FilamentSpool.filament_spool_id.isnot(None),
                FilamentSpool.filament_grams > 0,
            )
            .order_by(Printer.name)
        )
        result = await db_session.execute(query)
        rows = result.mappings().all()
        return [
            {
                "printer_name": r["printer_name"] or "—",
                "model_name": r["model_name"] or "—",
                "filament_type_name": r["filament_type_name"] or "—",
                "filament_color_name": r["filament_color_name"] or "—",
            }
            for r in rows
        ]
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get printers with filament for display",
            error=e,
            error_code="DB_GET_PRINTERS_WITH_FILAMENT_FOR_DISPLAY_FAILED",
            status_code=500,
        ) from e
        
async def get_confirm_job_display_data(
    job_id: int,
    db_session: AsyncSession,
    *,
    fallback_user_id: Optional[int] = None,
    fallback_email: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Get display data for the confirm job result (after user accepts).
    Missing labels (user, printer model, filament) are left as None so a
    successful queue confirmation can still render.
    """
    empty = {
        "user_email": fallback_email,
        "printer_model_name": None,
        "filament_type_name": None,
        "filament_color_name": None,
        "job_type": None,
        "deadline_at": None,
        "requested_deadline_at": None,
    }
    try:
        stmt = (
            select(Job)
            .options(joinedload(Job.user), joinedload(Job.queue))
            .where(Job.job_id == job_id)
            .limit(1)
        )
        job_row = (await db_session.execute(stmt)).unique().scalar_one_or_none()
    except SQLAlchemyError:
        return empty
    if job_row is None:
        return empty

    queue_row = job_row.queue
    if queue_row is None:
        queue_row = (
            await db_session.execute(select(Queue).where(Queue.job_id == job_id).limit(1))
        ).scalar_one_or_none()

    user_email = getattr(job_row.user, "email", None) if job_row.user is not None else None
    if not user_email:
        user_ids = []
        if job_row.user_id is not None:
            user_ids.append(job_row.user_id)
        if fallback_user_id is not None and fallback_user_id not in user_ids:
            user_ids.append(fallback_user_id)
        for uid in user_ids:
            user_email = (
                await db_session.execute(select(User.email).where(User.user_id == uid).limit(1))
            ).scalar_one_or_none()
            if user_email:
                break
    if not user_email:
        user_email = fallback_email

    printer_model_name = None
    filament_type_name = None
    filament_color_name = None
    if queue_row is not None:
        printer_model_name = (
            await db_session.execute(
                select(PrinterModel.name)
                .select_from(Printer)
                .outerjoin(PrinterModel, Printer.printer_model_id == PrinterModel.printer_model_id)
                .where(Printer.printer_id == queue_row.printer_id)
            )
        ).scalar_one_or_none()

    if job_row.filament_type_id is not None:
        filament_type_name = (
            await db_session.execute(
                select(FilamentType.name).where(
                    FilamentType.filament_type_id == job_row.filament_type_id
                )
            )
        ).scalar_one_or_none()
    if job_row.filament_color_id is not None:
        filament_color_name = (
            await db_session.execute(
                select(FilamentColor.name).where(
                    FilamentColor.filament_color_id == job_row.filament_color_id
                )
            )
        ).scalar_one_or_none()
    if (not filament_type_name or not filament_color_name) and queue_row is not None:
        try:
            spool = await Com_DB_fnct.get_filament_type_and_color_by_printer_id(
                queue_row.printer_id, db_session
            )
        except Exception:
            spool = None
        if spool:
            filament_type_name = filament_type_name or spool.get("filament_type_name")
            filament_color_name = filament_color_name or spool.get("filament_color_name")

    return {
        "user_email": user_email,
        "printer_model_name": printer_model_name,
        "filament_type_name": filament_type_name,
        "filament_color_name": filament_color_name,
        "job_type": getattr(job_row, "job_type", None),
        "deadline_at": getattr(job_row, "deadline_at", None),
        "requested_deadline_at": getattr(job_row, "requested_deadline_at", None),
    }


def _gcode_name_from_stl_filename(stl_filename: str) -> str:
    lower = (stl_filename or "").lower()
    if lower.endswith(".stl"):
        return stl_filename[:-4] + ".gcode"
    return stl_filename + ".gcode"


async def _get_job_owner_file_path(
    job_id: int,
    user_id: int,
    db_session: AsyncSession,
    kind: str,
) -> Optional[tuple[str, str]]:
    """
    If the job belongs to user_id and the file exists on disk, return (absolute_path, filename).
    kind is "stl" or "gcode".
    """
    stmt = select(Job).where(Job.job_id == job_id).limit(1)
    result = await db_session.execute(stmt)
    job_row = result.scalar_one_or_none()
    if job_row is None or job_row.user_id != user_id:
        return None
    if job_row.file_id is None:
        return None
    try:
        file_row = await Com_DB_fnct.get_file_by_id(job_row.file_id, db_session)
    except DBError:
        return None
    if file_row is None or not file_row.filename or not file_row.path:
        return None
    filename = (
        _gcode_name_from_stl_filename(file_row.filename)
        if kind == "gcode"
        else file_row.filename
    )
    base = UPLOAD_DIR if isinstance(UPLOAD_DIR, str) else str(UPLOAD_DIR)
    full_path = os.path.join(base, file_row.path, filename)
    if not os.path.isfile(full_path):
        return None
    return full_path, filename


async def get_job_gcode_path_for_owner(
    job_id: int,
    user_id: int,
    db_session: AsyncSession,
) -> Optional[tuple[str, str]]:
    """
    If the job belongs to user_id and the sliced .gcode exists on disk, return (absolute_path, download_filename).
    Otherwise return None.
    """
    return await _get_job_owner_file_path(job_id, user_id, db_session, "gcode")


async def get_job_stl_path_for_owner(
    job_id: int,
    user_id: int,
    db_session: AsyncSession,
) -> Optional[tuple[str, str]]:
    """If the job belongs to user_id and the STL exists on disk, return (absolute_path, filename)."""
    return await _get_job_owner_file_path(job_id, user_id, db_session, "stl")


async def create_new_file_row(file_data: dict, db_session: AsyncSession) -> int:
    #OK
    try:
        stmt = (
            insert(File)
            .values(
                filename=file_data["filename"],
                path=file_data["path"],
                size_bytes=file_data["size_bytes"],
                uploaded_at=datetime.now(tz=LOCAL_TZ).replace(tzinfo=None),
            )
            .returning(File)
        )
        result = await db_session.execute(stmt)
        file_row = result.scalar_one_or_none()
        if file_row is None:
            raise DBError(
                error_message="Failed creating file row",
                error=None,
                error_code="DB_CREATE_NEW_FILE_ROW_FAILED",
                status_code=500,
            )
        return file_row
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed creating file row",
            error=e,
            error_code="DB_CREATE_NEW_FILE_ROW_FAILED",
            status_code=500,
        ) from e
        
async def delete_file_row(file_id:int,db_session: AsyncSession):
    try:
        result = await db_session.execute(
            select(File)
            .where(File.file_id == file_id)
        )
        file = result.scalar_one_or_none()
        if not file:
            return False
        await db_session.delete(file)
        await db_session.commit()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed deleting file row",
            error=e,
            error_code="DB_DELETE_FILE_ROW_FAILED",
            status_code=500,
        ) from e
        
# ============================================================================
# GLOBAL DASHBOARD
# ============================================================================
async def get_global_dashboard_web_data_v2(db_session: AsyncSession)-> List[GlobalDashboardLocalAPI]:

    query = (
        select(LocalAPI)
        .options(
            # Only pull these LocalAPI columns
            load_only(
                LocalAPI.localapi_id,
                LocalAPI.ip,
                LocalAPI.port,
                LocalAPI.name,
                LocalAPI.status,
                LocalAPI.last_activity,             
            ),
            # Eager-load arms (robot) for each LocalAPI
            selectinload(LocalAPI.arms)
            .options(
                selectinload(Arm.current_cleanup)
                .options(selectinload(CleanupTask.printer).options(load_only(Printer.printer_id, Printer.name))),
            ),
            # Eager-load printers for each LocalAPI
            selectinload(LocalAPI.raspberries)
            .options(
                # Only pull these Printer columns
                load_only(
                    Raspberry.raspberry_id,
                    Raspberry.name,
                    Raspberry.ip,
                    Raspberry.status,
                    Raspberry.last_activity,
                ),
                # Eager-load the current Job for each Printer
                selectinload(Raspberry.octoprints)
                .options(
                    load_only(
                        OctoPrintAPI.octoprint_id,   
                        OctoPrintAPI.name,           
                        OctoPrintAPI.port,
                        OctoPrintAPI.status,
                        OctoPrintAPI.last_activity,
                        OctoPrintAPI.errors,
                    ),
                    # Eager-load the Filament type data
                    selectinload(OctoPrintAPI.printer)
                    .options(
                        load_only(
                            Printer.printer_id,
                            Printer.name,
                            Printer.serial_port,
                            Printer.baudrate,
                            Printer.status,
                            Printer.blocked_reason,
                            Printer.queue_enabled,
                            Printer.last_activity,
                            Printer.position,
                            Printer.bed_temperature_c,
                            Printer.extruder_temperature_c,
                        ),
                        selectinload(Printer.model)
                        .options(
                            load_only(
                                PrinterModel.printer_model_id,
                                PrinterModel.name,
                            )
                        ),
                        # ✅ LOAD ALL QUEUES
                        selectinload(Printer.queues)
                        .options(
                            load_only(
                                Queue.queue_id,
                                Queue.status,
                                Queue.percentage_done,
                                Queue.print_time_left,
                            ),
                            selectinload(Queue.job),
                        ),
                        selectinload(Printer.current_queue_entry)
                            .options(
                                load_only(
                                    Queue.queue_id,
                                    Queue.status,
                                    Queue.percentage_done,
                                    Queue.print_time_left,
                                    Queue.print_time,
                                ),
                                selectinload(Queue.job).options(
                                    selectinload(Job.file),
                                ),
                            ),
                        selectinload(Printer.cleanup_tasks)
                            .options(load_only(CleanupTask.cleanup_id, CleanupTask.status)),
                    ),
                    selectinload(OctoPrintAPI.spool).options(
                        load_only(
                            FilamentSpool.filament_spool_id,
                            FilamentSpool.filament_type_id,
                            FilamentSpool.filament_color_id,
                            FilamentSpool.filament_grams,
                            FilamentSpool.plugin_actif,
                            FilamentSpool.estimated_filament_depletion_time,
                        ),
                        selectinload(FilamentSpool.filament_type).options(
                            load_only(
                                FilamentType.filament_type_id,
                                FilamentType.name,
                                FilamentType.extruder_temperature,
                                FilamentType.bed_temperature,
                            )
                        ),
                        selectinload(FilamentSpool.filament_color).options(
                            load_only(
                                FilamentColor.filament_color_id,
                                FilamentColor.name,
                            )
                        ),
                    ),
            ),
                # Eager-load the Filament for each Printer
                
            ),
        )
    )
    # Execute and materialize LocalAPI instances
    result = await db_session.execute(query)
    items = result.scalars().unique().all()
    # print the items data of the db response
    if not items:
        return None
    return items


def _global_dashboard_orm_to_json(items: List[LocalAPI]) -> List[Dict[str, Any]]:
    """
    Convert ORM objects to JSON-safe dicts, avoiding circular refs that cause RecursionError.
    """
    def _dt(v):
        if v is None:
            return None
        if hasattr(v, "isoformat"):
            return v.isoformat()
        return v

    out = []
    for la in items or []:
        arms_list = []
        for arm in (la.arms or []):
            cleanup = arm.current_cleanup
            cleanup_dict = None
            if cleanup:
                p = cleanup.printer
                cleanup_dict = {
                    "cleanup_id": getattr(cleanup, "cleanup_id", None),
                    "status": getattr(cleanup, "status", None),
                    "printer": {"printer_id": p.printer_id, "name": p.name} if p else None,
                }
            arms_list.append({
                "arm_id": getattr(arm, "arm_id", None),
                "status": getattr(arm, "status", None),
                "current_cleanup": cleanup_dict,
            })

        raspberries_list = []
        for r in (la.raspberries or []):
            octoprints_list = []
            for o in (r.octoprints or []):
                pr = o.printer
                if not pr:
                    continue
                queues_list = []
                for q in (pr.queues or []):
                    queues_list.append({
                        "queue_id": getattr(q, "queue_id", None),
                        "status": getattr(q, "status", None),
                        "percentage_done": getattr(q, "percentage_done", None),
                        "print_time_left": getattr(q, "print_time_left", None),
                    })
                model_dict = None
                if pr.model:
                    model_dict = {"printer_model_id": pr.model.printer_model_id, "name": pr.model.name}
                cleanup_tasks_list = []
                for ct in (pr.cleanup_tasks or []):
                    cleanup_tasks_list.append({"cleanup_id": getattr(ct, "cleanup_id", None), "status": getattr(ct, "status", None)})
                cq = getattr(pr, "current_queue_entry", None)
                cq_dict = None
                if cq:
                    job_fn = None
                    j = getattr(cq, "job", None)
                    if j:
                        f = getattr(j, "file", None)
                        if f:
                            job_fn = getattr(f, "filename", None)
                    cq_dict = {
                        "queue_id": getattr(cq, "queue_id", None),
                        "status": getattr(cq, "status", None),
                        "percentage_done": getattr(cq, "percentage_done", None),
                        "print_time_left": getattr(cq, "print_time_left", None),
                        "print_time": getattr(cq, "print_time", None),
                        "job_filename": job_fn,
                    }
                printer_dict = {
                    "printer_id": pr.printer_id,
                    "name": pr.name,
                    "status": getattr(pr, "status", None),
                    "blocked_reason": getattr(pr, "blocked_reason", None),
                    "queue_enabled": bool(getattr(pr, "queue_enabled", True)),
                    "position": getattr(pr, "position", None),
                    "model": model_dict,
                    "queues": queues_list,
                    "cleanup_tasks": cleanup_tasks_list,
                    "current_queue_entry": cq_dict,
                }
                spool_dict = None
                if o.spool:
                    spool_dict = {
                        "filament_spool_id": getattr(o.spool, "filament_spool_id", None),
                        "filament_grams": getattr(o.spool, "filament_grams", None),
                        "estimated_filament_depletion_time": _dt(getattr(o.spool, "estimated_filament_depletion_time", None)),
                        "filament_color": {"filament_color_id": o.spool.filament_color.filament_color_id, "name": o.spool.filament_color.name} if o.spool.filament_color else None,
                        "filament_type": {"filament_type_id": o.spool.filament_type.filament_type_id, "name": o.spool.filament_type.name} if o.spool.filament_type else None,
                    }
                octoprints_list.append({
                    "octoprint_id": o.octoprint_id,
                    "name": getattr(o, "name", None),
                    "port": getattr(o, "port", None),
                    "status": getattr(o, "status", None),
                    "printer": printer_dict,
                    "spool": spool_dict,
                })
            raspberries_list.append({
                "raspberry_id": r.raspberry_id,
                "name": getattr(r, "name", None),
                "ip": getattr(r, "ip", None),
                "status": getattr(r, "status", None),
                "last_activity": _dt(getattr(r, "last_activity", None)),
                "octoprints": octoprints_list,
            })
        out.append({
            "localapi_id": la.localapi_id,
            "ip": getattr(la, "ip", None),
            "port": getattr(la, "port", None),
            "name": getattr(la, "name", None),
            "status": getattr(la, "status", None),
            "last_activity": _dt(getattr(la, "last_activity", None)),
            "arms": arms_list,
            "raspberries": raspberries_list,
        })
    return out
        
        
        
async def get_printer_dashboard_web_data_v1(
    octoprint_id: int, printer_id: int, db_session: AsyncSession, trace_id: Optional[str] = None
):
    """
    Same as get_printer_dashboard_web_data but with queue_groups split into:
    - pending_queued: PENDING and QUEUED queues
    - finished: FAILED and COMPLETED queues
    """
    try:
        query = (
            select(OctoPrintAPI)
            .options(
                load_only(
                    OctoPrintAPI.ip,
                    OctoPrintAPI.port,
                    OctoPrintAPI.status,
                    OctoPrintAPI.last_activity,
                    OctoPrintAPI.errors,
                    OctoPrintAPI.octoprint_id,
                    OctoPrintAPI.raspberry_id,
                    OctoPrintAPI.port,
                ),
                selectinload(OctoPrintAPI.printer)
                .options(
                    load_only(
                        Printer.printer_id,
                        Printer.name,
                        Printer.serial_port,
                        Printer.baudrate,
                        Printer.status,
                        Printer.blocked_reason,
                        Printer.last_activity,
                        Printer.position,
                        Printer.bed_temperature_c,
                        Printer.extruder_temperature_c,
                        Printer.queue_enabled,
                    ),
                    selectinload(Printer.model).options(
                        load_only(
                            PrinterModel.printer_model_id,
                            PrinterModel.name,
                        )
                    ),
                    selectinload(Printer.queues).options(
                        load_only(
                            Queue.queue_id,
                            Queue.status,
                            Queue.estimated_start,
                            Queue.estimated_finish,
                            Queue.print_time,
                            Queue.position,
                            Queue.real_start,
                            Queue.real_finish,
                        ),
                        selectinload(Queue.job).options(selectinload(Job.file)),
                        selectinload(Queue.cleanup_tasks).options(
                            load_only(CleanupTask.cleanup_id, CleanupTask.status),
                        ),
                    ),
                    selectinload(Printer.current_queue_entry).options(
                        load_only(
                            Queue.queue_id,
                            Queue.status,
                            Queue.percentage_done,
                            Queue.print_time_left,
                            Queue.print_time,
                        ),
                        selectinload(Queue.job).options(
                            selectinload(Job.file),
                            selectinload(Job.user).options(load_only(User.email)),
                        ),
                    ),
                ),
                selectinload(OctoPrintAPI.spool).options(
                    load_only(
                        FilamentSpool.filament_spool_id,
                        FilamentSpool.filament_type_id,
                        FilamentSpool.filament_color_id,
                        FilamentSpool.filament_grams,
                        FilamentSpool.plugin_actif,
                    ),
                    selectinload(FilamentSpool.filament_type).options(
                        load_only(
                            FilamentType.filament_type_id,
                            FilamentType.name,
                            FilamentType.extruder_temperature,
                            FilamentType.bed_temperature,
                        )
                    ),
                    selectinload(FilamentSpool.filament_color).options(
                        load_only(
                            FilamentColor.filament_color_id,
                            FilamentColor.name,
                        )
                    ),
                ),
            )
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
        )
        result = await db_session.execute(query)
        items = result.scalar_one_or_none()
    except Exception as e:
        raise DBError(
            error=e,
            error_message="Failed to get printer dashboard web data v1",
            status_code=500,
            retry=False,
        ) from e
    if not items:
        return None
    items.printer.queue_groups = split_queues_by_status_v1(items.printer.queues)
    return items    
def split_queues_by_status_v1(queues: List[Queue]):
    """Group queues into pending_queued (PENDING, QUEUED) and finished (FAILED, COMPLETED)."""
    return {
        "pending_queued": [
            q for q in queues
            if q.status in {QueueStatus.PENDING, QueueStatus.QUEUED}
        ],
        "finished": [
            q for q in queues
            if q.status in {QueueStatus.FAILED, QueueStatus.COMPLETED}
        ],
    }


async def get_next_queued_job_filament_for_printer(
    printer_id: int, db_session: AsyncSession
) -> Optional[Dict[str, Any]]:
    """
    Next job the queue would send: first QUEUED queue row with job status QUEUED,
    ordered by estimated_start (same as api_queue get_next_queue_row_for_printer).
    """
    try:
        stmt = (
            select(Queue, Job)
            .join(Job, Queue.job_id == Job.job_id)
            .where(Queue.printer_id == printer_id)
            .where(Queue.status == QueueStatus.QUEUED)
            .where(Job.status == JobStatus.QUEUED)
            .order_by(Queue.estimated_start.asc())
            .limit(1)
        )
        result = await db_session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            return None
        queue_row, job_row = row
        return {
            "job_id": job_row.job_id,
            "filament_grams": float(job_row.filament_grams) if job_row.filament_grams is not None else 0.0,
        }
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get next queued job filament for printer",
            error=e,
            error_code="DB_GET_NEXT_QUEUED_JOB_FILAMENT_FAILED",
            status_code=500,
        ) from e

# --- Queue enable/disable helpers ---
async def get_printer_pending_queue_count(printer_id: int, session: AsyncSession) -> int:
    """
    Count queues still in the printer's queue (status in pending, queued, printing, blocked).
    """
    
    statuses = {
        QueueStatus.PENDING,
        QueueStatus.QUEUED,
        QueueStatus.PRINTING,
        QueueStatus.BLOCKED,
    }
    try:
        
        query = select(func.count(Queue.queue_id)).where(
            and_(
                Queue.printer_id == printer_id,
                Queue.status.in_(statuses),
            )
        )
        result = await session.execute(query)
        return result.scalar_one_or_none() or 0
    except SQLAlchemyError as e:
        raise DBError(
            error=e,
            error_message="Failed to get printer pending queue count",
            status_code=500,
            retry=False,
        ) from e


# --- Queue agenda helpers ---
AGENDA_DAY_OPTIONS = (1, 3, 7)


def parse_agenda_days(days: Optional[int]) -> int:
    try:
        value = int(days) if days is not None else 7
    except (TypeError, ValueError):
        return 7
    return value if value in AGENDA_DAY_OPTIONS else 7


def agenda_period_bounds(now_local: datetime, offset: int, days: int) -> Tuple[datetime, datetime]:
    """Visible window: 7 days snaps to Monday; 1/3 days start from today + offset periods."""
    days = parse_agenda_days(days)
    try:
        offset = int(offset or 0)
    except (TypeError, ValueError):
        offset = 0
    now_local = _ensure_local_tz(now_local) or datetime.now(LOCAL_TZ)
    if days == 7:
        anchor = now_local + timedelta(weeks=offset)
        start = (anchor - timedelta(days=anchor.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    else:
        start = (now_local + timedelta(days=offset * days)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    return start, start + timedelta(days=days)


def _ensure_local_tz(dt: Optional[Any]) -> Optional[datetime]:
    """Accept datetime or SQLite/ISO strings; always return Europe/Berlin-aware."""
    if dt is None or dt == "":
        return None
    parsed: Optional[datetime] = None
    if isinstance(dt, datetime):
        parsed = dt
    elif isinstance(dt, str):
        raw = dt.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(raw[:26], fmt)
                    break
                except ValueError:
                    parsed = None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=LOCAL_TZ)
    return parsed.astimezone(LOCAL_TZ)


def _naive_local(dt: Optional[Any]) -> Optional[datetime]:
    aware = _ensure_local_tz(dt)
    if aware is None:
        return None
    return aware.replace(tzinfo=None)


def _is_printing_row(queue_row, job_row=None) -> bool:
    queue_status = str(getattr(queue_row, "status", "") or "").strip().lower()
    job_status = str(getattr(job_row, "status", "") or "").strip().lower()
    return queue_status in {"printing", "cleaning"} or job_status == "printing"


def _print_minutes(queue_row, job_row=None) -> int:
    for candidate in (
        getattr(job_row, "estimated_print_time_s", None) if job_row is not None else None,
        getattr(queue_row, "real_print_time_s", None),
        getattr(queue_row, "print_time", None),
    ):
        try:
            seconds = int(candidate or 0)
        except (TypeError, ValueError):
            continue
        if seconds >= 60:
            return max(1, seconds // 60)
        if seconds > 0:
            return max(1, seconds)
    return 30


def _queue_time_window(queue_row, job_row=None, now: Optional[datetime] = None) -> Tuple[Optional[datetime], Optional[datetime]]:
    """Same placement rule as the CP UI: start/end bars, clipped later to the view.

    Printing jobs are stretched through *now* so an overrun still appears today.
    """
    now = _ensure_local_tz(now) or datetime.now(LOCAL_TZ)
    print_minutes = _print_minutes(queue_row, job_row)
    real_start = _ensure_local_tz(getattr(queue_row, "real_start", None))
    real_finish = _ensure_local_tz(getattr(queue_row, "real_finish", None))
    est_start = _ensure_local_tz(getattr(queue_row, "estimated_start", None))
    est_finish = _ensure_local_tz(getattr(queue_row, "estimated_finish", None))
    created_at = _ensure_local_tz(getattr(job_row, "created_at", None)) if job_row is not None else None

    if real_start:
        start_dt = real_start
        if real_finish and real_finish > real_start:
            end_dt = real_finish
        elif est_finish and est_finish > real_start:
            end_dt = est_finish
        else:
            end_dt = real_start + timedelta(minutes=print_minutes + 5)
    else:
        start_dt = est_start or created_at
        end_dt = est_finish
        if start_dt and (not end_dt or end_dt <= start_dt):
            end_dt = start_dt + timedelta(minutes=print_minutes + 5)

    if _is_printing_row(queue_row, job_row):
        leftover_min = 5
        leftover = getattr(queue_row, "print_time_left", None)
        try:
            left = int(leftover) if leftover is not None else 0
        except (TypeError, ValueError):
            left = 0
        if left >= 60:
            leftover_min = max(5, left // 60)
        elif left > 0:
            leftover_min = max(5, left)
        if start_dt is None or start_dt > now:
            start_dt = real_start or est_start or now
        end_floor = now + timedelta(minutes=leftover_min)
        end_dt = max(end_dt or end_floor, end_floor)
        if start_dt and end_dt <= start_dt:
            end_dt = start_dt + timedelta(minutes=leftover_min)

    return start_dt, end_dt


def _window_overlaps_week(start_dt: datetime, end_dt: datetime, week_start: datetime, week_end: datetime) -> bool:
    start_n = _naive_local(start_dt)
    end_n = _naive_local(end_dt)
    ws = _naive_local(week_start)
    we = _naive_local(week_end)
    if not start_n or not end_n or not ws or not we:
        return False
    return start_n < we and end_n > ws


def _agenda_select(printer_id: Optional[int] = None):
    query = (
        select(Queue, Job, User, File)
        .join(Job, Queue.job_id == Job.job_id)
        .outerjoin(User, Job.user_id == User.user_id)
        .outerjoin(File, Job.file_id == File.file_id)
    )
    if printer_id is not None:
        query = query.where(Queue.printer_id == printer_id)
    return query.order_by(Queue.estimated_start.asc())


def _is_live_failed_reprint(
    queue_status: Optional[str],
    job_status: Optional[str],
    job_type: Optional[str],
) -> bool:
    """True while a one-time failed reprint is still queued/printing (not terminal or recovered)."""
    current = (job_type or "").strip().lower()
    if current != "failed":
        return False
    queue = (queue_status or "").strip().lower()
    status = (job_status or "").strip().lower()
    if queue == "failed" or status == "failed":
        return False
    if status in {"completed", "stored"} or queue == "completed":
        return False
    return True


def agenda_job_color_key(
    queue_status: Optional[str],
    job_status: Optional[str],
    job_type: Optional[str],
    submitted_job_type: Optional[str] = None,
) -> str:
    """Fill color shared by printer and farm agendas.

    Live failed reprints stay red. Terminal failures keep the original job type
    so a red border can mark the outcome without recasting the block.
    """
    if _is_live_failed_reprint(queue_status, job_status, job_type):
        return "failed"
    current = (job_type or "normal").strip().lower()
    submitted = (submitted_job_type or current).strip().lower()
    fill = submitted if current == "failed" else current
    if submitted == "on_site" and fill == "normal":
        return "sub_onsite"
    if fill == "vip":
        return "vip"
    if fill == "on_site":
        return "on_site"
    return "normal"


def agenda_job_border_key(
    queue_status: Optional[str],
    job_status: Optional[str],
    job_type: Optional[str],
    cleanup_status: Optional[str] = None,
) -> Optional[str]:
    """Outcome border: green after successful cleanup, red on fail/cleanup error/reprint."""
    queue = (queue_status or "").strip().lower()
    status = (job_status or "").strip().lower()
    cleanup = (cleanup_status or "").strip().lower()
    if (
        queue == "failed"
        or status == "failed"
        or cleanup == "failed"
        or _is_live_failed_reprint(queue_status, job_status, job_type)
    ):
        return "failed"
    succeeded = status in {"completed", "stored"} or queue == "completed"
    if status == "stored" or (succeeded and cleanup == "completed"):
        return "success"
    return None


async def _latest_cleanup_status_by_queue(
    db_session: AsyncSession,
    queue_ids: List[int],
) -> Dict[int, str]:
    if not queue_ids:
        return {}
    latest = (
        select(
            CleanupTask.queue_id,
            func.max(CleanupTask.cleanup_id).label("cleanup_id"),
        )
        .where(CleanupTask.queue_id.in_(queue_ids))
        .group_by(CleanupTask.queue_id)
        .subquery()
    )
    rows = (
        await db_session.execute(
            select(CleanupTask.queue_id, CleanupTask.status).join(
                latest, CleanupTask.cleanup_id == latest.c.cleanup_id
            )
        )
    ).all()
    return {
        int(queue_id): str(status or "").strip().lower()
        for queue_id, status in rows
        if queue_id is not None
    }


async def get_printer_queue_agenda(
    printer_id: int,
    week_start: datetime,
    week_end: datetime,
    db_session: AsyncSession,
) -> List[Dict[str, Any]]:
    """
    All queue rows for a printer, placed like the CP UI (start/end overlap with the week).
    """
    try:
        rows = (await db_session.execute(_agenda_select(printer_id))).all()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get printer queue agenda",
            error=e,
            error_code="DB_GET_PRINTER_QUEUE_AGENDA_FAILED",
            status_code=500,
        ) from e

    now = datetime.now(LOCAL_TZ)
    visible: List[Tuple[Any, Any, Any, Any, datetime, datetime]] = []
    for queue_row, job_row, user_row, file_row in rows:
        start_dt, end_dt = _queue_time_window(queue_row, job_row, now=now)
        if not start_dt or not end_dt or end_dt <= start_dt:
            continue
        if not _window_overlaps_week(start_dt, end_dt, week_start, week_end):
            continue
        visible.append((queue_row, job_row, user_row, file_row, start_dt, end_dt))

    cleanup_by_queue = await _latest_cleanup_status_by_queue(
        db_session, [queue_row.queue_id for queue_row, *_ in visible]
    )

    agenda_items: List[Dict[str, Any]] = []
    for queue_row, job_row, user_row, file_row, start_dt, end_dt in visible:
        job_type = getattr(job_row, "job_type", None) or "normal"
        submitted_job_type = getattr(job_row, "submitted_job_type", None) or job_type
        cleanup_status = cleanup_by_queue.get(queue_row.queue_id)
        agenda_items.append(
            {
                "queue_id": queue_row.queue_id,
                "job_id": job_row.job_id,
                "job_name": file_row.filename if file_row else "Unknown file",
                "status": queue_row.status,
                "job_status": job_row.status,
                "cleanup_status": cleanup_status,
                "estimated_start": start_dt,
                "estimated_finish": end_dt,
                "estimated_print_time_s": job_row.estimated_print_time_s,
                "user_email": user_row.email if user_row else "",
                "filament_grams": job_row.filament_grams,
                "job_type": job_type,
                "submitted_job_type": submitted_job_type,
                "color_key": agenda_job_color_key(
                    queue_row.status,
                    job_row.status,
                    job_type,
                    submitted_job_type,
                ),
                "border_key": agenda_job_border_key(
                    queue_row.status,
                    job_row.status,
                    job_type,
                    cleanup_status,
                ),
            }
        )
    return agenda_items


def _iso_local(dt: Optional[datetime]) -> Optional[str]:
    aware = _ensure_local_tz(dt)
    return aware.isoformat() if aware else None


async def get_farm_queue_schedule(
    week_start: datetime,
    week_end: datetime,
    db_session: AsyncSession,
) -> Dict[str, Any]:
    """
    All printers plus queue jobs that overlap a week window, for the farm Gantt.
    """
    try:
        printer_rows = (
            await db_session.execute(
                select(
                    Printer.printer_id,
                    Printer.name,
                    Printer.status,
                    Printer.octoprint_id,
                    PrinterModel.name.label("model_name"),
                    FilamentType.name.label("filament_type_name"),
                    FilamentColor.name.label("filament_color_name"),
                )
                .outerjoin(PrinterModel, Printer.printer_model_id == PrinterModel.printer_model_id)
                .outerjoin(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
                .outerjoin(FilamentSpool, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
                .outerjoin(FilamentType, FilamentSpool.filament_type_id == FilamentType.filament_type_id)
                .outerjoin(FilamentColor, FilamentSpool.filament_color_id == FilamentColor.filament_color_id)
                .order_by(Printer.name.asc(), Printer.printer_id.asc())
            )
        ).mappings().all()

        job_rows = (
            await db_session.execute(
                select(Queue, Job, User, File, FilamentType, FilamentColor)
                .join(Job, Queue.job_id == Job.job_id)
                .outerjoin(User, Job.user_id == User.user_id)
                .outerjoin(File, Job.file_id == File.file_id)
                .outerjoin(FilamentType, Job.filament_type_id == FilamentType.filament_type_id)
                .outerjoin(FilamentColor, Job.filament_color_id == FilamentColor.filament_color_id)
                .order_by(Queue.estimated_start.asc())
            )
        ).all()
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed to get farm queue schedule",
            error=e,
            error_code="DB_GET_FARM_QUEUE_SCHEDULE_FAILED",
            status_code=500,
        ) from e

    printers = [
        {
            "printer_id": row["printer_id"],
            "name": row["name"] or f"Printer {row['printer_id']}",
            "status": str(row["status"] or ""),
            "octoprint_id": row["octoprint_id"],
            "model_name": row["model_name"] or "",
            "filament_type_name": row["filament_type_name"] or "",
            "filament_color_name": row["filament_color_name"] or "",
        }
        for row in printer_rows
    ]

    now = datetime.now(LOCAL_TZ)
    visible_jobs: List[Tuple[Any, Any, Any, Any, Any, Any, datetime, datetime]] = []
    for queue_row, job_row, user_row, file_row, type_row, color_row in job_rows:
        start_dt, end_dt = _queue_time_window(queue_row, job_row, now=now)
        if not start_dt or not end_dt or end_dt <= start_dt:
            continue
        if not _window_overlaps_week(start_dt, end_dt, week_start, week_end):
            continue
        visible_jobs.append(
            (queue_row, job_row, user_row, file_row, type_row, color_row, start_dt, end_dt)
        )

    cleanup_by_queue = await _latest_cleanup_status_by_queue(
        db_session, [queue_row.queue_id for queue_row, *_ in visible_jobs]
    )

    jobs: List[Dict[str, Any]] = []
    for queue_row, job_row, user_row, file_row, type_row, color_row, start_dt, end_dt in visible_jobs:
        job_type = getattr(job_row, "job_type", None) or "normal"
        submitted_job_type = getattr(job_row, "submitted_job_type", None) or job_type
        cleanup_status = cleanup_by_queue.get(queue_row.queue_id)
        jobs.append(
            {
                "queue_id": queue_row.queue_id,
                "job_id": job_row.job_id,
                "printer_id": queue_row.printer_id,
                "job_name": file_row.filename if file_row else "Unknown file",
                "status": str(queue_row.status or ""),
                "job_status": str(job_row.status or ""),
                "cleanup_status": cleanup_status,
                "job_type": job_type,
                "submitted_job_type": submitted_job_type,
                "estimated_start": _iso_local(start_dt),
                "estimated_finish": _iso_local(end_dt),
                "created_at": _iso_local(_ensure_local_tz(getattr(job_row, "created_at", None))),
                "deadline_at": _iso_local(_ensure_local_tz(getattr(job_row, "deadline_at", None))),
                "estimated_print_time_s": job_row.estimated_print_time_s or 0,
                "user_email": user_row.email if user_row else "",
                "filament_grams": job_row.filament_grams,
                "filament_type_name": type_row.name if type_row else "",
                "filament_color_name": color_row.name if color_row else "",
                "color_key": agenda_job_color_key(
                    queue_row.status,
                    job_row.status,
                    job_type,
                    submitted_job_type,
                ),
                "border_key": agenda_job_border_key(
                    queue_row.status,
                    job_row.status,
                    job_type,
                    cleanup_status,
                ),
            }
        )
    return {"printers": printers, "jobs": jobs}
  
    
# ============================================================================
# GLOBAL DASHBOARD FUNCTIONS
# ============================================================================

async def get_robot_arm_dashboard_data(arm_id: int, db_session: AsyncSession) -> Dict[str, Any]:
    """
    Fetch robot arm data for the robot arm dashboard, including:
    - Arm status
    - Current cleanup task
    - Queued cleanup tasks
    - Finished/Failed cleanup tasks
    """
    try:
        # Get the arm and its basic relations
        stmt = (
            select(Arm)
            .options(
                joinedload(Arm.localapi),
                joinedload(Arm.current_cleanup).joinedload(CleanupTask.printer)
            )
            .where(Arm.arm_id == arm_id)
        )
        result = await db_session.execute(stmt)
        arm = result.scalar_one_or_none()
        
        if not arm:
            return None

        # Get queued cleanup tasks (pending, queued) associated with this arm's localapi 
        queued_stmt = (
            select(CleanupTask)
            .join(Printer, CleanupTask.printer_id == Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(
                Raspberry.localapi_id == arm.localapi_id,
                CleanupTask.status.in_(["pending", "queued"])
            )
            .options(joinedload(CleanupTask.printer))
            .order_by(CleanupTask.requested_at.asc())
        )
        queued_result = await db_session.execute(queued_stmt)
        queued_tasks = queued_result.scalars().all()

        # Get finished/failed cleanup tasks
        history_stmt = (
            select(CleanupTask)
            .join(Printer, CleanupTask.printer_id == Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(
                Raspberry.localapi_id == arm.localapi_id,
                CleanupTask.status.in_(["completed", "failed"])
            )
            .options(joinedload(CleanupTask.printer))
            .order_by(CleanupTask.requested_at.desc())
            .limit(50)  # Limit to most recent 50 for performance
        )
        history_result = await db_session.execute(history_stmt)
        history_tasks = history_result.scalars().all()

        return {
            "arm": arm,
            "queued_tasks": queued_tasks,
            "history_tasks": history_tasks,
        }
    except Exception as e:
        raise DBError(
            error=e,
            error_message="Failed to get robot arm dashboard data",
            status_code=500,
            retry=False,
        ) from e


async def disable_printer_queue(printer_id: int, session: AsyncSession) -> bool:
    """
    Disable the queue for a specific OctoPrint API.
    Also sets all queues and jobs (still in queue) to status = blocked.
    """
    statuses_to_block = {
        QueueStatus.PENDING,
        QueueStatus.QUEUED,
        QueueStatus.PRINTING,
    }
    # 1. Fetch queue_ids and job_ids for queues to block
    queue_query = (
        select(Queue.queue_id, Queue.job_id)
        .where(
            and_(
                Queue.printer_id == printer_id,
                Queue.status.in_(statuses_to_block),
            )
        )
    )
    rows = await session.execute(queue_query)
    rows_list = rows.fetchall()

    queue_ids = [r[0] for r in rows_list]
    job_ids = [r[1] for r in rows_list if r[1] is not None]

    # 2. Update Queue rows to status = blocked
    if queue_ids:
        await session.execute(
            update(Queue)
            .where(Queue.queue_id.in_(queue_ids))
            .values(status=QueueStatus.BLOCKED)
        )

    # 3. Update Job rows to status = blocked
    if job_ids:
        await session.execute(
            update(Job)
            .where(Job.job_id.in_(job_ids))
            .values(status=JobStatus.BLOCKED)
        )

    # 4. Disable printer queue
    query = (
        update(Printer)
        .where(and_(Printer.printer_id == printer_id, Printer.status != "closed"))
        .values(queue_enabled=False)
    )
    result = await session.execute(query)
    await session.commit()

    return True if result.rowcount > 0 else False

async def get_printer_blocked_queues(printer_id: int, session: AsyncSession) -> List[Dict[str, Any]]:
    """
    Return list of blocked queues with job info for display (filename, position, etc.).
    """
    query = (
        select(Queue.queue_id, Queue.job_id, Queue.position, Queue.estimated_start, Queue.estimated_finish)
        .where(
            and_(
                Queue.printer_id == printer_id,
                Queue.status == QueueStatus.BLOCKED,
            )
        )
        .order_by(Queue.position.asc().nullslast(), Queue.queue_id.asc())
    )
    result = await session.execute(query)
    rows = result.fetchall()
    job_ids = [r[1] for r in rows if r[1] is not None]
    if not job_ids:
        return [{"queue_id": r[0], "job_id": r[1], "filename": "Unknown", "position": r[2], "estimated_start": r[3], "estimated_finish": r[4]} for r in rows]
    # Fetch filenames from File via Job (outerjoin for jobs without file)
    file_query = (
        select(Job.job_id, File.filename)
        .outerjoin(File, Job.file_id == File.file_id)
        .where(Job.job_id.in_(job_ids))
    )
    file_result = await session.execute(file_query)
    file_map = {r[0]: (r[1] if r[1] else "Unknown") for r in file_result.fetchall()}
    return [
        {
            "queue_id": r[0],
            "job_id": r[1],
            "filename": file_map.get(r[1], "Unknown") if r[1] else "Unknown",
            "position": r[2],
            "estimated_start": str(r[3])[:19] if r[3] else None,
            "estimated_finish": str(r[4])[:19] if r[4] else None,
        }
        for r in rows
    ]


async def enable_printer_queue(
    printer_id: int, session: AsyncSession, delete_blocked: bool = False
) -> bool:
    """
    Enable the queue for a specific OctoPrint API.
    If delete_blocked=False: unblock all blocked queues/jobs (resume them), then enable.
    If delete_blocked=True: delete blocked queue entries and set jobs to pending, then enable.
    """
    blocked_query = (
        select(Queue.queue_id, Queue.job_id)
        .where(
            and_(
                Queue.printer_id == printer_id,
                Queue.status == QueueStatus.BLOCKED,
            )
        )
    )
    rows = await session.execute(blocked_query)
    rows_list = rows.fetchall()
    queue_ids = [r[0] for r in rows_list]
    job_ids = [r[1] for r in rows_list if r[1] is not None]

    if delete_blocked and queue_ids:
        await session.execute(delete(Queue).where(Queue.queue_id.in_(queue_ids)))
        if job_ids:
            await session.execute(
                update(Job)
                .where(Job.job_id.in_(job_ids))
                .values(status=JobStatus.PENDING)
            )
    elif queue_ids:
        await session.execute(
            update(Queue)
            .where(Queue.queue_id.in_(queue_ids))
            .values(status=QueueStatus.QUEUED)
        )
        if job_ids:
            await session.execute(
                update(Job)
                .where(Job.job_id.in_(job_ids))
                .values(status=JobStatus.QUEUED)
            )

    query = (
        update(Printer)
        .where(and_(Printer.printer_id == printer_id, Printer.status != "closed"))
        .values(queue_enabled=True)
    )
    result = await session.execute(query)
    await session.commit()
    return True if result.rowcount > 0 else False


async def unblock_printer(printer_id: int, session: AsyncSession) -> bool:
    """
    Unblock a printer by setting its status to online and clearing its blocked_reason.
    """
    query = (
        update(Printer)
        .where(and_(Printer.printer_id == printer_id, Printer.status == PrinterStatus.BLOCKED))
        .values(status=PrinterStatus.ONLINE, blocked_reason=None)
    )
    result = await session.execute(query)
    await session.commit()
    return True if result.rowcount > 0 else False

# PRINTER DASHBOARD FUNCTIONS
# ============================================================================

# ============================================================================
# ADMIN FARM TOOL FUNCTIONS
# ============================================================================

# ============================================================================
# USER PROFILE FUNCTIONS
# ============================================================================

async def get_user_profile_data(user_id: Optional[int], user_email: Optional[str], db_session: AsyncSession) -> Dict[str, Any]:
    """
    Fetch user profile data and their jobs.
    Returns a dict with user info and categorized jobs.
    """
    try:
        # 1. Fetch User by session id, then email (stale/mismatched session ids).
        db_user = None
        parsed_user_id: Optional[int] = None
        if user_id is not None and str(user_id).strip() != "":
            try:
                parsed_user_id = int(user_id)
            except (TypeError, ValueError):
                parsed_user_id = None
        if parsed_user_id is not None:
            result_user = await db_session.execute(
                select(User).where(User.user_id == parsed_user_id)
            )
            db_user = result_user.scalar_one_or_none()
        if db_user is None and user_email:
            result_user = await db_session.execute(
                select(User).where(User.email == str(user_email).strip().lower())
            )
            db_user = result_user.scalar_one_or_none()
            if db_user is None:
                result_user = await db_session.execute(
                    select(User).where(User.email == str(user_email).strip())
                )
                db_user = result_user.scalar_one_or_none()
        if parsed_user_id is None and not user_email:
            raise DBError(
                error_message="User ID or Email must be provided",
                error_code="DB_USER_PROFILE_MISSING_ARGS",
                status_code=400,
            )
        if not db_user:
            raise DBError(
                error_message="User not found",
                error_code="DB_USER_NOT_FOUND",
                status_code=404,
            )
        actual_user_id = db_user.user_id

        # 2. Fetch Jobs
        stmt_jobs = select(Job).options(
            selectinload(Job.file),
            selectinload(Job.queue).selectinload(Queue.printer)
        ).where(Job.user_id == actual_user_id).order_by(Job.job_id.desc())
        
        result_jobs = await db_session.execute(stmt_jobs)
        jobs = result_jobs.scalars().all()

        completed_jobs = []
        failed_jobs = []
        pending_jobs = []

        for job in jobs:
            status = (job.status or "").lower()
            if status in ["completed", "stored"]:
                completed_jobs.append(job)
            elif status == "failed":
                failed_jobs.append(job)
            else:
                pending_jobs.append(job)

        return {
            "user_info": {
                "id": db_user.user_id,
                "email": db_user.email,
                "role": getattr(db_user, "role", "user"),
            },
            "stats": {
                "completed": len(completed_jobs),
                "failed": len(failed_jobs),
                "pending": len(pending_jobs)
            },
            "completed_jobs": completed_jobs,
            "pending_jobs": pending_jobs
        }

    except DBError:
        raise
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Database error while fetching user profile",
            error=e,
            error_code="DB_USER_PROFILE_FETCH_FAILED",
            status_code=500,
        ) from e
    except Exception as e:
        raise WorkflowError(
            error_message="Unexpected error while fetching user profile",
            error_code="WORKFLOW_USER_PROFILE_FETCH_FAILED",
            status_code=500,
            error=e
        ) from e



async def get_farm_manager_web_data(session: AsyncSession) -> dict:
    localapis = await Com_DB_fnct.get_all_localapis(session)
    raspberrys = await Com_DB_fnct.get_all_raspberrys(session)
    octoprints = await Com_DB_fnct.get_all_octoprintapis(session)
    printers = await Com_DB_fnct.get_all_printers(session)   
    printer_models = await Com_DB_fnct.get_all_printer_models(session)
    filaments = await Com_DB_fnct.get_all_filaments(session)
    filament_colors = await Com_DB_fnct.get_all_filament_colors(session)
    filament_spools = await get_filament_spools_for_delete(session)
    octoprints_without_spool = await get_octoprints_without_spool(session)
    robot_arms = await get_robot_arms_for_farm_manager(session)

    res = await session.execute(select(Arm.localapi_id).where(Arm.localapi_id.isnot(None)))
    localapi_ids_with_arm = {row[0] for row in res.all()}
    localapis_without_arm = [la for la in localapis if la["localapi_id"] not in localapi_ids_with_arm]

    occupied_octoprint_ids = {p.get("octoprint_id") for p in printers if p.get("octoprint_id") is not None}
    available_octoprints = [o for o in octoprints if o.get("octoprint_id") not in occupied_octoprint_ids]

    items = {
        "localapis": localapis,
        "localapis_without_arm": localapis_without_arm,
        "raspberrys": raspberrys,
        "octoprints": octoprints,
        "octoprints_without_spool": octoprints_without_spool,
        "available_octoprints": available_octoprints,
        "printers": printers,
        "printer_models": printer_models,
        "filaments": filaments,
        "filament_colors": filament_colors,
        "filament_spools": filament_spools,
        "robot_arms": robot_arms,
    }
    dumped = jsonable_encoder(items)
     #print("Get far manager web data:", json.dumps(dumped, indent=4))
    return items


async def get_filament_spools_for_delete(session: AsyncSession) -> List[Dict[str, Any]]:
    stmt = (
        select(
            FilamentSpool.filament_spool_id.label("spool_id"),
            FilamentType.name.label("type_name"),
            FilamentColor.name.label("color_name"),
            OctoPrintAPI.name.label("octoprint_name"),
        )
        .join(FilamentType, FilamentType.filament_type_id == FilamentSpool.filament_type_id)
        .join(FilamentColor, FilamentColor.filament_color_id == FilamentSpool.filament_color_id)
        .join(OctoPrintAPI, OctoPrintAPI.octoprint_id == FilamentSpool.octoprint_id)
        .order_by(FilamentSpool.filament_spool_id.asc())
    )
    result = await session.execute(stmt)
    rows = result.all()
    return [
        {
            "spool_id": int(row.spool_id),
            "type_name": row.type_name,
            "color_name": row.color_name,
            "octoprint": {"name": row.octoprint_name} if row.octoprint_name else {"name": "None"},
        }
        for row in rows
    ]


async def get_octoprints_without_spool(session: AsyncSession) -> List[Dict[str, Any]]:
    try:
        stmt = (
            select(
                OctoPrintAPI.octoprint_id,
                OctoPrintAPI.name,
                OctoPrintAPI.ip,
                OctoPrintAPI.port,
                Printer.name.label("printer_name"),
            )
            .outerjoin(Printer, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .outerjoin(FilamentSpool, FilamentSpool.octoprint_id == OctoPrintAPI.octoprint_id)
            .where(FilamentSpool.filament_spool_id.is_(None))
            .order_by(OctoPrintAPI.name)
        )
        result = await session.execute(stmt)
        rows = result.all()
        return [
            {
                "octoprint_id": row.octoprint_id,
                "name": row.name,
                "ip": row.ip,
                "port": row.port,
                "printer": {"name": row.printer_name} if row.printer_name else {"name": "None"},
            }
            for row in rows
        ]
    except Exception as e:
        raise DBError(
            error_message="Failed getting octoprints without spool",
            error=e,
            error_code="DB_GET_OCTOPRINTS_WITHOUT_SPOOL_FAILED",
        ) from e


async def assign_filament_to_octoprint(
    *,
    octoprint_id: int,
    filament_type_id: int,
    filament_color_id: int,
    filament_grams: int,
    use_filament_plugin: bool,
    db_session: AsyncSession,
    commit: bool = True,
) -> FilamentSpool:
    try:
        octoprint = await db_session.get(OctoPrintAPI, octoprint_id)
        if octoprint is None:
            raise DBError(
                error_message="Selected OctoPrint does not exist",
                error=None,
                error_code="DB_OCTOPRINT_NOT_FOUND",
                status_code=404,
            )
        spool = await Com_DB_fnct.get_spool_by_octoprint_id(octoprint.octoprint_id, db_session)
        if spool is not None:
            raise DBError(
                error_message="OctoPrint already has a spool",
                error=None,
                error_code="DB_OCTOPRINT_HAS_SPOOL",
                status_code=400,
            )
        else:
            spool = FilamentSpool(
                filament_type_id=filament_type_id,
                filament_color_id=filament_color_id,
                filament_grams=filament_grams,
                status=FilamentSpoolStatus.ONLINE,
                plugin_actif=use_filament_plugin,
                octoprint_id=octoprint.octoprint_id,
            )
            db_session.add(spool)
            if commit:
                await db_session.commit()
            else:   
                await db_session.flush()
            await db_session.refresh(spool)
            return spool
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed assigning filament to printer",
            error=e,
            error_code="DB_ASSIGN_FILAMENT_FAILED",
            status_code=500,
        ) from e



async def get_localapi_data_for_octoprint(
    octoprint_id: int,
    db_session: AsyncSession,
) -> Dict[str, Any]:
    try:
        localapi_id = await Com_DB_fnct.get_localapi_id_by_octoprint_id(octoprint_id, db_session)
        if localapi_id is None:
            raise DBError(
                error_message="Failed to resolve LocalAPI for filament sync",
                error=None,
                error_code="DB_LOCALAPI_NOT_FOUND",
                status_code=404,
            )
        localapi_data = await Com_DB_fnct.fetch_apirequestdata_to_localapi(localapi_id, db_session)
        if localapi_data is None:
            raise DBError(
                error_message="LocalAPI connection data not found",
                error=None,
                error_code="DB_LOCALAPI_CONNECTION_DATA_NOT_FOUND",
                status_code=404,
            )
        return localapi_data
    except DBError:
        raise
    except Exception as e:
        raise DBError(
            error_message="Failed resolving LocalAPI data for OctoPrint",
            error=e,
            error_code="DB_GET_LOCALAPI_FOR_OCTOPRINT_FAILED",
            status_code=500,
        ) from e


async def update_filament_spool_grams(
    *,
    spool_id: int,
    filament_grams: int,
    db_session: AsyncSession,
) -> FilamentSpool:
    try:
        spool_result = await db_session.execute(
            select(FilamentSpool).where(FilamentSpool.filament_spool_id == spool_id).limit(1)
        )
        spool = spool_result.scalar_one_or_none()
        if spool is None:
            raise DBError(
                error_message="Filament spool not found",
                error=None,
                error_code="DB_FILAMENT_SPOOL_NOT_FOUND",
                status_code=404,
            )
        spool.filament_grams = filament_grams
        await db_session.flush()
        await db_session.refresh(spool)
        return spool
    except DBError:
        raise
    except Exception as e:
        raise DBError(
            error_message="Failed updating filament spool grams",
            error=e,
            error_code="DB_UPDATE_FILAMENT_SPOOL_GRAMS_FAILED",
            status_code=500,
        ) from e


async def get_robot_arms_for_farm_manager(session: AsyncSession) -> List[Dict[str, Any]]:
    stmt = (
        select(
            Arm.arm_id,
            Arm.port,
            Arm.status,
            Arm.localapi_id,
            LocalAPI.name.label("localapi_name"),
        )
        .outerjoin(LocalAPI, LocalAPI.localapi_id == Arm.localapi_id)
        .order_by(Arm.arm_id.asc())
    )
    result = await session.execute(stmt)
    rows = result.all()
    return [
        {
            "arm_id": int(row.arm_id),
            "port": row.port,
            "status": row.status,
            "localapi_id": row.localapi_id,
            "localapi_name": row.localapi_name or "",
        }
        for row in rows
    ]


# --- Create / add resources ---
async def add_localapi(newlocalapi: LocalAPI, db_session: AsyncSession, commit: bool = True):
    
    try:
        db_session.add(newlocalapi)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(newlocalapi)  # Ensures the ID and any server defaults are loaded
        return newlocalapi   # Return the LocalAPI instance. Gives also the ID?
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding localapi",
            error=e,
            error_code="DB_ADD_LOCALAPI_FAILED",
            status_code=500,
        ) from e

async def add_raspberry(newraspberry:Raspberry,db_session: AsyncSession, commit: bool = True):
    try:
        db_session.add(newraspberry)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(newraspberry)  # Ensures the ID and any server defaults are loaded
        return newraspberry
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding raspberry",
            error=e,
            error_code="DB_ADD_RASPBERRY_FAILED",
            status_code=500,
        ) from e



async def add_robot_arm(new_arm: Arm, db_session: AsyncSession, commit: bool = True):
    """Insert a robot arm if its LocalAPI does not already have one."""
    if new_arm.localapi_id is None:
        raise WorkflowError(error_message="LocalAPI ID is required", error=None, error_code="DB_LOCALAPI_ID_REQUIRED")
    try: 
        existing = await db_session.execute(
            select(func.count()).select_from(Arm).where(Arm.localapi_id == new_arm.localapi_id)
        )
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting robot arm count",
            error=e,
            error_code="DB_GET_ROBOT_ARM_COUNT_FAILED",
            status_code=500,
        ) from e
        
    if existing.scalar_one() > 0:
        raise WorkflowError(error_message="LocalAPI already has a robot arm", error=None, error_code="DB_LOCALAPI_HAS_ROBOT_ARM")
        
        
    try:
        db_session.add(new_arm)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(new_arm)
        print("Robot arm added successfully")
        print(new_arm)
        return new_arm

    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding robot arm",
            error=e,
            error_code="DB_ADD_ROBOT_ARM_FAILED",
            status_code=500,
        ) from e


async def delete_robot_arm(arm_id: int, db_session: AsyncSession, commit: bool = True):
    try:
        result = await db_session.execute(select(Arm).where(Arm.arm_id == arm_id))
        arm: Optional[Arm] = result.scalar_one_or_none()
        if not arm:
            raise WorkflowError(error_message="Robot arm not found", error=None, error_code="DB_ROBOT_ARM_NOT_FOUND")
        if arm.current_cleanup_id is not None:
            raise WorkflowError(error_message="Robot arm has an active cleanup task; clear it before deleting", error=None, error_code="DB_ROBOT_ARM_HAS_ACTIVE_CLEANUP")
        if arm.status == ArmStatus.BUSY:
            raise WorkflowError(error_message="Robot arm is busy; wait until it is idle before deleting", error=None, error_code="DB_ROBOT_ARM_IS_BUSY")
        await db_session.delete(arm)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed deleting robot arm",
            error=e,
            error_code="DB_DELETE_ROBOT_ARM_FAILED",
            status_code=500,
        ) from e


async def add_filament(newfilament: FilamentType, db_session: AsyncSession, commit: bool = True):
    """Insert a new filament type if the name is unique."""
    
    try:
        # 1 Verify is Filamenttype name already exists
        query = select(FilamentType).filter_by(name = newfilament.name)
        result = await db_session.execute(query)
        existing = result.scalar_one_or_none()
        if existing:
            raise DBError(error_message="Filament type already exists", error=None, error_code="DB_FILAMENT_TYPE_ALREADY_EXISTS")
        
        db_session.add(newfilament)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(newfilament)
        return newfilament
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding filament",
            error=e,
            error_code="DB_ADD_FILAMENT_FAILED",
            status_code=500,
        ) from e

async def add_filament_color(new_color: FilamentColor, db_session: AsyncSession, commit: bool = True):
    """Insert a new filament color if the name is unique."""
    
    try:
        # 1 Verify is Filamentcolor name already exists
        query = select(FilamentColor).filter_by(name = new_color.name)
        result = await db_session.execute(query)
        existing = result.scalar_one_or_none()
        if existing:
            raise DBError(error_message="Filament color already exists", error=None, error_code="DB_FILAMENT_COLOR_ALREADY_EXISTS")
        
        db_session.add(new_color)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(new_color)
        return new_color
    except SQLAlchemyError as e:
        if commit:
            await db_session.rollback()

        raise DBError(
            error_message="Failed adding filament color",
            error=e,
            error_code="DB_ADD_FILAMENT_COLOR_FAILED",
            status_code=500,
        ) from e
async def add_printer_model(newmodel:PrinterModel,db_session: AsyncSession, commit: bool = True):
    try:
        # Verify if model already exists in the DB
        query = select(PrinterModel).filter_by(name = newmodel.name)
        result = await db_session.execute(query)
        existing = result.scalar_one_or_none()
        if existing:
            raise DBError(error_message="Printer model already exists", error=None, error_code="DB_PRINTER_MODEL_ALREADY_EXISTS")
        
        # Add the new PrinterModel instance to the DB
        db_session.add(newmodel) # Add new PrinterModel instance to table/db
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        await db_session.refresh(newmodel)
        return newmodel # Return the PrinterModel instance. Gives also the ID?
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding printer model",
            error=e,
            error_code="DB_ADD_PRINTER_MODEL_FAILED",
            status_code=500,
        ) from e

async def add_octoprint(new_octoprint: dict, session: AsyncSession, commit: bool = True):
    raspberry_id = int(new_octoprint["raspberry_id"])
    octoprint_port = int(new_octoprint["octoprint_port"])
    octoprint_name = new_octoprint["octoprint_name"]
    octoprint_api_key = new_octoprint["octoprint_api_key"]



    try:

        #1. Verify Raspberry exists
        raspberry = await Com_DB_fnct.get_raspberry_by_id(raspberry_id, session)
        if raspberry is None:
            raise WorkflowError(error_message="Raspberry not found", error=None, error_code="DB_RASPBERRY_NOT_FOUND")

        # Optional frontend consistency check if localapi_id is provided in the form.

        #2. Verify Raspberry has reached the max of 4 OctoPrint instances
        raspberry_octoprint_count = await session.execute(
            select(func.count(OctoPrintAPI.octoprint_id)).where(OctoPrintAPI.raspberry_id == raspberry_id)
        )
        if raspberry_octoprint_count.scalar_one() >= 4:
            raise WorkflowError(error_message="Raspberry capacity reached", error=None, error_code="DB_RASPBERRY_CAPACITY_REACHED")

        #3. Verify OctoPrint IP and port are not already used on this Raspberry
        existing_octoprint = await session.execute(
            select(OctoPrintAPI).where(
                and_(
                    OctoPrintAPI.raspberry_id == raspberry_id,
                    OctoPrintAPI.ip == raspberry.ip,
                    OctoPrintAPI.port == octoprint_port,
                    
                )
            )
        )

        if existing_octoprint.scalar_one_or_none():
            raise WorkflowError(error_message="OctoPrint IP and port already used", error=None, error_code="DB_OCTOPRINT_IP_PORT_ALREADY_USED")

        #4. Verify OctoPrint name is not already used on this Raspberry
        existing_octoprint_name = await session.execute(
            select(OctoPrintAPI).where(
                and_(
                    OctoPrintAPI.raspberry_id == raspberry_id,
                    OctoPrintAPI.name == octoprint_name,
                )
            )
        )

        if existing_octoprint_name.scalar_one_or_none():
            raise WorkflowError(error_message="OctoPrint name already used", error=None, error_code="DB_OCTOPRINT_NAME_ALREADY_USED")

        #5. Add an OctoPrint object to the DB
        octoprint = OctoPrintAPI(
            name=octoprint_name,
            ip=raspberry.ip,
            port=octoprint_port,
            api_key=octoprint_api_key,
            status=OctoPrintAPIStatus.INITIALIZING,
            raspberry_id=raspberry_id,
        )
        
         
        session.add(octoprint)
        if commit:
            await session.commit()
        else:
            await session.flush()
        #spool = await _create_default_spool(session, octoprint.octoprint_id)
        #if spool is None:
        #    await session.rollback()
        #    raise WorkflowError(error_message="Missing delete_octoprintspool dependencies", error=None, error_code="DB_MISSING_SPOOL_DEPENDENCIES")
        await session.refresh(octoprint)
        return octoprint

    except SQLAlchemyError as e:
        if commit:
            await session.rollback()
        raise DBError(
            error_message="Failed adding octoprint",
            error=e,
            error_code="DB_ADD_OCTOPRINT_FAILED",
            status_code=500,
        ) from e

async def add_printer_to_octoprint(newprinter: dict, session: AsyncSession, commit: bool = True):
    """printer_payload = {
                "octoprint_id": octoprint_id,
                "name": printer_name,
                "serial_port": serial_port,
                "baudrate": int(baudrate),
                "model_id": model_id,
                "position": printer_position,
            }
    """
    # 1. Get data
    
    octoprint_id = int(newprinter["octoprint_id"])
    serial_port = newprinter["serial_port"]
    printer_position = str(newprinter["position"]).strip()
    try:
        # 2. Get correspinding octopritn data
        octoprint_result = await session.execute(
            select(OctoPrintAPI).where(OctoPrintAPI.octoprint_id == octoprint_id)
        )
        octoprint = octoprint_result.scalar_one_or_none()
        if octoprint is None:
            raise DBError(error_message="OctoPrint not found", error=None, error_code="DB_OCTOPRINT_NOT_FOUND")

        # 3. Verify printer name is not already used on this OctoPrint
        existing_printer_for_octo = await session.execute(
            select(Printer.printer_id).where(Printer.octoprint_id == octoprint_id).limit(1)
        )
        if existing_printer_for_octo.scalar_one_or_none():
            raise DBError(error_message="Octoprint has already a printer", error=None, error_code="DB_OCTOPRINT_HAS_PRINTER")
    except DBError as e:
        raise

    # 4.1 Verify Serial port is allowed
    allowed_serials = {"/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyUSB2", "/dev/ttyUSB3"}
    if serial_port not in allowed_serials:
        raise DBError(error_message="Serial port not allowed", error=None, error_code="DB_SERIAL_PORT_NOT_ALLOWED")
    
    try:
        # 4.2 Verify Serial port is not already used on this OctoPrint
        serial_in_use = await session.execute(
            select(Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .where(
                and_(
                    OctoPrintAPI.raspberry_id == octoprint.raspberry_id,
                    Printer.serial_port == serial_port,
                )
            )
            .limit(1)
        )
        if serial_in_use.scalar_one_or_none():
            raise DBError(error_message="Serial port already used", error=None, error_code="DB_SERIAL_PORT_ALREADY_USED")


        raspberry_result = await session.execute(
            select(Raspberry).where(Raspberry.raspberry_id == octoprint.raspberry_id)
        )
        raspberry = raspberry_result.scalar_one_or_none()
        if raspberry is None:
            raise DBError(error_message="Raspberry not found", error=None, error_code="DB_RASPBERRY_NOT_FOUND")

        # 5. Verify Position uniqueness per LocalAPI (through Raspberry -> LocalAPI)
        existing_position = await session.execute(
            select(Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(
                and_(
                    Raspberry.localapi_id == raspberry.localapi_id,
                    Printer.position == printer_position,
                )
            )
            .limit(1)
        )
        if existing_position.scalar_one_or_none():
            raise DBError(error_message="Printer position already used", error=None, error_code="DB_PRINTER_POSITION_ALREADY_USED")
    except DBError as e:
        raise

    try:
        # 6. Add the printer to the DB
        now = datetime.now(tz=LOCAL_TZ)
        printer = Printer(
            name=newprinter["name"],
            serial_port=serial_port,
            baudrate=int(newprinter["baudrate"]),
            status=PrinterStatus.INITIALIZING,
            queue_enabled=False,
            octoprint_id=octoprint_id,
            printer_model_id=int(newprinter["model_id"]),
            end_queue=now,
            position=printer_position,
            requires_cleanup = False,
        )
        session.add(printer)
        if commit:
            await session.commit()
        else:
            await session.flush()
        await session.refresh(printer)
        return printer
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed adding printer",
            error=e,
            error_code="DB_ADD_PRINTER_FAILED",
            status_code=500,
        ) from e

async def add_printer(newprinter: dict, session: AsyncSession):
        printer_position = str(newprinter["printer_position"]).strip()

        # Step 1: Check if Octoprint/ printer exists
        # OctoPrint IP must mirror the Raspberry IP for the selected raspberry_id
        # select raspberry ip by raspberry_id

        # 1. Verify Raspberry exists
        raspberry = await Com_DB_fnct.get_raspberry_by_id(newprinter["raspberry_id"], session)
        if raspberry is None:
            return None, None, None   
        octoprint_ip = raspberry.ip


        # Unique constraints to respect:
        #   - OctoPrint: (raspberry_id, ip, port) and (raspberry_id, name)
        #   - Printer: (octoprint_id, serial_port) and (octoprint_id, name)
        #   - Printer: position must be unique within a LocalAPI
        #   - Limit: max 4 OctoPrint/printers per Raspberry
        #   - Limit: serial port must be in allowed list and unique per Raspberry

        # 2. Verify Serial port is allowed
        allowed_serials = {"/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyUSB2", "/dev/ttyUSB3"}
        if newprinter["serial_port"] not in allowed_serials:
            return None, None, "serial_invalid"

        # 3. Verify Raspberry has reached the max of 4 printers
        raspberry_printer_count = await session.execute(
            select(func.count(OctoPrintAPI.octoprint_id)).where(OctoPrintAPI.raspberry_id == newprinter["raspberry_id"])
        )
        if raspberry_printer_count.scalar_one() >= 4:
            return None, None, "raspberry_capacity"

        # 4. Verify Serial port is not already used on this Raspberry
        serial_in_use = await session.execute(
            select(Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .where(
                and_(
                    OctoPrintAPI.raspberry_id == newprinter["raspberry_id"],
                    Printer.serial_port == newprinter["serial_port"],
                )
            )
            .limit(1)
        )
        if serial_in_use.scalar_one_or_none():
            return None, None, "serial_conflict"
        
        # 5. Verify OctoPrint exists
        existing_octoprint = await session.execute(
            select(OctoPrintAPI).where(
                and_(
                    OctoPrintAPI.raspberry_id == newprinter["raspberry_id"],
                    OctoPrintAPI.ip == octoprint_ip,
                    OctoPrintAPI.port == newprinter["octoprint_port"],
                )
            )
        )
        # 6. Verify OctoPrint name is not already used on this Raspberry
        
        if existing_octoprint.scalar_one_or_none():
            return None, None, "octoprint_ip_port"

        existing_octoprint_name = await session.execute(
            select(OctoPrintAPI).where(
                and_(
                    OctoPrintAPI.raspberry_id == newprinter["raspberry_id"],
                    OctoPrintAPI.name == newprinter["printer_name"],
                )
            )
        )
        # 7. Verify Printer name is not already used on this Raspberry
        if existing_octoprint_name.scalar_one_or_none():
            return None, None, "octoprint_name"

        # 8. Verify Position uniqueness per LocalAPI (through Raspberry -> LocalAPI)
        existing_position = await session.execute(
            select(Printer.printer_id)
            .join(OctoPrintAPI, Printer.octoprint_id == OctoPrintAPI.octoprint_id)
            .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
            .where(
                and_(
                    Raspberry.localapi_id == int(newprinter["localapi_id"]),
                    Printer.position == printer_position,
                )
            )
            .limit(1)
        )
        if existing_position.scalar_one_or_none():
            return None, None, "printer_position"

        # Step 2: Add Printer (but don't commit yet!)

        now = datetime.now(tz =LOCAL_TZ)

        new_octoprint = OctoPrintAPI(
            name = newprinter["printer_name"],
            ip=octoprint_ip,
            port=newprinter["octoprint_port"],
            api_key=newprinter["octoprint_api_key"],
            status= OctoPrintAPIStatus.OFFLINE,
            raspberry_id=newprinter["raspberry_id"],
            )

        session.add(new_octoprint)
        await session.flush()
        spool = await _create_default_spool(session, new_octoprint.octoprint_id)
        if spool is None:
            await session.rollback()
            return None, None, "missing_spool_dependencies"
        
        
        new_printer = Printer(
            name=newprinter["printer_name"],
            serial_port=newprinter["serial_port"],
            baudrate=newprinter["baudrate"],
            status= PrinterStatus.OFFLINE,
            queue_enabled=False,
            octoprint_id = new_octoprint.octoprint_id,
            printer_model_id=newprinter["model_id"],
            end_queue = now,
            position = printer_position,
            
        )
        # Step 3: Add OctoPrintAPI using that ID
        
        session.add(new_printer)

        # Step 4: Final commit
        try:
            await session.commit()
        except IntegrityError as e:
            # Handle any remaining uniqueness constraint hits (printer name/serial combos)
            await session.rollback()
            return None, None, "printer_unique"

        # Optional: refresh new_printer if needed
        await session.refresh(new_printer)
        await session.refresh(new_octoprint)

        return new_octoprint, new_printer, None  # Return the ORM object, not the input dict


# --- Spool defaults ---
async def _create_default_spool(session: AsyncSession, octoprint_id: int) -> FilamentSpool | None:
    filament_type = (
        await session.execute(select(FilamentType).order_by(FilamentType.filament_type_id.asc()).limit(1))
    ).scalar_one_or_none()
    filament_color = (
        await session.execute(select(FilamentColor).order_by(FilamentColor.filament_color_id.asc()).limit(1))
    ).scalar_one_or_none()
    if filament_type is None or filament_color is None:
        return None
    spool = FilamentSpool(
        filament_type_id=filament_type.filament_type_id,
        filament_color_id=filament_color.filament_color_id,
        filament_grams=0,
        status="available",
        plugin_actif=False,
        octoprint_id=octoprint_id,
    )
    session.add(spool)
    await session.flush()
    return spool
# --- Delete resources ---


async def delete_filament_spool(filament_spool_id:int,db_session: AsyncSession, commit: bool = True):
    try:
        # 1. Verify if filament spool exists
        result = await db_session.execute(
            select(FilamentSpool)
            .where(FilamentSpool.filament_spool_id == filament_spool_id)
        )
        filament_spool: Optional[FilamentSpool] = result.scalar_one_or_none()
        if not filament_spool:
            raise DBError(error_message="Filament spool not found", error=None, error_code="DB_FILAMENT_SPOOL_NOT_FOUND")

        # 2. Delete the filament spool
        await db_session.delete(filament_spool)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        if commit:
            await db_session.rollback()
        raise DBError(error_message="Failed deleting filament spool", error=e, error_code="DB_DELETE_FILAMENT_SPOOL_FAILED", status_code=500) from e


async def delete_printer(printer_id:int,db_session: AsyncSession, commit: bool = True):
    try:
        # 1. Verify if printer exists
        result = await db_session.execute(
            select(Printer)
            .where(Printer.printer_id == printer_id)
        )
        printer: Optional[Printer] = result.scalar_one_or_none()
        # 2. If printer does not exist, return False
        if not printer:
            return False

        # 3. Delete only the printer
        await db_session.delete(printer)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()

        return True
    except Exception as e:
        return False

async def delete_octoprint(octoprint_id:int,db_session: AsyncSession, commit: bool = True):
    try:
        result = await db_session.execute(
            select(OctoPrintAPI)
            .options(
                selectinload(OctoPrintAPI.printer),
                selectinload(OctoPrintAPI.spool),
            )
            .where(OctoPrintAPI.octoprint_id == octoprint_id)
        )
        octoprint: Optional[OctoPrintAPI] = result.scalar_one_or_none()
        if not octoprint:
            raise DBError(error_message="Octoprint not found", error=None, error_code="DB_OCTOPRINT_NOT_FOUND")
        #if octoprint.printer is not None:
            #return "linked_printer"
        #if octoprint.spool is not None:
            #return "linked_spool"

        await db_session.delete(octoprint)
        if commit:
            await db_session.commit()
        else:
            await db_session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed deleting octoprint",
            error=e,
            error_code="DB_DELETE_OCTOPRINT_FAILED",
            status_code=500,
        ) from e

async def delete_raspberry(session:AsyncSession,  raspberry_id:int,commit:bool = True):
    """
    1. Verify if raspberry exists
    2. If raspberry does not exist, raise error
    3. Delete the raspberry
    4. Return True
    """
    try:
        
        # 1. Verify if raspberry exists
        stmt = (
            select(Raspberry)
            .options(selectinload(Raspberry.octoprints).selectinload(OctoPrintAPI.printer))
            .filter_by(raspberry_id=raspberry_id)
        )
        result = await session.execute(stmt)
        raspberry = result.scalar_one_or_none()
        
        # 2. If raspberry does not exist, return False
        if raspberry is None:
            raise DBError(error_message="Raspberry not found", error=None, error_code="DB_RASPBERRY_NOT_FOUND")

        # 2. Delete corresponding children objects
        for octo in raspberry.octoprints:
            if octo.printer:
                await session.delete(octo.printer)
                await session.flush()
            await session.delete(octo)
            await session.flush()

        # 3. Delete the raspberry
        await session.delete(raspberry)
        if commit:
            await session.commit()
        else:
            await session.flush()
        return True
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed deleting raspberry",
            error=e,
            error_code="DB_DELETE_RASPBERRY_FAILED",
            status_code=500,
        ) from e
async def delete_localapi(session: AsyncSession, localapi_id: int) -> bool:
    """
    Delete a LocalAPI by ID. Robot arms are removed first (ORM); DB may also use ON DELETE CASCADE.
    """
    try:
        
        stmt = (
            select(LocalAPI)
            .options(
                selectinload(LocalAPI.arms),
                selectinload(LocalAPI.raspberries)
                .options(
                    selectinload(Raspberry.octoprints)
                    .options(
                        selectinload(OctoPrintAPI.printer),
                        selectinload(OctoPrintAPI.spool),
                    )
                )
            )
            .where(LocalAPI.localapi_id == localapi_id)
        )
        result = await session.execute(stmt)
        localapi = result.scalar_one_or_none()
        
        if localapi is None:
            raise DBError(
                error_message="LocalAPI not found",
                error=None,
                error_code="DB_LOCALAPI_NOT_FOUND",
                status_code=404,
            )

        for arm in list(localapi.arms):
            await session.delete(arm)
        await session.flush()

        for rasp in list(localapi.raspberries):
            for octo in list(rasp.octoprints):
                if octo.spool:
                    await session.delete(octo.spool)
                    await session.flush()
                if octo.printer:
                    await session.delete(octo.printer)
                    await session.flush()
            await session.delete(rasp)
            await session.flush()
        await session.flush()

        await session.delete(localapi)
        await session.commit()
        return True
    except SQLAlchemyError as e:
        print("Error deleting localapi: ", e)
        raise DBError(
            error_message="Failed to delete localapi",
            error_code="DB_DELETE_LOCALAPI_ROW_FAILED",
            status_code=500,
            error=e,      
        
        ) from e
async def get_spool_octoprint_id(filament_spool_id: int, db_session: AsyncSession) -> Optional[int]:
    try:
        stmt = (
            select(FilamentSpool.octoprint_id)
            .where(FilamentSpool.filament_spool_id == filament_spool_id)
            .limit(1)
        )
        result = await db_session.execute(stmt)
        octoprint_id = result.scalar_one_or_none()
        if octoprint_id is None:
            raise DBError(error_message="Spool octoprint id not found", error=None, error_code="DB_SPOOL_OCTOPRINT_ID_NOT_FOUND")
        return octoprint_id
    except SQLAlchemyError as e:
        raise DBError(
            error_message="Failed getting spool octoprint id",
            error=e,
            error_code="DB_GET_SPOOL_OCTOPRINT_ID_FAILED",
            status_code=500,
        ) from e