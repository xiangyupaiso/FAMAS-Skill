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
  3 模板        模板占位符 → 契约字段；envelope 引用 → 契约/工作流 inputs
  4 编排        include 展开（含 synthesis 抑制）、环检测、判断层顺序、render 存在
  5 覆盖        能力所需语义字段的 provider 覆盖（assumption-driven 允许豁免）
  6 文档        markdown 相对链接、固定免责声明、版本号一致性
  7 合规闸      禁止词表能拦截越界样例且不误杀合规样例
  8 一致性补强  工作流版本、provider 声明自洽、规则锚点、输出闸语法、覆盖表统计
  9 单一入口    根 SKILL.md 存在且平台无关、三平台目录已删、双语 README 声明兼容

退出码：0 = 通过；1 = 有错误；2 = --strict 且有警告。
本脚本只做结构验证，不取任何行情数据、不产出任何数值结论。
"""
from __future__ import annotations

import ast
import glob
import json
import os
import re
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
envelope_prop_defs = (contract.get("envelope", {}) or {}).get("properties", {}) if isinstance(contract, dict) else {}
envelope_props = set(envelope_prop_defs)
cap_ids = {c["id"] for c in caps}
cap_outputs = {c["id"]: list(c.get("outputs", [])) for c in caps}
templates = {
    Path(p).stem for p in glob.glob("templates/*.md")
} - {"_render"}

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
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
    if b not in produced and not (blocks[b] or {}).get("runtime_supplied"):
        warn(f"[引用] 契约块 {b} 不由任何能力产出且未标记 runtime_supplied")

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

# ---------- 3 模板占位符（结构化解析：契约块 / envelope.inputs / 循环 item_fields） ----------
template_info: dict[str, dict] = {}
TOKEN_RE = re.compile(r"(\{%.*?%\}|\{\{.*?\}\})", re.S)
IDENT_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*$")
DOTTED_IN_EXPR_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)+")

for p in sorted(glob.glob("templates/*.md")):
    if p.endswith("_render.md"):
        continue
    tpl_name = Path(p).stem
    txt = Path(p).read_text(encoding="utf-8")
    required_blocks: set[str] = set()
    conditional_blocks: set[str] = set()
    required_inputs: set[str] = set()
    conditional_inputs: set[str] = set()
    referenced_block_fields: set[tuple[str, str]] = set()
    if_stack: list[dict[str, set[str]]] = []
    for_stack: list[tuple[str, set[str] | None]] = []

    def is_block_guarded(bname: str) -> bool:
        return any(bname in frame["blocks"] for frame in if_stack)

    def is_input_guarded(ikey: str) -> bool:
        return any(ikey in frame["inputs"] for frame in if_stack)

    def lookup_loopvar(vname: str) -> tuple[bool, set[str] | None]:
        for lv, allowed in reversed(for_stack):
            if lv == vname:
                return True, allowed
        return False, None

    def record_block(bname: str) -> None:
        if is_block_guarded(bname):
            conditional_blocks.add(bname)
        else:
            required_blocks.add(bname)

    def record_input(ikey: str) -> None:
        if is_input_guarded(ikey):
            conditional_inputs.add(ikey)
        else:
            required_inputs.add(ikey)

    def validate_path(target: str, raw_expr: str) -> None:
        parts = target.split(".")
        root = parts[0]
        in_loop, allowed = lookup_loopvar(root)
        if in_loop:
            if len(parts) == 1:
                return
            if allowed is not None and parts[1] not in allowed:
                err(f"[模板] {rel(p)}: 循环变量 {root}.{parts[1]} 不在契约 item_fields 清单 (表达式 {raw_expr})")
            return
        if root == "envelope":
            if len(parts) < 2:
                err(f"[模板] {rel(p)}: 非法 envelope 引用 (表达式 {raw_expr})")
                return
            prop = parts[1]
            if prop not in envelope_props:
                err(f"[模板] {rel(p)}: envelope.{prop} 未在契约 envelope.properties 中定义")
                return
            if prop == "inputs":
                if len(parts) < 3:
                    err(f"[模板] {rel(p)}: envelope.inputs 必须指明具体输入键 (表达式 {raw_expr})")
                    return
                record_input(parts[2])
            else:
                pdef = envelope_prop_defs.get(prop) or {}
                if isinstance(pdef, dict) and pdef.get("items_block"):
                    ib = pdef["items_block"]
                    if ib in blocks:
                        record_block(ib)
            return
        if root not in blocks:
            err(f"[模板] {rel(p)}: 未知契约块 {root} (表达式 {raw_expr})")
            return
        if len(parts) < 2:
            err(f"[模板] {rel(p)}: 契约块 {root} 缺少字段名 (表达式 {raw_expr})")
            return
        field = parts[1]
        if field not in blocks[root].get("fields", []):
            err(f"[模板] {rel(p)}: {root}.{field} 不在契约字段清单")
            return
        referenced_block_fields.add((root, field))
        record_block(root)

    def parse_if_guards(cond: str) -> dict[str, set[str]]:
        g_blocks: set[str] = set()
        g_inputs: set[str] = set()
        for clause in re.split(r"\band\b", cond):
            c = clause.strip()
            if re.match(r"^[A-Za-z_][A-Za-z_0-9]*$", c) and c in blocks:
                g_blocks.add(c)
                continue
            m_inp = re.match(r"^envelope\.inputs\.([A-Za-z_][A-Za-z_0-9]*)$", c)
            if m_inp:
                g_inputs.add(m_inp.group(1))
                continue
            for dp in DOTTED_IN_EXPR_RE.findall(c):
                validate_path(dp, c)
        return {"blocks": g_blocks, "inputs": g_inputs}

    for tok in TOKEN_RE.finditer(txt):
        s = tok.group(1)
        if s.startswith("{%"):
            tag = s[2:-2].strip()
            if tag.startswith("if "):
                if_stack.append(parse_if_guards(tag[3:].strip()))
            elif tag.startswith("elif "):
                guards = parse_if_guards(tag[5:].strip())
                if if_stack:
                    if_stack[-1] = guards
                else:
                    err(f"[模板] {rel(p)}: 多余的 elif")
            elif tag == "else":
                if if_stack:
                    if_stack[-1] = {"blocks": set(), "inputs": set()}
                else:
                    err(f"[模板] {rel(p)}: 多余的 else")
            elif tag == "endif":
                if if_stack:
                    if_stack.pop()
                else:
                    err(f"[模板] {rel(p)}: 多余的 endif")
            elif tag.startswith("for "):
                m_for = re.match(r"^for\s+([A-Za-z_][A-Za-z_0-9]*)\s+in\s+(.+?)(?:\s+if\s+(.+))?$", tag)
                if not m_for:
                    err(f"[模板] {rel(p)}: 无法解析循环标签 {tag}")
                    continue
                lvar, coll, flt = m_for.group(1), m_for.group(2).strip(), m_for.group(3)
                allowed: set[str] | None = None
                if coll.startswith("["):
                    allowed = set()
                else:
                    cparts = coll.split(".")
                    if cparts[0] == "envelope":
                        if len(cparts) >= 3 and cparts[1] == "inputs":
                            ikey = cparts[2]
                            record_input(ikey)
                            inp_items = ((envelope_prop_defs.get("inputs") or {}).get("item_fields") or {})
                            if ikey not in inp_items:
                                err(f"[模板] {rel(p)}: 循环集合 envelope.inputs.{ikey} 未在契约中声明 item_fields")
                            else:
                                allowed = set(inp_items[ikey])
                        elif len(cparts) == 2:
                            prop = cparts[1]
                            if prop not in envelope_props:
                                err(f"[模板] {rel(p)}: 循环集合 envelope.{prop} 未在契约 envelope.properties 中定义")
                            else:
                                pdef = envelope_prop_defs.get(prop) or {}
                                if isinstance(pdef, dict) and pdef.get("items_block"):
                                    ib = pdef["items_block"]
                                    if ib not in blocks:
                                        err(f"[模板] {rel(p)}: envelope.{prop} 指向未知契约块 {ib}")
                                    else:
                                        allowed = set(blocks[ib].get("fields", []))
                                        record_block(ib)
                                elif isinstance(pdef, dict) and pdef.get("item_fields"):
                                    allowed = set(pdef["item_fields"])
                                else:
                                    err(f"[模板] {rel(p)}: 循环集合 envelope.{prop} 未在契约中声明 items_block 或 item_fields")
                        else:
                            err(f"[模板] {rel(p)}: 非法循环集合 {coll}")
                    elif len(cparts) == 2:
                        cb, cf = cparts[0], cparts[1]
                        if cb not in blocks:
                            err(f"[模板] {rel(p)}: 循环集合引用未知契约块 {cb}")
                        elif cf not in blocks[cb].get("fields", []):
                            err(f"[模板] {rel(p)}: 循环集合 {cb}.{cf} 不在契约字段清单")
                        else:
                            referenced_block_fields.add((cb, cf))
                            record_block(cb)
                            ifields = (blocks[cb].get("item_fields") or {}).get(cf)
                            if ifields is None:
                                err(f"[模板] {rel(p)}: 循环集合 {cb}.{cf} 未在契约中声明 item_fields")
                            else:
                                allowed = set(ifields)
                    else:
                        err(f"[模板] {rel(p)}: 无法识别的循环集合 {coll}")
                for_stack.append((lvar, allowed))
                if flt:
                    for dp in DOTTED_IN_EXPR_RE.findall(flt):
                        validate_path(dp, flt)
            elif tag == "endfor":
                if for_stack:
                    for_stack.pop()
                else:
                    err(f"[模板] {rel(p)}: 多余的 endfor")
        else:
            raw = s[2:-2].strip()
            expr = raw.split("|")[0].strip()
            if expr == "fixed_disclaimer":
                continue
            target = expr
            if expr.startswith("provenance(") and expr.endswith(")"):
                target = expr[len("provenance("):-1].strip()
            if IDENT_PATH_RE.match(target):
                validate_path(target, expr)

    if if_stack:
        err(f"[模板] {rel(p)}: 存在未闭合的 if 标签")
    if for_stack:
        err(f"[模板] {rel(p)}: 存在未闭合的 for 标签")

    template_info[tpl_name] = {
        "required_blocks": required_blocks,
        "conditional_blocks": conditional_blocks,
        "required_inputs": required_inputs,
        "conditional_inputs": conditional_inputs,
        "referenced_block_fields": referenced_block_fields,
    }

# ---------- 4 编排 ----------
def collect_uses(node) -> list[str]:
    out: list[str] = []
    if isinstance(node, dict):
        if "use" in node:
            out.append(node["use"])
        if "parallel" in node:
            out.extend(node["parallel"])
        for key in ("loop", "conditional"):
            if key in node and isinstance(node[key], dict) and "use" in node[key]:
                out.append(node[key]["use"])
        if "branch" in node and isinstance(node["branch"], dict):
            for case in node["branch"].get("cases", []):
                out.extend(collect_uses(case))
            if node["branch"].get("default") not in (None, "noop"):
                out.append(node["branch"]["default"])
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
        if "include" in node:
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


def expand_runtime_blocks(wid: str, visited: set[str] | None = None) -> set[str]:
    visited = visited or set()
    if wid in visited or wid not in workflows:
        return set()
    visited.add(wid)
    d = workflows[wid]
    rblocks = set(d.get("runtime_blocks") or [])
    for t in includes(d.get("steps", [])):
        rblocks |= expand_runtime_blocks(t, visited)
    return rblocks


FOUR_PART_FIELDS = {
    ("synthesis", "hypothesis"),
    ("synthesis", "evidence_refs"),
    ("synthesis", "counter_evidence"),
    ("synthesis", "invalidation_conditions"),
}
CONFIDENCE_CAP_FIELD = ("counter_evidence", "confidence_cap")
template_consumers: dict[str, list[str]] = {t: [] for t in templates}

for wid, d in workflows.items():
    for t in includes(d.get("steps", [])):
        if t not in workflows:
            err(f"[编排] {wid} include 目标不存在: {t}")
    render_tpl = d.get("render")
    if render_tpl not in templates:
        err(f"[编排] {wid} 的 render 模板不存在: {render_tpl}")
    for rb in d.get("runtime_blocks") or []:
        if rb not in blocks:
            err(f"[编排] {wid} 的 runtime_blocks 引用了未知契约块: {rb}")
        elif not (blocks[rb] or {}).get("runtime_supplied"):
            err(f"[编排] {wid} 的 runtime_blocks.{rb} 未在契约中标记 runtime_supplied: true")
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
    exp_uses = [u for u in collect_uses(expanded) if u != "noop"]
    n_syn = exp_uses.count("synthesis")
    if n_syn > 1:
        err(f"[编排] {wid} 展开后含 {n_syn} 个 synthesis（include 抑制规则失效）")
    if n_syn == 1 and exp_uses[-1] != "synthesis":
        err(f"[编排] {wid} 展开后 synthesis 不是最后一步")

    produced_blocks = {o for u in exp_uses for o in cap_outputs.get(u, [])} | expand_runtime_blocks(wid)
    if render_tpl in template_info:
        template_consumers[render_tpl].append(wid)
        tinfo = template_info[render_tpl]
        missing_blocks = sorted(tinfo["required_blocks"] - produced_blocks)
        if missing_blocks:
            err(f"[编排] 工作流 {wid} 缺少模板 {render_tpl} 必需的契约块: {missing_blocks}")
        wf_inputs = set((d.get("inputs") or {}).keys())
        missing_inputs = sorted(tinfo["required_inputs"] - wf_inputs)
        if missing_inputs:
            err(f"[模板] 工作流 {wid} 缺少模板 {render_tpl} 引用的工作流输入: {missing_inputs}")
        if d.get("category") == "judgment":
            if "counter_evidence" not in produced_blocks:
                err(f"[规则10] 判断层工作流 {wid} 未产出 counter_evidence 块")
            if "synthesis" not in produced_blocks:
                err(f"[规则10] 判断层工作流 {wid} 未产出 synthesis 块")
            missing_fp = sorted(f"{b}.{f}" for b, f in (FOUR_PART_FIELDS - tinfo["referenced_block_fields"]))
            if missing_fp:
                err(f"[规则10] 判断层工作流 {wid} 的模板 {render_tpl} 缺少四段式字段: {missing_fp}")
            if CONFIDENCE_CAP_FIELD not in tinfo["referenced_block_fields"]:
                err(f"[规则10] 判断层工作流 {wid} 的模板 {render_tpl} 缺少 counter_evidence.confidence_cap")

for tpl_name, tinfo in template_info.items():
    consumers = template_consumers.get(tpl_name, [])
    union_inputs = {k for w in consumers for k in (workflows[w].get("inputs") or {})}
    for ck in sorted(tinfo["conditional_inputs"] - union_inputs):
        err(f"[模板] templates/{tpl_name}.md: 条件引用的 envelope.inputs.{ck} 未在任何消费该模板的工作流 inputs 中声明")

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
for doc in ["README.md", "MIGRATION.md", "SETUP.md", "core/SKILL.md",
            "workflows/_schema.md", "judgment/README.md"]:
    txt = Path(doc).read_text(encoding="utf-8")
    for link in re.findall(r"\[[^\]]*\]\(([^)#]+\.(?:md|json|yaml|txt))\)", txt):
        target = Path(os.path.normpath(os.path.join(os.path.dirname(doc), link)))
        if not target.exists() and not Path(link).exists():
            err(f"[文档] {doc} 断链 -> {link}")
for doc in ["policies/compliance.md", "README.md", "AGENTS.md", "core/SKILL.md"]:
    if DISCLAIMER not in Path(doc).read_text(encoding="utf-8"):
        err(f"[文档] {doc} 的固定免责声明未逐字一致")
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
    try:
        ast.parse(gate.read_text(encoding="utf-8"))
    except SyntaxError as e:
        err(f"[一致性] 输出闸语法错误: {e}")

probe = Path("runs/2026-11-07/field_probe.md")
if probe.exists():
    ptxt = probe.read_text(encoding="utf-8")
    rows = re.findall(
        r"^\|\s*`([a-z_]+)`\s*\|\s*\*{0,2}(OK|PARTIAL|MISS|N/A)\*{0,2}\s*\|",
        ptxt, re.M,
    )
    counts = Counter(s for _, s in rows)
    actual = (counts["OK"], counts["PARTIAL"], counts["MISS"], counts["N/A"])
    m = re.search(r"\*\*统计\*\*：OK (\d+) · PARTIAL (\d+) · MISS (\d+) · N/A (\d+)", ptxt)
    if not m:
        warn("[一致性] field_probe.md 缺少可解析的覆盖统计行")
    else:
        declared = tuple(int(x) for x in m.groups())
        if declared != actual:
            err(f"[一致性] 覆盖表统计不一致：声明 {declared}，实际 {actual}")
        if sum(actual) != len(fields_def):
            err(f"[一致性] 覆盖表字段数 {sum(actual)} != 语义字段字典 {len(fields_def)}")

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
