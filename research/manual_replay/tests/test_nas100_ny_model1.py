"""Smoke & unit tests for NAS100_NY_MODEL1 scanner, blind pack generator, dual logging, and PASS/KILL audit."""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for p in (str(REPO_ROOT / "research"), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from manual_replay.adapter.historical_data_adapter import Candle, HistoricalDataAdapter
from manual_replay.session.session_store import ReplaySession
from manual_replay.strategies.nas100_ny_model1 import Nas100NyModel1Scanner
from manual_replay.strategies.registry import DEFAULT_ACTIVE_STRATEGY, STRATEGY_REGISTRY, get_active_strategy_id
import prepare_blind_nas100_pack as blind_gen
import audit_nas100_model1 as m1_audit

NY_TZ = ZoneInfo("America/New_York")


def _make_day_bars(ny_day: str, base_px: float = 15000.0, sweep_high_at_0945: float | None = None):
    y, m, d = map(int, ny_day.split("-"))
    bars = []
    # Generate 00:00 ET .. 16:00 ET M1 bars
    start_ny = datetime(y, m, d, 0, 0, tzinfo=NY_TZ)
    for mins in range(0, 16 * 60 + 1):
        dt_ny = start_ny + timedelta(minutes=mins)
        ts_ms = int(dt_ny.astimezone(timezone.utc).timestamp() * 1000)
        o = base_px
        h = base_px + 5.0
        l = base_px - 5.0
        c = base_px + 1.0
        if sweep_high_at_0945 is not None and dt_ny.hour == 9 and dt_ny.minute == 45:
            h = sweep_high_at_0945
            c = base_px - 2.0
        bars.append({"timestamp": ts_ms, "open": o, "high": h, "low": l, "close": c})
    return bars


def test_registry_defaults_to_nas100_model1():
    assert DEFAULT_ACTIVE_STRATEGY == "NAS100_NY_MODEL1"
    assert get_active_strategy_id() == "NAS100_NY_MODEL1"
    assert STRATEGY_REGISTRY["NAS100_NY_MODEL1"]["enabled"] is True
    assert STRATEGY_REGISTRY["BEGONYA_LEGACY"]["enabled"] is False


def test_scanner_locks_levels_alerts_sweep_and_freezes_cpi():
    # 2023-05-09 (normal) -> 2023-05-10 (CPI banned) -> 2023-05-11 (normal, sweep PDH)
    sc = Nas100NyModel1Scanner("NAS100")
    day1 = _make_day_bars("2023-05-09", base_px=15000.0)
    for b in day1:
        sc.on_closed_m1_candle(Candle(**b))

    # CPI day: EVENT_FREEZE must suppress alerts even on huge sweep
    day_cpi = _make_day_bars("2023-05-10", base_px=15000.0, sweep_high_at_0945=15100.0)
    cpi_alerts = []
    for b in day_cpi:
        cpi_alerts.extend(sc.on_closed_m1_candle(Candle(**b)))
    assert sc.event_freeze_today is True
    assert len(cpi_alerts) == 0

    # Normal day: sweep above PDH/ALH at 09:45 ET must fire alert
    day3 = _make_day_bars("2023-05-11", base_px=15000.0, sweep_high_at_0945=15200.0)
    d3_alerts = []
    for b in day3:
        d3_alerts.extend(sc.on_closed_m1_candle(Candle(**b)))
    assert sc.event_freeze_today is False
    assert len(d3_alerts) >= 1
    assert any(a.level_name in {"PDH", "ASIA_LONDON_HIGH"} for a in d3_alerts)


def test_session_model1_guards_force_close_and_dual_logging(tmp_path: Path):
    bars = _make_day_bars("2050-01-06", base_px=15000.0) + _make_day_bars("2050-01-07", base_px=15000.0, sweep_high_at_0945=15050.0)
    (tmp_path / "BLIND_NAS100_001_1m.json").write_text(json.dumps(bars), encoding="utf-8")
    adapter = HistoricalDataAdapter(search_paths=[tmp_path])
    sess = ReplaySession("BLIND_NAS100_001", initial_balance=10000.0, data_adapter=adapter)

    # Advance to 09:46 ET on 2050-01-07 (after 09:45 sweep bar closes)
    t_0946 = int(datetime(2050, 1, 7, 9, 46, tzinfo=NY_TZ).astimezone(timezone.utc).timestamp() * 1000)
    snap = sess.advance_to(t_0946)
    assert snap["model1_scanner"]["in_entry_window"] is True
    assert snap["model1_scanner"]["total_alerts"] >= 1

    # Min stop < 12 pts must be rejected
    with pytest.raises(ValueError, match="minimum 12.0"):
        sess.place_manual_order("MARKET", "SELL", 15000.0, 15005.0, 14990.0)

    # Valid SELL order (stop=20 pts, TP=40 pts = 2R)
    sess.place_manual_order("MARKET", "SELL", 15000.0, 15020.0, 14960.0)
    assert sess.engine.open_position is not None

    # Second trade same day must be blocked
    with pytest.raises(ValueError, match="maksimum 1"):
        sess.place_manual_order("MARKET", "BUY", 15000.0, 14980.0, 15040.0)

    # Advance to 15:50 ET -> mandatory 15:45 ET force close must flatten position
    t_1550 = int(datetime(2050, 1, 7, 15, 50, tzinfo=NY_TZ).astimezone(timezone.utc).timestamp() * 1000)
    sess.advance_to(t_1550)
    assert sess.engine.open_position is None

    # Dual logging (GIRILDI + PAS) & CSV export
    r1 = sess.log_model1_decision("BLIND_NAS100_001", "SELL", "PDH", "GIRILDI", "", 5, 20.0, 2.0, "clean")
    r2 = sess.log_model1_decision("BLIND_NAS100_001", "BUY", "PDL", "PAS", "weak displacement", 2, 15.0, None, "skipped")
    assert r1["decision"] == "GIRILDI"
    assert r2["decision"] == "PAS"
    csv_out = sess.export_model1_decisions_csv(tmp_path / "decisions.csv")
    assert csv_out.is_file()


def test_blind_pack_generator_and_audit_gates(tmp_path: Path):
    # Create 6 consecutive non-news weekdays in Jan 2022 + 1 sealed 2024-07-02 day
    days = ["2022-01-03", "2022-01-04", "2022-01-05", "2022-01-06", "2022-01-10", "2022-01-11", "2024-07-02"]
    all_bars = []
    for d in days:
        all_bars.extend(_make_day_bars(d, base_px=15000.0))
    src = tmp_path / "NAS100_1m.json"
    src.write_text(json.dumps(all_bars), encoding="utf-8")

    out_dir = tmp_path / "packs"
    sealed = blind_gen.prepare_blind_packs(src, out_dir, count=2, seed=42)
    assert sealed.is_file()
    with open(sealed, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert all(r["real_target_date"] < "2024-07-01" for r in rows)
    assert all(r["masked_target_date"] == "2050-01-07" for r in rows)

    # Audit PASS case
    pass_csv = tmp_path / "pass.csv"
    with open(pass_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["blind_id", "direction", "htf_poi", "decision", "pass_reason", "score_5", "stop_pts", "raw_r", "notes"])
        for i in range(60):
            raw_r = 2.0 if (i % 2 == 0) else -1.0  # E_raw = +0.50R, cost_1x = 2.75/20 = 0.1375R -> E_1x = +0.3625R
            w.writerow([f"B{i:03d}", "BUY", "PDL", "GIRILDI", "", 4, 20.0, raw_r, ""])
        for i in range(30):
            w.writerow([f"P{i:03d}", "SELL", "PDH", "PAS", "chop", 1, 20.0, -0.5, ""])
    assert m1_audit.audit_csv(pass_csv) is True
