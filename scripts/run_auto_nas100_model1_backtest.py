"""Fully Automated Backtest for NAS100_NY_MODEL1 on Real 2022-2023 M1 Data (695,694 bars; 2024-07+ SEALED).

Uses the exact zero-lookahead Nas100NyModel1Scanner 5-step sequential pipeline:
  1. HTF POI (PDH, PDL, ASIA_LONDON_HIGH, ASIA_LONDON_LOW locked <09:15 ET)
  2. Sweep (09:30-11:30 ET, non-CPI/NFP/FOMC)
  3. Displacement (body >= 55%, range >= 5.0 pts)
  4. FVG (>= 1.5 pts)
  5. 1M FVG Tap

Tests two entry modes automatically:
  - MODE_5OF5: Enters at next M1 Open immediately after Stage 5 (1M FVG Tap) completes.
  - MODE_4OF5: Enters at next M1 Open immediately after Stage 4 (FVG) completes.
Also logs Stage 3-only (Displacement without FVG) as PAS setups to measure filter edge!
Applies locked risk & cost rules: min 12 pts SL, fixed 2.0R TP, 15:45 ET force close,
max 1 trade/day, -3.0R weekly lock, 1.0x (2.75 pts) & 1.5x (4.125 pts) stress.
"""
from __future__ import annotations

