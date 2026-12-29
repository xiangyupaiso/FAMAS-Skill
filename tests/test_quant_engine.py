"""Unit tests for tools/quant_engine.py (compatible with unittest and pytest)."""
from __future__ import annotations

import datetime
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402
import quant_engine  # noqa: E402

ENGINE_SCRIPT = ROOT / "tools" / "quant_engine.py"


def _make_monthly_series(
    start_year: int,
    start_month: int,
    monthly_returns: list[float],
    start_nav: float = 1.0,
    value_key: str = "nav",
) -> list[dict]:
    """Generate deterministic month-end NAV/index series from a list of monthly returns."""
    series: list[dict] = []
    y, m = start_year, start_month
    val = start_nav
    series.append({"date": f"{y:04d}-{m:02d}-28", value_key: round(val, 8)})
    for r in monthly_returns:
        m += 1
        if m > 12:
            m = 1
            y += 1
        val *= 1.0 + r
        series.append({"date": f"{y:04d}-{m:02d}-28", value_key: round(val, 8)})
    return series


def _assert_contract_metric(tc: unittest.TestCase, metric: dict, name: str) -> None:
    tc.assertIsInstance(metric, dict, f"{name} must be a dict")
    for key in ("value", "unit", "window", "provenance"):
        tc.assertIn(key, metric, f"{name} missing required key {key}")
    prov = metric["provenance"]
    tc.assertIsInstance(prov, dict, f"{name}.provenance must be a dict")
    for pkey in ("source", "as_of", "confidence", "estimated", "method"):
        tc.assertIn(pkey, prov, f"{name}.provenance missing required key {pkey}")
    tc.assertIn(prov["confidence"], {"L1", "L2", "L3"})
    tc.assertIsInstance(prov["estimated"], bool)


