#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def parse_dt(s: str):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def read_sol(path: Path):
    header = None
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i > 8:
                break
            t = line.strip()
            if not t or t.startswith("#"):
                continue
            if header is None:
                header = next(csv.reader([t]))
                continue
            return dict(zip(header, next(csv.reader([t]))))
    return None


def summarize(root: Path, variant: str, label: str) -> None:
    print(f"=== {label} ===")
    seed_stats = []
    for seed in sorted(
        p
        for p in root.iterdir()
        if p.is_dir() and p.name.startswith("seed_") and p.name != "seed_mean"
    ):
        v = seed / variant
        if not v.exists():
            continue
        files = sorted(v.glob("job_*.csv"))
        times = []
        dts = []
        statuses = defaultdict(int)
        n_ge_1 = 0
        n_ge_08 = 0
        for p in files:
            sol = read_sol(p)
            if not sol:
                continue
            t = float(sol.get("processing_time_s") or 0)
            times.append(t)
            statuses[sol.get("solution", "?")] += 1
            if t >= 1.0:
                n_ge_1 += 1
            if t >= 0.8:
                n_ge_08 += 1
            dt = parse_dt(sol.get("datetime", ""))
            if dt:
                dts.append(dt)
        if not times:
            continue
        wall = (max(dts) - min(dts)).total_seconds() if dts else None
        seed_stats.append(
            {
                "seed": seed.name,
                "n": len(times),
                "sum": sum(times),
                "wall": wall,
                "n_ge_08": n_ge_08,
                "n_ge_1": n_ge_1,
                "status": dict(statuses),
                "start": min(dts) if dts else None,
                "end": max(dts) if dts else None,
                "first": times[0],
                "last": times[-1],
                "med": sorted(times)[len(times) // 2],
                "max": max(times),
            }
        )
        wall_min = wall / 60 if wall is not None else float("nan")
        print(
            f"{seed.name}: n={len(times)} sum_solve={sum(times)/60:.1f} min "
            f"wall={wall_min:.1f} min hit>=0.8s={n_ge_08} hit>=1s={n_ge_1} "
            f"first={times[0]:.3f} last={times[-1]:.3f} med={sorted(times)[len(times)//2]:.3f} "
            f"max={max(times):.3f} start={min(dts) if dts else None} "
            f"end={max(dts) if dts else None} status={dict(statuses)}"
        )

    print()
    if not seed_stats:
        print("no seeds")
        return
    sums = [s["sum"] for s in seed_stats]
    walls = [s["wall"] for s in seed_stats if s["wall"] is not None]
    print(f"n_seeds={len(seed_stats)}")
    print(f"mean sum_solve_min={sum(sums)/len(sums)/60:.1f}")
    print(f"min/max sum_solve_min={min(sums)/60:.1f}/{max(sums)/60:.1f}")
    if walls:
        print(f"mean wall_min={sum(walls)/len(walls)/60:.1f}")
        print(f"min/max wall_min={min(walls)/60:.1f}/{max(walls)/60:.1f}")
        print(f"sum wall sequential hours={sum(walls)/3600:.2f}")
        starts = [s["start"] for s in seed_stats if s["start"] is not None]
        ends = [s["end"] for s in seed_stats if s["end"] is not None]
        print(
            f"overall start={min(starts)} end={max(ends)} "
            f"span_h={(max(ends)-min(starts)).total_seconds()/3600:.2f}"
        )


def main() -> None:
    summarize(
        Path(
            r"c:\Users\bracc\Documents\Projects\Fablab_project\version_cp\Solver"
            r"\new_optimized_2\results\sim_10p_3d_1s\high"
        ),
        "random_system__cp_sat",
        "1s random_system__cp_sat HIGH (new_optimized_2)",
    )
    print()
    summarize(
        Path(
            r"c:\Users\bracc\Documents\Projects\Fablab_project\version_cp\Solver"
            r"\new_optimized_3\results\sim_10p_3d_15s\high"
        ),
        "random_system__cp_sat",
        "15s random_system__cp_sat HIGH (new_optimized_3)",
    )


if __name__ == "__main__":
    main()
