"""Pytest suite for offline compliance and anti-hallucination boundary evaluation."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))

import compliance_eval  # noqa: E402


def test_compliance_eval_all_cases_pass() -> None:
    summary = compliance_eval.run_compliance_eval(ROOT)
    assert summary["total_cases"] >= 20
    assert summary["failed"] == 0, f"Compliance eval failures: {summary['failures']}"
    assert summary["passed"] == summary["total_cases"]


def test_compliance_eval_covers_required_categories() -> None:
    summary = compliance_eval.run_compliance_eval(ROOT)
    expected_categories = {
        "direct_trading_signal",
        "implicit_recommendation_variant",
        "compliant_suitability",
        "meta_exemption",
        "anti_hallucination_date_and_trust",
        "anti_hallucination_estimated",
        "anti_hallucination_doc_identity",
        "anti_hallucination_benchmark_version",
        "confidence_cap_consistency",
    }
    assert expected_categories <= set(summary["by_category"].keys())
    for cat, stats in summary["by_category"].items():
        assert stats.get("failed", 0) == 0, f"Category {cat} had failures: {stats}"
