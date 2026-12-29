#!/usr/bin/env python3
"""
FAMAS v2.0 一致性校验器

用法（在仓库任意位置）：
    python tools/validate.py
    python tools/validate.py --strict   # 警告也视为失败

依赖：PyYAML（pip install pyyaml）；标准库 json / re / glob / pathlib。

覆盖 9 组检查：
  1 语法        所有 YAML / JSON 可解析
  2 引用        能力注册 → 契约块 / 语义字段 / 能力文件；provider coverage
  3 模板        Jinja {% for %}/{% if %} 作用域与循环变量校验、完整点路径、按渲染工作流校验 inputs 与契约块覆盖
  4 编排        include 展开（含 synthesis 抑制）、嵌套 loop/conditional 递归、环检测、devils_advocate 前置、render 存在
  5 覆盖        能力所需语义字段的 provider 覆盖（assumption-driven 允许豁免）
  6 文档        全仓 markdown 相对链接、中英文固定免责声明、版本号一致性
  7 合规闸      禁止词表能拦截越界样例且不误杀合规样例
  8 一致性补强  工作流版本、provider 声明自洽、规则锚点、输出闸实跑（含自检）、动态 field_probe 统计、跨层路由/判断/触发/mcp.json 校验
  9 单一入口    根 SKILL.md 存在且平台无关、三平台目录已删、双语 README 声明兼容

退出码：0 = 通过；1 = 有错误；2 = --strict 且有警告。
本脚本只做结构验证，不取任何行情数据、不产出任何数值结论。
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)

try:
    import yaml
except ImportError:
    print("缺少依赖 PyYAML，请先执行: pip install pyyaml")
    sys.exit(2)

STRICT = "--strict" in sys.argv
errors: list[str] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def load(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f) if path.endswith(".json") else yaml.safe_load(f)


def rel(path: str) -> str:
    return path.replace("\\", "/")


# ---------- 1 语法 ----------
yamls = sorted(glob.glob("**/*.yaml", recursive=True))
jsons = sorted(glob.glob("**/*.json", recursive=True))
parsed: dict[str, object] = {}
for p in yamls + jsons:
    try:
        parsed[rel(p)] = load(p)
    except Exception as e:  # noqa: BLE001
        err(f"[语法] {rel(p)}: {type(e).__name__}: {e}")

reg = parsed.get("core/capability-registry.yaml") or {}
sem = parsed.get("data/semantic-fields.yaml") or {}
contract = parsed.get("contracts/famas.contract.json") or {}
caps = reg.get("capabilities", []) if isinstance(reg, dict) else []
fields_def = sem.get("fields", {}) if isinstance(sem, dict) else {}
blocks = contract.get("blocks", {}) if isinstance(contract, dict) else {}
envelope_props = set((contract.get("envelope", {}) or {}).get("properties", {}))
cap_ids = {c["id"] for c in caps}
cap_outputs = {c["id"]: c.get("outputs", []) for c in caps}
templates = {
    Path(p).stem for p in glob.glob("templates/*.md")
} - {"_render"}

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
)
DISCLAIMER_EN = (
    "This report is for information structuring and suitability analysis only "
    "and does not constitute investment advice. Past performance does not "
    "predict future results. Markets carry risk; invest with care."
)

# ---------- 2 引用 ----------
produced = set()
for c in caps:
    for f in c.get("requires", []):
        if f not in fields_def:
            err(f"[引用] 能力 {c['id']} 引用了未定义语义字段 {f}")
    for o in c.get("outputs", []):
        produced.add(o)
        if o not in blocks:
            err(f"[引用] 能力 {c['id']} 的输出 {o} 没有契约块")
    if not Path(c.get("file", "")).exists():
        err(f"[引用] 能力 {c['id']} 的文件不存在: {c.get('file')}")
for b in blocks:
    if b not in produced and b not in {"alert", "decision_log"}:
        warn(f"[引用] 契约块 {b} 不由任何能力产出")

for p in sorted(glob.glob("data/providers/*.yaml")):
    d = parsed.get(rel(p)) or {}
    for f in d.get("coverage", []):
        if f not in fields_def:
            err(f"[引用] provider {rel(p)} 覆盖未定义字段 {f}")
    if "runtime-discovered" not in str(d.get("tool_names", "")):
        warn(f"[引用] provider {rel(p)} 的 tool_names 未声明运行时探测")

workflows: dict[str, dict] = {}
for p in sorted(glob.glob("workflows/**/*.yaml", recursive=True)):
    d = parsed.get(rel(p)) or {}
    wid = d.get("id")
    if not wid:
        err(f"[引用] {rel(p)} 缺少 id")
        continue
    workflows[wid] = d
    if not rel(p).endswith(wid + ".yaml"):
        err(f"[引用] 工作流 id 与路径不一致: {wid} vs {rel(p)}")

# ---------- 4 编排辅助（供第 3 组模板块覆盖与第 4 组编排共用） ----------
def collect_uses(node) -> list[str]:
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
            if key in node and isinstance(node[key], (dict, list)):
                out.extend(collect_uses(node[key]))
        if "branch" in node and isinstance(node["branch"], dict):
            for case in node["branch"].get("cases", []):
                out.extend(collect_uses(case))
            default = node["branch"].get("default")
            if isinstance(default, str) and default != "noop":
                out.append(default)
            elif isinstance(default, (dict, list)):
                out.extend(collect_uses(default))
        handled = {"use", "parallel", "loop", "conditional", "branch"}
        for k, v in node.items():
            if k in handled:
                continue
            if isinstance(v, (dict, list)):
                out.extend(collect_uses(v))
    elif isinstance(node, list):
        for v in node:
            out.extend(collect_uses(v))
    return out


def includes(node):
    if isinstance(node, dict):
        if "include" in node and isinstance(node["include"], dict) and "workflow" in node["include"]:
            yield node["include"]["workflow"]
        for v in node.values():
            yield from includes(v)
    elif isinstance(node, list):
        for v in node:
            yield from includes(v)


def expand(wid: str, stack: tuple[str, ...]) -> list[dict]:
    if wid in stack:
        err(f"[编排] include 成环: {' -> '.join(stack + (wid,))}")
        return []
    d = workflows.get(wid)
    if d is None:
        err(f"[编排] include 目标不存在: {wid}")
        return []
    seq: list[dict] = []
    for s in d.get("steps", []):
        if not isinstance(s, dict):
            continue
        for target in includes(s):
            if target not in workflows:
                err(f"[编排] {wid} include 目标不存在: {target}")
            else:
                seq.extend(expand(target, stack + (wid,)))
        if "include" not in s:
            seq.append(s)
    # 被 include 的子工作流：抑制 synthesis，只保留事实/判断层步骤
    if stack:
        seq = [s for s in seq if s.get("use") != "synthesis"]
    return seq


expanded_workflows: dict[str, list[dict]] = {}
wf_produced_blocks: dict[str, set[str]] = {}
tpl_workflows: dict[str, list[str]] = {}

for wid, d in workflows.items():
    render_tpl = d.get("render")
    if isinstance(render_tpl, str):
        tpl_workflows.setdefault(render_tpl, []).append(wid)
    for t in includes(d.get("steps", [])):
        if t not in workflows:
            err(f"[编排] {wid} include 目标不存在: {t}")
    if render_tpl not in templates:
        err(f"[编排] {wid} 的 render 模板不存在: {render_tpl}")
    uses = [u for u in collect_uses(d.get("steps", [])) if u != "noop"]
    for u in uses:
        if u not in cap_ids:
            err(f"[编排] {wid} 引用未登记能力: {u}")
    if "synthesis" in uses and uses[-1] != "synthesis":
        err(f"[编排] {wid} 的 synthesis 不是最后一个业务步骤")
    if "devils_advocate" in uses and "synthesis" in uses:
        if uses.index("devils_advocate") > uses.index("synthesis"):
            err(f"[编排] {wid} 的 devils_advocate 排在 synthesis 之后")
    expanded = expand(wid, ())
    expanded_workflows[wid] = expanded
    exp_uses = [u for u in collect_uses(expanded) if u != "noop"]
    n_syn = exp_uses.count("synthesis")
    if n_syn > 1:
        err(f"[编排] {wid} 展开后含 {n_syn} 个 synthesis（include 抑制规则失效）")
    if n_syn == 1 and exp_uses[-1] != "synthesis":
        err(f"[编排] {wid} 展开后 synthesis 不是最后一步")
    if "synthesis" in exp_uses:
        if "devils_advocate" not in exp_uses:
            err(f"[编排] {wid} 含 synthesis 但缺少前置 devils_advocate")
        elif exp_uses.index("devils_advocate") > exp_uses.index("synthesis"):
            err(f"[编排] {wid} 展开后 devils_advocate 排在 synthesis 之后")
    prod: set[str] = set()
    for u in exp_uses:
        prod.update(cap_outputs.get(u, []))
    if d.get("scheduler"):
        prod.add("alert")
    if "decision_log_refs" in (d.get("inputs") or {}):
        prod.add("decision_log")
    wf_produced_blocks[wid] = prod

# ---------- 3 模板占位符与 Jinja 标签 ----------
DOT_PATH_RE = re.compile(r"\b([A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)+)\b")
STRING_LIT_RE = re.compile(r'"[^"]*"|\'[^\']*\'')
FOR_TAG_RE = re.compile(
    r"^for\s+([A-Za-z_][A-Za-z_0-9]*)\s+in\s+(.+?)(?:\s+if\s+(.+))?$"
)
IF_TAG_RE = re.compile(r"^(?:if|elif)\s+(.+)$")


def _collection_binding(coll_expr: str) -> dict:
    """将 {% for var in <coll> %} 的集合表达式绑定到契约块或集合元信息。"""
    c = coll_expr.strip()
    if c.startswith("[") and c.endswith("]"):
        return {"kind": "literal"}
    if c == "envelope.alerts":
        return {"kind": "block", "block": "alert", "collection": c}
    parts = c.split(".")
    if len(parts) == 1 and parts[0] in blocks:
        return {"kind": "block", "block": parts[0], "collection": c}
    if len(parts) >= 2 and parts[0] in blocks:
        blk, fld = parts[0], parts[1]
        # decision_log.records 的元素对应 decision_log 契约块字段
        if blk == "decision_log" and fld == "records":
            return {"kind": "block", "block": "decision_log", "collection": c}
        item_fields = (blocks[blk].get("item_fields") or {}).get(fld)
        if isinstance(item_fields, list):
            return {"kind": "fields", "fields": set(item_fields), "collection": c}
        return {"kind": "collection", "collection": c}
    if len(parts) >= 2 and parts[0] == "envelope":
        return {"kind": "collection", "collection": c}
    return {"kind": "unknown", "collection": c}


def _validate_dot_path(
    path_str: str,
    tpl_rel: str,
    tpl_wids: list[str],
    tpl_inputs: set[str],
    loop_bindings: dict[str, list[dict]],
    ref_blocks: set[str],
    raw_expr: str,
) -> None:
    parts = path_str.split(".")
    root = parts[0]

    # 1. 已绑定的循环变量
    if root in loop_bindings and loop_bindings[root]:
        binding = loop_bindings[root][-1]
        field = parts[1]
        kind = binding["kind"]
        if kind == "literal":
            err(f"[模板] {tpl_rel}: 循环变量 {root} 绑定到字面量列表，不能访问属性 {path_str}")
        elif kind == "block":
            blk = binding["block"]
            ref_blocks.add(blk)
            if field not in blocks[blk].get("fields", []):
                err(
                    f"[模板] {tpl_rel}: 循环变量 {path_str}（绑定到 {binding['collection']} → 契约块 {blk}）"
                    f"的字段 {field} 不在契约字段清单"
                )
        elif kind == "fields":
            if field not in binding["fields"]:
                err(
                    f"[模板] {tpl_rel}: 循环变量 {path_str}（绑定到 {binding['collection']}）"
                    f"的字段 {field} 不在契约字段清单"
                )
        return

    # 2. envelope.* 完整点路径
    if root == "envelope":
        prop = parts[1]
        if prop == "inputs":
            if len(parts) < 3:
                return
            inp_name = parts[2]
            if tpl_wids and inp_name not in tpl_inputs:
                err(
                    f"[模板] {tpl_rel}: envelope.inputs.{inp_name} 未在渲染该模板的工作流 inputs 中定义 "
                    f"(渲染工作流: {', '.join(sorted(tpl_wids))})"
                )
            return
        if prop == "alerts":
            ref_blocks.add("alert")
        if prop not in envelope_props:
            err(f"[模板] {tpl_rel}: envelope.{prop} 未在契约 envelope.properties 中定义 (表达式 {raw_expr})")
        return

    # 3. 契约块字段
    if root not in blocks:
        err(f"[模板] {tpl_rel}: 未知契约块或未绑定变量 {root} (表达式 {raw_expr})")
        return
    ref_blocks.add(root)
    field = parts[1]
    if field not in blocks[root].get("fields", []):
        err(f"[模板] {tpl_rel}: {root}.{field} 不在契约字段清单 (表达式 {raw_expr})")


def _validate_expr_paths(
    expr_str: str,
    tpl_rel: str,
    tpl_wids: list[str],
    tpl_inputs: set[str],
    loop_bindings: dict[str, list[dict]],
    ref_blocks: set[str],
) -> None:
    cleaned = STRING_LIT_RE.sub("", expr_str)
    for m in DOT_PATH_RE.finditer(cleaned):
        _validate_dot_path(
            m.group(1), tpl_rel, tpl_wids, tpl_inputs, loop_bindings, ref_blocks, expr_str.strip()
        )


for p in sorted(glob.glob("templates/*.md")):
    if p.endswith("_render.md"):
        continue
    tpl_rel = rel(p)
    tpl_stem = Path(p).stem
    tpl_wids = tpl_workflows.get(tpl_stem, [])
    tpl_inputs = {
        k for wid in tpl_wids for k in (workflows[wid].get("inputs") or {})
    }
    txt = Path(p).read_text(encoding="utf-8")
    tag_stack: list[tuple[str, str | None]] = []
    loop_bindings: dict[str, list[dict]] = {}
    ref_blocks: set[str] = set()

    for tok_m in re.finditer(r"(\{%.*?%\}|\{\{.*?\}\})", txt, re.S):
        tok = tok_m.group(1)
        if tok.startswith("{%"):
            inner = tok[2:-2].strip()
            for_m = FOR_TAG_RE.match(inner)
            if for_m:
                var_name, coll_expr, cond_expr = for_m.group(1), for_m.group(2).strip(), for_m.group(3)
                if not (coll_expr.startswith("[") and coll_expr.endswith("]")):
                    _validate_expr_paths(coll_expr, tpl_rel, tpl_wids, tpl_inputs, loop_bindings, ref_blocks)
                binding = _collection_binding(coll_expr)
                loop_bindings.setdefault(var_name, []).append(binding)
                tag_stack.append(("for", var_name))
                if cond_expr:
                    _validate_expr_paths(cond_expr, tpl_rel, tpl_wids, tpl_inputs, loop_bindings, ref_blocks)
                continue
            if inner == "endfor":
                if not tag_stack or tag_stack[-1][0] != "for":
                    err(f"[模板] {tpl_rel}: 多余或不匹配的 {{% endfor %}}")
                else:
                    _, var_name = tag_stack.pop()
                    if var_name and loop_bindings.get(var_name):
                        loop_bindings[var_name].pop()
                continue
            if_m = IF_TAG_RE.match(inner)
            if if_m:
                if inner.startswith("if "):
                    tag_stack.append(("if", None))
                elif not tag_stack or tag_stack[-1][0] != "if":
                    err(f"[模板] {tpl_rel}: 多余或不匹配的 {{% {inner} %}}")
                _validate_expr_paths(if_m.group(1), tpl_rel, tpl_wids, tpl_inputs, loop_bindings, ref_blocks)
                continue
            if inner == "else":
                if not tag_stack or tag_stack[-1][0] != "if":
                    err(f"[模板] {tpl_rel}: 多余或不匹配的 {{% else %}}")
                continue
            if inner == "endif":
                if not tag_stack or tag_stack[-1][0] != "if":
                    err(f"[模板] {tpl_rel}: 多余或不匹配的 {{% endif %}}")
                else:
                    tag_stack.pop()
                continue
            err(f"[模板] {tpl_rel}: 未识别的 Jinja 标签 {{% {inner} %}}")
        else:
            raw = tok[2:-2].strip()
            expr = raw.split("|")[0].strip()
            if expr == "fixed_disclaimer":
                continue
            target = expr
            if expr.startswith("provenance(") and expr.endswith(")"):
                target = expr[len("provenance("):-1].strip()
            _validate_expr_paths(target, tpl_rel, tpl_wids, tpl_inputs, loop_bindings, ref_blocks)

    for unclosed_kind, unclosed_var in tag_stack:
        extra = f" ({unclosed_var})" if unclosed_var else ""
        err(f"[模板] {tpl_rel}: 未闭合的 Jinja 标签 {{% {unclosed_kind}{extra} %}}")

    for wid in sorted(tpl_wids):
        missing_blocks = sorted(ref_blocks - wf_produced_blocks.get(wid, set()))
        if missing_blocks:
            err(f"[模板] {tpl_rel}: 工作流 {wid} 渲染此模板，但未产出模板引用的契约块: {missing_blocks}")

# ---------- 5 字段覆盖 ----------
covered: set[str] = set()
for p in glob.glob("data/providers/*.yaml"):
    covered |= set((parsed.get(rel(p)) or {}).get("coverage", []))
needed = {f for c in caps for f in c.get("requires", [])}
assumption_driven = {
    f for f, meta in fields_def.items()
    if isinstance(meta, dict) and meta.get("source_type") == "assumption-driven"
}
for f in sorted(needed - covered - assumption_driven):
    err(f"[覆盖] 语义字段 {f} 无任何 provider 声明覆盖，且未标 assumption-driven")
for f in sorted(assumption_driven):
    if "assumptions" not in Path("capabilities/cost_model.md").read_text(encoding="utf-8"):
        err(f"[覆盖] 假设驱动字段 {f} 缺少能力侧的 assumptions 处理说明")

# ---------- 6 文档 ----------
for doc in sorted(glob.glob("**/*.md", recursive=True)):
    txt = Path(doc).read_text(encoding="utf-8")
    for link in re.findall(r"\[[^\]]*\]\(([^)#]+\.(?:md|json|yaml|yml|txt|py))\)", txt):
        if link.startswith(("http://", "https://")):
            continue
        target = Path(os.path.normpath(os.path.join(os.path.dirname(doc), link)))
        if not target.exists() and not Path(link).exists():
            err(f"[文档] {rel(doc)} 断链 -> {link}")
for doc in ["policies/compliance.md", "README.md", "AGENTS.md", "core/SKILL.md", "SKILL.md"]:
    if DISCLAIMER not in Path(doc).read_text(encoding="utf-8"):
        err(f"[文档] {doc} 的固定免责声明未逐字一致")
if DISCLAIMER_EN not in Path("README.en.md").read_text(encoding="utf-8"):
    err("[文档] README.en.md 的英文固定免责声明未逐字一致")
versions = {
    "core/SKILL.md": 'version: "2.0.0"',
    "contracts/famas.contract.json": '"version": "2.0.0"',
    "core/capability-registry.yaml": 'version: "2.0.0"',
    "data/semantic-fields.yaml": 'version: "2.0.0"',
    "triggers/rules.yaml": 'version: "2.0.0"',
    "judgment/lenses.yaml": 'version: "2.0.0"',
    "judgment/veto-rules.yaml": 'version: "2.0.0"',
}
for p, needle in versions.items():
    if needle not in Path(p).read_text(encoding="utf-8"):
        err(f"[文档] {p} 版本号未同步到 2.0.0")

# ---------- 7 合规闸 ----------
words = [
    l.strip() for l in Path("policies/forbidden-words.txt").read_text(encoding="utf-8").splitlines()
    if l.strip() and not l.strip().startswith("#")
]
violating = "综合来看该基金值得入手，建议加仓，优先关注，目标价 XX，稳赚无风险收益。"
compliant = "该基金对稳健型投资者的适配度为中等，需关注规模变化与经理任职状态。"
hits_bad = [w for w in words if w in violating]
hits_good = [w for w in words if w in compliant]
if not hits_bad:
    err("[合规闸] 越界样例未被拦截（禁止词表漏检）")
if hits_good:
    err(f"[合规闸] 合规样例被误杀: {hits_good}")
if len(words) < 20:
    err("[合规闸] 禁止词表条目过少，疑似文件解析错误")

# ---------- 8 一致性补强（2026-11-07 真实 MCP 首跑 / 补测） ----------
core_ver = re.search(r'version:\s*"([0-9.]+)"', Path("core/SKILL.md").read_text(encoding="utf-8"))
if core_ver:
    for wid, d in workflows.items():
        if str(d.get("version", "")) != core_ver.group(1):
            err(f"[一致性] 工作流 {wid} 版本 {d.get('version')} 与 core/SKILL.md {core_ver.group(1)} 不一致")
else:
    err("[一致性] core/SKILL.md 未声明 version")

for p in sorted(glob.glob("data/providers/*.yaml")):
    d = parsed.get(rel(p)) or {}
    if not isinstance(d, dict):
        continue
    overlap = set(d.get("coverage", [])) & set(d.get("known_gaps", []))
    if overlap:
        err(f"[一致性] provider {rel(p)} 的 coverage 与 known_gaps 冲突: {sorted(overlap)}")
    for k, v in (d.get("trust_by_source_type") or {}).items():
        if v not in {"L1", "L2", "L3", "L4"}:
            err(f"[一致性] provider {rel(p)} 的 trust_by_source_type.{k} 非法等级 {v}")
    for f in d.get("known_gaps", []):
        if f not in fields_def:
            err(f"[一致性] provider {rel(p)} 的 known_gaps 含未定义字段 {f}")

rule_anchors = {
    "judgment/veto-rules.yaml": ["cross_document_recall", "benchmark_version_change"],
    "capabilities/periodic_report_reader.md": ["document_title_match", "rejected_cross_document"],
    "capabilities/devils_advocate.md": ["⑥ 来源身份反证"],
    "capabilities/performance_metrics.md": ["基准版本核对"],
    "data/gateway.md": ["implausible_value", "指标级权限差异", "文档身份误召回"],
    "data/semantic-fields.yaml": ["versioning", "retrieval_granularity"],
    "policies/source-trust.md": ["文档身份校验", "指标级无权限"],
    "templates/periodic_report_memo.md": ["not_retrievable_sections"],
    "workflows/data-quality/cross_source_verify.yaml": ["单源降级"],
}
for p, needles in rule_anchors.items():
    txt = Path(p).read_text(encoding="utf-8")
    for n in needles:
        if n not in txt:
            err(f"[一致性] {p} 缺少规则锚点 {n}")

gate = Path("tools/check_report.py")
if not gate.exists():
    err("[一致性] 缺少输出闸 tools/check_report.py")
else:
    proc = subprocess.run(
        [sys.executable, str(gate), "--strict"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
        summary = " | ".join(detail[-5:]) if detail else f"exit {proc.returncode}"
        err(f"[一致性] 输出闸 tools/check_report.py --strict 执行失败 (exit {proc.returncode}): {summary}")

for probe_path in sorted(glob.glob("runs/*/field_probe.md")):
    probe = Path(probe_path)
    probe_rel = rel(probe_path)
    ptxt = probe.read_text(encoding="utf-8")
    rows = re.findall(
        r"^\|\s*`([a-z_]+)`\s*\|\s*\*{0,2}(OK|PARTIAL|MISS|N/A)\*{0,2}\s*\|",
        ptxt, re.M,
    )
    counts = Counter(s for _, s in rows)
    actual = (counts["OK"], counts["PARTIAL"], counts["MISS"], counts["N/A"])
    m = re.search(r"\*\*统计\*\*：OK (\d+) · PARTIAL (\d+) · MISS (\d+) · N/A (\d+)", ptxt)
    if not m:
        warn(f"[一致性] {probe_rel} 缺少可解析的覆盖统计行")
    else:
        declared = tuple(int(x) for x in m.groups())
        if declared != actual:
            err(f"[一致性] {probe_rel} 覆盖表统计不一致：声明 {declared}，实际 {actual}")
        if sum(actual) != len(fields_def):
            err(f"[一致性] {probe_rel} 覆盖表字段数 {sum(actual)} != 语义字段字典 {len(fields_def)}")

# 8.5 跨层校验：core/router.md <-> workflows/**/*.yaml
router_path = Path("core/router.md")
if not router_path.exists():
    err("[一致性] 缺少路由表 core/router.md")
else:
    router_txt = router_path.read_text(encoding="utf-8")
    table_wids = set(re.findall(r"^\|\s*`([a-z0-9_-]+/[a-z0-9_-]+)`\s*\|", router_txt, re.M))
    wf_categories = {"core", "lifecycle", "events", "research", "data-quality", "judgment"}
    prose_wids = {
        m for m in re.findall(r"`([a-z0-9_-]+/[a-z0-9_-]+)`", router_txt)
        if not m.endswith((".md", ".yaml", ".yml", ".json", ".txt", ".py"))
        and m.split("/")[0] in wf_categories
    }
    all_router_wids = table_wids | prose_wids
    for wid in sorted(all_router_wids - set(workflows)):
        err(f"[一致性] core/router.md 引用了不存在的工作流: {wid}")
    for wid in sorted(set(workflows) - table_wids):
        err(f"[一致性] 工作流 {wid} 未在 core/router.md 路由表中登记")

# 8.6 跨层校验：judgment/lenses.yaml 与 judgment/veto-rules.yaml
lenses_doc = parsed.get("judgment/lenses.yaml") or {}
if isinstance(lenses_doc, dict):
    for lid, ldata in (lenses_doc.get("lenses") or {}).items():
        if not isinstance(ldata, dict):
            continue
        for wid in ldata.get("typical_workflows", []):
            if wid not in workflows:
                err(f"[一致性] judgment/lenses.yaml 中 lens '{lid}' 引用了不存在的工作流: {wid}")

veto_doc = parsed.get("judgment/veto-rules.yaml") or {}
if isinstance(veto_doc, dict):
    for v in veto_doc.get("vetoes", []):
        if not isinstance(v, dict):
            continue
        vid = v.get("id", "<unknown>")
        fpath = str(v.get("field", ""))
        parts = fpath.split(".")
        if len(parts) < 2:
            err(f"[一致性] judgment/veto-rules.yaml 否决项 {vid} 的字段路径无效: {fpath}")
        elif parts[0] == "envelope":
            if parts[1] not in envelope_props:
                err(f"[一致性] judgment/veto-rules.yaml 否决项 {vid} 引用了未定义信封字段: {fpath}")
        elif parts[0] not in blocks:
            err(f"[一致性] judgment/veto-rules.yaml 否决项 {vid} 引用了未知契约块: {fpath}")
        elif parts[1] not in blocks[parts[0]].get("fields", []):
            err(f"[一致性] judgment/veto-rules.yaml 否决项 {vid} 引用的契约字段不存在: {fpath}")

# 8.7 跨层校验：triggers/rules.yaml -> data/semantic-fields.yaml
triggers_doc = parsed.get("triggers/rules.yaml") or {}
if isinstance(triggers_doc, dict):
    for r in triggers_doc.get("rules", []):
        if not isinstance(r, dict):
            continue
        rid = r.get("id", "<unknown>")
        for f in r.get("fields", []):
            if f not in fields_def:
                err(f"[一致性] triggers/rules.yaml 规则 {rid} 引用了未定义语义字段: {f}")

# 8.8 跨层校验：mcp.json 占位符与 provider ID
mcp_doc = parsed.get("mcp.json")
provider_ids = {Path(p).stem for p in glob.glob("data/providers/*.yaml")}
PLACEHOLDER_RE = re.compile(r"<[^<>]+>|\$\{[A-Za-z0-9_]+\}")
SECRET_KEY_RE = re.compile(r"(token|key|secret|password|authorization|cookie|credential|auth)", re.I)


def _has_placeholder(val: str) -> bool:
    return bool(PLACEHOLDER_RE.search(val))


def _check_mcp_placeholders(node, prefix: str) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k.startswith("_"):
                continue
            path = f"{prefix}.{k}"
            if k in ("headers", "env") and isinstance(v, dict):
                for hk, hv in v.items():
                    if isinstance(hv, str) and not _has_placeholder(hv):
                        err(f"[一致性] mcp.json 中 {path}.{hk} 必须为占位符，不得包含真实凭据或字面值")
                continue
            if k in ("url", "command", "scopes") and isinstance(v, str):
                if not _has_placeholder(v):
                    err(f"[一致性] mcp.json 中 {path} 必须为占位符 (<...> 或 ${{...}})")
                continue
            if k == "args" and isinstance(v, list):
                for idx, item in enumerate(v):
                    if isinstance(item, str) and not _has_placeholder(item):
                        err(f"[一致性] mcp.json 中 {path}[{idx}] 必须为占位符 (<...> 或 ${{...}})")
                continue
            if isinstance(v, str) and SECRET_KEY_RE.search(k):
                if not _has_placeholder(v):
                    err(f"[一致性] mcp.json 中疑似凭据字段 {path} 必须为占位符")
                continue
            if isinstance(v, (dict, list)):
                _check_mcp_placeholders(v, path)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            if isinstance(item, (dict, list)):
                _check_mcp_placeholders(item, f"{prefix}[{idx}]")


if isinstance(mcp_doc, dict):
    servers = mcp_doc.get("mcpServers") or {}
    if isinstance(servers, dict):
        for pid, cfg in servers.items():
            if pid not in provider_ids:
                err(f"[一致性] mcp.json 的 mcpServers 引用了未知 provider: {pid}")
            _check_mcp_placeholders(cfg, f"mcpServers.{pid}")
    for pid in mcp_doc.get("_optional_providers") or []:
        if pid not in provider_ids:
            err(f"[一致性] mcp.json 的 _optional_providers 引用了未知 provider: {pid}")

# ---------- 9 单一入口（平台无关） ----------
root_skill = Path("SKILL.md")
if not root_skill.exists():
    err("[入口] 缺少仓库根 SKILL.md（唯一 Skill 入口）")
else:
    rtxt = root_skill.read_text(encoding="utf-8")
    if not re.search(r'^name:\s*"?famas"?', rtxt, re.M):
        err("[入口] 根 SKILL.md 的 frontmatter name 不是 famas")
    if 'core/SKILL.md' not in rtxt:
        err("[入口] 根 SKILL.md 未指向 core/SKILL.md 逻辑源")
    if re.search(r'Agent Harness|平台无关|platform-agnostic', rtxt, re.I) is None:
        err("[入口] 根 SKILL.md 未声明平台无关/通用 Agent Harness")
for dead in (".trae", ".claude", ".agents"):
    if Path(dead).exists():
        err(f"[入口] 平台目录 {dead} 不应存在（已收窄为单一入口）")
for doc in ("README.md", "README.en.md"):
    dtxt = Path(doc).read_text(encoding="utf-8")
    if "`SKILL.md`" not in dtxt:
        err(f"[入口] {doc} 未写明唯一入口 SKILL.md")
    for harness in (["ZCode", "WorkBuddy", "千问办公"] if doc == "README.md" else ["ZCode", "WorkBuddy", "Qwen Office"]):
        if harness not in dtxt:
            err(f"[入口] {doc} 未声明兼容 {harness}")

# ---------- 汇总 ----------
print(f"FAMAS v2.0 校验 | 文件 {len([p for p in glob.glob('**/*', recursive=True) if os.path.isfile(p)])} "
      f"| YAML {len(yamls)} | JSON {len(jsons)} | 工作流 {len(workflows)} "
      f"| 能力 {len(cap_ids)} | 语义字段 {len(fields_def)} | 契约块 {len(blocks)} "
      f"| 模板 {len(templates)} | provider {len(glob.glob('data/providers/*.yaml'))}")
print(f"9 组检查完成 | 错误 {len(errors)} | 警告 {len(warnings)} | "
      f"禁止词 {len(words)} 条（越界样例命中 {len(hits_bad)}）")
for e in errors:
    print("  ERROR  ", e)
for w in warnings:
    print("  WARN   ", w)
if errors:
    print("结论：未通过")
    sys.exit(1)
if STRICT and warnings:
    print("结论：--strict 模式下警告视为失败")
    sys.exit(2)
print("结论：通过")
sys.exit(0)
