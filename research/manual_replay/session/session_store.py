"""
Begonya Manual Replay - Session Store and Event Log
===================================================
Manages complete manual replay sessions, persistence, and deterministic verification.
Guarantees:
- Every user and clock action is appended to an immutable event log.
- Full session state can be serialized to disk and reloaded.
- Replaying the event sequence over the same dataset produces 100% deterministic results.
"""

from __future__ import annotations

import bisect
import json
import logging
import math
import os
import uuid
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from manual_replay.adapter.historical_data_adapter import HistoricalDataAdapter, DatasetManifest
from manual_replay.timeline.replay_clock import ReplayClock
from manual_replay.simulator.execution_engine import ExecutionEngine, ManualOrder, TradeRecord
from manual_replay.simulator.cost_profile import CostProfile, get_cost_profile
from manual_replay.macro.pit_macro_adapter import PitMacroAdapter, MacroSnapshot
from manual_replay.strategies.registry import get_active_strategy_id
from manual_replay.strategies.nas100_ny_model1 import (
    MODEL1_DECISION_COLUMNS,
    Nas100NyModel1Scanner,
    RISK_PERCENT as MODEL1_RISK_PERCENT,
)

logger = logging.getLogger("Begonya.ManualReplay.SessionStore")

DEFAULT_SESSION_DIR = Path(os.environ.get("BEGONYA_REPLAY_SESSION_DIR", str(Path.home() / ".begonya" / "manual_replay" / "saved_sessions")))


