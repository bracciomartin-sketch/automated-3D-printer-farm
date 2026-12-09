# -*- coding: utf-8 -*-
"""UI layer: base schedule chart and deadline policy comparison app."""

from __future__ import annotations

"""
Tkinter live schedule viewer for the print farm solver.

Click "Add next job" to append the next created_at job, re-solve, and redraw.
"""


import tkinter as tk
from tkinter import messagebox
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import math
from time import perf_counter
from typing import Dict, List, Optional, Set, Tuple

from ortools_scheduler.new_cp_solver import (
    BALANCE_SAME_MATERIAL_LOAD_WEIGHT,
    FAILED_ASAP_OBJECTIVE_WEIGHT,
    ON_SITE_ASAP_OBJECTIVE_WEIGHT,
    LATE_JOB_OBJECTIVE_WEIGHT,
    MAKESPAN_OBJECTIVE_WEIGHT,
    MAKESPAN_SCALE_WITH_NUM_JOBS,
    MAX_TARDINESS_OBJECTIVE_WEIGHT,
    PER_MACHINE_LAST_END_WEIGHT,
    ROBOT_WAIT_OBJECTIVE_WEIGHT,
    SUM_COMPLETION_OBJECTIVE_WEIGHT,
    TARDINESS_WEIGHT,
    WEIGHTED_TARDINESS_OBJECTIVE_WEIGHT,
)
from ortools_scheduler.new_cp_solver import (
    CP_SOLVER_MAX_TIME_SECONDS,
    DEFAULT_REMOVAL_TIME_MIN,
    FilamentColor,
    FilamentType,
    JobStatus,
    MIN_DEADLINE_AFTER_SUBMIT,
    PrinterStatus,
    SCHEDULE_EPOCH,
    UserType,
)
from ortools_scheduler.new_cp_solver import Job, Printer
from ortools_scheduler.new_cp_solver import (
    apply_print_failure,
    assert_no_overlapping_assignments,
    compute_schedule_kpis,
    dispatch_priority_key,
    demo_printers,
    effective_due_datetime,
    is_failed_job,
    is_job_currently_printing,
    is_on_site_downgraded_to_normal,
    is_on_site_upload_allowed,
    on_site_should_convert_to_normal,
    prior_on_site_jobs_for_admission,
    relabel_jobs_by_upload_order,
    schedule_dispatch_rule,
    solve_and_export,
    total_arm_wait_minutes,
)
from ortools_scheduler.new_data_setup import generate_random_jobs, estimate_earliest_possible_at, requested_deadline_for_policy, deadline_floor_context
from ortools_scheduler.new_extra import estimate_schedule_workload_before_job


@dataclass
class ChartConfig:
    min_width: int = 1100
    min_height: int = 420
    left_pad: int = 170
    top_pad: int = 30
    row_height: int = 110
    bar_height: int = 52
    axis_step_minutes: int = 24 * 60
    axis_offset: int = 12
    week_minutes: int = 7 * 24 * 60
    day_start_hour: int = 8
    day_end_hour: int = 17


