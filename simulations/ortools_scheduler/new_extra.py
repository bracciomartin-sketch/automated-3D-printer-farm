# -*- coding: utf-8 -*-
"""Extra helpers: workload simulation/snapshots and chart style constants."""

from __future__ import annotations

"""
Per-printer schedule simulation for workload / deadline estimation.

Unlike the fleet backlog model (``workload_snapshot``), this module simulates
this places each job on the compatible printer that becomes free earliest. Queue delay
comes from real per-machine chaining, so idle gaps on other printers do not inflate wait.
"""


from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

from ortools_scheduler.new_cp_solver import SCHEDULE_EPOCH, Job, Printer, PrinterStatus
from ortools_scheduler.new_cp_solver import is_job_compatible, min_compatible_processing_minutes
from ortools_scheduler.new_cp_solver import dispatch_priority_key
from ortools_scheduler.new_cp_solver import failed_reprint_start_floor_minutes, is_failed_job


@dataclass(frozen=True)
class ScheduleWorkloadEstimate:
    """Greedy placement result for one job."""

    estimated_start_at: datetime
    estimated_finish_at: datetime
    assigned_printer_id: str
    wait_minutes: float
    """Minutes between submission and estimated print start."""

    compatible_printers: int


@dataclass
class ScheduleSimState:
    """Per-printer occupied intervals maintained across simulated placements."""

    printer_intervals: Dict[str, List[Tuple[datetime, datetime]]] = field(default_factory=dict)


def _online_printers(printers: Iterable[Printer]) -> List[Printer]:
    return [printer for printer in printers if printer.status == PrinterStatus.ONLINE]


def _compatible_printers(job: Job, printers: Iterable[Printer]) -> List[Printer]:
    return [printer for printer in printers if is_job_compatible(job, printer)]


def _processing_minutes_on(job: Job, printer: Printer) -> int:
    return int(job.print_time) + int(printer.removal_time)


def init_schedule_sim_state(
    printers: Iterable[Printer],
    *,
    epoch: datetime = SCHEDULE_EPOCH,
) -> ScheduleSimState:
    """All online printers start with empty interval lists."""
    intervals = {printer.id: [] for printer in _online_printers(printers)}
    return ScheduleSimState(printer_intervals=intervals)


def _estimate_from_fixed_schedule(
    job: Job,
    *,
    epoch: datetime,
    state: ScheduleSimState,
) -> Optional[ScheduleWorkloadEstimate]:
    """Reuse a solved assignment and register its interval to allow gap filling."""
    if job.assigned_printer is None or job.end_time is None:
        return None

    printer_id = str(job.assigned_printer)
    end_at = epoch + timedelta(minutes=int(job.end_time))
    start_min = int(job.start_time) if job.start_time is not None else int(job.end_time)
    start_at = epoch + timedelta(minutes=start_min)
    if printer_id in state.printer_intervals:
        state.printer_intervals[printer_id].append((start_at, end_at))
        # Keep intervals sorted by start time for gap finding
        state.printer_intervals[printer_id].sort(key=lambda x: x[0])

    wait_min = max(0.0, (start_at - job.created_at).total_seconds() / 60.0)
    return ScheduleWorkloadEstimate(
        estimated_start_at=start_at,
        estimated_finish_at=end_at,
        assigned_printer_id=printer_id,
        wait_minutes=wait_min,
        compatible_printers=1,
    )


