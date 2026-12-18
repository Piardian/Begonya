"""Prepare Blind NAS100 M1 Replay Packs (2022-01-01 to 2023-12-31 ONLY; 2024-07-01+ STRICTLY SEALED).

Selects 100 random non-news (non-CPI/NFP/FOMC) full trading days with seed=42,
prepends 4 preceding trading days for H1/M15 context & PDH/PDL, masks dates to
fake week 2050-01-03 (Mon) -> 2050-01-07 (Fri) preserving exact America/New_York HH:MM,
outputs manual_replay-compatible JSON files, and writes real dates ONLY to blind_key_SEALED.csv.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from manual_replay.strategies.nas100_ny_model1 import load_banned_dates

NY_TZ = ZoneInfo("America/New_York")
SEALED_CUTOFF_DATE = "2024-07-01"
WINDOW_START_DATE = "2022-01-01"
WINDOW_END_DATE = "2023-12-31"
MASKED_WEEK_DATES = [
    date(2050, 1, 3),  # Mon (context -4)
    date(2050, 1, 4),  # Tue (context -3)
    date(2050, 1, 5),  # Wed (context -2)
    date(2050, 1, 6),  # Thu (context -1 / PDH-PDL)
    date(2050, 1, 7),  # Fri (TARGET DAY)
]


def load_m1_source(path: Path) -> List[Dict[str, float]]:
    """Loads M1 OHLCV from .json, .csv, .parquet, or .npz into [{timestamp, open, high, low, close}]."""
    suf = path.suffix.lower()
    rows: List[Dict[str, float]] = []

    if suf == ".json":
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        for item in raw:
            ts = int(item["timestamp"])
            if ts < 100_000_000_000:
                ts *= 1000
            rows.append({
                "timestamp": ts,
                "open": float(item["open"]),
                "high": float(item["high"]),
                "low": float(item["low"]),
                "close": float(item["close"]),
            })
    elif suf == ".npz":
        z = np.load(path)
        ts_key = "rawTimeMs" if "rawTimeMs" in z else ("timestamp" if "timestamp" in z else "t")
        ts_arr = z[ts_key].astype(np.int64)
        o_arr, h_arr, l_arr, c_arr = z["open"], z["high"], z["low"], z["close"]
        for i in range(len(ts_arr)):
            ts = int(ts_arr[i])
            if ts < 100_000_000_000:
                ts *= 1000
            rows.append({
                "timestamp": ts,
                "open": float(o_arr[i]),
                "high": float(h_arr[i]),
                "low": float(l_arr[i]),
                "close": float(c_arr[i]),
            })
    elif suf in {".csv", ".parquet"}:
        df = pd.read_csv(path) if suf == ".csv" else pd.read_parquet(path)
        cols = {c.lower(): c for c in df.columns}
        tcol = next(cols[k] for k in ("timestamp", "rawtimems", "time", "datetime", "date") if k in cols)
        if np.issubdtype(df[tcol].dtype, np.number):
            ts_series = df[tcol].astype(np.int64)
            if ts_series.median() < 100_000_000_000:
                ts_series = ts_series * 1000
        else:
            ts_series = (pd.to_datetime(df[tcol], utc=True).astype("int64") // 1_000_000)
        o_s, h_s, l_s, c_s = df[cols["open"]].values, df[cols["high"]].values, df[cols["low"]].values, df[cols["close"]].values
        for i in range(len(df)):
            rows.append({
                "timestamp": int(ts_series.iloc[i]),
                "open": float(o_s[i]),
                "high": float(h_s[i]),
                "low": float(l_s[i]),
                "close": float(c_s[i]),
            })
    else:
        raise ValueError(f"Unsupported input format: {path}")

    rows.sort(key=lambda r: r["timestamp"])
    # Deduplicate by timestamp
    dedup: List[Dict[str, float]] = []
    last_ts = -1
    for r in rows:
        if r["timestamp"] != last_ts:
            dedup.append(r)
            last_ts = r["timestamp"]
    return dedup


def resample_bars(m1_bars: List[Dict[str, float]], interval_ms: int) -> List[Dict[str, float]]:
    buckets: Dict[int, List[Dict[str, float]]] = defaultdict(list)
    for b in m1_bars:
        b_ts = (int(b["timestamp"]) // interval_ms) * interval_ms
        buckets[b_ts].append(b)
    out = []
    for b_ts in sorted(buckets.keys()):
        grp = buckets[b_ts]
        out.append({
            "timestamp": b_ts,
            "open": grp[0]["open"],
            "high": max(x["high"] for x in grp),
            "low": min(x["low"] for x in grp),
            "close": grp[-1]["close"],
        })
    return out


def prepare_blind_packs(
    input_path: Path,
    out_dir: Path,
    count: int = 100,
    seed: int = 42,
    banned_csv: Path | None = None,
) -> Path:
    banned_dates = load_banned_dates(banned_csv)
    raw_bars = load_m1_source(input_path)

    # Group strictly by NY calendar date and enforce hard cutoff < 2024-07-01
    by_ny_date: Dict[str, List[Tuple[datetime, Dict[str, float]]]] = defaultdict(list)
    for b in raw_bars:
        dt_ny = datetime.fromtimestamp(b["timestamp"] / 1000.0, tz=timezone.utc).astimezone(NY_TZ)
        d_str = dt_ny.strftime("%Y-%m-%d")
        if d_str >= SEALED_CUTOFF_DATE:
            continue  # Strictly sealed holdout — never touch!
        if dt_ny.weekday() < 5:
            by_ny_date[d_str].append((dt_ny, b))

    all_days = sorted(by_ny_date.keys())
    # Eligible target days: 2022-01-01..2023-12-31, not in banned_dates, has >= 4 preceding trading days,
    # and covers core NY session (at least 09:30..15:45 ET -> >= 300 M1 bars).
    eligible_indices: List[int] = []
    for idx, d_str in enumerate(all_days):
        if idx < 4:
            continue
        if not (WINDOW_START_DATE <= d_str <= WINDOW_END_DATE):
            continue
        if d_str in banned_dates:
            continue
        day_bars = by_ny_date[d_str]
        hhmms = {dt.hour * 100 + dt.minute for dt, _ in day_bars}
        if len(day_bars) >= 300 and (930 in hhmms) and (1545 in hhmms):
            eligible_indices.append(idx)

    if not eligible_indices:
        raise RuntimeError(
            f"No eligible full trading days found in {WINDOW_START_DATE}..{WINDOW_END_DATE} from {input_path}."
        )

    rng = random.Random(seed)
    chosen_n = min(count, len(eligible_indices))
    selected_indices = sorted(rng.sample(eligible_indices, chosen_n))

    out_dir.mkdir(parents=True, exist_ok=True)
    sealed_key_path = out_dir / "blind_key_SEALED.csv"
    key_rows = []

    for pack_num, target_idx in enumerate(selected_indices, start=1):
        blind_id = f"BLIND_NAS100_{pack_num:03d}"
        five_days = all_days[target_idx - 4 : target_idx + 1]
        masked_m1: List[Dict[str, float]] = []

        for day_offset, real_d in enumerate(five_days):
            fake_d = MASKED_WEEK_DATES[day_offset]
            for dt_ny, bar in by_ny_date[real_d]:
                masked_dt_ny = datetime(
                    fake_d.year, fake_d.month, fake_d.day,
                    dt_ny.hour, dt_ny.minute, 0,
                    tzinfo=NY_TZ,
                )
                masked_ts_ms = int(masked_dt_ny.astimezone(timezone.utc).timestamp() * 1000)
                masked_m1.append({
                    "timestamp": masked_ts_ms,
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                })

        masked_m1.sort(key=lambda x: x["timestamp"])
        # Write M1, M15, H1 for seamless manual_replay loading
        with open(out_dir / f"{blind_id}_1m.json", "w", encoding="utf-8") as f:
            json.dump(masked_m1, f)
        with open(out_dir / f"{blind_id}_15m.json", "w", encoding="utf-8") as f:
            json.dump(resample_bars(masked_m1, 15 * 60_000), f)
        with open(out_dir / f"{blind_id}_1h.json", "w", encoding="utf-8") as f:
            json.dump(resample_bars(masked_m1, 60 * 60_000), f)

        key_rows.append({
            "blind_id": blind_id,
            "real_target_date": five_days[-1],
            "context_start_date": five_days[0],
            "masked_target_date": MASKED_WEEK_DATES[-1].isoformat(),
            "bar_count": len(masked_m1),
        })

    with open(sealed_key_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["blind_id", "real_target_date", "context_start_date", "masked_target_date", "bar_count"],
        )
        writer.writeheader()
        writer.writerows(key_rows)

    print(f"Prepared {len(key_rows)} blind packs in {out_dir} (seed={seed}). Sealed key: {sealed_key_path}")
    return sealed_key_path


def main() -> None:
    ap = argparse.ArgumentParser(description="Prepare blind NAS100 M1 replay packs (2022-2023 only).")
    ap.add_argument("--input", required=True, type=Path, help="Path to NAS100 M1 OHLCV file (.json/.csv/.parquet/.npz)")
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "research" / "manual_replay" / "blind_packs")
    ap.add_argument("--count", type=int, default=100, help="Number of random target days (default: 100)")
    ap.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    ap.add_argument("--banned-csv", type=Path, default=None, help="Optional macro news CSV (CPI/NFP/FOMC dates)")
    args = ap.parse_args()
    prepare_blind_packs(args.input, args.out_dir, count=args.count, seed=args.seed, banned_csv=args.banned_csv)


if __name__ == "__main__":
    main()
