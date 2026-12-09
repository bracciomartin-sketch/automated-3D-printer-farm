#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Headless incremental simulations: snapshot CSV after job arrivals.

By default the solver runs after every job. Use ``jobs_per_solve`` (CLI
``--jobs-per-solve``) to reoptimize only every N arrivals (e.g. 10), so all
jobs are still scheduled but with N times fewer solves.
"""

from __future__ import annotations

import argparse
import csv
import math
import statistics
import time as time_module
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Sequence, Set, Tuple

from ortools_scheduler.new_cp_solver import (
    FilamentColor,
    Job,
    JobStatus,
    Printer,
    PrinterStatus,
    SCHEDULE_EPOCH,
    UserType,
    assert_no_overlapping_assignments,
    dispatch_priority_key,
    effective_due_datetime,
    is_failed_job,
    is_job_compatible,
    on_site_should_convert_to_normal,
    prior_on_site_jobs_for_admission,
    solve_and_export,
)
from ortools_scheduler.new_extra import estimate_schedule_workload_before_job
from ortools_scheduler.new_cp_solver_max_late import solve_and_export as solve_and_export_max_late
from ortools_scheduler.new_data_setup import (
    COMPARISON_POLICIES,
    DeadlinePolicy,
    apply_policy_deadlines,
    build_simulation_workload,
    comparison_algorithms_for_policy,
    deadline_floor_context,
    estimate_earliest_possible_at_workload,
    policy_uses_earliest_correction,
    requested_deadline_for_policy,
)
from ortools_scheduler.new_data_setup_max_late import (
    apply_policy_deadlines as apply_policy_deadlines_max_late,
    deadline_floor_context as deadline_floor_context_max_late,
)

COMPARISON_ALGORITHMS: Tuple[str, ...] = ("FIFO", "EDF", "CP-SAT", "CP-SAT Max Late")
DEFAULT_SEEDS: Tuple[int, ...] = tuple(range(1, 11))
RESULTS_ROOT = Path(__file__).resolve().parent / "results"

SOLUTION_FIELDS = [
    "datetime",
    "processing_time_s",
    "solution",
    "num_jobs",
    "total_h_to_print",
    "mean_print_time_min",
    "mean_requested_lead_h",
    "mean_effective_lead_h",
    "mean_slack_min",
    "num_late_jobs",
    "pct_late_jobs",
    "mean_minutes_late",
    "median_minutes_late",
    "latest_job_time",
    "mean_requested_lead_late_h",
    "mean_effective_lead_late_h",
    "mean_slack_late_min",
    "num_early_jobs",
    "pct_early_jobs",
    "mean_minutes_early",
    "median_minutes_early",
    "mean_requested_lead_early_h",
    "mean_effective_lead_early_h",
    "mean_slack_early_min",
]

PRINTER_FIELDS = [
    "printer_id",
    "filament_type",
    "filament_colour",
    "total_job_print_time_min",
    "util_pct",
    "colour_pct",
    "any_colour_pct",
]

JOB_FIELDS = [
    "job_id",
    "printer_id",
    "job_type",
    "print_time_min",
    "submit_time",
    "requested_deadline",
    "heuristic_early_deadline",
    "cp_early_deadline",
    "final_deadline",
    "wait_time_h",
    "finished_time",
    "requested_lead_h",
    "effective_lead_h",
    "slack_min",
]


@dataclass(frozen=True)
class RunSpec:
    key: str
    algorithm: str
    policy: DeadlinePolicy


@dataclass
class SolveOutcome:
    status: str
    processing_time_s: float
    cp_earliest_by_id: Dict[str, datetime]
    error: Optional[str] = None


def _slug(text: str) -> str:
    return (
        str(text)
        .strip()
        .lower()
        .replace(" ", "_")
        .replace("|", "_")
        .replace("-", "_")
    )


def _minute_index(dt: datetime, epoch: datetime) -> int:
    return int((dt - epoch).total_seconds() // 60)


def _fresh_job_copy(job: Job) -> Job:
    return replace(
        job,
        status=JobStatus.PENDING,
        assigned_printer=None,
        start_time=None,
        print_end_time=None,
        unload_start_time=None,
        end_time=None,
    )


def _duration_on_printer(job: Job, printer: Printer) -> int:
    return int(job.print_time) + int(printer.removal_time)


def _is_cp_sat(algorithm: str) -> bool:
    return algorithm in ("CP-SAT", "CP-SAT Max Late")


def _uses_max_late(algorithm: str) -> bool:
    return algorithm == "CP-SAT Max Late"


def _build_run_specs(
    *,
    policies: Optional[Sequence[str]] = None,
    algorithms: Optional[Sequence[str]] = None,
) -> List[RunSpec]:
    selected_algorithms: Sequence[str] = (
        tuple(algorithms) if algorithms is not None else COMPARISON_ALGORITHMS
    )
    selected_policies = COMPARISON_POLICIES
    if policies is not None:
        wanted = {_slug(name) for name in policies}
        selected_policies = [
            policy for policy in COMPARISON_POLICIES if _slug(policy.name) in wanted
        ]
    specs: List[RunSpec] = []
    for policy in selected_policies:
        for algorithm in comparison_algorithms_for_policy(policy, selected_algorithms):
            specs.append(
                RunSpec(
                    key=f"{policy.name}|{algorithm}",
                    algorithm=algorithm,
                    policy=policy,
                )
            )
    return specs


def _mean(values: Sequence[float]) -> float:
    return float(statistics.mean(values)) if values else float("nan")


def _median(values: Sequence[float]) -> float:
    return float(statistics.median(values)) if values else float("nan")


def _fmt_dt(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.isoformat(sep=" ", timespec="minutes")


def _reset_future_jobs(jobs: List[Job], now_minutes: int) -> None:
    for job in jobs:
        if job.status == JobStatus.COMPLETED:
            continue
        if job.start_time is None or int(job.start_time) >= now_minutes:
            job.assigned_printer = None
            job.start_time = None
            job.end_time = None
            job.status = JobStatus.PENDING


def _mark_completed_jobs(jobs: List[Job], now_minutes: int) -> None:
    for job in jobs:
        if job.end_time is not None and int(job.end_time) <= now_minutes:
            job.status = JobStatus.COMPLETED


def _build_locked_intervals(
    jobs: List[Job],
    now_minutes: int,
) -> Dict[str, Tuple[str, int, int]]:
    locked: Dict[str, Tuple[str, int, int]] = {}
    for job in jobs:
        if job.status == JobStatus.COMPLETED:
            continue
        if job.assigned_printer is None or job.start_time is None or job.end_time is None:
            continue
        if int(job.start_time) < now_minutes < int(job.end_time):
            locked[str(job.id)] = (
                str(job.assigned_printer),
                int(job.start_time),
                int(job.end_time),
            )
    return locked


def _apply_queue_aware_onsite_downgrades(
    jobs: List[Job],
    printers: List[Printer],
    *,
    epoch: datetime,
    only_job_ids: Optional[Set[str]] = None,
) -> None:
    arrived = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
    for job in arrived:
        jid = str(job.id)
        if is_failed_job(job):
            continue
        submitted_type = job.submitted_user_type or job.user_type
        if submitted_type != UserType.ON_SITE:
            continue
        if only_job_ids is not None and jid not in only_job_ids:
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
        if on_site_should_convert_to_normal(job, print_start_at=estimate.estimated_start_at):
            if job.submitted_user_type is None:
                job.submitted_user_type = UserType.ON_SITE
            job.user_type = UserType.NORMAL


def _downgrade_new_onsite_after_infeasible(
    jobs: List[Job],
    *,
    only_job_ids: Optional[Set[str]] = None,
) -> bool:
    """Convert a newly submitted ON_SITE job to NORMAL if CP is infeasible.

    Matches the UI: the new walk-in has a hard remaining-day-shift 90% window
    and a same-day start cap. If locked work already ate that window, keep the
    rolling sim going by admitting the job as NORMAL instead of failing the run.
    """
    converted = False
    for job in jobs:
        jid = str(job.id)
        if only_job_ids is not None and jid not in only_job_ids:
            continue
        if is_failed_job(job):
            continue
        submitted_type = job.submitted_user_type or job.user_type
        if submitted_type != UserType.ON_SITE:
            continue
        if job.user_type != UserType.ON_SITE:
            continue
        if job.submitted_user_type is None:
            job.submitted_user_type = UserType.ON_SITE
        job.user_type = UserType.NORMAL
        converted = True
    return converted


def _solve_cp_with_time_retries(
    solve_fn,
    *,
    max_time_seconds: float,
    max_time_retry_cap_seconds: Optional[float],
    require_optimal: bool = False,
    **kwargs,
):
    """
    Run a CP export solve; if the solver returns UNKNOWN (time exhausted before a
    feasible solution), bump ``max_time_seconds`` by 1s and retry until the cap.

    When ``require_optimal`` is set, a FEASIBLE (not proven optimal) status also
    retries: the next attempt jumps to the remaining cap so CP-SAT can keep
    searching for a proof instead of restarting in +1s steps.
    """
    attempt_time = float(max_time_seconds)
    cap = (
        float(max_time_retry_cap_seconds)
        if max_time_retry_cap_seconds is not None
        else (float(max_time_seconds) if require_optimal else None)
    )
    while True:
        try:
            result = solve_fn(**kwargs, max_time_seconds=attempt_time)
        except RuntimeError as exc:
            msg = str(exc)
            timed_out = "No feasible schedule found" in msg and "UNKNOWN" in msg
            if not timed_out or cap is None or attempt_time >= cap - 1e-9:
                raise
            next_time = min(attempt_time + 1.0, cap)
            print(
                f"      CP-SAT budget {attempt_time:g}s insufficient (UNKNOWN); "
                f"retrying with {next_time:g}s (cap {cap:g}s)"
            )
            attempt_time = next_time
            continue

        stats = result[1] if isinstance(result, tuple) and len(result) >= 2 else None
        status_name = getattr(stats, "status_name", None)
        if (
            require_optimal
            and status_name == "FEASIBLE"
            and cap is not None
            and attempt_time < cap - 1e-9
        ):
            next_time = cap
            print(
                f"      CP-SAT {attempt_time:g}s returned FEASIBLE; "
                f"retrying with {next_time:g}s to prove OPTIMAL (cap {cap:g}s)"
            )
            attempt_time = next_time
            continue
        if require_optimal and status_name == "FEASIBLE":
            print(
                f"      CP-SAT still FEASIBLE after {attempt_time:g}s "
                f"(cap reached); keeping best-found schedule"
            )
        return result


def _schedule_dispatch_rule(
    jobs: List[Job],
    printers: List[Printer],
    *,
    rule: str,
    policy: DeadlinePolicy,
    epoch: datetime,
    now_minutes: int,
) -> str:
    online_printers = [p for p in printers if p.status == PrinterStatus.ONLINE]
    available_at: Dict[str, int] = {str(p.id): now_minutes for p in online_printers}
    unscheduled: Dict[str, Job] = {}

    for job in jobs:
        if job.status == JobStatus.COMPLETED:
            continue
        if (
            job.assigned_printer is not None
            and job.start_time is not None
            and job.end_time is not None
            and int(job.start_time) < now_minutes < int(job.end_time)
        ):
            pid = str(job.assigned_printer)
            if pid in available_at:
                available_at[pid] = max(available_at[pid], int(job.end_time))
            continue
        job.assigned_printer = None
        job.start_time = None
        job.end_time = None
        job.status = JobStatus.PENDING
        unscheduled[str(job.id)] = job

    current_time = now_minutes
    while unscheduled:
        assigned_any = False
        free_printers = sorted(
            [p for p in online_printers if available_at[str(p.id)] <= current_time],
            key=lambda p: (available_at[str(p.id)], str(p.id)),
        )
        for printer in free_printers:
            candidates = [
                job
                for job in unscheduled.values()
                if _minute_index(job.created_at, epoch) <= current_time
                and is_job_compatible(job, printer)
            ]
            if not candidates:
                continue
            selected = min(
                candidates,
                key=lambda job: dispatch_priority_key(
                    rule,
                    job,
                    epoch=epoch,
                    printers=printers,
                    # Completion includes removal; EDF dues must use that floor.
                    enforce_physical_due_floor=True,
                    prioritize_user_type=False,
                ),
            )
            printer_id = str(printer.id)
            start = max(
                current_time,
                available_at[printer_id],
                _minute_index(selected.created_at, epoch),
            )
            end = start + _duration_on_printer(selected, printer)
            selected.assigned_printer = printer_id
            selected.start_time = start
            selected.end_time = end
            selected.status = JobStatus.SCHEDULED
            available_at[printer_id] = end
            del unscheduled[str(selected.id)]
            assigned_any = True

        if assigned_any:
            continue

        future_printer_times = [v for v in available_at.values() if v > current_time]
        future_job_times = [
            _minute_index(job.created_at, epoch)
            for job in unscheduled.values()
            if _minute_index(job.created_at, epoch) > current_time
        ]
        future_events = future_printer_times + future_job_times
        if not future_events:
            break
        current_time = min(future_events)

    for job in unscheduled.values():
        job.status = JobStatus.PENDING
    assert_no_overlapping_assignments(jobs, context=f"dispatch_{rule}")
    return "FEASIBLE" if not unscheduled else "INFEASIBLE"


def _solve_step(
    jobs: List[Job],
    printers: List[Printer],
    spec: RunSpec,
    *,
    epoch: datetime,
    now_minutes: int,
    pending_job_ids: Set[str],
    known_cp_earliest_by_id: Dict[str, datetime],
    max_time_seconds: float,
    max_time_retry_cap_seconds: Optional[float] = None,
    require_optimal: bool = False,
    use_cp_earliest: bool = True,
    earliest_deadline_only: bool = False,
) -> SolveOutcome:
    policy = spec.policy
    only_ids = set(pending_job_ids)
    apply_fn = (
        apply_policy_deadlines_max_late if _uses_max_late(spec.algorithm) else apply_policy_deadlines
    )
    floor_ctx = (
        deadline_floor_context_max_late if _uses_max_late(spec.algorithm) else deadline_floor_context
    )

    _mark_completed_jobs(jobs, now_minutes)
    if _is_cp_sat(spec.algorithm):
        _apply_queue_aware_onsite_downgrades(
            jobs, printers, epoch=epoch, only_job_ids=only_ids
        )
    _reset_future_jobs(jobs, now_minutes)

    locked_intervals = _build_locked_intervals(jobs, now_minutes)
    cp_earliest_by_id = apply_fn(
        jobs,
        printers,
        policy,
        epoch=epoch,
        known_cp_earliest_by_id=known_cp_earliest_by_id,
        only_job_ids=only_ids,
        locked_intervals=locked_intervals,
        now_minutes=now_minutes,
        use_cp_earliest=use_cp_earliest,
        earliest_deadline_only=earliest_deadline_only,
    )

    active = sum(1 for job in jobs if job.status != JobStatus.COMPLETED)
    if active == 0:
        return SolveOutcome("NO_ACTIVE", 0.0, cp_earliest_by_id)

    def _cp_export(solve_fn, locked):
        return _solve_cp_with_time_retries(
            solve_fn,
            max_time_seconds=max_time_seconds,
            max_time_retry_cap_seconds=max_time_retry_cap_seconds,
            require_optimal=require_optimal,
            printers=printers,
            jobs=jobs,
            epoch=epoch,
            now_minutes=now_minutes,
            locked_intervals=locked,
            relax_time_window_constraints=False,
            # Always include print+removal in the CP due. System earliest
            # correction (random_system) is applied separately via apply_fn.
            enforce_physical_due_floor=True,
        )

    try:
        if spec.algorithm == "CP-SAT":
            locked_intervals = _build_locked_intervals(jobs, now_minutes)
            with floor_ctx(policy):
                downgraded_on_retry = False
                t0 = time_module.perf_counter()
                try:
                    _, stats = _cp_export(solve_and_export, locked_intervals)
                except RuntimeError as exc:
                    if "No feasible schedule found" not in str(exc):
                        raise
                    downgraded_on_retry = _downgrade_new_onsite_after_infeasible(
                        jobs, only_job_ids=only_ids
                    )
                    if not downgraded_on_retry:
                        raise
                    _reset_future_jobs(jobs, now_minutes)
                    locked_intervals = _build_locked_intervals(jobs, now_minutes)
                    cp_earliest_by_id = apply_fn(
                        jobs,
                        printers,
                        policy,
                        epoch=epoch,
                        known_cp_earliest_by_id=known_cp_earliest_by_id,
                        only_job_ids=only_ids,
                        locked_intervals=locked_intervals,
                        now_minutes=now_minutes,
                        use_cp_earliest=use_cp_earliest,
                    )
                    _, stats = _cp_export(solve_and_export, locked_intervals)
                processing_s = time_module.perf_counter() - t0
                if stats.status_name == "INFEASIBLE" and not downgraded_on_retry:
                    if _downgrade_new_onsite_after_infeasible(jobs, only_job_ids=only_ids):
                        _reset_future_jobs(jobs, now_minutes)
                        locked_intervals = _build_locked_intervals(jobs, now_minutes)
                        cp_earliest_by_id = apply_fn(
                            jobs,
                            printers,
                            policy,
                            epoch=epoch,
                            known_cp_earliest_by_id=known_cp_earliest_by_id,
                            only_job_ids=only_ids,
                            locked_intervals=locked_intervals,
                            now_minutes=now_minutes,
                            use_cp_earliest=use_cp_earliest,
                        )
                        t1 = time_module.perf_counter()
                        _, stats = _cp_export(solve_and_export, locked_intervals)
                        processing_s += time_module.perf_counter() - t1
                return SolveOutcome(stats.status_name, processing_s, cp_earliest_by_id)

        if spec.algorithm == "CP-SAT Max Late":
            locked_intervals = _build_locked_intervals(jobs, now_minutes)
            with floor_ctx(policy):
                downgraded_on_retry = False
                t0 = time_module.perf_counter()
                try:
                    _, stats = _cp_export(solve_and_export_max_late, locked_intervals)
                except RuntimeError as exc:
                    if "No feasible schedule found" not in str(exc):
                        raise
                    downgraded_on_retry = _downgrade_new_onsite_after_infeasible(
                        jobs, only_job_ids=only_ids
                    )
                    if not downgraded_on_retry:
                        raise
                    _reset_future_jobs(jobs, now_minutes)
                    locked_intervals = _build_locked_intervals(jobs, now_minutes)
                    cp_earliest_by_id = apply_fn(
                        jobs,
                        printers,
                        policy,
                        epoch=epoch,
                        known_cp_earliest_by_id=known_cp_earliest_by_id,
                        only_job_ids=only_ids,
                        locked_intervals=locked_intervals,
                        now_minutes=now_minutes,
                        use_cp_earliest=use_cp_earliest,
                    )
                    _, stats = _cp_export(solve_and_export_max_late, locked_intervals)
                processing_s = time_module.perf_counter() - t0
                if stats.status_name == "INFEASIBLE" and not downgraded_on_retry:
                    if _downgrade_new_onsite_after_infeasible(jobs, only_job_ids=only_ids):
                        _reset_future_jobs(jobs, now_minutes)
                        locked_intervals = _build_locked_intervals(jobs, now_minutes)
                        cp_earliest_by_id = apply_fn(
                            jobs,
                            printers,
                            policy,
                            epoch=epoch,
                            known_cp_earliest_by_id=known_cp_earliest_by_id,
                            only_job_ids=only_ids,
                            locked_intervals=locked_intervals,
                            now_minutes=now_minutes,
                            use_cp_earliest=use_cp_earliest,
                        )
                        t1 = time_module.perf_counter()
                        _, stats = _cp_export(solve_and_export_max_late, locked_intervals)
                        processing_s += time_module.perf_counter() - t1
                return SolveOutcome(stats.status_name, processing_s, cp_earliest_by_id)

        t0 = time_module.perf_counter()
        with floor_ctx(policy):
            status = _schedule_dispatch_rule(
                jobs,
                printers,
                rule=spec.algorithm,
                policy=policy,
                epoch=epoch,
                now_minutes=now_minutes,
            )
        return SolveOutcome(status, time_module.perf_counter() - t0, cp_earliest_by_id)
    except RuntimeError as exc:
        return SolveOutcome("INFEASIBLE", 0.0, cp_earliest_by_id, error=str(exc))


def _job_deadline_bundle(
    job: Job,
    printers: List[Printer],
    policy: DeadlinePolicy,
    *,
    epoch: datetime,
    prior_jobs: List[Job],
    cp_earliest_by_id: Dict[str, datetime],
    fill_early_deadlines: bool,
    earliest_deadline_only: bool = False,
) -> Tuple[datetime, Optional[datetime], Optional[datetime], datetime]:
    requested = requested_deadline_for_policy(job, policy)
    heur: Optional[datetime] = None
    cp_early: Optional[datetime] = None
    enforce = policy_uses_earliest_correction(policy)

    if fill_early_deadlines and enforce:
        heur = estimate_earliest_possible_at_workload(
            job,
            prior_jobs,
            printers,
            epoch=epoch,
            use_existing_schedule=True,
        )
        cp_early = cp_earliest_by_id.get(str(job.id))

    # Completion is end-of-block (print + removal). The final due used for
    # slack / late KPIs must include that physical floor, otherwise ASAP
    # on-site jobs that finish on time look exactly DEFAULT_REMOVAL_TIME_MIN
    # late. System earliest correction remains separate (random_system only).
    final_due = effective_due_datetime(
        job,
        printers,
        enforce_physical_floor=True,
    )
    if not earliest_deadline_only:
        if enforce and cp_early is not None:
            final_due = max(final_due, cp_early)
        if enforce and heur is not None:
            final_due = max(final_due, heur)
    return requested, heur, cp_early, final_due


def _build_job_rows(
    jobs: List[Job],
    printers: List[Printer],
    policy: DeadlinePolicy,
    *,
    epoch: datetime,
    cp_earliest_by_id: Dict[str, datetime],
    algorithm: str,
    earliest_deadline_only: bool = False,
) -> Tuple[List[Dict[str, object]], List[Dict[str, object]]]:
    """Return (job_rows, per_job_metric_dicts used for solution aggregates)."""
    fill_early = _is_cp_sat(algorithm)
    enforce = policy_uses_earliest_correction(policy)
    rows: List[Dict[str, object]] = []
    metrics: List[Dict[str, object]] = []
    prior: List[Job] = []
    arrival = sorted(jobs, key=lambda j: (j.created_at, str(j.id)))

    with deadline_floor_context(policy):
        for job in arrival:
            requested, heur, cp_early, final_due = _job_deadline_bundle(
                job,
                printers,
                policy,
                epoch=epoch,
                prior_jobs=prior,
                cp_earliest_by_id=cp_earliest_by_id,
                fill_early_deadlines=fill_early and enforce,
                earliest_deadline_only=earliest_deadline_only,
            )
            prior.append(job)

            start_dt = (
                epoch + timedelta(minutes=int(job.start_time))
                if job.start_time is not None
                else None
            )
            finish_dt = (
                epoch + timedelta(minutes=int(job.end_time))
                if job.end_time is not None
                else None
            )
            wait_h = (
                (start_dt - job.created_at).total_seconds() / 3600.0
                if start_dt is not None
                else float("nan")
            )
            requested_lead_h = (requested - job.created_at).total_seconds() / 3600.0
            effective_lead_h = (final_due - job.created_at).total_seconds() / 3600.0
            slack_min = (
                (final_due - finish_dt).total_seconds() / 60.0
                if finish_dt is not None
                else float("nan")
            )

            rows.append(
                {
                    "job_id": str(job.id),
                    "printer_id": str(job.assigned_printer) if job.assigned_printer else "",
                    "job_type": job.user_type.value,
                    "print_time_min": int(job.print_time),
                    "submit_time": _fmt_dt(job.created_at),
                    "requested_deadline": _fmt_dt(requested),
                    "heuristic_early_deadline": _fmt_dt(heur) if fill_early else "",
                    "cp_early_deadline": _fmt_dt(cp_early) if fill_early else "",
                    "final_deadline": _fmt_dt(final_due),
                    "wait_time_h": wait_h if start_dt is not None else "",
                    "finished_time": _fmt_dt(finish_dt),
                    "requested_lead_h": requested_lead_h,
                    "effective_lead_h": effective_lead_h,
                    "slack_min": slack_min if finish_dt is not None else "",
                }
            )
            if finish_dt is not None and job.assigned_printer is not None:
                metrics.append(
                    {
                        "print_time_min": float(job.print_time),
                        "requested_lead_h": requested_lead_h,
                        "effective_lead_h": effective_lead_h,
                        "slack_min": float(slack_min),
                        "finish_dt": finish_dt,
                    }
                )
    return rows, metrics


def _build_printer_rows(
    jobs: List[Job],
    printers: List[Printer],
) -> List[Dict[str, object]]:
    scheduled = [
        j
        for j in jobs
        if j.assigned_printer is not None and j.start_time is not None and j.end_time is not None
    ]
    makespan = max((int(j.end_time) for j in scheduled), default=0)

    by_printer: Dict[str, List[Job]] = {str(p.id): [] for p in printers}
    busy_by_printer: Dict[str, int] = {str(p.id): 0 for p in printers}
    for job in scheduled:
        pid = str(job.assigned_printer)
        by_printer.setdefault(pid, []).append(job)
        busy_by_printer[pid] = busy_by_printer.get(pid, 0) + (int(job.end_time) - int(job.start_time))

    rows: List[Dict[str, object]] = []
    for printer in printers:
        pid = str(printer.id)
        assigned = by_printer.get(pid, [])
        n = len(assigned)
        total_print = sum(int(j.print_time) for j in assigned)
        specific = sum(
            1 for j in assigned if j.filament_color != FilamentColor.ANY
        )
        any_colour = sum(1 for j in assigned if j.filament_color == FilamentColor.ANY)
        util_pct = (100.0 * busy_by_printer.get(pid, 0) / makespan) if makespan > 0 else 0.0
        colour_pct = (100.0 * specific / n) if n else 0.0
        any_colour_pct = (100.0 * any_colour / n) if n else 0.0
        rows.append(
            {
                "printer_id": pid,
                "filament_type": printer.filament_type.value,
                "filament_colour": printer.filament_color.value,
                "total_job_print_time_min": total_print,
                "util_pct": util_pct,
                "colour_pct": colour_pct,
                "any_colour_pct": any_colour_pct,
            }
        )
    return rows


def _build_solution_row(
    *,
    jobs: List[Job],
    metrics: List[Dict[str, object]],
    status: str,
    processing_time_s: float,
    snapshot_at: datetime,
) -> Dict[str, object]:
    n_jobs = len(jobs)
    print_times = [float(j.print_time) for j in jobs]
    total_h = sum(print_times) / 60.0 if print_times else 0.0

    late = [m for m in metrics if float(m["slack_min"]) < -0.5]
    early = [m for m in metrics if float(m["slack_min"]) > 0.5]
    late_mins = [abs(float(m["slack_min"])) for m in late]
    early_mins = [float(m["slack_min"]) for m in early]
    n_sched = len(metrics)

    latest = max((m["finish_dt"] for m in metrics), default=None)

    return {
        "datetime": _fmt_dt(snapshot_at),
        "processing_time_s": processing_time_s,
        "solution": status,
        "num_jobs": n_jobs,
        "total_h_to_print": total_h,
        "mean_print_time_min": _mean(print_times),
        "mean_requested_lead_h": _mean([float(m["requested_lead_h"]) for m in metrics]),
        "mean_effective_lead_h": _mean([float(m["effective_lead_h"]) for m in metrics]),
        "mean_slack_min": _mean([float(m["slack_min"]) for m in metrics]),
        "num_late_jobs": len(late),
        "pct_late_jobs": (100.0 * len(late) / n_sched) if n_sched else 0.0,
        "mean_minutes_late": _mean(late_mins),
        "median_minutes_late": _median(late_mins),
        "latest_job_time": _fmt_dt(latest),
        "mean_requested_lead_late_h": _mean([float(m["requested_lead_h"]) for m in late]),
        "mean_effective_lead_late_h": _mean([float(m["effective_lead_h"]) for m in late]),
        "mean_slack_late_min": _mean([-abs(float(m["slack_min"])) for m in late]),
        "num_early_jobs": len(early),
        "pct_early_jobs": (100.0 * len(early) / n_sched) if n_sched else 0.0,
        "mean_minutes_early": _mean(early_mins),
        "median_minutes_early": _median(early_mins),
        "mean_requested_lead_early_h": _mean([float(m["requested_lead_h"]) for m in early]),
        "mean_effective_lead_early_h": _mean([float(m["effective_lead_h"]) for m in early]),
        "mean_slack_early_min": _mean(early_mins),
    }


def _write_snapshot_csv(
    path: Path,
    solution_row: Dict[str, object],
    printer_rows: List[Dict[str, object]],
    job_rows: List[Dict[str, object]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    def _sanitize(row: Dict[str, object]) -> Dict[str, object]:
        out: Dict[str, object] = {}
        for key, value in row.items():
            if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
                out[key] = ""
            else:
                out[key] = value
        return out

    with path.open("w", newline="", encoding="utf-8") as handle:
        handle.write("# SECTION: solution\n")
        writer = csv.DictWriter(handle, fieldnames=SOLUTION_FIELDS)
        writer.writeheader()
        writer.writerow(_sanitize(solution_row))

        handle.write("\n# SECTION: printers\n")
        writer = csv.DictWriter(handle, fieldnames=PRINTER_FIELDS)
        writer.writeheader()
        for row in printer_rows:
            writer.writerow(_sanitize(row))

        handle.write("\n# SECTION: jobs\n")
        writer = csv.DictWriter(handle, fieldnames=JOB_FIELDS)
        writer.writeheader()
        for row in job_rows:
            writer.writerow(_sanitize(row))


def _read_snapshot_csv(
    path: Path,
) -> Tuple[Dict[str, str], List[Dict[str, str]], List[Dict[str, str]]]:
    """Parse a multi-section snapshot CSV into solution / printers / jobs rows."""
    solution: Dict[str, str] = {}
    printers: List[Dict[str, str]] = []
    jobs: List[Dict[str, str]] = []
    section: Optional[str] = None
    fieldnames: Optional[List[str]] = None

    with path.open("r", newline="", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            if line.startswith("# SECTION:"):
                section = line.split(":", 1)[1].strip().lower()
                fieldnames = None
                continue
            if section is None:
                continue
            if fieldnames is None:
                fieldnames = next(csv.reader([line]))
                continue
            values = next(csv.reader([line]))
            row = {
                key: (values[idx] if idx < len(values) else "")
                for idx, key in enumerate(fieldnames)
            }
            if section == "solution":
                solution = row
            elif section == "printers":
                printers.append(row)
            elif section == "jobs":
                jobs.append(row)
    return solution, printers, jobs


def _try_float(value: object) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _try_parse_dt(value: object) -> Optional[datetime]:
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _mode_str(values: Sequence[str]) -> str:
    cleaned = [v for v in values if str(v).strip() != ""]
    if not cleaned:
        return ""
    return Counter(cleaned).most_common(1)[0][0]


def _mean_optional(values: Sequence[Optional[float]]) -> object:
    present = [v for v in values if v is not None]
    if not present:
        return ""
    return float(sum(present) / len(present))


def _mean_datetime(values: Sequence[object]) -> str:
    parsed = [_try_parse_dt(v) for v in values]
    present = [dt for dt in parsed if dt is not None]
    if not present:
        return ""
    mean_ts = sum(dt.timestamp() for dt in present) / len(present)
    return _fmt_dt(datetime.fromtimestamp(mean_ts))


def _average_field_maps(
    rows: Sequence[Dict[str, str]],
    fields: Sequence[str],
    *,
    identity_fields: Set[str],
    categorical_fields: Set[str],
    datetime_fields: Set[str],
) -> Dict[str, object]:
    out: Dict[str, object] = {}
    for field in fields:
        values = [row.get(field, "") for row in rows]
        if field in identity_fields:
            out[field] = _mode_str([str(v) for v in values])
        elif field in categorical_fields:
            out[field] = _mode_str([str(v) for v in values])
        elif field in datetime_fields:
            out[field] = _mean_datetime(values)
        else:
            out[field] = _mean_optional([_try_float(v) for v in values])
    return out


def _average_solution_rows(rows: Sequence[Dict[str, str]]) -> Dict[str, object]:
    return _average_field_maps(
        rows,
        SOLUTION_FIELDS,
        identity_fields=set(),
        categorical_fields={"solution"},
        datetime_fields={"datetime", "latest_job_time"},
    )


def _average_printer_rows(rows_per_seed: Sequence[List[Dict[str, str]]]) -> List[Dict[str, object]]:
    by_printer: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for rows in rows_per_seed:
        for row in rows:
            pid = str(row.get("printer_id", "")).strip()
            if pid:
                by_printer[pid].append(row)
    averaged: List[Dict[str, object]] = []
    for pid in sorted(by_printer):
        averaged.append(
            _average_field_maps(
                by_printer[pid],
                PRINTER_FIELDS,
                identity_fields={"printer_id"},
                categorical_fields={"filament_type", "filament_colour"},
                datetime_fields=set(),
            )
        )
    return averaged


def _average_job_rows(rows_per_seed: Sequence[List[Dict[str, str]]]) -> List[Dict[str, object]]:
    by_index: Dict[int, List[Dict[str, str]]] = defaultdict(list)
    for rows in rows_per_seed:
        for idx, row in enumerate(rows):
            by_index[idx].append(row)
    averaged: List[Dict[str, object]] = []
    for idx in sorted(by_index):
        averaged.append(
            _average_field_maps(
                by_index[idx],
                JOB_FIELDS,
                identity_fields={"job_id", "printer_id"},
                categorical_fields={"job_type"},
                datetime_fields={
                    "submit_time",
                    "requested_deadline",
                    "heuristic_early_deadline",
                    "cp_early_deadline",
                    "final_deadline",
                    "finished_time",
                },
            )
        )
    return averaged


def write_variant_seed_mean(workload_dir: Path, variant: str) -> int:
    """
    Average one policy×algorithm variant across all ``seed_XX`` folders.

    Writes ``<workload>/seed_mean/<variant>/job_XXXX.csv``.
    Returns the number of averaged CSV files written.
    """
    seed_dirs = sorted(
        path
        for path in workload_dir.glob("seed_*")
        if path.is_dir() and path.name != "seed_mean"
    )
    if not seed_dirs:
        return 0

    job_names: Set[str] = set()
    for seed_dir in seed_dirs:
        variant_dir = seed_dir / variant
        if not variant_dir.is_dir():
            continue
        job_names.update(path.name for path in variant_dir.glob("job_*.csv"))
    if not job_names:
        return 0

    out_dir = workload_dir / "seed_mean" / variant
    if out_dir.exists():
        for old in out_dir.glob("job_*.csv"):
            old.unlink()
    else:
        out_dir.mkdir(parents=True, exist_ok=True)

    written = 0
    for job_name in sorted(job_names):
        solution_rows: List[Dict[str, str]] = []
        printer_rows_per_seed: List[List[Dict[str, str]]] = []
        job_rows_per_seed: List[List[Dict[str, str]]] = []
        for seed_dir in seed_dirs:
            csv_path = seed_dir / variant / job_name
            if not csv_path.is_file():
                continue
            solution, printers, jobs = _read_snapshot_csv(csv_path)
            if solution:
                solution_rows.append(solution)
            printer_rows_per_seed.append(printers)
            job_rows_per_seed.append(jobs)
        if not solution_rows:
            continue

        mean_solution = _average_solution_rows(solution_rows)
        mean_printers = _average_printer_rows(printer_rows_per_seed)
        mean_jobs = _average_job_rows(job_rows_per_seed)
        _write_snapshot_csv(out_dir / job_name, mean_solution, mean_printers, mean_jobs)
        written += 1
    return written


def write_workload_seed_mean(workload_dir: Path) -> Path:
    """
    Build ``<workload>/seed_mean/<variant>/job_XXXX.csv`` by averaging every
    matching snapshot across ``seed_XX`` folders.
    """
    seed_dirs = sorted(
        path
        for path in workload_dir.glob("seed_*")
        if path.is_dir() and path.name != "seed_mean"
    )
    if not seed_dirs:
        raise FileNotFoundError(f"No seed_* folders under {workload_dir}")

    variant_names: Set[str] = set()
    for seed_dir in seed_dirs:
        for variant_dir in seed_dir.iterdir():
            if variant_dir.is_dir():
                variant_names.add(variant_dir.name)
    if not variant_names:
        raise FileNotFoundError(f"No variant folders under seeds in {workload_dir}")

    out_root = workload_dir / "seed_mean"
    written = 0
    for variant in sorted(variant_names):
        written += write_variant_seed_mean(workload_dir, variant)

    print(f"  seed_mean: wrote {written} averaged CSV(s) -> {out_root}")
    return out_root


def _run_one_variant(
    *,
    printers: List[Printer],
    base_jobs: List[Job],
    spec: RunSpec,
    epoch: datetime,
    max_time_seconds: float,
    out_dir: Path,
    max_steps: Optional[int] = None,
    jobs_per_solve: int = 1,
    max_time_retry_cap_seconds: Optional[float] = None,
    require_optimal: bool = False,
    final_solve_only: bool = False,
    earliest_deadline_only: bool = False,
) -> None:
    jobs = [_fresh_job_copy(job) for job in base_jobs]
    arrived: List[Job] = []
    cp_earliest: Dict[str, datetime] = {}
    total = len(jobs) if max_steps is None else min(len(jobs), max_steps)
    batch_size = total if final_solve_only else max(1, int(jobs_per_solve))
    solve_count = 0

    for batch_start in range(0, total, batch_size):
        batch = jobs[batch_start : min(batch_start + batch_size, total)]
        arrived.extend(batch)
        n_arrived = len(arrived)
        # Last-job timing: schedule the full set from release times (no rolling
        # clock), so early jobs are not forced to wait until the last arrival.
        now_minutes = (
            0 if final_solve_only else _minute_index(batch[-1].created_at, epoch)
        )
        pending_ids = {str(job.id) for job in batch}
        outcome = _solve_step(
            arrived,
            printers,
            spec,
            epoch=epoch,
            now_minutes=now_minutes,
            pending_job_ids=pending_ids,
            known_cp_earliest_by_id=cp_earliest,
            max_time_seconds=max_time_seconds,
            max_time_retry_cap_seconds=max_time_retry_cap_seconds,
            require_optimal=require_optimal,
            use_cp_earliest=not final_solve_only,
            earliest_deadline_only=earliest_deadline_only,
        )
        cp_earliest = outcome.cp_earliest_by_id
        solve_count += 1

        job_rows, metrics = _build_job_rows(
            arrived,
            printers,
            spec.policy,
            epoch=epoch,
            cp_earliest_by_id=cp_earliest,
            algorithm=spec.algorithm,
            earliest_deadline_only=earliest_deadline_only,
        )
        printer_rows = _build_printer_rows(arrived, printers)
        solution_row = _build_solution_row(
            jobs=arrived,
            metrics=metrics,
            status=outcome.status if outcome.error is None else "INFEASIBLE",
            processing_time_s=outcome.processing_time_s,
            snapshot_at=datetime.now(),
        )
        # Filename uses cumulative arrived jobs (job_0010 after a batch of 10, etc.).
        csv_path = out_dir / f"job_{n_arrived:04d}.csv"
        _write_snapshot_csv(csv_path, solution_row, printer_rows, job_rows)

        if final_solve_only or solve_count == 1 or n_arrived == total or solve_count % 5 == 0:
            print(
                f"    {spec.key}: arrived {n_arrived}/{total} "
                f"(solve {solve_count}, +{len(batch)} jobs) "
                f"status={solution_row['solution']} "
                f"t={outcome.processing_time_s:.2f}s"
            )
            if final_solve_only:
                print(
                    f"    LAST-JOB TIMING {spec.key}: n={n_arrived} "
                    f"status={solution_row['solution']} "
                    f"t={outcome.processing_time_s:.2f}s"
                )


def run_simulation(
    *,
    sim_name: str,
    num_printers: int,
    upload_span_days: int,
    max_time_seconds: float,
    workloads: Dict[str, int],
    seeds: Sequence[int] = DEFAULT_SEEDS,
    workload_filter: Optional[Sequence[str]] = None,
    max_steps: Optional[int] = None,
    jobs_per_solve: int = 1,
    results_root: Path = RESULTS_ROOT,
    max_time_retry_cap_seconds: Optional[float] = None,
    policies: Optional[Sequence[str]] = None,
    algorithms: Optional[Sequence[str]] = None,
    require_optimal: bool = False,
    final_solve_only: bool = False,
    only_normal_jobs: bool = False,
    earliest_deadline_only: bool = False,
) -> None:
    """
    Run all policy×algorithm variants for each workload and seed.

    For each version (policy×algorithm), all seeds are solved first, then
    ``seed_mean/<version>/`` is written automatically with averaged CSVs.

    ``jobs_per_solve`` controls how many newly arrived jobs are added between
    solves (1 = every job; 10 = one solve per 10 arrivals).

    ``max_time_retry_cap_seconds``: when set, a CP-SAT UNKNOWN (time exhausted
    before a feasible solution) bumps the time limit by 1s and retries until
    this cap (e.g. start 1s, retry up to 5s).

    ``require_optimal``: when True, a FEASIBLE (not proven optimal) CP-SAT
    status also retries, jumping to the retry cap so the solver can prove
    OPTIMAL. If the cap is reached still FEASIBLE, the best-found schedule
    is kept and a warning is printed.

    ``final_solve_only``: add the whole workload and run a single CP-SAT call
    (last-job / full-instance timing). Skips per-job reoptimization and CP
    earliest queries; jobs keep their release times.

    ``only_normal_jobs``: generate every job as NORMAL (no ON_SITE / VIP mix).

    ``earliest_deadline_only``: Random System commits the estimator floor as
    the due (ignores the customer requested lead).

    Output layout:
      results/<sim_name>/<workload>/seed_XX/<policy>__<algorithm>/job_0001.csv
      results/<sim_name>/<workload>/seed_mean/<policy>__<algorithm>/job_0001.csv
    """
    epoch = SCHEDULE_EPOCH
    upload_span_minutes = int(upload_span_days) * 24 * 60
    specs = _build_run_specs(policies=policies, algorithms=algorithms)
    if not specs:
        raise ValueError("No policy×algorithm variants selected.")
    sim_root = results_root / sim_name
    batch_size = max(1, int(jobs_per_solve))
    selected_workloads = {
        name: n_jobs
        for name, n_jobs in workloads.items()
        if workload_filter is None or name in workload_filter
    }
    if not selected_workloads:
        raise ValueError("No workloads selected.")

    retry_note = (
        f", cp_retry_cap={max_time_retry_cap_seconds}s"
        if max_time_retry_cap_seconds is not None
        else ""
    )
    optimal_note = ", require_optimal" if require_optimal else ""
    final_note = ", final_solve_only" if final_solve_only else ""
    normal_note = ", only_normal_jobs" if only_normal_jobs else ""
    earliest_note = ", earliest_deadline_only" if earliest_deadline_only else ""
    print(
        f"=== {sim_name}: printers={num_printers}, days={upload_span_days}, "
        f"cp_time={max_time_seconds}s{retry_note}{optimal_note}{final_note}{normal_note}{earliest_note}, "
        f"jobs_per_solve={batch_size}, seeds={list(seeds)} ==="
    )

    for workload_name, num_jobs in selected_workloads.items():
        workload_dir = sim_root / workload_name

        # Build each seed once so every version compares on the same jobs/printers.
        seed_workloads: Dict[int, Tuple[List[Printer], List[Job]]] = {}
        for seed in seeds:
            print(f"\n[{workload_name}] prepare seed={seed} jobs={num_jobs}")
            seed_workloads[int(seed)] = build_simulation_workload(
                num_jobs,
                num_printers,
                seed=int(seed),
                epoch=epoch,
                upload_time_span_minutes=upload_span_minutes,
                only_normal_jobs=only_normal_jobs,
            )

        for spec in specs:
            variant = f"{_slug(spec.policy.name)}__{_slug(spec.algorithm)}"
            print(f"\n[{workload_name}] version={spec.key} ({len(seeds)} seeds)")
            for seed in seeds:
                printers, base_jobs = seed_workloads[int(seed)]
                out_dir = workload_dir / f"seed_{int(seed):02d}" / variant
                print(f"  seed={seed}")
                _run_one_variant(
                    printers=printers,
                    base_jobs=base_jobs,
                    spec=spec,
                    epoch=epoch,
                    max_time_seconds=max_time_seconds,
                    out_dir=out_dir,
                    max_steps=max_steps,
                    jobs_per_solve=batch_size,
                    max_time_retry_cap_seconds=max_time_retry_cap_seconds,
                    require_optimal=require_optimal,
                    final_solve_only=final_solve_only,
                    earliest_deadline_only=earliest_deadline_only,
                )

            written = write_variant_seed_mean(workload_dir, variant)
            print(
                f"  [{workload_name}] seed_mean ready for {variant}: "
                f"{written} CSV(s) -> {workload_dir / 'seed_mean' / variant}"
            )

    print(f"\nDone. Results under: {sim_root}")


def add_common_cli_args(
    parser: argparse.ArgumentParser,
    *,
    default_seeds: Optional[Sequence[int]] = None,
) -> None:
    parser.add_argument(
        "--seeds",
        type=int,
        nargs="+",
        default=list(default_seeds if default_seeds is not None else DEFAULT_SEEDS),
        help="Random seeds (default: 1..10).",
    )
    parser.add_argument(
        "--workloads",
        nargs="+",
        choices=("low", "medium", "high"),
        default=None,
        help="Subset of workloads to run (default: all).",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Optional cap on arrived jobs (smoke tests).",
    )
    parser.add_argument(
        "--jobs-per-solve",
        type=int,
        default=None,
        help=(
            "How many newly arrived jobs to add between solver calls "
            "(1 = every job; 10 = ~10x fewer solves). "
            "Overrides the simulation file default when set."
        ),
    )
    parser.add_argument(
        "--results-root",
        type=Path,
        default=RESULTS_ROOT,
        help="Root folder for CSV output.",
    )
    parser.add_argument(
        "--seed-mean-only",
        action="store_true",
        help="Only rebuild seed_mean/ from existing seed_* results (no new solves).",
    )


def parse_and_run(
    *,
    sim_name: str,
    num_printers: int,
    upload_span_days: int,
    max_time_seconds: float,
    workloads: Dict[str, int],
    jobs_per_solve: int = 1,
    max_time_retry_cap_seconds: Optional[float] = None,
    policies: Optional[Sequence[str]] = None,
    algorithms: Optional[Sequence[str]] = None,
    require_optimal: bool = False,
    final_solve_only: bool = False,
    only_normal_jobs: bool = False,
    earliest_deadline_only: bool = False,
    default_seeds: Optional[Sequence[int]] = None,
    argv: Optional[Sequence[str]] = None,
) -> None:
    parser = argparse.ArgumentParser(description=f"Headless retrieve-data run for {sim_name}")
    add_common_cli_args(parser, default_seeds=default_seeds)
    args = parser.parse_args(argv)
    if args.seed_mean_only:
        sim_root = args.results_root / sim_name
        selected = [
            name
            for name in workloads
            if args.workloads is None or name in args.workloads
        ]
        for workload_name in selected:
            workload_dir = sim_root / workload_name
            if not workload_dir.is_dir():
                print(f"Skip missing workload folder: {workload_dir}")
                continue
            print(f"[{workload_name}] averaging seeds -> seed_mean/")
            write_workload_seed_mean(workload_dir)
        return

    effective_jobs_per_solve = (
        int(args.jobs_per_solve) if args.jobs_per_solve is not None else int(jobs_per_solve)
    )
    run_simulation(
        sim_name=sim_name,
        num_printers=num_printers,
        upload_span_days=upload_span_days,
        max_time_seconds=max_time_seconds,
        workloads=workloads,
        seeds=args.seeds,
        workload_filter=args.workloads,
        max_steps=args.max_steps,
        jobs_per_solve=effective_jobs_per_solve,
        results_root=args.results_root,
        max_time_retry_cap_seconds=max_time_retry_cap_seconds,
        policies=policies,
        algorithms=algorithms,
        require_optimal=require_optimal,
        final_solve_only=final_solve_only,
        only_normal_jobs=only_normal_jobs,
        earliest_deadline_only=earliest_deadline_only,
    )