class ScheduleChartApp:
    def __init__(
        self,
        root: tk.Tk,
        num_jobs: int = 40,
        seed: int = 40,
        *,
        printers: Optional[List[Printer]] = None,
        jobs_all: Optional[List[Job]] = None,
        epoch: Optional[datetime] = None,
        any_filament_type_fraction: float = 0.20,
        any_filament_color_fraction: float = 0.25,
    ) -> None:
        self.root = root
        self.root.title("Print Farm Schedule Viewer")
        self.config = ChartConfig()
        self.canvas_width = self.config.min_width
        self.canvas_height = self.config.min_height
        self.view_start = 0
        self.view_window = self.config.week_minutes
        self.min_view_window = 6 * 60
        self.max_view_window = self.config.week_minutes
        self._last_max_end_seen = 0

        self.epoch: datetime = epoch if epoch is not None else SCHEDULE_EPOCH
        self.printers = list(printers) if printers is not None else demo_printers()
        if jobs_all is not None:
            self.jobs_all = list(jobs_all)
        else:
            self.jobs_all = generate_random_jobs(
                num_jobs,
                self.printers,
                self.epoch,
                seed=seed,
                any_filament_type_fraction=any_filament_type_fraction,
                any_filament_color_fraction=any_filament_color_fraction,
            )
            relabel_jobs_by_upload_order(self.jobs_all)
            self.jobs_all = sorted(self.jobs_all, key=lambda j: (j.created_at, str(j.id)))
        self.jobs_current: List = []
        self.next_index = 0
        self.sim_now_minutes = 0
        self.printer_buttons: Dict[str, tk.Button] = {}
        self.failed_job_ids: Set[str] = set()
        self.last_solver_info = "Solver: not run yet"
        self.custom_job_window: Optional[tk.Toplevel] = None

        self.canvas_frame = tk.Frame(root)
        self.canvas_frame.pack(fill="both", expand=True, padx=8, pady=8, side="bottom")

        self.v_scroll = tk.Scrollbar(self.canvas_frame, orient="vertical")
        self.v_scroll.pack(side="right", fill="y")

        self.canvas = tk.Canvas(
            self.canvas_frame,
            width=self.canvas_width,
            height=self.canvas_height,
            bg="white",
            highlightthickness=1,
            highlightbackground="#cccccc",
            yscrollcommand=self.v_scroll.set,
        )
        self.canvas.pack(side="left", fill="both", expand=True)
        self.v_scroll.config(command=self.canvas.yview)

        self.canvas.bind("<Configure>", self.on_resize)
        self.canvas.bind("<MouseWheel>", self.on_mouse_wheel)

        self.h_scroll = tk.Scrollbar(root, orient="horizontal", command=self.on_hscroll)
        self.h_scroll.pack(fill="x", padx=8, pady=(0, 8), side="bottom")

        controls = tk.Frame(root)
        controls.pack(fill="x", padx=8, pady=(0, 8), side="top")

        # First row of controls: jobs + failing
        top_controls = tk.Frame(controls)
        top_controls.pack(fill="x", side="top", pady=(0, 4))
        
        # Second row of controls: printers
        printer_controls = tk.Frame(controls)
        printer_controls.pack(fill="x", side="top")

        self.button = tk.Button(top_controls, text="Add next job", command=self.on_add_job)
        self.button.pack(side="left")
        self.add10_button = tk.Button(top_controls, text="Add +10", command=self.on_add_10_jobs)
        self.add10_button.pack(side="left", padx=(8, 0))
        self.all_button = tk.Button(top_controls, text="Add all", command=self.on_add_all_jobs)
        self.all_button.pack(side="left", padx=(8, 0))
        self.back_button = tk.Button(top_controls, text="Back one job", command=self.on_back_job)
        self.back_button.pack(side="left", padx=(8, 0))
        self.custom_button = tk.Button(
            top_controls,
            text="Add custom job",
            command=self.open_custom_job_window,
        )
        self.custom_button.pack(side="left", padx=(8, 0))
        self.fail_job_var = tk.StringVar()
        tk.Label(top_controls, text="Fail job id:").pack(side="left", padx=(12, 4))
        self.fail_job_entry = tk.Entry(top_controls, textvariable=self.fail_job_var, width=6)
        self.fail_job_entry.pack(side="left")
        self.fail_button = tk.Button(top_controls, text="Fail job", command=self.on_fail_job)
        self.fail_button.pack(side="left", padx=(6, 0))

        tk.Label(top_controls, text="Solver max s:").pack(side="left", padx=(12, 4))
        self.solver_max_time_var = tk.StringVar(value=str(CP_SOLVER_MAX_TIME_SECONDS))
        self.solver_max_time_entry = tk.Entry(
            top_controls, textvariable=self.solver_max_time_var, width=6
        )
        self.solver_max_time_entry.pack(side="left")

        for printer in self.printers:
            btn = tk.Button(
                printer_controls,
                text=f"{printer.name}: online",
                command=lambda pid=printer.id: self.toggle_printer(pid),
                padx=8,
            )
            btn.pack(side="left", padx=(8, 0))
            self.printer_buttons[printer.id] = btn

        # self.status / self.status_label removed completely

        self.metrics_var = tk.StringVar(value="")
        self.metrics_label = tk.Label(
            root,
            textvariable=self.metrics_var,
            justify="left",
            anchor="w",
            font=("Consolas", 9),
        )
        self.metrics_label.pack(fill="x", padx=8, pady=(0, 8), side="top")

        self._update_navigation_buttons()
        self._update_metrics_summary()
        self.draw_chart()

    def _canvas_height(self) -> int:
        return self.config.top_pad + self.config.row_height * len(self.printers) + 50

    def on_add_job(self) -> None:
        if self.next_index >= len(self.jobs_all):
            self.button.configure(state=tk.DISABLED)
            self.add10_button.configure(state=tk.DISABLED)
            self.all_button.configure(state=tk.DISABLED)
            return

        next_job = self.jobs_all[self.next_index]
        self.jobs_current.append(next_job)
        self.next_index += 1

        self.sim_now_minutes = self._minute_index(next_job.created_at)
        self.reschedule_current()

    def on_add_10_jobs(self) -> None:
        start = perf_counter()
        added = 0
        for _ in range(10):
            if self.next_index >= len(self.jobs_all):
                break
            self.on_add_job()
            added += 1
        elapsed = perf_counter() - start
        messagebox.showinfo(
            "Add +10 complete",
            f"Added {added} job(s) in {elapsed:.3f} seconds.",
        )

    def on_add_all_jobs(self) -> None:
        start = perf_counter()
        added = 0
        while self.next_index < len(self.jobs_all):
            self.on_add_job()
            added += 1
        elapsed = perf_counter() - start
        messagebox.showinfo(
            "Add all complete",
            f"Added {added} job(s) in {elapsed:.3f} seconds.",
        )

    def open_custom_job_window(self) -> None:
        if self.custom_job_window is not None and self.custom_job_window.winfo_exists():
            self.custom_job_window.lift()
            self.custom_job_window.focus_force()
            return

        template = self._custom_job_template()
        submit_default = template.created_at
        user_type_default = template.user_type
        min_due_delta = MIN_DEADLINE_AFTER_SUBMIT[user_type_default]
        physical_due_floor = submit_default + timedelta(
            minutes=max(1, int(template.print_time) + int(DEFAULT_REMOVAL_TIME_MIN))
        )
        deadline_default = max(template.deadline_at, submit_default + min_due_delta, physical_due_floor)

        win = tk.Toplevel(self.root)
        win.title("Add Custom Job")
        win.geometry("520x420")
        self.custom_job_window = win

        frame = tk.Frame(win)
        frame.pack(fill="both", expand=True, padx=10, pady=10)

        row = 0
        tk.Label(frame, text="User type").grid(row=row, column=0, sticky="w", pady=3)
        user_type_var = tk.StringVar(value=user_type_default.value)
        tk.OptionMenu(
            frame,
            user_type_var,
            *[u.value for u in UserType if u != UserType.FAILED],
        ).grid(
            row=row, column=1, sticky="ew", pady=3
        )

        row += 1
        tk.Label(frame, text="Filament type").grid(row=row, column=0, sticky="w", pady=3)
        filament_type_var = tk.StringVar(value=template.filament_type.value)
        tk.OptionMenu(frame, filament_type_var, *[f.value for f in FilamentType]).grid(
            row=row, column=1, sticky="ew", pady=3
        )

        row += 1
        tk.Label(frame, text="Filament color").grid(row=row, column=0, sticky="w", pady=3)
        filament_color_var = tk.StringVar(value=template.filament_color.value)
        tk.OptionMenu(frame, filament_color_var, *[c.value for c in FilamentColor]).grid(
            row=row, column=1, sticky="ew", pady=3
        )

        row += 1
        tk.Label(frame, text="Print time (min)").grid(row=row, column=0, sticky="w", pady=3)
        print_time_var = tk.StringVar(value=str(int(template.print_time)))
        tk.Entry(frame, textvariable=print_time_var).grid(row=row, column=1, sticky="ew", pady=3)

        row += 1
        tk.Label(frame, text="Weight").grid(row=row, column=0, sticky="w", pady=3)
        weight_var = tk.StringVar(value=f"{float(template.weight):.2f}")
        tk.Entry(frame, textvariable=weight_var).grid(row=row, column=1, sticky="ew", pady=3)

        row += 1
        tk.Label(frame, text="Dimensions x, y, z").grid(row=row, column=0, sticky="w", pady=3)
        dims_frame = tk.Frame(frame)
        dims_frame.grid(row=row, column=1, sticky="ew", pady=3)
        dim_x_var = tk.StringVar(value=f"{float(template.dimensions[0]):.1f}")
        dim_y_var = tk.StringVar(value=f"{float(template.dimensions[1]):.1f}")
        dim_z_var = tk.StringVar(value=f"{float(template.dimensions[2]):.1f}")
        tk.Entry(dims_frame, textvariable=dim_x_var, width=8).pack(side="left")
        tk.Entry(dims_frame, textvariable=dim_y_var, width=8).pack(side="left", padx=(6, 0))
        tk.Entry(dims_frame, textvariable=dim_z_var, width=8).pack(side="left", padx=(6, 0))

        row += 1
        tk.Label(frame, text="Submit at (YYYY-MM-DD HH:MM)").grid(row=row, column=0, sticky="w", pady=3)
        submit_var = tk.StringVar(value=submit_default.strftime("%Y-%m-%d %H:%M"))
        tk.Entry(frame, textvariable=submit_var).grid(row=row, column=1, sticky="ew", pady=3)

        row += 1
        tk.Label(frame, text="Deadline at (YYYY-MM-DD HH:MM)").grid(row=row, column=0, sticky="w", pady=3)
        deadline_var = tk.StringVar(value=deadline_default.strftime("%Y-%m-%d %H:%M"))
        tk.Entry(frame, textvariable=deadline_var).grid(row=row, column=1, sticky="ew", pady=3)

        row += 1
        tk.Label(frame, text="User id (optional)").grid(row=row, column=0, sticky="w", pady=3)
        user_id_var = tk.StringVar(value=template.user_id or "custom_user")
        tk.Entry(frame, textvariable=user_id_var).grid(row=row, column=1, sticky="ew", pady=3)

        row += 1
        hint = (
            "The custom job is inserted as the next job and scheduled immediately.\n"
            "ON_SITE submit times must be Mon-Fri between 08:00 and 17:00.\n"
            "If less than 90% of the print fits in today's remaining day shift "
            "after earlier ON_SITE jobs, the job is converted to NORMAL.\n"
            "Accepted ON_SITE jobs start as soon as possible the same day "
            "(never on the next day shift) so walk-in users can pick up while present.\n"
            "They may still run into the evening if a later overrun happens.\n"
            "FAILED reprints wait until 17:00 when any ON_SITE job was submitted that day; "
            "if none were, they may reprint during the day."
        )
        tk.Label(frame, text=hint, justify="left", fg="#555555").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(8, 8)
        )

        def _set_deadline_minimum() -> None:
            try:
                submit_dt = datetime.strptime(submit_var.get().strip(), "%Y-%m-%d %H:%M")
                print_minutes = int(print_time_var.get().strip())
                dim_x = float(dim_x_var.get().strip())
                dim_y = float(dim_y_var.get().strip())
                dim_z = float(dim_z_var.get().strip())
                user_type = self._parse_user_type(user_type_var.get())
                filament_type = self._parse_filament_type(filament_type_var.get())
                filament_color = self._parse_filament_color(filament_color_var.get())
            except ValueError:
                messagebox.showerror("Invalid input", "Please check that all numeric fields and dates are valid.")
                return

            # Temporary job for estimation
            temp_job = Job(
                id="earliest_query",
                user_id="query",
                user_type=user_type,
                filament_type=filament_type,
                filament_color=filament_color,
                dimensions=(dim_x, dim_y, dim_z),
                print_time=print_minutes,
                weight=1.0,
                deadline_at=submit_dt + timedelta(days=365), # Far deadline for query
                created_at=submit_dt,
                status=JobStatus.PENDING,
            )

            # Determine currently locked jobs from last solve
            locked = {}
            result = self.run_results.get(self.selected_run_key)
            if result is not None and result.error is None:
                for job in result.jobs:
                    if job.status == JobStatus.SCHEDULED and job.start_time is not None and job.end_time is not None:
                        if int(job.start_time) <= self.sim_now_minutes < int(job.end_time):
                            locked[str(job.id)] = (str(job.assigned_printer), int(job.start_time), int(job.end_time))

            # Change cursor to indicate background work
            win.config(cursor="watch")
            win.update()
            
            try:
                # Workload-aware earliest deadline (queue + user-type priority, max with CP).
                earliest = self._estimate_earliest_possible_at(
                    temp_job,
                    self.jobs_current,
                    locked_intervals=locked,
                    now_minutes=self.sim_now_minutes,
                )
                if earliest is None:
                    messagebox.showerror(
                        "Earliest deadline",
                        "No feasible insertion: cannot finish this job without making a "
                        "committed job miss its deadline under the current soft model.",
                    )
                    return
                policy_floor = submit_dt + MIN_DEADLINE_AFTER_SUBMIT[user_type]
                final_dt = max(earliest, policy_floor)
                deadline_var.set(final_dt.strftime("%Y-%m-%d %H:%M"))
                messagebox.showinfo(
                    "Earliest insertion",
                    f"Earliest deadline: {final_dt.strftime('%Y-%m-%d %H:%M')}\n"
                    f"(workload queue + CP model, ON_SITE > FAILED > VIP > NORMAL)",
                )
            finally:
                win.config(cursor="")

        row += 1
        buttons = tk.Frame(frame)
        buttons.grid(row=row, column=0, columnspan=2, sticky="w", pady=(2, 0))
        tk.Button(buttons, text="Use minimum deadline", command=_set_deadline_minimum).pack(side="left")

        def _submit_custom_job() -> None:
            try:
                user_type = self._parse_user_type(user_type_var.get())
                filament_type = self._parse_filament_type(filament_type_var.get())
                filament_color = self._parse_filament_color(filament_color_var.get())
                print_time = int(print_time_var.get().strip())
                weight = float(weight_var.get().strip())
                dim_x = float(dim_x_var.get().strip())
                dim_y = float(dim_y_var.get().strip())
                dim_z = float(dim_z_var.get().strip())
                submit_at = datetime.strptime(submit_var.get().strip(), "%Y-%m-%d %H:%M")
                deadline_at = datetime.strptime(deadline_var.get().strip(), "%Y-%m-%d %H:%M")
            except ValueError as exc:
                messagebox.showerror("Invalid custom job", f"Could not parse input values:\n{exc}")
                return

            if print_time <= 0:
                messagebox.showerror("Invalid custom job", "Print time must be > 0 minutes.")
                return
            if weight <= 0:
                messagebox.showerror("Invalid custom job", "Weight must be > 0.")
                return
            if dim_x <= 0 or dim_y <= 0 or dim_z <= 0:
                messagebox.showerror("Invalid custom job", "All dimensions must be > 0.")
                return
            if deadline_at <= submit_at:
                messagebox.showerror("Invalid custom job", "Deadline must be after submit time.")
                return
            physical_floor = submit_at + timedelta(
                minutes=max(1, int(print_time) + int(DEFAULT_REMOVAL_TIME_MIN))
            )
            if deadline_at < physical_floor:
                messagebox.showerror(
                    "Invalid custom job",
                    "Deadline cannot be earlier than submit time + print time + removal.",
                )
                return
            if user_type == UserType.ON_SITE and not is_on_site_upload_allowed(submit_at):
                messagebox.showerror(
                    "Invalid custom job",
                    "ON_SITE submit time must be Mon-Fri between 08:00 and 17:00.",
                )
                return

            job_id = self._next_job_id()
            user_id = user_id_var.get().strip() or f"custom_user_{job_id}"
            downgraded_from_on_site = False
            custom_job = Job(
                id=job_id,
                user_id=user_id,
                user_type=user_type,
                filament_type=filament_type,
                filament_color=filament_color,
                dimensions=(dim_x, dim_y, dim_z),
                print_time=print_time,
                weight=weight,
                deadline_at=deadline_at,
                created_at=submit_at,
                status=JobStatus.PENDING,
                submitted_user_type=user_type,
            )
            if user_type == UserType.ON_SITE and self._on_site_custom_job_requires_normal(custom_job):
                downgraded_from_on_site = True
                custom_job.user_type = UserType.NORMAL
                messagebox.showinfo(
                    "ON_SITE converted to NORMAL",
                    "Less than 90% of this print fits in today's remaining day shift "
                    "after earlier ON_SITE jobs, so the job has been converted to NORMAL.",
                )

            self._register_custom_job_id(job_id)
            if downgraded_from_on_site:
                self._register_custom_on_site_downgrade(job_id)
            self.jobs_all.insert(self.next_index, custom_job)
            self.on_add_job()

            if self.custom_job_window is not None:
                self.custom_job_window.destroy()
            self.custom_job_window = None

        tk.Button(buttons, text="Add as next job", command=_submit_custom_job).pack(
            side="left",
            padx=(8, 0),
        )
        tk.Button(
            buttons,
            text="Cancel",
            command=lambda: _on_close(),
        ).pack(side="left", padx=(8, 0))

        def _on_close() -> None:
            if self.custom_job_window is not None:
                self.custom_job_window.destroy()
            self.custom_job_window = None

        win.protocol("WM_DELETE_WINDOW", _on_close)
        frame.columnconfigure(1, weight=1)

    def _estimate_earliest_possible_at(
        self,
        temp_job: Job,
        prior_jobs: List[Job],
        *,
        locked_intervals: Dict[str, Tuple[str, int, int]],
        now_minutes: int,
    ) -> Optional[datetime]:
        """Earliest feasible deadline for a custom job (override in comparison app for max-late CP)."""
        return estimate_earliest_possible_at(
            temp_job,
            prior_jobs,
            self.printers,
            epoch=self.epoch,
            locked_intervals=locked_intervals,
            now_minutes=now_minutes,
        )

    def _custom_job_template(self) -> Job:
        if self.next_index < len(self.jobs_all):
            return self.jobs_all[self.next_index]
        if self.jobs_current:
            return self.jobs_current[-1]
        if self.jobs_all:
            return self.jobs_all[-1]
        now_dt = self.epoch + timedelta(minutes=self.sim_now_minutes)
        return Job(
            id="template",
            user_id="custom_user",
            user_type=UserType.NORMAL,
            filament_type=FilamentType.PLA,
            filament_color=FilamentColor.WHITE,
            dimensions=(100.0, 100.0, 80.0),
            print_time=120,
            weight=1.0,
            deadline_at=now_dt + timedelta(hours=48),
            created_at=now_dt,
            status=JobStatus.PENDING,
            submitted_user_type=UserType.NORMAL,
        )

    def _next_job_id(self) -> str:
        existing = {str(job.id) for job in self.jobs_all}
        numeric_ids = [int(job_id) for job_id in existing if job_id.isdigit()]
        if numeric_ids:
            candidate = str(max(numeric_ids) + 1)
            if candidate not in existing:
                return candidate
        idx = len(existing) + 1
        while True:
            candidate = f"custom_{idx}"
            if candidate not in existing:
                return candidate
            idx += 1

    def _parse_user_type(self, raw_value: str) -> UserType:
        for item in UserType:
            if item.value == raw_value:
                return item
        raise ValueError(f"Unknown user type: {raw_value}")

    def _parse_filament_type(self, raw_value: str) -> FilamentType:
        for item in FilamentType:
            if item.value == raw_value:
                return item
        raise ValueError(f"Unknown filament type: {raw_value}")

    def _parse_filament_color(self, raw_value: str) -> FilamentColor:
        for item in FilamentColor:
            if item.value == raw_value:
                return item
        raise ValueError(f"Unknown filament color: {raw_value}")

    def _register_custom_job_id(self, job_id: str) -> None:
        del job_id

    def _register_custom_on_site_downgrade(self, job_id: str) -> None:
        del job_id

    def _on_site_custom_job_requires_normal(self, job: Job) -> bool:
        if job.user_type != UserType.ON_SITE:
            return False
        if on_site_should_convert_to_normal(job):
            return True
        estimate = estimate_schedule_workload_before_job(
            job,
            prior_on_site_jobs_for_admission(job, self.jobs_current),
            self.printers,
            epoch=self.epoch,
            use_existing_schedule=True,
            prioritize_user_type=True,
        )
        return on_site_should_convert_to_normal(
            job, print_start_at=estimate.estimated_start_at
        )

    def on_back_job(self) -> None:
        if not self.jobs_current:
            return
        removed = self.jobs_current.pop()
        self.failed_job_ids.discard(str(removed.id))
        self.next_index = max(0, self.next_index - 1)

        if self.jobs_current:
            last_created = max(j.created_at for j in self.jobs_current)
            self.sim_now_minutes = self._minute_index(last_created)
            self.reschedule_current()
        else:
            self.sim_now_minutes = 0
            self.failed_job_ids.clear()
            self.status.set("No jobs scheduled yet.")
            self.draw_chart()
            self._update_navigation_buttons()

    def on_fail_job(self) -> None:
        if not self.jobs_current:
            messagebox.showerror("Fail job", "No jobs available to fail.")
            return
        raw_id = self.fail_job_var.get().strip()
        if not raw_id:
            messagebox.showerror("Fail job", "Enter a job id to fail.")
            return
        target = next((j for j in self.jobs_current if str(j.id) == raw_id), None)
        if target is None:
            messagebox.showerror("Fail job", f"Job {raw_id} is not in the arrived job set.")
            return

        if not is_job_currently_printing(target, self.sim_now_minutes):
            messagebox.showerror(
                "Fail job",
                f"Job {raw_id} is not currently printing. Only a running print can fail.",
            )
            return

        now_dt = self.epoch + timedelta(minutes=self.sim_now_minutes)
        apply_print_failure(target, now_dt, self.sim_now_minutes)
        self.failed_job_ids.add(str(target.id))
        self.reschedule_current()

    def toggle_printer(self, printer_id: str) -> None:
        for printer in self.printers:
            if printer.id != printer_id:
                continue
            printer.status = (
                PrinterStatus.OFFLINE
                if printer.status == PrinterStatus.ONLINE
                else PrinterStatus.ONLINE
            )
            btn = self.printer_buttons.get(printer.id)
            if btn is not None:
                if printer.status == PrinterStatus.OFFLINE:
                    btn.configure(text=f"{printer.name}: offline", bg="#f3b0b0")
                else:
                    btn.configure(text=f"{printer.name}: online", bg="SystemButtonFace")
            break
        self.reschedule_current()

    def reschedule_current(self) -> None:
        if not self.jobs_current:
            self.status.set("No jobs scheduled yet.")
            self.last_solver_info = "Solver: not run yet"
            self._update_metrics_summary()
            self.draw_chart()
            self._update_navigation_buttons()
            return

        self._reset_future_jobs(self.sim_now_minutes)
        self._mark_completed_jobs(self.sim_now_minutes)
        locked_intervals = self._build_locked_intervals(self.sim_now_minutes)
        active = sum(1 for j in self.jobs_current if j.status != JobStatus.COMPLETED)
        if active == 0:
            self.last_solver_info = "Solver: not run; no active jobs"
            self.status.set(
                f"All {len(self.jobs_current)} arrived jobs are completed | "
                f"t={self.sim_now_minutes} min"
            )
            self._update_metrics_summary()
            self.draw_chart()
            self._update_navigation_buttons()
            return

        try:
            _, stats = solve_and_export(
                self.printers,
                self.jobs_current,
                epoch=self.epoch,
                now_minutes=self.sim_now_minutes,
                locked_intervals=locked_intervals,
                relax_time_window_constraints=False,
                max_time_seconds=self._solver_max_time_seconds(),
            )
            self.last_solver_info = self._format_solver_info(stats)
            pending = sum(1 for j in self.jobs_current if j.status == JobStatus.PENDING)
            self.status.set(
                f"Scheduled {active - pending} / {active} active | arrived={len(self.jobs_current)} | "
                f"pending={pending} | completed={len(self.jobs_current) - active} | "
                f"t={self.sim_now_minutes} min | locked={len(locked_intervals)} | "
                f"{self.last_solver_info}"
            )
        except RuntimeError as exc:
            self.last_solver_info = "Solver: failed"
            self.status.set(
                f"Reschedule blocked at t={self.sim_now_minutes} min: {exc}"
            )
        self._update_metrics_summary()
        self.draw_chart()
        self._update_navigation_buttons()

    def draw_chart(self) -> None:
        self._ensure_time_axis_covers_jobs()
        self.canvas.delete("all")
        self.canvas.config(scrollregion=(0, 0, self.canvas_width, self._canvas_height()))
        cfg = self.config

        max_end = self.view_start + self.view_window
        scale = self._scale()

        self._draw_shift_background(scale)
        self._draw_axis(scale, max_end)
        self._draw_now_line(scale)
        self._draw_job_markers(scale)

        for row, printer in enumerate(self.printers):
            y_center = cfg.top_pad + row * cfg.row_height + cfg.row_height // 2
            self.canvas.create_text(
                cfg.left_pad - 10,
                y_center - 8,
                text=printer.name,
                anchor="e",
                font=("Segoe UI", 10, "bold"),
            )
            self.canvas.create_text(
                cfg.left_pad - 10,
                y_center + 8,
                text=f"{printer.filament_type.value} | {printer.filament_color.value}",
                anchor="e",
                font=("Segoe UI", 8),
                fill="#555555",
            )

            self.canvas.create_line(
                cfg.left_pad,
                y_center + cfg.bar_height // 2 + 6,
                self.canvas_width - 20,
                y_center + cfg.bar_height // 2 + 6,
                fill="#eeeeee",
            )

            for job in self.jobs_current:
                if (
                    job.scrap_printer_id == printer.id
                    and job.scrap_start_time is not None
                    and job.scrap_unload_end is not None
                ):
                    self._draw_scrap_bar(job, y_center, scale)
                if job.assigned_printer != printer.id or job.start_time is None or job.end_time is None:
                    continue
                self._draw_job_bar(job, y_center, scale)
        self._update_scrollbar()

    def _draw_axis(self, scale: float, max_end: int) -> None:
        cfg = self.config
        y = cfg.top_pad + cfg.axis_offset
        self.canvas.create_line(cfg.left_pad, y, self.canvas_width - 20, y, fill="#333333")

        step = self._axis_step()
        start_tick = (self.view_start // step) * step
        for t in range(start_tick, max_end + 1, step):
            x = self._x_for_minute(t, scale)
            label_dt = self.epoch + timedelta(minutes=t)
            if label_dt.hour == 2 and label_dt.minute == 0:
                label = label_dt.strftime("%m-%d %H:%M")
            else:
                label = label_dt.strftime("%H:%M")
            self.canvas.create_line(x, y - 5, x, y + 5, fill="#333333")
            self.canvas.create_text(x, y - 12, text=label, anchor="s", font=("Segoe UI", 8))

    def _draw_shift_background(self, scale: float) -> None:
        cfg = self.config
        y_top = cfg.top_pad - 6
        # Use full scrollable chart height so night/weekend shading covers every printer row.
        y_bottom = self._canvas_height() - 24
        view_start_dt = self.epoch + timedelta(minutes=self.view_start)
        view_end_dt = self.epoch + timedelta(minutes=self.view_start + self.view_window)
        cur_day_start = datetime.combine(view_start_dt.date(), time(0, 0))

        while cur_day_start < view_end_dt:
            next_day_start = cur_day_start + timedelta(days=1)
            if cur_day_start.weekday() >= 5:
                self._draw_background_block_dt(cur_day_start, next_day_start, scale, y_top, y_bottom)
            else:
                day_shift_start = cur_day_start.replace(hour=cfg.day_start_hour, minute=0)
                day_shift_end = cur_day_start.replace(hour=cfg.day_end_hour, minute=0)
                self._draw_background_block_dt(cur_day_start, day_shift_start, scale, y_top, y_bottom)
                self._draw_background_block_dt(day_shift_end, next_day_start, scale, y_top, y_bottom)
            cur_day_start = next_day_start

    def _draw_background_block(
        self, start_min: int, end_min: int, scale: float, y_top: int, y_bottom: int
    ) -> None:
        cfg = self.config
        view_end = self.view_start + self.view_window
        start_min = max(self.view_start, min(start_min, view_end))
        end_min = max(self.view_start, min(end_min, view_end))
        if end_min <= start_min:
            return
        x0 = self._x_for_minute(start_min, scale)
        x1 = self._x_for_minute(end_min, scale)
        self.canvas.create_rectangle(
            x0, y_top, x1, y_bottom, fill="#e4e4e4", outline=""
        )

    def _draw_background_block_dt(
        self, start_dt: datetime, end_dt: datetime, scale: float, y_top: int, y_bottom: int
    ) -> None:
        start_min = int((start_dt - self.epoch).total_seconds() // 60)
        end_min = int((end_dt - self.epoch).total_seconds() // 60)
        self._draw_background_block(start_min, end_min, scale, y_top, y_bottom)

    def _draw_job_markers(self, scale: float) -> None:
        cfg = self.config
        if not self.printers:
            return
        last_row_center = (
            cfg.top_pad + (len(self.printers) - 1) * cfg.row_height + cfg.row_height // 2
        )
        mark_y0 = last_row_center + cfg.bar_height // 2 + 10
        mark_y1 = mark_y0 + 8
        label_y = mark_y1 + 4

        markers = []
        for job in self.jobs_current:
            created_min = int((job.created_at - self.epoch).total_seconds() // 60)
            deadline_min = int((job.deadline_at - self.epoch).total_seconds() // 60)
            markers.append((created_min, str(job.id), "#000000"))
            markers.append((deadline_min, str(job.id), "#cc0000"))

        min_gap_px = 10
        last_x: Optional[float] = None
        level = 0
        for minute_index, label, color in sorted(markers, key=lambda m: m[0]):
            if minute_index < self.view_start or minute_index > self.view_start + self.view_window:
                continue
            x = self._x_for_minute(minute_index, scale)
            if last_x is not None and abs(x - last_x) < min_gap_px:
                level += 1
            else:
                level = 0
            label_y_adj = label_y + (level * 10)
            self._draw_marker(minute_index, scale, mark_y0, mark_y1, label_y_adj, label, color)
            last_x = x

    def _draw_marker(
        self,
        minute_index: int,
        scale: float,
        mark_y0: int,
        mark_y1: int,
        label_y: int,
        label: str,
        color: str,
    ) -> None:
        cfg = self.config
        if (
            minute_index < self.view_start
            or minute_index > self.view_start + self.view_window
        ):
            return
        x = self._x_for_minute(minute_index, scale)
        self.canvas.create_line(x, mark_y0, x, mark_y1, fill=color)
        self.canvas.create_text(x, label_y, text=label, anchor="n", font=("Segoe UI", 7), fill=color)

    def _draw_now_line(self, scale: float) -> None:
        if (
            self.sim_now_minutes < self.view_start
            or self.sim_now_minutes > self.view_start + self.view_window
        ):
            return
        cfg = self.config
        x = self._x_for_minute(self.sim_now_minutes, scale)
        y_top = cfg.top_pad - 10
        y_bottom = self.canvas_height - 24
        self.canvas.create_line(x, y_top, x, y_bottom, fill="#c62828", width=2)
        now_dt = self.epoch + timedelta(minutes=self.sim_now_minutes)
        self.canvas.create_text(
            x + 4,
            y_top + 2,
            text=f"Now {now_dt.strftime('%m-%d %H:%M')}",
            anchor="nw",
            font=("Segoe UI", 8, "bold"),
            fill="#c62828",
        )

    def _draw_job_bar(self, job, y_center: int, scale: float) -> None:
        cfg = self.config
        job_start = int(job.start_time)
        job_end = int(job.end_time)
        view_end = self.view_start + self.view_window
        if job_end <= self.view_start or job_start >= view_end:
            return
        start = max(job_start, self.view_start)
        end = min(job_end, view_end)
        x0 = self._x_for_minute(start, scale)
        x1 = self._x_for_minute(end, scale)
        color = self._color_for_job(job)
        y0 = y_center - cfg.bar_height // 2
        y1 = y_center + cfg.bar_height // 2

        self.canvas.create_rectangle(x0, y0, x1, y1, fill=color, outline="#222222")
        if job.unload_start_time is not None:
            unload_start = max(int(job.unload_start_time), self.view_start)
            if unload_start < end:
                ux0 = self._x_for_minute(unload_start, scale)
                self.canvas.create_rectangle(
                    ux0, y0, x1, y1, fill="", outline="#6d1b1b", width=2
                )
        self._draw_job_half_hour_dots(job_start, job_end, y1, scale)
        text_x = x0 + 4
        self.canvas.create_text(
            text_x,
            y_center - 14,
            text=str(job.id),
            anchor="w",
            font=("Segoe UI", 9, "bold"),
            fill="black",
        )
        self.canvas.create_text(
            text_x,
            y_center,
            text=self._format_duration_as_hours(int(job.print_time)),
            anchor="w",
            font=("Segoe UI", 8),
            fill="black",
        )
        self.canvas.create_text(
            text_x,
            y_center + 14,
            text=self._job_filament_label(job),
            anchor="w",
            font=("Segoe UI", 8),
            fill="black",
        )

    def _draw_job_half_hour_dots(
        self, job_start: int, job_end: int, bar_bottom: int, scale: float
    ) -> None:
        """Mark every 0.5 h of the job block along the bottom edge of the bar."""
        half_hour = 30
        # Skip when zoomed out so dots don't smear into a solid line.
        if scale * half_hour < 4.0:
            return
        view_end = self.view_start + self.view_window
        # Interior marks only: start+30, start+60, ... while strictly before end.
        t = job_start + half_hour
        r = 1.5
        y = bar_bottom - 3
        while t < job_end:
            if self.view_start <= t <= view_end:
                x = self._x_for_minute(t, scale)
                self.canvas.create_oval(
                    x - r, y - r, x + r, y + r, fill="#222222", outline=""
                )
            t += half_hour

    def _draw_scrap_bar(self, job, y_center: int, scale: float) -> None:
        cfg = self.config
        job_start = int(job.scrap_start_time)
        job_end = int(job.scrap_unload_end)
        view_end = self.view_start + self.view_window
        if job_end <= self.view_start or job_start >= view_end:
            return
        start = max(job_start, self.view_start)
        end = min(job_end, view_end)
        x0 = self._x_for_minute(start, scale)
        x1 = self._x_for_minute(end, scale)
        y0 = y_center - cfg.bar_height // 2
        y1 = y_center + cfg.bar_height // 2
        self.canvas.create_rectangle(x0, y0, x1, y1, fill="#b71c1c", outline="#4a0000", stipple="gray50")
        self.canvas.create_text(
            x0 + 4,
            y_center,
            text=f"{job.id} fail",
            anchor="w",
            font=("Segoe UI", 8, "bold"),
            fill="white",
        )

    def _color_for_job(self, job) -> str:
        if str(job.id) in self.failed_job_ids or is_failed_job(job):
            return "#e53935"  # failed reprint shown in red
        if is_on_site_downgraded_to_normal(job):
            return "#ff9800"  # orange for ON_SITE jobs downgraded to NORMAL
        user_type = job.user_type
        if user_type == UserType.VIP:
            return "#d4af37"  # gold
        if user_type == UserType.ON_SITE:
            return "#4a90e2"  # blue
        return "#3cb371"  # green for normal

    def _job_filament_label(self, job) -> str:
        type_text = job.filament_type.value
        color_text = job.filament_color.value
        type_label = "A" if str(type_text).lower() == "any" else str(type_text)
        color_label = "A" if str(color_text).lower() == "any" else str(color_text)
        return f"{type_label}\n{color_label}"

    def _max_end_minutes(self) -> int:
        max_end = 0
        for job in self.jobs_current:
            if job.end_time is not None:
                max_end = max(max_end, int(job.end_time))
            if job.scrap_unload_end is not None:
                max_end = max(max_end, int(job.scrap_unload_end))
        return max_end

    def _ensure_time_axis_covers_jobs(self) -> None:
        """
        Keep the chart time axis large enough for the latest scheduled end,
        and auto-pan right only when a newly extended tail appears.
        """
        max_end = self._max_end_minutes()
        required_total = max(self.config.week_minutes, int(max_end) + 24 * 60)
        if required_total > self.config.week_minutes:
            self.config.week_minutes = required_total
            self.max_view_window = max(self.max_view_window, required_total)

        if self.view_window > self.max_view_window:
            self.view_window = self.max_view_window

        current_view_end = self.view_start + self.view_window
        tail_grew = max_end > self._last_max_end_seen
        if tail_grew and max_end > current_view_end:
            # Keep one day of right padding when jumping to the tail.
            desired_start = int(max_end - self.view_window + 24 * 60)
            max_start = max(0, self.config.week_minutes - self.view_window)
            self.view_start = max(0, min(desired_start, max_start))
        else:
            max_start = max(0, self.config.week_minutes - self.view_window)
            self.view_start = max(0, min(self.view_start, max_start))
        self._last_max_end_seen = max_end

    def on_resize(self, event: tk.Event) -> None:
        if event.width <= 0 or event.height <= 0:
            return
        self.canvas_width = max(self.config.min_width, int(event.width))
        self.canvas_height = max(self.config.min_height, int(event.height))
        self.draw_chart()

    def on_mouse_wheel(self, event: tk.Event) -> None:
        if event.delta == 0:
            return
        ctrl_down = bool(event.state & 0x0004)
        if ctrl_down:
            self._zoom(event)
        else:
            self._pan(event)

    def _zoom(self, event: tk.Event) -> None:
        direction = 1 if event.delta > 0 else -1
        factor = 0.8 if direction > 0 else 1.25
        new_window = int(self.view_window * factor)
        new_window = max(self.min_view_window, min(new_window, self.max_view_window))
        if new_window == self.view_window:
            return

        scale = self._scale()
        cursor_min = self.view_start + max(0, event.x - self.config.left_pad) / scale
        cursor_min = max(0, min(cursor_min, self.config.week_minutes))
        ratio = (cursor_min - self.view_start) / float(self.view_window)
        new_start = int(cursor_min - ratio * new_window)
        new_start = max(0, min(new_start, self.config.week_minutes - new_window))
        self.view_start = new_start
        self.view_window = new_window
        self.draw_chart()

    def _pan(self, event: tk.Event) -> None:
        direction = 1 if event.delta > 0 else -1
        step = max(30, int(self.view_window * 0.05))
        new_start = self.view_start - direction * step
        new_start = max(0, min(new_start, self.config.week_minutes - self.view_window))
        if new_start != self.view_start:
            self.view_start = new_start
            self.draw_chart()

    def on_hscroll(self, *args: str) -> None:
        if self.view_window >= self.config.week_minutes:
            return
        if not args:
            return
        if args[0] == "moveto" and len(args) > 1:
            frac = float(args[1])
            max_start = self.config.week_minutes - self.view_window
            self.view_start = int(round(frac * max_start))
        elif args[0] == "scroll" and len(args) > 2:
            step_units = int(args[1])
            unit_kind = args[2]
            if unit_kind == "pages":
                step = int(self.view_window * 0.8)
            else:
                step = max(30, int(self.view_window * 0.05))
            self.view_start += step_units * step
        self.view_start = max(0, min(self.view_start, self.config.week_minutes - self.view_window))
        self.draw_chart()

    def _update_scrollbar(self) -> None:
        total = float(self.config.week_minutes)
        first = self.view_start / total
        last = (self.view_start + self.view_window) / total
        self.h_scroll.set(first, min(1.0, last))

    def _update_navigation_buttons(self) -> None:
        if self.next_index >= len(self.jobs_all):
            self.button.configure(state=tk.DISABLED)
            self.add10_button.configure(state=tk.DISABLED)
            self.all_button.configure(state=tk.DISABLED)
        else:
            self.button.configure(state=tk.NORMAL)
            self.add10_button.configure(state=tk.NORMAL)
            self.all_button.configure(state=tk.NORMAL)
        if self.jobs_current:
            self.back_button.configure(state=tk.NORMAL)
            self.fail_button.configure(state=tk.NORMAL)
        else:
            self.back_button.configure(state=tk.DISABLED)
            self.fail_button.configure(state=tk.DISABLED)

    def _update_metrics_summary(self) -> None:
        if not self.jobs_current:
            self.metrics_var.set(
                "Metrics\n"
                f"{self.last_solver_info}\n"
                f"{self._format_objective_weights()}\n"
                "Arrived: 0 | Scheduled: 0 | Pending: 0\n"
                "In progress: 0 | Queued: 0 | Finished: 0\n"
                "Late: n/a | Utilization mean: n/a"
            )
            return

        now_min = self.sim_now_minutes
        now_dt = self.epoch + timedelta(minutes=now_min)
        arrived = len(self.jobs_current)
        timed_jobs = [
            j
            for j in self.jobs_current
            if j.status in (JobStatus.SCHEDULED, JobStatus.COMPLETED)
            and j.start_time is not None
            and j.end_time is not None
            and j.assigned_printer
        ]
        scheduled = [j for j in timed_jobs if j.status == JobStatus.SCHEDULED]
        pending = [
            j
            for j in self.jobs_current
            if j.status == JobStatus.PENDING
            or (j not in timed_jobs and j.status != JobStatus.COMPLETED)
        ]
        in_progress = sum(1 for j in scheduled if int(j.start_time) <= now_min < int(j.end_time))
        finished = sum(
            1
            for j in timed_jobs
            if j.status == JobStatus.COMPLETED or int(j.end_time) <= now_min
        )
        queued = sum(1 for j in scheduled if int(j.start_time) > now_min)
        pending_overdue = sum(
            1 for j in pending if effective_due_datetime(j, self.printers) <= now_dt
        )
        per_type_lines = self._per_type_deadline_lines(scheduled)

        kpis = compute_schedule_kpis(self.jobs_current, self.printers, self.epoch)
        late_text = "n/a"
        wait_text = "n/a"
        util_text = "n/a"
        if kpis.n_scheduled > 0:
            late_text = (
                f"{kpis.pct_jobs_late:.1f}% | max tardiness {kpis.max_tardiness_min} min | "
                f"weighted {kpis.sum_weighted_tardiness:.0f}"
            )
            p90_wait_h = kpis.p90_wait_submit_to_print_start_h
            wait_text = (
                f"mean {kpis.mean_wait_submit_to_print_start_h:.2f}h | "
                f"P90 {p90_wait_h:.2f}h"
                if not math.isnan(p90_wait_h)
                else "n/a"
            )
            util_text = (
                f"{kpis.mean_printer_utilization:.1%} "
                f"(min {kpis.min_printer_utilization:.1%}, max {kpis.max_printer_utilization:.1%})"
            )

        self.metrics_var.set(
            "Metrics\n"
            f"{self.last_solver_info}\n"
            f"{self._format_objective_weights()}\n"
            f"Arrived: {arrived} | Scheduled: {len(scheduled)} | Pending: {len(pending)} "
            f"(overdue: {pending_overdue}) | Failed: {len(self.failed_job_ids)}\n"
            f"In progress: {in_progress} | Queued: {queued} | Finished: {finished} | "
            f"Now: {now_dt.strftime('%m-%d %H:%M')}\n"
            f"Wait to start: {wait_text}\n"
            f"Arm extra wait: {total_arm_wait_minutes(self.jobs_current)} min\n"
            f"Late jobs: {late_text}\n"
            f"Utilization mean: {util_text}\n"
            "Per type deadline timing (scheduled jobs):\n"
            + "\n".join(per_type_lines)
        )

    def _solver_max_time_seconds(self) -> float:
        """Parse the UI solver time-limit field; fall back to the module default."""
        raw = getattr(self, "solver_max_time_var", None)
        text = raw.get().strip() if raw is not None else ""
        try:
            value = float(text)
        except (TypeError, ValueError):
            return float(CP_SOLVER_MAX_TIME_SECONDS)
        if value <= 0:
            return float(CP_SOLVER_MAX_TIME_SECONDS)
        return value

    def _format_solver_info(self, stats) -> str:
        total_s = stats.seconds_build + stats.seconds_solve
        objective = f"{stats.objective:.0f}" if stats.objective is not None else "n/a"
        bound = (
            f"{stats.best_objective_bound:.0f}"
            if stats.best_objective_bound is not None
            else "n/a"
        )
        return (
            f"Solver: {stats.status_name} | "
            f"build {stats.seconds_build * 1000:.0f}ms | "
            f"solve {stats.seconds_solve * 1000:.0f}ms | "
            f"total {total_s * 1000:.0f}ms | "
            f"objective {objective} | bound {bound}"
        )

    def _format_objective_weights(self) -> str:
        priority_weights = ", ".join(
            f"{user_type.value}={weight}" for user_type, weight in TARDINESS_WEIGHT.items()
        )
        makespan_scale = "x active jobs" if MAKESPAN_SCALE_WITH_NUM_JOBS else "x1"
        return (
            "Objective weights:\n"
            f"  User priority: {priority_weights}\n"
            f"  Late job count: {LATE_JOB_OBJECTIVE_WEIGHT} | "
            f"late minutes: {WEIGHTED_TARDINESS_OBJECTIVE_WEIGHT} | "
            f"worst late job: {MAX_TARDINESS_OBJECTIVE_WEIGHT}\n"
            f"  Tie-breakers: sum completion={SUM_COMPLETION_OBJECTIVE_WEIGHT} | "
            f"makespan={MAKESPAN_OBJECTIVE_WEIGHT} ({makespan_scale}) | "
            f"failed ASAP={FAILED_ASAP_OBJECTIVE_WEIGHT} | "
            f"on-site ASAP={ON_SITE_ASAP_OBJECTIVE_WEIGHT} | "
            f"robot wait={ROBOT_WAIT_OBJECTIVE_WEIGHT} | "
            f"machine last end={PER_MACHINE_LAST_END_WEIGHT} | "
            f"same-material balance={BALANCE_SAME_MATERIAL_LOAD_WEIGHT}"
        )

    def _job_group_name(self, job) -> str:
        if str(job.id) in self.failed_job_ids or is_failed_job(job):
            return "Failed"
        # Use effective user_type so ON_SITE→NORMAL downgrades count as Normal.
        ut = job.user_type
        if ut == UserType.FAILED:
            return "Failed"
        if ut == UserType.ON_SITE:
            return "On-site"
        if ut == UserType.VIP:
            return "VIP"
        return "Normal"

    def _per_type_deadline_lines(self, scheduled_jobs: List) -> List[str]:
        order = ["Failed", "On-site", "VIP", "Normal"]
        stats: Dict[str, Dict[str, List[float] | int]] = {
            name: {"early": [], "late": [], "on_time": 0, "scheduled": 0} for name in order
        }
        for job in scheduled_jobs:
            if job.end_time is None:
                continue
            group = self._job_group_name(job)
            rec = stats[group]
            rec["scheduled"] = int(rec["scheduled"]) + 1
            due_dt = effective_due_datetime(job, self.printers)
            finish_dt = self.epoch + timedelta(minutes=int(job.end_time))
            delta_min = (due_dt - finish_dt).total_seconds() / 60.0
            if delta_min > 0:
                rec["early"].append(delta_min)
            elif delta_min < 0:
                rec["late"].append(abs(delta_min))
            else:
                rec["on_time"] = int(rec["on_time"]) + 1

        lines: List[str] = []
        for name in order:
            rec = stats[name]
            sched = int(rec["scheduled"])
            early_vals = rec["early"]
            late_vals = rec["late"]
            early_avg = self._format_duration_triplet(
                (sum(early_vals) / len(early_vals)) if early_vals else None
            )
            late_avg = self._format_duration_triplet(
                (sum(late_vals) / len(late_vals)) if late_vals else None
            )
            lines.append(
                f"  {name}: scheduled={sched} | avg early={early_avg} | "
                f"avg late={late_avg} | early n={len(early_vals)} | late n={len(late_vals)} | "
                f"on-time n={int(rec['on_time'])}"
            )
        return lines

    def _format_duration_as_hours(self, minutes: int) -> str:
        """Human-readable print duration on job bars (e.g. ``2 h``, ``1.5 h``)."""
        h = minutes / 60.0
        return f"{h:g} h"

    def _format_duration_triplet(self, minutes: Optional[float]) -> str:
        if minutes is None:
            return "n/a"
        hours = minutes / 60.0
        days = hours / 24.0
        return f"{minutes:.1f}m ({hours:.2f}h, {days:.2f}d)"

    def _axis_step(self) -> int:
        return 8 * 60

    def _scale(self) -> float:
        return (self.canvas_width - self.config.left_pad - 40) / float(self.view_window)

    def _x_for_minute(self, minute_index: int, scale: float) -> float:
        return self.config.left_pad + (minute_index - self.view_start) * scale

    def _minute_index(self, dt: datetime) -> int:
        return int((dt - self.epoch).total_seconds() // 60)

    def _next_on_site_submission_time(self, dt: datetime) -> datetime:
        """Next timestamp where ON_SITE submission is allowed (Mon-Fri, 08:00-17:00)."""
        current = dt.replace(second=0, microsecond=0)
        if is_on_site_upload_allowed(current):
            return current

        while True:
            if current.weekday() >= 5:
                current = datetime.combine(current.date() + timedelta(days=1), time(8, 0))
                continue
            minute_of_day = current.hour * 60 + current.minute
            if minute_of_day < 8 * 60:
                return current.replace(hour=8, minute=0, second=0, microsecond=0)
            if minute_of_day >= 17 * 60:
                current = datetime.combine(current.date() + timedelta(days=1), time(8, 0))
                continue
            return current

    def _build_locked_intervals(
        self, now_minutes: int, exclude_job_id: Optional[str] = None
    ) -> Dict[str, Tuple[str, int, int]]:
        locked: Dict[str, Tuple[str, int, int]] = {}
        for job in self.jobs_current:
            if job.status == JobStatus.COMPLETED:
                continue
            if exclude_job_id is not None and job.id == exclude_job_id:
                continue
            if job.assigned_printer is None or job.start_time is None or job.end_time is None:
                continue
            # Only currently running jobs must stay fixed in the next solve.
            if int(job.start_time) < now_minutes < int(job.end_time):
                locked[job.id] = (
                    str(job.assigned_printer),
                    int(job.start_time),
                    int(job.end_time),
                )
        return locked

    def _reset_future_jobs(self, now_minutes: int) -> None:
        for job in self.jobs_current:
            if job.status == JobStatus.COMPLETED:
                continue
            if job.start_time is None or int(job.start_time) >= now_minutes:
                job.assigned_printer = None
                job.start_time = None
                job.print_end_time = None
                job.unload_start_time = None
                job.end_time = None
                job.status = JobStatus.PENDING

    def _mark_completed_jobs(self, now_minutes: int) -> None:
        for job in self.jobs_current:
            if job.end_time is not None and int(job.end_time) <= now_minutes:
                job.status = JobStatus.COMPLETED

"""UI for comparing CP-SAT, FIFO, and EDF across deadline policies."""


import math
import time as time_module
import tkinter as tk
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from ortools_scheduler.new_cp_solver import (
    compute_due_minutes,
    compute_schedule_kpis,
    effective_due_datetime,
    is_job_compatible,
    is_on_site_downgraded_to_normal,
    is_on_site_upload_allowed,
    solve_and_export,
    tardiness_weight,
)
from ortools_scheduler.new_data_setup import (
    COMPARISON_POLICIES,
    DeadlinePolicy,
    FIXED_POLICY,
    RANDOM_POLICY,
    apply_policy_deadlines,
    comparison_algorithms_for_policy,
    deadline_floor_context,
    estimate_earliest_possible_at_workload,
    policy_uses_earliest_correction,
    requested_deadline_for_policy,
)
from ortools_scheduler.new_data_setup_max_late import (
    apply_policy_deadlines as apply_policy_deadlines_max_late,
    deadline_floor_context as deadline_floor_context_max_late,
    estimate_earliest_possible_at as estimate_earliest_possible_at_max_late,
)
from ortools_scheduler.new_cp_solver_max_late import solve_and_export as solve_and_export_max_late
from ortools_scheduler.new_cp_solver import Job, JobStatus, Printer, PrinterStatus, UserType

COMPARISON_ALGORITHMS = ("FIFO", "EDF", "CP-SAT", "CP-SAT Max Late")


@dataclass
class PolicyRunResult:
    policy: DeadlinePolicy
    jobs: List[Job]
    status: str
    total_ms: float
    scheduled: str
    avg_due_h: Optional[float]
    late_pct: Optional[float]
    max_late_min: Optional[int]
    weighted_late: Optional[float]
    mean_wait_h: Optional[float]
    p90_wait_h: Optional[float]
    turnaround_h: Optional[float]
    makespan_h: Optional[float]
    utilization: Optional[float]
    arm_wait_min: Optional[int] = None
    error: Optional[str] = None
    cp_earliest_by_id: Optional[Dict[str, datetime]] = None
    solver_objective: Optional[float] = None


@dataclass(frozen=True)
class ScheduleRunSpec:
    key: str
    label: str
    algorithm: str
    policy: DeadlinePolicy


class DeadlinePolicyComparisonApp(ScheduleChartApp):
    """Compare scheduling algorithms grouped by deadline policy."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        printers: List[Printer],
        jobs_all: List[Job],
        epoch: Optional[datetime] = None,
    ) -> None:
        self.base_jobs_current: List[Job] = []
        
        # Policy selection vars
        self.policy_vars: Dict[str, tk.BooleanVar] = {}
        for policy in COMPARISON_POLICIES:
            self.policy_vars[policy.name] = tk.BooleanVar(value=True)
            self.policy_vars[policy.name].trace_add("write", lambda *args: self.on_policy_toggle())

        self.run_specs: List[ScheduleRunSpec] = self._build_run_specs()
        self.run_jobs_current: Dict[str, List[Job]] = {spec.key: [] for spec in self.run_specs}
        self.run_results: Dict[str, PolicyRunResult] = {}
        self.custom_deadline_job_ids: Set[str] = set()
        self.custom_on_site_downgraded_ids: Set[str] = set()
        # Per-policy cache: committed jobs keep their earliest; only new arrivals are queried.
        self.cp_earliest_by_policy: Dict[str, Dict[str, datetime]] = {}
        # Per-run debug trace for ON_SITE -> NORMAL decisions:
        # job_id -> (heuristic earliest, CP earliest) from the initial ON_SITE test.
        self.on_site_initial_earliest_by_run: Dict[
            str, Dict[str, Tuple[Optional[datetime], Optional[datetime]]]
        ] = {}
        self._pending_earliest_job_id: Optional[str] = None
        self.job_type_stats_window: Optional[tk.Toplevel] = None
        self.job_type_stats_text: Optional[tk.Text] = None
        self.selected_run_key = self.run_specs[0].key if self.run_specs else ""
        self.run_var: Optional[tk.StringVar] = None
        self._run_key_by_label: Dict[str, str] = {spec.label: spec.key for spec in self.run_specs}
        self._run_label_by_key: Dict[str, str] = {spec.key: spec.label for spec in self.run_specs}
        super().__init__(
            root,
            num_jobs=len(jobs_all),
            seed=0,
            printers=printers,
            jobs_all=jobs_all,
            epoch=epoch,
        )

        self.root.title("Deadline Policy + Algorithm Comparison")
        
        # Policy filter controls
        policy_frame = tk.Frame(root)
        policy_frame.pack(fill="x", padx=8, pady=(0, 4), before=self.metrics_label)
        tk.Label(policy_frame, text="Policies to compute:", font=("Segoe UI", 9, "bold")).pack(side="left", padx=(0, 8))
        for policy in COMPARISON_POLICIES:
            tk.Checkbutton(
                policy_frame, 
                text=policy.name.title(), 
                variable=self.policy_vars[policy.name]
            ).pack(side="left", padx=4)

        selector = tk.Frame(root)
        selector.pack(fill="x", padx=8, pady=(0, 8), before=self.metrics_label)

        tk.Label(selector, text="Shown schedule:").pack(side="left")
        selected_label = self._run_label_by_key.get(self.selected_run_key, "")
        self.run_var = tk.StringVar(value=selected_label)
        self.run_menu = tk.OptionMenu(
            selector,
            self.run_var,
            *(spec.label for spec in self.run_specs) if self.run_specs else [""],
            command=self.on_run_selected,
        )
        self.run_menu.pack(side="left", padx=(6, 12))
        tk.Button(
            selector,
            text="Job type stats",
            command=self.open_job_type_stats_window,
        ).pack(side="left", padx=(0, 12))
        tk.Label(
            selector,
            text="All rows use the same arrived jobs; compare CP-SAT, CP-SAT Max Late, FIFO, and EDF.",
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        self._setup_metrics_and_jobs_panel()
        self._update_metrics_summary()

    def on_policy_toggle(self) -> None:
        """Triggered when a policy checkbox is clicked."""
        self.run_specs = self._build_run_specs()
        
        # Ensure selected_run_key is still valid
        if self.selected_run_key not in (s.key for s in self.run_specs):
            self.selected_run_key = self.run_specs[0].key if self.run_specs else ""
            
        # Update run_jobs_current for any new specs
        for spec in self.run_specs:
            if spec.key not in self.run_jobs_current:
                # Initialize with current jobs (deep copies)
                self.run_jobs_current[spec.key] = [self._fresh_job_copy(j) for j in self.base_jobs_current]
        
        # Re-populate dropdown
        if self.run_var is not None:
            self._run_key_by_label = {spec.label: spec.key for spec in self.run_specs}
            self._run_label_by_key = {spec.key: spec.label for spec in self.run_specs}
            
            menu = self.run_menu["menu"]
            menu.delete(0, "end")
            for spec in self.run_specs:
                menu.add_command(label=spec.label, command=lambda l=spec.label: self.run_var.set(l) or self.on_run_selected(l))
            
            new_label = self._run_label_by_key.get(self.selected_run_key, "")
            self.run_var.set(new_label)

        self.reschedule_current()

    def _setup_metrics_and_jobs_panel(self) -> None:
        self.metrics_label.pack_forget()
        panel = tk.Frame(self.root)
        panel.pack(fill="both", expand=True, padx=8, pady=(0, 8), before=self.canvas_frame)

        self.metrics_label = tk.Label(
            panel,
            textvariable=self.metrics_var,
            justify="left",
            anchor="w",
            font=("Consolas", 9),
        )
        self.metrics_label.pack(side="left", anchor="nw", fill="y")

        table_frame = tk.Frame(panel)
        table_frame.pack(side="right", fill="both", expand=True, padx=(12, 0))
        tk.Label(
            table_frame,
            text="Jobs (selected run schedule)",
            anchor="w",
            font=("Consolas", 9, "bold"),
        ).pack(fill="x")

        text_wrap = tk.Frame(table_frame)
        text_wrap.pack(fill="both", expand=True)

        scrollbar = tk.Scrollbar(text_wrap, orient="vertical")
        self.jobs_table_text = tk.Text(
            text_wrap,
            wrap="none",
            height=12,
            font=("Consolas", 8),
            yscrollcommand=scrollbar.set,
        )
        scrollbar.config(command=self.jobs_table_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.jobs_table_text.pack(side="left", fill="both", expand=True)
        self.jobs_table_text.config(state=tk.DISABLED)
        self.jobs_table_id_text = None
        self.jobs_table_data_text = None

    def _build_run_specs(self) -> List[ScheduleRunSpec]:
        runs: List[ScheduleRunSpec] = []
        for policy in COMPARISON_POLICIES:
            # Check if this policy is selected in the UI
            if hasattr(self, "policy_vars") and not self.policy_vars.get(policy.name).get():
                continue

            for algorithm in comparison_algorithms_for_policy(policy, COMPARISON_ALGORITHMS):
                key = f"{policy.name}|{algorithm}"
                label = f"{policy.name} | {algorithm}"
                runs.append(ScheduleRunSpec(key=key, label=label, algorithm=algorithm, policy=policy))
        return runs

    @staticmethod
    def _is_cp_sat_algorithm(algorithm: str) -> bool:
        return algorithm in ("CP-SAT", "CP-SAT Max Late")

    @staticmethod
    def _uses_max_late_cp(algorithm: str) -> bool:
        return algorithm == "CP-SAT Max Late"

    def _cp_earliest_cache_key(self, spec: ScheduleRunSpec) -> str:
        if self._uses_max_late_cp(spec.algorithm):
            return spec.key
        return spec.policy.name

    def _estimate_earliest_possible_at(
        self,
        temp_job: Job,
        prior_jobs: List[Job],
        *,
        locked_intervals: Dict[str, Tuple[str, int, int]],
        now_minutes: int,
    ) -> Optional[datetime]:
        spec = self._selected_run_spec()
        if spec is not None and self._uses_max_late_cp(spec.algorithm):
            return estimate_earliest_possible_at_max_late(
                temp_job,
                prior_jobs,
                self.printers,
                epoch=self.epoch,
                locked_intervals=locked_intervals,
                now_minutes=now_minutes,
            )
        return super()._estimate_earliest_possible_at(
            temp_job,
            prior_jobs,
            locked_intervals=locked_intervals,
            now_minutes=now_minutes,
        )

    def on_run_selected(self, selected_label: str) -> None:
        selected_key = self._run_key_by_label.get(selected_label)
        if selected_key is None:
            return
        self.selected_run_key = selected_key
        result = self.run_results.get(selected_key)
        self.jobs_current = result.jobs if result and result.error is None else []
        self._expand_time_axis_for_visible_run()
        self._update_metrics_summary()
        self.draw_chart()

    def on_add_job(self) -> None:
        if self.next_index >= len(self.jobs_all):
            self.button.configure(state=tk.DISABLED)
            self.add10_button.configure(state=tk.DISABLED)
            self.all_button.configure(state=tk.DISABLED)
            return
        next_job = self.jobs_all[self.next_index]
        self.base_jobs_current.append(next_job)
        for spec in self.run_specs:
            self.run_jobs_current[spec.key].append(self._fresh_job_copy(next_job))
        self.next_index += 1
        self.sim_now_minutes = self._minute_index(next_job.created_at)
        self._pending_earliest_job_id = str(next_job.id)
        self.reschedule_current()
        self._pending_earliest_job_id = None

    def on_add_10_jobs(self) -> None:
        start = perf_counter()
        added = 0
        for _ in range(10):
            if self.next_index >= len(self.jobs_all):
                break
            self.on_add_job()
            added += 1
        elapsed = perf_counter() - start
        messagebox.showinfo(
            "Add +10 complete",
            f"Added {added} job(s) in {elapsed:.3f} seconds.",
        )

    def on_add_all_jobs(self) -> None:
        start = perf_counter()
        added = 0
        while self.next_index < len(self.jobs_all):
            self.on_add_job()
            added += 1
        elapsed = perf_counter() - start
        messagebox.showinfo(
            "Add all complete",
            f"Added {added} job(s) in {elapsed:.3f} seconds.",
        )

    def on_back_job(self) -> None:
        if not self.base_jobs_current:
            return
        removed = self.base_jobs_current.pop()
        removed_id = str(removed.id)
        self.failed_job_ids.discard(removed_id)
        for cache in self.cp_earliest_by_policy.values():
            cache.pop(removed_id, None)
        for cache in self.on_site_initial_earliest_by_run.values():
            cache.pop(removed_id, None)
        for jobs in self.run_jobs_current.values():
            if jobs:
                jobs.pop()
        self.next_index = max(0, self.next_index - 1)

        if self.base_jobs_current:
            last_created = max(job.created_at for job in self.base_jobs_current)
            self.sim_now_minutes = self._minute_index(last_created)
            self._pending_earliest_job_id = None
            self.reschedule_current()
            return

        self.sim_now_minutes = 0
        self.failed_job_ids.clear()
        self.cp_earliest_by_policy.clear()
        self.on_site_initial_earliest_by_run.clear()
        self._pending_earliest_job_id = None
        self.run_results.clear()
        for jobs in self.run_jobs_current.values():
            jobs.clear()
        self.jobs_current = []
        self.last_solver_info = "Solver: not run yet"
        self._update_metrics_summary()
        self.draw_chart()
        self._update_navigation_buttons()

    def on_fail_job(self) -> None:
        if not self.base_jobs_current:
            return
        raw_id = self.fail_job_var.get().strip()
        if not raw_id:
            return
        visible = next((job for job in self.jobs_current if str(job.id) == raw_id), None)
        if visible is None:
            visible = next((job for job in self.base_jobs_current if str(job.id) == raw_id), None)
        if visible is None:
            return
        if not is_job_currently_printing(visible, self.sim_now_minutes):
            messagebox.showerror(
                "Fail job",
                f"Job {raw_id} is not currently printing. Only a running print can fail.",
            )
            return
        target = next((job for job in self.base_jobs_current if str(job.id) == raw_id), None)
        if target is None:
            return
        self._force_failed_job(target)
        for jobs in self.run_jobs_current.values():
            policy_target = next((job for job in jobs if str(job.id) == raw_id), None)
            if policy_target is not None:
                self._force_failed_job(policy_target)
        self.failed_job_ids.add(str(target.id))
        self.reschedule_current()

    def toggle_printer(self, printer_id: str) -> None:
        for printer in self.printers:
            if printer.id != printer_id:
                continue
            printer.status = (
                PrinterStatus.OFFLINE
                if printer.status == PrinterStatus.ONLINE
                else PrinterStatus.ONLINE
            )
            btn = self.printer_buttons.get(printer.id)
            if btn is not None:
                if printer.status == PrinterStatus.OFFLINE:
                    btn.configure(text=f"{printer.name}: offline", bg="#f3b0b0")
                else:
                    btn.configure(text=f"{printer.name}: online", bg="SystemButtonFace")
            break
        self.reschedule_current()

    def reschedule_current(self) -> None:
        if not self.base_jobs_current:
            self.run_results.clear()
            self.jobs_current = []
            self.last_solver_info = "Solver: not run yet"
            self._update_metrics_summary()
            self.draw_chart()
            self._update_navigation_buttons()
            return

        self.run_results.clear()
        for spec in self.run_specs:
            self.run_results[spec.key] = self._solve_run(spec)

        selected_key = self.selected_run_key
        selected = self.run_results.get(selected_key)
        if selected is None or selected.error is not None:
            selected_key = next(
                (spec.key for spec in self.run_specs if self.run_results[spec.key].error is None),
                None,
            )
            if selected_key is not None:
                selected = self.run_results[selected_key]
                self.selected_run_key = selected_key
                if self.run_var is not None:
                    self.run_var.set(self._run_label_by_key[selected_key])

        self.jobs_current = selected.jobs if selected is not None else []
        self._expand_time_axis_for_visible_run()
        successful = sum(1 for result in self.run_results.values() if result.error is None)
        self.last_solver_info = f"Runs solved: {successful}/{len(self.run_specs)}"
        self._update_metrics_summary()
        self.draw_chart()
        self._update_navigation_buttons()

    def _expand_time_axis_for_visible_run(self) -> None:
        self._ensure_time_axis_covers_jobs()

    def _solve_run(self, spec: ScheduleRunSpec) -> PolicyRunResult:
        jobs = self.run_jobs_current[spec.key]
        policy = spec.policy
        only_ids: Set[str] = set()
        if self._pending_earliest_job_id is not None:
            only_ids.add(self._pending_earliest_job_id)
        # Mark completed first; keep prior assignments so ON_SITE admission can see committed work.
        self._mark_completed_jobs_for(jobs, self.sim_now_minutes)
        # ON_SITE 90% day-shift admission is CP-SAT-only; FIFO/EDF keep jobs as submitted.
        if self._is_cp_sat_algorithm(spec.algorithm):
            self._apply_queue_aware_onsite_downgrades(
                jobs,
                run_key=spec.key,
                use_max_late=self._uses_max_late_cp(spec.algorithm),
                use_earliest_estimates=True,
                only_job_ids=only_ids,
            )
        self._reset_future_jobs_for(jobs, self.sim_now_minutes)

        cache_key = self._cp_earliest_cache_key(spec)
        known = self.cp_earliest_by_policy.setdefault(cache_key, {})
        # Only the newly submitted job may run earliest checks; others stay committed.
        locked_intervals = self._build_locked_intervals_for(jobs, self.sim_now_minutes)
        apply_fn = (
            apply_policy_deadlines_max_late
            if self._uses_max_late_cp(spec.algorithm)
            else apply_policy_deadlines
        )
        cp_earliest_by_id = apply_fn(
            jobs,
            self.printers,
            policy,
            epoch=self.epoch,
            known_cp_earliest_by_id=known,
            only_job_ids=only_ids,
            locked_intervals=locked_intervals,
            now_minutes=self.sim_now_minutes,
        )
        self.cp_earliest_by_policy[cache_key] = cp_earliest_by_id
        self._restore_custom_job_deadlines(jobs, policy)
        active = sum(1 for job in jobs if job.status != JobStatus.COMPLETED)
        if active == 0:
            return self._result_from_jobs(
                policy, jobs, "NO_ACTIVE", 0.0, cp_earliest_by_id=cp_earliest_by_id
            )

        try:
            if spec.algorithm == "CP-SAT":
                locked_intervals = self._build_locked_intervals_for(jobs, self.sim_now_minutes)
                with deadline_floor_context(policy):
                    downgraded_on_retry = False
                    try:
                        _, stats = solve_and_export(
                            self.printers,
                            jobs,
                            epoch=self.epoch,
                            now_minutes=self.sim_now_minutes,
                            locked_intervals=locked_intervals,
                            relax_time_window_constraints=False,
                            enforce_physical_due_floor=True,
                            max_time_seconds=self._solver_max_time_seconds(),
                        )
                    except RuntimeError as exc:
                        if "No feasible schedule found" not in str(exc):
                            raise
                        downgraded_on_retry = self._downgrade_new_onsite_job_after_infeasible(
                            jobs,
                            run_key=spec.key,
                            only_job_ids=only_ids,
                        )
                        if not downgraded_on_retry:
                            raise
                        self._reset_future_jobs_for(jobs, self.sim_now_minutes)
                        locked_intervals = self._build_locked_intervals_for(
                            jobs, self.sim_now_minutes
                        )
                        cp_earliest_by_id = apply_fn(
                            jobs,
                            self.printers,
                            policy,
                            epoch=self.epoch,
                            known_cp_earliest_by_id=known,
                            only_job_ids=only_ids,
                            locked_intervals=locked_intervals,
                            now_minutes=self.sim_now_minutes,
                        )
                        self.cp_earliest_by_policy[cache_key] = cp_earliest_by_id
                        self._restore_custom_job_deadlines(jobs, policy)
                        _, stats = solve_and_export(
                            self.printers,
                            jobs,
                            epoch=self.epoch,
                            now_minutes=self.sim_now_minutes,
                            locked_intervals=locked_intervals,
                            relax_time_window_constraints=False,
                            enforce_physical_due_floor=True,
                            max_time_seconds=self._solver_max_time_seconds(),
                        )
                    total_ms = (stats.seconds_build + stats.seconds_solve) * 1000.0
                    if stats.status_name == "INFEASIBLE" and not downgraded_on_retry:
                        downgraded = self._downgrade_new_onsite_job_after_infeasible(
                            jobs,
                            run_key=spec.key,
                            only_job_ids=only_ids,
                        )
                        if downgraded:
                            self._reset_future_jobs_for(jobs, self.sim_now_minutes)
                            locked_intervals = self._build_locked_intervals_for(
                                jobs, self.sim_now_minutes
                            )
                            cp_earliest_by_id = apply_fn(
                                jobs,
                                self.printers,
                                policy,
                                epoch=self.epoch,
                                known_cp_earliest_by_id=known,
                                only_job_ids=only_ids,
                                locked_intervals=locked_intervals,
                                now_minutes=self.sim_now_minutes,
                            )
                            self.cp_earliest_by_policy[cache_key] = cp_earliest_by_id
                            self._restore_custom_job_deadlines(jobs, policy)
                            _, retry_stats = solve_and_export(
                                self.printers,
                                jobs,
                                epoch=self.epoch,
                                now_minutes=self.sim_now_minutes,
                                locked_intervals=locked_intervals,
                                relax_time_window_constraints=False,
                                enforce_physical_due_floor=True,
                                max_time_seconds=self._solver_max_time_seconds(),
                            )
                            total_ms += (
                                retry_stats.seconds_build + retry_stats.seconds_solve
                            ) * 1000.0
                            stats = retry_stats
                    return self._result_from_jobs(
                        policy,
                        jobs,
                        stats.status_name,
                        total_ms,
                        cp_earliest_by_id=cp_earliest_by_id,
                        solver_objective=stats.objective,
                    )

            if spec.algorithm == "CP-SAT Max Late":
                locked_intervals = self._build_locked_intervals_for(jobs, self.sim_now_minutes)
                with deadline_floor_context_max_late(policy):
                    downgraded_on_retry = False
                    try:
                        _, stats = solve_and_export_max_late(
                            self.printers,
                            jobs,
                            epoch=self.epoch,
                            now_minutes=self.sim_now_minutes,
                            locked_intervals=locked_intervals,
                            relax_time_window_constraints=False,
                            enforce_physical_due_floor=True,
                            max_time_seconds=self._solver_max_time_seconds(),
                        )
                    except RuntimeError as exc:
                        if "No feasible schedule found" not in str(exc):
                            raise
                        downgraded_on_retry = self._downgrade_new_onsite_job_after_infeasible(
                            jobs,
                            run_key=spec.key,
                            only_job_ids=only_ids,
                        )
                        if not downgraded_on_retry:
                            raise
                        self._reset_future_jobs_for(jobs, self.sim_now_minutes)
                        locked_intervals = self._build_locked_intervals_for(
                            jobs, self.sim_now_minutes
                        )
                        cp_earliest_by_id = apply_fn(
                            jobs,
                            self.printers,
                            policy,
                            epoch=self.epoch,
                            known_cp_earliest_by_id=known,
                            only_job_ids=only_ids,
                            locked_intervals=locked_intervals,
                            now_minutes=self.sim_now_minutes,
                        )
                        self.cp_earliest_by_policy[cache_key] = cp_earliest_by_id
                        self._restore_custom_job_deadlines(jobs, policy)
                        _, stats = solve_and_export_max_late(
                            self.printers,
                            jobs,
                            epoch=self.epoch,
                            now_minutes=self.sim_now_minutes,
                            locked_intervals=locked_intervals,
                            relax_time_window_constraints=False,
                            enforce_physical_due_floor=True,
                            max_time_seconds=self._solver_max_time_seconds(),
                        )
                    total_ms = (stats.seconds_build + stats.seconds_solve) * 1000.0
                    if stats.status_name == "INFEASIBLE" and not downgraded_on_retry:
                        downgraded = self._downgrade_new_onsite_job_after_infeasible(
                            jobs,
                            run_key=spec.key,
                            only_job_ids=only_ids,
                        )
                        if downgraded:
                            self._reset_future_jobs_for(jobs, self.sim_now_minutes)
                            locked_intervals = self._build_locked_intervals_for(
                                jobs, self.sim_now_minutes
                            )
                            cp_earliest_by_id = apply_fn(
                                jobs,
                                self.printers,
                                policy,
                                epoch=self.epoch,
                                known_cp_earliest_by_id=known,
                                only_job_ids=only_ids,
                                locked_intervals=locked_intervals,
                                now_minutes=self.sim_now_minutes,
                            )
                            self.cp_earliest_by_policy[cache_key] = cp_earliest_by_id
                            self._restore_custom_job_deadlines(jobs, policy)
                            _, retry_stats = solve_and_export_max_late(
                                self.printers,
                                jobs,
                                epoch=self.epoch,
                                now_minutes=self.sim_now_minutes,
                                locked_intervals=locked_intervals,
                                relax_time_window_constraints=False,
                                enforce_physical_due_floor=True,
                                max_time_seconds=self._solver_max_time_seconds(),
                            )
                            total_ms += (
                                retry_stats.seconds_build + retry_stats.seconds_solve
                            ) * 1000.0
                            stats = retry_stats
                    return self._result_from_jobs(
                        policy,
                        jobs,
                        stats.status_name,
                        total_ms,
                        cp_earliest_by_id=cp_earliest_by_id,
                        solver_objective=stats.objective,
                    )

            start = time_module.perf_counter()
            with deadline_floor_context(policy):
                status = self._schedule_dispatch_rule(jobs, spec.algorithm, policy)
            total_ms = (time_module.perf_counter() - start) * 1000.0
            return self._result_from_jobs(
                policy, jobs, status, total_ms, cp_earliest_by_id=cp_earliest_by_id
            )
        except RuntimeError as exc:
            return PolicyRunResult(
                policy=policy,
                jobs=jobs,
                status="FAILED",
                total_ms=0.0,
                scheduled=f"0/{len(jobs)}",
                avg_due_h=None,
                late_pct=None,
                max_late_min=None,
                weighted_late=None,
                mean_wait_h=None,
                p90_wait_h=None,
                turnaround_h=None,
                makespan_h=None,
                utilization=None,
                arm_wait_min=None,
                error=str(exc),
                cp_earliest_by_id=cp_earliest_by_id,
                solver_objective=None,
            )

    def _schedule_dispatch_rule(self, jobs: List[Job], rule: str, policy: DeadlinePolicy) -> str:
        del policy
        return schedule_dispatch_rule(
            self.printers,
            jobs,
            rule,
            epoch=self.epoch,
            now_minutes=self.sim_now_minutes,
            prioritize_user_type=True,
        )

    def _dispatch_priority(self, rule: str, job: Job, policy: DeadlinePolicy) -> Tuple[int, int, str]:
        return dispatch_priority_key(
            rule,
            job,
            epoch=self.epoch,
            printers=self.printers,
            enforce_physical_due_floor=True,
            prioritize_user_type=True,
        )

    def _duration_on_printer(self, job: Job, printer: Printer) -> int:
        return int(job.print_time) + int(printer.removal_time)

    def _is_locked_running(self, job: Job) -> bool:
        if job.assigned_printer is None or job.start_time is None or job.end_time is None:
            return False
        return int(job.start_time) < self.sim_now_minutes < int(job.end_time)

    def _result_from_jobs(
        self,
        policy: DeadlinePolicy,
        jobs: List[Job],
        status: str,
        total_ms: float,
        *,
        cp_earliest_by_id: Optional[Dict[str, datetime]] = None,
        solver_objective: Optional[float] = None,
    ) -> PolicyRunResult:
        with deadline_floor_context(policy):
            kpis = compute_schedule_kpis(
                jobs,
                self.printers,
                self.epoch,
                enforce_physical_due_floor=True,
            )
            avg_due_h = self._mean_effective_deadline_hours(
                jobs,
                policy,
            )
            late_pct, max_late_min, weighted_late = self._late_metrics_with_feasible_floor(
                policy, jobs, cp_earliest_by_id=cp_earliest_by_id
            )
        return PolicyRunResult(
            policy=policy,
            jobs=jobs,
            status=status,
            total_ms=total_ms,
            scheduled=f"{kpis.n_scheduled}/{kpis.n_jobs_input}",
            avg_due_h=avg_due_h,
            late_pct=late_pct,
            max_late_min=max_late_min,
            weighted_late=weighted_late,
            mean_wait_h=kpis.mean_wait_submit_to_print_start_h,
            p90_wait_h=kpis.p90_wait_submit_to_print_start_h,
            turnaround_h=kpis.mean_wait_submit_to_completion_h,
            makespan_h=kpis.makespan_min / 60.0,
            utilization=kpis.mean_printer_utilization,
            arm_wait_min=total_arm_wait_minutes(jobs),
            cp_earliest_by_id=cp_earliest_by_id or {},
            solver_objective=solver_objective,
        )

    def _fresh_job_copy(self, job: Job) -> Job:
        return replace(
            job,
            status=JobStatus.PENDING,
            assigned_printer=None,
            start_time=None,
            print_end_time=None,
            unload_start_time=None,
            end_time=None,
        )

    def _register_custom_job_id(self, job_id: str) -> None:
        self.custom_deadline_job_ids.add(str(job_id))

    def _register_custom_on_site_downgrade(self, job_id: str) -> None:
        self.custom_on_site_downgraded_ids.add(str(job_id))

    def _apply_queue_aware_onsite_downgrades(
        self,
        jobs: List[Job],
        *,
        run_key: str,
        use_max_late: bool = False,
        use_earliest_estimates: bool = True,
        only_job_ids: Optional[Set[str]] = None,
    ) -> None:
        del use_max_late
        run_trace = self.on_site_initial_earliest_by_run.setdefault(run_key, {})
        arrived = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
        for job in arrived:
            jid = str(job.id)
            if is_failed_job(job):
                continue
            submitted_type = job.submitted_user_type or job.user_type
            if submitted_type != UserType.ON_SITE:
                continue
            if only_job_ids is not None and jid not in only_job_ids:
                # Keep previously committed ON_SITE/NORMAL state unchanged.
                continue

            # Recompute admission from the original submitted class (90% day-shift print,
            # delayed only by earlier ON_SITE jobs).
            job.user_type = UserType.ON_SITE
            run_trace.pop(jid, None)
            print_start_at = None
            heur_finish = None
            if use_earliest_estimates:
                estimate = estimate_schedule_workload_before_job(
                    job,
                    prior_on_site_jobs_for_admission(job, jobs),
                    self.printers,
                    epoch=self.epoch,
                    use_existing_schedule=True,
                    prioritize_user_type=True,
                )
                print_start_at = estimate.estimated_start_at
                heur_finish = estimate.estimated_finish_at
            if on_site_should_convert_to_normal(job, print_start_at=print_start_at):
                job.user_type = UserType.NORMAL
                run_trace[jid] = (heur_finish, None)

    def _downgrade_new_onsite_job_after_infeasible(
        self,
        jobs: List[Job],
        *,
        run_key: str,
        only_job_ids: Optional[Set[str]] = None,
    ) -> bool:
        # The submit-time day-shift window is hard only for the new ON_SITE job.
        # If locked work already ate that window, convert that walk-in to NORMAL.
        run_trace = self.on_site_initial_earliest_by_run.setdefault(run_key, {})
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
            run_trace.setdefault(jid, (None, None))
            converted = True
        return converted

    def _restore_custom_job_deadlines(self, jobs: List[Job], policy: DeadlinePolicy) -> None:
        if not self.custom_deadline_job_ids:
            return
        base_deadline_by_id = {str(job.id): job.deadline_at for job in self.base_jobs_current}
        earliest_due_by_id = dict(self.cp_earliest_by_policy.get(policy.name, {}))

        for job in jobs:
            jid = str(job.id)
            if jid not in self.custom_deadline_job_ids:
                continue

            if jid in self.custom_on_site_downgraded_ids or is_on_site_downgraded_to_normal(job):
                if policy == FIXED_POLICY:
                    job.deadline_at = job.created_at + timedelta(hours=48)
                    continue
                if policy == RANDOM_POLICY:
                    # Same random lead as NORMAL/VIP under random policy.
                    job.deadline_at = requested_deadline_for_policy(job, policy)
                    continue
                if policy_uses_earliest_correction(policy):
                    earliest_due = earliest_due_by_id.get(jid)
                    if earliest_due is not None:
                        job.deadline_at = earliest_due
                    continue

            base_due = base_deadline_by_id.get(jid)
            if base_due is not None:
                job.deadline_at = base_due

    def _force_failed_job(self, job: Job) -> None:
        now_dt = self.epoch + timedelta(minutes=self.sim_now_minutes)
        if is_job_currently_printing(job, self.sim_now_minutes):
            apply_print_failure(job, now_dt, self.sim_now_minutes)
            return
        if job.status == JobStatus.COMPLETED:
            return
        if job.submitted_user_type is None:
            job.submitted_user_type = job.user_type
        job.user_type = UserType.FAILED
        job.failed_at = now_dt
        if job.start_time is None or int(job.start_time) >= self.sim_now_minutes:
            job.assigned_printer = None
            job.start_time = None
            job.print_end_time = None
            job.unload_start_time = None
            job.end_time = None
            job.status = JobStatus.PENDING

    def _build_locked_intervals_for(
        self,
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
                locked[job.id] = (
                    str(job.assigned_printer),
                    int(job.start_time),
                    int(job.end_time),
                )
        return locked

    def _reset_future_jobs_for(self, jobs: List[Job], now_minutes: int) -> None:
        for job in jobs:
            if job.status == JobStatus.COMPLETED:
                continue
            if job.start_time is None or int(job.start_time) >= now_minutes:
                job.assigned_printer = None
                job.start_time = None
                job.print_end_time = None
                job.unload_start_time = None
                job.end_time = None
                job.status = JobStatus.PENDING

    def _mark_completed_jobs_for(self, jobs: List[Job], now_minutes: int) -> None:
        for job in jobs:
            if job.end_time is not None and int(job.end_time) <= now_minutes:
                job.status = JobStatus.COMPLETED

    def _mean_effective_deadline_hours(self, jobs: List[Job], policy: DeadlinePolicy) -> Optional[float]:
        if not jobs:
            return None
        due_hours = [
            (
                effective_due_datetime(
                    job,
                    self.printers,
                    enforce_physical_floor=True,
                )
                - job.created_at
            ).total_seconds()
            / 3600.0
            for job in jobs
        ]
        return sum(due_hours) / len(due_hours)

    def _late_metrics_with_feasible_floor(
        self,
        policy: DeadlinePolicy,
        jobs: List[Job],
        *,
        cp_earliest_by_id: Optional[Dict[str, datetime]] = None,
    ) -> Tuple[float, int, float]:
        """
        Count lateness only when completion exceeds a feasible due floor.

        Feasible due always includes print + removal (completion is end-of-block).
        Under random_system, also raise to cached CP earliest when available.
        """
        scheduled_jobs = [
            job
            for job in jobs
            if job.start_time is not None and job.end_time is not None and job.assigned_printer is not None
        ]
        if not scheduled_jobs:
            return 0.0, 0, 0.0

        enforce_system_correction = policy_uses_earliest_correction(policy)
        cached = cp_earliest_by_id or {}
        by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
        prior: List[Job] = []
        feasible_due_by_id: Dict[str, datetime] = {}
        for job in by_arrival:
            jid = str(job.id)
            if jid in cached:
                earliest = cached[jid]
            else:
                earliest = None
            base_due = effective_due_datetime(
                job,
                self.printers,
                enforce_physical_floor=True,
            )
            if enforce_system_correction and earliest is not None:
                feasible_due_by_id[jid] = max(base_due, earliest)
            else:
                feasible_due_by_id[jid] = base_due
            prior.append(job)

        late_count = 0
        max_tard = 0
        weighted_tard = 0.0
        for job in scheduled_jobs:
            due_dt = feasible_due_by_id[str(job.id)]
            finish_dt = self.epoch + timedelta(minutes=int(job.end_time))
            tard = int(max(0.0, (finish_dt - due_dt).total_seconds() / 60.0))
            if tard > 0:
                late_count += 1
            max_tard = max(max_tard, tard)
            weighted_tard += float(tardiness_weight(job) * tard)

        pct_late = (100.0 * late_count / len(scheduled_jobs)) if scheduled_jobs else 0.0
        return pct_late, max_tard, weighted_tard

    def _update_navigation_buttons(self) -> None:
        if self.next_index >= len(self.jobs_all):
            self.button.configure(state=tk.DISABLED)
            self.add10_button.configure(state=tk.DISABLED)
            self.all_button.configure(state=tk.DISABLED)
        else:
            self.button.configure(state=tk.NORMAL)
            self.add10_button.configure(state=tk.NORMAL)
            self.all_button.configure(state=tk.NORMAL)
        if self.base_jobs_current:
            self.back_button.configure(state=tk.NORMAL)
            self.fail_button.configure(state=tk.NORMAL)
        else:
            self.back_button.configure(state=tk.DISABLED)
            self.fail_button.configure(state=tk.DISABLED)

    def _update_metrics_summary(self) -> None:
        if not self.run_results:
            self.metrics_var.set(
                "Deadline Policy + Algorithm Comparison\n"
                "Arrived: 0 | Add jobs to compare CP-SAT, CP-SAT Max Late, FIFO, and EDF."
            )
            self._refresh_jobs_table()
            self._refresh_job_type_stats_window()
            return

        selected_spec = self._selected_run_spec()
        metrics_header = (
            f"{'Algorithm':<18} {'Status':<9} {'ms[ms]':>8} {'Sched[n/n]':>10} "
            f"{'AvgDue[h]':>10} {'Late[%]':>9} {'MaxLate[min]':>12} {'Weighted[w*min]':>16} "
            f"{'MeanW[h]':>10} {'P90W[h]':>10} {'Turn[h]':>10} {'Make[h]':>10} {'Util[%]':>9} {'ArmWait[min]':>13}"
        )
        rows = [
            "Deadline Policy + Algorithm Comparison",
            f"Selected chart: {selected_spec.label if selected_spec is not None else self.selected_run_key}",
            self._selected_policy_description(),
            "",
            metrics_header,
            "-" * len(metrics_header),
        ]
        for policy in COMPARISON_POLICIES:
            rows.append(f"[{policy.name}]")
            for algorithm in comparison_algorithms_for_policy(policy, COMPARISON_ALGORITHMS):
                spec = next(
                    (
                        run_spec
                        for run_spec in self.run_specs
                        if run_spec.policy == policy and run_spec.algorithm == algorithm
                    ),
                    None,
                )
                if spec is None:
                    continue
                result = self.run_results[spec.key]
                rows.append(self._format_result_row(spec, result))
            rows.append("")
        errors = [
            f"{spec.label}: {result.error}"
            for spec, result in ((spec, self.run_results[spec.key]) for spec in self.run_specs)
            if result.error is not None
        ]
        if errors:
            rows.extend(["", "Failed policy details:", *errors])
        self.metrics_var.set("\n".join(rows))
        self._refresh_jobs_table()
        self._refresh_job_type_stats_window()

    def open_job_type_stats_window(self) -> None:
        if self.job_type_stats_window is not None and self.job_type_stats_window.winfo_exists():
            self.job_type_stats_window.lift()
            self.job_type_stats_window.focus_force()
            self._refresh_job_type_stats_window()
            return

        window = tk.Toplevel(self.root)
        window.title("Job Type Stats")
        window.geometry("980x560")
        self.job_type_stats_window = window

        frame = tk.Frame(window)
        frame.pack(fill="both", expand=True, padx=8, pady=8)
        scrollbar = tk.Scrollbar(frame, orient="vertical")
        text = tk.Text(
            frame,
            wrap="word",
            font=("Consolas", 9),
            yscrollcommand=scrollbar.set,
        )
        scrollbar.config(command=text.yview)
        scrollbar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        text.config(state=tk.DISABLED)
        self.job_type_stats_text = text

        def _on_close() -> None:
            if self.job_type_stats_window is not None:
                self.job_type_stats_window.destroy()
            self.job_type_stats_window = None
            self.job_type_stats_text = None

        window.protocol("WM_DELETE_WINDOW", _on_close)
        self._refresh_job_type_stats_window()

    def _refresh_job_type_stats_window(self) -> None:
        if self.job_type_stats_window is None or not self.job_type_stats_window.winfo_exists():
            self.job_type_stats_window = None
            self.job_type_stats_text = None
            return
        if self.job_type_stats_text is None:
            return

        text = self.job_type_stats_text
        text.config(state=tk.NORMAL)
        text.delete("1.0", tk.END)

        selected_spec = self._selected_run_spec()
        run_label = selected_spec.label if selected_spec is not None else self.selected_run_key
        text.insert(tk.END, f"Per job-type timing stats | Selected run: {run_label}\n\n")

        if not self.base_jobs_current:
            text.insert(tk.END, "No arrived jobs yet.\n")
            text.config(state=tk.DISABLED)
            return

        stats_rows = self._job_type_stats_rows_for_selected_run()
        if not stats_rows:
            text.insert(tk.END, "No job data available for the selected run.\n")
            text.config(state=tk.DISABLED)
            return

        coverage_header = (
            f"{'Type':<10} {'Jobs':>5} {'Scheduled':>10} "
            f"{'Early':>7} {'Early %':>8} {'Late':>7} {'Late %':>8}"
        )
        text.insert(tk.END, "Coverage overview\n")
        text.insert(tk.END, coverage_header + "\n")
        text.insert(tk.END, "-" * len(coverage_header) + "\n")
        for row in stats_rows:
            text.insert(
                tk.END,
                f"{row['type']:<10} {row['jobs']:>5} {row['scheduled']:>10} "
                f"{row['early_jobs']:>7} {row['early_pct']:>8} "
                f"{row['late_jobs']:>7} {row['late_pct']:>8}\n",
            )
        text.insert(tk.END, "\nDetailed timing by type\n")
        text.insert(tk.END, "-" * 78 + "\n")
        for row in stats_rows:
            text.insert(tk.END, f"{row['type']}\n")
            text.insert(tk.END, f"  Avg early (early jobs only): {row['avg_early']}\n")
            text.insert(tk.END, f"  Avg late (late jobs only):   {row['avg_late']}\n")
            text.insert(tk.END, f"  Avg submit -> finish:        {row['avg_submit_to_finish']}\n")
            text.insert(tk.END, "\n")

        text.insert(
            tk.END,
            "\nNotes: Avg early/late are computed over early/late jobs only; submit→finish uses scheduled jobs only. "
            "Earliness and lateness use the same feasible due-floor rule as the comparison table.\n",
        )
        text.config(state=tk.DISABLED)

    def _job_type_stats_rows_for_selected_run(self) -> List[Dict[str, str | int]]:
        order = ["Failed", "On-site", "VIP", "Normal"]
        selected_result = self.run_results.get(self.selected_run_key)
        selected_jobs: List[Job] = selected_result.jobs if selected_result is not None else []
        selected_by_id = {str(job.id): job for job in selected_jobs}
        run_jobs = self.run_jobs_current.get(self.selected_run_key, [])
        run_job_by_id = {str(job.id): job for job in run_jobs}
        policy = self._selected_deadline_policy()
        enforce_system_correction = policy_uses_earliest_correction(policy)
        feasible_due_by_id = self._feasible_due_by_job_id_for_selected_run(
            selected_jobs,
            enforce_system_correction,
        )

        grouped: Dict[str, Dict[str, List[float] | int]] = {
            name: {
                "jobs": 0,
                "scheduled": 0,
                "early_jobs": 0,
                "late_jobs": 0,
                "early_minutes": [],
                "late_minutes": [],
                "submit_to_finish_minutes": [],
            }
            for name in order
        }

        arrival_order = sorted(self.base_jobs_current, key=lambda job: (job.created_at, str(job.id)))
        for base_job in arrival_order:
            jid = str(base_job.id)
            solved = selected_by_id.get(jid)
            job_in_run = run_job_by_id.get(jid, solved if solved is not None else base_job)
            if jid in self.failed_job_ids:
                group = "Failed"
            elif job_in_run.user_type == UserType.ON_SITE:
                group = "On-site"
            elif job_in_run.user_type == UserType.VIP:
                group = "VIP"
            else:
                group = "Normal"
            bucket = grouped[group]
            bucket["jobs"] = int(bucket["jobs"]) + 1

            if (
                solved is None
                or solved.start_time is None
                or solved.end_time is None
                or solved.assigned_printer is None
            ):
                continue

            bucket["scheduled"] = int(bucket["scheduled"]) + 1
            end_min = int(solved.end_time)
            submit_to_finish = float(end_min - self._minute_index(solved.created_at))
            bucket["submit_to_finish_minutes"].append(submit_to_finish)

            due_dt = effective_due_datetime(
                solved,
                self.printers,
                enforce_physical_floor=True,
            )
            due_dt = feasible_due_by_id.get(str(solved.id), due_dt)
            finish_dt = self.epoch + timedelta(minutes=end_min)
            # Keep the same late-job rule as the comparison summary row:
            # floor tardiness to whole minutes before classifying "late".
            slack_min = (due_dt - finish_dt).total_seconds() / 60.0
            late_min = int(max(0.0, -slack_min))
            if late_min > 0:
                bucket["late_jobs"] = int(bucket["late_jobs"]) + 1
                bucket["late_minutes"].append(float(late_min))
            elif slack_min > 0.5:
                # Mirror table "early" classification (ignore near-zero on-time noise).
                bucket["early_jobs"] = int(bucket["early_jobs"]) + 1
                bucket["early_minutes"].append(float(slack_min))

        rows: List[Dict[str, str | int]] = []
        for name in order:
            rec = grouped[name]
            jobs_count = int(rec["jobs"])
            scheduled_count = int(rec["scheduled"])
            early_jobs = int(rec["early_jobs"])
            late_jobs = int(rec["late_jobs"])
            early_pct = (100.0 * early_jobs / scheduled_count) if scheduled_count > 0 else float("nan")
            late_pct = (100.0 * late_jobs / scheduled_count) if scheduled_count > 0 else float("nan")
            rows.append(
                {
                    "type": name,
                    "jobs": jobs_count,
                    "scheduled": scheduled_count,
                    "early_jobs": early_jobs,
                    "early_pct": self._fmt_num(early_pct, 1) if scheduled_count > 0 else "n/a",
                    "late_jobs": late_jobs,
                    "late_pct": self._fmt_num(late_pct, 1) if scheduled_count > 0 else "n/a",
                    "avg_early": self._format_duration_triplet(
                        (sum(rec["early_minutes"]) / len(rec["early_minutes"]))
                        if rec["early_minutes"]
                        else None
                    ),
                    "avg_late": self._format_duration_triplet(
                        (sum(rec["late_minutes"]) / len(rec["late_minutes"]))
                        if rec["late_minutes"]
                        else None
                    ),
                    "avg_submit_to_finish": self._format_duration_triplet(
                        (sum(rec["submit_to_finish_minutes"]) / len(rec["submit_to_finish_minutes"]))
                        if rec["submit_to_finish_minutes"]
                        else None
                    ),
                }
            )
        return rows

    def _feasible_due_by_job_id_for_selected_run(
        self,
        jobs: List[Job],
        enforce_system_correction: bool,
    ) -> Dict[str, datetime]:
        cached: Dict[str, datetime] = {}
        selected_result = self.run_results.get(self.selected_run_key)
        if selected_result is not None and selected_result.cp_earliest_by_id:
            cached = selected_result.cp_earliest_by_id

        by_arrival = sorted(jobs, key=lambda job: (job.created_at, str(job.id)))
        prior: List[Job] = []
        feasible_due_by_id: Dict[str, datetime] = {}
        for job in by_arrival:
            jid = str(job.id)
            if jid in cached:
                earliest = cached[jid]
            else:
                earliest = None
            base_due = effective_due_datetime(
                job,
                self.printers,
                enforce_physical_floor=True,
            )
            if enforce_system_correction and earliest is not None:
                feasible_due_by_id[jid] = max(base_due, earliest)
            else:
                feasible_due_by_id[jid] = base_due
            prior.append(job)
        return feasible_due_by_id

    def _format_dt(self, dt: datetime) -> str:
        return dt.strftime("%d-%m %H:%M")

    def _format_delta(self, delta: timedelta) -> str:
        total_m = int(delta.total_seconds() // 60)
        if total_m < 0:
            return "-err-"
        d = total_m // (24 * 60)
        total_m %= (24 * 60)
        h = total_m // 60
        m = total_m % 60
        if d > 0:
            return f"{d}d{h:02d}h{m:02d}m"
        return f"{h}h{m:02d}m"

    def _refresh_jobs_table(self) -> None:
        if getattr(self, "jobs_table_text", None) is None:
            return

        self.jobs_table_text.config(state=tk.NORMAL)
        self.jobs_table_text.delete("1.0", tk.END)
        self.jobs_table_text.tag_config("bg_red", background="#ffcccc")
        self.jobs_table_text.tag_config("bg_green", background="#ccffcc")
        self.jobs_table_text.tag_config("bg_completed", background="#a8e6cf")
        self.jobs_table_text.tag_config("bg_running", background="#e6ccff")
        self.jobs_table_text.tag_config("bg_downgraded", background="#ffd59e")
        self.jobs_table_text.tag_config("bg_blue", background="#cce0ff")

        if not self.base_jobs_current:
            self.jobs_table_text.insert(tk.END, "No jobs arrived yet.\n")
            self.jobs_table_text.config(state=tk.DISABLED)
            return

        policy = self._selected_deadline_policy()
        selected_spec = self._selected_run_spec()
        result = self.run_results.get(self.selected_run_key)
        enforce_system_correction = policy_uses_earliest_correction(policy)
        scheduled_by_id: Dict[str, Job] = {}
        if result is not None and result.error is None:
            scheduled_by_id = {str(job.id): job for job in result.jobs}

        header = (
            f"{'Id':<5} {'Printer':<15} {'Type':<8} {'Print':<10} {'Submitted':<12} "
            f"{'Req. due':<22} {'Heur earliest':<22} {'CP earliest':<22} "
            f"{'Final due':<22} {'Finished':<22} {'Slack'}"
        )
        run_label = selected_spec.label if selected_spec is not None else self.selected_run_key
        final_obj = result.solver_objective if result is not None else None
        final_obj_str = f"{final_obj:.0f}" if final_obj is not None else "n/a"
        if not enforce_system_correction:
            cp_model_note = "Heur/CP earliest unused for this policy (deadlines unchanged)"
        elif selected_spec is not None and self._uses_max_late_cp(selected_spec.algorithm):
            cp_model_note = (
                "CP earliest + final = max-late CP-SAT "
                "(ON_SITE ASAP same-day start; w=5; VIP +12h / NORMAL +24h excess @ 20k)"
            )
        else:
            cp_model_note = (
                "ON_SITE ASAP same-day start (never next day shift); "
                "90% of print in remaining day shift at submit; evening overrun OK. "
                "FAILED waits until 17:00 if any ON_SITE that day"
            )
        self.jobs_table_text.insert(
            tk.END,
            f"Run: {run_label} | policy={policy.name} | "
            f"{cp_model_note} | "
            f"Final obj={final_obj_str}\n",
        )
        self.jobs_table_text.insert(tk.END, header + "\n")
        self.jobs_table_text.insert(tk.END, "-" * len(header) + "\n")

        arrival_order = sorted(self.base_jobs_current, key=lambda job: (job.created_at, str(job.id)))
        run_jobs = self.run_jobs_current.get(self.selected_run_key, [])
        run_job_by_id = {str(job.id): job for job in run_jobs}
        cached_cp_earliest = {}
        if enforce_system_correction and result is not None and result.cp_earliest_by_id:
            cached_cp_earliest = result.cp_earliest_by_id
        prior_for_earliest: List[Job] = []
        with deadline_floor_context(policy):
            for base in arrival_order:
                jid = str(base.id)
                solved = scheduled_by_id.get(jid)
                job_in_run = run_job_by_id.get(jid, solved if solved is not None else base)
                if jid in self.custom_deadline_job_ids:
                    requested_deadline = base.deadline_at
                else:
                    requested_deadline = requested_deadline_for_policy(job_in_run, policy)
                if jid in cached_cp_earliest:
                    cp_earliest_dt = cached_cp_earliest[jid]
                else:
                    # Never recompute CP earliest while refreshing the table.
                    cache_key = (
                        self._cp_earliest_cache_key(selected_spec)
                        if selected_spec is not None
                        else policy.name
                    )
                    cp_earliest_dt = (
                        self.cp_earliest_by_policy.get(cache_key, {}).get(jid)
                        if enforce_system_correction
                        else None
                    )

                if enforce_system_correction:
                    heur_earliest_dt = estimate_earliest_possible_at_workload(
                        job_in_run,
                        prior_for_earliest,
                        self.printers,
                        epoch=self.epoch,
                        use_existing_schedule=True,
                    )
                else:
                    heur_earliest_dt = None
                prior_for_earliest.append(job_in_run)

                submitted_time = self._format_dt(base.created_at)
                req_delta = self._format_delta(requested_deadline - base.created_at)
                requested_due = f"{self._format_dt(requested_deadline)} (+{req_delta})"
                if heur_earliest_dt is not None:
                    heur_delta = self._format_delta(heur_earliest_dt - base.created_at)
                    heur_earliest = f"{self._format_dt(heur_earliest_dt)} (+{heur_delta})"
                else:
                    heur_earliest = "—"
                if cp_earliest_dt is not None:
                    cp_earl_delta = self._format_delta(cp_earliest_dt - base.created_at)
                    cp_earliest = f"{self._format_dt(cp_earliest_dt)} (+{cp_earl_delta})"
                elif enforce_system_correction:
                    cp_earliest = "infeasible"
                else:
                    cp_earliest = "—"

                id_tag = ""
                printer_name = "—"
                if solved is not None and solved.assigned_printer is not None:
                    printer_name = solved.assigned_printer
                if is_on_site_downgraded_to_normal(job_in_run):
                    id_tag = "bg_downgraded"
                elif solved is not None:
                    if solved.status == JobStatus.COMPLETED:
                        id_tag = "bg_completed"
                    elif solved.start_time is not None and solved.end_time is not None:
                        if int(solved.start_time) <= self.sim_now_minutes < int(solved.end_time):
                            id_tag = "bg_running"

                print_delta = self._format_delta(timedelta(minutes=base.print_time))
                self.jobs_table_text.insert(tk.END, f"{jid:<5}", id_tag)
                self.jobs_table_text.insert(
                    tk.END,
                    f" {printer_name:<15} {job_in_run.user_type.value:<8} {print_delta:<10} {submitted_time:<12} ",
                    id_tag,
                )

                floor_for_req = None
                if heur_earliest_dt is not None and cp_earliest_dt is not None:
                    floor_for_req = max(heur_earliest_dt, cp_earliest_dt)
                elif cp_earliest_dt is not None:
                    floor_for_req = cp_earliest_dt
                elif heur_earliest_dt is not None:
                    floor_for_req = heur_earliest_dt
                req_tag = (
                    "bg_red"
                    if floor_for_req is not None and requested_deadline < floor_for_req
                    else ""
                )
                # Blue = the Heur/CP earliest that is latest (drives final due under system policies).
                heur_tag = ""
                cp_tag = ""
                if heur_earliest_dt is not None and cp_earliest_dt is not None:
                    if heur_earliest_dt >= cp_earliest_dt:
                        heur_tag = "bg_blue"
                    if cp_earliest_dt >= heur_earliest_dt:
                        cp_tag = "bg_blue"
                elif heur_earliest_dt is not None:
                    heur_tag = "bg_blue"
                elif cp_earliest_dt is not None:
                    cp_tag = "bg_blue"
                self.jobs_table_text.insert(tk.END, f"{requested_due:<22} ", req_tag)
                self.jobs_table_text.insert(tk.END, f"{heur_earliest:<22} ", heur_tag)
                self.jobs_table_text.insert(tk.END, f"{cp_earliest:<22} ", cp_tag)

                due_job = solved if solved is not None else job_in_run
                final_due_dt = effective_due_datetime(
                    due_job,
                    self.printers,
                    enforce_physical_floor=True,
                )
                if enforce_system_correction and cp_earliest_dt is not None:
                    final_due_dt = max(final_due_dt, cp_earliest_dt)
                if enforce_system_correction and heur_earliest_dt is not None:
                    final_due_dt = max(final_due_dt, heur_earliest_dt)
                final_delta = self._format_delta(final_due_dt - base.created_at)
                final_due = f"{self._format_dt(final_due_dt)} (+{final_delta})"
                self.jobs_table_text.insert(tk.END, f"{final_due:<22} ")

                if solved is None:
                    self.jobs_table_text.insert(tk.END, f"{'—':<22} —\n")
                    continue

                if solved.end_time is None:
                    self.jobs_table_text.insert(tk.END, f"{'—':<22} unscheduled\n")
                    continue

                finish_dt = self.epoch + timedelta(minutes=int(solved.end_time))
                fin_delta = self._format_delta(finish_dt - base.created_at)
                finish = f"{self._format_dt(finish_dt)} (+{fin_delta})"
                slack_min = (final_due_dt - finish_dt).total_seconds() / 60.0
                if abs(slack_min) < 0.5:
                    slack_str = "on time"
                    slack_tag = "bg_green"
                elif slack_min > 0:
                    slack_str = f"{self._format_delta(timedelta(minutes=slack_min))} early"
                    slack_tag = "bg_green"
                else:
                    slack_str = f"{self._format_delta(timedelta(minutes=abs(slack_min)))} late"
                    slack_tag = "bg_red"

                self.jobs_table_text.insert(tk.END, f"{finish:<22} ")
                self.jobs_table_text.insert(tk.END, f"{slack_str:<12}", slack_tag)
                self.jobs_table_text.insert(tk.END, "\n")

                # For ON_SITE->NORMAL jobs, show the admission-time 90% day-shift / queue check.
                if selected_spec is not None and is_on_site_downgraded_to_normal(job_in_run):
                    test_trace = self.on_site_initial_earliest_by_run.get(selected_spec.key, {})
                    test_heur_dt, test_cp_dt = test_trace.get(jid, (None, None))
                    test_req = "ON_SITE test"
                    if test_heur_dt is not None:
                        test_heur_delta = self._format_delta(test_heur_dt - base.created_at)
                        test_heur = f"{self._format_dt(test_heur_dt)} (+{test_heur_delta})"
                    else:
                        test_heur = "—"
                    if test_cp_dt is not None:
                        test_cp_delta = self._format_delta(test_cp_dt - base.created_at)
                        test_cp = f"{self._format_dt(test_cp_dt)} (+{test_cp_delta})"
                    elif enforce_system_correction:
                        test_cp = "infeasible"
                    else:
                        test_cp = "—"
                    self.jobs_table_text.insert(
                        tk.END,
                        f"{'':<5} {'':<15} {'':<8} {'':<10} {'':<12} ",
                        "bg_downgraded",
                    )
                    self.jobs_table_text.insert(tk.END, f"{test_req:<22} ", "bg_downgraded")
                    self.jobs_table_text.insert(tk.END, f"{test_heur:<22} ", "bg_downgraded")
                    self.jobs_table_text.insert(tk.END, f"{test_cp:<22} ", "bg_downgraded")
                    self.jobs_table_text.insert(tk.END, f"{'':<22} {'':<22} {'':<12}", "bg_downgraded")
                    self.jobs_table_text.insert(tk.END, "\n")

        self.jobs_table_text.config(state=tk.DISABLED)

    def _selected_run_spec(self) -> Optional[ScheduleRunSpec]:
        return next((spec for spec in self.run_specs if spec.key == self.selected_run_key), None)

    def _selected_deadline_policy(self) -> DeadlinePolicy:
        selected = self._selected_run_spec()
        return selected.policy if selected is not None else COMPARISON_POLICIES[0]

    def _selected_policy_description(self) -> str:
        spec = self._selected_run_spec()
        if spec is None:
            return ""
        return f"{spec.algorithm} with {spec.policy.name}"

    def _format_result_row(self, spec: ScheduleRunSpec, result: PolicyRunResult) -> str:
        return (
            f"{spec.algorithm:<18} "
            f"{result.status:<9} "
            f"{self._fmt_num(result.total_ms, 0):>8} "
            f"{result.scheduled:>10} "
            f"{self._fmt_num(result.avg_due_h, 2):>10} "
            f"{self._fmt_num(result.late_pct, 1):>9} "
            f"{self._fmt_num(result.max_late_min, 0):>12} "
            f"{self._fmt_num(result.weighted_late, 0):>16} "
            f"{self._fmt_num(result.mean_wait_h, 2):>10} "
            f"{self._fmt_num(result.p90_wait_h, 2):>10} "
            f"{self._fmt_num(result.turnaround_h, 2):>10} "
            f"{self._fmt_num(result.makespan_h, 2):>10} "
            f"{self._fmt_pct(result.utilization):>9} "
            f"{self._fmt_num(result.arm_wait_min, 0):>13}"
        )

    def _fmt_num(self, value: Optional[float], digits: int) -> str:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return "n/a"
        return f"{value:.{digits}f}"

    def _fmt_pct(self, value: Optional[float]) -> str:
        if value is None or math.isnan(value):
            return "n/a"
        return f"{value:.1%}"

    def _per_type_deadline_lines(self, scheduled_jobs: List) -> List[str]:
        policy = self._selected_deadline_policy()
        with deadline_floor_context(policy):
            return self._per_type_deadline_lines_for_selected_policy(scheduled_jobs)

    def _per_type_deadline_lines_for_selected_policy(self, scheduled_jobs: List) -> List[str]:
        policy = self._selected_deadline_policy()
        order = ["Failed", "On-site", "VIP", "Normal"]
        stats: Dict[str, Dict[str, List[float] | int]] = {
            name: {"early": [], "late": [], "on_time": 0, "scheduled": 0} for name in order
        }
        for job in scheduled_jobs:
            if job.end_time is None:
                continue
            group = self._job_group_name(job)
            rec = stats[group]
            rec["scheduled"] = int(rec["scheduled"]) + 1
            due_dt = effective_due_datetime(
                job,
                self.printers,
                enforce_physical_floor=True,
            )
            finish_dt = self.epoch + timedelta(minutes=int(job.end_time))
            delta_min = (due_dt - finish_dt).total_seconds() / 60.0
            if delta_min > 0:
                rec["early"].append(delta_min)
            elif delta_min < 0:
                rec["late"].append(abs(delta_min))
            else:
                rec["on_time"] = int(rec["on_time"]) + 1

        lines: List[str] = []
        for name in order:
            rec = stats[name]
            early_vals = rec["early"]
            late_vals = rec["late"]
            early_avg = self._format_duration_triplet((sum(early_vals) / len(early_vals)) if early_vals else None)
            late_avg = self._format_duration_triplet((sum(late_vals) / len(late_vals)) if late_vals else None)
            lines.append(
                f"  {name}: scheduled={int(rec['scheduled'])} | avg early={early_avg} | "
                f"avg late={late_avg} | early n={len(early_vals)} | late n={len(late_vals)} | "
                f"on-time n={int(rec['on_time'])}"
            )
        return lines
