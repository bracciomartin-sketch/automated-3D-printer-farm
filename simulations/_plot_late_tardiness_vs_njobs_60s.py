#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Overlay 15s Random Sys CP runs on the 10p 3d 1s late/tardiness graphs."""

from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
OUT_DIR = ROOT / "analysis" / "figures"
CACHE_1S = ROOT.parent / "new_optimized_2" / "analysis" / "snapshot_kpis_10p_high.csv"
WORKLOAD = "high"

SERIES = [
    ("random__cp_sat", "Random | CP (10p 3d 1s)"),
    ("random__cp_sat_max_late", "Random | Max late (10p 3d 1s)"),
    ("random_system__cp_sat", "Random Sys | CP (10p 3d 1s)"),
    ("random_system__cp_sat_max_late", "Random Sys | Max late (10p 3d 1s)"),
    ("10p_3d_15s__random_system__cp_sat", "Random Sys | CP (10p 3d 15s)"),
    ("4p_10d_15s__random_system__cp_sat", "Random Sys | CP (4p 10d 15s)"),
]

STYLE = {
    "random__cp_sat": {"color": "#7B4B9A", "ls": "-", "lw": 2.0},
    "random__cp_sat_max_late": {"color": "#D64545", "ls": "-", "lw": 2.0},
    "random_system__cp_sat": {"color": "#2F8F6B", "ls": "-", "lw": 2.0},
    "random_system__cp_sat_max_late": {"color": "#D67A8C", "ls": "-", "lw": 2.0},
    "10p_3d_15s__random_system__cp_sat": {
        "color": "#2F8F6B",
        "ls": "--",
        "lw": 2.4,
    },
    "4p_10d_15s__random_system__cp_sat": {
        "color": "#1B4F72",
        "ls": "--",
        "lw": 2.2,
    },
}


def _read_solution(path: Path) -> dict[str, str] | None:
    with path.open("r", encoding="utf-8", newline="") as handle:
        header = None
        for _ in range(8):
            line = handle.readline()
            if not line:
                break
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            if header is None:
                header = next(csv.reader([text]))
                continue
            values = next(csv.reader([text]))
            return dict(zip(header, values))
    return None


def _one_csv(path: Path, seed: str, variant: str, label: str) -> dict | None:
    sol = _read_solution(path)
    if not sol:
        return None
    n = float(sol.get("num_jobs") or 0)
    pct_late = float(sol.get("pct_late_jobs") or 0)
    mean_min_late = float(sol.get("mean_minutes_late") or 0)
    return {
        "seed": seed,
        "variant": variant,
        "label": label,
        "n_jobs": n,
        "pct_late": pct_late,
        "mean_tard_h": (pct_late / 100.0) * mean_min_late / 60.0,
    }


def load_1s() -> pd.DataFrame:
    if not CACHE_1S.is_file():
        raise FileNotFoundError(f"Missing 1s KPI cache: {CACHE_1S}")
    df = pd.read_csv(CACHE_1S)
    labels = {key: label for key, label in SERIES[:4]}
    df = df[df["variant"].isin(labels)].copy()
    df["label"] = df["variant"].map(labels)
    return df


def load_15s_run(
    *,
    sim_name: str,
    cache: Path,
    variant_key: str,
    label: str,
) -> pd.DataFrame:
    if cache.is_file():
        df = pd.read_csv(cache)
    else:
        jobs: list[tuple[Path, str, str, str]] = []
        base = RESULTS / sim_name / WORKLOAD
        if not base.is_dir():
            raise FileNotFoundError(f"No 15s results at {base}")
        seed_dirs = sorted(
            p for p in base.glob("seed_*") if p.is_dir() and p.name != "seed_mean"
        )
        for seed_dir in seed_dirs:
            vdir = seed_dir / "random_system__cp_sat"
            if not vdir.is_dir():
                continue
            for csv_path in vdir.glob("job_*.csv"):
                jobs.append((csv_path, seed_dir.name, variant_key, label))
        if not jobs:
            raise FileNotFoundError(f"No job_*.csv snapshots under {base}")
        rows: list[dict] = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            for row in pool.map(lambda t: _one_csv(*t), jobs):
                if row:
                    rows.append(row)
        df = pd.DataFrame(rows)
        cache.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(cache, index=False)

    df = df.copy()
    df["variant"] = variant_key
    df["label"] = label
    return df