class TestPerformanceMetrics(unittest.TestCase):
    def test_hand_verified_cagr_drawdown_ratios_and_attribution(self) -> None:
        # 61 monthly points (5 full years) with known alternating returns
        # Base benchmark monthly returns: alternating +2%, -1% -> positive variance
        bm_rets = [0.02 if i % 2 == 0 else -0.01 for i in range(60)]
        # Fund has exact beta = 2.0 relative to benchmark plus constant +0.2% monthly alpha
        fund_rets = [2.0 * r + 0.002 for r in bm_rets]
        # Alternative benchmark: flat +0.5% monthly
        alt_rets = [0.005 for _ in range(60)]

        nav_series = _make_monthly_series(2020, 12, fund_rets, start_nav=1.0, value_key="nav")
        bm_comp_a = _make_monthly_series(2020, 12, bm_rets, start_nav=100.0, value_key="value")
        bm_comp_b = _make_monthly_series(2020, 12, bm_rets, start_nav=100.0, value_key="value")
        alt_series = _make_monthly_series(2020, 12, alt_rets, start_nav=100.0, value_key="value")

        payload = {
            "source": "Wind Alice",
            "confidence": "L2",
            "frequency": "monthly",
            "risk_free_rate": 0.015,
            "target_return": 0.0,
            "nav_series": nav_series,
            "benchmark_name": "80% Equity + 20% Bond",
            "benchmark_components": [
                {"name": "Equity", "weight": 0.8, "series": bm_comp_a},
                {"name": "Bond", "weight": 0.2, "series": bm_comp_b},
            ],
            "alt_benchmark_name": "Alt 6% Benchmark",
            "alt_benchmark_series": alt_series,
            "style_method": "holdings_based",
            "style_snapshots": [
                {"period": "2025Q2", "value_growth": 0.0, "size": 0.0},
                {"period": "2025Q3", "value_growth": 0.3, "size": 0.4},
            ],
            "sector_weights": {"tech": 0.5, "finance": 0.3, "healthcare": 0.2},
            "benchmark_sector_weights": {"tech": 0.3, "finance": 0.5, "healthcare": 0.2},
            "holdings_history": [
                {
                    "period": "2025Q2",
                    "top10": [
                        {"code": "000001", "weight": 0.08},
                        {"code": "000002", "weight": 0.07},
                        {"code": "000003", "weight": 0.06},
                        {"code": "000004", "weight": 0.05},
                    ],
                },
                {
                    "period": "2025Q3",
                    "top10": [
                        {"code": "000001", "weight": 0.09},
                        {"code": "000002", "weight": 0.06},
                        {"code": "000003", "weight": 0.05},
                        {"code": "000099", "weight": 0.05},
                    ],
                },
            ],
            "turnover_history": [
                {"period": "2024H2", "turnover": 1.2},
                {"period": "2025H1", "turnover": 1.5},
            ],
            "report_period": "2025Q3",
        }

        res = quant_engine.compute_performance(payload)
        self.assertEqual(res["status"], "ok")
        m = res["metrics"]

        for k, v in m.items():
            _assert_contract_metric(self, v, k)

        # Exact 1y / 3y / 5y CAGR available
        self.assertIsInstance(m["annual_return_1y"]["value"], float)
        self.assertIsInstance(m["annual_return_3y"]["value"], float)
        self.assertIsInstance(m["annual_return_5y"]["value"], float)
        self.assertAlmostEqual(m["annual_return_5y"]["value"], m["annual_return_inception"]["value"], places=4)

        # Exact beta == 2.0 (since r_fund = 2 * r_bm + const)
        self.assertAlmostEqual(m["beta"]["value"], 2.0, places=4)

        # Positive alpha, sharpe, calmar, sortino, information_ratio
        self.assertGreater(m["alpha"]["value"], 0.0)
        self.assertIsNotNone(m["alpha_alt_benchmark"]["value"])
        self.assertGreater(m["sharpe_ratio"]["value"], 0.0)
        self.assertGreater(m["calmar_ratio"]["value"], 0.0)
        self.assertGreater(m["sortino_ratio"]["value"], 0.0)
        self.assertGreater(m["information_ratio"]["value"], 0.0)
        self.assertGreater(m["downside_risk"]["value"], 0.0)

        # Drawdown: alternating +4.2% / -1.8% -> max drawdown is -1.8% and recovers next month (~31 days)
        self.assertAlmostEqual(m["max_drawdown"]["value"], -0.018, places=4)
        self.assertIsInstance(m["drawdown_recovery_days"]["value"], int)
        self.assertGreater(m["drawdown_recovery_days"]["value"], 0)

        # Rolling 12m stability & monthly win rate
        self.assertEqual(m["rolling_stability"]["value"]["count"], 49)
        self.assertAlmostEqual(m["monthly_win_rate"]["value"], 0.5, places=4)

        # Style drift: 3-4-5 triangle -> 0.5
        self.assertAlmostEqual(m["style_drift_distance"]["value"], 0.5, places=6)

        # Sector HHI = 0.5^2 + 0.3^2 + 0.2^2 = 0.38; active deviation = 0.5 * (0.2 + 0.2 + 0) = 0.2
        self.assertAlmostEqual(m["sector_hhi"]["value"], 0.38, places=6)
        self.assertAlmostEqual(m["sector_deviation"]["value"], 0.2, places=6)

        # Top10 ratio = 0.09 + 0.06 + 0.05 + 0.05 = 0.25; retention = 3/4 = 0.75
        self.assertAlmostEqual(m["top10_ratio"]["value"], 0.25, places=6)
        self.assertAlmostEqual(m["top10_retention_rate"]["value"], 0.75, places=6)

    def test_edge_insufficient_history_and_not_recovered_drawdown(self) -> None:
        # Only 6 months of data, peaking in month 2 and ending lower -> not_recovered & insufficient_history for 1y/3y/5y
        payload = {
            "frequency": "monthly",
            "nav_series": [
                {"date": "2025-01-31", "nav": 1.00},
                {"date": "2025-02-28", "nav": 1.25},
                {"date": "2025-03-31", "nav": 1.00},
                {"date": "2025-04-30", "nav": 0.90},
                {"date": "2025-05-31", "nav": 1.05},
                {"date": "2025-06-30", "nav": 1.10},
            ],
        }
        res = quant_engine.compute_performance(payload)
        self.assertEqual(res["status"], "ok")
        m = res["metrics"]
        self.assertEqual(m["annual_return_1y"]["value"], "insufficient_history")
        self.assertEqual(m["annual_return_3y"]["value"], "insufficient_history")
        self.assertEqual(m["annual_return_5y"]["value"], "insufficient_history")
        self.assertEqual(m["rolling_stability"]["value"], "insufficient_history")
        # Peak 1.25 -> trough 0.90 => (0.90 - 1.25)/1.25 = -0.28
        self.assertAlmostEqual(m["max_drawdown"]["value"], -0.28, places=6)
        self.assertEqual(m["drawdown_recovery_days"]["value"], "not_recovered")
        self.assertEqual(m["drawdown_recovery_days"]["status"], "not_recovered")

    def test_edge_benchmark_version_break(self) -> None:
        nav = _make_monthly_series(2025, 1, [0.01] * 12, start_nav=1.0, value_key="nav")
        bm = _make_monthly_series(2025, 1, [0.005] * 12, start_nav=100.0, value_key="value")
        payload = {
            "frequency": "monthly",
            "nav_series": nav,
            "benchmark_name": "New Benchmark v2",
            "benchmark_series": bm,
            "benchmark_versions": [
                {"effective_date": "2025-07-01", "name": "New Benchmark v2", "version": "v2"}
            ],
        }
        res = quant_engine.compute_performance(payload)
        m = res["metrics"]
        self.assertEqual(m["alpha"]["value"], "benchmark_version_break")
        self.assertEqual(m["information_ratio"]["value"], "benchmark_version_break")
        self.assertEqual(m["beta"]["value"], "benchmark_version_break")
        self.assertEqual(m["benchmark_used"]["status"], "benchmark_version_break")

    def test_edge_zero_volatility_and_zero_drawdown(self) -> None:
        # Constant NAV => zero volatility, zero drawdown, zero downside risk
        payload = {
            "frequency": "monthly",
            "nav_series": [
                {"date": "2025-01-31", "nav": 1.0},
                {"date": "2025-02-28", "nav": 1.0},
                {"date": "2025-03-31", "nav": 1.0},
                {"date": "2025-04-30", "nav": 1.0},
            ],
        }
        res = quant_engine.compute_performance(payload)
        m = res["metrics"]
        self.assertEqual(m["volatility"]["value"], 0.0)
        self.assertIsNone(m["sharpe_ratio"]["value"])
        self.assertEqual(m["sharpe_ratio"]["status"], "zero_denominator")
        self.assertIsNone(m["calmar_ratio"]["value"])
        self.assertEqual(m["calmar_ratio"]["status"], "zero_denominator")
        self.assertIsNone(m["sortino_ratio"]["value"])
        self.assertEqual(m["sortino_ratio"]["status"], "zero_denominator")


