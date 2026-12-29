"""Comprehensive pytest unit tests for tools/validate.py."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import validate  # noqa: E402


def _ignore_repo_noise(_dir: str, names: list[str]) -> set[str]:
    return {
        n
        for n in names
        if n in {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
    }


@pytest.fixture()
def repo_copy(tmp_path: Path) -> Path:
    dst = tmp_path / "repo"
    shutil.copytree(ROOT, dst, ignore=_ignore_repo_noise)
    return dst


# ---------------------------------------------------------------------------
# Pure helper unit tests
# ---------------------------------------------------------------------------


class TestPureHelpers:
    def test_rel_normalizes_backslashes(self) -> None:
        assert validate.rel(r"workflows\core\a_single_fund.yaml") == "workflows/core/a_single_fund.yaml"

    def test_collect_uses_handles_all_step_shapes(self) -> None:
        steps = [
            {"use": "fund_profile"},
            {"parallel": ["performance_metrics", "cost_model"]},
            {"loop": {"over": "holdings", "use": "people"}},
            {"conditional": {"when": "x", "use": "macro_context"}},
            {
                "branch": {
                    "cases": [{"when": "a", "use": "relative_compare"}],
                    "default": "portfolio_view",
                }
            },
            {"nested": {"use": "devils_advocate"}},
            {"use": "synthesis"},
        ]
        assert validate.collect_uses(steps) == [
            "fund_profile",
            "performance_metrics",
            "cost_model",
            "people",
            "macro_context",
            "relative_compare",
            "portfolio_view",
            "devils_advocate",
            "synthesis",
        ]

    def test_includes_extracts_nested_workflows(self) -> None:
        steps = [
            {"include": {"workflow": "core/a_single_fund"}},
            {"nested": [{"include": {"workflow": "core/b_screen"}}]},
        ]
        assert list(validate.includes(steps)) == ["core/a_single_fund", "core/b_screen"]

    def test_expand_workflow_detects_cycle(self) -> None:
        workflows = {
            "a/one": {"steps": [{"include": {"workflow": "a/two"}}]},
            "a/two": {"steps": [{"include": {"workflow": "a/one"}}]},
        }
        errs: list[str] = []
        expanded = validate.expand_workflow("a/one", workflows, (), errs.append)
        assert expanded == []
        assert any("include 成环" in e and "a/one -> a/two -> a/one" in e for e in errs)

    def test_expand_workflow_suppresses_synthesis_and_devils_advocate_in_included(self) -> None:
        workflows = {
            "sub/child": {
                "steps": [
                    {"use": "fund_profile"},
                    {"use": "devils_advocate"},
                    {"use": "synthesis"},
                ]
            },
            "main/parent": {
                "steps": [
                    {"include": {"workflow": "sub/child"}},
                    {"use": "cost_model"},
                    {"use": "devils_advocate"},
                    {"use": "synthesis"},
                ]
            },
        }
        errs: list[str] = []
        expanded = validate.expand_workflow("main/parent", workflows, (), errs.append)
        assert errs == []
        assert [s["use"] for s in expanded] == [
            "fund_profile",
            "cost_model",
            "devils_advocate",
            "synthesis",
        ]

    def test_expand_workflow_reports_missing_target(self) -> None:
        workflows = {
            "main/parent": {"steps": [{"include": {"workflow": "missing/wf"}}]},
        }
        errs: list[str] = []
        validate.expand_workflow("main/parent", workflows, (), errs.append)
        assert any("include 目标不存在: missing/wf" in e for e in errs)

    def test_unconditional_and_step_indices(self) -> None:
        steps = [
            {"conditional": {"when": "x", "use": "devils_advocate"}},
            {"use": "devils_advocate"},
            {"use": "synthesis"},
        ]
        assert validate.unconditional_indices(steps, "devils_advocate") == [1]
        assert validate.step_indices_containing(steps, "devils_advocate") == [0, 1]
        assert validate.step_indices_containing(steps, "synthesis") == [2]

    def test_expand_runtime_blocks_transitive(self) -> None:
        workflows = {
            "sub/child": {"runtime_blocks": ["alert"], "steps": []},
            "main/parent": {
                "runtime_blocks": ["decision_log"],
                "steps": [{"include": {"workflow": "sub/child"}}],
            },
        }
        assert validate.expand_runtime_blocks("main/parent", workflows) == {"alert", "decision_log"}

    def test_iter_non_comment_strings_skips_underscore_keys(self) -> None:
        node = {
            "_note": "${IGNORED_TOKEN}",
            "env": {"TOKEN": "${FAMAS_WIND_TOKEN}"},
            "args": ["a", {"_comment": "skip", "val": "keep"}],
        }
        assert list(validate.iter_non_comment_strings(node)) == ["${FAMAS_WIND_TOKEN}", "a", "keep"]


# ---------------------------------------------------------------------------
# Positive baseline & CLI exit codes
# ---------------------------------------------------------------------------


class TestBaselineAndCLI:
    def test_real_repo_passes_strict(self) -> None:
        ctx = validate.validate_repo(ROOT)
        assert ctx.errors == []
        assert ctx.warnings == []
        assert len(ctx.workflows) == 24
        assert ctx.actual_check_groups == 11

    def test_cli_exit_code_0_on_real_repo(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "validate.py"), "--strict"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "结论：通过" in proc.stdout

    def test_main_exit_code_1_on_error(self, repo_copy: Path) -> None:
        (repo_copy / "SKILL.md").unlink()
        assert validate.main([], root=repo_copy) == 1

    def test_main_exit_code_2_on_strict_warning_and_0_without_strict(self, repo_copy: Path) -> None:
        # Remove runtime-discovered from a provider to trigger a warning without errors
        prov_path = next((repo_copy / "data" / "providers").glob("*.yaml"))
        data = yaml.safe_load(prov_path.read_text(encoding="utf-8"))
        data["tool_names"] = ["static_tool"]
        prov_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

        assert validate.main([], root=repo_copy) == 0
        assert validate.main(["--strict"], root=repo_copy) == 2


# ---------------------------------------------------------------------------
# Group 1: Syntax
# ---------------------------------------------------------------------------


class TestGroup1Syntax:
    def test_invalid_yaml_fails(self, repo_copy: Path) -> None:
        (repo_copy / "broken.yaml").write_text("a: [1, 2\n", encoding="utf-8")
        ctx = validate.validate_repo(repo_copy)
        assert any("[语法] broken.yaml" in e for e in ctx.errors)

    def test_invalid_json_fails(self, repo_copy: Path) -> None:
        (repo_copy / "broken.json").write_text('{"a": ', encoding="utf-8")
        ctx = validate.validate_repo(repo_copy)
        assert any("[语法] broken.json" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 2: References
# ---------------------------------------------------------------------------


class TestGroup2References:
    def test_capability_overlap_and_undefined_field_and_missing_file(self, repo_copy: Path) -> None:
        reg_path = repo_copy / "core" / "capability-registry.yaml"
        reg = yaml.safe_load(reg_path.read_text(encoding="utf-8"))
        cap0 = reg["capabilities"][0]
        first_req = cap0["requires"][0]
        cap0.setdefault("optional_requires", []).append(first_req)
        cap0["requires"].append("nonexistent_semantic_field")
        cap0["outputs"].append("nonexistent_block")
        cap0["file"] = "capabilities/does_not_exist.md"
        reg_path.write_text(yaml.safe_dump(reg, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("requires 与 optional_requires 重复声明字段" in e for e in ctx.errors)
        assert any("引用了未定义语义字段 nonexistent_semantic_field" in e for e in ctx.errors)
        assert any("输出 nonexistent_block 没有契约块" in e for e in ctx.errors)
        assert any("文件不存在: capabilities/does_not_exist.md" in e for e in ctx.errors)

    def test_orphan_semantic_field_fails(self, repo_copy: Path) -> None:
        sem_path = repo_copy / "data" / "semantic-fields.yaml"
        sem = yaml.safe_load(sem_path.read_text(encoding="utf-8"))
        sem["fields"]["orphan_field_xyz"] = {"description": "unused"}
        sem_path.write_text(yaml.safe_dump(sem, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("孤立字段" in e and "orphan_field_xyz" in e for e in ctx.errors)

    def test_unproduced_block_without_runtime_supplied_warns(self, repo_copy: Path) -> None:
        cpath = repo_copy / "contracts" / "famas.contract.json"
        contract = json.loads(cpath.read_text(encoding="utf-8"))
        contract["blocks"]["extra_unproduced"] = {"fields": ["x"]}
        cpath.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("契约块 extra_unproduced 不由任何能力产出" in w for w in ctx.warnings)

    def test_veto_rules_invalid_field_paths(self, repo_copy: Path) -> None:
        vpath = repo_copy / "judgment" / "veto-rules.yaml"
        vdoc = yaml.safe_load(vpath.read_text(encoding="utf-8"))
        vdoc["vetoes"].extend(
            [
                {"id": "bad_format", "field": "no_dot_here"},
                {"id": "bad_env", "field": "envelope.no_such_prop"},
                {"id": "bad_blk", "field": "no_such_block.foo"},
                {"id": "bad_fld", "field": "fund_profile.no_such_field"},
            ]
        )
        vpath.write_text(yaml.safe_dump(vdoc, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("bad_format" in e and "field 路径格式非法" in e for e in ctx.errors)
        assert any("bad_env" in e and "不存在的契约字段" in e for e in ctx.errors)
        assert any("bad_blk" in e and "不存在的契约块" in e for e in ctx.errors)
        assert any("bad_fld" in e and "不存在的字段" in e for e in ctx.errors)

    def test_workflow_id_path_mismatch_and_provider_undefined_field(self, repo_copy: Path) -> None:
        wf_path = repo_copy / "workflows" / "core" / "a_single_fund.yaml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf["id"] = "core/wrong_id"
        wf_path.write_text(yaml.safe_dump(wf, allow_unicode=True), encoding="utf-8")

        prov_path = next((repo_copy / "data" / "providers").glob("*.yaml"))
        prov = yaml.safe_load(prov_path.read_text(encoding="utf-8"))
        prov.setdefault("coverage", []).append("ghost_field")
        prov_path.write_text(yaml.safe_dump(prov, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("工作流 id 与路径不一致" in e for e in ctx.errors)
        assert any("覆盖未定义字段 ghost_field" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 3: Templates
# ---------------------------------------------------------------------------


class TestGroup3Templates:
    def test_template_unknown_block_field_and_unclosed_tags(self, repo_copy: Path) -> None:
        tpl_path = repo_copy / "templates" / "rating_card.md"
        orig = tpl_path.read_text(encoding="utf-8")
        bad = (
            orig
            + "\n{{ unknown_block.foo }}\n"
            + "{{ fund_profile.no_such_field }}\n"
            + "{{ envelope.no_such_prop }}\n"
            + "{{ envelope.inputs }}\n"
            + "{% if fund_profile %}\n"
        )
        tpl_path.write_text(bad, encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("未知契约块 unknown_block" in e for e in ctx.errors)
        assert any("fund_profile.no_such_field 不在契约字段清单" in e for e in ctx.errors)
        assert any("envelope.no_such_prop 未在契约" in e for e in ctx.errors)
        assert any("envelope.inputs 必须指明具体输入键" in e for e in ctx.errors)
        assert any("存在未闭合的 if 标签" in e for e in ctx.errors)

    def test_template_extra_end_tags_and_bad_loop_item_field(self, repo_copy: Path) -> None:
        tpl_path = repo_copy / "templates" / "rating_card.md"
        orig = tpl_path.read_text(encoding="utf-8")
        bad = (
            orig
            + "\n{% endif %}\n{% endfor %}\n"
            + "{% for r in synthesis.key_risks %}{{ r.invalid_sub_field }}{% endfor %}\n"
        )
        tpl_path.write_text(bad, encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("多余的 endif" in e for e in ctx.errors)
        assert any("多余的 endfor" in e for e in ctx.errors)
        assert any("循环变量 r.invalid_sub_field 不在契约 item_fields 清单" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 4: Orchestration
# ---------------------------------------------------------------------------


class TestGroup4Orchestration:
    def test_circular_include_detected_in_repo(self, repo_copy: Path) -> None:
        wf1_path = repo_copy / "workflows" / "events" / "alert_reassessment.yaml"
        wf2_path = repo_copy / "workflows" / "core" / "a_single_fund.yaml"
        wf2 = yaml.safe_load(wf2_path.read_text(encoding="utf-8"))
        wf2["steps"].insert(0, {"include": {"workflow": "events/alert_reassessment"}})
        wf2_path.write_text(yaml.safe_dump(wf2, allow_unicode=True), encoding="utf-8")
        assert wf1_path.exists()

        ctx = validate.validate_repo(repo_copy)
        assert any("include 成环" in e for e in ctx.errors)

    def test_synthesis_without_unconditional_devils_advocate_fails(self, repo_copy: Path) -> None:
        wf_path = repo_copy / "workflows" / "core" / "a_single_fund.yaml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        # Move devils_advocate inside conditional so it is no longer unconditional
        for i, s in enumerate(wf["steps"]):
            if isinstance(s, dict) and s.get("use") == "devils_advocate":
                wf["steps"][i] = {"conditional": {"when": "flag", "use": "devils_advocate"}}
                break
        wf_path.write_text(yaml.safe_dump(wf, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("必须作为 synthesis 之前的无条件顶层步骤" in e for e in ctx.errors)

    def test_synthesis_not_last_step_and_unknown_capability_and_render(self, repo_copy: Path) -> None:
        wf_path = repo_copy / "workflows" / "core" / "a_single_fund.yaml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf["steps"].append({"use": "cost_model"})
        wf["steps"].append({"use": "unregistered_cap"})
        wf["render"] = "nonexistent_template"
        wf_path.write_text(yaml.safe_dump(wf, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("synthesis 不是最后一个业务步骤" in e for e in ctx.errors)
        assert any("引用未登记能力: unregistered_cap" in e for e in ctx.errors)
        assert any("render 模板不存在: nonexistent_template" in e for e in ctx.errors)

    def test_judgment_workflow_requires_four_part_fields_and_confidence_cap(self, repo_copy: Path) -> None:
        wf_path = repo_copy / "workflows" / "judgment" / "thesis_challenge.yaml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf["steps"] = [{"use": "fund_profile"}]
        wf_path.write_text(yaml.safe_dump(wf, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("[规则10]" in e and "未产出 counter_evidence 块" in e for e in ctx.errors)
        assert any("[规则10]" in e and "未产出 synthesis 块" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 5: Field coverage
# ---------------------------------------------------------------------------


class TestGroup5Coverage:
    def test_uncovered_required_field_fails(self, repo_copy: Path) -> None:
        # Remove fund_nav_history from all provider coverage lists
        for p in (repo_copy / "data" / "providers").glob("*.yaml"):
            d = yaml.safe_load(p.read_text(encoding="utf-8"))
            if "fund_nav_history" in (d.get("coverage") or []):
                d["coverage"] = [f for f in d["coverage"] if f != "fund_nav_history"]
                p.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("[覆盖] 语义字段 fund_nav_history 无任何 provider 声明覆盖" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 6: Docs
# ---------------------------------------------------------------------------


class TestGroup6Docs:
    def test_broken_link_disclaimer_and_table_fail(self, repo_copy: Path) -> None:
        readme = repo_copy / "README.md"
        txt = readme.read_text(encoding="utf-8")
        txt = txt.replace(validate.DISCLAIMER, "改写后的免责声明")
        txt += "\n[broken](does/not/exist.md)\n\n| orphan | table |\n\nv2.0 -> v2.0\n"
        readme.write_text(txt, encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("断链 -> does/not/exist.md" in e for e in ctx.errors)
        assert any("固定免责声明未逐字一致" in e for e in ctx.errors)
        assert any("无表头的断裂表格行" in e for e in ctx.errors)
        assert any("相同版本自迁移" in e or "自指版本迁移" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 7: Compliance gate
# ---------------------------------------------------------------------------


class TestGroup7ComplianceGate:
    def test_empty_forbidden_words_fails(self, repo_copy: Path) -> None:
        (repo_copy / "policies" / "forbidden-words.txt").write_text("# empty\n", encoding="utf-8")
        ctx = validate.validate_repo(repo_copy)
        assert any("[合规闸] 越界样例未被拦截" in e for e in ctx.errors)
        assert any("[合规闸] 禁止词表条目过少" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 8: Consistency
# ---------------------------------------------------------------------------


class TestGroup8Consistency:
    def test_workflow_version_and_stale_five_mode_fail(self, repo_copy: Path) -> None:
        wf_path = repo_copy / "workflows" / "core" / "a_single_fund.yaml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf["version"] = "1.0.0"
        wf_path.write_text(yaml.safe_dump(wf, allow_unicode=True), encoding="utf-8")

        da_path = repo_copy / "judgment" / "devils-advocate.md"
        da_path.write_text(da_path.read_text(encoding="utf-8") + "\n五类反证\n", encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("工作流 core/a_single_fund 版本 1.0.0" in e for e in ctx.errors)
        assert any("五类反证" in e for e in ctx.errors)

    def test_router_missing_required_param_fails(self, repo_copy: Path) -> None:
        router = repo_copy / "core" / "router.md"
        txt = router.read_text(encoding="utf-8")
        new_txt, count = re.subn(
            r"(\|\s*`core/a_single_fund`\s*\|[^|]+\|\s*)`fund_code`(\s*\|)",
            r"\1`lens`\2",
            txt,
            count=1,
        )
        assert count == 1
        router.write_text(new_txt, encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("core/a_single_fund 遗漏必填参数 fund_code" in e for e in ctx.errors)
        assert any("core/a_single_fund 将可选参数 lens 标为必填" in e for e in ctx.errors)

    def test_provider_coverage_known_gaps_conflict_fails(self, repo_copy: Path) -> None:
        prov_path = next((repo_copy / "data" / "providers").glob("*.yaml"))
        prov = yaml.safe_load(prov_path.read_text(encoding="utf-8"))
        if prov.get("coverage"):
            prov.setdefault("known_gaps", []).append(prov["coverage"][0])
            prov_path.write_text(yaml.safe_dump(prov, allow_unicode=True), encoding="utf-8")
            ctx = validate.validate_repo(repo_copy)
            assert any("coverage 与 known_gaps 冲突" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 9: Single entry
# ---------------------------------------------------------------------------


class TestGroup9SingleEntry:
    def test_forbidden_platform_dir_fails(self, repo_copy: Path) -> None:
        (repo_copy / ".claude").mkdir()
        ctx = validate.validate_repo(repo_copy)
        assert any("[入口] 平台目录 .claude 不应存在" in e for e in ctx.errors)


# ---------------------------------------------------------------------------
# Group 10: Sync anti-drift
# ---------------------------------------------------------------------------


class TestGroup10SyncDrift:
    def test_bad_mcp_token_placeholder_and_missing_pyyaml_fail(self, repo_copy: Path) -> None:
        mcp_path = repo_copy / "mcp.json"
        mcp_cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
        first_server = next(iter(mcp_cfg["mcpServers"]))
        mcp_cfg["mcpServers"][first_server]["env"] = {"TOKEN": "${WRONG_VAR_NAME}"}
        mcp_path.write_text(json.dumps(mcp_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

        (repo_copy / "requirements.txt").write_text("pytest\n", encoding="utf-8")

        ctx = validate.validate_repo(repo_copy)
        assert any("凭据占位符 ${WRONG_VAR_NAME} 不符合规范" in e for e in ctx.errors)
        assert any("requirements.txt 未声明 PyYAML 依赖" in e for e in ctx.errors)
