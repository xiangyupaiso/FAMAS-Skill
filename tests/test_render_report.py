"""Unit and integration tests for tools/render_report.py and check_report.py delivery hygiene."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402
import render_report  # noqa: E402

PROV_L2 = {"source": "Wind Alice 万得金融数据", "as_of": "2026-11-06", "confidence": "L2"}
PROV_L1 = {"source": "基金定期报告原文", "as_of": "2026-09-30", "confidence": "L1"}


def make_first_run_payload() -> dict:
    """Build contract-compliant structured payload corresponding to runs/2026-11-07/first_run_report.html."""
    return {
        "workflow_id": "events/periodic_report_deep_read",
        "generated_at": "2026-11-07T10:30:00+08:00",
        "lens": "retail",
        "missing_fields": [
            "manager_commentary",
            "manager_outlook",
            "sector_allocation_in_report",
            "holder_structure",
        ],
        "source_conflicts": [
            {
                "field": "近 1 年回报",
                "values": "-28.578%（无窗口）vs -29.1839%（2025-11-07→2026-11-06）",
                "resolution": "采用带窗口与样本分母者，另一值列出不静默覆盖",
            },
            {
                "field": "份额总额单位",
                "values": "1,299,129.2748（标份）vs 12,991,292,748.11 份（季报原文）",
                "resolution": "一手文档优先，判结构化单位为万份，标 unit_mismatch",
            },
        ],
        "compliance_checked": True,
        "disclaimer": render_report.DISCLAIMER,
        "blocks": {
            "fund_profile": {
                "fund_code": "005827.OF",
                "fund_name": "易方达蓝筹精选混合",
                "fund_type": "偏股混合型",
                "benchmark": "沪深300指数收益率×45%+中证港股通综合指数收益率×35%+中债总指数收益率×20%（benchmark_version_unverified，未核对生效日）",
                "provenance": PROV_L1,
            },
            "performance_metrics": {
                "provenance": PROV_L2,
                "report_period": "2026Q3",
                "window": [
                    {
                        "label": "今年以来",
                        "period": "2026-01-01 → 2026-11-06",
                        "fund_return": -24.7006,
                        "benchmark_return": -9.7633,
                        "relative_diff": "-14.9373 pp",
                        "peer_rank": "8244 / 9484",
                    },
                    {
                        "label": "近 1 年",
                        "period": "2025-11-07 → 2026-11-06",
                        "fund_return": -29.1839,
                        "benchmark_return": -12.1683,
                        "relative_diff": "-17.0156 pp",
                        "peer_rank": "7769 / 9484",
                    },
                    {
                        "label": "近 3 年",
                        "period": "2023-11-07 → 2026-11-06",
                        "fund_return": -28.8389,
                        "benchmark_return": 15.4331,
                        "relative_diff": "-44.2720 pp",
                        "peer_rank": "6792 / 9484",
                    },
                ],
                "rolling_stability": [
                    {"date": "2026-10-08", "nav": 1.4333, "bench": 1.4333, "drawdown": 0.0},
                    {"date": "2026-10-16", "nav": 1.4180, "bench": 1.4250, "drawdown": -1.07},
                    {"date": "2026-10-26", "nav": 1.4110, "bench": 1.4210, "drawdown": -1.56},
                    {"date": "2026-11-06", "nav": 1.4023, "bench": 1.4190, "drawdown": -2.16},
                ],
            },
            "periodic_report": {
                "provenance": PROV_L2,
                "report_type": "季报",
                "report_period": "2026Q3",
                "disclosure_date": "2026-10-27",
                "source_doc": "2026年第3季度报告",
                "caveats": "季报未经审计",
                "not_disclosed_sections": ["auditor_opinion", "financial_statements"],
                "not_retrievable_sections": ["§4.4 报告期内基金投资策略和运作分析（document_title_match 剔除跨文档误召回）"],
                "portfolio_asset_mix": {"股票": 87.05, "现金与银行存款": 12.95},
                "top_holdings_in_report": [
                    {"rank": 1, "name": "贵州茅台", "market_value": "12.0639", "nav_ratio": "6.372%", "stock_ratio": "7.3197%"},
                    {"rank": 2, "name": "中国海洋石油", "market_value": "11.7853", "nav_ratio": "6.2249%", "stock_ratio": "7.1507%"},
                    {"rank": 3, "name": "腾讯控股", "market_value": "11.4693", "nav_ratio": "6.058%", "stock_ratio": "6.959%"},
                    {"rank": 4, "name": "百胜中国", "market_value": "10.8068", "nav_ratio": "5.708%", "stock_ratio": "6.557%"},
                    {"rank": 5, "name": "泸州老窖", "market_value": "8.6737", "nav_ratio": "4.5813%", "stock_ratio": "5.2627%"},
                    {"rank": 6, "name": "阿里巴巴-W", "market_value": "5.9133", "nav_ratio": "3.1233%", "stock_ratio": "3.5879%"},
                    {"rank": 7, "name": "山西汾酒", "market_value": "5.4679", "nav_ratio": "2.8881%", "stock_ratio": "3.3176%"},
                    {"rank": 8, "name": "五粮液", "market_value": "5.2756", "nav_ratio": "2.7865%", "stock_ratio": "3.201%"},
                    {"rank": 9, "name": "川投能源", "market_value": "4.8239", "nav_ratio": "2.5479%", "stock_ratio": "2.9269%"},
                    {"rank": 10, "name": "新易盛", "market_value": "4.4040", "nav_ratio": "2.3261%", "stock_ratio": "2.6721%"},
                ],
                "clause_consistency_findings": [
                    {"clause": "股票资产占基金资产 60%–95%", "observed": "股票市值占基金资产净值 87.0521%", "status": "分母口径不一致，不判定"},
                    {"clause": "持有一家公司证券市值 ≤ 基金资产净值 10%", "observed": "最大单只 6.372%", "status": "同口径，落在约束内"},
                    {"clause": "港股通股票 ≤ 股票资产 50%", "observed": "港股持仓占比未取到", "status": "missing"},
                ],
                "said_vs_done_findings": "管理人 §4.4 检索不可达（not_retrievable），本项不判定",
                "cross_period_narrative_diff": "上期原文未取到，列为待补字段",
                "quoted_excerpts": "§2 基金产品概况（已通过 document_title_match 校验）",
            },
            "counter_evidence": {
                "provenance": PROV_L2,
                "weakest_assumptions": "复合基准版本与持仓分母口径一致性假设尚未闭合",
                "counter_signals": ["近 3 年落后基准 44.27 pp", "行业配置接口返回空值"],
                "alternative_explanations": "同指标分歧可能来自截止日或复权净值口径差异",
                "invalidation_conditions": "取得基准三成分同窗口明细或官方更正持仓口径",
                "confidence_cap": "weak",
            },
            "synthesis": {
                "hypothesis": "复合基准数据与持仓接口口径正确，且报告期与业绩窗口可对齐。",
                "evidence_refs": "三组带窗口业绩、季报 §2 原文、招募说明书条款、前十大重仓与股票占比",
                "counter_evidence": "行业配置全空、持仓快照滞后 37 天、跨文档误召回已剔除",
                "invalidation_conditions": "取得基准变更公告与生效日后重估跨期相对表现",
                "veto_checks": {"triggered": ["missing_critical_fields", "unresolved_source_conflict", "benchmark_version_change"]},
                "star_rating": 4,
                "adaptability": [{"investor_type": "均衡型", "fit_level": "高", "rationale": "不应在 weak 下输出"}],
                "key_risks": [
                    {"description": "相对基准落后幅度较大且归因未闭合", "severity": "高", "monitoring": "季度持仓与行业配置披露"},
                ],
            },
        },
    }


def make_template_payload(template_name: str) -> dict:
    """Build realistic contract-compliant JSON payload for each of the 7 templates."""
    if template_name == "periodic_report_memo":
        return make_first_run_payload()

    base = {
        "generated_at": "2026-11-10T09:00:00+08:00",
        "lens": "retail",
        "missing_fields": [],
        "source_conflicts": [],
        "compliance_checked": True,
        "disclaimer": render_report.DISCLAIMER,
        "blocks": {
            "counter_evidence": {
                "provenance": PROV_L2,
                "weakest_assumptions": "历史波动与风格暴露在未来市场切换中可能变化",
                "alternative_explanations": "阶段性超额可能受单一行业贝塔驱动",
                "invalidation_conditions": "基金经理变更或重仓行业偏离超过 20%",
                "confidence_cap": "strong",
            },
            "synthesis": {
                "hypothesis": "标的风格与费率结构在当前窗口内保持稳定。",
                "evidence_refs": "Wind Alice 业绩与费率接口（L2，2026-11-06）",
                "counter_evidence": "需防范单一风格拥挤度上升导致的回撤放大",
                "invalidation_conditions": "连续两季前十大重仓换手率超 60%",
                "veto_checks": {"triggered": []},
                "risk_level": "中高风险",
                "horizon_fit": "3年以上",
                "suitable_for": "长期持有、可承受权益波动的投资者",
                "unsuitable_for": "短期资金或低波动诉求者",
                "adaptability": [{"investor_type": "进取型", "fit_level": "中", "rationale": "波动与收益特征匹配"}],
                "key_risks": [{"description": "权益市场系统性回撤风险", "severity": "中", "monitoring": "月度最大回撤"}],
            },
        },
    }

    if template_name == "rating_card":
        base["workflow_id"] = "core/a_single_fund"
        base["blocks"].update(
            {
                "fund_profile": {
                    "provenance": PROV_L1,
                    "fund_code": "110011.OF",
                    "fund_name": "示例精选混合A",
                    "fund_type": "偏股混合型",
                    "share_classes": "A/C",
                    "investment_scope": "A股及港股通优质权益资产",
                    "stock_position_range": "60%-95%",
                    "benchmark": "沪深300指数×80%+中债综合×20%（生效日 2024-01-01 已做版本核对）",
                    "special_clauses": "无特殊锁定条款",
                },
                "performance_metrics": {
                    "provenance": PROV_L2,
                    "report_period": "2026Q3",
                    "annual_return_1y": {"value": 12.45, "unit": "%", "benchmark": 8.10, "provenance": PROV_L2},
                    "annual_return_3y": {"value": 9.80, "unit": "%", "benchmark": 4.20, "provenance": PROV_L2},
                    "annual_return_5y": {"value": 11.20, "unit": "%", "benchmark": 5.50, "provenance": PROV_L2},
                    "alpha": {"value": 5.60, "unit": "%", "provenance": PROV_L2},
                    "max_drawdown": {"value": -18.30, "unit": "%", "provenance": PROV_L2},
                    "sharpe_ratio": {"value": 0.92, "provenance": PROV_L2},
                    "calmar_ratio": {"value": 0.54, "provenance": PROV_L2},
                    "top_sectors": {"食品饮料": 28.5, "电子": 21.0, "医药生物": 16.4, "电力设备": 12.1},
                },
                "cost_model": {
                    "provenance": PROV_L2,
                    "current_scale": {"value": "125.4亿元", "provenance": PROV_L2},
                    "management_fee": {"value": 1.2, "unit": "%", "provenance": PROV_L1},
                    "custody_fee": {"value": 0.2, "unit": "%", "provenance": PROV_L1},
                    "tcr_3y": {"value": 1.52, "unit": "%", "provenance": {**PROV_L2, "estimated": True}},
                },
                "people": {"provenance": PROV_L2, "managers": "张示例（任职 6.2 年）"},
                "macro_context": {"provenance": PROV_L2, "bond_10y": {"value": 2.15, "unit": "%", "provenance": PROV_L2}},
            }
        )
        base["blocks"]["synthesis"]["star_rating"] = 4
    elif template_name == "screening_report":
        base["workflow_id"] = "core/b_screen"
        base["blocks"].update(
            {
                "universe_scan": {
                    "provenance": PROV_L2,
                    "parsed_preference": "低波红利权益",
                    "scope": "全市场偏股与红利指数基金",
                    "screening_logic": "股息率前 30% 且近 3 年回撤低于同类均值",
                    "sample_funnel": "全市场 4200 -> 筛选后 18 -> 候选 3",
                    "exclusion_criteria": "成立不足 3 年或规模低于 2 亿元",
                    "match_score_weights": "风格纯度 40% + 回撤控制 30% + 费率 30%",
                    "candidate_pool": [
                        {"rank": 1, "fund_code": "510880.SH", "fund_name": "红利ETF示例", "match_score": 91.5, "target_exposure": "95%", "style_purity": "高", "as_of": "2026-11-06"},
                        {"rank": 2, "fund_code": "000001.OF", "fund_name": "红利低波示例", "match_score": 86.2, "target_exposure": "88%", "style_purity": "高", "as_of": "2026-11-06"},
                        {"rank": 3, "fund_code": "000002.OF", "fund_name": "价值红利示例", "match_score": 79.4, "target_exposure": "80%", "style_purity": "中", "as_of": "2026-11-06"},
                    ],
                },
                "relative_compare": {
                    "provenance": PROV_L2,
                    "report_period": "2026Q3",
                    "ranking_basis": "按综合匹配度降序",
                    "return_risk_matrix": "3 年年化 6.5%~9.2%，最大回撤 -12%~-16%",
                    "tcr_diff": "ETF 较主动型 3 年 TCR 低约 0.95%",
                    "manager_stability_matrix": "平均任职 5.4 年",
                    "overlap_matrix": {
                        "labels": ["510880", "000001", "000002"],
                        "values": [[1.0, 0.72, 0.41], [0.72, 1.0, 0.55], [0.41, 0.55, 1.0]],
                    },
                },
            }
        )
    elif template_name == "portfolio_diagnosis":
        base["workflow_id"] = "core/c_portfolio"
        base["inputs"] = {
            "holdings": [
                {"fund_code": "110011.OF", "fund_name": "均衡成长A", "weight": "40%", "fund_type": "偏股混合"},
                {"fund_code": "510880.SH", "fund_name": "红利ETF", "weight": "35%", "fund_type": "股票ETF"},
                {"fund_code": "000171.OF", "fund_name": "纯债示范A", "weight": "25%", "fund_type": "中长期纯债"},
            ]
        }
        base["blocks"].update(
            {
                "portfolio_view": {
                    "provenance": PROV_L2,
                    "weight_sum": "100%",
                    "weight_basis": "按最新市值权重",
                    "asset_allocation": {"股票": 68.5, "债券": 24.0, "现金及其他": 7.5},
                    "top_sectors_weighted": {"银行": 18.2, "食品饮料": 15.6, "公用事业": 11.4, "电子": 9.8},
                    "max_fund_weight": "40%",
                    "top10_lookthrough_weight": "29.4%",
                    "hhi": "0.145",
                    "style_exposure": "大盘价值偏均衡",
                    "correlation_matrix": {
                        "labels": ["均衡成长A", "红利ETF", "纯债示范A"],
                        "values": [[1.0, 0.62, -0.18], [0.62, 1.0, -0.12], [-0.18, -0.12, 1.0]],
                    },
                    "tail_correlation": "极端下跌期权益基金相关性升至 0.81",
                    "hidden_concentration": "前两大权益基金在金融与消费板块存在约 18% 重叠",
                },
                "cost_model": {
                    "provenance": PROV_L2,
                    "tcr_3y": {"value": 0.96, "unit": "%", "provenance": PROV_L2},
                    "erosion_ratio": "11.2%",
                    "breakeven_horizon": "1.8 年",
                },
            }
        )
    elif template_name == "alert_report":
        base["workflow_id"] = "core/d_monitor"
        base["inputs"] = {"watchlist": ["005827.OF", "110011.OF"], "check_interval": "daily"}
        base["alert_summary"] = {"high": 1, "medium": 1, "low": 0}
        base["alerts"] = [
            {
                "alert_id": "AL-001",
                "fund_code": "005827.OF",
                "fund_name": "示例混合A",
                "alert_type": "drawdown_breach",
                "priority": "high",
                "trigger_condition": "近 1 年回撤超过 -20%",
                "observed_value": {"value": -24.7, "unit": "%", "provenance": PROV_L2},
                "baseline_value": {"value": -20.0, "unit": "%", "provenance": PROV_L2},
                "details": "近 1 年净值回撤触发高优先级阈值",
                "detected_at": "2026-11-10",
            },
            {
                "alert_id": "AL-002",
                "fund_code": "110011.OF",
                "fund_name": "示例精选A",
                "alert_type": "scale_shift",
                "priority": "medium",
                "trigger_condition": "单季规模变动超 20%",
                "observed_value": {"value": -21.5, "unit": "%", "provenance": PROV_L2},
                "baseline_value": {"value": -20.0, "unit": "%", "provenance": PROV_L2},
                "details": "季末规模较上季下降 21.5%",
                "detected_at": "2026-11-10",
            },
        ]
        base["reassessment_refs"] = ["events/alert_reassessment (005827.OF)"]
        base["skipped_reason"] = "无"
    elif template_name == "decision_memo":
        base["workflow_id"] = "judgment/thesis_challenge"
        base["inputs"] = {"question": "该基金近 3 年超额收益是否主要来源于风格贝塔？"}
        base["out_of_scope"] = "不涉及择时预测与具体交易点位"
        base["market_state"] = "截至 2026-11-06，大盘价值相对占优"
        base["blocks"]["synthesis"]["opinion_refs"] = [
            {
                "institution": "示例证券研究所",
                "published_at": "2026-11-01",
                "title": "三季报公募持仓结构跟踪",
                "claim": "主动权益持仓向高股息板块温和切换",
                "opinion_ref": "OP-2026-1101",
            }
        ]
        base["blocks"]["synthesis"]["decision_log_ref"] = "DL-2026Q4-001"
    elif template_name == "calibration_report":
        base["workflow_id"] = "judgment/quarterly_calibration"
        base["inputs"] = {"review_period": "2026Q3", "decision_log_refs": ["DL-001", "DL-002"]}
        base["blocks"]["periodic_report"] = {"provenance": PROV_L1, "report_period": "2026Q3"}
        base["blocks"]["decision_log"] = {
            "calibration_notes": "统一使用复权单位净值与明确起止窗口",
            "records": [
                {
                    "log_id": "DL-001",
                    "hypothesis": "消费权重维持在 40% 以上",
                    "invalidation_conditions": "单季消费权重低于 30%",
                    "triggered": False,
                    "deviation": "实际权重 38.5%，未触发失效",
                    "error_layer": "无显著偏离",
                },
                {
                    "log_id": "DL-002",
                    "hypothesis": "单季规模稳定在 100 亿以上",
                    "invalidation_conditions": "规模跌破 80 亿元",
                    "triggered": True,
                    "deviation": "季末规模降至 76 亿元，触发复核",
                    "error_layer": "数据滞后层",
                },
            ],
        }
    return base


class TestRenderReport(unittest.TestCase):
    def test_all_seven_templates_render_and_pass_strict_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for tpl in render_report.SUPPORTED_TEMPLATES:
                with self.subTest(template=tpl):
                    payload = make_template_payload(tpl)
                    in_json = tmp_dir / f"{tpl}.json"
                    out_html = tmp_dir / f"{tpl}.html"
                    in_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(ROOT / "tools" / "render_report.py"),
                            str(in_json),
                            "-o",
                            str(out_html),
                            "--strict",
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    elapsed = time.perf_counter() - t0

                    self.assertEqual(proc.returncode, 0, f"{tpl} failed:\n{proc.stdout}\n{proc.stderr}")
                    self.assertTrue(out_html.is_file())
                    size = out_html.stat().st_size
                    self.assertLess(size, 500 * 1024, f"{tpl} HTML exceeds 500 KB: {size}")
                    self.assertLess(elapsed, 2.0, f"{tpl} CLI took too long: {elapsed:.2f}s")

                    html_text = out_html.read_text(encoding="utf-8")
                    self.assertIn(render_report.DISCLAIMER, html_text)
                    self.assertIn("@media print", html_text)
                    self.assertNotIn("https://cdn", html_text)
                    self.assertEqual(check_report.find_local_path_leaks(html_text), [])
                    self.assertEqual(check_report.find_unattributed_charts(html_text), [])

    def test_first_run_report_elements_and_charts(self) -> None:
        payload = make_first_run_payload()
        t0 = time.perf_counter()
        html_doc = render_report.render_report_html(payload)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0)
        self.assertLess(len(html_doc.encode("utf-8")), 500 * 1024)

        # 首屏结论、4 项 KPI 卡片、业绩对比条图、前十大重仓表、合同条款对照表、数据缺口与固定免责声明
        self.assertIn("核心风险提示（前置）", html_doc)
        self.assertIn("首屏结论", html_doc)
        self.assertEqual(html_doc.count('<div class="kpi">'), 4)
        self.assertIn("业绩与基准多窗口对比", html_doc)
        self.assertIn("<svg ", html_doc)
        self.assertIn("贵州茅台", html_doc)
        self.assertIn("股票资产占基金资产 60%–95%", html_doc)
        self.assertIn("missing_fields", html_doc)
        self.assertIn("source_conflicts", html_doc)
        self.assertIn(render_report.DISCLAIMER, html_doc)
        # confidence_cap = weak 不输出星级或适配度分档
        self.assertNotRegex(html_doc, r"星级\s*[:：]\s*[1-5]|适配度\s*[:：]\s*(高|中|低)")

    def test_missing_performance_and_holdings_graceful_fallback(self) -> None:
        payload = make_first_run_payload()
        payload["blocks"].pop("performance_metrics", None)
        payload["blocks"]["periodic_report"].pop("top_holdings_in_report", None)
        with tempfile.TemporaryDirectory() as tmp:
            in_json = Path(tmp) / "missing.json"
            out_html = Path(tmp) / "missing.html"
            in_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "render_report.py"), str(in_json), "-o", str(out_html), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            txt = out_html.read_text(encoding="utf-8")
            self.assertIn("该维度数据未覆盖", txt)

    def test_weak_confidence_cap_hides_star_and_fit_level(self) -> None:
        payload = make_template_payload("rating_card")
        payload["blocks"]["counter_evidence"]["confidence_cap"] = "weak"
        payload["blocks"]["synthesis"]["star_rating"] = 5
        payload["blocks"]["synthesis"]["adaptability"] = [
            {"investor_type": "稳健型", "fit_level": "高", "rationale": "应被隐藏"}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            in_json = Path(tmp) / "weak.json"
            out_html = Path(tmp) / "weak.html"
            in_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "render_report.py"), str(in_json), "-o", str(out_html), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            txt = out_html.read_text(encoding="utf-8")
            self.assertNotRegex(txt, r"星级\s*[:：]\s*[1-5]|适配度\s*[:：]\s*(高|中|低)")
            self.assertIn("无星级 / 无适配度分档", txt)

    def test_r1_r2_r3_provenance_and_xss_escaping(self) -> None:
        payload = make_template_payload("rating_card")
        # R1: 缺 provenance 渲染为 数据未覆盖
        payload["blocks"]["performance_metrics"].pop("provenance", None)
        payload["blocks"]["performance_metrics"]["annual_return_1y"] = {"value": 15.0, "unit": "%"}
        # R2: estimated: true 追加（估算）
        payload["blocks"]["performance_metrics"]["annual_return_3y"] = {
            "value": 9.5,
            "unit": "%",
            "provenance": {**PROV_L2, "estimated": True},
        }
        # R3: second_hand: true 追加 非一手来源，需核实原文
        payload["blocks"]["performance_metrics"]["annual_return_5y"] = {
            "value": 8.1,
            "unit": "%",
            "provenance": {"source": "财经媒体转述", "as_of": "2026-11-06", "confidence": "L3", "second_hand": True},
        }
        # XSS payload
        payload["blocks"]["fund_profile"]["fund_name"] = '<script>alert("xss")</script>'

        html_doc = render_report.render_report_html(payload)
        self.assertIn("数据未覆盖", html_doc)
        self.assertIn("（估算）", html_doc)
        self.assertIn("非一手来源，需核实原文", html_doc)
        self.assertNotIn('<script>alert("xss")</script>', html_doc)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_doc)

    def test_markdown_attachment_and_pdf_export(self) -> None:
        payload = make_first_run_payload()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            in_json = tmp_dir / "first_run.json"
            in_md = tmp_dir / "note.md"
            out_html = tmp_dir / "first_run.html"
            out_pdf = tmp_dir / "first_run.pdf"
            in_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            in_md.write_text("### 补充说明\n- 这是**安全渲染**的附加说明，含 `<img onerror=alert(1)>`。\n", encoding="utf-8")

            cmd = [
                sys.executable,
                str(ROOT / "tools" / "render_report.py"),
                str(in_json),
                "-o",
                str(out_html),
                "--markdown",
                str(in_md),
                "--strict",
            ]
            if render_report.find_headless_browser():
                cmd.extend(["--pdf", str(out_pdf)])

            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, f"CLI failed:\n{proc.stdout}\n{proc.stderr}")
            txt = out_html.read_text(encoding="utf-8")
            self.assertIn("安全渲染", txt)
            self.assertIn("&lt;img onerror=alert(1)&gt;", txt)
            if render_report.find_headless_browser():
                self.assertTrue(out_pdf.is_file())
                self.assertGreater(out_pdf.stat().st_size, 1000)


class TestDeliveryHygieneGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.words = check_report.forbidden_words()

    def scan_html(self, body: str) -> tuple[list[str], list[str]]:
        html_doc = (
            "<!DOCTYPE html><html><body>\n"
            "<p>基金业绩来源：Wind Alice · 置信度 L2 · 2026-11-06</p>\n"
            f"{body}\n"
            "<p>missing_fields: 无 · source_conflicts: 无分歧</p>\n"
            f"<footer><div class='disclaimer'>{check_report.DISCLAIMER}</div></footer>\n"
            "</body></html>\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.html"
            p.write_text(html_doc, encoding="utf-8")
            return check_report.scan(p, self.words)

    def test_blocks_local_file_path_leaks(self) -> None:
        for leak in (
            "file:///Users/alice/report.html",
            "/Users/alice/Desktop/data.json",
            "/home/dev/workspace/output.html",
            r"C:\Users\alice\Documents\fund.pdf",
        ):
            with self.subTest(leak=leak):
                errs, _ = self.scan_html(f"<p>参考路径：{leak}</p>")
                self.assertTrue(any("本地文件路径泄露" in e for e in errs), errs)

    def test_blocks_unattributed_svg_charts(self) -> None:
        errs_fig, _ = self.scan_html('<figure class="chart-card"><svg viewBox="0 0 100 50"></svg></figure>')
        self.assertTrue(any("缺少溯源标注" in e for e in errs_fig), errs_fig)

        errs_bare, _ = self.scan_html('<div><svg viewBox="0 0 100 50"></svg></div>')
        self.assertTrue(any("裸 <svg>" in e for e in errs_bare), errs_bare)

    def test_allows_attributed_svg_chart(self) -> None:
        errs, warns = self.scan_html(
            '<figure class="chart-card"><svg viewBox="0 0 100 50"></svg>'
            '<figcaption class="src">来源：Wind Alice · 时点：2026-11-06 · 等级：L2</figcaption></figure>'
        )
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])


if __name__ == "__main__":
    unittest.main()
