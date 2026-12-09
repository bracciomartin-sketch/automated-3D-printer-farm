#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Simplified deadline-policy comparison simulation (2 printers, 150 jobs, 3-day submissions)."""

from __future__ import annotations

import tkinter as tk

from ortools_scheduler.new_UI import DeadlinePolicyComparisonApp
from ortools_scheduler.new_cp_solver import SCHEDULE_EPOCH
from ortools_scheduler.new_data_setup import build_simulation_workload


SIM_NUM_JOBS = 400
SIM_NUM_PRINTERS = 4
SIM_RANDOM_SEED = 1
# Jobs are submitted only during the first 3 days (default sims use a full week).
SIM_UPLOAD_SPAN_MINUTES = 24 * 60 * 5


def main() -> None:
    printers, jobs = build_simulation_workload(
        SIM_NUM_JOBS,
        SIM_NUM_PRINTERS,
        seed=SIM_RANDOM_SEED,
        epoch=SCHEDULE_EPOCH,
        upload_time_span_minutes=SIM_UPLOAD_SPAN_MINUTES,
    )
    root = tk.Tk()
    DeadlinePolicyComparisonApp(root, printers=printers, jobs_all=jobs, epoch=SCHEDULE_EPOCH)
    root.mainloop()


if __name__ == "__main__":
    main()
