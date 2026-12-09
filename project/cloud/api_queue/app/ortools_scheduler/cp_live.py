# -*- coding: utf-8 -*-
"""Live-queue adapter: map DB farm state onto the CP (normal) solver and write the schedule back."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from common.backend_common.custom_exceptions import WorkflowError
from common.backend_common.flow_log import err, ok, warn
from common.backend_common.tables import (
    Arm,
    ArmStatus,
    CleanupStatus,
    CleanupTask,
    FilamentColor as DbFilamentColor,
    FilamentSpool,
    FilamentType as DbFilamentType,
    Job as DbJob,
    JobStatus as DbJobStatus,
    OctoPrintAPI,
    Printer as DbPrinter,
    PrinterBlockedReason,
    PrinterModel,
    PrinterStatus as DbPrinterStatus,
    Queue as DbQueue,
    QueueStatus,
    Raspberry,
)
from config import LOCAL_TZ, TIME_ROBOT_ARM, AsyncSessionLocal
from ortools_scheduler.new_cp_solver import (
    DEFAULT_REMOVAL_TIME_MIN,
    FilamentColor,
    FilamentType,
    Job as CpJob,
    JobStatus as CpJobStatus,
    LockedIntervals,
    MIN_DEADLINE_AFTER_SUBMIT,
    Printer as CpPrinter,
    PrinterStatus as CpPrinterStatus,
    UserType,
    coerce_user_type,
    is_on_site_upload_allowed,
    minutes_since_epoch,
    on_site_should_convert_to_normal,
    prior_on_site_jobs_for_admission,
    solve_and_export,
)
from ortools_scheduler.new_data_setup import estimate_earliest_possible_at
from ortools_scheduler.new_extra import estimate_schedule_workload_before_job

LIVE_CP_MAX_TIME_SECONDS = 3.0
_BUSY_JOB_PREFIX = "__busy_"
live_schedule_lock = asyncio.Lock()


@dataclass
class LiveNewJobSchedule:
    queue_row: DbQueue
    spool_row: FilamentSpool
    deadline_adjusted: bool
    deadline_adjust_reason: Optional[str]
    on_site_downgraded: bool
    requested_deadline_at: datetime
    deadline_at: datetime
    earliest_possible_at: datetime
    job_type: str
    submitted_job_type: str
    estimated_start: datetime
    estimated_finish: datetime
    assigned_printer_id: int
    use_earliest_deadline: bool = False


def _now() -> datetime:
    return datetime.now(tz=LOCAL_TZ).replace(tzinfo=None)


def _naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return dt


def parse_user_type(raw: Any) -> UserType:
    try:
        return coerce_user_type(raw)
    except (TypeError, ValueError):
        raise WorkflowError(
            error_message="Invalid job type. Choose on-site, VIP, or normal.",
            status_code=422,
            error_code="WORKFLOW_ERROR_INVALID_JOB_TYPE",
            error=None,
            details={"job_type": raw},
        ) from None


def _enum_or_name(enum_cls, name: Optional[str]):
    if not name:
        return enum_cls.ANY
    needle = name.strip().lower()
    for member in enum_cls:
        if member.value.lower() == needle or member.name.lower() == needle:
            return member
    return name.strip()


def _print_minutes(job_row: DbJob) -> int:
    seconds = int(job_row.estimated_print_time_s or 0)
    return max(1, seconds // 60)


def _live_epoch(now: datetime, created_ats: List[datetime]) -> datetime:
    stamps = [now, *created_ats]
    earliest = min(stamps)
    return earliest.replace(hour=0, minute=0, second=0, microsecond=0)


def _printer_is_assignable(printer: DbPrinter) -> bool:
    if not printer.queue_enabled:
        return False
    status = printer.status
    if status in (
        DbPrinterStatus.ONLINE,
        DbPrinterStatus.PRINTING,
        DbPrinterStatus.PREPARING,
        DbPrinterStatus.CLEANING,
    ):
        return True
    if status == DbPrinterStatus.BLOCKED and printer.blocked_reason in (
        PrinterBlockedReason.FILAMENT_CHECK_ERROR,
        PrinterBlockedReason.CLEANUP,
    ):
        return True
    return False


def _printer_is_cleanup_busy(printer: DbPrinter, cleanup_busy_ids: set[str]) -> bool:
    pid = str(printer.printer_id)
    if pid in cleanup_busy_ids:
        return True
    if printer.status == DbPrinterStatus.CLEANING:
        return True
    return False


def _map_db_job_to_cp(
    job_row: DbJob,
    *,
    filament_type_name: Optional[str],
    filament_color_name: Optional[str],
    assigned_printer_id: Optional[int],
    estimated_start: Optional[datetime],
    estimated_finish: Optional[datetime],
    epoch: datetime,
) -> CpJob:
    created = _naive(job_row.created_at) or _now()
    deadline = _naive(job_row.deadline_at) or (created + timedelta(hours=48))
    user_type = parse_user_type(job_row.job_type or UserType.NORMAL.value)
    submitted = (
        parse_user_type(job_row.submitted_job_type)
        if job_row.submitted_job_type
        else user_type
    )
    start_min = minutes_since_epoch(estimated_start, epoch) if estimated_start else None
    end_min = minutes_since_epoch(estimated_finish, epoch) if estimated_finish else None
    return CpJob(
        id=str(job_row.job_id),
        user_id=str(job_row.user_id),
        user_type=user_type,
        filament_type=_enum_or_name(FilamentType, filament_type_name),
        filament_color=_enum_or_name(FilamentColor, filament_color_name),
        dimensions=(
            float(job_row.dimension_x_mm or 0),
            float(job_row.dimension_y_mm or 0),
            float(job_row.dimension_z_mm or 0),
        ),
        print_time=_print_minutes(job_row),
        weight=float(job_row.filament_grams or 0),
        deadline_at=deadline,
        created_at=created,
        status=CpJobStatus.PENDING,
        assigned_printer=str(assigned_printer_id) if assigned_printer_id else None,
        start_time=start_min,
        end_time=end_min,
        submitted_user_type=submitted,
        failed_at=_naive(getattr(job_row, "failed_at", None)),
    )


def _busy_placeholder(printer: CpPrinter, now: datetime, remaining_min: int, epoch: datetime) -> CpJob:
    remaining_min = max(1, int(remaining_min))
    return CpJob(
        id=f"{_BUSY_JOB_PREFIX}{printer.id}",
        user_id="system",
        user_type=UserType.NORMAL,
        filament_type=printer.filament_type,
        filament_color=printer.filament_color,
        dimensions=(1.0, 1.0, 1.0),
        print_time=remaining_min,
        weight=0.0,
        deadline_at=now + timedelta(days=7),
        created_at=now - timedelta(minutes=1),
        status=CpJobStatus.PENDING,
        assigned_printer=printer.id,
        start_time=minutes_since_epoch(now, epoch),
        end_time=minutes_since_epoch(now, epoch) + remaining_min + int(printer.removal_time),
        submitted_user_type=UserType.NORMAL,
    )


async def _load_fleet(db_session: AsyncSession) -> List[DbPrinter]:
    localapi_excluded = select(Arm.localapi_id).where(
        Arm.localapi_id.isnot(None),
        Arm.status.in_([ArmStatus.OFFLINE, ArmStatus.BLOCKED]),
    )
    stmt = (
        select(DbPrinter)
        .join(OctoPrintAPI, DbPrinter.octoprint_id == OctoPrintAPI.octoprint_id)
        .join(Raspberry, OctoPrintAPI.raspberry_id == Raspberry.raspberry_id)
        .join(FilamentSpool, OctoPrintAPI.octoprint_id == FilamentSpool.octoprint_id)
        .join(DbPrinter.model)
        .options(
            selectinload(DbPrinter.model),
            selectinload(DbPrinter.octoprint).selectinload(OctoPrintAPI.spool).selectinload(FilamentSpool.filament_type),
            selectinload(DbPrinter.octoprint).selectinload(OctoPrintAPI.spool).selectinload(FilamentSpool.filament_color),
        )
        .where(
            DbPrinter.printer_model_id.isnot(None),
            Raspberry.localapi_id.notin_(localapi_excluded),
        )
    )
    result = await db_session.execute(stmt)
    return list(result.scalars().unique().all())


async def _load_active_jobs(
    db_session: AsyncSession, now: datetime
) -> List[Tuple[DbJob, Optional[DbQueue]]]:
    stmt = (
        select(DbJob, DbQueue)
        .outerjoin(DbQueue, DbQueue.job_id == DbJob.job_id)
        .options(
            selectinload(DbJob.file),
        )
        .where(
            or_(
                DbJob.status.in_([DbJobStatus.QUEUED, DbJobStatus.PRINTING]),
                and_(
                    DbJob.status == DbJobStatus.PENDING,
                    or_(
                        DbJob.job_accepted.is_(True),
                        DbJob.job_accepted_expires.is_(None),
                        DbJob.job_accepted_expires >= now,
                    ),
                ),
            )
        )
    )
    result = await db_session.execute(stmt)
    rows = []
    for job_row, queue_row in result.all():
        rows.append((job_row, queue_row))
    return rows


async def _filament_names_for_job(
    job_row: DbJob, db_session: AsyncSession
) -> Tuple[Optional[str], Optional[str]]:
    type_name = None
    color_name = None
    if job_row.filament_type_id is not None:
        type_row = await db_session.get(DbFilamentType, job_row.filament_type_id)
        type_name = type_row.name if type_row else None
    if job_row.filament_color_id is not None:
        color_row = await db_session.get(DbFilamentColor, job_row.filament_color_id)
        color_name = color_row.name if color_row else None
    return type_name, color_name


def _to_cp_printers(db_printers: List[DbPrinter]) -> List[CpPrinter]:
    printers: List[CpPrinter] = []
    for printer in db_printers:
        model: Optional[PrinterModel] = printer.model
        if model is None:
            continue
        spool = printer.octoprint.spool if printer.octoprint is not None else None
        type_name = spool.filament_type.name if spool and spool.filament_type else None
        color_name = spool.filament_color.name if spool and spool.filament_color else None
        status = (
            CpPrinterStatus.ONLINE
            if _printer_is_assignable(printer)
            else CpPrinterStatus.OFFLINE
        )
        printers.append(
            CpPrinter(
                id=str(printer.printer_id),
                name=printer.name,
                filament_type=_enum_or_name(FilamentType, type_name),
                filament_color=_enum_or_name(FilamentColor, color_name),
                bed_size=(float(model.max_x_mm or 0), float(model.max_y_mm or 0)),
                max_height=float(model.max_z_mm or 0),
                status=status,
                removal_time=int(DEFAULT_REMOVAL_TIME_MIN),
            )
        )
    return printers


async def _load_cleanup_busy_printer_ids(db_session: AsyncSession) -> set[str]:
    result = await db_session.execute(
        select(CleanupTask.printer_id).where(
            CleanupTask.status.in_([CleanupStatus.QUEUED, CleanupStatus.CLEANING])
        )
    )
    return {str(pid) for pid in result.scalars().all() if pid is not None}


def _locked_and_placeholders(
    *,
    now: datetime,
    epoch: datetime,
    now_minutes: int,
    cp_printers: List[CpPrinter],
    db_printers: List[DbPrinter],
    job_pairs: List[Tuple[DbJob, Optional[DbQueue], CpJob]],
    cleanup_busy_ids: set[str],
) -> Tuple[List[CpJob], LockedIntervals]:
    locked: LockedIntervals = {}
    extra_jobs: List[CpJob] = []
    printing_by_printer: Dict[str, CpJob] = {}
    removal = {p.id: int(p.removal_time) for p in cp_printers}

    for job_row, queue_row, cp_job in job_pairs:
        if job_row.status != DbJobStatus.PRINTING or queue_row is None:
            continue
        printer_id = str(queue_row.printer_id)
        real_start = _naive(queue_row.real_start) or _naive(queue_row.estimated_start) or now
        start_min = min(now_minutes, max(0, minutes_since_epoch(real_start, epoch)))
        if queue_row.print_time_left is not None:
            remaining = max(1, int(queue_row.print_time_left) // 60)
        else:
            elapsed = max(0, int((now - real_start).total_seconds() // 60))
            remaining = max(1, int(cp_job.print_time) - elapsed)
        end_min = now_minutes + remaining + removal.get(printer_id, DEFAULT_REMOVAL_TIME_MIN)
        cp_job.assigned_printer = printer_id
        cp_job.start_time = start_min
        cp_job.end_time = end_min
        locked[cp_job.id] = (printer_id, start_min, end_min)
        printing_by_printer[printer_id] = cp_job

    cp_by_id = {p.id: p for p in cp_printers}
    for printer in db_printers:
        pid = str(printer.printer_id)
        cp_printer = cp_by_id.get(pid)
        if cp_printer is None or cp_printer.status != CpPrinterStatus.ONLINE:
            continue
        if pid in printing_by_printer:
            continue
        if not _printer_is_cleanup_busy(printer, cleanup_busy_ids):
            continue
        placeholder = _busy_placeholder(
            cp_printer, now, max(1, int(TIME_ROBOT_ARM)), epoch
        )
        locked[placeholder.id] = (
            pid,
            int(placeholder.start_time or now_minutes),
            int(placeholder.end_time or now_minutes + 1),
        )
        extra_jobs.append(placeholder)
    extra_jobs, locked = _drop_overlapping_locks(extra_jobs, locked, job_pairs)
    return extra_jobs, locked


def _drop_overlapping_locks(
    extra_jobs: List[CpJob],
    locked: LockedIntervals,
    job_pairs: List[Tuple[DbJob, Optional[DbQueue], CpJob]],
) -> Tuple[List[CpJob], LockedIntervals]:
    """Keep one occupancy per printer. Two PRINTING rows on the same machine make CP INFEASIBLE."""
    by_printer: Dict[str, List[Tuple[int, int, str]]] = defaultdict(list)
    for job_id, (pid, start_min, end_min) in locked.items():
        by_printer[str(pid)].append((int(start_min), int(end_min), str(job_id)))
    dropped: set[str] = set()
    for pid, intervals in by_printer.items():
        intervals.sort(key=lambda it: (it[0], -(it[1] - it[0]), it[2]))
        last_end: Optional[int] = None
        for start_min, end_min, job_id in intervals:
            if last_end is not None and start_min < last_end:
                warn(
                    "CP",
                    "Dropping overlapping lock",
                    printer_id=pid,
                    job_id=job_id,
                    start=start_min,
                    end=end_min,
                    blocked_until=last_end,
                )
                dropped.add(job_id)
                continue
            last_end = end_min if last_end is None else max(last_end, end_min)
    if not dropped:
        return extra_jobs, locked
    locked = {jid: spec for jid, spec in locked.items() if str(jid) not in dropped}
    extra_jobs = [job for job in extra_jobs if str(job.id) not in dropped]
    for _db, _q, cp_job in job_pairs:
        if str(cp_job.id) in dropped:
            cp_job.assigned_printer = None
            cp_job.start_time = None
            cp_job.end_time = None
    return extra_jobs, locked


def _apply_onsite_admission(
    jobs: List[CpJob],
    printers: List[CpPrinter],
    new_job_id: str,
    *,
    epoch: datetime,
) -> bool:
    downgraded = False
    for job in jobs:
        if str(job.id) != str(new_job_id):
            continue
        submitted = job.submitted_user_type or job.user_type
        if submitted != UserType.ON_SITE:
            continue
        job.user_type = UserType.ON_SITE
        estimate = estimate_schedule_workload_before_job(
            job,
            prior_on_site_jobs_for_admission(job, jobs),
            printers,
            epoch=epoch,
            use_existing_schedule=True,
            prioritize_user_type=True,
        )
        print_start_at = estimate.estimated_start_at
        if on_site_should_convert_to_normal(job, print_start_at=print_start_at):
            job.user_type = UserType.NORMAL
            if job.submitted_user_type is None:
                job.submitted_user_type = UserType.ON_SITE
            downgraded = True
    return downgraded


def _floor_to_minute(dt: datetime) -> datetime:
    """Match datetime-local / UI display, which have no seconds."""
    return dt.replace(second=0, microsecond=0)


def _policy_floor_for(job: CpJob) -> datetime:
    return job.created_at + MIN_DEADLINE_AFTER_SUBMIT[coerce_user_type(job.user_type)]


def _resolve_assigned_deadline(
    job: CpJob,
    requested_deadline_at: datetime,
    physical_earliest: datetime,
) -> Tuple[datetime, bool, Optional[str]]:
    """
    Assign a deadline and say whether the request was bumped, and why.

    Comparison is minute-precision so a form default is not flagged
    infeasible a few seconds later. "schedule" means the farm cannot finish by
    the requested time.
    """
    policy_floor = _policy_floor_for(job)
    min_deadline = max(job.created_at, policy_floor, physical_earliest)
    requested_min = _floor_to_minute(requested_deadline_at)
    if requested_min >= _floor_to_minute(min_deadline):
        return requested_deadline_at, False, None
    if requested_min < _floor_to_minute(physical_earliest):
        return min_deadline, True, "schedule"
    return min_deadline, True, "policy"


def _solve(
    printers: List[CpPrinter],
    jobs: List[CpJob],
    *,
    epoch: datetime,
    locked: LockedIntervals,
    now_minutes: int,
) -> List[CpJob]:
    solved, _stats = solve_and_export(
        printers,
        jobs,
        epoch=epoch,
        locked_intervals=locked,
        now_minutes=now_minutes,
        relax_time_window_constraints=True,
        enforce_physical_due_floor=True,
        max_time_seconds=LIVE_CP_MAX_TIME_SECONDS,
    )
    return solved


async def _apply_assignments(
    db_session: AsyncSession,
    solved_jobs: List[CpJob],
    epoch: datetime,
    db_printers: List[DbPrinter],
) -> Dict[int, DbQueue]:
    now = _now()
    assignments: Dict[int, CpJob] = {}
    for job in solved_jobs:
        if str(job.id).startswith(_BUSY_JOB_PREFIX):
            continue
        try:
            job_id = int(job.id)
        except (TypeError, ValueError):
            continue
        assignments[job_id] = job

    if not assignments:
        return {}

    result = await db_session.execute(
        select(DbQueue).where(
            DbQueue.job_id.in_(list(assignments.keys())),
            DbQueue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]),
        )
    )
    queues = list(result.scalars().all())
    by_job = {q.job_id: q for q in queues}

    await db_session.execute(
        update(DbQueue)
        .where(DbQueue.job_id.in_(list(assignments.keys())))
        .where(DbQueue.status.in_([QueueStatus.PENDING, QueueStatus.QUEUED, QueueStatus.PRINTING]))
        .values(position=None)
    )
    await db_session.flush()

    job_rows = await db_session.execute(
        select(DbJob).where(DbJob.job_id.in_(list(assignments.keys())))
    )
    status_by_job = {row.job_id: row.status for row in job_rows.scalars().all()}

    for job_id, cp_job in assignments.items():
        if status_by_job.get(job_id) == DbJobStatus.PRINTING:
            continue
        if cp_job.assigned_printer is None or cp_job.start_time is None or cp_job.end_time is None:
            continue
        printer_id = int(cp_job.assigned_printer)
        start_at = epoch + timedelta(minutes=int(cp_job.start_time))
        finish_at = epoch + timedelta(minutes=int(cp_job.end_time))
        queue_row = by_job.get(job_id)
        if queue_row is None:
            queue_row = DbQueue(
                job_id=job_id,
                printer_id=printer_id,
                position=None,
                estimated_start=start_at,
                estimated_finish=finish_at,
                status=QueueStatus.PENDING,
                blocked_reason="",
                percentage_done=0.0,
            )
            db_session.add(queue_row)
            by_job[job_id] = queue_row
        else:
            queue_row.printer_id = printer_id
            queue_row.estimated_start = start_at
            queue_row.estimated_finish = finish_at
    await db_session.flush()

    grouped: Dict[int, List[DbQueue]] = defaultdict(list)
    for queue_row in by_job.values():
        grouped[int(queue_row.printer_id)].append(queue_row)
    for printer_id, rows in grouped.items():
        rows.sort(key=lambda q: (q.estimated_start or now, q.job_id))
        for position, queue_row in enumerate(rows, start=1):
            queue_row.position = position
        last_finish = rows[-1].estimated_finish if rows else None
        await db_session.execute(
            update(DbPrinter).where(DbPrinter.printer_id == printer_id).values(end_queue=last_finish)
        )

    assigned_ids = {int(p.printer_id) for p in db_printers}
    for printer in db_printers:
        if int(printer.printer_id) not in grouped and int(printer.printer_id) in assigned_ids:
            await db_session.execute(
                update(DbPrinter).where(DbPrinter.printer_id == printer.printer_id).values(end_queue=None)
            )
    await db_session.flush()
    return by_job


async def _snapshot(db_session: AsyncSession) -> Tuple[
    datetime,
    datetime,
    int,
    List[DbPrinter],
    List[CpPrinter],
    List[Tuple[DbJob, Optional[DbQueue], CpJob]],
    LockedIntervals,
    List[CpJob],
]:
    now = _now()
    db_printers = await _load_fleet(db_session)
    if not db_printers:
        raise WorkflowError(
            error_message="No suitable printer found",
            status_code=409,
            error_code="WORKFLOW_ERROR_NO_SUITABLE_PRINTER_FOUND",
            error=None,
        )
    job_rows = await _load_active_jobs(db_session, now)
    cleanup_busy_ids = await _load_cleanup_busy_printer_ids(db_session)
    created_ats = [_naive(job.created_at) or now for job, _queue in job_rows]
    epoch = _live_epoch(now, created_ats)
    now_minutes = max(0, minutes_since_epoch(now, epoch))
    cp_printers = _to_cp_printers(db_printers)
    pairs: List[Tuple[DbJob, Optional[DbQueue], CpJob]] = []
    for job_row, queue_row in job_rows:
        type_name, color_name = await _filament_names_for_job(job_row, db_session)
        pairs.append(
            (
                job_row,
                queue_row,
                _map_db_job_to_cp(
                    job_row,
                    filament_type_name=type_name,
                    filament_color_name=color_name,
                    assigned_printer_id=queue_row.printer_id if queue_row else None,
                    estimated_start=_naive(queue_row.estimated_start) if queue_row else None,
                    estimated_finish=_naive(queue_row.estimated_finish) if queue_row else None,
                    epoch=epoch,
                ),
            )
        )
    extras, locked = _locked_and_placeholders(
        now=now,
        epoch=epoch,
        now_minutes=now_minutes,
        cp_printers=cp_printers,
        db_printers=db_printers,
        job_pairs=pairs,
        cleanup_busy_ids=cleanup_busy_ids,
    )
    cp_jobs = [cp_job for _db, _q, cp_job in pairs] + extras
    _log_cp_snapshot(cp_printers, cp_jobs, locked, now_minutes)
    return now, epoch, now_minutes, db_printers, cp_printers, pairs, locked, cp_jobs


def _log_cp_snapshot(
    printers: List[CpPrinter],
    jobs: List[CpJob],
    locked: LockedIntervals,
    now_minutes: int,
) -> None:
    online = [p.id for p in printers if p.status == CpPrinterStatus.ONLINE]
    ok(
        "CP",
        "Snapshot",
        now_minutes=now_minutes,
        online_printers=online,
        job_count=len(jobs),
        locked=list(locked.keys()),
        jobs=[
            f"{job.id}:{coerce_user_type(job.user_type).value}:t={job.print_time}"
            for job in jobs
        ],
    )


async def evaluate_and_schedule_new_job(
    db_session: AsyncSession,
    job_id: int,
    requested_deadline_at: Optional[datetime],
    *,
    use_earliest_deadline: bool = False,
) -> LiveNewJobSchedule:
    """Admission + earliest-deadline check + full CP reschedule for a newly created job."""
    now, epoch, now_minutes, db_printers, printers, pairs, locked, jobs = await _snapshot(db_session)
    if not use_earliest_deadline:
        requested_deadline_at = _naive(requested_deadline_at) or now
    target = next((cp for _db, _q, cp in pairs if str(cp.id) == str(job_id)), None)
    db_job = next((db for db, _q, cp in pairs if str(cp.id) == str(job_id)), None)
    if target is None or db_job is None:
        raise WorkflowError(
            error_message="Job not found for scheduling",
            status_code=404,
            error_code="WORKFLOW_ERROR_JOB_NOT_FOUND",
            error=None,
        )

    submitted = target.submitted_user_type or target.user_type
    if submitted == UserType.ON_SITE and not is_on_site_upload_allowed(target.created_at):
        raise WorkflowError(
            error_message="On-site jobs can only be submitted Monday–Friday between 08:00 and 17:00.",
            status_code=422,
            error_code="WORKFLOW_ERROR_ON_SITE_WINDOW",
            error=None,
        )

    on_site_downgraded = _apply_onsite_admission(
        jobs, printers, str(job_id), epoch=epoch
    )
    prior = [job for job in jobs if str(job.id) != str(job_id) and not str(job.id).startswith(_BUSY_JOB_PREFIX)]
    earliest = estimate_earliest_possible_at(
        target,
        prior,
        printers,
        epoch=epoch,
        locked_intervals=locked,
        now_minutes=now_minutes,
        enforce_physical_due_floor=True,
        relax_time_window_constraints=True,
        max_time_seconds=LIVE_CP_MAX_TIME_SECONDS,
    )
    if earliest is None:
        earliest = target.created_at + timedelta(minutes=max(1, int(target.print_time) + DEFAULT_REMOVAL_TIME_MIN))
    earliest = _floor_to_minute(earliest)
    if use_earliest_deadline:
        requested_deadline_at = earliest
        final_deadline, deadline_adjusted, deadline_adjust_reason = earliest, False, "earliest"
    else:
        requested_deadline_at = _naive(requested_deadline_at) or now
        final_deadline, deadline_adjusted, deadline_adjust_reason = _resolve_assigned_deadline(
            target, requested_deadline_at, earliest
        )
    target.deadline_at = final_deadline
    target.created_at = _naive(db_job.created_at) or now

    try:
        solved = await asyncio.to_thread(
            _solve,
            printers,
            jobs,
            epoch=epoch,
            locked=locked,
            now_minutes=now_minutes,
        )
    except RuntimeError as exc:
        if submitted == UserType.ON_SITE and target.user_type == UserType.ON_SITE:
            target.user_type = UserType.NORMAL
            target.submitted_user_type = UserType.ON_SITE
            on_site_downgraded = True
            if use_earliest_deadline:
                retry_earliest = estimate_earliest_possible_at(
                    target,
                    prior,
                    printers,
                    epoch=epoch,
                    locked_intervals=locked,
                    now_minutes=now_minutes,
                    enforce_physical_due_floor=True,
                    relax_time_window_constraints=True,
                    max_time_seconds=LIVE_CP_MAX_TIME_SECONDS,
                )
                if retry_earliest is not None:
                    earliest = _floor_to_minute(retry_earliest)
                requested_deadline_at = earliest
                final_deadline, deadline_adjusted, deadline_adjust_reason = earliest, False, "earliest"
            else:
                final_deadline, deadline_adjusted, deadline_adjust_reason = _resolve_assigned_deadline(
                    target, requested_deadline_at, earliest
                )
            target.deadline_at = final_deadline
            try:
                solved = await asyncio.to_thread(
                    _solve,
                    printers,
                    jobs,
                    epoch=epoch,
                    locked=locked,
                    now_minutes=now_minutes,
                )
            except RuntimeError as retry_exc:
                err("CP", "Infeasible after ON_SITE downgrade", error=retry_exc)
                raise WorkflowError(
                    error_message="Could not build a feasible schedule for the current queue. A printer may be busy or leftover jobs may conflict.",
                    status_code=409,
                    error_code="WORKFLOW_ERROR_SCHEDULE_INFEASIBLE",
                    error=retry_exc,
                ) from retry_exc
        else:
            err("CP", "Infeasible schedule", error=exc)
            raise WorkflowError(
                error_message="Could not build a feasible schedule for the current queue. A printer may be busy or leftover jobs may conflict.",
                status_code=409,
                error_code="WORKFLOW_ERROR_SCHEDULE_INFEASIBLE",
                error=exc,
            ) from exc

    db_job.job_type = coerce_user_type(target.user_type).value
    db_job.submitted_job_type = coerce_user_type(target.submitted_user_type or target.user_type).value
    db_job.deadline_at = target.deadline_at
    db_job.requested_deadline_at = requested_deadline_at
    await db_session.flush()

    queues = await _apply_assignments(db_session, solved, epoch, db_printers)
    queue_row = queues.get(job_id)
    if queue_row is None:
        raise WorkflowError(
            error_message="Scheduler did not assign a printer for this job.",
            status_code=409,
            error_code="WORKFLOW_ERROR_SCHEDULE_INFEASIBLE",
            error=None,
        )
    from utils.funct_database import _get_spool_for_printer, recalculate_filament_metrics_for_printer

    spool_row = await _get_spool_for_printer(queue_row.printer_id, db_session)
    affected = {q.printer_id for q in queues.values()}
    for printer_id in affected:
        await recalculate_filament_metrics_for_printer(printer_id, db_session)
    if use_earliest_deadline and queue_row.estimated_finish is not None:
        final_deadline = _floor_to_minute(_naive(queue_row.estimated_finish) or earliest)
        requested_deadline_at = final_deadline
        earliest = final_deadline
        target.deadline_at = final_deadline
        db_job.deadline_at = final_deadline
        db_job.requested_deadline_at = final_deadline
        await db_session.flush()
    ok(
        "CP",
        "New job scheduled",
        job_id=job_id,
        printer_id=queue_row.printer_id,
        deadline_adjusted=deadline_adjusted,
        deadline_adjust_reason=deadline_adjust_reason,
        on_site_downgraded=on_site_downgraded,
    )
    return LiveNewJobSchedule(
        queue_row=queue_row,
        spool_row=spool_row,
        deadline_adjusted=deadline_adjusted,
        deadline_adjust_reason=deadline_adjust_reason,
        on_site_downgraded=on_site_downgraded,
        requested_deadline_at=requested_deadline_at,
        deadline_at=target.deadline_at,
        earliest_possible_at=_floor_to_minute(earliest),
        job_type=db_job.job_type,
        submitted_job_type=db_job.submitted_job_type,
        estimated_start=queue_row.estimated_start,
        estimated_finish=queue_row.estimated_finish,
        assigned_printer_id=queue_row.printer_id,
        use_earliest_deadline=use_earliest_deadline,
    )


async def reschedule_live_queue(*, reason: str = "") -> None:
    """Re-solve all pending/queued/printing jobs. Printing jobs stay locked on their printer."""
    async with live_schedule_lock:
        async with AsyncSessionLocal() as db_session:
            async with db_session.begin():
                _now_dt, epoch, now_minutes, db_printers, printers, _pairs, locked, jobs = await _snapshot(db_session)
                flexible = [
                    job
                    for job in jobs
                    if not str(job.id).startswith(_BUSY_JOB_PREFIX) and job.id not in locked
                ]
                if not flexible:
                    ok("CP", "Nothing to reschedule", reason=reason)
                    return
                try:
                    solved = await asyncio.to_thread(
                        _solve,
                        printers,
                        jobs,
                        epoch=epoch,
                        locked=locked,
                        now_minutes=now_minutes,
                    )
                except RuntimeError as exc:
                    warn("CP", "Reschedule infeasible; keeping previous assignments", reason=reason, error=str(exc))
                    return
                queues = await _apply_assignments(db_session, solved, epoch, db_printers)
                from utils.funct_database import recalculate_filament_metrics_for_printer

                for printer_id in {q.printer_id for q in queues.values()}:
                    await recalculate_filament_metrics_for_printer(printer_id, db_session)
                ok("CP", "Queue rescheduled", reason=reason, jobs=len(queues))
