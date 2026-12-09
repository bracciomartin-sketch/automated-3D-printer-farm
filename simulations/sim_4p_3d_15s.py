#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""4 printers, 3-day submissions, HIGH workload, 15s CP-SAT.

Random system × CP-SAT only.
200 jobs, snapshots from the first batch through the full workload.

Defaults (same fast protocol as the 10-printer 15s high run):
  15s CP-SAT, reoptimize every 10 arrivals, seeds 1–3.

Override later with e.g. --jobs-per-solve 1 --seeds 1 2 3 4 5 6 7 8 9 10
"""

from __future__ import annotations

from retrieve_data import parse_and_run

SIM_NAME = "sim_4p_3d_15s"
NUM_PRINTERS = 4
UPLOAD_SPAN_DAYS = 3
MAX_TIME_SECONDS = 15.0
MAX_TIME_RETRY_CAP_SECONDS = 15.0
JOBS_PER_SOLVE = 10
POLICIES = ("random system",)
ALGORITHMS = ("CP-SAT",)
WORKLOADS = {"high": 200}
DEFAULT_SEEDS = (1, 2, 3)


def main() -> None:
    parse_and_run(
        sim_name=SIM_NAME,
        num_printers=NUM_PRINTERS,
        upload_span_days=UPLOAD_SPAN_DAYS,
        max_time_seconds=MAX_TIME_SECONDS,
        max_time_retry_cap_seconds=MAX_TIME_RETRY_CAP_SECONDS,
        workloads=WORKLOADS,
        jobs_per_solve=JOBS_PER_SOLVE,
        policies=POLICIES,
        algorithms=ALGORITHMS,
        default_seeds=DEFAULT_SEEDS,
    )


if __name__ == "__main__":
    main()
