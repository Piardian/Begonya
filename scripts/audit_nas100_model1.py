"""Automatic PASS / KILL Audit Script for NAS100_NY_MODEL1 Blind Replay Decisions.

Reads CSV with columns:
    blind_id,direction,htf_poi,decision,pass_reason,score_5,stop_pts,raw_r,notes

Applies locked cost model:
    - 1.0x Base   : 2.75 pts  -> cost_r_1x  = 2.75 / stop_pts
    - 1.5x Stress : 4.125 pts -> cost_r_15x = 4.125 / stop_pts

Evaluates all 6 KILL GATES:
    1) GIRILDI count >= 50
    2) 1.0x Net Expectancy >= +0.25R
    3) 1.5x Stress Expectancy >= +0.10R
    4) 1.0x Profit Factor >= 1.35
    5) 1.0x Max Drawdown <= 8.0R
    6) Human Filter Edge (E[GIRILDI]_1x - E[PAS]_1x) >= +0.15R
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE_COST_PTS = 2.75
STRESS_COST_PTS = 4.125


def calc_max_dd_r(r_series: np.ndarray) -> float:
    if len(r_series) == 0:
        return 0.0
    eq = np.cumsum(r_series)
    pk = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    return float(np.max(pk - eq))


def calc_pf(r_series: np.ndarray) -> float:
    if len(r_series) == 0:
        return 0.0
    gains = float(np.sum(r_series[r_series > 0]))
    losses = float(abs(np.sum(r_series[r_series < 0])))
    if losses <= 1e-12:
        return float("inf") if gains > 0 else 0.0
    return gains / losses


def audit_csv(csv_path: Path) -> bool:
    if not csv_path.is_file():
        raise FileNotFoundError(f"Decision CSV not found: {csv_path}")

    df = pd.read_csv(csv_path)
    required = {"blind_id", "direction", "htf_poi", "decision", "pass_reason", "score_5", "stop_pts", "raw_r", "notes"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"Missing required CSV columns: {sorted(missing)}")

    df["decision"] = df["decision"].astype(str).str.strip().str.upper()
    df["stop_pts"] = pd.to_numeric(df["stop_pts"], errors="coerce")
    df["raw_r"] = pd.to_numeric(df["raw_r"], errors="coerce")
    df = df.dropna(subset=["stop_pts", "raw_r"]).copy()
    df = df[df["stop_pts"] > 0].copy()

    df["cost_r_1x"] = BASE_COST_PTS / df["stop_pts"]
    df["cost_r_15x"] = STRESS_COST_PTS / df["stop_pts"]
    df["net_r_1x"] = df["raw_r"] - df["cost_r_1x"]
    df["net_r_15x"] = df["raw_r"] - df["cost_r_15x"]

    entered = df[df["decision"] == "GIRILDI"]
    passed = df[df["decision"] == "PAS"]

    n_ent = len(entered)
    n_pas = len(passed)

    e_1x = float(entered["net_r_1x"].mean()) if n_ent > 0 else float("nan")
    e_15x = float(entered["net_r_15x"].mean()) if n_ent > 0 else float("nan")
    pf_1x = calc_pf(entered["net_r_1x"].values)
    mdd_1x = calc_max_dd_r(entered["net_r_1x"].values)
    e_pas_1x = float(passed["net_r_1x"].mean()) if n_pas > 0 else float("nan")
    filter_edge = (e_1x - e_pas_1x) if (n_ent > 0 and n_pas > 0) else float("nan")

    gates = [
        ("1) GIRILDI Count >= 50", f"{n_ent}", n_ent >= 50),
        ("2) 1.0x Net Expectancy >= +0.25R", f"{e_1x:+.4f}R" if np.isfinite(e_1x) else "N/A", bool(np.isfinite(e_1x) and e_1x >= 0.25)),
        ("3) 1.5x Stress Expectancy >= +0.10R", f"{e_15x:+.4f}R" if np.isfinite(e_15x) else "N/A", bool(np.isfinite(e_15x) and e_15x >= 0.10)),
        ("4) 1.0x Profit Factor >= 1.35", f"{pf_1x:.3f}", bool(pf_1x >= 1.35)),
        ("5) 1.0x Max Drawdown <= 8.0R", f"{mdd_1x:.2f}R", bool(n_ent > 0 and mdd_1x <= 8.0)),
        ("6) Filter Edge (E[GIRILDI]-E[PAS]) >= +0.15R", f"{filter_edge:+.4f}R" if np.isfinite(filter_edge) else "N/A (PAS yok)", bool(np.isfinite(filter_edge) and filter_edge >= 0.15)),
    ]

    all_pass = all(ok for _, _, ok in gates)

    print("=" * 80)
    print(f"NAS100_NY_MODEL1 AUDIT REPORT — {csv_path.name}")
    print("=" * 80)
    print(f"Total Rows: {len(df)} | GIRILDI: {n_ent} | PAS: {n_pas}")
    if n_ent > 0:
        print(f"GIRILDI Totals -> 1.0x Net: {entered['net_r_1x'].sum():+.2f}R | 1.5x Net: {entered['net_r_15x'].sum():+.2f}R | WR(1x): {(entered['net_r_1x']>0).mean()*100:.1f}%")
    if n_pas > 0:
        print(f"PAS     Totals -> 1.0x Net: {passed['net_r_1x'].sum():+.2f}R | E[PAS]_1x: {e_pas_1x:+.4f}R")
    print("-" * 80)
    for label, val, ok in gates:
        print(f"  {label:<46} | {val:>14} | {'PASS' if ok else 'KILL'}")
    print("=" * 80)
    print(f"FINAL VERDICT: {'PASS (ALL 6 GATES PASSED)' if all_pass else 'KILL (ONE OR MORE GATES FAILED)'}")
    print("=" * 80)
    return all_pass


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit NAS100_NY_MODEL1 blind replay decision CSV.")
    ap.add_argument("csv_path", type=Path, help="Path to model1_decisions CSV")
    ap.add_argument("--no-fail-exit", action="store_true", help="Always exit with code 0 even on KILL")
    args = ap.parse_args()
    passed = audit_csv(args.csv_path)
    if not passed and not args.no_fail_exit:
        sys.exit(1)


if __name__ == "__main__":
    main()