def mean_curves(df: pd.DataFrame) -> pd.DataFrame:
    return (
        df.groupby(["variant", "label", "n_jobs"], as_index=False)
        .agg(pct_late=("pct_late", "mean"), mean_tard_h=("mean_tard_h", "mean"))
        .sort_values(["variant", "n_jobs"])
    )


def _style_ax(ax) -> None:
    ax.grid(True, linestyle=":", linewidth=0.7)
    ax.set_xlabel("Number of scheduled jobs")
    ax.set_xticks(range(0, 501, 25))
    ax.set_xlim(0, 500)
    ax.tick_params(axis="x", labelsize=8)
    ax.legend(frameon=False, loc="upper left", fontsize=8.5)


def plot_pct_late(df: pd.DataFrame) -> Path:
    fig, ax = plt.subplots(figsize=(13.2, 5.6))
    for variant, label in SERIES:
        sub = df[df["variant"] == variant]
        if sub.empty:
            continue
        ax.plot(sub["n_jobs"], sub["pct_late"], label=label, **STYLE[variant])
    ax.set_ylabel("% late")
    ax.set_title(
        "Share of late jobs as the schedule grows\n"
        "Solid: 10p 3d HIGH 1s (mean 10 seeds)   ·   "
        "Dashed green: 10p 3d 15s   ·   Dashed navy: 4p 10d 15s (mean 3 seeds)"
    )
    _style_ax(ax)
    ax.set_xlabel("Number of scheduled jobs (high-load run, 1→500; low/medium not included)")
    ax.set_ylim(bottom=0)
    path = OUT_DIR / "14_pct_late_vs_njobs_1s_plus_15s.png"
    fig.tight_layout()
    fig.savefig(path, dpi=170, bbox_inches="tight")
    plt.close(fig)
    return path


def plot_mean_tardiness(df: pd.DataFrame) -> Path:
    fig, ax = plt.subplots(figsize=(13.2, 5.6))
    for variant, label in SERIES:
        sub = df[df["variant"] == variant]
        if sub.empty:
            continue
        ax.plot(sub["n_jobs"], sub["mean_tard_h"], label=label, **STYLE[variant])
    ax.set_ylabel("Mean tardiness (h)")
    ax.set_title(
        "Average tardiness as the schedule grows\n"
        "Solid: 10p 3d HIGH 1s (mean 10 seeds)   ·   "
        "Dashed green: 10p 3d 15s   ·   Dashed navy: 4p 10d 15s (mean 3 seeds) · on-time = 0"
    )
    _style_ax(ax)
    ax.set_xlabel("Number of scheduled jobs (high-load run, 1→500; low/medium not included)")
    ax.set_ylim(bottom=0)
    path = OUT_DIR / "15_mean_tardiness_vs_njobs_1s_plus_15s.png"
    fig.tight_layout()
    fig.savefig(path, dpi=170, bbox_inches="tight")
    plt.close(fig)
    return path


def main() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": "#F7F4EF",
            "axes.facecolor": "#FBF9F5",
            "axes.edgecolor": "#3D3A36",
            "axes.labelcolor": "#2B2926",
            "text.color": "#2B2926",
            "xtick.color": "#2B2926",
            "ytick.color": "#2B2926",
            "grid.color": "#D9D2C5",
            "grid.alpha": 0.7,
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
        }
    )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("Loading 1s and 15s snapshot KPIs...")
    raw = pd.concat(
        [
            load_1s(),
            load_15s_run(
                sim_name="sim_10p_3d_15s",
                cache=ROOT / "analysis" / "snapshot_kpis_10p_3d_high_15s.csv",
                variant_key="10p_3d_15s__random_system__cp_sat",
                label="Random Sys | CP (10p 3d 15s)",
            ),
            load_15s_run(
                sim_name="sim_4p_10d_15s",
                cache=ROOT / "analysis" / "snapshot_kpis_4p_10d_high_15s.csv",
                variant_key="4p_10d_15s__random_system__cp_sat",
                label="Random Sys | CP (4p 10d 15s)",
            ),
        ],
        ignore_index=True,
    )
    print(f"Loaded {len(raw)} seed snapshots")
    df = mean_curves(raw)
    print(f"Averaged to {len(df)} mean points")
    p1 = plot_pct_late(df)
    print(f"wrote {p1}")
    p2 = plot_mean_tardiness(df)
    print(f"wrote {p2}")


if __name__ == "__main__":
    main()
