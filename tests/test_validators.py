#!/usr/bin/env python3
"""
FAMAS 静态校验器 (tools/validate.py) 与输出闸 (tools/check_report.py) 单元测试。

使用标准库 unittest，通过临时目录夹具覆盖全部新增校验规则的正反样例及退出码语义。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import check_report  # noqa: E402
import sync_router  # noqa: E402
import validate  # noqa: E402


DISCLAIMER = validate.DISCLAIMER
DISCLAIMER_EN = validate.DISCLAIMER_EN


def _write(base: Path, rel_path: str, content: str) -> None:
    p = base / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def _write_yaml(base: Path, rel_path: str, data: object) -> None:
    dumped = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    dumped = dumped.replace("version: '2.0.0'", 'version: "2.0.0"').replace("version: 2.0.0", 'version: "2.0.0"')
    _write(base, rel_path, dumped)


def _write_json(base: Path, rel_path: str, data: object) -> None:
    _write(base, rel_path, json.dumps(data, ensure_ascii=False, indent=2))


def make_clean_repo(root: Path) -> None:
    """构建一个可通过 tools/validate.py --strict（0 错误 0 警告）的最小完整仓库夹具。"""
    # 根入口与双语 README
    _write(
        root,
        "SKILL.md",
        (
            '---\nname: "famas"\nversion: "2.0.0"\n---\n'
            f"平台无关 Agent Harness 入口，逻辑源见 `core/SKILL.md`。\n\n{DISCLAIMER}\n"
        ),
    )
    _write(
        root,
        "README.md",
        (
            "![release-v2.0.0-blue](https://example.com) ![workflows-3-green](https://example.com)\n"
            "唯一入口 `SKILL.md`，兼容 ZCode、WorkBuddy、千问办公、Claude Code、Codex CLI、TRAE。\n"
            "依赖 PyYAML。3 条自由组合的工作流，**3 条声明式 YAML**，5 个语义字段。\n"
            "1. **视角切换**：`balanced`\n\n"
            "## 3 条工作流\n"
            "| 分类 | 数量 |\n|---|---|\n"
            "| `core` | 1 |\n"
            "| `data-quality` | 1 |\n"
            "| `judgment` | 1 |\n\n"
            "---\n"
            "统计：3 工作流 · 4 能力 · 5 语义字段 · 5 契约块 · 2 模板 · 2 provider · 21 禁止词。\n"
            "目录：workflows/ # 3 条声明式 YAML；templates/ # 2 个渲染模板；providers/（2 家）。\n\n"
            f"{DISCLAIMER}\n"
        ),
    )
    _write(
        root,
        "README.en.md",
        (
            "![release-v2.0.0-blue](https://example.com) ![workflows-3-green](https://example.com)\n"
            "Single entry `SKILL.md`. Compatible with ZCode, WorkBuddy, Qwen Office, Claude Code, Codex CLI, TRAE.\n"
            "Requires PyYAML. 3 composable workflows, **3 declarative YAMLs**, 5 semantic fields.\n"
            "1. **Lenses**: `balanced`\n\n"
            "## 3 workflows\n"
            "| Category | Count |\n|---|---|\n"
            "| `core` | 1 |\n"
            "| `data-quality` | 1 |\n"
            "| `judgment` | 1 |\n\n"
            "---\n"
            "Summary: 3 workflows · 4 capabilities · 5 semantic fields · 5 contract blocks · 2 templates · 2 providers · 21 forbidden terms.\n"
            "Layout: workflows/ # 3 declarative YAMLs; templates/ # 2 render-only templates; providers/ (2).\n\n"
            f"{DISCLAIMER_EN}\n"
        ),
    )
    _write(root, "AGENTS.md", f"# AGENTS v2.0.0\n\n{DISCLAIMER}\n")
    _write(
        root,
        "MIGRATION.md",
        (
            "# MIGRATION\n"
            "参见「3 条工作流」。\n"
            "| 维度 | v1 | v2 |\n|---|---|---|\n"
            "| 工作流 | 2 条 / 2 类 | **3 条 / 3 类** |\n\n"
            "`workflows/judgment/` 新增 1 条工作流。\n"
            "**3 条工作流版本统一**。\n"
            "「实测口径陷阱」1 条规则。\n"
            "`tools/validate.py`（**11 组**）。\n"
        ),
    )
    _write(
        root,
        "SETUP.md",
        "# SETUP\n支持 ZCode、WorkBuddy、千问办公、Claude Code、Codex CLI、TRAE。\n依赖 PyYAML。\n",
    )
    _write(root, "requirements.txt", "pyyaml>=6.0\n")

    # core
    _write(
        root,
        "core/SKILL.md",
        f'version: "2.0.0"\nStep 6 过闸见 policies/compliance.md。\n\n{DISCLAIMER}\n',
    )
    _write(
        root,
        "core/orchestrator.md",
        (
            "# Orchestrator\n\n"
            "| 键 | 说明 |\n|---|---|\n"
            "| `$runtime.today` | 当前日期 |\n"
        ),
    )
    _write(
        root,
        "core/router.md",
        (
            "## 二、意图 → 工作流映射\n\n"
            "| workflow_id | 意图词 / 触发语 | 必填参数 | 分类 |\n"
            "|---|---|---|---|\n"
            "| `core/a_single_fund` | 分析基金 | 无（全部可选） | 核心 |\n"
            "| `data-quality/cross_source_verify` | 交叉验证 | 无（全部可选） | 数据质量 |\n"
            "| `judgment/thesis_challenge` | 论点反证 | 无（全部可选） | 判断层 |\n\n"
            "## 三、复合意图\n"
        ),
    )
    _write_yaml(
        root,
        "core/capability-registry.yaml",
        {
            "version": "2.0.0",
            "note": "六类模式",
            "capabilities": [
                {
                    "id": "fund_profile",
                    "layer": "fact",
                    "file": "capabilities/fund_profile.md",
                    "outputs": ["fund_profile"],
                    "requires": ["fund_basic", "fund_nav_history", "trading_costs"],
                    "optional_requires": ["portfolio_input"],
                    "trust_min": "L2",
                },
                {
                    "id": "cost_model",
                    "layer": "fact",
                    "file": "capabilities/cost_model.md",
                    "outputs": ["cost_model"],
                    "requires": ["fee_schedule"],
                    "trust_min": "L1",
                },
                {
                    "id": "devils_advocate",
                    "layer": "judgment",
                    "file": "capabilities/devils_advocate.md",
                    "outputs": ["counter_evidence"],
                    "requires": [],
                    "trust_min": "L2",
                },
                {
                    "id": "synthesis",
                    "layer": "synthesis",
                    "file": "capabilities/synthesis.md",
                    "outputs": ["synthesis"],
                    "requires": [],
                    "trust_min": "L1",
                },
            ],
        },
    )

    # capabilities
    _write(root, "capabilities/fund_profile.md", "# fund_profile\n")
    _write(root, "capabilities/cost_model.md", "# cost_model\nassumptions 默认参数说明\n")
    _write(
        root,
        "capabilities/synthesis.md",
        (
            "# synthesis\n"
            "详见 judgment/veto-rules.yaml。\n"
            "liquidation_line cross_document_recall benchmark_version_change "
            "veto_4 veto_5 veto_6 veto_7 veto_8 veto_9\n"
        ),
    )
    _write(
        root,
        "capabilities/periodic_report_reader.md",
        "document_title_match rejected_cross_document\n",
    )
    _write(root, "capabilities/devils_advocate.md", "⑥ 来源身份反证\n")
    _write(root, "capabilities/performance_metrics.md", "基准版本核对\n")

    # contracts
    _write_json(
        root,
        "contracts/famas.contract.json",
        {
            "version": "2.0.0",
            "description": "六类反证模式",
            "envelope": {
                "properties": {
                    "workflow_id": {"type": "string"},
                    "missing_fields": {"type": "array"},
                    "source_conflicts": {"type": "array"},
                    "data_quality_flags": {"type": "array"},
                }
            },
            "blocks": {
                "fund_profile": {"fields": ["fund_code", "fund_name"]},
                "cost_model": {"fields": ["liquidation_line_flag", "capacity_flag"]},
                "counter_evidence": {"fields": ["confidence_cap"]},
                "synthesis": {
                    "fields": [
                        "hypothesis",
                        "evidence_refs",
                        "counter_evidence",
                        "invalidation_conditions",
                    ]
                },
                "decision_log": {
                    "runtime_supplied": True,
                    "fields": [
                        "records",
                        "log_id",
                        "workflow_id",
                        "as_of",
                        "hypothesis",
                        "evidence_refs",
                        "counter_evidence_ref",
                        "invalidation_conditions",
                        "confidence_cap",
                        "conclusion",
                        "review_due",
                    ],
                    "item_fields": {
                        "records": [
                            "log_id",
                            "workflow_id",
                            "as_of",
                            "hypothesis",
                            "evidence_refs",
                            "counter_evidence_ref",
                            "invalidation_conditions",
                            "confidence_cap",
                            "conclusion",
                            "review_due",
                        ]
                    },
                },
            },
        },
    )

    # data/semantic-fields.yaml
    _write_yaml(
        root,
        "data/semantic-fields.yaml",
        {
            "version": "2.0.0",
            "meta_note": "versioning retrieval_granularity",
            "capability_vocabulary": {
                "fund_disclosure": {"desc": "基金法定披露"},
                "nav_series": {"desc": "净值序列"},
                "user_input": {"desc": "用户输入", "local_only": True},
            },
            "fields": {
                "fund_basic": {
                    "desc": "基金档案",
                    "trust_min": "L1",
                    "provider_hints": ["fund_disclosure"],
                },
                "fund_nav_history": {
                    "desc": "历史净值",
                    "trust_min": "L2",
                    "provider_hints": ["nav_series"],
                },
                "fee_schedule": {
                    "desc": "费率表",
                    "trust_min": "L1",
                    "provider_hints": ["fund_disclosure"],
                },
                "trading_costs": {
                    "desc": "隐性成本",
                    "trust_min": "L2",
                    "source_type": "assumption-driven",
                    "provider_hints": ["nav_series"],
                },
                "portfolio_input": {
                    "desc": "用户输入持仓",
                    "trust_min": "L1",
                    "source_type": "user_input",
                    "provider_hints": ["user_input"],
                },
            },
        },
    )

    # data/providers/*.yaml
    _write_yaml(
        root,
        "data/providers/wind-alice.yaml",
        {
            "id": "wind-alice",
            "trust": "L2",
            "trust_by_source_type": {
                "disclosure_original": "L1",
                "structured_api": "L2",
            },
            "priority": 10,
            "capability_hints": ["fund_disclosure", "nav_series"],
            "coverage": ["fund_basic", "fund_nav_history", "fee_schedule"],
            "partial_coverage_notes": {
                "fee_schedule": "仅覆盖管理费与托管费",
            },
            "known_gaps": [],
            "not_applicable": ["trading_costs", "portfolio_input"],
            "facts_source": "runs/2026-11-07/field_probe.md",
            "tool_names": "runtime-discovered via tools/list",
        },
    )
    _write_yaml(
        root,
        "data/providers/tushare.yaml",
        {
            "id": "tushare",
            "trust": "L2",
            "priority": 20,
            "capability_hints": ["nav_series"],
            "coverage": ["fund_nav_history"],
            "tool_names": "runtime-discovered via tools/list",
        },
    )

    # mcp.json
    _write_json(
        root,
        "mcp.json",
        {
            "_version": "2.0.0",
            "mcpServers": {"wind-alice": {"_type": "remote-http"}},
            "_optional_providers": ["tushare"],
        },
    )

    # data/gateway.md
    _write(
        root,
        "data/gateway.md",
        (
            "implausible_value 指标级权限差异 文档身份误召回 已实测源优先\n"
            "未取到字段写入 `missing_fields`，分歧列入 `source_conflicts`，"
            "异常值列入 `data_quality_flags`。\n\n"
            "### 实测口径陷阱\n"
            "| 陷阱 | 处置 |\n|---|---|\n"
            "| 单位错标 | 标 unit_mismatch |\n"
        ),
    )

    # policies
    _write(root, "policies/compliance.md", f"# Compliance\nStep 6 合规过闸。\n\n{DISCLAIMER}\n")
    _write(root, "policies/source-trust.md", "文档身份校验 指标级无权限 envelope.source_conflicts\n")
    forbidden_words = [
        "# Step 6",
        "值得入手", "建议加仓", "优先关注", "目标价", "稳赚", "无风险收益",
        "建议买入", "建议卖出", "强烈推荐", "抄底", "重仓买入", "全仓",
        "立即建仓", "逢低吸纳", "必涨", "稳赢", "翻倍", "保本保收益",
        "闭眼买", "梭哈", "清仓卖出",
    ]
    _write(root, "policies/forbidden-words.txt", "\n".join(forbidden_words) + "\n")

    # judgment & triggers
    _write(root, "judgment/README.md", "# Judgment\n六类反证检查清单\n")
    _write(root, "judgment/framework.md", "# Framework\n六类反证均无实质发现\n")
    _write(root, "judgment/devils-advocate.md", "六类模式检查清单 ⑥ 来源身份 六类均无实质发现\n")
    dl_item_fields = [
        "log_id",
        "workflow_id",
        "as_of",
        "hypothesis",
        "evidence_refs",
        "counter_evidence_ref",
        "invalidation_conditions",
        "confidence_cap",
        "conclusion",
        "review_due",
    ]
    _write_json(
        root,
        "judgment/decision-log.schema.json",
        {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": dl_item_fields,
            "properties": {
                **{k: {"type": "string"} for k in dl_item_fields},
                "records": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": dl_item_fields,
                        "properties": {k: {"type": "string"} for k in dl_item_fields},
                    },
                },
            },
        },
    )
    _write_yaml(root, "judgment/lenses.yaml", {"version": "2.0.0", "lenses": {"balanced": {"desc": "均衡"}}})
    _write_yaml(
        root,
        "judgment/veto-rules.yaml",
        {
            "version": "2.0.0",
            "vetoes": [
                {"id": "liquidation_line", "field": "cost_model.liquidation_line_flag"},
                {"id": "cross_document_recall", "field": "envelope.missing_fields"},
                {"id": "benchmark_version_change", "field": "envelope.source_conflicts"},
                {"id": "veto_4", "field": "cost_model.capacity_flag"},
                {"id": "veto_5", "field": "cost_model.capacity_flag"},
                {"id": "veto_6", "field": "cost_model.capacity_flag"},
                {"id": "veto_7", "field": "cost_model.capacity_flag"},
                {"id": "veto_8", "field": "cost_model.capacity_flag"},
                {"id": "veto_9", "field": "cost_model.capacity_flag"},
            ],
        },
    )
    _write_yaml(root, "triggers/rules.yaml", {"version": "2.0.0"})

    # templates & workflows
    _write(
        root,
        "templates/periodic_report_memo.md",
        (
            "{{ fund_profile.fund_code }} {{ provenance(fund_profile.fund_code) }} not_retrievable_sections\n"
            "{{ synthesis.hypothesis }} {{ synthesis.evidence_refs }} "
            "{{ synthesis.counter_evidence }} {{ synthesis.invalidation_conditions }} "
            "{{ counter_evidence.confidence_cap }}\n"
        ),
    )
    _write(
        root,
        "templates/field_probe.md",
        (
            "# 标准探针模板\n"
            "trust_by_source_type / source_conflicts\n\n"
            "| 语义字段 | 状态 | 说明 |\n"
            "|---|---|---|\n"
            "| `fund_basic` | OK | - |\n"
            "| `fund_nav_history` | OK | - |\n"
            "| `fee_schedule` | PARTIAL | - |\n"
            "| `trading_costs` | N/A | - |\n"
            "| `portfolio_input` | N/A | - |\n\n"
            "**统计**：OK 2 · PARTIAL 1 · MISS 0 · N/A 2\n"
        ),
    )
    _write(
        root,
        "templates/_render.md",
        (
            "| 模板 | 说明 | 消费工作流 |\n|---|---|---|\n"
            "| `periodic_report_memo.md` | 季报 | `core/a_single_fund`, `data-quality/cross_source_verify`, `judgment/thesis_challenge` |\n"
            "| `field_probe.md` | 探针 | 探针记录模板（由 data/gateway.md 引用） |\n"
        ),
    )
    _write(
        root,
        "workflows/_schema.md",
        (
            "# Workflow schema\n"
            "| 分类 | 工作流 |\n|---|---|\n"
            "| core (1) | `a_single_fund` |\n"
            "| data-quality (1) | `cross_source_verify` |\n"
            "| judgment (1) | `thesis_challenge` |\n"
        ),
    )
    _write_yaml(
        root,
        "workflows/core/a_single_fund.yaml",
        {
            "id": "core/a_single_fund",
            "category": "core",
            "version": "2.0.0",
            "intent_triggers": ["分析基金"],
            "note": "judgment/veto-rules.yaml",
            "render": "periodic_report_memo",
            "steps": [
                {"use": "fund_profile"},
                {"use": "devils_advocate"},
                {"use": "synthesis"},
            ],
        },
    )
    _write_yaml(
        root,
        "workflows/data-quality/cross_source_verify.yaml",
        {
            "id": "data-quality/cross_source_verify",
            "category": "data-quality",
            "version": "2.0.0",
            "intent_triggers": ["交叉验证"],
            "note": "单源降级",
            "render": "periodic_report_memo",
            "steps": [
                {"use": "fund_profile"},
                {"use": "cost_model"},
                {"use": "devils_advocate"},
                {"use": "synthesis"},
            ],
        },
    )
    _write_yaml(
        root,
        "workflows/judgment/thesis_challenge.yaml",
        {
            "id": "judgment/thesis_challenge",
            "category": "judgment",
            "version": "2.0.0",
            "intent_triggers": ["论点反证"],
            "note": "六类反证 来源身份",
            "render": "periodic_report_memo",
            "steps": [
                {"use": "fund_profile"},
                {"use": "devils_advocate", "with": {"check_all_modes": True}},
                {"use": "synthesis"},
            ],
        },
    )

    # 同步 core/router.md 表格
    router_path = root / "core/router.md"
    router_path.write_text(
        sync_router.sync_router_content(
            router_path.read_text(encoding="utf-8"),
            sync_router.load_workflows(root),
        ),
        encoding="utf-8",
    )

    # tools/check_report.py 占位（第 8 组语法与自检）
    _write(
        root,
        "tools/check_report.py",
        "def forbidden_words():\n    return []\n\ndef self_test(words):\n    return []\n",
    )

    # runs/2026-11-07/field_probe.md 与 wind-alice.yaml 完全对齐
    _write(
        root,
        "runs/2026-11-07/field_probe.md",
        (
            "| 语义字段 | 状态 | 实测说明 |\n"
            "|---|---|---|\n"
            "| `fund_basic` | OK | 正常 |\n"
            "| `fund_nav_history` | OK | 正常 |\n"
            "| `fee_schedule` | PARTIAL | 仅管理费与托管费 |\n"
            "| `trading_costs` | N/A | assumption-driven |\n"
            "| `portfolio_input` | N/A | user_input |\n\n"
            "**统计**：OK 2 · PARTIAL 1 · MISS 0 · N/A 2\n"
        ),
    )


class TestStaticValidator(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        make_clean_repo(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_fixture_passes_strict(self) -> None:
        errors, warnings, _ = validate.run_validation(self.root)
        self.assertEqual(errors, [], f"unexpected errors: {errors}")
        self.assertEqual(warnings, [], f"unexpected warnings: {warnings}")

    def test_cli_exit_codes(self) -> None:
        # 0 = pass
        r0 = subprocess.run(
            [sys.executable, str(ROOT / "tools/validate.py"), "--strict", "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)

        # 2 = --strict with warning only (tool_names missing runtime-discovered)
        ts = yaml.safe_load((self.root / "data/providers/tushare.yaml").read_text(encoding="utf-8"))
        ts["tool_names"] = "static-list"
        _write_yaml(self.root, "data/providers/tushare.yaml", ts)
        r2 = subprocess.run(
            [sys.executable, str(ROOT / "tools/validate.py"), "--strict", "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)

        # Non-strict with warning only still exits 0
        r_ok = subprocess.run(
            [sys.executable, str(ROOT / "tools/validate.py"), "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)

        # 1 = error (remove provider from mcp.json)
        _write_json(self.root, "mcp.json", {"mcpServers": {}, "_optional_providers": ["tushare"]})
        r1 = subprocess.run(
            [sys.executable, str(ROOT / "tools/validate.py"), "--strict", "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)

    def test_trust_gating_error_and_warn(self) -> None:
        # 移除 wind-alice 的 trust_by_source_type -> L1 字段可用源为 0（ERROR），且单个源等级不足（WARN）
        wa = yaml.safe_load((self.root / "data/providers/wind-alice.yaml").read_text(encoding="utf-8"))
        del wa["trust_by_source_type"]
        _write_yaml(self.root, "data/providers/wind-alice.yaml", wa)

        errors, warnings, _ = validate.run_validation(self.root)
        self.assertTrue(
            any("fund_basic" in e and "可用源数为 0" in e for e in errors),
            f"expected trust ERROR for fund_basic, got {errors}",
        )
        self.assertTrue(
            any("wind-alice" in w and "fund_basic" in w and "低于门控要求" in w for w in warnings),
            f"expected trust WARN for wind-alice/fund_basic, got {warnings}",
        )

    def test_capability_trust_min_stricter_than_field(self) -> None:
        # 字段 trust_min=L2，但能力 cost_model 要求 trust_min=L1，仅 L2 源覆盖时应报 ERROR
        sem = yaml.safe_load((self.root / "data/semantic-fields.yaml").read_text(encoding="utf-8"))
        sem["fields"]["fee_schedule"]["trust_min"] = "L2"
        _write_yaml(self.root, "data/semantic-fields.yaml", sem)

        wa = yaml.safe_load((self.root / "data/providers/wind-alice.yaml").read_text(encoding="utf-8"))
        wa["trust_by_source_type"] = {"structured_api": "L2"}
        _write_yaml(self.root, "data/providers/wind-alice.yaml", wa)

        errors, _, _ = validate.run_validation(self.root)
        self.assertTrue(
            any("fee_schedule" in e and ">= L1" in e for e in errors),
            f"expected capability stricter trust_min=L1 ERROR, got {errors}",
        )

    def test_unused_semantic_fields_warn_and_exempt(self) -> None:
        sem = yaml.safe_load((self.root / "data/semantic-fields.yaml").read_text(encoding="utf-8"))
        sem["fields"]["orphan_metric"] = {
            "desc": "未接入能力的字段",
            "trust_min": "L2",
            "provider_hints": ["nav_series"],
        }
        _write_yaml(self.root, "data/semantic-fields.yaml", sem)
        # 同步 field_probe.md 行数避免触发字段数报错
        _write(
            self.root,
            "runs/2026-11-07/field_probe.md",
            (
                "| 语义字段 | 状态 | 实测说明 |\n"
                "|---|---|---|\n"
                "| `fund_basic` | OK | 正常 |\n"
                "| `fund_nav_history` | OK | 正常 |\n"
                "| `fee_schedule` | PARTIAL | 仅管理费与托管费 |\n"
                "| `trading_costs` | N/A | assumption-driven |\n"
                "| `portfolio_input` | N/A | user_input |\n"
                "| `orphan_metric` | N/A | 仅用于测试 |\n\n"
                "**统计**：OK 2 · PARTIAL 1 · MISS 0 · N/A 3\n"
            ),
        )

        errors, warnings, _ = validate.run_validation(self.root)
        self.assertTrue(
            any("orphan_metric" in e and "未被任何能力" in e for e in errors),
            errors,
        )
        # portfolio_input (optional_requires) 与 trading_costs (assumption-driven) 不应触发孤立字段报错
        self.assertFalse(any("portfolio_input" in e for e in errors), errors)
        self.assertFalse(any("portfolio_input" in w for w in warnings), warnings)

    def test_hint_alignment_orphan_and_zero_overlap(self) -> None:
        sem = yaml.safe_load((self.root / "data/semantic-fields.yaml").read_text(encoding="utf-8"))
        sem["fields"]["fund_nav_history"]["provider_hints"] = ["orphan_field_hint"]
        _write_yaml(self.root, "data/semantic-fields.yaml", sem)

        ts = yaml.safe_load((self.root / "data/providers/tushare.yaml").read_text(encoding="utf-8"))
        ts["capability_hints"] = ["orphan_provider_hint"]
        _write_yaml(self.root, "data/providers/tushare.yaml", ts)

        errors, _, _ = validate.run_validation(self.root)
        self.assertTrue(any("orphan_field_hint" in e for e in errors), errors)
        self.assertTrue(any("orphan_provider_hint" in e for e in errors), errors)
        self.assertTrue(
            any("tushare" in e and "fund_nav_history" in e and "交集为空" in e for e in errors),
            errors,
        )

    def test_mcp_sync_and_priority_uniqueness(self) -> None:
        _write_json(
            self.root,
            "mcp.json",
            {
                "_version": "2.0.0",
                "mcpServers": {"dangling-mcp": {"_type": "stdio"}},
                "_optional_providers": ["tushare"],
            },
        )
        ts = yaml.safe_load((self.root / "data/providers/tushare.yaml").read_text(encoding="utf-8"))
        ts["priority"] = 10
        _write_yaml(self.root, "data/providers/tushare.yaml", ts)

        errors, _, _ = validate.run_validation(self.root)
        self.assertTrue(any("wind-alice" in e and "mcp.json" in e for e in errors), errors)
        self.assertTrue(any("dangling-mcp" in e and "data/providers" in e for e in errors), errors)
        self.assertTrue(any("priority 冲突 (10)" in e for e in errors), errors)

    def test_probe_reconciliation_hard_and_soft_drift(self) -> None:
        # 1) 硬冲突：MISS 仍在 coverage 中；partial_coverage_notes 引用未列入 coverage 的字段
        # 2) 漂移：MISS 漏列于 known_gaps；PARTIAL 缺少 partial_coverage_notes
        wa = yaml.safe_load((self.root / "data/providers/wind-alice.yaml").read_text(encoding="utf-8"))
        wa["coverage"] = ["fund_basic", "fund_nav_history"]  # fee_schedule 移除
        wa["partial_coverage_notes"] = {"fee_schedule": "既不在 coverage 也不在 known_gaps"}
        _write_yaml(self.root, "data/providers/wind-alice.yaml", wa)

        _write(
            self.root,
            "runs/2026-11-07/field_probe.md",
            (
                "| 语义字段 | 状态 | 实测说明 |\n"
                "|---|---|---|\n"
                "| `fund_basic` | MISS | 硬冲突：仍在 coverage |\n"
                "| `fund_nav_history` | PARTIAL | 漂移：缺少 partial_coverage_notes |\n"
                "| `fee_schedule` | MISS | 漂移：漏列 known_gaps |\n"
                "| `trading_costs` | N/A | assumption-driven |\n"
                "| `portfolio_input` | N/A | user_input |\n\n"
                "**统计**：OK 0 · PARTIAL 1 · MISS 2 · N/A 2\n"
            ),
        )

        errors, _, _ = validate.run_validation(self.root)
        self.assertTrue(any("MISS 字段 fund_basic 不应出现在 coverage" in e for e in errors), errors)
        self.assertTrue(
            any("partial_coverage_notes" in e and "fee_schedule" in e for e in errors),
            errors,
        )
        self.assertTrue(any("MISS 字段 fee_schedule 未列入 known_gaps" in e for e in errors), errors)
        self.assertTrue(any("PARTIAL 字段 fund_nav_history 缺少 partial_coverage_notes" in e for e in errors), errors)

    def test_veto_rules_and_gateway_envelope_contract_paths(self) -> None:
        # 失效嵌套路径 + envelope 缺少 data_quality_flags
        veto = yaml.safe_load((self.root / "judgment/veto-rules.yaml").read_text(encoding="utf-8"))
        veto["vetoes"][0]["field"] = "cost_model.scale_assessment.liquidation_line_flag"
        _write_yaml(self.root, "judgment/veto-rules.yaml", veto)

        contract = json.loads((self.root / "contracts/famas.contract.json").read_text(encoding="utf-8"))
        del contract["envelope"]["properties"]["data_quality_flags"]
        _write_json(self.root, "contracts/famas.contract.json", contract)

        errors, _, _ = validate.run_validation(self.root)
        self.assertTrue(
            any("liquidation_line" in e and "scale_assessment" in e for e in errors),
            errors,
        )
        self.assertTrue(
            any("data_quality_flags" in e and "envelope.properties" in e for e in errors),
            errors,
        )

    def test_real_repo_catches_known_six_defect_classes(self) -> None:
        """确认新规则在当前主仓库上仍能拦截尚未修复的历史盲区（已修复项由夹具单测覆盖）。"""
        errors, warnings, _ = validate.run_validation(ROOT)
        self.assertTrue(any("可用源数为 0" in e for e in errors), errors)
        self.assertTrue(any("data_quality_flags" in e for e in errors), errors)
        self.assertTrue(any("低于门控要求" in w for w in warnings), warnings)


class TestCheckReportGate(unittest.TestCase):
    def setUp(self) -> None:
        self.words = check_report.forbidden_words()
        self.clean_md = (
            "# 基金分析报告\n\n"
            "## 一、业绩与基准\n"
            "来源：Wind Alice · 基金业绩接口 · 数据截止 2026-11-06 · 置信度 L2。\n"
            "| 窗口 | 基金回报 |\n"
            "|---|---:|\n"
            "| 近1年 | -12.34% |\n\n"
            "### 1.1 持仓明细\n"
            "来源：Wind Alice · 持仓接口 · 报告期 2026Q3 · L2。\n"
            "| 证券 | 占净值比 |\n"
            "|---|---:|\n"
            "| 贵州茅台 | 6.37% |\n\n"
            "## 二、数据缺口与来源分歧\n"
            "- `missing_fields`：turnover_history\n"
            "- `source_conflicts`（同源内部冲突）：\n"
            "| 分歧 | 处置 |\n"
            "|---|---|\n"
            "| 近1年回报 -12.34% vs -12.10% | 采用带窗口版本 |\n\n"
            "## 三、data_quality_flags\n"
            "- `implausible_value`：管理人档案中基金经理人数异常，已剔除。\n"
            "- `unit_mismatch`：份额总额结构化单位按一手文档修正。\n\n"
            f"{DISCLAIMER}\n"
        )

    def test_self_test_passes(self) -> None:
        self.assertEqual(check_report.self_test(self.words), [])

    def test_clean_markdown_report_passes(self) -> None:
        errors, warnings = check_report.scan_text(self.clean_md, self.words, name="report.md")
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_section_missing_provenance_fails_by_section_name(self) -> None:
        bad = self.clean_md.replace(
            "来源：Wind Alice · 持仓接口 · 报告期 2026Q3 · L2。\n",
            "",
        )
        errors, _ = check_report.scan_text(bad, self.words, name="report.md")
        self.assertTrue(
            any("1.1 持仓明细" in e and "来源" in e and "L1/L2/L3" in e for e in errors),
            errors,
        )

    def test_source_conflicts_scope_warn_and_pass(self) -> None:
        missing_scope = self.clean_md.replace("（同源内部冲突）", "")
        errors, warnings = check_report.scan_text(missing_scope, self.words, name="report.md")
        self.assertEqual(errors, [])
        self.assertTrue(any("冲突范围" in w for w in warnings), warnings)

        cross_source = self.clean_md.replace("同源内部冲突", "跨源分歧")
        errors2, warnings2 = check_report.scan_text(cross_source, self.words, name="report.md")
        self.assertEqual(errors2, [])
        self.assertEqual(warnings2, [])

    def test_data_quality_flags_required_for_all_anomaly_markers(self) -> None:
        for marker in ("implausible_value", "unit_mismatch", "unverified_metric", "rejected_cross_document"):
            body = (
                "# 基金分析报告\n\n"
                "## 一、业绩表现\n"
                "来源：Wind Alice · 截止 2026-11-06 · L2。\n"
                f"本节检测到异常标记 `{marker}`，回报 -5.10%。\n\n"
                "## 二、数据缺口与来源分歧\n"
                "- `missing_fields`：无\n"
                "- `source_conflicts`：无分歧\n\n"
                f"{DISCLAIMER}\n"
            )
            errors, _ = check_report.scan_text(body, self.words, name="report.md")
            self.assertTrue(
                any("data_quality_flags" in e and marker in e for e in errors),
                f"marker={marker} not caught: {errors}",
            )

            with_summary = body + "\n**data_quality_flags**：已汇总上述异常标记。\n"
            errors_ok, warnings_ok = check_report.scan_text(with_summary, self.words, name="report.md")
            self.assertEqual(errors_ok, [], f"marker={marker} unexpected errors: {errors_ok}")
            self.assertEqual(warnings_ok, [], f"marker={marker} unexpected warnings: {warnings_ok}")

    def test_html_section_splitting_and_provenance(self) -> None:
        html_ok = (
            "<html><head><style>body{color:black}</style></head><body>"
            "<h2>一、业绩表现</h2>"
            "<p>来源：Wind Alice · 截止 2026-11-06 · 置信度 L2</p>"
            "<table><tr><th>窗口</th><th>回报</th></tr><tr><td>近1年</td><td>-12.34%</td></tr></table>"
            "<h2>二、数据缺口与来源分歧</h2>"
            "<p>missing_fields：无；source_conflicts：无分歧</p>"
            f"<footer>{DISCLAIMER}</footer></body></html>"
        )
        errors, warnings = check_report.scan_text(html_ok, self.words, name="report.html", is_html=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

        html_bad = html_ok.replace("· 置信度 L2", "")
        errors_bad, _ = check_report.scan_text(html_bad, self.words, name="report.html", is_html=True)
        self.assertTrue(any("一、业绩表现" in e and "L1/L2/L3" in e for e in errors_bad), errors_bad)

    def test_field_probe_exempted(self) -> None:
        probe_path = ROOT / "runs/2026-11-07/field_probe.md"
        errors, warnings = check_report.scan(probe_path, self.words)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "report.md"
            p.write_text(self.clean_md, encoding="utf-8")
            r0 = subprocess.run(
                [sys.executable, str(ROOT / "tools/check_report.py"), "--strict", "--path", str(p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r0.returncode, 0, r0.stdout + r0.stderr)

            # 缺冲突范围 -> --strict 返回 2
            p.write_text(self.clean_md.replace("（同源内部冲突）", ""), encoding="utf-8")
            r2 = subprocess.run(
                [sys.executable, str(ROOT / "tools/check_report.py"), "--strict", "--path", str(p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)

            # 缺 data_quality_flags 汇总 -> 返回 1
            p.write_text(self.clean_md.replace("## 三、data_quality_flags", "## 三、附录"), encoding="utf-8")
            r1 = subprocess.run(
                [sys.executable, str(ROOT / "tools/check_report.py"), "--strict", "--path", str(p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)


if __name__ == "__main__":
    unittest.main()
