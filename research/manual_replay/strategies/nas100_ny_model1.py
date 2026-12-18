"""NAS100_NY_MODEL1 — Locked Semi-Auto Scanner, Risk Guards, and Hypothetical PAS Evaluator.

Locked Rules (NO extra indicators, NO optimization):
- Instrument: NAS100 / MNQ (or BLIND_NAS100_*), M1 OHLCV, DST-aware America/New_York (ET).
- Zero lookahead: only completed (closed) M1 bars are ever inspected.
- EVENT_FREEZE: CPI, NFP, and FOMC days disabled all day (built-in 2021-2026 + optional CSV).
- Session windows:
    * Lock PDH, PDL, Asia-London High/Low (00:00-09:15 ET) strictly BEFORE 09:15 ET.
      No new levels generated after 09:30 ET.
    * Active alert & entry window: 09:30 - 11:30 ET only.
    * Mandatory flat-out: open position closed at 15:45 ET bar market price.
- Risk & Cost:
    * Fixed 0.40% risk per trade, min stop 12.0 pts, fixed 2.0R TP (no partial/trailing).
    * Max 1 entered (GIRILDI) trade per day; weekly loss <= -3.0R locks the rest of the week.
    * Cost: 2.75 pts base (1.5x stress = 4.125 pts); cost_r = cost_pts / stop_pts.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from manual_replay.adapter.historical_data_adapter import Candle

NY_TZ = ZoneInfo("America/New_York")

# Locked strategy constants
RISK_PERCENT = 0.40
MIN_STOP_PTS = 12.0
FIXED_TP_R = 2.0
MAX_TRADES_PER_DAY = 1
WEEKLY_LOSS_LIMIT_R = -3.0
BASE_COST_PTS = 2.75
STRESS_COST_PTS = 4.125

MODEL1_DECISION_COLUMNS = [
    "blind_id",
    "direction",
    "htf_poi",
    "decision",
    "pass_reason",
    "score_5",
    "stop_pts",
    "raw_r",
    "notes",
]

# Official US BLS CPI & Federal Reserve FOMC dates (2021-2026)
BUILTIN_CPI_DATES: Set[str] = {
    "2021-01-13", "2021-02-10", "2021-03-10", "2021-04-13", "2021-05-12", "2021-06-10",
    "2021-07-13", "2021-08-11", "2021-09-14", "2021-10-13", "2021-11-10", "2021-12-10",
    "2022-01-12", "2022-02-10", "2022-03-10", "2022-04-12", "2022-05-11", "2022-06-10",
    "2022-07-13", "2022-08-10", "2022-09-13", "2022-10-13", "2022-11-10", "2022-12-13",
    "2023-01-12", "2023-02-14", "2023-03-14", "2023-04-12", "2023-05-10", "2023-06-13",
    "2023-07-12", "2023-08-10", "2023-09-13", "2023-10-12", "2023-11-14", "2023-12-12",
    "2024-01-11", "2024-02-13", "2024-03-12", "2024-04-10", "2024-05-15", "2024-06-12",
    "2024-07-11", "2024-08-14", "2024-09-11", "2024-10-10", "2024-11-13", "2024-12-11",
    "2025-01-15", "2025-02-12", "2025-03-12", "2025-04-10", "2025-05-13", "2025-06-11",
    "2025-07-15", "2025-08-12", "2025-09-11", "2025-10-15", "2025-11-13", "2025-12-10",
    "2026-01-14", "2026-02-11", "2026-03-11", "2026-04-14", "2026-05-13", "2026-06-10",
    "2026-07-14", "2026-08-12", "2026-09-11", "2026-10-13", "2026-11-12",
}

BUILTIN_FOMC_DATES: Set[str] = {
    "2021-01-27", "2021-03-17", "2021-04-28", "2021-06-16", "2021-07-28", "2021-09-22", "2021-11-03", "2021-12-15",
    "2022-01-26", "2022-03-16", "2022-05-04", "2022-06-15", "2022-07-27", "2022-09-21", "2022-11-02", "2022-12-14",
    "2023-02-01", "2023-03-22", "2023-05-03", "2023-06-14", "2023-07-26", "2023-09-20", "2023-11-01", "2023-12-13",
    "2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28",
}


def build_nfp_dates(start_year: int = 2021, end_year: int = 2026) -> Set[str]:
    out: Set[str] = set()
    for y in range(start_year, end_year + 1):
        for m in range(1, 13):
            d = date(y, m, 1)
            while d.weekday() != 4:  # First Friday of month
                d += timedelta(days=1)
            out.add(d.isoformat())
    return out


BUILTIN_NFP_DATES: Set[str] = build_nfp_dates()
DEFAULT_BANNED_DATES: Set[str] = BUILTIN_CPI_DATES | BUILTIN_FOMC_DATES | BUILTIN_NFP_DATES


def load_banned_dates(banned_csv: Optional[Path] = None) -> Set[str]:
    """Loads CPI/NFP/FOMC banned dates from built-in calendar plus optional CSV (--banned-csv)."""
    dates = set(DEFAULT_BANNED_DATES)
    if banned_csv is not None and banned_csv.is_file():
        with open(banned_csv, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames:
                date_col = next(
                    (c for c in reader.fieldnames if c.strip().lower() in {"date", "event_date", "ny_date"}),
                    reader.fieldnames[0],
                )
                for row in reader:
                    val = (row.get(date_col) or "").strip()[:10]
                    if len(val) == 10 and val[4] == "-" and val[7] == "-":
                        dates.add(val)
    return dates


def _ny_dt(ts_ms: int) -> datetime:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(NY_TZ)


def _hhmm(dt: datetime) -> int:
    return dt.hour * 100 + dt.minute


@dataclass
class SweepAlert:
    alert_id: str
    ny_date: str
    ny_time: str
    timestamp_ms: int
    level_name: str       # PDH, PDL, ASIA_LONDON_HIGH, ASIA_LONDON_LOW
    level_price: float
    sweep_direction: str  # BEARISH_SWEEP (swept high) | BULLISH_SWEEP (swept low)
    bar_high: float
    bar_low: float
    bar_close: float
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class Nas100NyModel1Scanner:
    """Zero-lookahead semi-automatic scanner and guard engine for NAS100_NY_MODEL1."""

    def __init__(self, symbol: str, banned_csv: Optional[Path] = None):
        self.symbol = symbol.upper()
        self.banned_dates = load_banned_dates(banned_csv)
        self._current_ny_date: Optional[str] = None
        self._prev_day_high: Optional[float] = None
        self._prev_day_low: Optional[float] = None
        self._prev_day_open: Optional[float] = None
        self._running_day_high: Optional[float] = None
        self._running_day_low: Optional[float] = None
        self._running_day_open: Optional[float] = None

        # Pre-09:15 ET accumulators & locked levels for the active NY date
        self._al_high_acc: Optional[float] = None
        self._al_low_acc: Optional[float] = None
        self._asia_high: Optional[float] = None
        self._asia_low: Optional[float] = None
        self._lon_high: Optional[float] = None
        self._lon_low: Optional[float] = None
        self._ny_kz_high: Optional[float] = None
        self._ny_kz_low: Optional[float] = None

        self.locked_levels: Dict[str, Optional[float]] = {
            "PDH": None,
            "PDL": None,
            "PD_OPEN": None,
            "ASIA_LONDON_HIGH": None,
            "ASIA_LONDON_LOW": None,
            "ASIA_HIGH": None,
            "ASIA_LOW": None,
            "LONDON_HIGH": None,
            "LONDON_LOW": None,
        }
        self._levels_locked_for_date: Optional[str] = None
        self._swept_levels_today: Set[str] = set()
        self._session_marks_today: Set[str] = set()
        self.session_events: List[Dict[str, Any]] = []
        self.session_boxes: List[Dict[str, Any]] = []
        self._active_boxes_by_key: Dict[str, Dict[str, Any]] = {}

        # Causal 15m candle builder for clean Swing High/Low & EQH/EQL (Çift Tepe / Çift Dip)
        self._m15_cur_bucket: Optional[int] = None
        self._m15_cur_bar: Optional[Dict[str, float]] = None
        self._m15_closed: List[Dict[str, float]] = []
        self._swing_highs: List[Dict[str, Any]] = []
        self._swing_lows: List[Dict[str, Any]] = []
        self.equal_highs: List[Dict[str, Any]] = []
        self.equal_lows: List[Dict[str, Any]] = []

        # Sequential 5-Step Model-1 Pipeline (HTF POI -> Sweep -> Displacement -> FVG -> 1M FVG Tap)
        self._recent_m1: List[Candle] = []
        self._reset_pipeline()

        self.alerts: List[SweepAlert] = []
        self.event_freeze_today: bool = False

    def _reset_pipeline(self) -> None:
        self._pipe_stage: int = 0
        self._pipe_dir: Optional[str] = None          # "BUY" | "SELL"
        self._pipe_poi: Optional[str] = None
        self._pipe_sweep_bar: Optional[int] = None
        self._pipe_disp_bar: Optional[int] = None
        self._pipe_fvg: Optional[Dict[str, Any]] = None
        self._pipe_tap_bar: Optional[int] = None

        # Daily / weekly guard state
        self._trades_today_by_date: Dict[str, int] = {}
        self._weekly_net_r: Dict[str, float] = {}

    @staticmethod
    def _week_key(ny_date_str: str) -> str:
        d = date.fromisoformat(ny_date_str)
        iso = d.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    def _roll_day(self, new_ny_date: str) -> None:
        if self._current_ny_date is not None and self._running_day_high is not None and self._running_day_low is not None:
            self._prev_day_high = self._running_day_high
            self._prev_day_low = self._running_day_low
            self._prev_day_open = self._running_day_open
        self._current_ny_date = new_ny_date
        self._running_day_high = None
        self._running_day_low = None
        self._running_day_open = None
        self._al_high_acc = None
        self._al_low_acc = None
        self._asia_high = None
        self._asia_low = None
        self._lon_high = None
        self._lon_low = None
        self._ny_kz_high = None
        self._ny_kz_low = None
        self._levels_locked_for_date = None
        self._swept_levels_today = set()
        self._session_marks_today = set()
        self.locked_levels = {
            "PDH": self._prev_day_high,
            "PDL": self._prev_day_low,
            "PD_OPEN": self._prev_day_open,
            "ASIA_LONDON_HIGH": None,
            "ASIA_LONDON_LOW": None,
            "ASIA_HIGH": None,
            "ASIA_LOW": None,
            "LONDON_HIGH": None,
            "LONDON_LOW": None,
        }
        self.event_freeze_today = new_ny_date in self.banned_dates
        self._reset_pipeline()

    def on_closed_m1_candle(self, candle: Candle) -> List[SweepAlert]:
        """Processes a single COMPLETED M1 bar (zero lookahead). Returns any new sweep alerts."""
        dt_open = _ny_dt(candle.timestamp)
        dt_close = _ny_dt(candle.timestamp + 60_000)
        ny_date = dt_open.strftime("%Y-%m-%d")
        hhmm_open = _hhmm(dt_open)
        hhmm_close = _hhmm(dt_close)

        if ny_date != self._current_ny_date:
            self._roll_day(ny_date)

        # Update running full-day open/high/low (for tomorrow's PD_OPEN, PDH, PDL)
        if self._running_day_open is None:
            self._running_day_open = candle.open
        self._running_day_high = candle.high if self._running_day_high is None else max(self._running_day_high, candle.high)
        self._running_day_low = candle.low if self._running_day_low is None else min(self._running_day_low, candle.low)

        # Record session boundary markers for chart visualization
        for target_hhmm, mark_key, label, color in (
            (300, "LON_OPEN", "LON 03:00", "#38bdf8"),
            (930, "NY_OPEN", "NY 09:30", "#22c55e"),
            (1130, "WIN_END", "END 11:30", "#eab308"),
            (1545, "FLAT_1545", "FLAT 15:45", "#94a3b8"),
        ):
            if mark_key not in self._session_marks_today and hhmm_open >= target_hhmm:
                self._session_marks_today.add(mark_key)
                self.session_events.append({
                    "timestamp_ms": candle.timestamp,
                    "ny_date": ny_date,
                    "key": mark_key,
                    "label": label,
                    "color": color,
                })

        # Update causal 15m bars for Swing High/Low & EQH/EQL (Çift Tepe / Çift Dip)
        m15_bucket = (candle.timestamp // 900_000) * 900_000
        if self._m15_cur_bucket is None:
            self._m15_cur_bucket = m15_bucket
            self._m15_cur_bar = {
                "ts": m15_bucket, "open": candle.open, "high": candle.high, "low": candle.low, "close": candle.close
            }
        elif m15_bucket == self._m15_cur_bucket:
            assert self._m15_cur_bar is not None
            self._m15_cur_bar["high"] = max(self._m15_cur_bar["high"], candle.high)
            self._m15_cur_bar["low"] = min(self._m15_cur_bar["low"], candle.low)
            self._m15_cur_bar["close"] = candle.close
        else:
            assert self._m15_cur_bar is not None
            self._on_closed_m15_bar(self._m15_cur_bar)
            self._m15_cur_bucket = m15_bucket
            self._m15_cur_bar = {
                "ts": m15_bucket, "open": candle.open, "high": candle.high, "low": candle.low, "close": candle.close
            }

        # Prune swept EQH/EQL strictly after bar closes
        self.equal_highs = [eq for eq in self.equal_highs if candle.high <= eq["price"]]
        self.equal_lows = [eq for eq in self.equal_lows if candle.low >= eq["price"]]

        # Track separate Asia (00:00-03:00 ET), London (03:00-09:30 ET), and NY KZ (09:30-11:30 ET) boxes & H/L
        if 0 <= hhmm_open < 300:
            self._asia_high = candle.high if self._asia_high is None else max(self._asia_high, candle.high)
            self._asia_low = candle.low if self._asia_low is None else min(self._asia_low, candle.low)
            self.locked_levels["ASIA_HIGH"] = self._asia_high
            self.locked_levels["ASIA_LOW"] = self._asia_low
            self._update_session_box(ny_date, "ASIA", "ASYA", candle.timestamp, self._asia_high, self._asia_low, "rgba(56, 189, 248, 0.12)", "#38bdf8")
        elif 300 <= hhmm_open < 930:
            self._lon_high = candle.high if self._lon_high is None else max(self._lon_high, candle.high)
            self._lon_low = candle.low if self._lon_low is None else min(self._lon_low, candle.low)
            self.locked_levels["LONDON_HIGH"] = self._lon_high
            self.locked_levels["LONDON_LOW"] = self._lon_low
            self._update_session_box(ny_date, "LONDON", "LONDRA", candle.timestamp, self._lon_high, self._lon_low, "rgba(168, 85, 247, 0.12)", "#a855f7")
        elif 930 <= hhmm_open < 1130:
            self._ny_kz_high = candle.high if self._ny_kz_high is None else max(self._ny_kz_high, candle.high)
            self._ny_kz_low = candle.low if self._ny_kz_low is None else min(self._ny_kz_low, candle.low)
            self._update_session_box(ny_date, "NY_KZ", "NY KZ (09:30-11:30)", candle.timestamp, self._ny_kz_high, self._ny_kz_low, "rgba(34, 197, 94, 0.12)", "#22c55e")

        # Accumulate Asia-London High/Low strictly before 09:15 ET
        if hhmm_open < 915:
            self._al_high_acc = candle.high if self._al_high_acc is None else max(self._al_high_acc, candle.high)
            self._al_low_acc = candle.low if self._al_low_acc is None else min(self._al_low_acc, candle.low)

        # Lock levels at 09:15 ET (strictly before 09:30 ET; never updated after 09:30 ET)
        if self._levels_locked_for_date != ny_date and hhmm_close >= 915 and hhmm_open < 930:
            self.locked_levels["PDH"] = self._prev_day_high
            self.locked_levels["PDL"] = self._prev_day_low
            self.locked_levels["PD_OPEN"] = self._prev_day_open
            self.locked_levels["ASIA_LONDON_HIGH"] = self._al_high_acc
            self.locked_levels["ASIA_LONDON_LOW"] = self._al_low_acc
            self._levels_locked_for_date = ny_date

        # Keep last 10 closed M1 bars for causal 3-candle FVG & displacement detection
        self._recent_m1.append(candle)
        if len(self._recent_m1) > 12:
            self._recent_m1 = self._recent_m1[-12:]

        # EVENT_FREEZE: no alerts on CPI/NFP/FOMC days
        if self.event_freeze_today:
            return []

        # Active alert window: strictly 09:30 - 11:30 ET
        if not (930 <= hhmm_open < 1130):
            return []

        # Step 1 (HTF POI): locked levels exist in active window
        has_poi = any(
            self.locked_levels.get(k) is not None
            for k in ("PDH", "PDL", "ASIA_LONDON_HIGH", "ASIA_LONDON_LOW")
        )
        if has_poi and self._pipe_stage < 1:
            self._pipe_stage = 1

        new_alerts: List[SweepAlert] = []
        high_levels = [("PDH", self.locked_levels["PDH"]), ("ASIA_LONDON_HIGH", self.locked_levels["ASIA_LONDON_HIGH"])]
        low_levels = [("PDL", self.locked_levels["PDL"]), ("ASIA_LONDON_LOW", self.locked_levels["ASIA_LONDON_LOW"])]

        for lvl_name, lvl_px in high_levels:
            if lvl_px is not None and lvl_name not in self._swept_levels_today and candle.high > lvl_px:
                self._swept_levels_today.add(lvl_name)
                if self._pipe_stage >= 1:
                    self._pipe_stage = max(self._pipe_stage, 2)
                    self._pipe_dir = "SELL"
                    self._pipe_poi = lvl_name
                    self._pipe_sweep_bar = candle.timestamp
                alert = SweepAlert(
                    alert_id=f"{ny_date}_{lvl_name}_{candle.timestamp}",
                    ny_date=ny_date,
                    ny_time=dt_open.strftime("%H:%M ET"),
                    timestamp_ms=candle.timestamp,
                    level_name=lvl_name,
                    level_price=round(lvl_px, 2),
                    sweep_direction="BEARISH_SWEEP",
                    bar_high=candle.high,
                    bar_low=candle.low,
                    bar_close=candle.close,
                    message=f"SWEEP {lvl_name} ({lvl_px:.2f}) @ {dt_open.strftime('%H:%M ET')} — Model-1 Short kontrol et",
                )
                self.alerts.append(alert)
                new_alerts.append(alert)

        for lvl_name, lvl_px in low_levels:
            if lvl_px is not None and lvl_name not in self._swept_levels_today and candle.low < lvl_px:
                self._swept_levels_today.add(lvl_name)
                if self._pipe_stage >= 1:
                    self._pipe_stage = max(self._pipe_stage, 2)
                    self._pipe_dir = "BUY"
                    self._pipe_poi = lvl_name
                    self._pipe_sweep_bar = candle.timestamp
                alert = SweepAlert(
                    alert_id=f"{ny_date}_{lvl_name}_{candle.timestamp}",
                    ny_date=ny_date,
                    ny_time=dt_open.strftime("%H:%M ET"),
                    timestamp_ms=candle.timestamp,
                    level_name=lvl_name,
                    level_price=round(lvl_px, 2),
                    sweep_direction="BULLISH_SWEEP",
                    bar_high=candle.high,
                    bar_low=candle.low,
                    bar_close=candle.close,
                    message=f"SWEEP {lvl_name} ({lvl_px:.2f}) @ {dt_open.strftime('%H:%M ET')} — Model-1 Long kontrol et",
                )
                self.alerts.append(alert)
                new_alerts.append(alert)

        # Sequential Step 3 (Displacement) -> Step 4 (FVG) -> Step 5 (1M FVG Tap)
        rng = candle.high - candle.low
        body = abs(candle.close - candle.open)
        is_disp = (rng >= 5.0) and (rng > 0) and ((body / rng) >= 0.55)

        if self._pipe_stage == 2 and self._pipe_dir is not None and is_disp:
            if (self._pipe_dir == "SELL" and candle.close < candle.open) or (
                self._pipe_dir == "BUY" and candle.close > candle.open
            ):
                self._pipe_stage = 3
                self._pipe_disp_bar = candle.timestamp

        if self._pipe_stage == 3 and len(self._recent_m1) >= 3 and self._pipe_dir is not None:
            c0, c1, c2 = self._recent_m1[-3], self._recent_m1[-2], self._recent_m1[-1]
            if self._pipe_dir == "SELL" and c0.low > c2.high and (c0.low - c2.high) >= 1.5:
                self._pipe_stage = 4
                self._pipe_fvg = {"direction": "SELL", "top": c0.low, "bottom": c2.high, "start_ms": c0.timestamp}
            elif self._pipe_dir == "BUY" and c0.high < c2.low and (c2.low - c0.high) >= 1.5:
                self._pipe_stage = 4
                self._pipe_fvg = {"direction": "BUY", "top": c2.low, "bottom": c0.high, "start_ms": c0.timestamp}

        if self._pipe_stage == 4 and self._pipe_fvg is not None:
            fvg_top = self._pipe_fvg["top"]
            fvg_bot = self._pipe_fvg["bottom"]
            if self._pipe_dir == "SELL" and candle.high >= fvg_bot and candle.close <= fvg_top and candle.close < candle.open:
                self._pipe_stage = 5
                self._pipe_tap_bar = candle.timestamp
            elif self._pipe_dir == "BUY" and candle.low <= fvg_top and candle.close >= fvg_bot and candle.close > candle.open:
                self._pipe_stage = 5
                self._pipe_tap_bar = candle.timestamp

        return new_alerts

    def is_force_close_bar(self, candle: Candle) -> bool:
        """True on or after 15:45 ET — open positions must be flattened at market."""
        dt_open = _ny_dt(candle.timestamp)
        return _hhmm(dt_open) >= 1545

    def validate_manual_order(
        self,
        current_time_ms: int,
        direction: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
    ) -> None:
        """Enforces locked NAS100_NY_MODEL1 rules before accepting a manual order."""
        dt_ny = _ny_dt(current_time_ms)
        ny_date = dt_ny.strftime("%Y-%m-%d")
        hhmm = _hhmm(dt_ny)

        if ny_date in self.banned_dates:
            raise ValueError(f"EVENT_FREEZE aktif ({ny_date} CPI/NFP/FOMC günü) — işlem yasak.")
        if not (930 <= hhmm < 1130):
            raise ValueError(f"Giriş penceresi kapalı ({dt_ny.strftime('%H:%M ET')}). Sadece 09:30–11:30 ET arası giriş yapılabilir.")

        wk = self._week_key(ny_date)
        if self._weekly_net_r.get(wk, 0.0) <= WEEKLY_LOSS_LIMIT_R:
            raise ValueError(f"Haftalık -3.0R zarar kilidi aktif ({wk}: {self._weekly_net_r[wk]:+.2f}R).")
        if self._trades_today_by_date.get(ny_date, 0) >= MAX_TRADES_PER_DAY:
            raise ValueError(f"Günlük maksimum 1 işlem sınırına ulaşıldı ({ny_date}).")

        stop_pts = abs(entry_price - stop_loss)
        if stop_pts < MIN_STOP_PTS - 1e-9:
            raise ValueError(f"Stop mesafesi minimum {MIN_STOP_PTS:.1f} puan olmalı (mevcut: {stop_pts:.2f} puan).")

        tp_pts = abs(take_profit - entry_price)
        if abs((tp_pts / stop_pts) - FIXED_TP_R) > 0.05:
            raise ValueError(f"Take-Profit sabit {FIXED_TP_R:.1f}R olmalı (mevcut: {tp_pts / stop_pts:.2f}R).")

    def record_entered_trade(self, ny_date: str, net_r: Optional[float] = None) -> None:
        self._trades_today_by_date[ny_date] = self._trades_today_by_date.get(ny_date, 0) + 1
        if net_r is not None:
            wk = self._week_key(ny_date)
            self._weekly_net_r[wk] = self._weekly_net_r.get(wk, 0.0) + float(net_r)

    def record_closed_trade_r(self, ny_date: str, net_r: float) -> None:
        wk = self._week_key(ny_date)
        self._weekly_net_r[wk] = self._weekly_net_r.get(wk, 0.0) + float(net_r)

    @staticmethod
    def compute_hypothetical_raw_r(
        m1_candles: List[Candle],
        entry_time_ms: int,
        direction: str,
        entry_price: float,
        stop_pts: float,
    ) -> float:
        """
        Computes hypothetical raw_r (before cost) for a PAS (or GIRILDI) setup using
        exact SL / fixed 2R TP / 15:45 ET mandatory close on subsequent M1 bars.
        Same-bar SL/TP conflict resolved conservatively as SL-first (-1.0R).
        """
        if stop_pts <= 0:
            return 0.0
        is_long = direction.upper() in {"BUY", "LONG"}
        sl_px = entry_price - stop_pts if is_long else entry_price + stop_pts
        tp_px = entry_price + FIXED_TP_R * stop_pts if is_long else entry_price - FIXED_TP_R * stop_pts
        entry_ny_date = _ny_dt(entry_time_ms).strftime("%Y-%m-%d")

        last_px = entry_price
        for c in m1_candles:
            if c.timestamp < entry_time_ms:
                continue
            dt_c = _ny_dt(c.timestamp)
            if dt_c.strftime("%Y-%m-%d") != entry_ny_date:
                break
            last_px = c.close
            if is_long:
                if c.low <= sl_px:
                    return -1.0
                if c.high >= tp_px:
                    return FIXED_TP_R
            else:
                if c.high >= sl_px:
                    return -1.0
                if c.low <= tp_px:
                    return FIXED_TP_R
            if _hhmm(dt_c) >= 1545:
                return round(((c.open - entry_price) if is_long else (entry_price - c.open)) / stop_pts, 4)

        return round(((last_px - entry_price) if is_long else (entry_price - last_px)) / stop_pts, 4)

    def get_state(self, current_time_ms: int) -> Dict[str, Any]:
        dt_ny = _ny_dt(current_time_ms)
        ny_date = dt_ny.strftime("%Y-%m-%d")
        hhmm = _hhmm(dt_ny)
        wk = self._week_key(ny_date)
        weekly_r = round(self._weekly_net_r.get(wk, 0.0), 3)
        trades_today = self._trades_today_by_date.get(ny_date, 0)
        return {
            "strategy_id": "NAS100_NY_MODEL1",
            "ny_date": ny_date,
            "ny_time_et": dt_ny.strftime("%Y-%m-%d %H:%M ET"),
            "in_entry_window": (930 <= hhmm < 1130) and (not self.event_freeze_today),
            "event_freeze": self.event_freeze_today,
            "levels_locked": self._levels_locked_for_date == ny_date,
            "locked_levels": dict(self.locked_levels),
            "equal_highs": list(self.equal_highs[-6:]),
            "equal_lows": list(self.equal_lows[-6:]),
            "session_boxes": list(self.session_boxes[-12:]),
            "model1_pipeline": {
                "score": self._pipe_stage,
                "direction": self._pipe_dir,
                "poi_name": self._pipe_poi,
                "fvg": self._pipe_fvg,
                "steps": [
                    {"step": 1, "label": "1. HTF POI", "done": self._pipe_stage >= 1},
                    {"step": 2, "label": "2. Sweep", "done": self._pipe_stage >= 2},
                    {"step": 3, "label": "3. Displacement", "done": self._pipe_stage >= 3},
                    {"step": 4, "label": "4. FVG", "done": self._pipe_stage >= 4},
                    {"step": 5, "label": "5. 1M FVG Tepkisi", "done": self._pipe_stage >= 5},
                ],
            },
            "trades_today": trades_today,
            "daily_locked": trades_today >= MAX_TRADES_PER_DAY,
            "weekly_key": wk,
            "weekly_net_r": weekly_r,
            "weekly_locked": weekly_r <= WEEKLY_LOSS_LIMIT_R,
            "rules": {
                "risk_percent": RISK_PERCENT,
                "min_stop_pts": MIN_STOP_PTS,
                "fixed_tp_r": FIXED_TP_R,
                "base_cost_pts": BASE_COST_PTS,
                "stress_cost_pts": STRESS_COST_PTS,
            },
            "recent_alerts": [a.to_dict() for a in self.alerts[-20:]],
            "all_alerts": [a.to_dict() for a in self.alerts[-100:]],
            "session_events": self.session_events[-60:],
            "total_alerts": len(self.alerts),
        }

    def _update_session_box(
        self,
        ny_date: str,
        sess_key: str,
        label: str,
        ts_ms: int,
        high: float,
        low: float,
        fill_color: str,
        border_color: str,
    ) -> None:
        box_id = f"{ny_date}_{sess_key}"
        box = self._active_boxes_by_key.get(box_id)
        if box is None:
            box = {
                "id": box_id,
                "ny_date": ny_date,
                "label": label,
                "start_ms": ts_ms,
                "end_ms": ts_ms + 60_000,
                "high": high,
                "low": low,
                "fill_color": fill_color,
                "border_color": border_color,
            }
            self._active_boxes_by_key[box_id] = box
            self.session_boxes.append(box)
        else:
            box["end_ms"] = ts_ms + 60_000
            box["high"] = high
            box["low"] = low

    def _on_closed_m15_bar(self, bar: Dict[str, float]) -> None:
        """Causal 2-bar left/right M15 pivot detection + EQH/EQL (Çift Tepe / Çift Dip <= 8 pts)."""
        self._m15_closed.append(bar)
        if len(self._m15_closed) > 300:
            self._m15_closed = self._m15_closed[-300:]
        if len(self._m15_closed) < 5:
            return
        mid = self._m15_closed[-3]
        left = self._m15_closed[-5:-3]
        right = self._m15_closed[-2:]
        tol = 8.0  # NAS100 equal high/low tolerance in points

        if all(mid["high"] > x["high"] for x in left + right):
            for prev in self._swing_highs[-10:]:
                if abs(mid["high"] - prev["price"]) <= tol:
                    eq_px = max(mid["high"], prev["price"])
                    self.equal_highs.append({"price": eq_px, "ts_ms": mid["ts"], "label": "EQH (Çift Tepe)"})
                    break
            self._swing_highs.append({"price": mid["high"], "ts": mid["ts"]})
            self._swing_highs = self._swing_highs[-30:]

        if all(mid["low"] < x["low"] for x in left + right):
            for prev in self._swing_lows[-10:]:
                if abs(mid["low"] - prev["price"]) <= tol:
                    eq_px = min(mid["low"], prev["price"])
                    self.equal_lows.append({"price": eq_px, "ts_ms": mid["ts"], "label": "EQL (Çift Dip)"})
                    break
            self._swing_lows.append({"price": mid["low"], "ts": mid["ts"]})
            self._swing_lows = self._swing_lows[-30:]
