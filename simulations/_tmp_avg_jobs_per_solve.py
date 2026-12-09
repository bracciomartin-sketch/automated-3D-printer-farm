#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Average jobs in each CP-SAT call for the Random System table."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

RESULTS = Path(
    r"c:\Users\bracc\Documents\Projects\Fablab_project\version_cp\Solver\new_optimized_2\results"
)
SIMS = {"sim_4p_3d_1s": 4, "sim_10p_3d_1s": 10}
WORKLOADS = ("low", "medium", "high")
SPEED = {"low": "L", "medium": "M", "high": "H"}
VARIANTS = {
    "CP-Sat": "random_system__cp_sat",
    "CP-Sat Max": "random_system__cp_sat_max_late",
}


def parse_jobs(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8")
    parts = text.split("SECTION:")
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if lines and lines[0].strip().lower().startswith("jobs"):
            return list(csv.DictReader(lines[1:]))
    return []


def snapshot_counts(jobs: list[dict[str, str]]) -> tuple[int, int, int, int, int] | None:
    parsed: list[tuple[datetime, datetime, datetime]] = []
    for j in jobs:
        try:
            submit = datetime.strptime(j["submit_time"], "%Y-%m-%d %H:%M")
            finish = datetime.strptime(j["finished_time"], "%Y-%m-%d %H:%M")
            wait = float(j["wait_time_h"])
        except (TypeError, ValueError, KeyError):
            continue
        start = submit + timedelta(hours=wait)
        parsed.append((submit, start, finish))
    if not parsed:
        return None
    now = max(p[0] for p in parsed)
    n = len(parsed)
    n_done = sum(1 for _, _, f in parsed if f <= now)
    n_locked = sum(1 for _, s, f in parsed if s < now < f)
    n_free = sum(1 for _, s, _f in parsed if s >= now)
    n_active = n - n_done
    return n, n_active, n_free, n_locked, n_done


def main() -> None:
    print(
        f"{'solver':12s} {'p':>2} {'wl':2} {'seeds':>5} "
        f"{'avg_arr':>8} {'avg_CP':>8} {'avg_free':>8} "
        f"{'avg_lock':>8} {'avg_done':>8} {'max_CP':>8} {'N':>5}"
    )
    for sim, n_printers in SIMS.items():
        for wl in WORKLOADS:
            speed = SPEED[wl]
            for algo, variant in VARIANTS.items():
                wdir = RESULTS / sim / wl
                seed_avgs = []
                seed_max_cp = []
                n_seeds = 0
                n_final = None
                for seed_dir in sorted(wdir.glob("seed_*")):
                    if seed_dir.name == "seed_mean":
                        continue
                    vdir = seed_dir / variant
                    if not vdir.is_dir():
                        continue
                    csvs = sorted(vdir.glob("job_*.csv"))
                    if not csvs:
                        continue
                    vals = []
                    for p in csvs:
                        jobs = parse_jobs(p)
                        c = snapshot_counts(jobs)
                        if c is None:
                            continue
                        vals.append(c)
                    if not vals:
                        continue
                    arr = np.array(vals, dtype=float)
                    seed_avgs.append(arr.mean(axis=0))
                    seed_max_cp.append(arr[:, 1].max())
                    n_final = int(arr[-1, 0])
                    n_seeds += 1
                if not seed_avgs:
                    print(f"MISSING {algo} {n_printers} {speed}")
                    continue
                mean = np.mean(seed_avgs, axis=0)
                max_cp = float(np.mean(seed_max_cp))
                print(
                    f"{algo:12s} {n_printers:2d} {speed:2s} {n_seeds:5d} "
                    f"{mean[0]:8.1f} {mean[1]:8.1f} {mean[2]:8.1f} "
                    f"{mean[3]:8.1f} {mean[4]:8.1f} {max_cp:8.1f} {n_final:5d}"
                )


if __name__ == "__main__":
    main()
