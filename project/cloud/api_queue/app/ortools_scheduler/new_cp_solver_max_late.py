# -*- coding: utf-8 -*-
"""CP solver with tiered max-late caps and escalated excess-tardiness penalties."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from ortools_scheduler.new_cp_solver import (
    DAY_SHIFT_END_MINUTE,
    DAY_SHIFT_START_MINUTE,
    DEFAULT_REMOVAL_TIME_MIN,
    DEFAULT_UPLOAD_TIME_DISTRIBUTION,
    DISPLAY_DAY_END_HOUR,
    DISPLAY_DAY_START_HOUR,
    FAILED_ASAP_OBJECTIVE_WEIGHT,
    ON_SITE_ASAP_OBJECTIVE_WEIGHT,
    FilamentColor,
    FilamentType,
    Job,
    JobStatus,
    MIN_DEADLINE_AFTER_SUBMIT as _BASE_MIN_DEADLINE_AFTER_SUBMIT,
    Printer,
    PrinterStatus,
    ROBOT_WAIT_OBJECTIVE_WEIGHT,
    SCHEDULE_EPOCH,
    UPLOAD_TIME_DAY_BAND_END_HOUR,
    UPLOAD_TIME_DAY_BAND_START_HOUR,
    UPLOAD_TIME_DAY_GAUSSIAN_MU_HOUR,
    UPLOAD_TIME_DAY_GAUSSIAN_SIGMA_HOUR,
    UPLOAD_TIME_DAY_INTERIOR_FLOOR,
    UPLOAD_TIME_NIGHT_BAND_WEIGHT,
    UPLOAD_TIME_SPAN_MINUTES,
    UploadTimeDistribution,
    UserType,
    add_scheduling_intervals,
    coerce_user_type,
    is_active_on_site_job,
    is_failed_job,
)

# Independent copy so max-late deadline_floor_context does not mutate the base solver map.
MIN_DEADLINE_AFTER_SUBMIT: Dict[UserType, timedelta] = dict(_BASE_MIN_DEADLINE_AFTER_SUBMIT)

"""CP-SAT model and solver tuning (see :mod:`ortools_scheduler.cp_scheduler`)."""


from typing import Dict  # type of TARDINESS_WEIGHT map


SHIFT_MINUTES = 24 * 60  # length of one calendar day in model minutes (modulo time-of-day constraints)
NIGHT_SHIFT_START = 5 * 60  # night window start: 05:00, minutes from local midnight
NIGHT_SHIFT_END = 8 * 60  # night window end: 08:00 (exclusive band used by strict start rules)

LONG_JOB_THRESHOLD = 8 * 60  # print_time (min) considered "long" for off-hours optimization

CP_SOLVER_MAX_TIME_SECONDS = 1.0  # wall-clock cap for one OR-Tools CpSolver.Solve call
NUM_SEARCH_WORKERS = 8  # parallel CP-SAT search threads (often ≈ CPU core count)

# Per-tier multiplier on late-job count and tardiness minutes in the scalar objective
TARDINESS_WEIGHT: Dict[UserType, int] = {
    UserType.ON_SITE: 5,  # highest relative penalty among tiers when this job is late
    UserType.FAILED: 4,  # below ON_SITE, above VIP
    UserType.VIP: 2,
    UserType.NORMAL: 1,  # baseline tier weight
}

# Soft cap on tardiness minutes beyond effective due (None = no excess cap for that tier).
MAX_LATE_AFTER_DUE_MINUTES: Dict[UserType, Optional[int]] = {
    UserType.NORMAL: 24 * 60,
    UserType.VIP: 12 * 60,
    UserType.ON_SITE: None,
    UserType.FAILED: None,
}

# Additional penalty on minutes late beyond MAX_LATE_AFTER_DUE_MINUTES (weighted by tier).
EXCESS_TARDINESS_OBJECTIVE_WEIGHT = 20_000

LATE_JOB_OBJECTIVE_WEIGHT = 1_000_000  # coefficient on sum(w_user * is_late); dominates tie-breakers
WEIGHTED_TARDINESS_OBJECTIVE_WEIGHT = 10_000  # coefficient on sum(w_user * tardiness_minutes)
MAKESPAN_OBJECTIVE_WEIGHT = 1  # coefficient on max_j end_j; keep small vs deadline terms
MAKESPAN_SCALE_WITH_NUM_JOBS = False  # if True, multiply makespan term by max(1, number of jobs)
MAX_TARDINESS_OBJECTIVE_WEIGHT = 50_000  # coefficient on max_j tardiness_j; 0 omits the term
SUM_COMPLETION_OBJECTIVE_WEIGHT = 1  # coefficient on sum_j end_j (average wait proxy)
PER_MACHINE_LAST_END_WEIGHT = 0  # coefficient on sum_p last_end_p; 0 disables per-machine spreading
BALANCE_SAME_MATERIAL_LOAD_WEIGHT = 1  # coefficient on same-filament load balance; 0 disables
LONG_JOB_DAY_SHIFT_MINUTE_WEIGHT = 5  # soft penalty per long-job minute in weekday 08:00-17:00

"""
OR-Tools CP-SAT scheduling core for the print farm (max-late variant).

