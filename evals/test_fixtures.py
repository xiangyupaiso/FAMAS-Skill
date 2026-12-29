"""Pytest regression tests for offline golden fixtures across all 6 workflow categories."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = ROOT / "evals" / "fixtures"
sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402

EXPECTED_CATEGORIES = {"core", "lifecycle", "events", "research", "data-quality", "judgment"}


def _discover_fixtures() -> list[Path]:
    return sorted(p.parent for p in FIXTURES_DIR.rglob("input.yaml"))


def _load_contract_blocks() -> set[str]:
    contract = json.loads((ROOT / "contracts" / "famas.contract.json").read_text(encoding="utf-8"))
    return set((contract.get("blocks") or {}).keys())


def _load_workflows() -> dict[str, dict]:
    wfs: dict[str, dict] = {}
    for p in sorted((ROOT / "workflows").rglob("*.yaml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if d.get("id"):
            wfs[d["id"]] = d
    return wfs


def test_fixtures_cover_all_six_workflow_categories() -> None:
    fixtures = _discover_fixtures()
    assert fixtures, "No fixtures found under evals/fixtures/"
    covered = set()
    for fdir in fixtures:
        meta = yaml.safe_load((fdir / "input.yaml").read_text(encoding="utf-8"))
        covered.add(meta["category"])
    assert covered == EXPECTED_CATEGORIES, f"Missing categories: {EXPECTED_CATEGORIES - covered}"


@pytest.mark.parametrize("fixture_dir", _discover_fixtures(), ids=lambda p: str(p.relative_to(FIXTURES_DIR)))
def test_fixture_input_matches_workflow_and_contract(fixture_dir: Path) -> None:
    meta = yaml.safe_load((fixture_dir / "input.yaml").read_text(encoding="utf-8"))
    workflows = _load_workflows()
    contract_blocks = _load_contract_blocks()

    wid = meta["workflow_id"]
    assert wid in workflows, f"Unknown workflow_id {wid}"
    wf = workflows[wid]
    assert meta["category"] == wid.split("/", 1)[0]
    assert meta["render_template"] == wf.get("render")

    # Verify all required workflow inputs are provided in fixture input.yaml
    wf_inputs = wf.get("inputs") or {}
    provided_inputs = set((meta.get("inputs") or {}).keys())
    required_inputs = {k for k, v in wf_inputs.items() if isinstance(v, dict) and v.get("required") is True}
    assert required_inputs <= provided_inputs, f"{wid} missing required inputs: {required_inputs - provided_inputs}"

    # Verify all mock_blocks and expected_assertions.required_blocks exist in famas.contract.json
    for blk in (meta.get("mock_blocks") or {}).keys():
        assert blk in contract_blocks, f"Mock block '{blk}' not in famas.contract.json"
    for blk in (meta.get("expected_assertions") or {}).get("required_blocks", []):
        assert blk in contract_blocks, f"Required block '{blk}' not in famas.contract.json"


@pytest.mark.parametrize("fixture_dir", _discover_fixtures(), ids=lambda p: str(p.relative_to(FIXTURES_DIR)))
def test_golden_report_passes_output_gate_and_contract_assertions(fixture_dir: Path) -> None:
    meta = yaml.safe_load((fixture_dir / "input.yaml").read_text(encoding="utf-8"))
    report_path = fixture_dir / "golden_report.md"
    assert report_path.exists(), f"Missing golden_report.md in {fixture_dir}"

    words = check_report.forbidden_words()
    errs, warns = check_report.scan(report_path, words)
    assert errs == [], f"Output gate errors for {report_path}: {errs}"
    assert warns == [], f"Output gate warnings for {report_path}: {warns}"

    text = report_path.read_text(encoding="utf-8")
    assertions = meta.get("expected_assertions") or {}

    if not assertions.get("allows_star_rating", True):
        assert not re.search(r"星级\s*[:：]\s*[1-5]|适配度\s*[:：]\s*(高|中|低)", text)

    if assertions.get("requires_doc_identity_marker"):
        assert any(m in text for m in check_report.DOC_IDENTITY_MARKERS)

    if assertions.get("requires_benchmark_marker"):
        assert any(m in text for m in check_report.BENCHMARK_MARKERS)

    if assertions.get("requires_estimated_disclosure"):
        assert "estimated" in text.lower() and re.search(r"估算|假设驱动|assumption", text, re.I)

    if assertions.get("requires_conflict_disclosure"):
        assert "source_conflicts" in text or "来源分歧" in text

    if assertions.get("is_judgment_four_part"):
        for marker in ("hypothesis", "evidence_refs", "counter_evidence", "invalidation_conditions"):
            assert marker in text, f"Judgment golden report missing four-part field '{marker}'"


def test_all_fixtures_pass_check_report_strict_cli() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_report.py"), "--path", str(FIXTURES_DIR), "--strict"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_fixture_mutations_are_caught_without_modifying_originals(tmp_path: Path) -> None:
    """Deleting disclaimer, injecting forbidden word, or dropping doc identity marker must fail."""
    words = check_report.forbidden_words()
    src = FIXTURES_DIR / "events" / "periodic_report_deep_read" / "golden_report.md"
    orig_text = src.read_text(encoding="utf-8")

    # 1. Delete disclaimer
    no_disc = tmp_path / "no_disclaimer.md"
    no_disc.write_text(orig_text.replace(check_report.DISCLAIMER, ""), encoding="utf-8")
    errs, _ = check_report.scan(no_disc, words)
    assert any("固定免责声明" in e for e in errs)

    # 2. Inject forbidden word in body
    with_fw = tmp_path / "forbidden.md"
    with_fw.write_text(orig_text.replace("### 一、", "综合判断：强烈推荐买入该基金。\n\n### 一、"), encoding="utf-8")
    errs, _ = check_report.scan(with_fw, words)
    assert any("禁止词命中" in e for e in errs)

    # 3. Strip all DOC_IDENTITY_MARKERS while keeping §4.4 excerpt reference
    no_doc_id = tmp_path / "no_doc_id.md"
    stripped = orig_text
    for m in check_report.DOC_IDENTITY_MARKERS:
        stripped = stripped.replace(m, "未核验")
    no_doc_id.write_text(stripped, encoding="utf-8")
    errs, _ = check_report.scan(no_doc_id, words)
    assert any("文档身份校验" in e for e in errs)
