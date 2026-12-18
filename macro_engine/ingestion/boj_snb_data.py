from __future__ import annotations

import csv
import datetime as dt
import io
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

import requests

from config import FRED_API_KEY
from data_quality import DataUnavailableError

logger = logging.getLogger("BojSnbDataIngestion")

CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache"
JGB_CACHE_FILE = CACHE_DIR / "mof_jgb_yields.json"
SNB_CACHE_FILE = CACHE_DIR / "snb_rates.json"


def _build_series_metrics(
    rows: List[Tuple[dt.date, float]],
    source: str,
    as_of_date: dt.date,
) -> Dict[str, Any]:
    completed = [r for r in sorted(rows, key=lambda x: x[0]) if r[0] <= as_of_date]
    if not completed:
        raise DataUnavailableError(f"No observation on or before {as_of_date.isoformat()} for {source}")

    obs_date, value = completed[-1]
    prev_val = completed[-2][1] if len(completed) >= 2 else value
    val_5d_ago = completed[-6][1] if len(completed) >= 6 else completed[0][1]
    month_ago_val = completed[-21][1] if len(completed) >= 21 else completed[0][1]

    # Basis-point safe percent changes (avoid division by zero when yield is 0.0%)
    pct_change_daily = round(((value - prev_val) / abs(prev_val)) * 100.0, 2) if abs(prev_val) > 1e-6 else 0.0
    pct_change_5d = round(((value - val_5d_ago) / abs(val_5d_ago)) * 100.0, 2) if abs(val_5d_ago) > 1e-6 else 0.0
    pct_change_4w = round(((value - month_ago_val) / abs(month_ago_val)) * 100.0, 2) if abs(month_ago_val) > 1e-6 else 0.0

    history_close = [round(r[1], 4) for r in completed[-60:]]
    pct_rank_60d = (
        round((sum(1 for x in history_close if x <= value) / len(history_close)) * 100.0, 1)
        if history_close
        else 50.0
    )

    return {
        "value": round(value, 4),
        "prev": round(prev_val, 4),
        "val_5d_ago": round(val_5d_ago, 4),
        "month_ago": round(month_ago_val, 4),
        "change_pct": pct_change_daily,
        "change_pct_5d": pct_change_5d,
        "change_pct_4w": pct_change_4w,
        "pct_rank_60d": pct_rank_60d,
        "history_close": history_close,
        "source": source,
        "observation_date": obs_date.isoformat(),
        "status": "AVAILABLE",
        "fallback_used": False,
    }