class TestCostModel(unittest.TestCase):
    def test_hand_verified_tcr_redemption_brackets_scale_and_breakeven(self) -> None:
        redemption_a = [
            {"min_days": 0, "max_days": 7, "fee": 0.015},
            {"min_days": 7, "max_days": 365, "fee": 0.005},
            {"min_days": 365, "max_days": 730, "fee": 0.0025},
            {"min_days": 730, "max_days": None, "fee": 0.0},
        ]
        redemption_c = [
            {"min_days": 0, "max_days": 7, "fee": 0.015},
            {"min_days": 7, "max_days": 30, "fee": 0.005},
            {"min_days": 30, "max_days": None, "fee": 0.0},
        ]
        payload = {
            "as_of": "2026-06-30",
            "source": "Fund Prospectus",
            "confidence": "L1",
            "management_fee": 0.012,
            "custody_fee": 0.002,
            "service_fee": 0.0,
            "subscription_fee": 0.0015,
            "redemption_schedule": redemption_a,
            "turnover_rate": 2.0,
            "turnover_basis": "double_sided",
            "one_way_trading_cost": 0.003,
            "gross_return_by_horizon": {"1y": 0.10, "3y": 0.30, "5y": 0.50},
            "peer_tcrs": [0.04, 0.05, 0.06, 0.07, 0.08],
            "peer_category": "active_equity",
            "current_scale_yi": 120.5,
            "scale_history_yi": [
                {"period": "2025Q3", "scale_yi": 95.0},
                {"period": "2026Q2", "scale_yi": 120.5},
            ],
            "compare_share_classes": {
                "step_years": 0.25,
                "max_horizon_years": 5.0,
                "class_a": {
                    "management_fee": 0.012,
                    "custody_fee": 0.002,
                    "service_fee": 0.0,
                    "subscription_fee": 0.0015,
                    "redemption_schedule": redemption_a,
                },
                "class_c": {
                    "management_fee": 0.012,
                    "custody_fee": 0.002,
                    "service_fee": 0.004,
                    "subscription_fee": 0.0,
                    "redemption_schedule": redemption_c,
                },
            },
        }
        res = quant_engine.compute_cost(payload)
        self.assertEqual(res["status"], "ok")
        m = res["metrics"]

        # Implicit cost = 2.0 * 0.003 = 0.006, MUST be estimated=True
        self.assertAlmostEqual(m["hidden_cost"]["value"], 0.006, places=6)
        self.assertTrue(m["hidden_cost"]["provenance"]["estimated"])
        self.assertIn("one_way_trading_cost", m["assumptions"]["value"])

        # Explicit annual = 0.014, implicit = 0.006 => 0.02/yr
        # 1y (365d -> red 0.0025): 0.0015 + 0.02 + 0.0025 = 0.024
        self.assertAlmostEqual(m["tcr_1y"]["value"], 0.024, places=6)
        # 3y (1095d -> red 0.0): 0.0015 + 0.06 + 0.0 = 0.0615
        self.assertAlmostEqual(m["tcr_3y"]["value"], 0.0615, places=6)
        # 5y (1825d -> red 0.0): 0.0015 + 0.10 + 0.0 = 0.1015
        self.assertAlmostEqual(m["tcr_5y"]["value"], 0.1015, places=6)

        # Erosion ratio 3y = 0.0615 / 0.30 = 0.205
        self.assertAlmostEqual(m["erosion_ratio"]["value"], 0.205, places=6)
        self.assertAlmostEqual(m["peer_tcr_median"]["value"], 0.06, places=6)
        self.assertAlmostEqual(m["fee_percentile"]["value"], 0.6, places=6)

        # Scale flags (>100亿 -> capacity_flag=True, liquidation_line_flag=False)
        self.assertTrue(m["capacity_flag"]["value"])
        self.assertFalse(m["liquidation_line_flag"]["value"])

        # Breakeven with stepwise redemption jump:
        # At h=0.75y (274d): A has sub 0.0015 + red 0.005 = 0.0065 extra vs C serv 0.003 => A > C
        # At h=1.00y (365d): A red drops to 0.0025 => extra = 0.004 vs C serv 0.004 => exact breakeven at h=1.0y!
        self.assertAlmostEqual(m["breakeven_horizon"]["value"], 1.0, places=4)

    def test_edge_liquidation_flag_and_continuous_breakeven(self) -> None:
        # No redemption fees: sub_a = 0.0015, serv_c = 0.004 => exact breakeven = 0.0015 / 0.004 = 0.375y
        payload = {
            "as_of": "2026-06-30",
            "management_fee": 0.005,
            "custody_fee": 0.001,
            "current_scale_yi": 1.2,
            "compare_share_classes": {
                "step_years": 0.25,
                "max_horizon_years": 3.0,
                "class_a": {"management_fee": 0.005, "custody_fee": 0.001, "service_fee": 0.0, "subscription_fee": 0.0015},
                "class_c": {"management_fee": 0.005, "custody_fee": 0.001, "service_fee": 0.004, "subscription_fee": 0.0},
            },
        }
        res = quant_engine.compute_cost(payload)
        m = res["metrics"]
        self.assertFalse(m["capacity_flag"]["value"])
        self.assertTrue(m["liquidation_line_flag"]["value"])
        self.assertAlmostEqual(m["breakeven_horizon"]["value"], 0.375, places=4)


