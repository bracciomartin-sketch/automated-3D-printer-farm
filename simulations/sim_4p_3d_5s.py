#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""4 printers, 3-day submissions, CP-SAT time limit 5s. Workloads: 50 / 100 / 200 jobs."""

from __future__ import annotations

from retrieve_data import parse_and_run

SIM_NAME = "sim_4p_3d_5s"
NUM_PRINTERS = 4
UPLOAD_SPAN_DAYS = 3
MAX_TIME_SECONDS = 5.0
WORKLOADS = {"low": 50, "medium": 100, "high": 200}
# 1 = solve after every job arrival; 10 = add 10 jobs then solve (~10x fewer solves).
JOBS_PER_SOLVE = 1


def main() -> None:
    parse_and_run(
        sim_name=SIM_NAME,
        num_printers=NUM_PRINTERS,
        upload_span_days=UPLOAD_SPAN_DAYS,
        max_time_seconds=MAX_TIME_SECONDS,
        workloads=WORKLOADS,
        jobs_per_solve=JOBS_PER_SOLVE,
    )


if __name__ == "__main__":
    main()