class ReplaySession:
    """An active or saved manual replay session."""

    def __init__(
        self,
        symbol: str,
        initial_balance: float = 10000.0,
        session_id: Optional[str] = None,
        data_adapter: Optional[HistoricalDataAdapter] = None,
        cost_profile: Optional[CostProfile] = None,
        strategy_id: Optional[str] = None,
        banned_csv: Optional[Path] = None,
    ):
        self.symbol = symbol.replace("/", "").replace("-", "").upper()
        if not self.symbol:
            raise ValueError("symbol must not be empty")
        if not isinstance(initial_balance, (int, float)) or not math.isfinite(float(initial_balance)) or initial_balance <= 0:
            raise ValueError("initial_balance must be a finite number greater than zero")
        self.session_id = session_id or f"session_{self.symbol}_{uuid.uuid4().hex[:8]}"
        self.initial_balance = float(initial_balance)
        self.created_at_iso = datetime.now(timezone.utc).isoformat()
        self.strategy_id = (strategy_id or get_active_strategy_id()).upper()

        self.data_adapter = data_adapter or HistoricalDataAdapter()
        self.manifest = self.data_adapter.prepare_dataset(self.symbol)
        if "1m" not in self.manifest.timeframes:
            raise ValueError(f"M1 historical data is required for manual order execution on {self.symbol}")
        self.clock = ReplayClock(self.data_adapter, self.symbol)
        self._m1_candles = self.data_adapter.get_candles(self.symbol, "1m")
        self._m1_close_times = [c.timestamp + 60_000 for c in self._m1_candles]
        self.cost_profile = cost_profile or get_cost_profile(self.symbol)
        self.engine = ExecutionEngine(self.symbol, initial_balance=initial_balance, cost_profile=self.cost_profile)
        self.macro_adapter = PitMacroAdapter()

        # Activate NAS100_NY_MODEL1 scanner only on NAS100/MNQ/BLIND_NAS100_* symbols
        is_nas100_sym = self.symbol in {"NAS100", "MNQ"} or self.symbol.startswith("BLIND_NAS100")
        self.scanner: Optional[Nas100NyModel1Scanner] = (
            Nas100NyModel1Scanner(self.symbol, banned_csv=banned_csv)
            if (self.strategy_id == "NAS100_NY_MODEL1" and is_nas100_sym)
            else None
        )
        self.model1_decisions: List[Dict[str, Any]] = []

    def advance_bar(self, timeframe: str = "1m", count: int = 1) -> Dict[str, Any]:
        """Advances chronologically and processes every M1 bar that closes in the interval."""
        timeframe = timeframe.lower()
        if timeframe not in self.clock._candles:
            raise ValueError(f"Timeframe '{timeframe}' is not available for {self.symbol}")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise ValueError("count must be a positive integer")
        from manual_replay.timeline.replay_clock import TIMEFRAME_INTERVALS_MS
        target_time = self.clock.current_time + TIMEFRAME_INTERVALS_MS[timeframe] * count
        return self.advance_to(target_time, reason={"timeframe": timeframe, "count": count})

    def advance_to(self, timestamp_ms: int, reason: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Moves to a timestamp while processing all intervening closed M1 bars in order."""
        if not isinstance(timestamp_ms, int) or isinstance(timestamp_ms, bool):
            raise ValueError("timestamp_ms must be an integer Unix timestamp in milliseconds")
        prev_time = self.clock.current_time
        new_time = max(self.clock.min_time, min(self.clock.max_time, timestamp_ms))
        if new_time < prev_time and (self.engine.orders or self.engine.trade_history or self.engine.open_position):
            raise ValueError("Cannot rewind a session after any order/trade activity; start a new session instead")

        if new_time > prev_time:
            # Binary-search the closed-bar interval instead of rescanning the full
            # historical M1 series on every replay tick.
            start_idx = bisect.bisect_right(self._m1_close_times, prev_time)
            end_idx = bisect.bisect_right(self._m1_close_times, new_time)
            for candle in self._m1_candles[start_idx:end_idx]:
                self.engine.process_candle(candle)
                if self.scanner is not None:
                    self.scanner.on_closed_m1_candle(candle)
                    if self.engine.open_position is not None and self.scanner.is_force_close_bar(candle):
                        trade = self.engine.close_position_manually(candle.open, candle.timestamp)
                        self.engine.log_event("MODEL1_FORCE_CLOSE_1545_ET", candle.timestamp, {
                            "trade_id": trade.trade_id,
                            "exit_price": trade.exit_price,
                        })

        self.clock.set_time(new_time)
        self.engine.log_event("REPLAY_ADVANCED", new_time, {
            "reason": reason or {"type": "jump"},
            "prev_time": prev_time,
            "new_time": new_time,
        })
        return self.get_snapshot()

    def place_manual_order(
        self,
        order_type: str,
        direction: str,
        price: float,
        stop_loss: float,
        take_profit: float,
        volume_lots: Optional[float] = None,
        risk_percent: float = 1.0,
        reason_tag: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Places a manual order, embedding an as-of PIT MacroSnapshot."""
        normalized_type = order_type.upper()
        normalized_direction = direction.upper()
        if normalized_type == "LIMIT":
            current_market = self.clock.get_latest_price()
            if current_market is None:
                raise ValueError("Cannot place a limit order: current market price is unavailable")
            precision = 3 if self.symbol.endswith("JPY") else 5
            if normalized_direction == "BUY" and price >= current_market:
                raise ValueError(
                    f"BUY LIMIT ({price:.{precision}f}) must be below current market price ({current_market:.{precision}f})"
                )
            if normalized_direction == "SELL" and price <= current_market:
                raise ValueError(
                    f"SELL LIMIT ({price:.{precision}f}) must be above current market price ({current_market:.{precision}f})"
                )

        if self.scanner is not None:
            self.scanner.validate_manual_order(
                current_time_ms=self.clock.current_time,
                direction=normalized_direction,
                entry_price=price,
                stop_loss=stop_loss,
                take_profit=take_profit,
            )
            risk_percent = MODEL1_RISK_PERCENT

        macro_snap = self.macro_adapter.get_macro_snapshot(self.symbol, self.clock.current_time)

        order = self.engine.place_order(
            order_type=order_type,
            direction=direction,
            price=price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            current_time_ms=self.clock.current_time,
            volume_lots=volume_lots,
            risk_percent=risk_percent,
            reason_tag=reason_tag,
            macro_snapshot=macro_snap.to_dict(),
        )
        if self.scanner is not None:
            ny_d = self.scanner.get_state(self.clock.current_time)["ny_date"]
            self.scanner.record_entered_trade(ny_d)
        return {
            "order": order.to_dict(),
            "macro_snapshot": macro_snap.to_dict(),
            "snapshot": self.get_snapshot(),
        }

    def amend_pending_order(self, order_id: str, price: float, stop_loss: float, take_profit: float) -> Dict[str, Any]:
        """Atomically amend a pending LIMIT order after validating its new bracket."""
        order = self.engine.orders.get(order_id)
        if order is None:
            raise KeyError(f"Order '{order_id}' was not found")
        if order.status != "PENDING" or order.order_type != "LIMIT":
            raise ValueError("Only an unfilled pending LIMIT order can be amended")
        values = (price, stop_loss, take_profit)
        if any(not math.isfinite(float(v)) or float(v) <= 0 for v in values):
            raise ValueError("Limit price, SL and TP must be finite positive numbers")
        market = self.clock.get_latest_price()
        if market is None:
            raise ValueError("Cannot amend order: current market price is unavailable")
        precision = 3 if self.symbol.endswith("JPY") else 2 if self.symbol in {"XAUUSD", "BTCUSD", "ETHUSD", "SOLUSD"} else 5
        if order.direction == "BUY" and price >= market:
            raise ValueError(f"BUY LIMIT ({price:.{precision}f}) must be below current market ({market:.{precision}f}); move the limit below market or cancel it")
        if order.direction == "SELL" and price <= market:
            raise ValueError(f"SELL LIMIT ({price:.{precision}f}) must be above current market ({market:.{precision}f}); move the limit above market or cancel it")
        half_spread = (self.cost_profile.spread_pips * self.cost_profile.pip_size) / 2.0
        entry = price - half_spread if order.direction == "BUY" else price + half_spread
        if order.direction == "BUY" and not (stop_loss < entry < take_profit):
            raise ValueError("BUY LIMIT requires SL < effective entry < TP")
        if order.direction == "SELL" and not (take_profit < entry < stop_loss):
            raise ValueError("SELL LIMIT requires TP < effective entry < SL")
        before = {"requested_price": order.requested_price, "stop_loss": order.stop_loss, "take_profit": order.take_profit}
        order.requested_price, order.stop_loss, order.take_profit = float(price), float(stop_loss), float(take_profit)
        self.engine.log_event("ORDER_AMENDED", self.clock.current_time, {
            "order_id": order.order_id, "before": before,
            "after": {"requested_price": order.requested_price, "stop_loss": order.stop_loss, "take_profit": order.take_profit},
        })
        return {"order": order.to_dict(), "snapshot": self.get_snapshot()}

    def close_open_position(self) -> Dict[str, Any]:
        """Closes the current position manually."""
        latest_price = self.clock.get_latest_price()
        if latest_price is None:
            raise RuntimeError("Cannot close position: current market price unavailable")

        trade = self.engine.close_position_manually(latest_price, self.clock.current_time)
        return {
            "closed_trade": trade.to_dict(),
            "snapshot": self.get_snapshot(),
        }

    def get_snapshot(self) -> Dict[str, Any]:
        """Current live session snapshot for the UI and state inspection."""
        macro_snap = self.macro_adapter.get_macro_snapshot(self.symbol, self.clock.current_time)
        return {
            "session_id": self.session_id,
            "symbol": self.symbol,
            "strategy_id": self.strategy_id,
            "created_at_iso": self.created_at_iso,
            "clock": self.clock.get_state(),
            "balance": round(self.engine.balance, 2),
            "cost_profile": asdict(self.cost_profile),
            "open_position": self.engine.open_position.to_dict() if self.engine.open_position else None,
            "pending_orders": [o.to_dict() for o in self.engine.orders.values() if o.status == "PENDING"],
            "orders": [o.to_dict() for o in self.engine.orders.values()],
            "trades": [t.to_dict() for t in self.engine.trade_history],
            "macro": macro_snap.to_dict(),
            "model1_scanner": self.scanner.get_state(self.clock.current_time) if self.scanner else None,
            "model1_decisions": list(self.model1_decisions),
            "metrics": self.engine.get_summary_metrics(),
            "closed_trade_count": len(self.engine.trade_history),
        }

    def log_model1_decision(
        self,
        blind_id: str,
        direction: str,
        htf_poi: str,
        decision: str,
        pass_reason: str = "",
        score_5: int = 0,
        stop_pts: float = 12.0,
        raw_r: Optional[float] = None,
        notes: str = "",
        entry_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Logs a GIRILDI or PAS decision with 5-point card; auto-evaluates hypothetical raw_r if omitted."""
        dec = decision.strip().upper()
        if dec not in {"GIRILDI", "PAS"}:
            raise ValueError("decision must be 'GIRILDI' or 'PAS'")
        if not (0 <= int(score_5) <= 5):
            raise ValueError("score_5 must be an integer between 0 and 5")
        if float(stop_pts) < 12.0:
            raise ValueError("stop_pts must be >= 12.0")

        computed_raw_r = raw_r
        if computed_raw_r is None:
            ref_px = entry_price if entry_price is not None else self.clock.get_latest_price()
            if ref_px is not None:
                computed_raw_r = Nas100NyModel1Scanner.compute_hypothetical_raw_r(
                    self._m1_candles,
                    self.clock.current_time,
                    direction,
                    float(ref_px),
                    float(stop_pts),
                )
            else:
                computed_raw_r = 0.0

        row = {
            "blind_id": blind_id.strip() or self.symbol,
            "direction": direction.strip().upper(),
            "htf_poi": htf_poi.strip(),
            "decision": dec,
            "pass_reason": "" if dec == "GIRILDI" else pass_reason.strip(),
            "score_5": int(score_5),
            "stop_pts": round(float(stop_pts), 2),
            "raw_r": round(float(computed_raw_r), 4),
            "notes": notes.strip(),
        }
        self.model1_decisions.append(row)
        self.engine.log_event("MODEL1_DECISION_LOGGED", self.clock.current_time, row)
        return row

    def export_model1_decisions_csv(self, out_path: Optional[Path] = None) -> Path:
        import csv as _csv
        target = out_path or (DEFAULT_SESSION_DIR / f"{self.session_id}_model1_decisions.csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="") as f:
            writer = _csv.DictWriter(f, fieldnames=MODEL1_DECISION_COLUMNS)
            writer.writeheader()
            for row in self.model1_decisions:
                writer.writerow({k: row.get(k, "") for k in MODEL1_DECISION_COLUMNS})
        return target

    def save_to_disk(self, save_dir: Optional[Path] = None) -> Path:
        """Serializes session state, trade logs, and event logs to a JSON artifact."""
        target_dir = save_dir or DEFAULT_SESSION_DIR
        target_dir.mkdir(parents=True, exist_ok=True)
        out_file = target_dir / f"{self.session_id}.json"

        data = {
            "session_id": self.session_id,
            "symbol": self.symbol,
            "created_at_iso": self.created_at_iso,
            "saved_at_iso": datetime.now(timezone.utc).isoformat(),
            "initial_balance": self.initial_balance,
            "current_balance": round(self.engine.balance, 2),
            "current_clock_time": self.clock.current_time,
            "current_clock_iso": self.clock.current_time_iso,
            "manifest": self.manifest.to_dict(),
            "cost_profile": asdict(self.cost_profile),
            "metrics": self.engine.get_summary_metrics(),
            "orders": [o.to_dict() for o in self.engine.orders.values()],
            "trades": [t.to_dict() for t in self.engine.trade_history],
            "open_position": self.engine.open_position.to_dict() if self.engine.open_position else None,
            "events": self.engine.event_log,
        }

        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)

        return out_file


class SessionStore:
    """Manages active sessions in memory and persistent storage."""

    def __init__(
        self,
        sessions_dir: Optional[Path] = None,
        data_adapter: Optional[HistoricalDataAdapter] = None,
    ):
        self.sessions_dir = sessions_dir or DEFAULT_SESSION_DIR
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.data_adapter = data_adapter
        self._active_sessions: Dict[str, ReplaySession] = {}

    def create_session(self, symbol: str, initial_balance: float = 10000.0) -> ReplaySession:
        if not isinstance(initial_balance, (int, float)) or not math.isfinite(float(initial_balance)) or initial_balance <= 0:
            raise ValueError("initial_balance must be a finite number greater than zero")
        session = ReplaySession(
            symbol=symbol,
            initial_balance=float(initial_balance),
            data_adapter=self.data_adapter,
        )
        self._active_sessions[session.session_id] = session
        return session

    def get_session(self, session_id: str) -> Optional[ReplaySession]:
        return self._active_sessions.get(session_id)

    def load_saved_session(self, session_id: str) -> ReplaySession:
        """Restores a saved session only when its source dataset checksum still matches."""
        if (
            not session_id
            or session_id in {".", ".."}
            or "/" in session_id
            or "\\" in session_id
        ):
            raise ValueError("Invalid session id")
        filename = session_id if session_id.endswith(".json") else f"{session_id}.json"
        saved_path = self.sessions_dir / filename
        if not saved_path.is_file():
            raise FileNotFoundError(f"Saved session '{session_id}' was not found")
        with open(saved_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)

        session = ReplaySession(
            symbol=data["symbol"],
            initial_balance=float(data["initial_balance"]),
            session_id=data["session_id"],
            data_adapter=self.data_adapter,
            cost_profile=CostProfile(**data["cost_profile"]),
        )
        saved_checksums = data.get("manifest", {}).get("checksum_sha256", {})
        current_checksums = session.manifest.checksum_sha256
        if saved_checksums != current_checksums:
            raise ValueError("Saved session dataset checksum differs from current local data; refusing non-reproducible resume")

        session.created_at_iso = data.get("created_at_iso", session.created_at_iso)
        session.clock.set_time(int(data["current_clock_time"]))
        session.engine.balance = float(data["current_balance"])
        session.engine.orders = {
            item["order_id"]: ManualOrder(**item) for item in data.get("orders", [])
        }
        session.engine.trade_history = [
            TradeRecord(**item) for item in data.get("trades", [])
        ]
        open_position = data.get("open_position")
        session.engine.open_position = TradeRecord(**open_position) if open_position else None
        session.engine.event_log = data.get("events", [])
        self._active_sessions[session.session_id] = session
        return session

    def list_saved_sessions(self) -> List[Dict[str, Any]]:
        saved = []
        for p in self.sessions_dir.glob("*.json"):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                saved.append({
                    "session_id": meta.get("session_id"),
                    "symbol": meta.get("symbol"),
                    "created_at": meta.get("created_at_iso"),
                    "saved_at": meta.get("saved_at_iso"),
                    "balance": meta.get("current_balance"),
                    "total_trades": meta.get("metrics", {}).get("total_trades", 0),
                    "file_path": str(p),
                })
            except Exception:
                pass
        return saved
