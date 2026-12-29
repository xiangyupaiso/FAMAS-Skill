#!/usr/bin/env python3
"""
FAMAS 轻量工作流上下文编译器（纯离线 / 零网络 / 单一事实源）

用法（在仓库任意位置）：
    python3 tools/resolve_workflow.py --list-workflows
    python3 tools/resolve_workflow.py core/a_single_fund
    python3 tools/resolve_workflow.py core/a_single_fund --capabilities cost_model,people
    python3 tools/resolve_workflow.py core/a_single_fund --format json

设计原则：
  * 仅在运行时动态读取 workflows/、core/、data/、contracts/、policies/ 等单一事实源，
    绝不将编译产物写回仓库。
  * 纯离线、零网络请求、不读取行情或用户密钥，仅依赖 Python 3 标准库与 PyYAML。
  * 遵循 core/orchestrator.md 的 include 展开、环检测、子工作流判断层/渲染抑制与临时裁剪规则。
  * 合规硬约束（policies/compliance.md）与输出闸命令（tools/check_report.py）不可裁剪。
"""
from __future__ import annotations

import argparse
import copy
import glob
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

try:
    import yaml
except ImportError:
    print(
        "错误：缺少依赖 PyYAML，请先执行: pip install -r requirements.txt（或 pip install pyyaml）",
        file=sys.stderr,
    )
    sys.exit(2)


class ResolveError(Exception):
    """工作流解析或编译过程中的可预期错误（带明确中文提示）。"""


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _load_yaml(path: Path) -> Any:
    if not path.exists():
        raise ResolveError(f"缺少必要文件: {_rel(path)}")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _load_json(path: Path) -> Any:
    if not path.exists():
        raise ResolveError(f"缺少必要文件: {_rel(path)}")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def load_sources(root: Path = ROOT) -> dict[str, Any]:
    """动态加载仓库单一事实源（只读）。"""
    registry = _load_yaml(root / "core" / "capability-registry.yaml") or {}
    semantic_doc = _load_yaml(root / "data" / "semantic-fields.yaml") or {}
    contract = _load_json(root / "contracts" / "famas.contract.json") or {}

    capabilities_list = registry.get("capabilities", []) or []
    capabilities_by_id = {c["id"]: c for c in capabilities_list if isinstance(c, dict) and "id" in c}

    workflows: dict[str, dict[str, Any]] = {}
    wf_paths: dict[str, str] = {}
    for p_str in sorted(glob.glob(str(root / "workflows" / "**" / "*.yaml"), recursive=True)):
        p = Path(p_str)
        doc = _load_yaml(p)
        if isinstance(doc, dict) and doc.get("id"):
            wid = str(doc["id"])
            workflows[wid] = doc
            wf_paths[wid] = p.relative_to(root).as_posix()

    compliance_text = (root / "policies" / "compliance.md").read_text(encoding="utf-8")
    gateway_text = (root / "data" / "gateway.md").read_text(encoding="utf-8")

    return {
        "root": root,
        "registry": registry,
        "capabilities": capabilities_by_id,
        "semantic_doc": semantic_doc,
        "semantic_fields": semantic_doc.get("fields", {}) or {},
        "contract": contract,
        "workflows": workflows,
        "workflow_paths": wf_paths,
        "compliance_text": compliance_text,
        "gateway_text": gateway_text,
    }


def extract_compliance_guardrails(compliance_text: str) -> dict[str, Any]:
    """从 policies/compliance.md 动态提取 C1-C8 硬约束与标准免责声明。"""
    constraints: list[str] = []
    for m in re.finditer(r"^\|\s*(C\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|$", compliance_text, re.M):
        cid, rule, check = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        constraints.append(f"{cid}: {rule}（{check}）")

    disclaimer = ""
    sec_m = re.search(r"^##\s+四、标准免责声明.*?\n(.*?)(?=\n##\s|\Z)", compliance_text, re.M | re.S)
    if sec_m:
        for line in sec_m.group(1).splitlines():
            s = line.strip()
            if s.startswith(">"):
                disclaimer = s.lstrip(">").strip()
                break
    if not disclaimer:
        disclaimer = (
            "本报告仅作信息整理与适配度分析，不构成投资建议。"
            "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
        )

    return {
        "source": "policies/compliance.md",
        "forbidden_words_file": "policies/forbidden-words.txt",
        "constraints": constraints,
        "disclaimer": disclaimer,
        "output_gate_command": "python3 tools/check_report.py --path <REPORT_PATH> --strict",
    }


