# -*- coding: utf-8 -*-
"""Deadline policy helpers wired to the max-late CP-SAT model."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Dict, Iterable, Iterator, List, Optional, Set

from ortools_scheduler.new_cp_solver_max_late import (
    EarliestInsertResult,
    Job,
    JobStatus,
    LockedIntervals,
    MIN_DEADLINE_AFTER_SUBMIT,
    Printer,
    UserType,
    estimate_deadline_safe_earliest_cp,
    min_compatible_processing_minutes,
)
from ortools_scheduler.new_data_setup import (
    DeadlinePolicy,
    estimate_earliest_possible_at_workload,
    policy_uses_earliest_correction,
    requested_deadline_for_policy,
)

_ZERO_USER_FLOORS: Dict[UserType, timedelta] = {
    UserType.ON_SITE: timedelta(0),
    UserType.FAILED: timedelta(0),
    UserType.VIP: timedelta(0),
    UserType.NORMAL: timedelta(0),
}


@contextmanager
def deadline_floor_context(policy: DeadlinePolicy) -> Iterator[None]:
    """Temporarily zero tier floors for dynamic policies (max-late CP module)."""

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


def _active_prior_jobs(prior_jobs: Iterable[Job]) -> List[Job]:
    return [
        job
        for job in prior_jobs
        if job.status not in (JobStatus.COMPLETED, JobStatus.CANCELLED)
    ]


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
    """CP earliest completion + deadline (max-late soft model, same as final solve)."""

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
    """Earliest assignable deadline under the max-late CP model."""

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
    """Conservative earliest deadline: max(workload queue estimate, max-late CP earliest)."""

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
    """Rewrite ``deadline_at`` using max-late CP earliest for system policies."""

    jobs_by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
    prior: List[Job] = []
    cp_earliest_by_id: Dict[str, datetime] = dict(known_cp_earliest_by_id or {})
    with deadline_floor_context(policy):
        for job in jobs_by_arrival:
            jid = str(job.id)
            if policy_uses_earliest_correction(policy):
                if only_job_ids is not None and jid not in only_job_ids:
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
