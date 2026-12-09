
# PIP LIBS
from fastapi import Depends 
from fastapi.encoders import jsonable_encoder

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, load_only
from sqlalchemy import update, select, delete
from typing import Any, List, Dict
import os
import base64
from datetime import datetime, timedelta, timezone
import json

# APP LIBS
import utils.email_service as email_service
from config import  get_async_session, LOCAL_TZ
from models.data_models import ConnectionStatus

# COMMON LIBS
from common.backend_common.tables import (
    AllSystemDataLog,
    LocalAPI,
    OctoPrintAPI,
    Printer,
    Queue,
    Arm,
    FilamentType,
    FilamentSpool,
    Raspberry,
    PrinterModel,
    FilamentColor,
    Job,
    File,
    LocalAPIStatus,
    RaspberryStatus,
    OctoPrintAPIStatus,
    PrinterStatus,
    JobStatus,
    QueueStatus,
    CleanupStatus,
    ArmStatus,
)
from common.backend_common.custom_exceptions import DBError, WorkflowError



# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================


# ***
# LocalAPI SETUP + Verification LOOP
# ***

# ============================================================================
# LOCALAPI SETUP PAYLOAD
# ============================================================================
async def fetch_localapi_setup_v3(localapi_id: int, db_session: AsyncSession) -> list[dict[str, Any]]:
    try:
        query = (
            select(LocalAPI)
            .options(
                load_only(
                    LocalAPI.localapi_id,
                    LocalAPI.name,
                    LocalAPI.ip,
                    LocalAPI.status,
                    LocalAPI.last_activity,
                ),

                selectinload(LocalAPI.raspberries)
                .options(
                    load_only(
                        Raspberry.raspberry_id,
                        Raspberry.name,
                        Raspberry.ip,
                        Raspberry.status,
                        Raspberry.last_activity,
                    ),

                    selectinload(Raspberry.octoprints)
                    .options(
                        load_only(
                            OctoPrintAPI.octoprint_id,
                            OctoPrintAPI.name,
                            OctoPrintAPI.ip,
                            OctoPrintAPI.port,
                            OctoPrintAPI.api_key,
                            OctoPrintAPI.status,
                            OctoPrintAPI.last_activity,
                            OctoPrintAPI.errors,
                            OctoPrintAPI.raspberry_id,
                        ),

                        selectinload(OctoPrintAPI.printer)
                        .options(
                            load_only(
                                Printer.printer_id,
                                Printer.name,
                                Printer.serial_port,
                                Printer.baudrate,
                                Printer.status,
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

                            selectinload(Printer.current_queue_entry)
                            .options(
                                load_only(
                                    Queue.queue_id,
                                    Queue.job_id,
                                    Queue.status,
                                ),
                                selectinload(Queue.job)
                                .options(
                                    load_only(
                                        Job.job_id,
                                        Job.file_id,
                                    ),
                                    selectinload(Job.file)
                                    .options(
                                        load_only(
                                            File.filename,
                                            File.path,
                                        )
                                    ),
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
                    ),
                ),
            )
            .where(LocalAPI.localapi_id == localapi_id)
        )

        result = await db_session.execute(query)
        localapi_objects = result.scalars().unique().all()
        return localapi_objects
    except Exception as e:
        raise DBError(
            error_message="Failed fetching localapi setup",
            error=e,
            error_code="DB_FETCH_LOCALAPI_SETUP_FAILED",
        ) from e


async def format_localapi_setup_data(localapi_objects) :
    formatted_data: list[dict[str, Any]] = []
    try:
        for localapi_obj in localapi_objects:
            for raspberry in localapi_obj.raspberries:
                raspberry_payload: dict[str, Any] = {
                    "raspberry_id": raspberry.raspberry_id,
                    "ip": raspberry.ip,
                    "name": raspberry.name,
                    "octoprints": [],
                }

                for octoprint in raspberry.octoprints:
                    octoprint_payload: dict[str, Any] = {
                        "octoprint_id": octoprint.octoprint_id,
                        "octoprint_ip": octoprint.ip,
                        "octoprint_port": octoprint.port,
                        "octoprint_api_key": octoprint.api_key,
                        "printer": None,
                        "filament": None,
                        "job": None,
                    }

                    printer = octoprint.printer
                    if printer is not None:
                        octoprint_payload["printer"] = {
                            "printer_id": printer.printer_id,
                            "printer_name": printer.name,
                            "position": printer.position,
                            "serial_port": printer.serial_port,
                            "baudrate": printer.baudrate,
                        }

                    spool = octoprint.spool
                    if spool is not None:
                        octoprint_payload["filament"] = {
                            "filament_type": spool.filament_type.name if spool.filament_type else None,
                            "filament_color": spool.filament_color.name if spool.filament_color else None,
                            "filament_remaining_grams": int(spool.filament_grams or 0),
                        }

                        queue_entry = printer.current_queue_entry
                        job = queue_entry.job if queue_entry is not None else None
                        file_row = job.file if job is not None else None

                        file_bytes_b64: str | None = None
                        if file_row is not None and file_row.path:
                            try:
                                with open(file_row.path, "rb") as gcode_file:
                                    file_bytes_b64 = base64.b64encode(gcode_file.read()).decode("utf-8")
                            except OSError:
                                # Keep setup payload usable even if file is missing on disk.
                                file_bytes_b64 = None

                        if job is not None:
                            octoprint_payload["job"] = {
                                "job_id": job.job_id,
                                "name": file_row.filename if file_row else "",
                                "file_name": file_row.filename if file_row else "",
                                "file_bytes": file_bytes_b64,
                            }

                    raspberry_payload["octoprints"].append(octoprint_payload)

                formatted_data.append(raspberry_payload)

        return formatted_data
    except Exception as e:
        raise WorkflowError(
            error_message="Failed formatting localapi setup data",
            error=e,
            error_code="DB_FORMAT_LOCALAPI_SETUP_DATA_FAILED",
        ) from e


# ============================================================================
# ACTIVITY CHECKS
# ============================================================================
def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    # In this project, timestamps are typically written using LOCAL_TZ (see save_* functions),
    # but SQLite/SQLAlchemy can sometimes round-trip them as naive datetimes.
    # Treat naive datetimes as LOCAL_TZ and convert to UTC for comparisons.
    if dt.tzinfo is None:
        return dt.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_offline_by_activity(last_activity: datetime | None, threshold: datetime) -> bool:
    activity_utc = _as_utc(last_activity)
    return activity_utc is None or activity_utc < threshold


async def get_all_activities(db_session: AsyncSession):
    # Keep hierarchical shape, but only fetch activity-related fields.
    try:
        stmt = (
            select(LocalAPI)
            .options(
                load_only(
                    LocalAPI.localapi_id,
                    LocalAPI.name,
                    LocalAPI.ip,
                    LocalAPI.port,
                    LocalAPI.status,
                    LocalAPI.last_activity,
                ),
                selectinload(LocalAPI.raspberries)
                .options(
                    load_only(
                        Raspberry.raspberry_id,
                        Raspberry.name,
                        Raspberry.ip,
                        Raspberry.status,
                        Raspberry.last_activity,
                    ),
                    selectinload(Raspberry.octoprints)
                    .options(
                        load_only(
                            OctoPrintAPI.octoprint_id,
                            OctoPrintAPI.name,
                            OctoPrintAPI.ip,
                            OctoPrintAPI.port,
                            OctoPrintAPI.status,
                            OctoPrintAPI.last_activity,
                        ),
                        selectinload(OctoPrintAPI.printer)
                        .options(
                            load_only(
                                Printer.printer_id,
                                Printer.name,
                                Printer.serial_port,
                                Printer.position,
                                Printer.status,
                                Printer.last_activity,
                            )
                        ),
                    ),
                )
            )
        )
        result = await db_session.execute(stmt)
        localapis = result.scalars().all()
        
        return(localapis)
    except Exception as e:
        raise DBError(
            error_message="Failed getting all activities",
            error=e,
            error_code="DB_GET_ALL_ACTIVITIES_FAILED",
        ) from e


async def check_activities(db_session: AsyncSession):
    """
    Mark entities offline if last_activity is older than 10 seconds and print/return a summary.
    Entities checked: LocalAPI, Raspberry, OctoPrint, Printer, Arm.
    """
    try:
        inactivity_seconds = 10
        now_utc = datetime.now(timezone.utc)
        threshold = now_utc - timedelta(seconds=inactivity_seconds)
        updates_made = False
        offline_components: list[dict[str, Any]] = []
    except Exception as e:
        raise WorkflowError(
            error_message="Failed calculating activities threshold",
            error=e,
            error_code="DB_CALCULATE_ACTIVITIES_THRESHOLD_FAILED",
        ) from e
    localapis = await get_all_activities(db_session=db_session)
    
    # CHECK HIERARCHY
    try: 
        for localapi in localapis:

            localapi_is_offline = _is_offline_by_activity(localapi.last_activity, threshold)
            if localapi_is_offline:
                if localapi.status != LocalAPIStatus.OFFLINE:
                    offline_components.append(
                        {
                            "type": "localapi",
                            "id": localapi.localapi_id,
                            "name": getattr(localapi, "name", None),
                            "ip": getattr(localapi, "ip", None),
                            "port": getattr(localapi, "port", None),
                            "last_activity": localapi.last_activity,
                        }
                    )
                    localapi.status = LocalAPIStatus.OFFLINE
                    updates_made = True
            for raspberry in localapi.raspberries:        
                if raspberry in localapi.raspberries:
                    raspberry_is_offline = _is_offline_by_activity(raspberry.last_activity, threshold)
                    if raspberry_is_offline:
                        if raspberry.status != RaspberryStatus.OFFLINE:
                            offline_components.append(
                                {
                                    "type": "raspberry",
                                    "id": raspberry.raspberry_id,
                                    "name": getattr(raspberry, "name", None),
                                    "ip": getattr(raspberry, "ip", None),
                                    "last_activity": raspberry.last_activity,
                                    "localapi_id": localapi.localapi_id,
                                    "localapi_name": getattr(localapi, "name", None),
                                }
                            )
                            raspberry.status = RaspberryStatus.OFFLINE
                            updates_made = True
                    
                    for octoprint in raspberry.octoprints:
                        octoprint_is_offline = _is_offline_by_activity(octoprint.last_activity, threshold)
                        if octoprint_is_offline:
                            if octoprint.status != OctoPrintAPIStatus.OFFLINE:
                                offline_components.append(
                                    {
                                        "type": "octoprint",
                                        "id": octoprint.octoprint_id,
                                        "name": getattr(octoprint, "name", None),
                                        "ip": getattr(octoprint, "ip", None),
                                        "port": getattr(octoprint, "port", None),
                                        "last_activity": octoprint.last_activity,
                                        "localapi_id": localapi.localapi_id,
                                        "localapi_name": getattr(localapi, "name", None),
                                        "raspberry_id": raspberry.raspberry_id,
                                        "raspberry_name": getattr(raspberry, "name", None),
                                    }
                                )
                                octoprint.status = OctoPrintAPIStatus.OFFLINE
                                updates_made = True

                            if octoprint.printer is not None:
                                printer_is_offline = _is_offline_by_activity(octoprint.printer.last_activity, threshold)
                                if printer_is_offline:
                                    if octoprint.printer.status != PrinterStatus.OFFLINE:
                                        offline_components.append(
                                            {
                                                "type": "printer",
                                                "id": octoprint.printer.printer_id,
                                                "name": getattr(octoprint.printer, "name", None),
                                                "serial_port": getattr(octoprint.printer, "serial_port", None),
                                                "position": getattr(octoprint.printer, "position", None),
                                                "last_activity": octoprint.printer.last_activity,
                                                "localapi_id": localapi.localapi_id,
                                                "localapi_name": getattr(localapi, "name", None),
                                                "raspberry_id": raspberry.raspberry_id,
                                                "raspberry_name": getattr(raspberry, "name", None),
                                                "octoprint_id": octoprint.octoprint_id,
                                                "octoprint_name": getattr(octoprint, "name", None),
                                                "ip": getattr(octoprint, "ip", None),
                                                "port": getattr(octoprint, "port", None),
                                            }
                                        )
                                        octoprint.printer.status = PrinterStatus.OFFLINE
                                        updates_made = True
    except Exception as e:
        raise WorkflowError(
            error_message="Failed checking activities",
            error=e,
            error_code="DB_CHECK_ACTIVITIES_FAILED",
        ) from e
    # CHECK ARM STATUS
    try:
        arm_result = await db_session.execute(select(Arm))
        arms = arm_result.scalars().all()
        for arm in arms:
            arm_is_offline = _is_offline_by_activity(arm.last_activity, threshold)
            if arm_is_offline:
                if arm.status != ArmStatus.OFFLINE:
                    offline_components.append(
                        {
                            "type": "arm",
                            "id": arm.arm_id,
                            "port": getattr(arm, "port", None),
                            "last_activity": arm.last_activity,
                        }
                    )
                    arm.status = ArmStatus.OFFLINE
                    updates_made = True
    except Exception as e:
        raise WorkflowError(
            error_message="Failed checking arm status",
            error=e,
            error_code="DB_CHECK_ARM_STATUS_FAILED",
        ) from e

    try:
        if updates_made:
            await db_session.commit()
            admin_email = os.getenv("ADMIN_EMAIL")
            if admin_email and offline_components:
                try:
                    pass
                    """await email_service.send_components_offline_email(
                        admin_email,
                        offline_components,
                        inactivity_seconds=inactivity_seconds,
                        threshold_utc=threshold,
                        now_utc=now_utc,
                        display_tz=LOCAL_TZ,
                        assume_naive_tz=LOCAL_TZ,
                    )"""
                except Exception as e:
                    pass
    except Exception as e:
        raise WorkflowError(
            error_message="Failed sending offline email",
            error=e,
            error_code="DB_SEND_OFFLINE_EMAIL_FAILED",
        ) from e
    return localapis


# ============================================================================
# CLEANUP / MAINTENANCE
# ============================================================================
async def cleanup_expired_jobs(db_session: AsyncSession) -> int:
    """
    Delete jobs whose job_accepted_expires is earlier than now.
    For each expired job, deletes the associated Queue, Job, and File rows.
    Returns the number of jobs deleted.
    """
    # Use naive datetime for comparison (job_accepted_expires is stored/returned as naive)
    now_naive = datetime.now(LOCAL_TZ).replace(tzinfo=None)

    # Find expired jobs (job_accepted_expires < now, and not None)
    stmt = select(Job.job_id, Job.file_id).where(
        Job.job_accepted_expires.isnot(None),
        Job.job_accepted_expires < now_naive,
    )
    result = await db_session.execute(stmt)
    expired_rows = result.all()

    if not expired_rows:
        return 0

    expired_job_ids = [r[0] for r in expired_rows]
    file_ids_to_delete = [r[1] for r in expired_rows if r[1] is not None]

    # Delete in FK order: Queue (references Job) -> Job -> File
    await db_session.execute(delete(Queue).where(Queue.job_id.in_(expired_job_ids)))
    await db_session.execute(delete(Job).where(Job.job_id.in_(expired_job_ids)))
    if file_ids_to_delete:
        await db_session.execute(delete(File).where(File.file_id.in_(file_ids_to_delete)))

    await db_session.commit()
    return len(expired_job_ids)


### ***
# Data LOOP + ConnectionStatus Loop 
# *** 
"""async def save_connection_status(
    connection_status: List[ConnectionStatus],
    db_session: AsyncSession,
) -> Dict[str, Any]:

    now = datetime.now(LOCAL_TZ)
    updated = 0
    missing: List[Dict[str, Any]] = []

    try:
        for st in connection_status:
            # Eager-load the related printer to avoid extra round-trips
            result = await db_session.execute(
                select(OctoPrintAPI)
                .options(selectinload(OctoPrintAPI.printer))
                .where(
                    OctoPrintAPI.octoprint_id == st.octoprint_id
                    
                )
            )
            octo = result.scalar_one_or_none()

            if octo is None:
                # No row found for this (ip, port)
                missing.append({"id": st.octoprint_id})
                continue

            # --- Update OctoPrintAPI row
            # Normalize to lowercase if you want consistent values
            octo.status = (st.octoprint_status or "").lower()
            octo.last_activity = now
            octo.errors = st.error  # None clears previous error

            # --- Update related Printer row (if present)
            if octo.printer is not None:
                octo.printer.status = (st.printer_status or "").lower()
                octo.printer.last_activity = now

            updated += 1

        await db_session.commit()
        return {"updated": updated, "missing": missing, "timestamp": now.isoformat()}

    except Exception:
        # Keep DB consistent if something blows up mid-batch
        await db_session.rollback()
        raise"""


# ============================================================================
# TELEMETRY INGEST
# ============================================================================
def _as_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except Exception:
        return None


def _as_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if text else None


def _should_update_activity(status: str | None) -> bool:
    # Keep existing timestamp when an object is offline.
    return status != "offline"


# UNUSED: Only referenced in commented telemetry_endpoints code. Active path uses store_telemetry_payload.
# async def save_hierarchical_telemetry_payload_log(
#     payload: Dict[str, Any],
#     *,
#     localapi_ip: str,
#     db_session: AsyncSession,
# ) -> Dict[str, Any]:
#     """
#     Save one raw hierarchical telemetry payload row in AllSystemDataLogs.
#     """
#     localapi_id_result = await db_session.execute(
#         select(LocalAPI.localapi_id).where(LocalAPI.ip == localapi_ip).limit(1)
#     )
#     localapi_id = localapi_id_result.scalar_one_or_none()
#     if localapi_id is None:
#         raise ValueError(f"No LocalAPI found for IP '{localapi_ip}'")
#
#     # Save complete payload as text in AllSystemDataLogs.data.
#     raw_payload = str(payload)
#     now = datetime.now(LOCAL_TZ)
#     db_session.add(
#         AllSystemDataLog(
#             localapi_id=localapi_id,
#             datetime=now,
#             data=raw_payload,
#         )
#     )
#     return {"logged": 1, "localapi_id": localapi_id}


async def store_telemetry_payload(
    payload: Dict[str, Any],
    *,
    localapi_ip: str,
    db_session: AsyncSession,
) -> Dict[str, Any]:
    """
    Store HierarchicalTelemetryPayload data into LocalAPI, Arm, Raspberry, OctoPrintAPI,
    Printer, FilamentSpool, and Queue tables.
    Payload shape: localapi_status, arm, raspberries[] -> octoprints[] -> printer/job/filament
    """
    now = datetime.now(LOCAL_TZ)

    # Load LocalAPI with full hierarchy (two paths: printer and spool must be separate)
    result = await db_session.execute(
        select(LocalAPI)
        .options(
            selectinload(LocalAPI.raspberries)
            .selectinload(Raspberry.octoprints)
            .selectinload(OctoPrintAPI.printer),
            selectinload(LocalAPI.raspberries)
            .selectinload(Raspberry.octoprints)
            .selectinload(OctoPrintAPI.spool),
        )
        .where(LocalAPI.ip == localapi_ip)
    )
    localapi = result.scalar_one_or_none()
    if localapi is None:
        raise ValueError(f"No LocalAPI found for IP '{localapi_ip}'")

    # LocalAPI - do not overwrite status when it is "blocked" (Queue API is source of truth)
    if str(localapi.status or "").lower() != "blocked":
        localapi.status = _as_str(payload.get("localapi_status")) or "online"
    if _should_update_activity(localapi.status):
        localapi.last_activity = now

    # Arm
    arm_data = payload.get("arm")
    if isinstance(arm_data, dict):
        arm_row = (await db_session.execute(select(Arm).limit(1))).scalar_one_or_none()
        if arm_row:
            arm_row.status = _as_str(arm_data.get("status")) or arm_row.status
            if _should_update_activity(arm_row.status):
                arm_row.last_activity = now
            cleanup = arm_data.get("cleanup_job")
            if isinstance(cleanup, dict):
                arm_row.current_cleanup_id = _as_int(cleanup.get("cleanup_id"))

    # Raspberry -> OctoPrint -> Printer, Filament, Queue
    raspberries_data = payload.get("raspberries") or []
    raspberries_by_id = {r.raspberry_id: r for r in localapi.raspberries}
    octoprints_by_id: Dict[int, OctoPrintAPI] = {}
    for r in localapi.raspberries:
        for o in r.octoprints:
            octoprints_by_id[o.octoprint_id] = o

    for rp in raspberries_data:
        if not isinstance(rp, dict):
            continue
        rid = _as_int(rp.get("raspberry_id"))
        raspberry = raspberries_by_id.get(rid) if rid is not None else None
        if raspberry is None:
            continue

        raspberry.status = _as_str(rp.get("status")) or "online"
        if _should_update_activity(raspberry.status):
            raspberry.last_activity = now

        for op in rp.get("octoprints") or []:
            if not isinstance(op, dict):
                continue
            oid = _as_int(op.get("octoprint_id"))
            octoprint = octoprints_by_id.get(oid) if oid is not None else None
            if octoprint is None:
                continue

            octoprint.status = _as_str(op.get("status")) or octoprint.status
            if _should_update_activity(octoprint.status):
                octoprint.last_activity = now

            printer = octoprint.printer
            pdata = op.get("printer")
            if printer and isinstance(pdata, dict):
                # Do not overwrite printer status when it is "blocked" (Queue API is source of truth)
                if str(printer.status or "").lower() != "blocked":
                    printer.status = _as_str(pdata.get("status")) or printer.status
                printer.bed_temperature_c = _as_float(pdata.get("bed_temperature"))
                printer.extruder_temperature_c = _as_float(pdata.get("tool_temperature"))
                if _should_update_activity(printer.status):
                    printer.last_activity = now

            fdata = op.get("filament")
            if octoprint.spool and isinstance(fdata, dict):
                octoprint.spool.filament_grams = int(_as_float(fdata.get("filament_grams_remaining")) or 0)

            jdata = op.get("job")
            if printer and isinstance(jdata, dict):
                jid = _as_int(jdata.get("job_id"))
                if jid is not None:
                    queue_row = (await db_session.execute(
                        select(Queue).where(
                            Queue.printer_id == printer.printer_id,
                            Queue.job_id == jid,
                        )
                    )).scalar_one_or_none()
                    if queue_row:
                        queue_row.print_time_left = _as_int(jdata.get("print_time_left"))
                        queue_row.print_time = _as_int(jdata.get("print_time"))
                        queue_row.percentage_done = _as_float(jdata.get("percentage_done")) or 0.0

    await db_session.commit()
    return {"stored": 1, "localapi_id": localapi.localapi_id, "timestamp": now.isoformat()}


# UNUSED: Only referenced in commented telemetry_endpoints code. Active path uses store_telemetry_payload.
# async def save_hierarchical_telemetry_payload(
#     payload: Dict[str, Any],
#     *,
#     localapi_ip: str,
#     db_session: AsyncSession,
# ) -> Dict[str, Any]:
#     """
#     Persist hierarchical telemetry payload coming from api_local v2.
#
#     Payload shape:
#       localapi -> raspberries[] -> octoprints[] -> printer/job/filament
#       arm.status + arm.cleanup_job.cleanup_id
#     """
#
#     # 0. Get current timestamp
#     now = datetime.now(LOCAL_TZ)
#
#     # 1. Initialize updated and missing dictionaries
#     updated = {
#         "localapi": 0,
#         "arm": 0,
#         "raspberries": 0,
#         "octoprints": 0,
#         "printers": 0,
#         "queues": 0,
#         "all_system_data_logs": 0,
#     }
#     missing: Dict[str, List[int]] = {
#         "raspberry_ids": [],
#         "octoprint_ids": [],
#         "printer_ids": [],
#         "queue_job_ids": [],
#     }
#
#     # 2. Resolve sender LocalAPI from request IP and load full hierarchy once.
#     localapi_result = await db_session.execute(
#         select(LocalAPI)
#         .options(
#             selectinload(LocalAPI.raspberries)
#             .selectinload(Raspberry.octoprints)
#             .selectinload(OctoPrintAPI.printer)
#         )
#         .where(LocalAPI.ip == localapi_ip)
#     )
#     localapi_row = localapi_result.scalar_one_or_none()
#     if localapi_row is None:
#         raise ValueError(f"No LocalAPI found for IP '{localapi_ip}'")
#     print("localapi_row", localapi_row)
#
#     # 3. Update LocalAPI status and last activity.
#     # Do not overwrite when status is "blocked" (Queue API is source of truth)
#     if str(localapi_row.status or "").lower() != "blocked":
#         localapi_row.status = _as_str(payload.get("localapi_status")) or "online"
#     if _should_update_activity(localapi_row.status):
#         localapi_row.last_activity = now
#     updated["localapi"] = 1
#     """log_result = await save_hierarchical_telemetry_payload_log(
#         payload=payload,
#         localapi_ip=localapi_ip,
#         db_session=db_session,
#     )"""
#     #updated["all_system_data_logs"] = log_result.get("logged", 0)
#
#     # 4. Update Raspberry status and last activity.
#     raspberries_by_id: Dict[int, Raspberry] = {
#         raspberry.raspberry_id: raspberry for raspberry in localapi_row.raspberries
#     }
#
#
#     # 5. Update OctoPrint status and last activity.
#     octoprints_by_id: Dict[int, OctoPrintAPI] = {}
#     for raspberry in localapi_row.raspberries:
#         for octoprint in raspberry.octoprints:
#             octoprints_by_id[octoprint.octoprint_id] = octoprint
#
#     # Optional arm status update.
#     arm_payload = payload.get("arm")
#     if isinstance(arm_payload, dict):
#         # Read only arm_id (not whole ORM row) to avoid datetime parsing issues on bad legacy data.
#         arm_id_result = await db_session.execute(select(Arm.arm_id).limit(1))
#         arm_id = arm_id_result.scalar_one_or_none()
#         if arm_id is not None:
#             arm_status = _as_str(arm_payload.get("status"))
#             cleanup_payload = arm_payload.get("cleanup_job")
#             values: Dict[str, Any] = {}
#             if arm_status is not None:
#                 values["status"] = arm_status
#                 if _should_update_activity(arm_status):
#                     values["last_activity"] = now
#             if isinstance(cleanup_payload, dict):
#                 values["current_cleanup_id"] = _as_int(cleanup_payload.get("cleanup_id"))
#             if values:
#                 await db_session.execute(
#                     update(Arm)
#                     .where(Arm.arm_id == arm_id)
#                     .values(**values)
#                 )
#                 updated["arm"] = 1
#
#     raspberries_payload = payload.get("raspberries")
#     if not isinstance(raspberries_payload, list):
#         await db_session.commit()
#         return {"updated": updated, "missing": missing, "timestamp": now.isoformat()}
#
#     for raspberry_payload in raspberries_payload:
#         if not isinstance(raspberry_payload, dict):
#             continue
#
#         raspberry_id = _as_int(raspberry_payload.get("raspberry_id"))
#         if raspberry_id is None:
#             continue
#
#         raspberry_row = raspberries_by_id.get(raspberry_id)
#         if raspberry_row is None:
#             missing["raspberry_ids"].append(raspberry_id)
#             continue
#
#         raspberry_status = _as_str(raspberry_payload.get("status")) or "online"
#         raspberry_row.status = raspberry_status
#         if _should_update_activity(raspberry_status):
#             raspberry_row.last_activity = now
#         updated["raspberries"] += 1
#
#         octoprints_payload = raspberry_payload.get("octoprints")
#         if not isinstance(octoprints_payload, list):
#             continue
#
#         for octoprint_payload in octoprints_payload:
#             if not isinstance(octoprint_payload, dict):
#                 continue
#
#             octoprint_id = _as_int(octoprint_payload.get("octoprint_id"))
#             if octoprint_id is None:
#                 continue
#
#             octoprint_row = octoprints_by_id.get(octoprint_id)
#             if octoprint_row is None or octoprint_row.raspberry_id != raspberry_id:
#                 missing["octoprint_ids"].append(octoprint_id)
#                 continue
#
#             octoprint_status = _as_str(octoprint_payload.get("status")) or octoprint_row.status
#             octoprint_row.status = octoprint_status
#             if _should_update_activity(octoprint_status):
#                 octoprint_row.last_activity = now
#             updated["octoprints"] += 1
#
#             printer_row = octoprint_row.printer
#             printer_payload = octoprint_payload.get("printer")
#             filament_payload = octoprint_payload.get("filament")
#             # Do not overwrite printer status when it is "blocked" (Queue API is source of truth)
#             if printer_row is not None and isinstance(printer_payload, dict):
#                 if str(printer_row.status or "").lower() != "blocked":
#                     printer_row.status = _as_str(printer_payload.get("status")) or printer_row.status
#             if printer_row is None:
#                 printer_id_from_payload = None
#                 if isinstance(printer_payload, dict):
#                     printer_id_from_payload = _as_int(printer_payload.get("printer_id"))
#                 if printer_id_from_payload is not None:
#                     missing["printer_ids"].append(printer_id_from_payload)
#                 continue
#
#             if isinstance(printer_payload, dict):
#                 printer_row.bed_temperature_c = _as_float(printer_payload.get("bed_temperature"))
#                 printer_row.extruder_temperature_c = _as_float(printer_payload.get("tool_temperature"))
#             if _should_update_activity(printer_row.status):
#                 printer_row.last_activity = now
#
#             if isinstance(filament_payload, dict) and octoprint_row.spool is not None:
#                 octoprint_row.spool.filament_grams = int(
#                     _as_float(filament_payload.get("filament_grams_remaining")) or 0
#                 )
#             updated["printers"] += 1
#
#             job_payload = octoprint_payload.get("job")
#             if not isinstance(job_payload, dict):
#                 continue
#             job_id = _as_int(job_payload.get("job_id"))
#             if job_id is None:
#                 continue
#
#             queue_row_result = await db_session.execute(
#                 select(Queue).where(
#                     Queue.printer_id == printer_row.printer_id,
#                     Queue.job_id == job_id,
#                 )
#             )
#             queue_row = queue_row_result.scalar_one_or_none()
#             if queue_row is None:
#                 missing["queue_job_ids"].append(job_id)
#                 continue
#
#             queue_row.print_time_left = _as_int(job_payload.get("print_time_left"))
#             queue_row.print_time = _as_int(job_payload.get("print_time"))
#             queue_row.percentage_done = _as_float(job_payload.get("percentage_done")) or 0.0
#             updated["queues"] += 1
#
#     await db_session.commit()
#     return {"updated": updated, "missing": missing, "timestamp": now.isoformat()}

