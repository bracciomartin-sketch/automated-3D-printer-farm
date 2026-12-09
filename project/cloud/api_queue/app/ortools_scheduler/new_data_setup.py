# -*- coding: utf-8 -*-
"""Data setup: job/printer generation and deadline policies."""

from __future__ import annotations

from datetime import datetime
from typing import List

from ortools_scheduler.new_cp_solver import Printer, Job, demo_printers, relabel_jobs_by_upload_order, LockedIntervals

"""
Random but feasible job lists for experiments (stdlib only — no numpy).

Used by :mod:`simulations` scenarios so they depend only on :mod:`ortools_scheduler`.
"""


import bisect
import math
import random
from datetime import datetime, time, timedelta
from typing import Callable, List, Optional, Tuple

from ortools_scheduler.new_cp_solver import (
    DEFAULT_REMOVAL_TIME_MIN,
    DEFAULT_UPLOAD_TIME_DISTRIBUTION,
    DISPLAY_DAY_START_HOUR,
    FilamentColor,
    FilamentType,
    Job,
    Printer,
    UPLOAD_TIME_DAY_BAND_END_HOUR,
    UPLOAD_TIME_DAY_BAND_START_HOUR,
    UPLOAD_TIME_DAY_GAUSSIAN_MU_HOUR,
    UPLOAD_TIME_DAY_GAUSSIAN_SIGMA_HOUR,
    UPLOAD_TIME_DAY_INTERIOR_FLOOR,
    UPLOAD_TIME_NIGHT_BAND_WEIGHT,
    UPLOAD_TIME_SPAN_MINUTES,
    UploadTimeDistribution,
    UserType,
)
from ortools_scheduler.new_cp_solver import is_on_site_upload_allowed, remaining_day_shift_covers_on_site_print

# Same discrete distribution as the legacy generator (weights sum to 1).
_PRINT_TIMES = [30, 60, 90, 120, 180, 240, 360, 480, 600, 720]
_PRINT_TIME_WEIGHTS = [0.15, 0.20, 0.15, 0.12, 0.12, 0.10, 0.08, 0.05, 0.02, 0.01]
_USER_TYPES = [UserType.ON_SITE, UserType.VIP, UserType.NORMAL]
_USER_TYPE_WEIGHTS = [0.15, 0.25, 0.60]


def _random_dims_fitting_farm(rng: random.Random, printers: List[Printer]) -> Tuple[float, float, float]:
    min_bx = min(p.bed_size[0] for p in printers)
    min_by = min(p.bed_size[1] for p in printers)
    min_h = min(p.max_height for p in printers)
    margin = 10.0
    max_x = max(20.0, min_bx - margin)
    max_y = max(20.0, min_by - margin)
    max_z = max(20.0, min_h - margin)
    return (
        float(rng.randint(20, int(max_x))),
        float(rng.randint(20, int(max_y))),
        float(rng.randint(20, int(max_z))),
    )


