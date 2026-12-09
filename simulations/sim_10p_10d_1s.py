#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""10 printers, 10-day submissions, CP-SAT time limit 1s (retry +1s up to 5s on UNKNOWN).

Workloads: 375 / 750 / 1500 jobs.
"""

from __future__ import annotations

from retrieve_data import parse_and_run

SIM_NAME = "sim_10p_10d_1s"
NUM_PRINTERS = 10
UPLOAD_SPAN_DAYS = 10
MAX_TIME_SECONDS = 1.0
# If CP-SAT times out before a feasible solution, bump limit by 1s up to this cap.
MAX_TIME_RETRY_CAP_SECONDS = 5.0
WORKLOADS = {"low": 375, "medium": 750, "high": 1500}
# 1 = solve after every job arrival; 10 = add 10 jobs then solve (~10x fewer solves).
JOBS_PER_SOLVE = 1


def main() -> None:
    parse_and_run(
        sim_name=SIM_NAME,
        num_printers=NUM_PRINTERS,
        upload_span_days=UPLOAD_SPAN_DAYS,
        max_time_seconds=MAX_TIME_SECONDS,
        max_time_retry_cap_seconds=MAX_TIME_RETRY_CAP_SECONDS,
        workloads=WORKLOADS,
        jobs_per_solve=JOBS_PER_SOLVE,
    )


if __name__ == "__main__":
    main()
