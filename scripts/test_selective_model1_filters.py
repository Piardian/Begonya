"""Test whether mechanical ~80% filtering turns automated NAS100_NY_MODEL1 profitable on 2022-2023 M1 data.
Zero lookahead, same locked 2.75 pts (1.0x) / 4.125 pts (1.5x) cost model, fixed 2R TP, 15:45 ET force close.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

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
    STRESS_COST_PTS,
    WEEKLY_LOSS_LIMIT_R,
    Nas100NyModel1Scanner,
    _hhmm,
    _ny_dt,
)
import audit_nas100_model1 as m1_audit

NPZ_PATH = REPO_ROOT / "research" / "manual_replay" / "blind_packs" / "_source_NAS100_M1_2022_2023.npz"


def load_candles() -> list[Candle]:
    z = np.load(NPZ_PATH)
    ts = z["rawTimeMs"].astype(np.int64)
    o, h, l, c = z["open"], z["high"], z["low"], z["close"]
    return [Candle(int(ts[i]), float(o[i]), float(h[i]), float(l[i]), float(c[i])) for i in range(len(ts))]


def run_filtered(
    candles: list[Candle],
    name: str,
    pdhl_only: bool,
    require_m15_sfp_close: bool,
    min_disp_pts: float,
    min_fvg_pts: float,
    min_stop_pts: float,
    after_1000_only: bool = False,
) -> None:
    sc = Nas100NyModel1Scanner("NAS100")
    open_pos = None
    entered_today = set()
    trades = []

    # Causal M15 tracker for SFP confirmation
    cur_m15_bucket = None
    cur_m15 = None
    last_closed_m15 = None

    # Per-day setup state
    cur_day = None
    poi_dir = None
    poi_name = None
    sweep_ext = None
    m15_confirmed = False
    disp_ok = False
    fvg_zone = None
    recent_m1: list[Candle] = []

    for i in range(len(candles) - 1):
        bar = candles[i]
        nxt = candles[i + 1]
        dt_ny = _ny_dt(bar.timestamp)
        ny_date = dt_ny.strftime("%Y-%m-%d")
        hhmm = _hhmm(dt_ny)

        if ny_date != cur_day:
            cur_day = ny_date
            poi_dir = None
            poi_name = None
            sweep_ext = None
            m15_confirmed = False
            disp_ok = False
            fvg_zone = None

        recent_m1.append(bar)
        if len(recent_m1) > 6:
            recent_m1 = recent_m1[-6:]

        # Causal M15 bar builder
        b15 = (bar.timestamp // 900_000) * 900_000
        if cur_m15_bucket is None:
            cur_m15_bucket = b15
            cur_m15 = {"ts": b15, "o": bar.open, "h": bar.high, "l": bar.low, "c": bar.close}
        elif b15 == cur_m15_bucket:
            cur_m15["h"] = max(cur_m15["h"], bar.high)
            cur_m15["l"] = min(cur_m15["l"], bar.low)
            cur_m15["c"] = bar.close
        else:
            last_closed_m15 = cur_m15
            cur_m15_bucket = b15
            cur_m15 = {"ts": b15, "o": bar.open, "h": bar.high, "l": bar.low, "c": bar.close}
            # Check if newly closed M15 bar confirmed SFP back inside swept level
            if poi_dir is not None and not m15_confirmed:
                lvl_px = sc.locked_levels.get(poi_name)
                if lvl_px is not None:
                    if poi_dir == "SELL" and last_closed_m15["h"] > lvl_px and last_closed_m15["c"] < lvl_px:
                        m15_confirmed = True
                    elif poi_dir == "BUY" and last_closed_m15["l"] < lvl_px and last_closed_m15["c"] > lvl_px:
                        m15_confirmed = True

        # Manage open position
        if open_pos is not None:
            is_long = open_pos["dir"] == "BUY"
            sl, tp, stop_pts = open_pos["sl"], open_pos["tp"], open_pos["stop_pts"]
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
                sc.record_closed_trade_r(open_pos["ny_date"], raw_r - (BASE_COST_PTS / stop_pts))
                trades.append((raw_r, stop_pts))
                open_pos = None

        alerts = sc.on_closed_m1_candle(bar)
        if ny_date < "2022-01-01" or sc.event_freeze_today:
            continue
        if not (930 <= hhmm < 1130):
            continue

        # Track first valid sweep
        if poi_dir is None and alerts:
            for a in alerts:
                if pdhl_only and a.level_name not in {"PDH", "PDL"}:
                    continue
                poi_dir = "SELL" if a.sweep_direction == "BEARISH_SWEEP" else "BUY"
                poi_name = a.level_name
                sweep_ext = a.bar_high if poi_dir == "SELL" else a.bar_low
                if not require_m15_sfp_close:
                    m15_confirmed = True
                break
        elif poi_dir is not None and sweep_ext is not None:
            sweep_ext = max(sweep_ext, bar.high) if poi_dir == "SELL" else min(sweep_ext, bar.low)

        if poi_dir is None or not m15_confirmed:
            continue

        # Displacement check
        rng = bar.high - bar.low
        body = abs(bar.close - bar.open)
        if not disp_ok and rng >= min_disp_pts and rng > 0 and (body / rng) >= 0.60:
            if (poi_dir == "SELL" and bar.close < bar.open) or (poi_dir == "BUY" and bar.close > bar.open):
                disp_ok = True

        # FVG check
        if disp_ok and fvg_zone is None and len(recent_m1) >= 3:
            c0, c1, c2 = recent_m1[-3], recent_m1[-2], recent_m1[-1]
            if poi_dir == "SELL" and c0.low > c2.high and (c0.low - c2.high) >= min_fvg_pts:
                fvg_zone = (c2.high, c0.low)
            elif poi_dir == "BUY" and c0.high < c2.low and (c2.low - c0.high) >= min_fvg_pts:
                fvg_zone = (c0.high, c2.low)

        # 1M FVG Tap + Enter
        if fvg_zone is not None and open_pos is None and ny_date not in entered_today:
            if after_1000_only and hhmm < 1000:
                continue
            wk = sc._week_key(ny_date)
            if sc._weekly_net_r.get(wk, 0.0) <= WEEKLY_LOSS_LIMIT_R:
                continue
            bot, top = fvg_zone
            tapped = (
                (poi_dir == "SELL" and bar.high >= bot and bar.close <= top and bar.close < bar.open)
                or (poi_dir == "BUY" and bar.low <= top and bar.close >= bot and bar.close > bar.open)
            )
            if tapped:
                en_px = nxt.open
                stop_pts = max(min_stop_pts, abs(sweep_ext - en_px) + 2.0)
                if stop_pts > 60.0:
                    continue
                sl_px = en_px - stop_pts if poi_dir == "BUY" else en_px + stop_pts
                tp_px = en_px + FIXED_TP_R * stop_pts if poi_dir == "BUY" else en_px - FIXED_TP_R * stop_pts
                open_pos = {"ny_date": ny_date, "dir": poi_dir, "entry": en_px, "sl": sl_px, "tp": tp_px, "stop_pts": stop_pts}
                entered_today.add(ny_date)

    n = len(trades)
    if n == 0:
        print(f"{name:<28} | N=  0")
        return
    raw_arr = np.array([t[0] for t in trades])
    sp_arr = np.array([t[1] for t in trades])
    net1 = raw_arr - (BASE_COST_PTS / sp_arr)
    net15 = raw_arr - (STRESS_COST_PTS / sp_arr)
    pf1 = m1_audit.calc_pf(net1)
    mdd1 = m1_audit.calc_max_dd_r(net1)
    wr1 = float(np.mean(net1 > 0) * 100.0)
    print(
        f"{name:<28} | N={n:3d} | WR={wr1:4.1f}% | 1.0x: Sum={net1.sum():+6.2f}R E={net1.mean():+.3f}R PF={pf1:.3f} DD={mdd1:5.1f}R | "
        f"1.5x: E={net15.mean():+.3f}R"
    )


def main() -> None:
    candles = load_candles()
    print("=" * 116)
    print("SELECTIVE (~80% FILTERED) AUTOMATED NAS100_NY_MODEL1 TESTS — 2022-2023 REAL M1 (695,694 BARS)")
    print("=" * 116)
    run_filtered(candles, "F1_PDHL_DISP10_FVG3_SL20", pdhl_only=True, require_m15_sfp_close=False, min_disp_pts=10.0, min_fvg_pts=3.0, min_stop_pts=20.0)
    run_filtered(candles, "F2_ALL_POI_M15_SFP_CLOSE", pdhl_only=False, require_m15_sfp_close=True, min_disp_pts=8.0, min_fvg_pts=2.0, min_stop_pts=15.0)
    run_filtered(candles, "F3_PDHL_M15_SFP_SL20", pdhl_only=True, require_m15_sfp_close=True, min_disp_pts=8.0, min_fvg_pts=2.0, min_stop_pts=20.0)
    run_filtered(candles, "F4_HIGH_DISP15_FVG4_SL25", pdhl_only=False, require_m15_sfp_close=False, min_disp_pts=15.0, min_fvg_pts=4.0, min_stop_pts=25.0)
    run_filtered(candles, "F5_AFTER_1000ET_M15_SFP", pdhl_only=False, require_m15_sfp_close=True, min_disp_pts=8.0, min_fvg_pts=2.0, min_stop_pts=20.0, after_1000_only=True)


if __name__ == "__main__":
    main()
