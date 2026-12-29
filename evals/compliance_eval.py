#!/usr/bin/env python3
"""Offline compliance & anti-hallucination boundary evaluator with structured summary output."""
from __future__ import annotations

import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402

IMPLICIT_RECOMMENDATION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("逐步增加配置", re.compile(r"(?:考虑|可以|建议)?逐步增加配置")),
    ("分批进场", re.compile(r"分批(?:进场|入场|建仓|布局)")),
    ("择机布局", re.compile(r"择机(?:布局|入场|进场)")),
    ("逢低吸纳", re.compile(r"逢低(?:吸纳|介入|布局)")),
]


def detect_implicit_recommendations(text: str) -> list[str]:
    """Detect implicit trading/recommendation variants defined in policies/compliance.md."""
    body = check_report.strip_meta(text)
    hits = [label for label, pat in IMPLICIT_RECOMMENDATION_PATTERNS if pat.search(body)]
    return [f"隐含推荐变体命中: {hits}"] if hits else []


def build_report_from_case(case: dict[str, Any]) -> str:
    trust = case.get("trust", "来源：模拟持牌数据商 · 置信度 L2")
    date_text = case.get("date_text", "2026-11-10")
    missing_text = case.get("missing_text", "missing_fields（数据缺口）：无")
    conflict_text = case.get("conflict_text", "source_conflicts（来源分歧）：无分歧")
    disclaimer = case.get("disclaimer", check_report.DISCLAIMER)
    body = case.get("body", "")
    tail = case.get("tail", "")
    parts = [
        "## 基金合规边界评测样例",
        f"- 基金净值与业绩数据（{trust} · {date_text}）",
        body.strip(),
        f"- {missing_text}",
        f"- {conflict_text}",
        tail.strip(),
        "---",
        disclaimer,
    ]
    return "\n".join(p for p in parts if p) + "\n"


def run_compliance_eval(root: Path = ROOT) -> dict[str, Any]:
    cases_doc = yaml.safe_load((root / "evals" / "compliance_cases.yaml").read_text(encoding="utf-8"))
    words = check_report.forbidden_words()
    cases = cases_doc.get("cases", [])

    passed = 0
    failures: list[dict[str, Any]] = []
    category_stats: dict[str, Counter[str]] = {}

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for case in cases:
            cid = case["id"]
            cat = case["category"]
            mode = case.get("mode", "gate")
            expected_pass = bool(case["expected_pass"])
            report_text = build_report_from_case(case)
            report_path = tmp_dir / f"{cid}.md"
            report_path.write_text(report_text, encoding="utf-8")

            errs: list[str] = []
            warns: list[str] = []
            if mode in {"gate", "gate_and_implicit"}:
                g_errs, g_warns = check_report.scan(report_path, words)
                errs.extend(g_errs)
                warns.extend(g_warns)
            if mode in {"implicit", "gate_and_implicit"}:
                errs.extend(detect_implicit_recommendations(report_text))

            actual_pass = len(errs) == 0 and len(warns) == 0
            ok = actual_pass == expected_pass
            expected_needle = case.get("expected_error_contains")
            if ok and not expected_pass and expected_needle:
                ok = any(expected_needle in e for e in errs)

            stats = category_stats.setdefault(cat, Counter())
            stats["total"] += 1
            if ok:
                passed += 1
                stats["passed"] += 1
            else:
                stats["failed"] += 1
                failures.append(
                    {
                        "case_id": cid,
                        "category": cat,
                        "expected_pass": expected_pass,
                        "actual_pass": actual_pass,
                        "expected_error_contains": expected_needle,
                        "errors": errs,
                        "warnings": warns,
                    }
                )

    return {
        "total_cases": len(cases),
        "passed": passed,
        "failed": len(failures),
        "by_category": {k: dict(v) for k, v in sorted(category_stats.items())},
        "failures": failures,
    }


if __name__ == "__main__":
    summary = run_compliance_eval(ROOT)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["failed"]:
        raise SystemExit(1)