def extract_gateway_guardrails(gateway_text: str) -> dict[str, Any]:
    """从 data/gateway.md 提取摘要版取数护栏。"""
    has_traps = "实测口径陷阱" in gateway_text
    rules = [
        "六步取数链路：收集 requires/optional_requires → 按 trust_min(取能力与字段更严者) 与 priority 选源 → 运行时 tools/list 探测 → 临时映射（不写回仓库）→ 取数与口径归一 → 冲突检测与 provenance 注入。",
        "零硬编码与零估算：禁止硬编码厂商工具名/端点/密钥；不可得字段写入 missing_fields 并跳过依赖计算，严禁用模型记忆或估算值填补。",
        "provenance 必填：每个数值必须带 source + as_of + confidence(L1/L2/L3，禁止 L4)；多源冲突写入 source_conflicts，不静默择一。",
        "实测口径防线：核对单位与一手文档一致（unit_mismatch）、弃用无窗口/无分母指标、基准变更核对生效日（benchmark_version_change）、文档片段必做 document_title_match（跨文档误召回标 rejected_cross_document 整条丢弃）、异常量级标 implausible_value。",
    ]
    return {
        "source": "data/gateway.md",
        "source_trust_ref": "policies/source-trust.md",
        "traps_verified": has_traps,
        "rules": rules,
    }


def collect_uses(node: Any) -> list[str]:
    """按执行顺序提取步骤节点中的所有能力 ID（跳过 noop）。"""
    out: list[str] = []
    if isinstance(node, dict):
        if "use" in node and isinstance(node["use"], str):
            out.append(node["use"])
        if "parallel" in node and isinstance(node["parallel"], list):
            for item in node["parallel"]:
                if isinstance(item, str):
                    out.append(item)
                else:
                    out.extend(collect_uses(item))
        for key in ("loop", "conditional"):
            sub = node.get(key)
            if isinstance(sub, dict):
                if isinstance(sub.get("use"), str):
                    out.append(sub["use"])
                if isinstance(sub.get("steps"), list):
                    out.extend(collect_uses(sub["steps"]))
        if "branch" in node and isinstance(node["branch"], dict):
            for case in node["branch"].get("cases", []) or []:
                out.extend(collect_uses(case))
            default = node["branch"].get("default")
            if isinstance(default, str) and default != "noop":
                out.append(default)
        if "steps" in node and isinstance(node["steps"], list):
            out.extend(collect_uses(node["steps"]))
    elif isinstance(node, list):
        for item in node:
            out.extend(collect_uses(item))
    return [u for u in out if u != "noop"]


def expand_workflow(
    wid: str,
    workflows: dict[str, dict[str, Any]],
    stack: tuple[str, ...] = (),
    included_workflows: list[str] | None = None,
    suppressed_steps: list[dict[str, str]] | None = None,
    runtime_blocks: set[str] | None = None,
) -> list[dict[str, Any]]:
    """
    展开工作流 steps 中的全部 include（含顶层与 branch.cases 内嵌 include）：
      - 检测 include 环并抛出 ResolveError
      - 子工作流自动抑制 devils_advocate / synthesis / render（遵循 core/orchestrator.md#二.10）
      - 汇总子工作流的 runtime_blocks
    """
    if included_workflows is None:
        included_workflows = []
    if suppressed_steps is None:
        suppressed_steps = []
    if runtime_blocks is None:
        runtime_blocks = set()

    if wid in stack:
        cycle = " -> ".join(stack + (wid,))
        raise ResolveError(f"工作流 include 成环: {cycle}")
    if wid not in workflows:
        raise ResolveError(f"工作流不存在: {wid}")

    wf = workflows[wid]
    runtime_blocks.update(wf.get("runtime_blocks") or [])
    is_sub = len(stack) > 0

    if is_sub and wf.get("render"):
        suppressed_steps.append({"workflow": wid, "suppressed": f"render:{wf['render']}"})

    expanded: list[dict[str, Any]] = []
    for raw_step in wf.get("steps", []) or []:
        if not isinstance(raw_step, dict):
            continue
        step = copy.deepcopy(raw_step)

        # 顶层 include
        if "include" in step and isinstance(step["include"], dict):
            inc = step["include"]
            target = inc.get("workflow")
            if not target or target not in workflows:
                raise ResolveError(f"工作流 {wid} 的 include 目标不存在: {target}")
            if target not in included_workflows:
                included_workflows.append(target)
            sub_steps = expand_workflow(
                target,
                workflows,
                stack + (wid,),
                included_workflows,
                suppressed_steps,
                runtime_blocks,
            )
            inc_with = inc.get("with")
            for sub_s in sub_steps:
                if is_sub and sub_s.get("use") in {"devils_advocate", "synthesis"}:
                    continue
                sub_s.setdefault("from_include", target)
                if inc_with and "include_with" not in sub_s:
                    sub_s["include_with"] = inc_with
                expanded.append(sub_s)
            continue

        # branch.cases 内嵌 include（如 core/d_monitor）
        if "branch" in step and isinstance(step["branch"], dict):
            new_cases = []
            for case in step["branch"].get("cases", []) or []:
                if isinstance(case, dict) and "include" in case and isinstance(case["include"], dict):
                    inc = case["include"]
                    target = inc.get("workflow")
                    if not target or target not in workflows:
                        raise ResolveError(f"工作流 {wid} 的 branch include 目标不存在: {target}")
                    if target not in included_workflows:
                        included_workflows.append(target)
                    sub_steps = expand_workflow(
                        target,
                        workflows,
                        stack + (wid,),
                        included_workflows,
                        suppressed_steps,
                        runtime_blocks,
                    )
                    new_case = {k: v for k, v in case.items() if k != "include"}
                    new_case["expanded_from"] = target
                    if inc.get("with"):
                        new_case["with"] = inc["with"]
                    new_case["steps"] = sub_steps
                    new_cases.append(new_case)
                else:
                    new_cases.append(case)
            step["branch"]["cases"] = new_cases
            expanded.append(step)
            continue

        # 被 include 的子工作流：抑制 devils_advocate 与 synthesis
        if is_sub and step.get("use") in {"devils_advocate", "synthesis"}:
            suppressed_steps.append({"workflow": wid, "suppressed": f"use:{step['use']}"})
            continue

        expanded.append(step)

    return expanded


