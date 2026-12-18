"""Strategy Registry — switches active strategy to NAS100_NY_MODEL1 while keeping Begonya disabled in place."""
from __future__ import annotations

import os
from typing import Any, Dict, List

DEFAULT_ACTIVE_STRATEGY = "NAS100_NY_MODEL1"

STRATEGY_REGISTRY: Dict[str, Dict[str, Any]] = {
    "NAS100_NY_MODEL1": {
        "id": "NAS100_NY_MODEL1",
        "name": "NAS100 NY Model-1 (Semi-Auto Scanner + Blind Replay)",
        "enabled": True,
        "default": True,
        "mode": "SEMI_AUTO_SCANNER",
        "symbols": ["NAS100", "MNQ"],
        "timeframe": "1m",
        "timezone": "America/New_York",
        "risk_percent": 0.40,
        "min_stop_pts": 12.0,
        "fixed_tp_r": 2.0,
        "max_trades_per_day": 1,
        "weekly_loss_limit_r": -3.0,
        "base_cost_pts": 2.75,
        "stress_cost_pts": 4.125,
    },
    "BEGONYA_LEGACY": {
        "id": "BEGONYA_LEGACY",
        "name": "Begonya Legacy (Disabled — Preserved Read-Only)",
        "enabled": False,
        "default": False,
        "mode": "DISABLED",
        "symbols": ["EURUSD", "GBPUSD", "XAUUSD"],
        "timeframe": "1m",
        "timezone": "UTC",
    },
}


def get_active_strategy_id() -> str:
    env_val = os.environ.get("MANUAL_REPLAY_STRATEGY", "").strip().upper()
    if env_val and env_val in STRATEGY_REGISTRY and STRATEGY_REGISTRY[env_val]["enabled"]:
        return env_val
    return DEFAULT_ACTIVE_STRATEGY


def list_strategies() -> List[Dict[str, Any]]:
    return [dict(v) for v in STRATEGY_REGISTRY.values()]