class TestPortfolioView(unittest.TestCase):
    def test_weight_sum_not_100_returns_error_no_autonorm(self) -> None:
        payload = {
            "as_of": "2026-06-30",
            "weight_unit": "pct",
            "holdings": [
                {"fund_code": "000001", "weight": 60.0},
                {"fund_code": "000002", "weight": 30.0},
            ],
        }
        res = quant_engine.compute_portfolio(payload)
        self.assertEqual(res["status"], "weight_sum_error")
        self.assertAlmostEqual(res["weight_sum"]["value"], 90.0, places=4)

    def test_lookthrough_overlap_hhi_correlation_and_tail_correlation(self) -> None:
        # 60 monthly returns where bottom 5% (3 months) are synchronized crash months
        rets_a = [0.01 if i % 2 == 0 else -0.005 for i in range(60)]
        rets_b = [-0.005 if i % 2 == 0 else 0.01 for i in range(60)]
        # Inject 4 extreme crash months where both crash together (tail correlation -> +1.0)
        for idx, crash in ((10, -0.15), (20, -0.12), (30, -0.18), (40, -0.10)):
            rets_a[idx] = crash
            rets_b[idx] = crash * 1.1

        nav_a = _make_monthly_series(2020, 12, rets_a, start_nav=1.0)
        nav_b = _make_monthly_series(2020, 12, rets_b, start_nav=1.0)

        payload = {
            "as_of": "2025-12-28",
            "weight_unit": "ratio",
            "weight_basis": "net_asset_value",
            "tail_quantile": 0.05,
            "holdings": [
                {
                    "fund_code": "F1",
                    "fund_name": "Fund One",
                    "weight": 0.6,
                    "report_period": "2025Q3",
                    "asset_mix": {"equity": 0.8, "bond": 0.1, "cash": 0.1, "other": 0.0},
                    "sector_weights": {"tech": 0.6, "consumer": 0.4},
                    "top_holdings": [
                        {"stock_code": "600519", "stock_name": "Moutai", "weight": 0.10},
                        {"stock_code": "300750", "stock_name": "CATL", "weight": 0.08},
                    ],
                    "nav_series": nav_a,
                },
                {
                    "fund_code": "F2",
                    "fund_name": "Fund Two",
                    "weight": 0.4,
                    "report_period": "2025Q3",
                    "asset_mix": {"equity": 0.5, "bond": 0.4, "cash": 0.1, "other": 0.0},
                    "sector_weights": {"tech": 0.3, "finance": 0.7},
                    "top_holdings": [
                        {"stock_code": "600519", "stock_name": "Moutai", "weight": 0.05},
                        {"stock_code": "000858", "stock_name": "Wuliangye", "weight": 0.07},
                    ],
                    "nav_series": nav_b,
                },
            ],
        }
        res = quant_engine.compute_portfolio(payload)
        self.assertEqual(res["status"], "ok")
        m = res["metrics"]

        # Asset allocation: equity = 0.6*0.8 + 0.4*0.5 = 0.68; bond = 0.6*0.1 + 0.4*0.4 = 0.22; cash = 0.10
        self.assertAlmostEqual(m["asset_allocation"]["value"]["equity"], 0.68, places=6)
        self.assertAlmostEqual(m["asset_allocation"]["value"]["bond"], 0.22, places=6)
        self.assertAlmostEqual(m["asset_allocation"]["value"]["cash"], 0.10, places=6)

        # Lookthrough Moutai: 0.6*0.10 + 0.4*0.05 = 0.08; CATL: 0.048; Wuliangye: 0.028 => top10 = 0.156
        self.assertAlmostEqual(m["top10_lookthrough_weight"]["value"], 0.156, places=6)
        hidden = m["hidden_concentration"]["value"]
        self.assertEqual(len(hidden), 1)
        self.assertEqual(hidden[0]["stock_code"], "600519")
        self.assertAlmostEqual(hidden[0]["total_lookthrough_weight"], 0.08, places=6)

        # Fund HHI = 0.6^2 + 0.4^2 = 0.52
        self.assertAlmostEqual(m["hhi"]["value"], 0.52, places=6)

        # Correlation & Tail correlation (tail correlation should be near +1.0)
        self.assertIsNotNone(m["correlation_matrix"]["value"]["F1"]["F2"])
        self.assertGreater(m["tail_correlation"]["value"]["F1"]["F2"], 0.99)


