"""Fetch real Dukascopy NAS100 (USATECH.IDX-USD) M1 BID candles for 2021-12-20 .. 2023-12-31 ONLY."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import dukascopy_python as dp
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = REPO_ROOT / "research" / "manual_replay" / "blind_packs" / "_source_NAS100_M1_2022_2023.npz"
START_DT = datetime(2021, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
END_DT = datetime(2023, 12, 31, 23, 59, 59, tzinfo=timezone.utc)


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if OUT_PATH.is_file():
        print(f"[SKIP] Already cached: {OUT_PATH}")
        return
    print(f"[FETCH] NAS100 (USATECH.IDX-USD) M1 BID {START_DT.date()} -> {END_DT.date()} ...")
    candles = list(dp.fetch_candles("USATECH.IDX-USD", 1, dp.TimeUnit.MINUTE, dp.OfferSide.BID, START_DT, END_DT))
    start_ms = int(START_DT.timestamp() * 1000)
    end_ms = int(END_DT.timestamp() * 1000)
    t_ms, op, hi, lo, cl = [], [], [], [], []
    for c in candles:
        ts = int(c.timestamp.timestamp() * 1000)
        if ts < start_ms or ts > end_ms:
            continue
        t_ms.append(ts)
        op.append(float(c.open))
        hi.append(float(c.high))
        lo.append(float(c.low))
        cl.append(float(c.close))
    np.savez_compressed(
        OUT_PATH,
        rawTimeMs=np.array(t_ms, dtype=np.int64),
        open=np.array(op, dtype=np.float64),
        high=np.array(hi, dtype=np.float64),
        low=np.array(lo, dtype=np.float64),
        close=np.array(cl, dtype=np.float64),
    )
    print(f"[SAVED] {OUT_PATH} ({len(t_ms)} M1 bars)")


if __name__ == "__main__":
    main()