def _make_minute_offset_sampler(
    epoch: datetime,
    span_minutes: int,
    rng: random.Random,
    distribution: UploadTimeDistribution,
    *,
    require_on_site_allowed: bool,
) -> Callable[[], int]:
    """
    Draw integer minutes ``t`` in ``[0, span_minutes]`` vs ``epoch``.

    * ``UNIFORM`` + no filter: same as ``randint(0, span_minutes)``.
    * ``UNIFORM`` + ON_SITE filter: uniform over minutes where uploads are allowed.
    * ``DAY_CONCENTRATED``: piecewise weights (day band vs night); see constants.
      Optional ON_SITE filter restricts the support set.
    """
    if distribution == UploadTimeDistribution.UNIFORM and not require_on_site_allowed:

        def sample_uniform_open() -> int:
            return rng.randint(0, span_minutes)

        return sample_uniform_open

    mu = UPLOAD_TIME_DAY_GAUSSIAN_MU_HOUR
    sigma = UPLOAD_TIME_DAY_GAUSSIAN_SIGMA_HOUR
    day_lo = UPLOAD_TIME_DAY_BAND_START_HOUR
    day_hi = UPLOAD_TIME_DAY_BAND_END_HOUR

    offsets: List[int] = []
    weights: List[float] = []
    for t in range(span_minutes + 1):
        dt = epoch + timedelta(minutes=t)
        if require_on_site_allowed and not is_on_site_upload_allowed(dt):
            continue
        if distribution == UploadTimeDistribution.UNIFORM:
            w = 1.0
        else:
            h = dt.hour + dt.minute / 60.0
            if day_lo <= h < day_hi:
                w = math.exp(-0.5 * ((h - mu) / sigma) ** 2) + UPLOAD_TIME_DAY_INTERIOR_FLOOR
            else:
                w = UPLOAD_TIME_NIGHT_BAND_WEIGHT
        offsets.append(t)
        weights.append(w)

    if not offsets:

        def sample_fallback() -> int:
            d = epoch.date()
            while d.weekday() >= 5:
                d += timedelta(days=1)
            created_at = datetime.combine(d, time(DISPLAY_DAY_START_HOUR, 0))
            if created_at < epoch:
                created_at += timedelta(days=1)
                while created_at.weekday() >= 5:
                    created_at += timedelta(days=1)
            return max(0, min(span_minutes, int((created_at - epoch).total_seconds() // 60)))

        return sample_fallback

    cum: List[float] = []
    s = 0.0
    for w in weights:
        s += w
        cum.append(s)

    def sample_weighted() -> int:
        r = rng.random() * s
        idx = bisect.bisect_right(cum, r)
        if idx >= len(offsets):
            idx = len(offsets) - 1
        return offsets[idx]

    return sample_weighted


def _pick_farm_filament(rng: random.Random, printers: List[Printer]) -> Tuple[FilamentType, FilamentColor]:
    p = rng.choice(printers)
    return p.filament_type, p.filament_color


def generate_random_jobs(
    num_jobs: int,
    printers: List[Printer],
    schedule_epoch: datetime,
    *,
    seed: int = 42,
    match_farm_filament_fraction: float = 0.85,
    any_filament_type_fraction: float = 0.0,
    any_filament_color_fraction: float = 0.0,
    upload_time_distribution: Optional[UploadTimeDistribution] = None,
    upload_time_span_minutes: Optional[int] = None,
    only_normal_jobs: bool = False,
) -> List[Job]:
    """
    Build *num_jobs* jobs with random upload times and deadlines; every job fits at least one printer.

    Mirrors the thesis workload mix (ON_SITE / VIP / NORMAL, print duration mix).
    ON_SITE submissions that cannot print 90% of their duration in the remaining
    day shift (empty printers) are generated as NORMAL. Simulation admission
    also converts ON_SITE jobs when earlier ON_SITE work leaves less than 90%
    of the print inside that window.

    ``only_normal_jobs=True`` skips the mix and generates every job as NORMAL
    (48h requested due, general upload-time sampler).

    Upload-time logic is controlled by ``upload_time_distribution`` (defaults to
    :data:`ortools_scheduler.domain.DEFAULT_UPLOAD_TIME_DISTRIBUTION`):
    uniform over the span, or daytime-concentrated (Gaussian bump + night floor).

    ``upload_time_span_minutes`` overrides the default week-long submission window
    (:data:`UPLOAD_TIME_SPAN_MINUTES`); e.g. ``24 * 60 * 3`` for a 3-day window.

    Filament flexibility can be injected with:
    - ``any_filament_type_fraction``: probability a job accepts any filament type.
    - ``any_filament_color_fraction``: probability a job accepts any filament color.
    """
    rng = random.Random(seed)
    if not printers:
        raise ValueError("generate_random_jobs requires a non-empty printer list.")

    dist = upload_time_distribution or DEFAULT_UPLOAD_TIME_DISTRIBUTION
    span = UPLOAD_TIME_SPAN_MINUTES if upload_time_span_minutes is None else int(upload_time_span_minutes)
    if span < 0:
        raise ValueError("upload_time_span_minutes must be >= 0")
    sample_general = _make_minute_offset_sampler(
        schedule_epoch, span, rng, dist, require_on_site_allowed=False
    )
    sample_onsite = _make_minute_offset_sampler(
        schedule_epoch, span, rng, dist, require_on_site_allowed=True
    )

    jobs: List[Job] = []
    for i in range(num_jobs):
        if only_normal_jobs:
            chosen = UserType.NORMAL
        else:
            chosen = rng.choices(_USER_TYPES, weights=_USER_TYPE_WEIGHTS, k=1)[0]
        print_time = rng.choices(_PRINT_TIMES, weights=_PRINT_TIME_WEIGHTS, k=1)[0]

        if chosen == UserType.ON_SITE:
            t_off = sample_onsite()
            created_at = schedule_epoch + timedelta(minutes=t_off)
            if remaining_day_shift_covers_on_site_print(created_at, print_time):
                user_type = UserType.ON_SITE
                deadline_at = created_at + timedelta(minutes=rng.randint(30, 120))
            else:
                user_type = UserType.NORMAL
                deadline_at = created_at + timedelta(hours=48)
        elif chosen == UserType.VIP:
            t_off = sample_general()
            created_at = schedule_epoch + timedelta(minutes=t_off)
            user_type = UserType.VIP
            deadline_at = created_at + timedelta(hours=24)
        else:
            t_off = sample_general()
            created_at = schedule_epoch + timedelta(minutes=t_off)
            user_type = UserType.NORMAL
            deadline_at = created_at + timedelta(hours=48)

        deadline_at = max(
            deadline_at,
            created_at + timedelta(minutes=print_time + DEFAULT_REMOVAL_TIME_MIN),
        )

        if rng.random() < match_farm_filament_fraction:
            p = rng.choice(printers)
            ft, fc = p.filament_type, p.filament_color
        else:
            ft, fc = _pick_farm_filament(rng, printers)

        if rng.random() < any_filament_type_fraction:
            ft = FilamentType.ANY
        if rng.random() < any_filament_color_fraction:
            fc = FilamentColor.ANY

        dims = _random_dims_fitting_farm(rng, printers)
        job = Job(
            str(i + 1),
            f"USER_{random.randint(1, 50)}",
            user_type,
            ft,
            fc,
            dims,
            print_time,
            50.0,
            deadline_at,
            created_at=created_at,
            submitted_user_type=chosen,
        )
        jobs.append(job)
    return jobs

"""Deadline policy definitions and deadline rewrite logic."""


import random
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Iterable, Iterator, List, Optional, Set

from ortools_scheduler.new_cp_solver import coerce_user_type, MIN_DEADLINE_AFTER_SUBMIT
from ortools_scheduler.new_cp_solver import (
    EarliestInsertResult,
    Job,
    JobStatus,
    LockedIntervals,
    Printer,
    UserType,
    estimate_deadline_safe_earliest_cp,
    min_compatible_processing_minutes,
)
from ortools_scheduler.new_extra import estimate_schedule_workload_before_job


@dataclass(frozen=True)
class DeadlinePolicy:
    """Named due-date rule applied before a scheduling run."""

    name: str
    description: str
    dynamic_user_floor: bool


FIXED_POLICY = DeadlinePolicy(
    name="fixed",
    description="ON_SITE=ASAP, VIP=24h, NORMAL=48h.",
    dynamic_user_floor=False,
)

RANDOM_POLICY = DeadlinePolicy(
    name="random",
    description="Random due date for VIP/NORMAL (1h..5d), ON_SITE=ASAP.",
    dynamic_user_floor=True,
)

RANDOM_SYSTEM_POLICY = DeadlinePolicy(
    name="random system",
    description="Random due date, raised to workload-aware earliest finish when too soon.",
    dynamic_user_floor=True,
)

COMPARISON_POLICIES: List[DeadlinePolicy] = [
    FIXED_POLICY,
    RANDOM_POLICY,
    RANDOM_SYSTEM_POLICY,
]

# Greedy dispatch rules; skipped under random system (CP algorithms only there).
DISPATCH_ALGORITHMS = frozenset({"FIFO", "EDF"})


_ZERO_USER_FLOORS: Dict[UserType, timedelta] = {
    UserType.ON_SITE: timedelta(0),
    UserType.FAILED: timedelta(0),
    UserType.VIP: timedelta(0),
    UserType.NORMAL: timedelta(0),
}


@contextmanager
def deadline_floor_context(policy: DeadlinePolicy) -> Iterator[None]:
    """Temporarily zero tier floors for dynamic policies."""

    if not policy.dynamic_user_floor:
        yield
        return

    original = dict(MIN_DEADLINE_AFTER_SUBMIT)
    MIN_DEADLINE_AFTER_SUBMIT.update(_ZERO_USER_FLOORS)
    try:
        yield
    finally:
        MIN_DEADLINE_AFTER_SUBMIT.clear()
        MIN_DEADLINE_AFTER_SUBMIT.update(original)


def requested_deadline_for_policy(job: Job, policy: DeadlinePolicy) -> datetime:
    """Requested due date prior to earliest-possible correction."""

    if policy in (RANDOM_POLICY, RANDOM_SYSTEM_POLICY):
        requested_due = _random_requested_deadline(job)
    else:
        requested_due = _fixed_requested_deadline(job)
    return max(requested_due, _physical_requested_deadline_floor(job))


def policy_uses_earliest_correction(policy: DeadlinePolicy) -> bool:
    return policy == RANDOM_SYSTEM_POLICY


def comparison_algorithms_for_policy(
    policy: DeadlinePolicy, algorithms: Iterable[str]
) -> List[str]:
    """Algorithms to run for a policy (no FIFO/EDF under random system)."""

    if policy == RANDOM_SYSTEM_POLICY:
        return [algo for algo in algorithms if algo not in DISPATCH_ALGORITHMS]
    return list(algorithms)


def estimate_deadline_safe_earliest(
    job: Job,
    prior_jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    enforce_physical_due_floor: bool = True,
    relax_time_window_constraints: bool = False,
    max_time_seconds: Optional[float] = None,
) -> EarliestInsertResult:
    """CP earliest completion + deadline for one incoming job (same model as main solve)."""

    return estimate_deadline_safe_earliest_cp(
        job,
        list(prior_jobs),
        printers,
        epoch,
        locked_intervals=locked_intervals,
        now_minutes=now_minutes,
        enforce_physical_due_floor=enforce_physical_due_floor,
        relax_time_window_constraints=relax_time_window_constraints,
        max_time_seconds=max_time_seconds,
    )


def estimate_earliest_possible_at_cp(
    job: Job,
    prior_jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    enforce_physical_due_floor: bool = True,
    relax_time_window_constraints: bool = False,
    max_time_seconds: Optional[float] = None,
) -> Optional[datetime]:
    """
    Earliest assignable deadline for ``job`` under the same soft CP model as the final solver,
    then minimizing that job's finish among soft-optimal schedules.

    Returns ``None`` when the CP query finds no feasible schedule.
    """
    result = estimate_deadline_safe_earliest(
        job,
        prior_jobs,
        printers,
        epoch=epoch,
        locked_intervals=locked_intervals,
        now_minutes=now_minutes,
        enforce_physical_due_floor=enforce_physical_due_floor,
        relax_time_window_constraints=relax_time_window_constraints,
        max_time_seconds=max_time_seconds,
    )
    return result.earliest_deadline_at


def _active_prior_jobs(prior_jobs: Iterable[Job]) -> List[Job]:
    return [
        job
        for job in prior_jobs
        if job.status not in (JobStatus.COMPLETED, JobStatus.CANCELLED)
    ]


def estimate_earliest_possible_at_workload(
    job: Job,
    prior_jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime,
    use_existing_schedule: bool = True,
) -> datetime:
    """
    Workload-aware earliest deadline for one incoming job.

    Simulates the current queue with user-type priority (ON_SITE > FAILED > VIP > NORMAL) and
    per-printer occupancy from already-solved assignments. As backlog grows, the
    estimated finish — and therefore the earliest feasible deadline — moves later.
    """
    prior = _active_prior_jobs(prior_jobs)
    proc_floor = job.created_at + timedelta(
        minutes=max(1, min_compatible_processing_minutes(job, printers))
    )
    estimate = estimate_schedule_workload_before_job(
        job,
        prior,
        printers,
        epoch=epoch,
        use_existing_schedule=use_existing_schedule,
        prioritize_user_type=True,
    )
    if estimate.compatible_printers <= 0:
        return proc_floor
    return max(estimate.estimated_finish_at, proc_floor)


def estimate_earliest_possible_at(
    job: Job,
    prior_jobs: Iterable[Job],
    printers: List[Printer],
    *,
    epoch: datetime,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    enforce_physical_due_floor: bool = True,
    relax_time_window_constraints: bool = False,
    max_time_seconds: Optional[float] = None,
    use_existing_schedule: bool = True,
) -> Optional[datetime]:
    """
    Conservative earliest deadline: max of workload queue estimate and CP earliest.

    The workload path rises with backlog and respects customer tier in the queue.
    The CP path respects the same soft model as the final solver when it succeeds.
    """
    workload_at = estimate_earliest_possible_at_workload(
        job,
        prior_jobs,
        printers,
        epoch=epoch,
        use_existing_schedule=use_existing_schedule,
    )
    cp_at = estimate_earliest_possible_at_cp(
        job,
        prior_jobs,
        printers,
        epoch=epoch,
        locked_intervals=locked_intervals,
        now_minutes=now_minutes,
        enforce_physical_due_floor=enforce_physical_due_floor,
        relax_time_window_constraints=relax_time_window_constraints,
        max_time_seconds=max_time_seconds,
    )
    if cp_at is None:
        return workload_at
    return max(workload_at, cp_at)


def apply_policy_deadlines(
    jobs: List[Job],
    printers: List[Printer],
    policy: DeadlinePolicy,
    *,
    epoch: datetime,
    known_cp_earliest_by_id: Optional[Dict[str, datetime]] = None,
    only_job_ids: Optional[Set[str]] = None,
    locked_intervals: Optional[LockedIntervals] = None,
    now_minutes: Optional[int] = None,
    use_cp_earliest: bool = True,
    earliest_deadline_only: bool = False,
) -> Dict[str, datetime]:
    """Rewrite ``deadline_at`` on job copies according to one policy.

    For system policies, the earliest feasible deadline is computed only for job ids in
    ``only_job_ids`` (the newly submitted job). Previously arrived jobs keep the
    deadline promised at their submission time and are never re-queried.

    If ``only_job_ids`` is ``None`` (batch / cold start), each job missing from the
    known map is queried once in arrival order.

    ``use_cp_earliest``: when False, system policies use the cheap workload
    heuristic only (no extra CP query). Used by last-job timing tests so the
    timed call is the main schedule solve.

    ``earliest_deadline_only``: ignore the customer requested due and commit
    ``deadline_at`` to the estimator floor (max of heuristic and CP earliest).
    Used to measure whether that floor holds after later arrivals.

    Returns the updated job-id → earliest-deadline map for system policies (empty otherwise).
    """

    jobs_by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
    prior: List[Job] = []
    cp_earliest_by_id: Dict[str, datetime] = dict(known_cp_earliest_by_id or {})
    with deadline_floor_context(policy):
        for job in jobs_by_arrival:
            jid = str(job.id)
            if policy_uses_earliest_correction(policy):
                if only_job_ids is not None and jid not in only_job_ids:
                    # Committed at submission — keep the promised deadline unchanged.
                    prior.append(job)
                    continue

                requested_due = requested_deadline_for_policy(job, policy)
                should_query = jid not in cp_earliest_by_id and (
                    only_job_ids is None or jid in only_job_ids
                )
                if should_query:
                    if use_cp_earliest:
                        earliest = estimate_earliest_possible_at(
                            job,
                            prior,
                            printers,
                            epoch=epoch,
                            locked_intervals=locked_intervals,
                            now_minutes=now_minutes,
                            use_existing_schedule=True,
                        )
                    else:
                        earliest = estimate_earliest_possible_at_workload(
                            job,
                            prior,
                            printers,
                            epoch=epoch,
                            use_existing_schedule=True,
                        )
                    if earliest is not None:
                        cp_earliest_by_id[jid] = earliest
                earliest = cp_earliest_by_id.get(jid)
                if earliest is None:
                    job.deadline_at = requested_due
                elif earliest_deadline_only:
                    job.deadline_at = earliest
                else:
                    job.deadline_at = max(requested_due, earliest)
            else:
                job.deadline_at = requested_deadline_for_policy(job, policy)
            prior.append(job)
    return cp_earliest_by_id


def _fixed_requested_deadline(job: Job) -> datetime:
    user_type = coerce_user_type(job.user_type)
    if user_type == UserType.ON_SITE:
        # ASAP = print + removal (completion is end-of-block, not end-of-print).
        return job.created_at + timedelta(
            minutes=max(1, int(job.print_time) + int(DEFAULT_REMOVAL_TIME_MIN))
        )
    if user_type == UserType.VIP:
        return job.created_at + timedelta(hours=24)
    return job.created_at + timedelta(hours=48)


def _random_requested_deadline(job: Job) -> datetime:
    user_type = coerce_user_type(job.user_type)
    if user_type == UserType.ON_SITE:
        # Keep ON_SITE deterministic ASAP, including the removal block.
        return job.created_at + timedelta(
            minutes=max(1, int(job.print_time) + int(DEFAULT_REMOVAL_TIME_MIN))
        )
    rng = random.Random(f"{job.id}|{job.created_at.isoformat()}")
    random_hours = rng.uniform(1.0, 36.0)  # 1 h .. 1.5 days
    return job.created_at + timedelta(hours=random_hours)


def _physical_requested_deadline_floor(job: Job) -> datetime:
    """
    Minimum physically meaningful requested due instant for one job.

    A requested deadline cannot be earlier than submit plus print plus removal.
    """
    return job.created_at + timedelta(
        minutes=max(1, int(job.print_time) + int(DEFAULT_REMOVAL_TIME_MIN))
    )




SIM_ANY_FILAMENT_TYPE_FRACTION = 0.20
SIM_ANY_FILAMENT_COLOR_FRACTION = 0.25


def build_simulation_printers(num_printers: int) -> List[Printer]:
    """Build *num_printers* by cycling the demo fleet layout."""

    if num_printers < 1:
        raise ValueError("SIM_NUM_PRINTERS must be at least 1")
    templates = demo_printers()
    fleet: List[Printer] = []
    for i in range(num_printers):
        t = templates[i % len(templates)]
        fleet.append(
            Printer(
                id=f"PRINTER_{i + 1:03d}",
                name=f"{t.name} #{i + 1}",
                filament_type=t.filament_type,
                filament_color=t.filament_color,
                bed_size=t.bed_size,
                max_height=t.max_height,
                status=t.status,
                removal_time=t.removal_time,
            )
        )
    return fleet


def build_simulation_jobs(
    num_jobs: int,
    printers: List[Printer],
    *,
    seed: int,
    epoch: datetime,
    upload_time_span_minutes: Optional[int] = None,
    only_normal_jobs: bool = False,
) -> List[Job]:
    """Random feasible job pool for interactive simulation."""

    jobs = generate_random_jobs(
        num_jobs,
        printers,
        epoch,
        seed=seed,
        any_filament_type_fraction=SIM_ANY_FILAMENT_TYPE_FRACTION,
        any_filament_color_fraction=SIM_ANY_FILAMENT_COLOR_FRACTION,
        upload_time_span_minutes=upload_time_span_minutes,
        only_normal_jobs=only_normal_jobs,
    )
    relabel_jobs_by_upload_order(jobs)
    return sorted(jobs, key=lambda job: (job.created_at, str(job.id)))


def build_simulation_workload(
    num_jobs: int,
    num_printers: int,
    *,
    seed: int,
    epoch: datetime,
    upload_time_span_minutes: Optional[int] = None,
    only_normal_jobs: bool = False,
):
    printers = build_simulation_printers(num_printers)
    jobs = build_simulation_jobs(
        num_jobs,
        printers,
        seed=seed,
        epoch=epoch,
        upload_time_span_minutes=upload_time_span_minutes,
        only_normal_jobs=only_normal_jobs,
    )
    return printers, jobs