Same structure as :mod:`ortools_scheduler.new_cp_solver`, plus tiered soft caps on
tardiness beyond effective due (VIP +12h, NORMAL +24h) with escalated excess penalties.
ON_SITE has no finish-by-17:00 bound, must start before the next day shift,
and a stronger tardiness weight (5).
"""


import time as time_module
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from statistics import mean, median
from typing import Any, Dict, List, Optional, Set, Tuple

from ortools.sat.python import cp_model


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------
# ``job_id -> (printer_id, start_min, end_min)`` for jobs already running on a machine.
LockedIntervals = Dict[str, Tuple[str, int, int]]


USER_TYPE_PRIORITY_RANK: Dict[UserType, int] = {
    UserType.ON_SITE: 0,
    UserType.FAILED: 1,
    UserType.VIP: 2,
    UserType.NORMAL: 3,
}


def user_type_priority_rank(job: Job) -> int:
    """Lower value = higher queue priority."""
    return USER_TYPE_PRIORITY_RANK[coerce_user_type(job.user_type)]


def dispatch_priority_key(
    rule: str,
    job: Job,
    *,
    epoch: datetime,
    printers: Optional[List[Printer]] = None,
    enforce_physical_due_floor: bool = True,
    prioritize_user_type: bool = False,
) -> Tuple[int, int, str]:
    """
    Shared dispatch key for greedy queue simulation and UI dispatch rules.

    ``prioritize_user_type=True`` enforces ON_SITE > FAILED > VIP > NORMAL before rule-specific tiebreakers.
    """
    ready = ready_minutes(job, epoch)
    tier_rank = user_type_priority_rank(job) if prioritize_user_type else 0
    if rule == "FIFO":
        return (tier_rank, ready, str(job.id))
    if rule == "EDF":
        due = compute_due_minutes(
            job,
            epoch,
            printers=printers,
            enforce_physical_floor=enforce_physical_due_floor,
        )
        return (tier_rank, due, str(job.id))
    raise ValueError(f"Unknown dispatch rule: {rule}")


@dataclass
class SolverRunStats:
    """Wall times and outcome of one ``build + solve`` cycle."""

    seconds_build: float
    seconds_solve: float
    status_name: str
    status_code: int
    objective: Optional[float]
    best_objective_bound: Optional[float]
    assignable_jobs: int
    scheduled_jobs: int
    wall_time_solver_reported: float


# ---------------------------------------------------------------------------
# Small datetime helpers (minute index vs SCHEDULE_EPOCH)
# ---------------------------------------------------------------------------


def minutes_since_epoch(dt: datetime, epoch: datetime) -> int:
    """Whole minutes from *epoch* to *dt* (floor)."""
    return int((dt - epoch).total_seconds() // 60)


def epoch_minute_of_day(epoch: datetime) -> int:
    """Minute-of-day [0, 1440) of the epoch instant — used in modulo wall-clock constraints."""
    return epoch.hour * 60 + epoch.minute


def ready_minutes(job: Job, epoch: datetime) -> int:
    """Earliest minute index when the job may start (upload / failure reprint time)."""
    ready_at = job.failed_at if job.failed_at is not None else job.created_at
    return max(0, minutes_since_epoch(ready_at, epoch))


def effective_submitted_user_type(job: Job) -> UserType:
    """Class at submission; defaults to current ``user_type`` if unset."""
    raw = job.submitted_user_type if job.submitted_user_type is not None else job.user_type
    return coerce_user_type(raw)


def is_on_site_downgraded_to_normal(job: Job) -> bool:
    """Submitted ON_SITE but scheduled as NORMAL (admission: <90% of print in remaining day shift)."""
    return effective_submitted_user_type(job) == UserType.ON_SITE and coerce_user_type(
        job.user_type
    ) == UserType.NORMAL


def effective_due_datetime(
    job: Job,
    printers: Optional[List[Printer]] = None,
    *,
    enforce_physical_floor: bool = True,
) -> datetime:
    """
    Latest wall time used as *due* for tardiness.

    Aligns with CP: completion is ``end`` after print + removal, so the due must not ignore
    physical minimum duration. When *printers* is provided, the physical floor uses the
    minimum ``print_time + removal_time`` over compatible online machines; otherwise it
    uses ``print_time + DEFAULT_REMOVAL_TIME_MIN``.
    """
    policy_floor = job.created_at + MIN_DEADLINE_AFTER_SUBMIT[coerce_user_type(job.user_type)]
    if coerce_user_type(job.user_type) == UserType.FAILED:
        return job.deadline_at
    if not enforce_physical_floor:
        return max(job.deadline_at, policy_floor)
    proc_min = min_compatible_processing_minutes(job, printers)
    physical_floor = job.created_at + timedelta(minutes=proc_min)
    return max(job.deadline_at, policy_floor, physical_floor)


def compute_due_minutes(
    job: Job,
    epoch: datetime,
    printers: Optional[List[Printer]] = None,
    *,
    enforce_physical_floor: bool = True,
) -> int:
    """Due minute index ``>= 0`` vs *epoch* (matches ``NewIntVar`` domains)."""
    return max(
        0,
        minutes_since_epoch(
            effective_due_datetime(
                job,
                printers=printers,
                enforce_physical_floor=enforce_physical_floor,
            ),
            epoch,
        ),
    )


def tardiness_weight(job: Job) -> int:
    """Scalar multiplier for this job's tardiness term (from :data:`TARDINESS_WEIGHT`)."""
    return TARDINESS_WEIGHT[coerce_user_type(job.user_type)]


def max_late_after_due_minutes(job: Job) -> Optional[int]:
    """Minutes beyond effective due before excess-tardiness penalty applies (``None`` = uncapped)."""
    return MAX_LATE_AFTER_DUE_MINUTES.get(coerce_user_type(job.user_type))


# ---------------------------------------------------------------------------
# Printer ↔ job compatibility (hard filter before variables)
# ---------------------------------------------------------------------------


def _filament_type_ok(job: Job, printer: Printer) -> bool:
    if job.filament_type == FilamentType.ANY or printer.filament_type == FilamentType.ANY:
        return True
    return job.filament_type == printer.filament_type


def _filament_color_ok(job: Job, printer: Printer) -> bool:
    if job.filament_color == FilamentColor.ANY or printer.filament_color == FilamentColor.ANY:
        return True
    return job.filament_color == printer.filament_color


def is_job_compatible(job: Job, printer: Printer) -> bool:
    """True iff the job may run on this printer in the model."""
    if printer.status != PrinterStatus.ONLINE:
        return False
    return is_job_hardware_compatible(job, printer)


def is_job_hardware_compatible(job: Job, printer: Printer) -> bool:
    """True iff filament + geometry match, ignoring online/offline status."""
    if not _filament_type_ok(job, printer):
        return False
    if not _filament_color_ok(job, printer):
        return False
    x, y, z = job.dimensions
    bed_x, bed_y = printer.bed_size
    if x > bed_x or y > bed_y or z > printer.max_height:
        return False
    return True


def min_compatible_processing_minutes(job: Job, printers: Optional[List[Printer]]) -> int:
    """
    Shortest print + removal among **online compatible** printers.

    Used for the physical ``created_at + processing`` floor in :func:`effective_due_datetime`
    so the due minute matches the shortest feasible processing time when the fleet is known.
    Falls back to ``print_time + DEFAULT_REMOVAL_TIME_MIN`` when *printers* is None or empty
    or no compatible machine exists.
    """
    if not printers:
        return int(job.print_time) + int(DEFAULT_REMOVAL_TIME_MIN)
    best: Optional[int] = None
    for p in printers:
        if is_job_compatible(job, p):
            v = int(job.print_time) + int(p.removal_time)
            best = v if best is None else min(best, v)
    if best is None:
        return int(job.print_time) + int(DEFAULT_REMOVAL_TIME_MIN)
    return int(best)


# ---------------------------------------------------------------------------
# ON_SITE “needs night” — used only when strict time windows are enabled
# ---------------------------------------------------------------------------


