"""
Begonya Manual Replay - Web API & Application Server
====================================================
FastAPI backend providing REST endpoints for the interactive TradingView chart,
timeline progression, order simulator, macro HUD, and session management.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from manual_replay.session.session_store import SessionStore, ReplaySession
from manual_replay.strategies.registry import get_active_strategy_id, list_strategies

logger = logging.getLogger("Begonya.ManualReplay.Server")

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Begonya Manual Replay API", version="1.0.0")

session_store = SessionStore()


# --- Pydantic Request Models ---
class CreateSessionRequest(BaseModel):
    symbol: str = "NAS100"
    initial_balance: float = Field(default=10000.0, gt=0, le=1_000_000_000)
    strategy_id: Optional[str] = None


class Model1DecisionRequest(BaseModel):
    blind_id: str = ""
    direction: str = "BUY"
    htf_poi: str = ""
    decision: str = "PAS"  # GIRILDI | PAS
    pass_reason: str = ""
    score_5: int = Field(default=0, ge=0, le=5)
    stop_pts: float = Field(default=12.0, ge=12.0)
    raw_r: Optional[float] = None
    notes: str = ""
    entry_price: Optional[float] = None


class LoadSessionRequest(BaseModel):
    session_id: str


class StepRequest(BaseModel):
    timeframe: str = "1m"
    count: int = Field(default=1, ge=1, le=100_000)


class JumpRequest(BaseModel):
    timestamp_ms: Optional[int] = None
    iso_time: Optional[str] = None


class PlaceOrderRequest(BaseModel):
    order_type: str = "MARKET"
    direction: str = "BUY"
    price: float
    stop_loss: float
    take_profit: float
    volume_lots: Optional[float] = None
    risk_percent: float = 1.0
    reason_tag: Optional[str] = None


class AmendOrderRequest(BaseModel):
    price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)

# --- Endpoints ---
@app.get("/api/strategies")
def get_strategies():
    return {
        "active_strategy_id": get_active_strategy_id(),
        "strategies": list_strategies(),
    }


@app.get("/api/symbols")
def get_supported_symbols():
    symbols = [
        {"symbol": "NAS100", "name": "Nasdaq 100 (NAS100_NY_MODEL1)", "tier": "MODEL1_ACTIVE"},
        {"symbol": "MNQ", "name": "Micro E-mini Nasdaq 100", "tier": "MODEL1_ACTIVE"},
    ]
    # Dynamically expose any prepared blind packs (BLIND_NAS100_001 .. BLIND_NAS100_100)
    blind_dir = Path(__file__).resolve().parents[1] / "blind_packs"
    if blind_dir.is_dir():
        for p in sorted(blind_dir.glob("BLIND_NAS100_*_1m.json")):
            sym = p.name.replace("_1m.json", "")
            symbols.append({"symbol": sym, "name": f"{sym} (Blind Replay Pack)", "tier": "MODEL1_BLIND"})
    symbols.extend([
        {"symbol": "EURUSD", "name": "Euro / US Dollar (Legacy)", "tier": "PRIMARY_FULL_1Y_M1"},
        {"symbol": "GBPUSD", "name": "British Pound / US Dollar (Legacy)", "tier": "PRIMARY_FULL_1Y_M1"},
        {"symbol": "XAUUSD", "name": "Gold / US Dollar (Legacy)", "tier": "PRIMARY_FULL_1Y_M1"},
        {"symbol": "BTCUSD", "name": "Bitcoin / US Dollar (Legacy)", "tier": "CRYPTO_M1_30D"},
        {"symbol": "ETHUSD", "name": "Ethereum / US Dollar (Legacy)", "tier": "CRYPTO_M1_2MO"},
        {"symbol": "SOLUSD", "name": "Solana / US Dollar (Legacy)", "tier": "CRYPTO_M1_2MO"},
        {"symbol": "USDJPY", "name": "US Dollar / Japanese Yen (Legacy)", "tier": "FX_M1_3MO"},
        {"symbol": "USDCAD", "name": "US Dollar / Canadian Dollar (Legacy)", "tier": "FX_M1_3MO"},
    ])
    return {"symbols": symbols}


@app.post("/api/session/create")
def create_session(req: CreateSessionRequest):
    try:
        session = session_store.create_session(req.symbol, req.initial_balance)
        return session.get_snapshot()
    except (ValueError, FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/session/load")
def load_session(req: LoadSessionRequest):
    try:
        session = session_store.load_saved_session(req.session_id)
        return session.get_snapshot()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/session/{session_id}/snapshot")
def get_snapshot(session_id: str):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session.get_snapshot()


@app.get("/api/session/{session_id}/candles")
def get_candles(
    session_id: str,
    timeframe: str = "15m",
    include_forming: bool = False,
    limit: int = Query(default=5000, ge=1, le=20000),
):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        total_visible = session.clock.get_visible_candle_count(timeframe, include_forming=include_forming)
        candles = session.clock.get_visible_candles(timeframe, include_forming=include_forming, limit=limit)
        # Format for Lightweight Charts: { time: seconds, open, high, low, close }
        formatted = [
            {
                "time": int(c.timestamp / 1000),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
            }
            for c in candles
        ]
        return {
            "symbol": session.symbol,
            "timeframe": timeframe,
            "count": len(formatted),
            "total_visible_count": total_visible,
            "truncated": total_visible > len(formatted),
            "candles": formatted,
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/session/{session_id}/step")
def step_session(session_id: str, req: StepRequest):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return session.advance_bar(req.timeframe, req.count)
    except (ValueError, KeyError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/session/{session_id}/jump")
def jump_session(session_id: str, req: JumpRequest):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        if req.timestamp_ms is not None:
            target_time = req.timestamp_ms
        elif req.iso_time:
            from datetime import datetime, timezone
            parsed = datetime.fromisoformat(req.iso_time.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            target_time = int(parsed.timestamp() * 1000)
        else:
            raise HTTPException(status_code=400, detail="timestamp_ms or iso_time is required")
        return session.advance_to(target_time, reason={"type": "jump"})
    except HTTPException:
        raise
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/session/{session_id}/order")
def place_order(session_id: str, req: PlaceOrderRequest):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return session.place_manual_order(
            order_type=req.order_type,
            direction=req.direction,
            price=req.price,
            stop_loss=req.stop_loss,
            take_profit=req.take_profit,
            volume_lots=req.volume_lots,
            risk_percent=req.risk_percent,
            reason_tag=req.reason_tag,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/session/{session_id}/order/{order_id}/amend")
def amend_order(session_id: str, order_id: str, req: AmendOrderRequest):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        return session.amend_pending_order(order_id, req.price, req.stop_loss, req.take_profit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@app.post("/api/session/{session_id}/order/{order_id}/cancel")
def cancel_order(session_id: str, order_id: str):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        order = session.engine.cancel_pending_order(order_id, session.clock.current_time)
        return {"order": order.to_dict(), "snapshot": session.get_snapshot()}
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/session/{session_id}/close")
def close_position(session_id: str):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return session.close_open_position()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/session/{session_id}/model1/log")
def log_model1_decision(session_id: str, req: Model1DecisionRequest):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        row = session.log_model1_decision(
            blind_id=req.blind_id,
            direction=req.direction,
            htf_poi=req.htf_poi,
            decision=req.decision,
            pass_reason=req.pass_reason,
            score_5=req.score_5,
            stop_pts=req.stop_pts,
            raw_r=req.raw_r,
            notes=req.notes,
            entry_price=req.entry_price,
        )
        return {"logged": row, "snapshot": session.get_snapshot()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/session/{session_id}/model1/export-csv")
def export_model1_csv(session_id: str):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    out_path = session.export_model1_decisions_csv()
    return {"status": "SUCCESS", "file_path": str(out_path), "count": len(session.model1_decisions)}


@app.post("/api/session/{session_id}/save")
def save_session(session_id: str):
    session = session_store.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    saved_path = session.save_to_disk()
    return {"status": "SUCCESS", "file_path": str(saved_path), "snapshot": session.get_snapshot()}


@app.get("/api/sessions/saved")
def list_saved_sessions():
    return {"saved_sessions": session_store.list_saved_sessions()}


# Mount static assets
if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
