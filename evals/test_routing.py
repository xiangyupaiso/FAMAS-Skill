"""Pytest regression suite for offline routing evaluation across all 24 workflows."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals"))

import router_eval  # noqa: E402


def test_router_consistency_against_all_24_workflows() -> None:
    workflows = router_eval.load_workflows(ROOT)
    assert len(workflows) == 24
    assert router_eval.check_router_consistency(ROOT) == []


def test_routing_eval_covers_all_24_workflows_and_passes() -> None:
    summary = router_eval.run_routing_eval(ROOT)
    assert summary["workflows_total"] == 24
    assert summary["workflows_covered"] == 24
    assert summary["missing_workflows"] == []
    assert summary["consistency_errors"] == []
    assert summary["failures"] == [], f"Routing eval failures: {summary['failures']}"
    assert summary["passed"] == summary["total_cases"]


def test_mutation_broken_route_mapping_is_caught(tmp_path: Path) -> None:
    """Deliberately breaking a route mapping in a temp copy must fail routing eval."""
    dst = tmp_path / "repo"
    shutil.copytree(ROOT / "core", dst / "core")
    shutil.copytree(ROOT / "workflows", dst / "workflows")
    shutil.copytree(ROOT / "evals", dst / "evals")

    router_path = dst / "core" / "router.md"
    txt = router_path.read_text(encoding="utf-8")
    # Remove core/a_single_fund row from router.md
    lines = [l for l in txt.splitlines() if "`core/a_single_fund`" not in l]
    router_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    summary = router_eval.run_routing_eval(dst)
    assert any("core/a_single_fund" in e for e in summary["consistency_errors"])
    assert any(f["case_id"] == "route_core_a_single_fund" for f in summary["failures"])