def place_job_schedule_aware(
    job: Job,
    printers: List[Printer],
    state: ScheduleSimState,
    *,
    epoch: datetime = SCHEDULE_EPOCH,
    use_existing_schedule: bool = True,
    policy_jobs: Optional[Iterable[Job]] = None,
) -> ScheduleWorkloadEstimate:
    """
    Place *job* on the least-busy compatible printer and advance *state*.

    When *use_existing_schedule* is True and the job already has CP assignment fields,
    that placement is kept instead of re-simulating.
    """
    if use_existing_schedule:
        fixed = _estimate_from_fixed_schedule(job, epoch=epoch, state=state)
        if fixed is not None:
            return fixed

    compatible = _compatible_printers(job, printers)
    if not compatible:
        proc_min = max(1, int(min_compatible_processing_minutes(job, printers)))
        start_at = job.created_at
        end_at = start_at + timedelta(minutes=proc_min)
        return ScheduleWorkloadEstimate(
            estimated_start_at=start_at,
            estimated_finish_at=end_at,
            assigned_printer_id="",
            wait_minutes=0.0,
            compatible_printers=0,
        )

    known_jobs = list(policy_jobs) if policy_jobs is not None else [job]
    best_printer: Optional[Printer] = None
    best_start_at: Optional[datetime] = None
    best_end_at: Optional[datetime] = None

    for printer in compatible:
        intervals = state.printer_intervals.get(printer.id, [])
        duration = timedelta(minutes=_processing_minutes_on(job, printer))
        
        # Earliest we could physically start the print
        search_start = max(job.created_at, epoch)
        if is_failed_job(job):
            floor_min = failed_reprint_start_floor_minutes(job, known_jobs, epoch)
            search_start = max(search_start, epoch + timedelta(minutes=floor_min))
        
        found_start_at = None
        for i, (int_start, int_end) in enumerate(intervals):
            # Is the gap between our current search_start and the start of this existing job large enough?
            if search_start + duration <= int_start:
                found_start_at = search_start
                break
            
            # If it doesn't fit or overlaps, we must wait until this existing job finishes
            if search_start < int_end:
                search_start = int_end
                if is_failed_job(job):
                    floor_min = failed_reprint_start_floor_minutes(
                        job,
                        known_jobs,
                        epoch,
                        need_min=max(0, int((search_start - epoch).total_seconds() // 60)),
                    )
                    search_start = max(search_start, epoch + timedelta(minutes=floor_min))
                
        # If no gap was large enough, we place it after the last scheduled job
        if found_start_at is None:
            found_start_at = search_start
            
        end_at = found_start_at + duration
        
        if best_start_at is None or found_start_at < best_start_at or (
            found_start_at == best_start_at and str(printer.id) < str(best_printer.id)
        ):
            best_printer = printer
            best_start_at = found_start_at
            best_end_at = end_at

    assert best_printer is not None and best_start_at is not None and best_end_at is not None
    
    # Reserve this time block so subsequent simulated jobs route around it
    state.printer_intervals[best_printer.id].append((best_start_at, best_end_at))
    state.printer_intervals[best_printer.id].sort(key=lambda x: x[0])
    
    wait_min = max(0.0, (best_start_at - job.created_at).total_seconds() / 60.0)
    return ScheduleWorkloadEstimate(
        estimated_start_at=best_start_at,
        estimated_finish_at=best_end_at,
        assigned_printer_id=str(best_printer.id),
        wait_minutes=wait_min,
        compatible_printers=len(compatible),
    )


def simulate_schedule_workload(
    jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime = SCHEDULE_EPOCH,
    use_existing_schedule: bool = True,
) -> Tuple[Dict[str, ScheduleWorkloadEstimate], ScheduleSimState]:
    """Simulate greedy placements for all jobs in arrival order."""
    jobs_by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
    state = init_schedule_sim_state(printers, epoch=epoch)
    estimates: Dict[str, ScheduleWorkloadEstimate] = {}

    for job in jobs_by_arrival:
        estimates[str(job.id)] = place_job_schedule_aware(
            job,
            printers,
            state,
            epoch=epoch,
            use_existing_schedule=use_existing_schedule,
            policy_jobs=jobs_by_arrival,
        )

    return estimates, state


def estimate_schedule_workload_before_job(
    target: Job,
    jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime = SCHEDULE_EPOCH,
    use_existing_schedule: bool = True,
    prioritize_user_type: bool = False,
) -> ScheduleWorkloadEstimate:
    """Simulate prior arrivals, then place *target*."""
    prior = sorted(
        (
            job
            for job in jobs
            if (job.created_at, str(job.id)) < (target.created_at, str(target.id))
        ),
        key=lambda job: (job.created_at, str(job.id)),
    )
    known = [*prior, target]
    if prioritize_user_type:
        return estimate_schedule_workload_before_job_priority_dispatch(
            target,
            prior,
            printers,
            epoch=epoch,
            use_existing_schedule=use_existing_schedule,
        )

    state = init_schedule_sim_state(printers, epoch=epoch)
    for job in prior:
        place_job_schedule_aware(
            job,
            printers,
            state,
            epoch=epoch,
            use_existing_schedule=use_existing_schedule,
            policy_jobs=known,
        )
    return place_job_schedule_aware(
        target,
        printers,
        state,
        epoch=epoch,
        use_existing_schedule=use_existing_schedule,
        policy_jobs=known,
    )


def estimate_schedule_workload_before_job_priority_dispatch(
    target: Job,
    prior_jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime = SCHEDULE_EPOCH,
    use_existing_schedule: bool = True,
) -> ScheduleWorkloadEstimate:
    """
    Priority-aware queue estimate for one target arrival.

    Dispatch policy:
    1) User class priority: ON_SITE > FAILED > VIP > NORMAL
    2) FIFO inside class (ready minute then id)
    """
    online_printers = _online_printers(printers)
    compatible_with_target = _compatible_printers(target, online_printers)
    if not compatible_with_target:
        proc_min = max(1, int(min_compatible_processing_minutes(target, printers)))
        start_at = target.created_at
        end_at = start_at + timedelta(minutes=proc_min)
        return ScheduleWorkloadEstimate(
            estimated_start_at=start_at,
            estimated_finish_at=end_at,
            assigned_printer_id="",
            wait_minutes=0.0,
            compatible_printers=0,
        )

    known_for_policy = [*prior_jobs, target]
    if use_existing_schedule:
        # Keep already solved blocks as hard occupancy, then estimate the target
        # against true timeline gaps (possibly across multiple days).
        state = init_schedule_sim_state(printers, epoch=epoch)
        flexible_prior: List[Job] = []
        for job in prior_jobs:
            fixed = _estimate_from_fixed_schedule(job, epoch=epoch, state=state)
            if fixed is None:
                flexible_prior.append(job)

        target_priority = dispatch_priority_key(
            "FIFO",
            target,
            epoch=epoch,
            printers=printers,
            prioritize_user_type=True,
        )
        blockers = [
            job
            for job in flexible_prior
            if dispatch_priority_key(
                "FIFO",
                job,
                epoch=epoch,
                printers=printers,
                prioritize_user_type=True,
            )
            <= target_priority
        ]
        blockers.sort(
            key=lambda job: dispatch_priority_key(
                "FIFO",
                job,
                epoch=epoch,
                printers=printers,
                prioritize_user_type=True,
            )
        )
        for job in blockers:
            place_job_schedule_aware(
                job,
                printers,
                state,
                epoch=epoch,
                use_existing_schedule=False,
                policy_jobs=known_for_policy,
            )

        return place_job_schedule_aware(
            target,
            printers,
            state,
            epoch=epoch,
            use_existing_schedule=False,
            policy_jobs=known_for_policy,
        )

    all_jobs = [*prior_jobs, target]
    pending: Dict[str, Job] = {str(job.id): job for job in all_jobs}
    available_at: Dict[str, datetime] = {str(printer.id): epoch for printer in online_printers}
    current_time = min(job.created_at for job in all_jobs)

    while pending:
        assigned_any = False
        free_printers = sorted(
            [printer for printer in online_printers if available_at[str(printer.id)] <= current_time],
            key=lambda printer: str(printer.id),
        )
        for printer in free_printers:
            candidates = [
                job
                for job in pending.values()
                if job.created_at <= current_time and is_job_compatible(job, printer)
            ]
            if not candidates:
                continue

            selected = min(
                candidates,
                key=lambda job: dispatch_priority_key(
                    "FIFO",
                    job,
                    epoch=epoch,
                    printers=printers,
                    prioritize_user_type=True,
                ),
            )
            duration_min = _processing_minutes_on(selected, printer)
            start_at = current_time
            end_at = start_at + timedelta(minutes=duration_min)
            available_at[str(printer.id)] = end_at
            del pending[str(selected.id)]
            assigned_any = True

            if str(selected.id) == str(target.id):
                wait_min = max(0.0, (start_at - target.created_at).total_seconds() / 60.0)
                return ScheduleWorkloadEstimate(
                    estimated_start_at=start_at,
                    estimated_finish_at=end_at,
                    assigned_printer_id=str(printer.id),
                    wait_minutes=wait_min,
                    compatible_printers=len(compatible_with_target),
                )

        if assigned_any:
            continue

        next_times = [
            *(
                available_at[str(printer.id)]
                for printer in online_printers
                if available_at[str(printer.id)] > current_time
            ),
            *(job.created_at for job in pending.values() if job.created_at > current_time),
        ]
        if not next_times:
            break
        current_time = min(next_times)

    # Fallback: should be rare; keep behavior deterministic.
    fallback_printer = sorted(compatible_with_target, key=lambda p: str(p.id))[0]
    fallback_start = max(target.created_at, available_at.get(str(fallback_printer.id), epoch))
    fallback_end = fallback_start + timedelta(minutes=_processing_minutes_on(target, fallback_printer))
    wait_min = max(0.0, (fallback_start - target.created_at).total_seconds() / 60.0)
    return ScheduleWorkloadEstimate(
        estimated_start_at=fallback_start,
        estimated_finish_at=fallback_end,
        assigned_printer_id=str(fallback_printer.id),
        wait_minutes=wait_min,
        compatible_printers=len(compatible_with_target),
    )

"""
Workload trace at the instant each job is submitted.

Uses the same backlog model as the workload-aware deadline policy:
jobs arrive in ``created_at`` order; between arrivals the fleet drains backlog
``elapsed_minutes * online_printers``; at submission the remaining backlog is
the processing minutes still waiting ahead of the new job.
"""


from dataclasses import dataclass
from typing import Dict, Iterable, List

from ortools_scheduler.new_cp_solver import Job, Printer, PrinterStatus
from ortools_scheduler.new_cp_solver import is_job_compatible, min_compatible_processing_minutes


@dataclass(frozen=True)
class WorkloadSnapshot:
    """Fleet workload observed when a job is submitted."""

    job_id: str
    backlog_work_min: float
    """Total processing minutes from jobs that arrived earlier and are not yet cleared."""

    jobs_waiting: int
    """Count of jobs already in the system when this job arrives."""

    online_printers: int
    compatible_printers: int
    estimated_queue_min: float
    """``backlog_work_min / compatible_printers`` for this job's compatible fleet."""


def compute_workload_snapshots(
    jobs: Iterable[Job],
    printers: List[Printer],
) -> Dict[str, WorkloadSnapshot]:
    """
    Return one snapshot per job id, keyed by ``str(job.id)``.

    Snapshots are computed in arrival order and do not depend on the solved schedule.
    """
    jobs_by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
    online_printers = [printer for printer in printers if printer.status == PrinterStatus.ONLINE]
    fleet_count = max(1, len(online_printers))

    snapshots: Dict[str, WorkloadSnapshot] = {}
    backlog_work_min = 0.0
    previous_arrival = jobs_by_arrival[0].created_at if jobs_by_arrival else None
    jobs_waiting = 0

    for job in jobs_by_arrival:
        if previous_arrival is not None:
            elapsed_min = max(
                0.0,
                (job.created_at - previous_arrival).total_seconds() / 60.0,
            )
            backlog_work_min = max(0.0, backlog_work_min - elapsed_min * fleet_count)

        compatible_count = max(
            1,
            sum(1 for printer in online_printers if is_job_compatible(job, printer)),
        )
        estimated_queue_min = backlog_work_min / compatible_count

        snapshots[str(job.id)] = WorkloadSnapshot(
            job_id=str(job.id),
            backlog_work_min=backlog_work_min,
            jobs_waiting=jobs_waiting,
            online_printers=len(online_printers),
            compatible_printers=compatible_count,
            estimated_queue_min=estimated_queue_min,
        )

        jobs_waiting += 1
        backlog_work_min += float(min_compatible_processing_minutes(job, printers))
        previous_arrival = job.created_at

    return snapshots

"""Matplotlib / Gantt chart colors and figure defaults."""

CHART_FIG_WIDTH_CAP_IN = 30.0
CHART_FIG_HEIGHT_CAP_IN = 28.0
CHART_DPI = 100

COLOR_VIP_PRINT = "#D4AF37"
COLOR_VIP_REM = "#E8C96A"
COLOR_ONSITE_PRINT = "#81D4FA"
COLOR_ONSITE_REM = "#B3E5FC"
COLOR_NORMAL_PRINT = "#AB47BC"
COLOR_NORMAL_REM = "#E1BEE7"

COLOR_LATE_FILL_PRINT = "#e85d5d"
COLOR_LATE_FILL_REM = "#f0a0a0"
COLOR_DONE_PRINT = "#9a9a9a"
COLOR_DONE_REM = "#c0c0c0"

EDGE_LATE_VIP = "#D4AF37"
EDGE_LATE_ONSITE = "#0288D1"
EDGE_LATE_NORMAL = "#6A1B9A"
EDGE_DOWNGRADE_HATCH = "#29B6F6"

LATE_EDGE_WIDTH_MULTIPLIER = 1.5
DOWNGRADE_HATCH_PATTERN = "////"

OFFHOURS_FACE = "#e4e4e4"
OFFHOURS_EDGE = "#8c8c8c"

RAIL_UPLOAD_LINE = "#1a1a1a"
RAIL_UPLOAD_TEXT = "#111111"
RAIL_DUE_LINE = "#d95f02"
RAIL_DUE_TEXT = "#a34902"

SOLVER_NOW_LINE = "#c62828"
