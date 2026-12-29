"""Unit tests for asset-class modular extension packs, routing, and degradation."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402


class TestAssetClassModules(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sem = yaml.safe_load((ROOT / "data" / "semantic-fields.yaml").read_text(encoding="utf-8"))
        cls.fields = cls.sem["fields"]
        cls.contract = json.loads((ROOT / "contracts" / "famas.contract.json").read_text(encoding="utf-8"))
        cls.blocks = cls.contract["blocks"]
        cls.registry = yaml.safe_load((ROOT / "core" / "capability-registry.yaml").read_text(encoding="utf-8"))
        cls.router_txt = (ROOT / "core" / "router.md").read_text(encoding="utf-8")
        cls.vetoes = yaml.safe_load((ROOT / "judgment" / "veto-rules.yaml").read_text(encoding="utf-8"))["vetoes"]

    def test_semantic_fields_cover_all_new_domains_with_asset_classes(self) -> None:
        expected_new_fields = {
            "etf_iopv_premium": "etf",
            "tracking_error_metrics": "etf",
            "intraday_liquidity": "etf",
            "bond_duration_convexity": "bond",
            "credit_rating_distribution": "bond",
            "bond_leverage_repo": "bond",
            "bond_static_ytm_cb": "bond",
            "mmf_yield_metrics": "money_market",
            "mmf_shadow_deviation": "money_market",
            "sip_schedule_input": "all",
        }
        for fname, meta in self.fields.items():
            self.assertIn("asset_classes", meta, f"Field {fname} missing asset_classes tag")
            self.assertTrue(meta["asset_classes"], f"Field {fname} has empty asset_classes")
        for fname, expected_ac in expected_new_fields.items():
            self.assertIn(fname, self.fields)
            self.assertIn(expected_ac, self.fields[fname]["asset_classes"])
            self.assertIn("trust_min", self.fields[fname])
            self.assertIn("freshness", self.fields[fname])
        self.assertEqual(self.fields["sip_schedule_input"].get("source_type"), "user-input")

    def test_contract_blocks_cover_new_capabilities_and_relative_compare_extension(self) -> None:
        for blk in ("etf_mechanics", "fixed_income_risk", "money_market_profile", "sip_backtest"):
            self.assertIn(blk, self.blocks)
            self.assertEqual(self.blocks[blk]["layer"], "fact")
            self.assertTrue(self.blocks[blk]["provenance_required"])
        rel_fields = set(self.blocks["relative_compare"]["fields"])
        self.assertTrue({"asset_class", "asset_class_dimensions", "asset_class_matrix"} <= rel_fields)

    def test_five_core_scenarios_have_independent_workflows_without_unrelated_inputs(self) -> None:
        expected_workflows = {
            "asset-classes/bond_analysis": {"fund_code"},
            "asset-classes/money_market_check": {"fund_code"},
            "asset-classes/etf_deep_dive": {"fund_code"},
            "core/e_compare": {"fund_codes"},
            "research/sip_backtest": {"fund_code", "sip_schedule"},
        }
        for wid, req_inputs in expected_workflows.items():
            wf_path = ROOT / "workflows" / f"{wid}.yaml"
            self.assertTrue(wf_path.exists(), f"Missing workflow file {wf_path}")
            wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
            self.assertEqual(wf["id"], wid)
            actual_req = {k for k, v in wf["inputs"].items() if v.get("required") is True}
            self.assertEqual(actual_req, req_inputs, f"Required inputs mismatch for {wid}")
            self.assertIn(f"| `{wid}` |", self.router_txt)

        # Ensure core/e_compare does NOT require preference
        e_compare = yaml.safe_load((ROOT / "workflows" / "core" / "e_compare.yaml").read_text(encoding="utf-8"))
        self.assertNotIn("preference", e_compare["inputs"])

    def test_active_equity_workflows_isolated_from_non_equity_capabilities(self) -> None:
        non_equity_caps = {"etf_mechanics", "fixed_income_risk", "money_market_profile", "sip_backtest"}
        for wid in ("core/a_single_fund", "core/b_screen"):
            wf_txt = (ROOT / "workflows" / f"{wid}.yaml").read_text(encoding="utf-8")
            for cap in non_equity_caps:
                self.assertNotIn(cap, wf_txt, f"Active equity workflow {wid} must not load {cap}")
            self.assertNotIn("asset-classes/", wf_txt)

    def test_non_equity_veto_rules_registered(self) -> None:
        veto_ids = {v["id"] for v in self.vetoes}
        for expected in (
            "etf_high_premium",
            "bond_credit_migration",
            "bond_leverage_breach",
            "mmf_shadow_deviation_breach",
        ):
            self.assertIn(expected, veto_ids)

    def test_degraded_bond_report_with_missing_fields_passes_strict_gate(self) -> None:
        words = check_report.forbidden_words()
        degraded_report = (
            "## 资产类别专项分析报告 — 000171 某纯债基金\n\n"
            "**工作流**：asset-classes/bond_analysis · **生成时间**：2027-01-15 · **视角**：retail\n\n"
            "### 数据说明\n"
            "- 基础档案时点：来源：Wind AIFin · 时点：2027-01-15 · 等级：L1\n"
            "- 季报披露数据为报告期末快照（2026Q4），非实时\n\n"
            "### 核心风险提示（前置）\n"
            "- 关键固收字段缺失（久期与信用评级分布），按框架触发 missing_critical_fields 降级\n\n"
            "### 二、债基与固收+风险画像（报告期 2026Q4）\n"
            "- 修正久期：数据未覆盖（已跳过利率敏感度计算，未做估算填补）\n"
            "- 杠杆率：1.18x（来源：定期报告 · 时点：2026Q4 · 等级：L1）\n\n"
            "### 四、四段式判断（适配度框架）\n"
            "- **置信度上限**：`confidence_cap = weak`（按框架不输出星级或适配度分档）\n\n"
            "### 六、数据缺口与来源分歧\n"
            "- 未取到字段：`bond_duration_convexity`、`credit_rating_distribution`\n"
            "- 来源分歧：无分歧\n\n"
            "---\n"
            f"{check_report.DISCLAIMER}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "degraded_bond.md"
            p.write_text(degraded_report, encoding="utf-8")
            errs, warns = check_report.scan(p, words)
            self.assertEqual(errs, [], f"Expected 0 errors on degraded bond report, got {errs}")
            self.assertEqual(warns, [], f"Expected 0 warnings on degraded bond report, got {warns}")

            # Adding a star rating under weak must fail the compliance gate
            bad_report = re.sub(
                r"按框架不输出星级或适配度分档",
                "星级：4",
                degraded_report,
            )
            p_bad = Path(tmp) / "degraded_bond_bad.md"
            p_bad.write_text(bad_report, encoding="utf-8")
            errs_bad, _ = check_report.scan(p_bad, words)
            self.assertTrue(any("weak" in e and "星级" in e for e in errs_bad), errs_bad)


if __name__ == "__main__":
    unittest.main()