import csv
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO_ROOT / "research"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(RESEARCH_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from manual_replay.adapter.historical_data_adapter import Candle
from manual_replay.strategies.nas100_ny_model1 import (
    BASE_COST_PTS,
    FIXED_TP_R,
    MAX_TRADES_PER_DAY,
    MIN_STOP_PTS,
    MODEL1_DECISION_COLUMNS,
    STRESS_COST_PTS,
    WEEKLY_LOSS_LIMIT_R,
    Nas100NyModel1Scanner,
    _hhmm,
    _ny_dt,
)
import audit_nas100_model1 as m1_audit

NY_TZ = ZoneInfo("America/New_York")
NPZ_PATH = REPO_ROOT / "research" / "manual_replay" / "blind_packs" / "_source_NAS100_M1_2022_2023.npz"


def load_candles() -> list[Candle]:
    z = np.load(NPZ_PATH)
    ts = z["rawTimeMs"].astype(np.int64)
    o, h, l, c = z["open"], z["high"], z["low"], z["close"]
    out = []
    for i in range(len(ts)):
        out.append(Candle(int(ts[i]), float(o[i]), float(h[i]), float(l[i]), float(c[i])))
    return out


def run_auto(candles: list[Candle], trigger_stage: int, out_csv: Path) -> None:
    sc = Nas100NyModel1Scanner("NAS100")
    open_pos = None
    sweep_extreme = None
    entered_today = set()
    pas_today = set()
    decisions = []

    for i in range(len(candles) - 1):
        bar = candles[i]
        nxt = candles[i + 1]
        dt_ny = _ny_dt(bar.timestamp)
        ny_date = dt_ny.strftime("%Y-%m-%d")
        hhmm = _hhmm(dt_ny)

        # 1) Manage open position on closed bar (SL-first conservative, 2R TP, 15:45 ET force close)
        if open_pos is not None:
            is_long = open_pos["dir"] == "BUY"
            sl = open_pos["sl"]
            tp = open_pos["tp"]
            stop_pts = open_pos["stop_pts"]
            raw_r = None
            if is_long:
                if bar.low <= sl:
                    raw_r = -1.0
                elif bar.high >= tp:
                    raw_r = FIXED_TP_R
            else:
                if bar.high >= sl:
                    raw_r = -1.0
                elif bar.low <= tp:
                    raw_r = FIXED_TP_R

            if raw_r is None and hhmm >= 1545:
                raw_r = ((bar.open - open_pos["entry"]) if is_long else (open_pos["entry"] - bar.open)) / stop_pts

            if raw_r is not None:
                cost_r_1x = BASE_COST_PTS / stop_pts
                sc.record_closed_trade_r(open_pos["ny_date"], raw_r - cost_r_1x)
                decisions.append({
                    "blind_id": open_pos["ny_date"],
                    "direction": open_pos["dir"],
                    "htf_poi": open_pos["poi"],
                    "decision": "GIRILDI",
                    "pass_reason": "",
                    "score_5": open_pos["score"],
                    "stop_pts": round(stop_pts, 2),
                    "raw_r": round(raw_r, 4),
                    "notes": f"auto_stage{trigger_stage}",
                })
                open_pos = None

        # 2) Feed closed bar to zero-lookahead scanner
        prev_stage = sc._pipe_stage
        alerts = sc.on_closed_m1_candle(bar)
        if alerts:
            # Track sweep extreme for SL placement
            a = alerts[-1]
            sweep_extreme = a.bar_high if a.sweep_direction == "BEARISH_SWEEP" else a.bar_low
        elif sc._pipe_stage >= 2 and sweep_extreme is not None:
            if sc._pipe_dir == "SELL":
                sweep_extreme = max(sweep_extreme, bar.high)
            elif sc._pipe_dir == "BUY":
                sweep_extreme = min(sweep_extreme, bar.low)

        if ny_date < "2022-01-01":
            continue

        # 3) Entry check at next bar Open when trigger_stage reached
        wk = sc._week_key(ny_date)
        wk_locked = sc._weekly_net_r.get(wk, 0.0) <= WEEKLY_LOSS_LIMIT_R
        if (
            open_pos is None
            and ny_date not in entered_today
            and not wk_locked
            and sc._pipe_stage >= trigger_stage
            and prev_stage < trigger_stage
            and (930 <= _hhmm(_ny_dt(nxt.timestamp)) < 1130)
        ):
            en_px = nxt.open
            d = sc._pipe_dir
            ext = sweep_extreme if sweep_extreme is not None else en_px
            raw_sl_dist = abs(ext - en_px) + 2.0
            stop_pts = max(MIN_STOP_PTS, raw_sl_dist)
            sl_px = en_px - stop_pts if d == "BUY" else en_px + stop_pts
            tp_px = en_px + FIXED_TP_R * stop_pts if d == "BUY" else en_px - FIXED_TP_R * stop_pts
            open_pos = {
                "ny_date": ny_date,
                "dir": d,
                "poi": sc._pipe_poi or "",
                "score": sc._pipe_stage,
                "entry": en_px,
                "sl": sl_px,
                "tp": tp_px,
                "stop_pts": stop_pts,
            }
            entered_today.add(ny_date)

        # 4) Log PAS setup at 11:30 ET if day reached Stage 2-3 (Sweep/Disp) but never triggered entry
        if (
            hhmm >= 1130
            and ny_date not in entered_today
            and ny_date not in pas_today
            and 2 <= sc._pipe_stage < trigger_stage
            and sc._pipe_dir is not None
        ):
            pas_today.add(ny_date)
            en_px = nxt.open
            d = sc._pipe_dir
            ext = sweep_extreme if sweep_extreme is not None else en_px
            stop_pts = max(MIN_STOP_PTS, abs(ext - en_px) + 2.0)
            hyp_r = Nas100NyModel1Scanner.compute_hypothetical_raw_r(
                candles[i + 1 : min(len(candles), i + 400)], nxt.timestamp, d, en_px, stop_pts
            )
            decisions.append({
                "blind_id": ny_date,
                "direction": d,
                "htf_poi": sc._pipe_poi or "",
                "decision": "PAS",
                "pass_reason": f"incomplete_stage_{sc._pipe_stage}",
                "score_5": sc._pipe_stage,
                "stop_pts": round(stop_pts, 2),
                "raw_r": round(hyp_r, 4),
                "notes": "auto_pas",
            })

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=MODEL1_DECISION_COLUMNS)
        w.writeheader()
        w.writerows(decisions)


def main() -> None:
    candles = load_candles()
    print(f"Loaded {len(candles):,} real M1 bars (2021-12-20 .. 2023-12-31)")
    out_dir = REPO_ROOT / "data"
    for stage, name in [(5, "auto_model1_5of5.csv"), (4, "auto_model1_4of5.csv")]:
        p = out_dir / name
        print(f"\n>>> Running AUTO NAS100_NY_MODEL1 (trigger_stage={stage}/5)...")
        run_auto(candles, trigger_stage=stage, out_csv=p)
        m1_audit.audit_csv(p)


if __name__ == "__main__":
    main()