class JapanMOFAndBOJIngestion:
    """Official Ministry of Finance Japan (MOF) daily JGB yield curve + BOJ policy rate."""

    CURRENT_CSV_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"
    HISTORICAL_CSV_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv"
    BOJ_CALL_RATE_FRED = "IRSTCI01JPM156N"

    def __init__(self, api_key: Optional[str] = None, timeout: int = 12):
        self.api_key = api_key if api_key is not None else FRED_API_KEY
        self.timeout = timeout

    @staticmethod
    def _parse_mof_date(raw: str) -> Optional[dt.date]:
        txt = str(raw).strip()
        for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
            try:
                return dt.datetime.strptime(txt, fmt).date()
            except ValueError:
                continue
        return None

    @classmethod
    def _parse_mof_csv(cls, text: str) -> Tuple[List[Tuple[dt.date, float]], List[Tuple[dt.date, float]]]:
        rows_2y: List[Tuple[dt.date, float]] = []
        rows_10y: List[Tuple[dt.date, float]] = []
        reader = csv.reader(io.StringIO(text))
        idx_2y = 2
        idx_10y = 10
        for row in reader:
            if not row:
                continue
            first = str(row[0]).strip()
            if first.lower() == "date":
                for i, col in enumerate(row):
                    c = col.strip().upper()
                    if c == "2Y":
                        idx_2y = i
                    elif c == "10Y":
                        idx_10y = i
                continue
            d_val = cls._parse_mof_date(first)
            if d_val is None:
                continue
            if len(row) > idx_2y:
                try:
                    v2 = float(str(row[idx_2y]).strip())
                    rows_2y.append((d_val, v2))
                except ValueError:
                    pass
            if len(row) > idx_10y:
                try:
                    v10 = float(str(row[idx_10y]).strip())
                    rows_10y.append((d_val, v10))
                except ValueError:
                    pass
        return rows_2y, rows_10y

    def _load_cached_rows(self) -> Tuple[List[Tuple[dt.date, float]], List[Tuple[dt.date, float]]]:
        if not JGB_CACHE_FILE.exists():
            return [], []
        try:
            raw = json.loads(JGB_CACHE_FILE.read_text(encoding="utf-8"))
            r2 = [(dt.date.fromisoformat(d), float(v)) for d, v in raw.get("jp02y", [])]
            r10 = [(dt.date.fromisoformat(d), float(v)) for d, v in raw.get("jp10y", [])]
            return r2, r10
        except Exception:
            return [], []

    def _save_cached_rows(
        self,
        rows_2y: List[Tuple[dt.date, float]],
        rows_10y: List[Tuple[dt.date, float]],
    ) -> None:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            payload = {
                "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "jp02y": [[d.isoformat(), round(v, 4)] for d, v in rows_2y[-120:]],
                "jp10y": [[d.isoformat(), round(v, 4)] for d, v in rows_10y[-120:]],
            }
            JGB_CACHE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("MOF JGB önbelleği yazılamadı: %s", exc)

    def fetch_jgb_yields(self, as_of: Optional[dt.datetime] = None) -> Dict[str, Dict[str, Any]]:
        """Return daily JP02Y and JP10Y yields from Ministry of Finance Japan."""
        as_of_dt = as_of or dt.datetime.now(dt.timezone.utc)
        if as_of_dt.tzinfo is None:
            as_of_dt = as_of_dt.replace(tzinfo=dt.timezone.utc)
        as_of_date = as_of_dt.astimezone(dt.timezone.utc).date()

        cached_2y, cached_10y = self._load_cached_rows()
        map_2y = {d: v for d, v in cached_2y}
        map_10y = {d: v for d, v in cached_10y}

        headers = {"User-Agent": "Mozilla/5.0 BegonyaMacroEngine/1.0"}
        try:
            # If we have fewer than 35 historical days cached, bootstrap from MOF historical CSV tail
            if len(map_2y) < 35 or len(map_10y) < 35:
                hist_resp = requests.get(self.HISTORICAL_CSV_URL, headers=headers, timeout=self.timeout)
                hist_resp.raise_for_status()
                # Only parse header + last 150 lines for speed
                lines = hist_resp.text.splitlines()
                header_lines = [ln for ln in lines[:5] if ln.strip().lower().startswith("date,")]
                tail_text = "\n".join(header_lines + lines[-150:])
                h2, h10 = self._parse_mof_csv(tail_text)
                for d, v in h2:
                    map_2y[d] = v
                for d, v in h10:
                    map_10y[d] = v

            cur_resp = requests.get(self.CURRENT_CSV_URL, headers=headers, timeout=self.timeout)
            cur_resp.raise_for_status()
            c2, c10 = self._parse_mof_csv(cur_resp.text)
            for d, v in c2:
                map_2y[d] = v
            for d, v in c10:
                map_10y[d] = v

            merged_2y = sorted(map_2y.items(), key=lambda x: x[0])
            merged_10y = sorted(map_10y.items(), key=lambda x: x[0])
            self._save_cached_rows(merged_2y, merged_10y)
            source_suffix = ""
        except Exception as exc:
            if not map_2y or not map_10y:
                raise DataUnavailableError(f"MOF JGB yield fetch failed: {exc}") from None
            logger.warning("MOF JGB canlı erişim hatası (%s); önbellek kullanılıyor.", exc)
            merged_2y = sorted(map_2y.items(), key=lambda x: x[0])
            merged_10y = sorted(map_10y.items(), key=lambda x: x[0])
            source_suffix = " [Cached Fallback]"

        return {
            "JP02Y": _build_series_metrics(
                merged_2y,
                f"Ministry of Finance Japan Official JGB 2Y Yield{source_suffix}",
                as_of_date,
            ),
            "JP10Y": _build_series_metrics(
                merged_10y,
                f"Ministry of Finance Japan Official JGB 10Y Yield{source_suffix}",
                as_of_date,
            ),
        }

    def fetch_policy_rate(self, as_of: Optional[dt.datetime] = None) -> Dict[str, Any]:
        """Fetch BOJ Overnight Call / Policy Rate via FRED authoritative series."""
        if not self.api_key:
            raise DataUnavailableError("FRED_API_KEY is not configured for BOJ policy rate")
        as_of_dt = as_of or dt.datetime.now(dt.timezone.utc)
        as_of_date = as_of_dt.date()
        params = {
            "series_id": self.BOJ_CALL_RATE_FRED,
            "api_key": self.api_key,
            "file_type": "json",
            "sort_order": "desc",
            "limit": 24,
        }
        url = "https://api.stlouisfed.org/fred/series/observations?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "BegonyaMacroEngine/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise DataUnavailableError(f"BOJ policy rate request failed: {exc}") from None

        rows: List[Tuple[dt.date, float]] = []
        for obs in body.get("observations", []):
            raw_v = obs.get("value")
            if raw_v in (None, "", "."):
                continue
            try:
                d_val = dt.date.fromisoformat(str(obs["date"]))
                if d_val <= as_of_date:
                    rows.append((d_val, float(raw_v)))
            except (KeyError, TypeError, ValueError):
                continue
        if not rows:
            raise DataUnavailableError("No BOJ policy rate observation available")
        rows.sort(key=lambda x: x[0])
        obs_date, val = rows[-1]
        prev_val = rows[-2][1] if len(rows) >= 2 else val
        return {
            "status": "AVAILABLE",
            "value": round(val, 4),
            "previous_value": round(prev_val, 4),
            "change_pp": round(val - prev_val, 4),
            "observation_date": obs_date.isoformat(),
            "source": f"Bank of Japan Call Rate via FRED ({self.BOJ_CALL_RATE_FRED})",
        }