def remaining_weekday_day_shift_minutes_from(dt: datetime) -> int:
    """Minutes from max(dt, day open) to day close on a weekday; 0 on weekend or after close."""
    if dt.weekday() >= 5:
        return 0
    day_open = dt.replace(hour=DISPLAY_DAY_START_HOUR, minute=0, second=0, microsecond=0)
    day_close = dt.replace(hour=DISPLAY_DAY_END_HOUR, minute=0, second=0, microsecond=0)
    start = max(dt, day_open)
    if start >= day_close:
        return 0
    return int((day_close - start).total_seconds() // 60)


def on_site_same_day_window_minutes(job: Job, epoch: datetime) -> Tuple[int, int]:
    """
    Staffed window of the submission calendar day (08:00–17:00).

    Used by the admission-time 90% print check (calendar window plus earlier ON_SITE
    jobs). VIP/NORMAL occupancy is ignored. CP-SAT does not force the print to
    finish (or start) inside this window: an accepted ON_SITE job may run into
    the night if a later job overruns.
    Returns ``(day_open_min, day_close_min)`` as minute indices since *epoch*.
    """
    created = job.created_at
    day_open = created.replace(
        hour=DISPLAY_DAY_START_HOUR, minute=0, second=0, microsecond=0
    )
    day_close = created.replace(
        hour=DISPLAY_DAY_END_HOUR, minute=0, second=0, microsecond=0
    )
    return minutes_since_epoch(day_open, epoch), minutes_since_epoch(day_close, epoch)


def on_site_requires_night_start(job: Job, epoch: datetime, printers: List[Printer]) -> bool:
    """
    Legacy helper: previously routed long ON_SITE jobs to the early-morning window.

    ON_SITE no longer uses a night-start window, so this always returns False.
    """
    return False


def is_on_site_upload_allowed(dt: datetime) -> bool:
    """Mon–Fri and local time in [day start, day end) — when an ON_SITE job may be submitted."""
    if dt.weekday() >= 5:
        return False
    mod = dt.hour * 60 + dt.minute
    return DAY_SHIFT_START_MINUTE <= mod < DAY_SHIFT_END_MINUTE


def validate_on_site_submission_windows(jobs: List[Job]) -> None:
    """
    Enforce ON_SITE submission-time policy for all active jobs.

    Any job that was originally submitted as ON_SITE (including those later downgraded
    to NORMAL) must have ``created_at`` on a weekday and in [08:00, 17:00).
    """
    for job in jobs:
        if job.status in (JobStatus.CANCELLED,):
            continue
        submitted_type = effective_submitted_user_type(job)
        if submitted_type != UserType.ON_SITE:
            continue
        if coerce_user_type(job.user_type) == UserType.FAILED:
            continue
        if is_on_site_upload_allowed(job.created_at):
            continue
        raise RuntimeError(
            "Invalid ON_SITE submission window for job "
            f"{job.id}: created_at={job.created_at.isoformat(sep=' ', timespec='minutes')} "
            f"(must be weekday between {DISPLAY_DAY_START_HOUR:02d}:00 and {DISPLAY_DAY_END_HOUR:02d}:00)."
        )


def next_on_site_night_print_start_minute_index(need_min: int, epoch: datetime) -> int:
    """Earliest t >= need_min where an ON_SITE night start may occur (weekday 05:00–08:00)."""
    need_min = max(0, int(need_min))
    cur = epoch + timedelta(minutes=need_min)
    for _ in range(400):
        wd = cur.weekday()
        if wd >= 5:
            add_days = 2 if wd == 5 else 1
            nxt = cur.date() + timedelta(days=add_days)
            cur = datetime.combine(nxt, time(NIGHT_SHIFT_START // 60, NIGHT_SHIFT_START % 60))
            continue
        day = cur.date()
        win_open = datetime.combine(day, time(NIGHT_SHIFT_START // 60, NIGHT_SHIFT_START % 60))
        win_close = datetime.combine(day, time(NIGHT_SHIFT_END // 60, NIGHT_SHIFT_END % 60))
        if cur < win_open:
            cur = win_open
            continue
        if cur < win_close:
            return minutes_since_epoch(cur, epoch)
        cur = datetime.combine(day + timedelta(days=1), time(0, 0))
    return need_min


def next_on_site_print_start_minute_index(need_min: int, epoch: datetime) -> int:
    """
    Earliest minute index t >= need_min when ON_SITE may start printing: weekday day window, or
    anytime on weekends (off-hours tier).
    """
    need_min = max(0, int(need_min))
    cur = epoch + timedelta(minutes=need_min)
    if cur.weekday() >= 5:
        return need_min
    for _ in range(400):
        wd = cur.weekday()
        if wd >= 5:
            return minutes_since_epoch(cur, epoch)
        day = cur.date()
        day_open = datetime.combine(day, time(DISPLAY_DAY_START_HOUR, 0))
        day_end = datetime.combine(day, time(DISPLAY_DAY_END_HOUR, 0))
        if cur < day_open:
            cur = day_open
            continue
        if cur < day_end:
            return minutes_since_epoch(cur, epoch)
        cur = datetime.combine(day + timedelta(days=1), time(0, 0))
    return need_min


def relabel_jobs_by_upload_order(jobs: List[Job]) -> None:
    """Set ``job.id`` to ``'1'``…``'N'`` by ``created_at``, tie-break by previous id."""
    ranked = sorted(jobs, key=lambda j: (j.created_at, j.id))
    for i, j in enumerate(ranked, start=1):
        j.id = str(i)


# ---------------------------------------------------------------------------
# Planning horizon — upper bound on all ``start`` / ``end`` indices
# ---------------------------------------------------------------------------


def planning_horizon(
    printers: List[Printer],
    jobs: List[Job],
    epoch: datetime,
    now_minutes: Optional[int] = None,
) -> int:
    """
    Conservative ceiling so every job can still be placed (serial backlog + due dates + ``now`` floor).

    If ``now_minutes`` is set (simulation clock), each flexible job has
    ``start >= max(ready, now)``; the horizon must extend far enough or domains become empty.
    """
    removal_max = max((p.removal_time for p in printers), default=0)
    max_print = max((j.print_time for j in jobs), default=0)
    total_serial = sum(j.print_time + removal_max for j in jobs)
    max_due = max((compute_due_minutes(j, epoch, printers) for j in jobs), default=0)
    max_ready = max((ready_minutes(j, epoch) for j in jobs), default=0)
    now_f = max(0, int(now_minutes)) if now_minutes is not None else 0
    legacy = max(total_serial + max_ready, max_due) + max_print + 24 * 60

    max_lb_plus_proc = 0
    for j in jobs:
        lb = max(ready_minutes(j, epoch), now_f)
        best = 0
        for p in printers:
            if is_job_compatible(j, p):
                best = max(best, j.print_time + p.removal_time)
        if best > 0:
            max_lb_plus_proc = max(max_lb_plus_proc, lb + best)

    # Arm serializes 5-minute unloads; leave room for queued removals plus backlog.
    arm_serial = len(jobs) * max(1, removal_max)
    # Add a significant buffer (e.g., 2 days) to ensure the horizon is never the bottleneck
    # during high-load batch solves or when calculating 'earliest possible' completions.
    return max(legacy, max_lb_plus_proc + 24 * 60, arm_serial) + 48 * 60


def weekend_solver_blocks_minutes(epoch: datetime, horizon: int) -> List[Tuple[int, int]]:
    """
    Optional no-print intervals (minute indices) — this project does **not** forbid weekends in CP;
    printing is allowed; weekend is the same “off-hours” tier as night in KPIs. API kept for symmetry.
    """
    del epoch, horizon
    return []


# ---------------------------------------------------------------------------
# Assignable set + locked job validation
# ---------------------------------------------------------------------------


def _collect_assignable(
    printers: List[Printer],
    jobs: List[Job],
    locked_intervals: LockedIntervals,
) -> List[Job]:
    """Jobs that appear in the model: unfinished locked/runnable jobs only."""
    assignable: List[Job] = []
    printer_by_id = {p.id: p for p in printers}
    for job in jobs:
        if job.status in (JobStatus.COMPLETED, JobStatus.CANCELLED):
            continue
        if job.id in locked_intervals:
            pr_id, _, _ = locked_intervals[job.id]
            p = printer_by_id.get(pr_id)
            if p is None or not is_job_hardware_compatible(job, p):
                raise ValueError(
                    f"Locked job {job.id} is incompatible with printer {pr_id!r} or printer missing."
                )
            assignable.append(job)
        elif any(is_job_compatible(job, p) for p in printers):
            assignable.append(job)
    return assignable


def assert_no_overlapping_assignments(
    jobs: List[Job],
    *,
    context: str = "schedule",
) -> None:
    """
    Fail fast when two scheduled jobs overlap on the same printer.

    This is a hard safety guard on exported schedules. Intervals are treated as
    half-open ``[start, end)`` so touching at boundaries is allowed.
    """
    by_printer: Dict[str, List[Tuple[int, int, str]]] = defaultdict(list)
    for job in jobs:
        if job.status != JobStatus.SCHEDULED:
            continue
        if job.assigned_printer is None or job.start_time is None or job.end_time is None:
            continue
        start = int(job.start_time)
        end = int(job.end_time)
        if end <= start:
            raise RuntimeError(
                f"{context}: invalid non-positive interval for job {job.id} "
                f"on printer {job.assigned_printer!r}: [{start}, {end})."
            )
        by_printer[str(job.assigned_printer)].append((start, end, str(job.id)))
        if (
            job.scrap_printer_id is not None
            and job.scrap_start_time is not None
            and job.scrap_unload_end is not None
        ):
            by_printer[str(job.scrap_printer_id)].append(
                (
                    int(job.scrap_start_time),
                    int(job.scrap_unload_end),
                    f"{job.id}_scrap",
                )
            )

    conflicts: List[str] = []
    for printer_id, intervals in by_printer.items():
        ordered = sorted(intervals, key=lambda it: (it[0], it[1], it[2]))
        prev_start, prev_end, prev_job = ordered[0]
        for start, end, job_id in ordered[1:]:
            if start < prev_end:
                conflicts.append(
                    f"printer={printer_id!r} job {prev_job} [{prev_start}, {prev_end}) "
                    f"overlaps job {job_id} [{start}, {end})"
                )
                continue
            prev_start, prev_end, prev_job = start, end, job_id

    if conflicts:
        details = "; ".join(conflicts[:5])
        more = len(conflicts) - 5
        if more > 0:
            details += f"; ... and {more} more conflict(s)"
        raise RuntimeError(f"{context}: overlapping assignments detected: {details}")


# ---------------------------------------------------------------------------
# Build CP-SAT model
# ---------------------------------------------------------------------------


def build_schedule(
    printers: List[Printer],
    jobs: List[Job],
    epoch: datetime,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    relax_time_window_constraints: bool = True,
    skip_weekend_blocks: bool = False,
    enforce_physical_due_floor: bool = True,
    minimize_job_id: Optional[str] = None,
    hard_deadline_job_ids: Optional[Set[str]] = None,
    max_time_seconds: Optional[float] = None,
) -> Tuple[cp_model.CpSolver, Dict]:
    """
    Construct the model and return an *unsolved* ``CpSolver`` plus context dict.

    Parameters
    ----------
    relax_time_window_constraints
        If True (recommended for queueing), omit legacy modulo wall-clock bands.
        A newly submitted ON_SITE job must start in the remaining day shift (90% of
        print before 17:00). Every accepted ON_SITE job must start before the next
        day shift (walk-in pickup the same day); finish after 17:00 is allowed.
        ON_SITE starts are pulled ASAP. Same-printer ON_SITE FIFO still applies.
        FAILED reprints cannot start in weekday 08:00–17:00 when that day has an
        ON_SITE submission, and on the same printer they start after ON_SITE jobs.
    skip_weekend_blocks
        If False, append legacy weekend forbid intervals (none in this project — see
        :func:`weekend_solver_blocks_minutes`).
    minimize_job_id
        If set, build the **same soft multi-objective** as the main solver, then
        :func:`estimate_deadline_safe_earliest_cp` runs a second phase that minimizes
        that job's ``end`` among soft-optimal (or best-found) schedules.
    hard_deadline_job_ids
        Optional job ids that must finish by their effective due (hard ``end <= due``).
        Unused by the current earliest query (same soft dues as the main solve).
    max_time_seconds
        Optional wall-clock cap for ``CpSolver.Solve``. Defaults to
        ``CP_SOLVER_MAX_TIME_SECONDS``.
    """
    model = cp_model.CpModel()
    locked_intervals = locked_intervals or {}
    locked_ids = set(locked_intervals.keys())
    hard_due_ids = {str(jid) for jid in (hard_deadline_job_ids or set())}
    now_floor: Optional[int] = max(0, int(now_minutes)) if now_minutes is not None else None

    assignable = _collect_assignable(printers, jobs, locked_intervals)
    if not assignable:
        raise RuntimeError("No job has a compatible online printer; check data.")

    # Horizon must cover both policy due dates and queueing backlog;
    # too small makes domains empty and yields artificial infeasibility.
    horizon = planning_horizon(printers, assignable, epoch, now_minutes=now_minutes)

    due_by_job_id = {
        job.id: compute_due_minutes(
            job,
            epoch,
            printers,
            enforce_physical_floor=enforce_physical_due_floor,
        )
        for job in assignable
    }
    interval_ctx = add_scheduling_intervals(
        model,
        printers,
        assignable,
        due_by_job_id=due_by_job_id,
        locked_intervals=locked_intervals,
        now_floor=now_floor,
        horizon=horizon,
        epoch=epoch,
        skip_weekend_blocks=skip_weekend_blocks,
        policy_jobs=jobs,
    )
    job_vars = interval_ctx["job_vars"]
    wait_vars = interval_ctx["wait_vars"]
    scrap_vars = interval_ctx["scrap_vars"]

    if minimize_job_id is not None and minimize_job_id not in job_vars:
        raise RuntimeError(f"minimize_job_id={minimize_job_id!r} is not in the assignable set.")

    # Optional hard due protection (legacy / explicit callers only).
    for job in assignable:
        if str(job.id) not in hard_due_ids:
            continue
        if job_vars[job.id].get("locked"):
            continue
        model.Add(job_vars[job.id]["end"] <= job_vars[job.id]["due"])

    # --- Soft multi-objective (identical for main solve and earliest-finish queries) ---
    late_job_vars = []
    tardiness_vars = []
    for job in assignable:
        due = job_vars[job.id]["due"]
        end = job_vars[job.id]["end"]
        w = tardiness_weight(job)

        late_job = model.NewBoolVar(f"late_{job.id}")
        model.Add(end <= due).OnlyEnforceIf(late_job.Not())
        model.Add(end >= due + 1).OnlyEnforceIf(late_job)
        job_vars[job.id]["late"] = late_job

        weighted_late_job = model.NewIntVar(0, w, f"weighted_late_{job.id}")
        model.Add(weighted_late_job == w * late_job)
        late_job_vars.append(weighted_late_job)

        tardiness = model.NewIntVar(0, horizon, f"tardiness_{job.id}")
        model.Add(tardiness >= end - due)

        job_vars[job.id]["tardiness"] = tardiness

        weighted_tardiness = model.NewIntVar(0, horizon * w, f"weighted_tardiness_{job.id}")
        model.Add(weighted_tardiness == w * tardiness)
        tardiness_vars.append(weighted_tardiness)

    excess_tardiness_vars = []
    for job in assignable:
        cap = max_late_after_due_minutes(job)
        if cap is None:
            continue
        tardiness = job_vars[job.id]["tardiness"]
        w = tardiness_weight(job)
        excess = model.NewIntVar(0, horizon, f"excess_tardiness_{job.id}")
        model.Add(excess >= tardiness - int(cap))
        model.Add(excess <= tardiness)
        job_vars[job.id]["excess_tardiness"] = excess
        weighted_excess = model.NewIntVar(0, horizon * w, f"weighted_excess_tardiness_{job.id}")
        model.Add(weighted_excess == w * excess)
        excess_tardiness_vars.append(weighted_excess)

    # Makespan = max completion time over all jobs in this model
    makespan = model.NewIntVar(0, horizon, "makespan")
    model.AddMaxEquality(makespan, [job_vars[job.id]["end"] for job in assignable])

    n_assignable = max(1, len(assignable))
    makespan_multiplier = MAKESPAN_OBJECTIVE_WEIGHT * (
        n_assignable if MAKESPAN_SCALE_WITH_NUM_JOBS else 1
    )

    objective_terms = []

    if LATE_JOB_OBJECTIVE_WEIGHT:
        # Primary pressure: avoid late jobs, weighted by customer class.
        objective_terms.append(LATE_JOB_OBJECTIVE_WEIGHT * sum(late_job_vars))

    weighted_tardiness_total = sum(tardiness_vars)
    if WEIGHTED_TARDINESS_OBJECTIVE_WEIGHT:
        # Secondary pressure: reduce late minutes when lateness cannot be avoided.
        objective_terms.append(WEIGHTED_TARDINESS_OBJECTIVE_WEIGHT * weighted_tardiness_total)
    else:
        objective_terms.append(weighted_tardiness_total)

    if EXCESS_TARDINESS_OBJECTIVE_WEIGHT and excess_tardiness_vars:
        # Escalated pressure on minutes beyond tier max-late cap (24h NORMAL, 12h VIP).
        objective_terms.append(EXCESS_TARDINESS_OBJECTIVE_WEIGHT * sum(excess_tardiness_vars))

    if MAX_TARDINESS_OBJECTIVE_WEIGHT:
        max_tardiness = model.NewIntVar(0, horizon, "max_tardiness")
        for job in assignable:
            model.Add(max_tardiness >= job_vars[job.id]["tardiness"])
        # Fairness pressure: avoids solutions where one job is very late but average tardiness looks good.
        objective_terms.append(MAX_TARDINESS_OBJECTIVE_WEIGHT * max_tardiness)

    if SUM_COMPLETION_OBJECTIVE_WEIGHT:
        sum_completion = sum(job_vars[j.id]["end"] for j in assignable)
        # Optional flow-time proxy; keep small vs tardiness terms to avoid deadline-blind behavior.
        objective_terms.append(SUM_COMPLETION_OBJECTIVE_WEIGHT * sum_completion)

    objective_terms.append(makespan_multiplier * makespan)

    if PER_MACHINE_LAST_END_WEIGHT:
        machine_last: Dict[str, Any] = {}
        for printer in printers:
            machine_last[printer.id] = model.NewIntVar(0, horizon, f"machine_last_{printer.id}")

        for job in assignable:
            end = job_vars[job.id]["end"]
            if job_vars[job.id].get("locked"):
                pr_id = locked_intervals[job.id][0]
                model.Add(machine_last[pr_id] >= end)
            else:
                for printer_id, presence in job_vars[job.id]["presences"].items():
                    model.Add(machine_last[printer_id] >= end).OnlyEnforceIf(presence)

        objective_terms.append(
            # Encourages balancing tail completion across machines instead of one very long tail.
            PER_MACHINE_LAST_END_WEIGHT * sum(machine_last[p.id] for p in printers)
        )

    if BALANCE_SAME_MATERIAL_LOAD_WEIGHT:
        # Balance effective busy minutes across ONLINE equivalent printers (same material + color).
        # This breaks symmetry and avoids routing all compatible jobs to one identical machine.
        load_by_printer: Dict[str, Any] = {}
        serial_upper = sum(
            int(j.print_time) + max((int(p.removal_time) for p in printers), default=0)
            for j in assignable
        )
        for printer in printers:
            terms = []
            for job in assignable:
                if job.id in locked_intervals:
                    pr_id, s, e = locked_intervals[job.id]
                    if pr_id == printer.id:
                        terms.append(int(job.print_time) + int(printer.removal_time))
                    continue
                presence = job_vars[job.id]["presences"].get(printer.id)
                if presence is None:
                    continue
                dur = next(
                    (
                        int(job.print_time) + int(p.removal_time)
                        for p in printers
                        if p.id == printer.id
                    ),
                    int(job.print_time),
                )
                terms.append(dur * presence)
            load = model.NewIntVar(0, max(0, serial_upper), f"load_{printer.id}")
            model.Add(load == (sum(terms) if terms else 0))
            load_by_printer[printer.id] = load

        groups: Dict[Tuple[Any, Any], List[Printer]] = defaultdict(list)
        for p in printers:
            if p.status == PrinterStatus.ONLINE:
                groups[(p.filament_type, p.filament_color)].append(p)

        balance_terms: List[Any] = []
        for plist in groups.values():
            if len(plist) < 2:
                continue
            for i in range(len(plist)):
                for j in range(i + 1, len(plist)):
                    pi = plist[i].id
                    pj = plist[j].id
                    diff = model.NewIntVar(0, max(0, serial_upper), f"load_diff_{pi}_{pj}")
                    model.AddAbsEquality(diff, load_by_printer[pi] - load_by_printer[pj])
                    balance_terms.append(diff)
        if balance_terms:
            objective_terms.append(BALANCE_SAME_MATERIAL_LOAD_WEIGHT * sum(balance_terms))

    if LONG_JOB_DAY_SHIFT_MINUTE_WEIGHT:
        # Soft preference for long jobs: allow any start time, but penalize overlap with
        # weekday staffed hours so the solver naturally pushes long-runtime minutes to off-hours.
        day_overlap_terms: List[Any] = []
        horizon_end = int(horizon)
        epoch_midnight = epoch.replace(hour=0, minute=0, second=0, microsecond=0)
        total_days = max(1, (horizon_end // SHIFT_MINUTES) + 3)
        day_windows: List[Tuple[int, int]] = []
        for day_i in range(total_days):
            day_dt = epoch_midnight + timedelta(days=day_i)
            day_start_dt = day_dt.replace(hour=DISPLAY_DAY_START_HOUR, minute=0)
            day_end_dt = day_dt.replace(hour=DISPLAY_DAY_END_HOUR, minute=0)
            day_start = minutes_since_epoch(day_start_dt, epoch)
            day_end = minutes_since_epoch(day_end_dt, epoch)
            if day_end <= 0 or day_start >= horizon_end:
                continue
            day_windows.append((max(0, day_start), min(horizon_end, day_end)))

        for job in assignable:
            if (
                job.id in locked_ids
                or is_active_on_site_job(job, locked_ids)
                or int(job.print_time) <= LONG_JOB_THRESHOLD
            ):
                continue
            start = job_vars[job.id]["start"]
            end = job_vars[job.id]["end"]
            for wi, (day_start, day_end) in enumerate(day_windows):
                win_len = max(0, int(day_end - day_start))
                if win_len <= 0:
                    continue
                # overlap = max(0, min(end, day_end) - max(start, day_start))
                min_end = model.NewIntVar(0, horizon_end, f"day_min_end_{job.id}_{wi}")
                model.AddMinEquality(min_end, [end, int(day_end)])
                max_start = model.NewIntVar(0, horizon_end, f"day_max_start_{job.id}_{wi}")
                model.AddMaxEquality(max_start, [start, int(day_start)])
                raw_overlap = model.NewIntVar(-horizon_end, horizon_end, f"day_raw_overlap_{job.id}_{wi}")
                model.Add(raw_overlap == min_end - max_start)
                overlap = model.NewIntVar(0, win_len, f"day_overlap_{job.id}_{wi}")
                model.AddMaxEquality(overlap, [raw_overlap, 0])
                day_overlap_terms.append(overlap)

        if day_overlap_terms:
            objective_terms.append(LONG_JOB_DAY_SHIFT_MINUTE_WEIGHT * sum(day_overlap_terms))

    if ON_SITE_ASAP_OBJECTIVE_WEIGHT:
        onsite_starts = [
            job_vars[job.id]["start"]
            for job in assignable
            if is_active_on_site_job(job, locked_ids)
        ]
        if onsite_starts:
            objective_terms.append(ON_SITE_ASAP_OBJECTIVE_WEIGHT * sum(onsite_starts))

    if FAILED_ASAP_OBJECTIVE_WEIGHT:
        failed_starts = [
            job_vars[job.id]["start"]
            for job in assignable
            if is_failed_job(job) and not job_vars[job.id].get("locked")
        ]
        if failed_starts:
            objective_terms.append(FAILED_ASAP_OBJECTIVE_WEIGHT * sum(failed_starts))

    if ROBOT_WAIT_OBJECTIVE_WEIGHT and wait_vars:
        objective_terms.append(ROBOT_WAIT_OBJECTIVE_WEIGHT * sum(wait_vars))

    soft_objective = sum(objective_terms)
    model.Minimize(soft_objective)

    solver = cp_model.CpSolver()
    time_limit = (
        float(max_time_seconds)
        if max_time_seconds is not None
        else float(CP_SOLVER_MAX_TIME_SECONDS)
    )
    solver.parameters.max_time_in_seconds = max(0.01, time_limit)
    solver.parameters.num_search_workers = int(NUM_SEARCH_WORKERS)

    return solver, {
        "model": model,
        "job_vars": job_vars,
        "scrap_vars": scrap_vars,
        "soft_objective": soft_objective,
        "minimize_job_id": minimize_job_id,
    }


# ---------------------------------------------------------------------------
# Earliest-finish CP query (same soft model as main solve + min new-job end)
# ---------------------------------------------------------------------------


EARLIEST_QUERY_MAX_TIME_SECONDS = float(CP_SOLVER_MAX_TIME_SECONDS)  # total budget across both phases


@dataclass(frozen=True)
class EarliestInsertResult:
    """Result of an earliest-finish CP query (same model as the main solver)."""

    earliest_completion_at: Optional[datetime]
    earliest_deadline_at: Optional[datetime]
    soft_objective: Optional[int]
    status: str  # OPTIMAL | FEASIBLE | INFEASIBLE
    committed_protected: bool = False
    completion_minutes: Optional[int] = None


def estimate_deadline_safe_earliest_cp(
    new_job: Job,
    existing_jobs: List[Job],
    printers: List[Printer],
    epoch: datetime,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    enforce_physical_due_floor: bool = True,
    relax_time_window_constraints: bool = False,
    max_time_seconds: Optional[float] = None,
) -> EarliestInsertResult:
    """
    Earliest finish / deadline for ``new_job`` under the same CP model as the final solver.

    Same hard/soft constraints as normal CP-SAT (no hard due protection on prior jobs).
    Two-phase solve:
      1. Minimize the final-solver soft objective.
      2. Among schedules that keep that soft cost, minimize ``new_job.end``.

    Returns completion and deadline datetimes. Deadline is completion raised to the
    physical processing floor (and optional policy floor via the caller).
    """
    locked_intervals = locked_intervals or {}
    budget = float(max_time_seconds if max_time_seconds is not None else EARLIEST_QUERY_MAX_TIME_SECONDS)
    empty = EarliestInsertResult(
        earliest_completion_at=None,
        earliest_deadline_at=None,
        soft_objective=None,
        status="INFEASIBLE",
        committed_protected=False,
        completion_minutes=None,
    )

    all_active = [j for j in existing_jobs if j.status not in (JobStatus.COMPLETED, JobStatus.CANCELLED)]
    # Same model as the main solve: keep the job's real due; dues stay soft.
    query_job = replace(
        new_job,
        status=JobStatus.PENDING,
        assigned_printer=None,
        start_time=None,
        print_end_time=None,
        unload_start_time=None,
        end_time=None,
    )
    all_active.append(query_job)

    assignable = _collect_assignable(printers, all_active, locked_intervals)
    if not assignable or not any(str(j.id) == str(new_job.id) for j in assignable):
        return empty

    try:
        solver, ctx = build_schedule(
            printers,
            all_active,
            epoch,
            locked_intervals=locked_intervals,
            now_minutes=now_minutes,
            relax_time_window_constraints=relax_time_window_constraints,
            enforce_physical_due_floor=enforce_physical_due_floor,
            minimize_job_id=str(new_job.id),
        )
    except RuntimeError:
        return empty

    model = ctx["model"]
    job_vars = ctx["job_vars"]
    soft_objective = ctx["soft_objective"]

    phase_time = max(0.5, budget / 2.0)
    solver.parameters.max_time_in_seconds = phase_time

    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return empty

    soft_best = int(round(solver.ObjectiveValue()))
    end_after_soft = int(solver.Value(job_vars[new_job.id]["end"]))
    phase1_name = "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE"

    # Phase 2: earliest finish for the query job without worsening soft quality.
    model.ClearObjective()
    model.Add(soft_objective <= soft_best)
    model.Minimize(job_vars[new_job.id]["end"])
    solver.parameters.max_time_in_seconds = phase_time

    status2 = solver.Solve(model)
    if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        finish_idx = int(solver.Value(job_vars[new_job.id]["end"]))
        status_name = "OPTIMAL" if status2 == cp_model.OPTIMAL else "FEASIBLE"
    else:
        finish_idx = end_after_soft
        status_name = phase1_name

    completion_at = epoch + timedelta(minutes=finish_idx)
    proc_floor = new_job.created_at + timedelta(
        minutes=max(1, min_compatible_processing_minutes(new_job, printers))
    )
    # Deadline floor is completion (and physical processing); policy tier floors are
    # applied by callers (UI / fixed policies), not here — Random System zeros them.
    deadline_at = max(completion_at, proc_floor)

    return EarliestInsertResult(
        earliest_completion_at=completion_at,
        earliest_deadline_at=deadline_at,
        soft_objective=soft_best,
        status=status_name,
        committed_protected=False,
        completion_minutes=finish_idx,
    )


def solve_and_export(
    printers: List[Printer],
    jobs: List[Job],
    epoch: Optional[datetime] = None,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    relax_time_window_constraints: bool = True,
    compare_to_assignable_job_ids: Optional[Set[str]] = None,
    enforce_physical_due_floor: bool = True,
    max_time_seconds: Optional[float] = None,
) -> Tuple[List[Job], SolverRunStats]:
    """
    Run CP-SAT and write ``start_time``, ``end_time``, ``assigned_printer``, ``status`` on *jobs*.

    Jobs not in the assignable set keep ``PENDING``. Raises ``RuntimeError`` if infeasible or unknown.

    compare_to_assignable_job_ids
        Optional set from the *previous* successful solve (e.g. rolling simulation). If the model is
        infeasible, the error message includes which job ids were added/removed vs that set.
    max_time_seconds
        Optional wall-clock cap for the CP-SAT solve. Defaults to ``CP_SOLVER_MAX_TIME_SECONDS``.
    """
    epoch = epoch or SCHEDULE_EPOCH
    locked_intervals = locked_intervals or {}
    validate_on_site_submission_windows(jobs)
    assignable_list = _collect_assignable(printers, jobs, locked_intervals)
    
    assignable_n = len(assignable_list)
    cur_assignable_ids = {j.id for j in assignable_list}

    t0 = time_module.perf_counter()
    solver, ctx = build_schedule(
        printers,
        jobs,
        epoch,
        locked_intervals=locked_intervals,
        now_minutes=now_minutes,
        relax_time_window_constraints=relax_time_window_constraints,
        enforce_physical_due_floor=enforce_physical_due_floor,
        max_time_seconds=max_time_seconds,
    )
    model = ctx["model"]
    job_vars = ctx["job_vars"]
    scrap_vars = ctx.get("scrap_vars") or {}
    t_build = time_module.perf_counter() - t0

    t1 = time_module.perf_counter()
    status = solver.Solve(model)
    t_solve = time_module.perf_counter() - t1

    wall_rep = float(solver.WallTime())
    obj: Optional[float] = None
    try:
        obj = float(solver.ObjectiveValue())
    except Exception:
        pass
    bnd: Optional[float] = None
    try:
        bnd = float(solver.BestObjectiveBound())
    except Exception:
        pass

    stats = SolverRunStats(
        seconds_build=t_build,
        seconds_solve=t_solve,
        status_name=solver.StatusName(status),
        status_code=int(status),
        objective=obj,
        best_objective_bound=bnd,
        assignable_jobs=assignable_n,
        scheduled_jobs=0,
        wall_time_solver_reported=wall_rep,
    )

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        extra = ""
        if compare_to_assignable_job_ids is not None:
            prev = compare_to_assignable_job_ids
            added = sorted(cur_assignable_ids - prev)
            removed = sorted(prev - cur_assignable_ids)
            extra = (
                f"\nVersus previous successful assignable set: "
                f"+{len(added)} {added if added else '[]'}, "
                f"-{len(removed)} {removed if removed else '[]'}."
            )
        raise RuntimeError(
            f"No feasible schedule found ({stats.status_name}). "
            f"Build {stats.seconds_build:.3f}s, solve {stats.seconds_solve:.3f}s. "
            "Try relaxing time windows, shortening jobs, adding printers, or increasing the horizon."
            f"{extra}"
        )

    scheduled_n = 0
    for job in jobs:
        if job.id not in job_vars:
            if job.status not in (JobStatus.COMPLETED, JobStatus.CANCELLED):
                job.status = JobStatus.PENDING
            continue
        job.start_time = int(solver.Value(job_vars[job.id]["start"]))
        job.print_end_time = int(solver.Value(job_vars[job.id]["print_end"]))
        job.unload_start_time = int(solver.Value(job_vars[job.id]["unload_start"]))
        job.end_time = int(solver.Value(job_vars[job.id]["end"]))
        if job_vars[job.id].get("locked"):
            pr_id, _s, _e = locked_intervals[job.id]
            job.assigned_printer = pr_id
        else:
            assigned_printer = None
            for printer_id, presence in job_vars[job.id]["presences"].items():
                if solver.Value(presence):
                    assigned_printer = printer_id
                    break
            job.assigned_printer = assigned_printer
        job.status = JobStatus.SCHEDULED
        scheduled_n += 1
        scrap = scrap_vars.get(str(job.id))
        if scrap is not None:
            job.scrap_unload_start = int(solver.Value(scrap["unload_start"]))
            job.scrap_unload_end = int(solver.Value(scrap["unload_end"]))

    stats = replace(stats, scheduled_jobs=scheduled_n)
    assert_no_overlapping_assignments(
        jobs,
        context=f"solve_and_export[{stats.status_name}]",
    )
    return jobs, stats


def format_solver_stats(s: SolverRunStats) -> str:
    """One-line summary for logging."""
    total = s.seconds_build + s.seconds_solve
    obj = f"{s.objective:.2f}" if s.objective is not None else "n/a"
    return (
        f"Solver: build {s.seconds_build*1000:.1f} ms + solve {s.seconds_solve*1000:.1f} ms "
        f"= {total*1000:.1f} ms | CP-SAT wall {s.wall_time_solver_reported*1000:.1f} ms | "
        f"{s.status_name} | objective {obj} | assignable {s.assignable_jobs} | scheduled {s.scheduled_jobs}"
    )


def _linear_percentile(sorted_vals: List[float], q: float) -> float:
    """q in [0, 1], *sorted_vals* non-decreasing."""
    if not sorted_vals:
        return float("nan")
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


@dataclass(frozen=True)
class JobDeadlineTiming:
    """Per-job deadline vs completion for a solved or partially solved workload."""

    job_id: str
    status: JobStatus
    requested_deadline_at: datetime
    effective_due_at: datetime
    requested_lead_min: float
    """Minutes from submission to user-requested ``deadline_at``."""

    effective_lead_min: float
    """Minutes from submission to :func:`effective_due_datetime` (solver due)."""

    finish_at: Optional[datetime]
    minutes_vs_deadline: Optional[int]
    """``finish - due`` in minutes; positive = late, negative = early, ``None`` if unfinished."""

    tardiness_min: Optional[int]
    """``max(0, minutes_vs_deadline)``; ``None`` when the job has no finish time."""


def compute_job_deadline_timings(
    jobs: List[Job],
    printers: List[Printer],
    epoch: datetime,
    *,
    enforce_physical_due_floor: bool = True,
) -> List[JobDeadlineTiming]:
    """
    Deadline and lateness for every input job.

    Uses the same effective due rule as CP tardiness (:func:`effective_due_datetime`).
    """
    rows: List[JobDeadlineTiming] = []
    for job in jobs:
        due_at = effective_due_datetime(
            job,
            printers,
            enforce_physical_floor=enforce_physical_due_floor,
        )
        requested_lead = (job.deadline_at - job.created_at).total_seconds() / 60.0
        effective_lead = (due_at - job.created_at).total_seconds() / 60.0
        common = dict(
            job_id=str(job.id),
            status=job.status,
            requested_deadline_at=job.deadline_at,
            effective_due_at=due_at,
            requested_lead_min=requested_lead,
            effective_lead_min=effective_lead,
        )
        if (
            job.status == JobStatus.SCHEDULED
            and job.end_time is not None
            and job.assigned_printer
        ):
            finish_at = epoch + timedelta(minutes=int(job.end_time))
            due_m = compute_due_minutes(
                job,
                epoch,
                printers,
                enforce_physical_floor=enforce_physical_due_floor,
            )
            delta = int(job.end_time) - due_m
            rows.append(
                JobDeadlineTiming(
                    **common,
                    finish_at=finish_at,
                    minutes_vs_deadline=delta,
                    tardiness_min=max(0, delta),
                )
            )
            continue
        rows.append(
            JobDeadlineTiming(
                **common,
                finish_at=None,
                minutes_vs_deadline=None,
                tardiness_min=None,
            )
        )
    return rows


@dataclass
class ScheduleKpiReport:
    """Realized schedule metrics after ``solve_and_export`` (wall clock vs epoch minutes)."""

    n_jobs_input: int
    n_scheduled: int
    n_pending: int
    n_printers: int
    mean_wait_submit_to_print_start_h: float
    median_wait_submit_to_print_start_h: float
    p90_wait_submit_to_print_start_h: float
    mean_wait_submit_to_completion_h: float
    median_wait_submit_to_completion_h: float
    p90_wait_submit_to_completion_h: float
    mean_queue_after_ready_min: float
    median_queue_after_ready_min: float
    mean_on_machine_duration_min: float
    pct_jobs_late: float
    max_tardiness_min: int
    sum_weighted_tardiness: float
    makespan_min: int
    mean_printer_utilization: float
    min_printer_utilization: float
    max_printer_utilization: float
    jobs_by_printer: Dict[str, int]


def compute_schedule_kpis(
    jobs: List[Job],
    printers: List[Printer],
    epoch: datetime,
    *,
    enforce_physical_due_floor: bool = True,
) -> ScheduleKpiReport:
    """
    Summarize the solved schedule: queueing delays, lateness vs model due, makespan, utilization.

    Only jobs with ``status == SCHEDULED`` and valid ``start_time`` / ``end_time`` / assignment
    contribute to timing statistics.
    """
    scheduled = [
        j
        for j in jobs
        if j.status == JobStatus.SCHEDULED
        and j.start_time is not None
        and j.end_time is not None
        and j.assigned_printer
    ]
    n_pending = sum(1 for j in jobs if j.status == JobStatus.PENDING)
    n_in = len(jobs)
    n_s = len(scheduled)
    n_p = len(printers)

    if not scheduled:
        return ScheduleKpiReport(
            n_jobs_input=n_in,
            n_scheduled=0,
            n_pending=n_pending,
            n_printers=n_p,
            mean_wait_submit_to_print_start_h=float("nan"),
            median_wait_submit_to_print_start_h=float("nan"),
            p90_wait_submit_to_print_start_h=float("nan"),
            mean_wait_submit_to_completion_h=float("nan"),
            median_wait_submit_to_completion_h=float("nan"),
            p90_wait_submit_to_completion_h=float("nan"),
            mean_queue_after_ready_min=float("nan"),
            median_queue_after_ready_min=float("nan"),
            mean_on_machine_duration_min=float("nan"),
            pct_jobs_late=0.0,
            max_tardiness_min=0,
            sum_weighted_tardiness=0.0,
            makespan_min=0,
            mean_printer_utilization=0.0,
            min_printer_utilization=0.0,
            max_printer_utilization=0.0,
            jobs_by_printer={},
        )

    wait_print_h: List[float] = []
    wait_done_h: List[float] = []
    queue_after_ready: List[float] = []
    on_machine_min: List[float] = []
    tardiness_list: List[int] = []
    weighted_tard_sum = 0.0

    by_printer: Dict[str, int] = defaultdict(int)
    busy_by_printer: Dict[str, int] = defaultdict(int)

    for j in scheduled:
        t0p = epoch + timedelta(minutes=int(j.start_time))
        t1p = epoch + timedelta(minutes=int(j.end_time))
        wait_print_h.append((t0p - j.created_at).total_seconds() / 3600.0)
        wait_done_h.append((t1p - j.created_at).total_seconds() / 3600.0)
        rm = ready_minutes(j, epoch)
        queue_after_ready.append(float(max(0, int(j.start_time) - rm)))
        dur = int(j.end_time) - int(j.start_time)
        on_machine_min.append(float(dur))
        due_m = compute_due_minutes(
            j,
            epoch,
            printers,
            enforce_physical_floor=enforce_physical_due_floor,
        )
        tard = max(0, int(j.end_time) - due_m)
        tardiness_list.append(tard)
        weighted_tard_sum += float(tardiness_weight(j) * tard)
        pid = str(j.assigned_printer)
        by_printer[pid] += 1
        busy_by_printer[pid] += dur

    wp = sorted(wait_print_h)
    wd = sorted(wait_done_h)
    qr = sorted(queue_after_ready)

    makespan = max(int(j.end_time) for j in scheduled)
    late_n = sum(1 for t in tardiness_list if t > 0)
    pct_late = 100.0 * late_n / n_s if n_s else 0.0

    util_list: List[float] = []
    if makespan > 0:
        for p in printers:
            util_list.append(busy_by_printer[p.id] / float(makespan))
    else:
        util_list = [0.0] * n_p

    return ScheduleKpiReport(
        n_jobs_input=n_in,
        n_scheduled=n_s,
        n_pending=n_pending,
        n_printers=n_p,
        mean_wait_submit_to_print_start_h=float(mean(wait_print_h)),
        median_wait_submit_to_print_start_h=float(median(wait_print_h)),
        p90_wait_submit_to_print_start_h=_linear_percentile(wp, 0.90),
        mean_wait_submit_to_completion_h=float(mean(wait_done_h)),
        median_wait_submit_to_completion_h=float(median(wait_done_h)),
        p90_wait_submit_to_completion_h=_linear_percentile(wd, 0.90),
        mean_queue_after_ready_min=float(mean(queue_after_ready)),
        median_queue_after_ready_min=float(median(queue_after_ready)),
        mean_on_machine_duration_min=float(mean(on_machine_min)),
        pct_jobs_late=pct_late,
        max_tardiness_min=max(tardiness_list) if tardiness_list else 0,
        sum_weighted_tardiness=weighted_tard_sum,
        makespan_min=makespan,
        mean_printer_utilization=float(mean(util_list)) if util_list else 0.0,
        min_printer_utilization=float(min(util_list)) if util_list else 0.0,
        max_printer_utilization=float(max(util_list)) if util_list else 0.0,
        jobs_by_printer=dict(sorted(by_printer.items(), key=lambda kv: kv[0])),
    )


def format_schedule_kpi_report(r: ScheduleKpiReport) -> str:
    """Multi-line block for terminal / logs after ``format_solver_stats``."""
    if r.n_scheduled == 0:
        return (
            "--- Schedule KPIs ---\n"
            f"No scheduled jobs (input {r.n_jobs_input}, pending {r.n_pending})."
        )

    def _h(x: float) -> str:
        if x != x:  # NaN
            return "n/a"
        return f"{x:.2f} h"

    def _m(x: float) -> str:
        if x != x:
            return "n/a"
        return f"{x:.1f} min"

    jb = ", ".join(f"{k}: {v}" for k, v in r.jobs_by_printer.items())
    lines = [
        "--- Schedule KPIs (realized) ---",
        f"Coverage: {r.n_scheduled} scheduled / {r.n_jobs_input} jobs ({r.n_pending} still pending)",
        f"Fleet: {r.n_printers} printers | per-printer job count: {jb}",
        "",
        "Queueing (upload -> print start on timeline):",
        f"  Mean / median / P90 wait until print starts: {_h(r.mean_wait_submit_to_print_start_h)} / "
        f"{_h(r.median_wait_submit_to_print_start_h)} / {_h(r.p90_wait_submit_to_print_start_h)}",
        f"  Mean / median / P90 wait until completion (incl. removal): {_h(r.mean_wait_submit_to_completion_h)} / "
        f"{_h(r.median_wait_submit_to_completion_h)} / {_h(r.p90_wait_submit_to_completion_h)}",
        f"  Mean / median extra delay after earliest allowed start: "
        f"{_m(r.mean_queue_after_ready_min)} / {_m(r.median_queue_after_ready_min)}",
        f"  Mean on-machine block (print + removal): {_m(r.mean_on_machine_duration_min)}",
        "",
        "Due dates (same rule as CP tardiness):",
        f"  Late jobs: {r.pct_jobs_late:.1f}% | max tardiness: {r.max_tardiness_min} min | "
        f"sum weighted tardiness: {r.sum_weighted_tardiness:.0f}",
        "",
        "Horizon & utilization (busy = sum of interval lengths on each printer / makespan):",
        f"  Makespan (max completion minute index): {r.makespan_min} min ({r.makespan_min / 60:.1f} h)",
        f"  Per-printer utilization: mean {r.mean_printer_utilization:.1%} | "
        f"min {r.min_printer_utilization:.1%} | max {r.max_printer_utilization:.1%}",
    ]
    return "\n".join(lines)


def demo_printers() -> List[Printer]:
    """Small default fleet for quick tests (matches the thesis farm layout)."""
    return [
        Printer("PRUSA_MINI_01", "Prusa Mini", FilamentType.PLA, FilamentColor.WHITE, (180, 180), 180),
        Printer("PRUSA_MINI_02", "Prusa Mini", FilamentType.PLA, FilamentColor.BLUE, (180, 180), 180),
        Printer("PRUSA_MINI_04", "Prusa Mini", FilamentType.PLA, FilamentColor.BLUE, (180, 180), 180),
        Printer("PRUSA_MINI_03", "Prusa Mini", FilamentType.PETG, FilamentColor.BLACK, (180, 180), 180),
        Printer(
            "ENDER_3_V2_01",
            "Creality Ender 3 V2",
            FilamentType.PLA,
            FilamentColor.RED,
            (220, 220),
            250,
        ),
    ]


if __name__ == "__main__":
    # Minimal smoke test: two jobs, one machine — independent of the rest of the old project.
    ep = SCHEDULE_EPOCH
    plist = [
        Printer("P1", "Test", FilamentType.PLA, FilamentColor.WHITE, (200, 200), 200),
    ]
    jlist = [
        Job(
            "1",
            "U1",
            UserType.NORMAL,
            FilamentType.PLA,
            FilamentColor.WHITE,
            (50, 50, 50),
            60,
            10.0,
            deadline_at=ep + timedelta(hours=72),
            created_at=ep,
        ),
        Job(
            "2",
            "U2",
            UserType.VIP,
            FilamentType.PLA,
            FilamentColor.WHITE,
            (50, 50, 50),
            90,
            10.0,
            deadline_at=ep + timedelta(hours=48),
            created_at=ep + timedelta(hours=1),
        ),
    ]
    out, st = solve_and_export(plist, jlist, epoch=ep)
    print(format_solver_stats(st))
    for j in out:
        if j.status == JobStatus.SCHEDULED:
            print(f"  job {j.id} -> {j.assigned_printer} [{j.start_time}, {j.end_time})")