class TestGoalBacksolveAndSip(unittest.TestCase):
    def test_goal_backsolve_exact_cagr_and_constraints(self) -> None:
        # 100,000 -> 200,000 in 10 years, zero contribution => exact CAGR = 2^(1/10) - 1
        expected_cagr = (2.0 ** 0.1) - 1.0
        payload = {
            "as_of": "2026-06-30",
            "target_amount": 200000.0,
            "initial_capital": 100000.0,
            "horizon_years": 10.0,
            "periodic_contribution": 0.0,
            "annual_cost_rate": 0.01,
            "assumed_annual_return": 0.06,
            "max_drawdown_tolerance": 0.20,
        }
        res = quant_engine.compute_goal_backsolve(payload)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["output_mode"], "constraints_only")
        m = res["metrics"]
        self.assertAlmostEqual(m["required_net_cagr"]["value"], expected_cagr, places=5)
        self.assertAlmostEqual(m["required_gross_cagr"]["value"], expected_cagr + 0.01, places=5)
        self.assertAlmostEqual(m["volatility_constraint"]["value"], 0.10, places=6)
        self.assertTrue(m["required_periodic_contribution"]["provenance"]["estimated"])
        self.assertGreater(m["projected_gap"]["value"], 0.0)

    def test_sip_xirr_positive_and_negative_convergence(self) -> None:
        # Exact +10% 1-year XIRR: -1000 on 2025-01-01, +1100 on 2026-01-01 (365 days)
        pos_res = quant_engine.compute_sip(
            {
                "cashflows": [
                    {"date": "2025-01-01", "amount": -1000.0},
                    {"date": "2026-01-01", "amount": 1100.0},
                ]
            }
        )
        self.assertEqual(pos_res["status"], "ok")
        self.assertAlmostEqual(pos_res["metrics"]["sip_xirr"]["value"], 0.10, places=5)

        # Exact -50% 1-year XIRR: -1000 on 2025-01-01, +500 on 2026-01-01 (tests negative convergence!)
        neg_res = quant_engine.compute_sip(
            {
                "cashflows": [
                    {"date": "2025-01-01", "amount": -1000.0},
                    {"date": "2026-01-01", "amount": 500.0},
                ]
            }
        )
        self.assertEqual(neg_res["status"], "ok")
        self.assertAlmostEqual(neg_res["metrics"]["sip_xirr"]["value"], -0.50, places=5)

        # Invalid same-sign cashflows -> validation_error status
        bad_res = quant_engine.compute_sip(
            {
                "cashflows": [
                    {"date": "2025-01-01", "amount": -1000.0},
                    {"date": "2026-01-01", "amount": -500.0},
                ]
            }
        )
        self.assertEqual(bad_res["status"], "validation_error")
        self.assertIsNone(bad_res["metrics"]["sip_xirr"]["value"])

    def test_sip_nav_schedule_and_target_return_backtest(self) -> None:
        nav = [
            {"date": "2025-01-01", "nav": 1.0},
            {"date": "2025-04-01", "nav": 1.0},
            {"date": "2025-07-01", "nav": 1.25},
            {"date": "2025-10-01", "nav": 1.20},
            {"date": "2026-01-01", "nav": 1.50},
        ]
        contribs = [
            {"date": "2025-01-01", "amount": 1000.0},
            {"date": "2025-04-01", "amount": 1000.0},
            {"date": "2025-07-01", "amount": 1000.0},
            {"date": "2025-10-01", "amount": 1000.0},
        ]
        res = quant_engine.compute_sip(
            {
                "nav_series": nav,
                "contributions": contribs,
                "target_return_rate": 0.20,
            }
        )
        self.assertEqual(res["status"], "ok")
        m = res["metrics"]
        self.assertAlmostEqual(m["sip_total_invested"]["value"], 4000.0, places=2)
        # Shares = 1000/1 + 1000/1 + 1000/1.25 + 1000/1.2 = 3633.333333; ending = * 1.5 = 5450.0
        self.assertAlmostEqual(m["sip_ending_value"]["value"], 5450.0, places=2)
        self.assertGreater(m["sip_xirr"]["value"], 0.40)
        bt = m["sip_target_return_backtest"]["value"]
        self.assertGreaterEqual(bt["trigger_count"], 1)