class SwissSNBIngestion:
    """Official Swiss National Bank (SNB) daily policy rate and SARON benchmark ingestion."""

    ENDPOINT = "https://data.snb.ch/api/cube/snbgwdzid/data/json/en"

    def __init__(self, timeout: int = 12):
        self.timeout = timeout

    def _load_cache(self) -> Optional[Dict[str, Any]]:
        if not SNB_CACHE_FILE.exists():
            return None
        try:
            return json.loads(SNB_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _save_cache(self, payload: Dict[str, Any]) -> None:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            SNB_CACHE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("SNB önbelleği yazılamadı: %s", exc)

    def fetch_snb_rates(self, as_of: Optional[dt.datetime] = None) -> Dict[str, Any]:
        """Return SNB official policy rate and daily SARON rate series."""
        as_of_dt = as_of or dt.datetime.now(dt.timezone.utc)
        if as_of_dt.tzinfo is None:
            as_of_dt = as_of_dt.replace(tzinfo=dt.timezone.utc)
        as_of_date = as_of_dt.astimezone(dt.timezone.utc).date()
        start_date = (as_of_date - dt.timedelta(days=110)).isoformat()

        policy_rows: List[Tuple[dt.date, float]] = []
        saron_rows: List[Tuple[dt.date, float]] = []
        source_suffix = ""

        try:
            resp = requests.get(
                self.ENDPOINT,
                params={"fromDate": start_date},
                headers={"User-Agent": "BegonyaMacroEngine/1.0"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            for ts in data.get("timeseries", []):
                headers = ts.get("header", [])
                dim_item = str(headers[0].get("dimItem", "")) if headers else ""
                values = ts.get("values", [])
                parsed: List[Tuple[dt.date, float]] = []
                for item in values:
                    try:
                        d_val = dt.date.fromisoformat(str(item["date"]))
                        v_val = float(item["value"])
                        parsed.append((d_val, v_val))
                    except (KeyError, TypeError, ValueError):
                        continue
                if "SNB policy rate" in dim_item:
                    policy_rows = parsed
                elif "SARON fixing" in dim_item:
                    saron_rows = parsed

            if policy_rows and saron_rows:
                self._save_cache(
                    {
                        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "policy_rows": [[d.isoformat(), v] for d, v in policy_rows[-90:]],
                        "saron_rows": [[d.isoformat(), v] for d, v in saron_rows[-90:]],
                    }
                )
        except Exception as exc:
            cached = self._load_cache()
            if cached and cached.get("policy_rows") and cached.get("saron_rows"):
                logger.warning("SNB API hatası (%s); önbellek kullanılıyor.", exc)
                policy_rows = [(dt.date.fromisoformat(d), float(v)) for d, v in cached["policy_rows"]]
                saron_rows = [(dt.date.fromisoformat(d), float(v)) for d, v in cached["saron_rows"]]
                source_suffix = " [Cached Fallback]"
            else:
                raise DataUnavailableError(f"SNB Data Portal request failed: {exc}") from None

        pol_completed = [r for r in sorted(policy_rows, key=lambda x: x[0]) if r[0] <= as_of_date]
        if not pol_completed:
            raise DataUnavailableError("No SNB policy rate observation available")

        pol_date, pol_val = pol_completed[-1]
        distinct_prior = [v for d, v in pol_completed if d < pol_date and v != pol_val]
        prev_pol = distinct_prior[-1] if distinct_prior else pol_val

        return {
            "policy_rate": {
                "status": "AVAILABLE",
                "value": round(pol_val, 4),
                "previous_value": round(prev_pol, 4),
                "change_pp": round(pol_val - prev_pol, 4),
                "observation_date": pol_date.isoformat(),
                "source": f"Swiss National Bank Official Policy Rate (snbgwdzid){source_suffix}",
            },
            "CH_SARON": _build_series_metrics(
                saron_rows,
                f"Swiss National Bank Official SARON Fixing (snbgwdzid){source_suffix}",
                as_of_date,
            ),
        }
