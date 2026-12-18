from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
from pathlib import Path
from statistics import mean, pstdev
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("CFTCCOTIngestion")

CACHE_FILE = Path(__file__).resolve().parent.parent / "data" / "cache" / "cftc_cot_cache.json"


class CFTCCOTIngestion:
    """Official CFTC Commitment of Traders (COT) speculative positioning & 52-week crowding Z-score.

    Sources:
      - Traders in Financial Futures (TFF, Socrata dataset gpe5-46if): Leveraged Funds net positioning
        for EUR, JPY, GBP, AUD, NZD, CAD, CHF, BTC, SPX.
      - Disaggregated Futures Only (Socrata dataset 72hh-3qpy): Managed Money net positioning
        for XAUUSD (COMEX Gold).
    """

    TFF_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
    DISAGG_URL = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
    CACHE_TTL_SECONDS = 12 * 3600  # Weekly CFTC release; 12h refresh is ample

    # Symbol -> (CFTC Contract Market Code, Invert FX Quote Convention?)
    # Note: CME quotes JPY, CAD, CHF as XXX/USD (e.g. JPY/USD, CAD/USD, CHF/USD).
    # We report currency/asset positioning in standard asset convention AND pair-aligned mapping!
    TFF_CONTRACTS = {
        "EUR": "099741",
        "JPY": "097741",
        "GBP": "096742",
        "AUD": "232741",
        "NZD": "112741",
        "CAD": "090741",
        "CHF": "092741",
        "BTC": "133741",
        "SPX": "13874A",
    }
    DISAGG_CONTRACTS = {
        "XAUUSD": "088691",
    }

    def __init__(self, timeout: int = 12):
        self.timeout = timeout

    @classmethod
    def _load_cache(cls, now: dt.datetime, max_age_sec: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if not CACHE_FILE.exists():
            return None
        try:
            raw = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            ts = dt.datetime.fromisoformat(str(raw.get("fetched_at_utc", "")))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=dt.timezone.utc)
            age = (now - ts).total_seconds()
            if max_age_sec is None or age <= max_age_sec:
                return raw.get("payload")
        except Exception:
            return None
        return None

    @classmethod
    def _save_cache(cls, now: dt.datetime, payload: Dict[str, Any]) -> None:
        try:
            os.makedirs(CACHE_FILE.parent, exist_ok=True)
            CACHE_FILE.write_text(
                json.dumps({"fetched_at_utc": now.isoformat(), "payload": payload}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("CFTC COT önbelleği yazılamadı: %s", exc)

    @staticmethod
    def _compute_contract_stats(
        rows: List[Dict[str, Any]],
        long_key: str,
        short_key: str,
        category_label: str,
    ) -> Optional[Dict[str, Any]]:
        parsed: List[Dict[str, Any]] = []
        for row in rows:
            raw_date = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]
            try:
                rep_date = dt.date.fromisoformat(raw_date)
                long_pos = float(row.get(long_key, 0.0) or 0.0)
                short_pos = float(row.get(short_key, 0.0) or 0.0)
                oi = float(row.get("open_interest_all", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if oi <= 0:
                continue
            net_contracts = long_pos - short_pos
            net_pct_oi = (net_contracts / oi) * 100.0
            parsed.append(
                {
                    "date": rep_date,
                    "long": long_pos,
                    "short": short_pos,
                    "oi": oi,
                    "net_contracts": net_contracts,
                    "net_pct_oi": net_pct_oi,
                    "contract_name": str(row.get("contract_market_name", "")).strip(),
                }
            )

        if len(parsed) < 8:
            return None

        parsed.sort(key=lambda x: x["date"])
        window = parsed[-52:]
        latest = window[-1]
        prev = window[-2] if len(window) >= 2 else latest

        pct_series = [x["net_pct_oi"] for x in window]
        mu = mean(pct_series)
        sd = pstdev(pct_series)
        z_score = round((latest["net_pct_oi"] - mu) / sd, 2) if sd > 1e-6 else 0.0
        z_score = max(-4.0, min(4.0, z_score))

        if z_score >= 2.0:
            crowding = "EXTREME_LONG_CROWDING"
        elif z_score <= -2.0:
            crowding = "EXTREME_SHORT_CROWDING"
        elif z_score >= 1.0:
            crowding = "MODERATE_LONG_BIAS"
        elif z_score <= -1.0:
            crowding = "MODERATE_SHORT_BIAS"
        else:
            crowding = "BALANCED"

        return {
            "report_date": latest["date"].isoformat(),
            "contract_name": latest["contract_name"],
            "trader_category": category_label,
            "net_contracts": int(round(latest["net_contracts"])),
            "weekly_change_contracts": int(round(latest["net_contracts"] - prev["net_contracts"])),
            "net_pct_open_interest": round(latest["net_pct_oi"], 2),
            "z_score_52w": z_score,
            "sample_weeks": len(window),
            "crowding_state": crowding,
        }

    def fetch_cot_snapshot(self, as_of: Optional[dt.datetime] = None) -> Dict[str, Any]:
        now = as_of or dt.datetime.now(dt.timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=dt.timezone.utc)
        now = now.astimezone(dt.timezone.utc)

        if as_of is None:
            cached = self._load_cache(now, max_age_sec=self.CACHE_TTL_SECONDS)
            if cached:
                return cached

        cutoff_date = (now.date() - dt.timedelta(days=390)).isoformat()
        as_of_iso = now.date().isoformat()
        assets: Dict[str, Dict[str, Any]] = {}
        headers = {"User-Agent": "BegonyaMacroEngine/1.0"}

        try:
            # 1. TFF Financial Futures (52 weeks x 9 contracts = ~470 rows in one query)
            code_clause = " OR ".join(f"cftc_contract_market_code='{c}'" for c in self.TFF_CONTRACTS.values())
            where_tff = (
                f"({code_clause}) AND report_date_as_yyyy_mm_dd >= '{cutoff_date}' "
                f"AND report_date_as_yyyy_mm_dd <= '{as_of_iso}T23:59:59'"
            )
            r_tff = requests.get(
                self.TFF_URL,
                params={"$where": where_tff, "$order": "report_date_as_yyyy_mm_dd ASC", "$limit": 1000},
                headers=headers,
                timeout=self.timeout,
            )
            r_tff.raise_for_status()
            tff_rows = r_tff.json()

            by_code: Dict[str, List[Dict[str, Any]]] = {}
            for row in tff_rows:
                c = str(row.get("cftc_contract_market_code", "")).strip()
                by_code.setdefault(c, []).append(row)

            for sym, code in self.TFF_CONTRACTS.items():
                stats = self._compute_contract_stats(
                    by_code.get(code, []),
                    long_key="lev_money_positions_long",
                    short_key="lev_money_positions_short",
                    category_label="Leveraged Funds (TFF)",
                )
                if stats:
                    assets[sym] = stats

            # 2. Disaggregated Futures for Gold (Managed Money)
            where_gold = (
                f"cftc_contract_market_code='088691' AND report_date_as_yyyy_mm_dd >= '{cutoff_date}' "
                f"AND report_date_as_yyyy_mm_dd <= '{as_of_iso}T23:59:59'"
            )
            r_gold = requests.get(
                self.DISAGG_URL,
                params={"$where": where_gold, "$order": "report_date_as_yyyy_mm_dd ASC", "$limit": 120},
                headers=headers,
                timeout=self.timeout,
            )
            r_gold.raise_for_status()
            gold_stats = self._compute_contract_stats(
                r_gold.json(),
                long_key="m_money_positions_long_all",
                short_key="m_money_positions_short_all",
                category_label="Managed Money (COMEX)",
            )
            if gold_stats:
                assets["XAUUSD"] = gold_stats

        except Exception as exc:
            stale = self._load_cache(now, max_age_sec=14 * 86400)
            if stale:
                logger.warning("CFTC API hatası (%s); son geçerli COT önbelleği kullanılıyor.", exc)
                stale_copy = dict(stale)
                stale_copy["source"] = f"{stale.get('source', 'CFTC Public Reporting API')} [Cached Fallback]"
                return stale_copy
            return {
                "status": "UNAVAILABLE",
                "assets": {},
                "pair_crowding": {},
                "crowded_warnings": [],
                "error": str(exc),
            }

        if not assets:
            return {
                "status": "UNAVAILABLE",
                "assets": {},
                "pair_crowding": {},
                "crowded_warnings": [],
            }

        # Map currency/asset COT Z-scores to execution pair orientation
        # Direct base pairs: EURUSD->EUR, GBPUSD->GBP, AUDUSD->AUD, NZDUSD->NZD
        # USD-base pairs: USDJPY -> -JPY (extreme JPY short = extreme USDJPY long!), USDCAD -> -CAD, USDCHF -> -CHF
        pair_crowding: Dict[str, Dict[str, Any]] = {}
        direct_map = {
            "XAUUSD": ("XAUUSD", 1.0),
            "BTC": ("BTC", 1.0),
            "SPX": ("SPX", 1.0),
            "EURUSD": ("EUR", 1.0),
            "GBPUSD": ("GBP", 1.0),
            "AUDUSD": ("AUD", 1.0),
            "NZDUSD": ("NZD", 1.0),
            "USDJPY": ("JPY", -1.0),
            "USDCAD": ("CAD", -1.0),
            "USDCHF": ("CHF", -1.0),
        }
        crowded_warnings: List[str] = []
        for pair_sym, (leg_key, sign) in direct_map.items():
            leg = assets.get(leg_key)
            if not leg:
                continue
            eff_z = round(float(leg["z_score_52w"]) * sign, 2)
            state = (
                "EXTREME_LONG_CROWDING"
                if eff_z >= 2.0
                else "EXTREME_SHORT_CROWDING"
                if eff_z <= -2.0
                else "BALANCED"
            )
            pair_crowding[pair_sym] = {
                "underlying_cot_leg": leg_key,
                "effective_pair_z_score": eff_z,
                "crowding_state": state,
                "report_date": leg["report_date"],
                "net_pct_oi": round(float(leg["net_pct_open_interest"]) * sign, 2),
            }
            if state == "EXTREME_LONG_CROWDING":
                crowded_warnings.append(f"{pair_sym}: Aşırı Alım Kalabalıklaşması (52H COT Z={eff_z:+.2f})")
            elif state == "EXTREME_SHORT_CROWDING":
                crowded_warnings.append(f"{pair_sym}: Aşırı Satış Kalabalıklaşması / Sıkışma Riski (52H COT Z={eff_z:+.2f})")

        latest_report_date = max((v["report_date"] for v in assets.values()), default=None)
        payload = {
            "status": "AVAILABLE",
            "source": "CFTC Official Public Reporting API (TFF & Disaggregated)",
            "latest_report_date": latest_report_date,
            "assets": assets,
            "pair_crowding": pair_crowding,
            "crowded_warnings": crowded_warnings,
        }
        if as_of is None:
            self._save_cache(now, payload)
        return payload