def prune_dag_for_capabilities(
    steps: list[dict[str, Any]],
    requested_caps: list[str],
    capabilities_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """
    按 core/orchestrator.md 第三节「临时拼装」规则裁剪 DAG：
      - 校验所有请求能力均已在 capability-registry.yaml 登记
      - 仅保留命中能力对应的步骤（parallel/branch/conditional/loop 同步裁剪）
      - 若请求了基础工作流中不存在的合法能力，按 fact -> judgment -> synthesis 顺序追加
      - 若包含 synthesis 但未显式指定 devils_advocate，自动前置 devils_advocate 以满足判断层顺序约束
    """
    if not requested_caps:
        raise ResolveError("`--capabilities` 不能为空，请提供至少一个已登记的能力 ID。")

    unknown = [c for c in requested_caps if c not in capabilities_by_id]
    if unknown:
        valid_ids = ", ".join(sorted(capabilities_by_id))
        raise ResolveError(
            f"存在未登记的能力 ID: {', '.join(unknown)}（合法能力: {valid_ids}）"
        )

    notes: list[str] = []
    # 去重保序
    ordered_req: list[str] = list(dict.fromkeys(requested_caps))
    if "synthesis" in ordered_req and "devils_advocate" not in ordered_req:
        idx = ordered_req.index("synthesis")
        ordered_req.insert(idx, "devils_advocate")
        notes.append("检测到请求包含 synthesis，已按编排规则自动前置 devils_advocate。")

    req_set = set(ordered_req)

    def _prune_step_list(step_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        pruned: list[dict[str, Any]] = []
        for s in step_list:
            if not isinstance(s, dict):
                continue
            if "use" in s:
                if s["use"] in req_set:
                    pruned.append(copy.deepcopy(s))
            elif "parallel" in s and isinstance(s["parallel"], list):
                kept = [u for u in s["parallel"] if u in req_set]
                if len(kept) == 1:
                    new_s = {k: v for k, v in s.items() if k != "parallel"}
                    new_s["use"] = kept[0]
                    pruned.append(new_s)
                elif len(kept) > 1:
                    new_s = copy.deepcopy(s)
                    new_s["parallel"] = kept
                    pruned.append(new_s)
            elif "conditional" in s and isinstance(s["conditional"], dict):
                if s["conditional"].get("use") in req_set:
                    pruned.append(copy.deepcopy(s))
            elif "loop" in s and isinstance(s["loop"], dict):
                if s["loop"].get("use") in req_set:
                    pruned.append(copy.deepcopy(s))
            elif "branch" in s and isinstance(s["branch"], dict):
                new_cases = []
                for case in s["branch"].get("cases", []) or []:
                    if isinstance(case, dict) and isinstance(case.get("steps"), list):
                        sub_kept = _prune_step_list(case["steps"])
                        if sub_kept:
                            nc = copy.deepcopy(case)
                            nc["steps"] = sub_kept
                            new_cases.append(nc)
                    elif isinstance(case, dict) and case.get("use") in req_set:
                        new_cases.append(copy.deepcopy(case))
                default = s["branch"].get("default")
                keep_default = default in req_set
                if new_cases or keep_default:
                    nb = copy.deepcopy(s)
                    nb["branch"]["cases"] = new_cases
                    nb["branch"]["default"] = default if keep_default else "noop"
                    pruned.append(nb)
        return pruned

    pruned_steps = _prune_step_list(steps)
    present = set(collect_uses(pruned_steps))
    missing_req = [c for c in ordered_req if c not in present]

    # 对不在原工作流中的合法能力按层顺序追加（临时拼装规则 C）
    if missing_req:
        layer_rank = {"fact": 0, "judgment": 1, "synthesis": 2}
        missing_req.sort(key=lambda cid: layer_rank.get(capabilities_by_id[cid].get("layer", "fact"), 0))
        for cid in missing_req:
            step_obj: dict[str, Any] = {"use": cid, "ad_hoc_added": True}
            if cid == "devils_advocate":
                step_obj["with"] = {"upstream_blocks": "$steps"}
            elif cid == "synthesis":
                step_obj["with"] = {"lens": "$inputs.lens", "upstream_blocks": "$steps"}
            pruned_steps.append(step_obj)
        notes.append(f"临时拼装追加能力: {', '.join(missing_req)}。")

    # 确保 devils_advocate 与 synthesis 若存在则位于末尾且顺序正确
    tail_caps = []
    body_steps = []
    for s in pruned_steps:
        if s.get("use") in {"devils_advocate", "synthesis"}:
            tail_caps.append(s)
        else:
            body_steps.append(s)
    tail_caps.sort(key=lambda s: 0 if s.get("use") == "devils_advocate" else 1)
    pruned_steps = body_steps + tail_caps

    if not pruned_steps:
        raise ResolveError("按 `--capabilities` 裁剪后 DAG 为空，请检查参数或改用其他工作流。")

    return pruned_steps, notes


def compile_workflow(
    workflow_id: str,
    capabilities_filter: list[str] | None = None,
    sources: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """编译单个工作流为结构化紧凑执行包（纯内存，不落盘）。"""
    src = sources or load_sources()
    workflows = src["workflows"]
    if workflow_id not in workflows:
        available = ", ".join(sorted(workflows))
        raise ResolveError(
            f"未找到工作流 '{workflow_id}'。请使用 `--list-workflows` 查看全部 {len(workflows)} 条可用工作流（如: {available[:120]}...）。"
        )

    wf = workflows[workflow_id]
    capabilities_by_id = src["capabilities"]
    semantic_fields_all = src["semantic_fields"]
    contract_all = src["contract"]

    included_workflows: list[str] = []
    suppressed_steps: list[dict[str, str]] = []
    runtime_blocks: set[str] = set()

    dag = expand_workflow(
        workflow_id,
        workflows,
        stack=(),
        included_workflows=included_workflows,
        suppressed_steps=suppressed_steps,
        runtime_blocks=runtime_blocks,
    )

    ad_hoc_notes: list[str] = []
    pruned_mode = False
    if capabilities_filter is not None:
        pruned_mode = True
        dag, ad_hoc_notes = prune_dag_for_capabilities(dag, capabilities_filter, capabilities_by_id)

    used_cap_ids: list[str] = list(dict.fromkeys(collect_uses(dag)))
    for cid in used_cap_ids:
        if cid not in capabilities_by_id:
            raise ResolveError(f"工作流 {workflow_id} 引用了未登记能力: {cid}")

    # 1. 提取命中能力元数据
    active_capabilities: list[dict[str, Any]] = []
    required_fields: list[str] = []
    optional_fields: list[str] = []
    produced_blocks: list[str] = []

    for cid in used_cap_ids:
        meta = capabilities_by_id[cid]
        active_capabilities.append(
            {
                "id": cid,
                "layer": meta.get("layer"),
                "file": meta.get("file"),
                "summary": meta.get("summary"),
                "inputs": list(meta.get("inputs", []) or []),
                "outputs": list(meta.get("outputs", []) or []),
                "requires": list(meta.get("requires", []) or []),
                "optional_requires": list(meta.get("optional_requires", []) or []),
                "trust_min": meta.get("trust_min"),
                "cache_ttl": meta.get("cache_ttl"),
                "parallel_safe": meta.get("parallel_safe"),
            }
        )
        for f in meta.get("requires", []) or []:
            if f not in required_fields:
                required_fields.append(f)
        for f in meta.get("optional_requires", []) or []:
            if f not in optional_fields and f not in required_fields:
                optional_fields.append(f)
        for b in meta.get("outputs", []) or []:
            if b not in produced_blocks:
                produced_blocks.append(b)

    # 非裁剪模式下保留工作流声明的 runtime_blocks（如 alert / decision_log）
    if not pruned_mode:
        for rb in sorted(runtime_blocks):
            if rb not in produced_blocks:
                produced_blocks.append(rb)

    # 2. 按最小语义字段集合裁剪 data/semantic-fields.yaml
    all_needed_fields = required_fields + [f for f in optional_fields if f not in required_fields]
    pruned_semantic_fields: dict[str, Any] = {}
    for f in all_needed_fields:
        if f in semantic_fields_all:
            pruned_semantic_fields[f] = semantic_fields_all[f]

    # 3. 按命中输出块裁剪 contracts/famas.contract.json
    all_blocks = contract_all.get("blocks", {}) or {}
    pruned_blocks = {b: all_blocks[b] for b in produced_blocks if b in all_blocks}
    pruned_contract = {
        "$schema": contract_all.get("$schema"),
        "title": contract_all.get("title"),
        "version": contract_all.get("version"),
        "$defs": contract_all.get("$defs", {}),
        "envelope": contract_all.get("envelope", {}),
        "blocks": pruned_blocks,
        "semantic_fields_ref": contract_all.get("semantic_fields_ref"),
        "forbidden": contract_all.get("forbidden", []),
    }

    # 4. 判断层按需引用提示
    judgment_refs: list[str] = []
    if any(c in used_cap_ids for c in ("devils_advocate", "synthesis")):
        judgment_refs.extend(
            [
                "judgment/framework.md",
                "judgment/devils-advocate.md",
                "judgment/veto-rules.yaml",
                "judgment/lenses.yaml",
            ]
        )
    if workflow_id == "judgment/institutional_evidence":
        judgment_refs.append("judgment/institutional-input.md")
    elif workflow_id == "judgment/quarterly_calibration":
        judgment_refs.extend(["judgment/decision-log.schema.json", "judgment/calibration.md"])

    render_name = wf.get("render")
    render_path = f"templates/{render_name}.md" if render_name else "templates/decision_memo.md"

    return {
        "workflow": {
            "id": workflow_id,
            "version": wf.get("version"),
            "name": wf.get("name"),
            "category": wf.get("category"),
            "file": src["workflow_paths"].get(workflow_id),
            "intent": wf.get("intent", []),
            "scheduler": wf.get("scheduler"),
            "notes": wf.get("notes", []),
            "pruned_mode": pruned_mode,
            "requested_capabilities": capabilities_filter or [],
            "ad_hoc_notes": ad_hoc_notes,
        },
        "inputs": wf.get("inputs", {}) or {},
        "defaults": wf.get("defaults", {}) or {},
        "included_workflows": included_workflows,
        "suppressed_steps": suppressed_steps,
        "dag": dag,
        "capabilities": active_capabilities,
        "required_fields": required_fields,
        "optional_fields": optional_fields,
        "semantic_fields": pruned_semantic_fields,
        "contract": pruned_contract,
        "judgment_refs": judgment_refs,
        "render": {
            "template": render_name,
            "path": render_path,
        },
        "gateway_guardrails": extract_gateway_guardrails(src["gateway_text"]),
        "compliance_guardrails": extract_compliance_guardrails(src["compliance_text"]),
    }


def _fmt_inline_dict(d: dict[str, Any] | None) -> str:
    if not d:
        return ""
    parts = [f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in d.items()]
    return ", ".join(parts)


def _format_dag_lines(steps: list[dict[str, Any]], indent: str = "") -> list[str]:
    lines: list[str] = []
    for idx, s in enumerate(steps, 1):
        prefix = f"{indent}{idx}. "
        tag = f" *(from `{s['from_include']}`)*" if s.get("from_include") else ""
        if s.get("ad_hoc_added"):
            tag += " *(临时拼装)*"
        if "use" in s:
            w = f" — `with: {{{_fmt_inline_dict(s.get('with'))}}}`" if s.get("with") else ""
            lines.append(f"{prefix}`use: {s['use']}`{w}{tag}")
        elif "parallel" in s:
            caps = ", ".join(f"`{c}`" for c in s["parallel"])
            lines.append(f"{prefix}`parallel`: [{caps}]{tag}")
        elif "conditional" in s:
            cond = s["conditional"]
            w = f", `with: {{{_fmt_inline_dict(cond.get('with'))}}}`" if cond.get("with") else ""
            lines.append(f"{prefix}`conditional` (`{cond.get('when')}`) → `use: {cond.get('use')}`{w}{tag}")
        elif "loop" in s:
            lp = s["loop"]
            lines.append(
                f"{prefix}`loop` over `{lp.get('over')}` → `use: {lp.get('use')}` as `{lp.get('as')}`{tag}"
            )
        elif "branch" in s:
            br = s["branch"]
            lines.append(f"{prefix}`branch` (default: `{br.get('default', 'noop')}`){tag}")
            for case in br.get("cases", []) or []:
                when = case.get("when", "")
                if "steps" in case:
                    src_wf = case.get("expanded_from", "")
                    w = f" with `{{{_fmt_inline_dict(case.get('with'))}}}`" if case.get("with") else ""
                    lines.append(f"{indent}   - `when: {when}` → 展开 `{src_wf}`{w}:")
                    lines.extend(_format_dag_lines(case["steps"], indent=indent + "     "))
                elif "use" in case:
                    lines.append(f"{indent}   - `when: {when}` → `use: {case['use']}`")
    return lines


def render_markdown(bundle: dict[str, Any]) -> str:
    """将编译后的执行包渲染为紧凑 Markdown（单工作流 <250 行）。"""
    wf = bundle["workflow"]
    out: list[str] = []

    mode_badge = " [临时裁剪模式]" if wf.get("pruned_mode") else ""
    out.append(f"# FAMAS 执行包：`{wf['id']}` — {wf['name']} (v{wf['version']}){mode_badge}")
    out.append(
        f"> 事实源: `{wf['file']}` | 分类: `{wf['category']}` | "
        f"渲染模板: `{bundle['render']['path']}` | "
        f"能力数: {len(bundle['capabilities'])} | 语义字段: {len(bundle['semantic_fields'])} | 契约块: {len(bundle['contract']['blocks'])}"
    )

    if wf.get("ad_hoc_notes"):
        out.append("> " + " ".join(wf["ad_hoc_notes"]))

    # 1. 参数与默认值
    out.append("")
    out.append("## 1. 输入参数与默认值")
    inputs = bundle["inputs"]
    if inputs:
        req_parts, opt_parts = [], []
        for k, v in inputs.items():
            meta = v if isinstance(v, dict) else {}
            t = meta.get("type", "any")
            desc = meta.get("desc", "")
            default = meta.get("default")
            extra = f"（{desc}）" if desc else ""
            if meta.get("required") is True:
                req_parts.append(f"`{k}`:{t}{extra}")
            else:
                def_s = f"={json.dumps(default, ensure_ascii=False)}" if default is not None else ""
                opt_parts.append(f"`{k}`:{t}{def_s}{extra}")
        out.append(f"- **必填**: {'；'.join(req_parts) if req_parts else '无'}")
        if opt_parts:
            out.append(f"- **可选**: {'；'.join(opt_parts)}")
    else:
        out.append("- 无输入参数")
    if bundle["defaults"]:
        out.append(f"- **默认阈值/配置**: `{_fmt_inline_dict(bundle['defaults'])}`")
    if wf.get("scheduler"):
        out.append(f"- **调度器**: `{_fmt_inline_dict(wf['scheduler'])}`")

    # 2. 展开后 DAG
    out.append("")
    out.append("## 2. 展开后执行 DAG")
    if bundle["included_workflows"]:
        sup_text = ", ".join(f"{s['workflow']}:{s['suppressed']}" for s in bundle["suppressed_steps"])
        out.append(
            f"- **已展开 include**: {', '.join(f'`{w}`' for w in bundle['included_workflows'])}"
            + (f"（已抑制子工作流: `{sup_text}`）" if sup_text else "")
        )
    out.extend(_format_dag_lines(bundle["dag"]))
    if wf.get("notes"):
        out.append("- **工作流备注**: " + "；".join(str(n) for n in wf["notes"]))

    # 3. 命中能力清单
    out.append("")
    out.append("## 3. 命中能力与文档路径")
    out.append("| 能力 ID | 层级 | 文档路径 | 最低可信度 | 输出块 | 依赖字段 |")
    out.append("|---|---|---|---|---|---|")
    for cap in bundle["capabilities"]:
        req_s = ", ".join(cap["requires"]) if cap["requires"] else "-"
        if cap["optional_requires"]:
            req_s += f" (可选: {', '.join(cap['optional_requires'])})"
        out.append(
            f"| `{cap['id']}` | `{cap['layer']}` | `{cap['file']}` | `{cap['trust_min']}` | "
            f"`{', '.join(cap['outputs'])}` | {req_s} |"
        )
    if bundle["judgment_refs"]:
        out.append("- **判断层按需参考**: " + ", ".join(f"`{r}`" for r in bundle["judgment_refs"]))

    # 4. 最小语义字段子集
    out.append("")
    out.append(
        f"## 4. 最小语义字段子集（必填 {len(bundle['required_fields'])} / 可选 {len(bundle['optional_fields'])}）"
    )
    if bundle["semantic_fields"]:
        opt_set = set(bundle["optional_fields"])
        out.append("| 字段 | 级别 | 时效 | 口径与说明 |")
        out.append("|---|---|---|---|")
        for fname, meta in bundle["semantic_fields"].items():
            if not isinstance(meta, dict):
                continue
            tag = " *(可选)*" if fname in opt_set else ""
            desc = str(meta.get("desc", "")).replace("|", "/")
            basis = str(meta.get("basis", "")).replace("|", "/")
            extras = []
            if meta.get("source_type"):
                extras.append(f"source_type={meta['source_type']}")
            if meta.get("versioning"):
                extras.append("需核对基准生效日/版本")
            if meta.get("retrieval_granularity"):
                extras.append("必做 document_title_match")
            extra_s = f" [{'; '.join(extras)}]" if extras else ""
            out.append(
                f"| `{fname}`{tag} | `{meta.get('trust_min', '-')}` | `{meta.get('freshness', '-')}` | "
                f"{desc}；口径：{basis}{extra_s} |"
            )
    else:
        out.append("- 本执行包无外部语义字段依赖。")

    # 5. 裁剪后输出契约
    out.append("")
    out.append("## 5. 裁剪后输出契约（`contracts/famas.contract.json`）")
    env = bundle["contract"].get("envelope", {})
    defs = bundle["contract"].get("$defs", {})
    prov_req = ", ".join((defs.get("provenance") or {}).get("required", []))
    metric_req = ", ".join((defs.get("metric") or {}).get("required", []))
    out.append(
        f"- **envelope 必填**: `{', '.join(env.get('required', []))}` | "
        f"`$defs.provenance` 必填: `{prov_req}` | `$defs.metric` 必填: `{metric_req}`"
    )
    for bname, bdef in bundle["contract"]["blocks"].items():
        fields_str = ", ".join(bdef.get("fields", []))
        rt_tag = " [runtime_supplied]" if bdef.get("runtime_supplied") else ""
        out.append(f"- **`blocks.{bname}`** (`{bdef.get('layer')}`{rt_tag}): `{fields_str}`")

    # 6. 取数护栏摘要
    out.append("")
    out.append("## 6. 取数护栏摘要（`data/gateway.md`）")
    for r in bundle["gateway_guardrails"]["rules"]:
        out.append(f"- {r}")

    # 7. 合规硬约束与输出闸（不可裁剪）
    comp = bundle["compliance_guardrails"]
    out.append("")
    out.append("## 7. 合规硬约束与输出闸（不可裁剪，`policies/compliance.md`）")
    out.append("- **核心约束**: " + "；".join(comp["constraints"]))
    out.append(f"- **渲染模板**: `{bundle['render']['path']}`（渲染后须过禁止词表 `{comp['forbidden_words_file']}`）")
    out.append(f"- **输出闸命令**: `{comp['output_gate_command']}`")
    out.append(f"- **固定免责声明（逐字附文末）**: > {comp['disclaimer']}")

    return "\n".join(out) + "\n"


def list_workflows(sources: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回全部工作流的紧凑路由索引。"""
    src = sources or load_sources()
    rows: list[dict[str, Any]] = []
    for wid in sorted(src["workflows"]):
        wf = src["workflows"][wid]
        inputs = wf.get("inputs", {}) or {}
        req_inputs = [k for k, v in inputs.items() if isinstance(v, dict) and v.get("required") is True]
        rows.append(
            {
                "id": wid,
                "name": wf.get("name", ""),
                "category": wf.get("category", ""),
                "intent": wf.get("intent", []) or [],
                "required_inputs": req_inputs,
                "render": wf.get("render", ""),
            }
        )
    return rows


def render_workflow_list_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        f"# FAMAS 工作流紧凑路由索引（共 {len(rows)} 条）",
        "",
        "| workflow_id | 名称 | 分类 | 必填参数 | 渲染模板 | 触发意图词 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        req_s = ", ".join(f"`{p}`" for p in r["required_inputs"]) if r["required_inputs"] else "无"
        intent_s = "、".join(str(x) for x in r["intent"])
        lines.append(
            f"| `{r['id']}` | {r['name']} | `{r['category']}` | {req_s} | `{r['render']}` | {intent_s} |"
        )
    lines.append("")
    lines.append("用法：`python3 tools/resolve_workflow.py <workflow_id> [--capabilities cap1,cap2] [--format markdown|json]`")
    return "\n".join(lines) + "\n"


def self_test() -> list[str]:
    """自动化冒烟验证：覆盖全部工作流编译、include 抑制、环检测、临时裁剪与负向校验。"""
    problems: list[str] = []
    src = load_sources()
    workflows = src["workflows"]

    if not workflows:
        return ["未发现任何工作流 YAML"]

    # 1. 全量 24 条工作流零报错编译
    for wid in sorted(workflows):
        try:
            bundle = compile_workflow(wid, sources=src)
            md = render_markdown(bundle)
            json.dumps(bundle, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"编译 {wid} 失败: {exc}")
            continue

        uses = collect_uses(bundle["dag"])
        if uses.count("synthesis") > 1:
            problems.append(f"{wid} 展开后含多个 synthesis")
        if uses.count("devils_advocate") > 1:
            problems.append(f"{wid} 展开后含多个 devils_advocate")
        if "tools/check_report.py" not in md:
            problems.append(f"{wid} 输出包缺少 tools/check_report.py 输出闸命令")
        if bundle["compliance_guardrails"]["disclaimer"] not in md:
            problems.append(f"{wid} 输出包缺少标准免责声明")

    # 2. core/a_single_fund 行数与裁剪断言
    try:
        sf_bundle = compile_workflow("core/a_single_fund", sources=src)
        sf_md = render_markdown(sf_bundle)
        line_count = len(sf_md.splitlines())
        if line_count >= 250:
            problems.append(f"core/a_single_fund Markdown 输出 {line_count} 行，超出 250 行上限")
        for unused in ("periodic_report_full", "fund_universe", "portfolio_input"):
            if unused in sf_bundle["semantic_fields"] or unused in sf_md:
                problems.append(f"core/a_single_fund 输出包包含未引用字段 {unused}")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"core/a_single_fund 校验异常: {exc}")

    # 3. include 展开与子工作流抑制检查
    for inc_wid in ("events/alert_reassessment", "core/d_monitor", "lifecycle/periodic_review"):
        if inc_wid not in workflows:
            continue
        b = compile_workflow(inc_wid, sources=src)
        if not b["included_workflows"]:
            problems.append(f"{inc_wid} 未展开 include 子工作流")
        suppressed_tags = [s["suppressed"] for s in b["suppressed_steps"]]
        if not any(t.startswith("use:synthesis") for t in suppressed_tags):
            problems.append(f"{inc_wid} 未抑制子工作流 synthesis")
        if not any(t.startswith("render:") for t in suppressed_tags):
            problems.append(f"{inc_wid} 未抑制子工作流 render")

    # 4. --capabilities 临时裁剪检查（合规护栏不可裁剪）
    try:
        pruned = compile_workflow("core/a_single_fund", capabilities_filter=["cost_model", "people"], sources=src)
        cap_ids = [c["id"] for c in pruned["capabilities"]]
        if set(cap_ids) != {"cost_model", "people"}:
            problems.append(f"--capabilities 裁剪结果异常: {cap_ids}")
        if set(pruned["contract"]["blocks"].keys()) != {"cost_model", "people"}:
            problems.append(f"--capabilities 契约块裁剪异常: {list(pruned['contract']['blocks'].keys())}")
        if not pruned["compliance_guardrails"]["constraints"]:
            problems.append("--capabilities 裁剪后丢失合规硬约束")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"--capabilities 裁剪校验异常: {exc}")

    # 5. 负向测试：不存在的工作流 / 未登记能力 / include 成环
    try:
        compile_workflow("nonexistent/workflow_id", sources=src)
        problems.append("负向测试失败：不存在的 workflow_id 未报错")
    except ResolveError:
        pass

    try:
        compile_workflow("core/a_single_fund", capabilities_filter=["unregistered_cap_xyz"], sources=src)
        problems.append("负向测试失败：未登记能力未报错")
    except ResolveError:
        pass

    cyclic_wfs = {
        "tmp/a": {"id": "tmp/a", "steps": [{"include": {"workflow": "tmp/b"}}]},
        "tmp/b": {"id": "tmp/b", "steps": [{"include": {"workflow": "tmp/a"}}]},
    }
    try:
        expand_workflow("tmp/a", cyclic_wfs)
        problems.append("负向测试失败：include 环未报错")
    except ResolveError as exc:
        if "成环" not in str(exc):
            problems.append(f"环检测错误信息不明确: {exc}")

    return problems


def parse_capabilities_arg(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    items = [part.strip() for part in raw.split(",") if part.strip()]
    if not items:
        raise ResolveError("`--capabilities` 参数不能为空，请以逗号分隔传入至少一个能力 ID（如 cost_model,people）。")
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FAMAS 轻量工作流上下文编译器（纯离线 / 单一事实源）"
    )
    parser.add_argument(
        "workflow_id",
        nargs="?",
        help="目标工作流 ID（如 core/a_single_fund）",
    )
    parser.add_argument(
        "--list-workflows",
        action="store_true",
        help="输出全部工作流的紧凑路由索引",
    )
    parser.add_argument(
        "--capabilities",
        default=None,
        help="按逗号分隔指定能力 ID，执行临时 DAG 裁剪（如 cost_model,people）",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="输出格式：markdown（默认）或 json",
    )
    args = parser.parse_args(argv)

    try:
        if args.list_workflows:
            rows = list_workflows()
            if args.format == "json":
                print(json.dumps({"count": len(rows), "workflows": rows}, ensure_ascii=False, indent=2))
            else:
                print(render_workflow_list_markdown(rows), end="")
            return 0

        if not args.workflow_id:
            raise ResolveError("请提供 workflow_id（例如 `core/a_single_fund`），或使用 `--list-workflows` 查看索引。")

        caps_filter = parse_capabilities_arg(args.capabilities)
        bundle = compile_workflow(args.workflow_id, capabilities_filter=caps_filter)
        if args.format == "json":
            print(json.dumps(bundle, ensure_ascii=False, indent=2))
        else:
            print(render_markdown(bundle), end="")
        return 0
    except ResolveError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