class TestCLIDeterminismAndCompliance(unittest.TestCase):
    def test_cli_stdin_file_determinism_and_no_forbidden_words(self) -> None:
        words = check_report.forbidden_words()
        payload = {
            "as_of": "2026-01-01",
            "cashflows": [
                {"date": "2025-01-01", "amount": -1000.0},
                {"date": "2025-07-01", "amount": -1000.0},
                {"date": "2026-01-01", "amount": 2250.0},
            ],
        }
        raw_in = json.dumps(payload)

        # Run twice via stdin and verify bit-for-bit identical output
        r1 = subprocess.run(
            [sys.executable, str(ENGINE_SCRIPT), "sip"],
            input=raw_in,
            capture_output=True,
            text=True,
            check=False,
        )
        r2 = subprocess.run(
            [sys.executable, str(ENGINE_SCRIPT), "sip"],
            input=raw_in,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, r2.stdout)

        # Run via --input file
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "in.json"
            p.write_text(raw_in, encoding="utf-8")
            r3 = subprocess.run(
                [sys.executable, str(ENGINE_SCRIPT), "sip", "--input", str(p)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertEqual(r1.stdout, r3.stdout)

        # Verify zero forbidden words in CLI output
        hits = [w for w in words if w in r1.stdout]
        self.assertEqual(hits, [], f"Forbidden words leaked in quant_engine output: {hits}")

    def test_cli_empty_input_returns_validation_error_exit_2(self) -> None:
        r = subprocess.run(
            [sys.executable, str(ENGINE_SCRIPT), "performance"],
            input="",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r.returncode, 2)
        parsed = json.loads(r.stdout)
        self.assertEqual(parsed["status"], "validation_error")


if __name__ == "__main__":
    unittest.main()
