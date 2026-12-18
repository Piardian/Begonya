from __future__ import annotations

import datetime as dt
import json
import unittest
from unittest.mock import patch

from graph.macro_graph import MacroWorkflowEngine
from ingestion.boj_snb_data import JapanMOFAndBOJIngestion, SwissSNBIngestion
from ingestion.cftc_cot import CFTCCOTIngestion
from ingestion.ecb_data import ECBDataIngestion
from preprocessing.economic_regimes import build_economic_regime_snapshot
from preprocessing.metrics import MacroMetricsCalculator
from preprocessing.policy_expectations import build_policy_expectations


class InstitutionalUpgradesTests(unittest.TestCase):
    def _base_market(self):
        def px(v, p=None, d5=None, d20=None, rank=50.0):
            p = v if p is None else p
            d5 = p if d5 is None else d5
            d20 = d5 if d20 is None else d20
            return {
                "value": v,
                "prev": p,
                "val_5d_ago": d5,
                "month_ago": d20,
                "change_pct": ((v - p) / p * 100) if p else 0.0,
                "change_pct_5d": ((v - d5) / d5 * 100) if d5 else 0.0,
                "change_pct_4w": ((v - d20) / d20 * 100) if d20 else 0.0,
                "pct_rank_60d": rank,
                "history_close": [d20, d5, p, v],
            }

        return {
            "US10Y": px(4.00),
            "US02Y": px(4.00),
            "DXY": px(100.0),
            "BRENT": px(82.0),
            "GOLD": px(2000.0),
            "COPPER": px(4.0),
            "VIX": px(15.0),
            "HYG": px(80.0),
            "LQD": px(105.0),
            "BTC": px(60000.0),
            "SOL": px(150.0),
            "CA02Y": px(3.5),
            "DE02Y": px(2.5),
            "GB02Y": px(4.0),
            "AU02Y": px(3.5),
            "NZ02Y": px(3.8),
            "IRON_ORE": px(100.0),
            "DAIRY_GDT": px(3000.0),
        }

    def _base_fred(self):
        return {
            "WALCL": 7000000.0,
            "WALCL_4W_AGO": 7000000.0,
            "RRPONTSYD": 300.0,
            "RRPONTSYD_4W_AGO": 300.0,
            "WTREGEN": 700000.0,
            "WTREGEN_4W_AGO": 700000.0,
            "T10YIE": 2.0,
            "T5YIFR": 2.15,
            "T5YIFR_4W_AGO": 2.10,
            "DFII10": 1.5,
            "DFF": 4.33,
            "DGS2": 4.00,
            "DGS10": 4.00,
            "BAMLH0A0HYM2": 3.0,
            "NFCI": -0.2,
            "ICSA": 220.0,
            "DE10Y": 2.0,
            "DE10Y_4W_AGO": 2.0,
        }

    def test_copper_gold_monetary_distortion_prevents_false_slowdown(self):
        calc = MacroMetricsCalculator()
        market = self._base_market()
        # Gold rallies +15% alone while Copper rises +1% and China Yuan is stable
        market["GOLD"]["month_ago"] = 1739.0
        market["GOLD"]["value"] = 2000.0
        market["COPPER"]["month_ago"] = 3.96
        market["COPPER"]["value"] = 4.00
        market["USDCNH"] = {
            "value": 6.65,
            "prev": 6.66,
            "val_5d_ago": 6.66,
            "month_ago": 6.67,
            "change_pct_4w": -0.30,
        }
        res = calc.process_all_macro_data(market, self._base_fred(), [], as_of_date=dt.date(2026, 11, 28))
        cg = res["copper_gold_analysis"]
        self.assertTrue(cg["is_gold_monetary_distortion"])
        self.assertFalse(cg["confirmed_mfg_slowdown"])
        self.assertIn("Altın Parasal Rallisi", cg["momentum_signal"])

    def test_move_bond_volatility_triggers_t0_stress_when_extreme(self):
        calc = MacroMetricsCalculator()
        market = self._base_market()
        market["MOVE"] = {
            "value": 142.0,
            "prev": 120.0,
            "val_5d_ago": 110.0,
            "month_ago": 100.0,
            "change_pct": 18.3,
            "change_pct_5d": 29.1,
            "pct_rank_60d": 99.0,
        }
        res = calc.process_all_macro_data(market, self._base_fred(), [], as_of_date=dt.date(2026, 11, 28))
        self.assertTrue(res["t0_fast_stress_analysis"]["fast_stress_override"])
        self.assertEqual(res["bond_volatility_analysis"]["status"], "AVAILABLE")

    def test_two_legged_jpy_and_chf_scoring(self):
        calc = MacroMetricsCalculator()
        market = self._base_market()
        # JGB 2Y surges +25 bps while US 2Y stays flat -> JPY should score +1 via local leg
        market["JP02Y"] = {
            "value": 1.85,
            "prev": 1.80,
            "val_5d_ago": 1.60,
            "month_ago": 1.50,
            "change_pct_5d": 15.6,
        }
        market["JP10Y"] = {"value": 2.75, "prev": 2.70, "val_5d_ago": 2.60, "month_ago": 2.50}
        market["CH_SARON"] = {"value": 0.50, "prev": 0.45, "val_5d_ago": 0.20, "month_ago": 0.10}
        res = calc.process_all_macro_data(market, self._base_fred(), [], as_of_date=dt.date(2026, 11, 28))
        scores = res["cross_pairs_analysis"]["currency_scores"]
        self.assertEqual(scores["JPY"], 1)
        self.assertEqual(scores["CHF"], 1)
        self.assertIn("JP-US 2Y Spread Delta", res["cross_pairs_analysis"]["currency_breakdown"]["JPY"]["yield_factor"])

    def test_surprise_momentum_wired_into_processed_metrics(self):
        calc = MacroMetricsCalculator()
        events = [
            {
                "title": "Core CPI m/m",
                "country": "USD",
                "date": "2026-11-26",
                "actual": "0.5%",
                "forecast": "0.2%",
            },
            {
                "title": "Non-Farm Employment Change",
                "country": "USD",
                "date": "2026-11-25",
                "actual": "260K",
                "forecast": "160K",
            },
        ]
        res = calc.process_all_macro_data(
            self._base_market(),
            self._base_fred(),
            events,
            as_of_date=dt.date(2026, 11, 28),
        )
        sm = res["surprise_momentum"]
        self.assertEqual(sm["sample_count"], 2)
        self.assertGreater(sm["surprise_momentum_score"], 1.0)
        self.assertEqual(sm["regime"], "RESILIENT_SURPRISE")
        self.assertIn("USD", sm["by_currency"])

    def test_cftc_cot_extreme_crowding_reduces_conviction_multiplier(self):
        metrics = {
            "real_yield_info": {"real_yield_pct": 0.80},
            "yield_curve": {"regime": "Range-bound Slope", "delta_10y_5d_bps": 1.0},
            "t0_fast_stress_analysis": {"fast_stress_override": False},
            "gold_fiscal_dominance": {"gold_short_allowed": False},
            "cross_pairs_analysis": {"event_freeze": {"active": False}, "cross_gates": {}},
            "liquidity_dynamics": {"delta_liquidity_billion": 25.0},
            "financial_conditions_analysis": {"nfci_value": -0.4},
            "btc_decoupling_analysis": {"recommended_btc_gate": "LONG_ONLY_ALLOWED_IF_DEBASEMENT"},
            "equity_short_regime": {"equity_short_allowed": False},
            "cftc_cot_analysis": {
                "status": "AVAILABLE",
                "pair_crowding": {
                    "XAUUSD": {
                        "effective_pair_z_score": 2.45,
                        "crowding_state": "EXTREME_LONG_CROWDING",
                    }
                },
            },
        }
        res = MacroWorkflowEngine._build_deterministic_gates(metrics)
        self.assertEqual(res["execution_bias_gates"]["XAUUSD"], "LONG_ONLY")
        self.assertEqual(res["gate_conviction_multipliers"]["XAUUSD"], 0.862)

    def test_fed_funds_curve_slope_and_t5yifr_panel(self):
        market = {
            "FED_FUNDS_FUTURES_CURVE": [
                {"contract": "2026-12", "price": 96.10},
                {"contract": "2027-06", "price": 96.60},
            ]
        }
        pe = build_policy_expectations({"DFF": 3.88, "SOFR": 3.95}, market)
        curve = pe["fed_funds_futures_curve"]
        self.assertEqual(curve["status"], "AVAILABLE")
        self.assertEqual(curve["curve_direction"], "PRICING_EASING_CYCLE")
        self.assertLess(curve["curve_slope_bps"], -40.0)

        fred = {
            "CPI_YOY": 3.0, "CPI_YOY_4W_AGO": 3.0,
            "CORE_CPI_YOY": 3.0, "CORE_CPI_YOY_4W_AGO": 3.0,
            "PCE_YOY": 2.8, "PCE_YOY_4W_AGO": 2.8,
            "CORE_PCE_YOY": 2.8, "CORE_PCE_YOY_4W_AGO": 2.8,
            "PAYEMS": 158000.0, "PAYEMS_4W_AGO": 157900.0,
            "UNRATE": 4.1, "UNRATE_4W_AGO": 4.1,
            "AHE_YOY": 3.5, "AHE_YOY_4W_AGO": 3.5,
            "GDP_QOQ_SAAR": 2.5, "GDP_QOQ_SAAR_4W_AGO": 2.5,
            "INDPRO": 102.0, "INDPRO_4W_AGO": 101.8,
            "RSAFS": 105.0, "RSAFS_4W_AGO": 104.5,
            "DGS3MO": 4.0, "DGS3MO_4W_AGO": 4.0,
            "DGS2": 4.1, "DGS2_4W_AGO": 4.1,
            "DGS5": 4.1, "DGS5_4W_AGO": 4.1,
            "DGS10": 4.2, "DGS10_4W_AGO": 4.2,
            "DGS30": 4.4, "DGS30_4W_AGO": 4.4,
            "T10Y2Y": 0.1, "T10Y2Y_4W_AGO": 0.1,
            "T10Y3M": 0.2, "T10Y3M_4W_AGO": 0.2,
            "SOFR": 3.95, "SOFR_4W_AGO": 3.95,
            "DFF": 3.88,
            "T5YIFR": 2.55, "T5YIFR_4W_AGO": 2.35,
            "T10YIE": 2.30, "DFII10": 1.90,
            "ICSA": 210.0, "ICSA_4W_AGO": 215.0,
        }
        snap = build_economic_regime_snapshot(fred)
        self.assertEqual(snap["inflation_expectations_regime"]["signal"], "UNANCHORED_INFLATION_RISK")

    def test_mof_csv_parser_and_cot_stats(self):
        csv_txt = (
            "Interest Rate (November 2026),,\n"
            "Date,1Y,2Y,10Y\n"
            "2026/11/25,1.59,1.73,2.71\n"
            "2026/11/26,1.61,1.75,2.70\n"
        )
        r2, r10 = JapanMOFAndBOJIngestion._parse_mof_csv(csv_txt)
        self.assertEqual(r2[-1][1], 1.75)
        self.assertEqual(r10[-1][1], 2.70)

        rows = [
            {
                "report_date_as_yyyy_mm_dd": f"2026-{(i // 4) + 1:02d}-{(i % 4) * 7 + 1:02d}T00:00:00.000",
                "lev_money_positions_long": str(50000 + i * 2000),
                "lev_money_positions_short": "40000",
                "open_interest_all": "200000",
                "contract_market_name": "EURO FX",
            }
            for i in range(12)
        ]
        stats = CFTCCOTIngestion._compute_contract_stats(
            rows, "lev_money_positions_long", "lev_money_positions_short", "Leveraged Funds (TFF)"
        )
        self.assertIsNotNone(stats)
        self.assertGreater(stats["z_score_52w"], 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
