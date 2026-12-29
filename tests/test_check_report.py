"""Unit tests for tools/check_report.py and rendered template fixtures."""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402

DISCLAIMER = check_report.DISCLAIMER

TEMPLATE_NAMES = (
    "alert_report.md",
    "calibration_report.md",
    "decision_memo.md",
    "periodic_report_memo.md",
    "portfolio_diagnosis.md",
    "rating_card.md",
    "screening_report.md",
)


def make_report(
    body: str = "",
    *,
    trust: str = "来源：Wind Alice · 置信度 L2",
    date_text: str = "2027-01-15",
    missing_text: str = "未取到字段：无",
    conflict_text: str = "来源分歧：无分歧",
    disclaimer: str = DISCLAIMER,
    tail: str = "",
) -> str:
    """Build a minimal compliant report with customizable sections."""
    parts = [
        "## 基金分析报告",
        "### 核心风险提示（前置）",
        "- 市场有风险，基金过往业绩不预示未来表现。",
        f"- 基金净值与业绩数据（{trust} · {date_text}）",
        body,
        f"- {missing_text}",
        f"- {conflict_text}",
        tail,
        "---",
        disclaimer,
    ]
    return "\n".join(p for p in parts if p) + "\n"


def render_template_fixture(
    template_name: str,
    *,
    veto_triggered: bool = False,
    confidence_cap: str = "strong",
) -> str:
    """Render an actual template from templates/ with realistic compliant fixture values."""
    raw = (ROOT / "templates" / template_name).read_text(encoding="utf-8")
    suppress = veto_triggered or confidence_cap in {"weak", "invalid"}

    # Evaluate veto banner conditional blocks.
    def _eval_veto(match: re.Match[str]) -> str:
        return match.group(1) if veto_triggered else ""

    rendered = re.sub(
        r"\{%\s*if\s+synthesis\.veto_checks\.triggered\s*%\}\n?(.*?)\{%\s*endif\s*%\}\n?",
        _eval_veto,
        raw,
        flags=re.S,
    )

    # Evaluate rating/adaptability suppression conditional blocks.
    def _eval_suppression(match: re.Match[str]) -> str:
        return match.group(2) if suppress else match.group(1)

    rendered = re.sub(
        r"\{%\s*if\s+not\s+synthesis\.veto_checks\.triggered\s+and\s+counter_evidence\.confidence_cap\s+not\s+in\s+\[.*?\]\s*%\}\n?"
        r"(.*?)\{%\s*else\s*%\}\n?(.*?)\{%\s*endif\s*%\}\n?",
        _eval_suppression,
        rendered,
        flags=re.S,
    )
    # Strip remaining control tags while preserving inner body lines.
    rendered = re.sub(r"\{%.*?%\}", "", rendered)

    # Replace provenance(...) calls with realistic provenance strings.
    rendered = re.sub(
        r"\{\{\s*provenance\([^)]+\)\s*\}\}",
        "来源：Wind Alice · 时点：2027-01-15 · 等级：L2",
        rendered,
    )
    rendered = re.sub(
        r"\{\{\s*fixed_disclaimer\s*\}\}",
        DISCLAIMER,
        rendered,
    )

    replacements = {
        "envelope.workflow_id": "core/a_single_fund",
        "envelope.generated_at": "2027-01-15",
        "envelope.lens": "balanced",
        "envelope.missing_fields": "无",
        "envelope.source_conflicts": "无分歧",
        "periodic_report.report_type": "quarterly",
        "periodic_report.report_period": "2027Q1",
        "periodic_report.disclosure_date": "2027-04-22",
        "periodic_report.quoted_excerpts": "§2 基金产品概况（document_title_match 已校验）",
        "periodic_report.not_retrievable_sections": "无（document_title_match 已校验）",
        "counter_evidence.confidence_cap": confidence_cap,
        "synthesis.veto_checks.triggered": "liquidation_line" if veto_triggered else "",
        "synthesis.star_rating": "4",
        "synthesis.adaptability": "中",
        "a.fit_level": "中",
        "synthesis.evidence_refs": "来源：Wind Alice · 时点：2027-01-15 · 置信度 L2",
        "fund_profile.benchmark": "沪深300指数收益率×80%+中债综合指数收益率×20%（benchmark_version 生效日 2026-06-01 已核对）",
    }
    for key, val in replacements.items():
        rendered = re.sub(
            r"\{\{\s*" + re.escape(key) + r"(?:\s*\|[^}]+)?\s*\}\}",
            val,
            rendered,
        )

    # Replace remaining placeholders with neutral compliant text.
    rendered = re.sub(r"\{\{[^}]+\}\}", "示例数据（L2，2027-01-15）", rendered)

    # Ensure templates without explicit fund/source keywords in static text still represent a report.
    if template_name in {"decision_memo.md", "calibration_report.md", "portfolio_diagnosis.md"}:
        rendered = rendered.replace("### 数据说明", "### 数据说明\n- 基金数据源：Wind Alice · 置信度 L2 · 2027-01-15", 1)
    return rendered


class TestCheckReportRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.words = check_report.forbidden_words()

    def scan_text(self, text: str, suffix: str = ".md") -> tuple[list[str], list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / f"report{suffix}"
            p.write_text(text, encoding="utf-8")
            return check_report.scan(p, self.words)

    def test_forbidden_word_list_contains_jianyi_peizhi(self) -> None:
        self.assertIn("建议配置", self.words)

    def test_rule1_forbidden_words_blocks_jianyi_peizhi(self) -> None:
        errs, warns = self.scan_text(make_report("结论：建议配置该基金 30%。"))
        self.assertEqual(warns, [])
        self.assertTrue(any("建议配置" in e for e in errs), errs)

    def test_rule1_clean_report_passes(self) -> None:
        errs, warns = self.scan_text(make_report("该基金对稳健型投资者适配度中等，需关注回撤。"))
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_strip_meta_exempts_bounded_end_compliance_section_markdown(self) -> None:
        tail = (
            "### 九、合规闸（`envelope.compliance_checked = true`）\n\n"
            "C1 禁止词扫描 0 命中 · C3 全文无推荐/建议配置措辞 · C4 免责声明一致。\n"
        )
        errs, warns = self.scan_text(make_report("正常分析正文。", tail=tail))
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_strip_meta_exempts_end_compliance_meta_block(self) -> None:
        tail = (
            "### 九、合规自检\n"
            "<!-- compliance-meta:start -->\n"
            "- [x] C1 禁止词扫描 0 命中\n"
            "- [x] C3 无推荐与建议配置措辞\n"
            "<!-- compliance-meta:end -->\n"
        )
        errs, warns = self.scan_text(make_report("正常分析正文。", tail=tail))
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_strip_meta_exempts_end_compliance_section_html(self) -> None:
        html = (
            "<html><body>\n"
            "<h2>核心风险提示（前置）</h2>\n"
            "<p>市场有风险，基金过往业绩不预示未来表现。</p>\n"
            "<p>基金业绩来源：Wind Alice · 置信度 L2 · 2027-01-15</p>\n"
            "<p>missing_fields: 无 · source_conflicts: 无分歧</p>\n"
            "<h3>合规闸</h3>\n"
            "<p>C1 禁止词扫描 0 命中 · C3 无推荐措辞</p>\n"
            "</div>\n"
            f"<footer><div class='disclaimer'>{DISCLAIMER}</div></footer>\n"
            "</body></html>\n"
        )
        errs, warns = self.scan_text(html, suffix=".html")
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_strip_meta_blocks_body_c1_bypass(self) -> None:
        body = (
            "### 一、分析结论\n"
            "C1 建议配置该基金，值得入手\n\n"
            "### 二、风险说明\n"
            "历史业绩不代表未来。\n"
        )
        errs, _ = self.scan_text(make_report(body))
        self.assertTrue(any("禁止词命中" in e for e in errs), errs)

    def test_strip_meta_blocks_arbitrary_compliance_meta_in_body(self) -> None:
        body = (
            "### 一、分析结论\n"
            "<!-- compliance-meta:start -->\n"
            "强烈推荐买入，目标价 2.50\n"
            "<!-- compliance-meta:end -->\n\n"
            "### 二、风险说明\n"
            "历史业绩不代表未来。\n"
        )
        errs, _ = self.scan_text(make_report(body))
        self.assertTrue(any("禁止词命中" in e for e in errs), errs)

    def test_strip_meta_blocks_arbitrary_compliance_meta_without_heading(self) -> None:
        tail = (
            "<!-- compliance-meta:start -->\n"
            "建议配置该基金，稳赚无风险收益\n"
            "<!-- compliance-meta:end -->\n"
        )
        errs, _ = self.scan_text(make_report("正常正文。", tail=tail))
        self.assertTrue(any("禁止词命中" in e for e in errs), errs)

    def test_strip_meta_blocks_non_checklist_line_inside_compliance_section(self) -> None:
        tail = (
            "### 九、合规闸\n"
            "- C1 禁止词扫描 0 命中\n"
            "- 附注：强烈推荐买入该基金\n"
        )
        errs, _ = self.scan_text(make_report("正常正文。", tail=tail))
        self.assertTrue(any("禁止词命中" in e for e in errs), errs)

    def test_strip_meta_blocks_compliance_heading_followed_by_body_section(self) -> None:
        body = (
            "### 合规闸\n"
            "- C1 建议配置，强烈推荐\n\n"
            "### 后续正文\n"
            "更多分析内容。\n"
        )
        errs, _ = self.scan_text(make_report(body))
        self.assertTrue(any("禁止词命中" in e for e in errs), errs)

    def test_rule2_missing_disclaimer_fails(self) -> None:
        errs, _ = self.scan_text(make_report("正常正文。", disclaimer="非标准免责声明。"))
        self.assertTrue(any("固定免责声明" in e for e in errs), errs)

    def test_non_report_emits_warning_only(self) -> None:
        text = f"这是一份普通说明文档。\n\n{DISCLAIMER}\n"
        errs, warns = self.scan_text(text)
        self.assertEqual(errs, [])
        self.assertTrue(any("非报告类产物" in w for w in warns), warns)

    def test_non_report_marker_exempts_legitimate_probe_log(self) -> None:
        text = (
            "<!-- famas:non-report -->\n"
            "# 字段探测记录\n"
            "基金净值接口实测正常，38 个语义字段 → 实测覆盖。\n"
        )
        errs, warns = check_report.scan_text(text, ".md", self.words)
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_non_report_marker_cannot_bypass_minimal_violating_report_pair(self) -> None:
        base_report = (
            "## 基金分析报告\n"
            "基金净值来源：模型记忆（L4）\n"
            "星级：5\n"
        )
        base_errs, base_warns = check_report.scan_text(base_report, ".md", self.words)
        self.assertEqual(len(base_errs), 6, base_errs)
        self.assertEqual(len(base_warns), 1, base_warns)

        trailing_marked = base_report + "<!-- famas:non-report -->\n"
        trailing_errs, trailing_warns = check_report.scan_text(trailing_marked, ".md", self.words)
        self.assertGreaterEqual(len(trailing_errs), len(base_errs), trailing_errs)
        self.assertEqual(len(trailing_warns), len(base_warns), trailing_warns)
        self.assertTrue(any("[Non-Report]" in e for e in trailing_errs), trailing_errs)
        self.assertTrue(any("[L4/C7]" in e for e in trailing_errs), trailing_errs)

    def test_non_report_marker_at_top_still_blocks_report_and_untyped_fund_doc(self) -> None:
        leading_report = (
            "<!-- famas:non-report -->\n"
            "## 基金分析报告\n"
            "基金净值来源：模型记忆（L4）\n"
            "星级：5\n"
        )
        errs, warns = check_report.scan_text(leading_report, ".md", self.words)
        self.assertTrue(any("[Non-Report]" in e for e in errs), errs)
        self.assertTrue(any("[L4/C7]" in e for e in errs), errs)
        self.assertEqual(len(warns), 1, warns)

        untyped_fund_doc = (
            "<!-- famas:non-report -->\n"
            "# 005827 净值表现\n"
            "近 1 年净值涨幅 +15%。\n"
        )
        errs2, _ = check_report.scan_text(untyped_fund_doc, ".md", self.words)
        self.assertTrue(any("[Non-Report]" in e for e in errs2), errs2)
        self.assertTrue(any("[C4]" in e for e in errs2), errs2)

    def test_rule3_missing_trust_level_fails(self) -> None:
        errs, _ = self.scan_text(make_report("正常正文。", trust="来源：Wind Alice"))
        self.assertTrue(any("可信度等级" in e for e in errs), errs)

    def test_rule3_date_regex_accepts_2027_iso_and_quarter_and_chinese(self) -> None:
        for date_marker in ("2027-01-15", "2027-03", "2027Q1", "2028H1", "2027年", "报告期", "截止"):
            with self.subTest(date_marker=date_marker):
                errs, warns = self.scan_text(make_report("正常正文。", date_text=date_marker))
                self.assertEqual(errs, [])
                self.assertEqual(warns, [])

    def test_rule3_missing_date_or_literal_yyyyq_fails(self) -> None:
        for bad_date in ("近期数据", "YYYYQ"):
            with self.subTest(bad_date=bad_date):
                errs, _ = self.scan_text(make_report("正常正文。", date_text=bad_date))
                self.assertTrue(any("数据时点" in e for e in errs), errs)

    def test_rule4_missing_fields_and_source_conflicts(self) -> None:
        errs, warns = self.scan_text(
            make_report("正常正文。", missing_text="说明：完整", conflict_text="核对：一致")
        )
        self.assertTrue(any("数据缺口" in e for e in errs), errs)
        self.assertTrue(any("来源分歧" in w for w in warns), warns)

    def test_rule5_doc_identity_check_positive_and_negative(self) -> None:
        errs_bad, _ = self.scan_text(make_report("引用了 §4.4 报告期内基金投资策略和运作分析 原文摘录。"))
        self.assertTrue(any("文档身份校验" in e for e in errs_bad), errs_bad)

        errs_ok, _ = self.scan_text(
            make_report("引用了 §4.4 原文摘录，已完成 document_title_match 校验。")
        )
        self.assertEqual(errs_ok, [])

    def test_rule6_benchmark_version_check_positive_and_negative(self) -> None:
        errs_bad, _ = self.scan_text(make_report("本基金业绩比较基准为沪深300×80%+中债×20%。"))
        self.assertTrue(any("业绩比较基准" in e for e in errs_bad), errs_bad)

        errs_ok, _ = self.scan_text(
            make_report("本基金业绩比较基准为沪深300×80%+中债×20%（生效日 2026-06-01，已做版本核对）。")
        )
        self.assertEqual(errs_ok, [])

    def test_rule7_estimated_check_positive_and_negative(self) -> None:
        errs_bad, _ = self.scan_text(make_report("交易成本字段标记为 estimated，数值 0.35%。"))
        self.assertTrue(any("estimated" in e for e in errs_bad), errs_bad)

        errs_ok, _ = self.scan_text(make_report("交易成本字段标记为 estimated（假设驱动估算）。"))
        self.assertEqual(errs_ok, [])

    def test_rule8_strong_report_with_star_rating_passes(self) -> None:
        for text in (
            "本轮结论强度为 strong，星级：4，适配度：高。",
            "本轮结论强度为 `strong`，星级：5。",
            "confidence_cap = strong，星级：4，适配度：中。",
        ):
            with self.subTest(text=text):
                errs, warns = self.scan_text(make_report(text))
                self.assertEqual(errs, [])
                self.assertEqual(warns, [])

    def test_rule8_weak_or_invalid_with_rating_fails(self) -> None:
        cases = (
            ("confidence_cap = weak，星级：4。", "weak"),
            ("confidence_cap = invalid，星级：3。", "invalid"),
            ("本轮结论强度为 weak，适配度：中。", "weak"),
            ("本轮结论强度为 `invalid`，适配度：高。", "invalid"),
            ("本轮结论强度：invalid，星级：2。", "invalid"),
            ("- 置信度上限：weak\n- 稳健型：适配度 高", "weak"),
            ("| 置信度上限 | invalid |\n- 星级：★★★★", "invalid"),
        )
        for text, expected_level in cases:
            with self.subTest(text=text):
                errs, _ = self.scan_text(make_report(text))
                self.assertTrue(any(expected_level in e and "星级" in e for e in errs), errs)

    def test_rule8_weak_or_invalid_without_rating_passes(self) -> None:
        for text in (
            "confidence_cap = weak，按框架不输出星级或适配度分档。",
            "confidence_cap = invalid，按框架仅列出失效原因与观测指标。",
            "| 置信度上限 | weak |\n- 按框架不输出星级与适配度分档。",
        ):
            with self.subTest(text=text):
                errs, warns = self.scan_text(make_report(text))
                self.assertEqual(errs, [])
                self.assertEqual(warns, [])

    def test_rule8_veto_banner_with_rating_or_tier_fails(self) -> None:
        cases = (
            "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n- 星级：3",
            "- **前提不成立（一票否决）**：liquidation_line\n- 适配度：中",
            "- **前提不成立**：manager_penalty\n- 稳健型：适配度 高",
            "- 一票否决项已触发 → style_drift\n- 星级：★★★★",
        )
        for text in cases:
            with self.subTest(text=text):
                errs, _ = self.scan_text(make_report(text))
                self.assertTrue(any("一票否决已触发" in e and "星级" in e for e in errs), errs)

    def test_rule8_veto_banner_without_rating_passes(self) -> None:
        cases = (
            "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n- 本轮不输出星级与适配度分档。",
            "- **前提不成立（一票否决）**：liquidation_line\n- 置信度上限：`invalid`，仅关注失效条件。",
        )
        for text in cases:
            with self.subTest(text=text):
                errs, warns = self.scan_text(make_report(text))
                self.assertEqual(errs, [])
                self.assertEqual(warns, [])

    def test_self_test_passes(self) -> None:
        self.assertEqual(check_report.self_test(self.words), [])


class TestTemplatesAndRuns(unittest.TestCase):
    def test_all_seven_rendered_templates_pass_strict_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for name in TEMPLATE_NAMES:
                (tmp_dir / name).write_text(render_template_fixture(name), encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "check_report.py"), "--path", str(tmp_dir), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"check_report.py --strict failed on rendered templates:\n{proc.stdout}\n{proc.stderr}",
            )

    def test_suppressed_templates_omit_ratings_and_pass_strict_cli(self) -> None:
        suppressed_templates = ("rating_card.md", "decision_memo.md", "portfolio_diagnosis.md")
        scenarios = (
            ("veto", True, "strong"),
            ("weak", False, "weak"),
            ("invalid", False, "invalid"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for tpl_name in suppressed_templates:
                for label, veto_triggered, confidence_cap in scenarios:
                    rendered = render_template_fixture(
                        tpl_name,
                        veto_triggered=veto_triggered,
                        confidence_cap=confidence_cap,
                    )
                    self.assertIsNone(
                        check_report.RATING_OR_TIER_RE.search(rendered),
                        f"{tpl_name} ({label}) should suppress star rating and adaptability tier",
                    )
                    (tmp_dir / f"{Path(tpl_name).stem}_{label}.md").write_text(
                        rendered,
                        encoding="utf-8",
                    )

            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "check_report.py"), "--path", str(tmp_dir), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"check_report.py --strict failed on suppressed templates:\n{proc.stdout}\n{proc.stderr}",
            )

    def test_render_md_has_no_forbidden_words(self) -> None:
        words = check_report.forbidden_words()
        text = (ROOT / "templates" / "_render.md").read_text(encoding="utf-8")
        hits = [w for w in words if w in text]
        self.assertEqual(hits, [], f"Forbidden words found in templates/_render.md: {hits}")

    def test_existing_runs_pass_strict_cli(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_report.py"), "--path", str(ROOT / "runs"), "--strict"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"check_report.py --strict failed on runs/:\n{proc.stdout}\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
