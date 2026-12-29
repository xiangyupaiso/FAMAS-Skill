#!/usr/bin/env python3
"""
FAMAS v2.0 一致性校验器

用法（在仓库任意位置）：
    famas-validate                      # 安装后直接调用
    famas-validate --strict             # 警告也视为失败
    python tools/validate.py
    python tools/validate.py --strict   # 警告也视为失败
    python tools/validate.py --root DIR # 指定仓库根目录

依赖：PyYAML（pip install -e . 或 pip install pyyaml）；标准库 json / re / glob / pathlib。

覆盖 10 组检查：
  1 语法        所有 YAML / JSON 可解析
  2 引用        能力注册 → 契约块 / 语义字段（含 optional_requires 与孤立字段检查）/ 能力文件；provider coverage；veto-rules 契约路径
  3 模板        模板占位符 → 契约字段；envelope 引用 → 契约/工作流 inputs
  4 编排        include 展开（含 synthesis / devils_advocate 抑制）、环检测、判断层顺序、render 存在
  5 覆盖        能力所需语义字段的 provider 覆盖（assumption-driven 允许豁免）
  6 文档        markdown 相对链接、中英文免责声明、动态版本号与 README 数量一致性
  7 合规闸      禁止词表能拦截越界样例且不误杀合规样例
  8 一致性补强  工作流版本、provider 与 mcp.json 声明自洽、规则锚点、输出闸自检、覆盖表统计
  9 单一入口    根 SKILL.md 存在且平台无关、三平台目录已删、双语 README 声明兼容
 10 同步防漂移  data/providers/*.yaml 与 mcp.json 对齐、token 占位符规范、SETUP.md 宿主列表、PyYAML 依赖说明

退出码：0 = 通过；1 = 有错误；2 = --strict 且有警告。
本脚本只做结构验证，不取任何行情数据、不产出任何数值结论。
"""
from __future__ import annotations

import argparse
import ast
import glob
import importlib.util
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

AGENTSKILLS_ALLOWED_TOP_KEYS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}


def resolve_repo_root(explicit_root: str | Path | None = None) -> Path:
    """定位 FAMAS 仓库根目录：优先 --root，其次当前工作目录向上查找，最后回退脚本路径。"""
    if explicit_root is not None:
        return Path(explicit_root).resolve()
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / "SKILL.md").is_file() and (candidate / "core" / "SKILL.md").is_file():
            return candidate
    script_root = Path(__file__).resolve().parents[1]
    if (script_root / "SKILL.md").is_file() and (script_root / "core" / "SKILL.md").is_file():
        return script_root
    return cwd


def parse_frontmatter(path: Path, yaml_mod) -> tuple[dict | None, str | None]:
    """解析 Markdown 文件顶部的 YAML frontmatter。"""
    txt = path.read_text(encoding="utf-8")
    m = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", txt, re.S)
    if not m:
        return None, "缺少合法 YAML frontmatter（须以 --- 开头并闭合）"
    try:
        data = yaml_mod.safe_load(m.group(1))
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"
    if not isinstance(data, dict):
        return None, "YAML frontmatter 必须为映射对象"
    return data, None


def load_pyproject(path: Path) -> tuple[dict | None, str | None]:
    """解析 pyproject.toml（Python 3.11+ 使用标准库 tomllib）。"""
    txt = path.read_text(encoding="utf-8")
    if tomllib is not None:
        try:
            data = tomllib.loads(txt)
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"
        if not isinstance(data, dict):
            return None, "pyproject.toml 根节点必须为表"
        return data, None
    # Python 3.10 轻量回退：提取 [project] 与 [project.scripts] 关键字段
    ver_m = re.search(r'^version\s*=\s*"([^"]+)"', txt, re.M)
    name_m = re.search(r'^name\s*=\s*"([^"]+)"', txt, re.M)
    req_py_m = re.search(r'^requires-python\s*=\s*"([^"]+)"', txt, re.M)
    deps = re.findall(r'"(PyYAML[^"]*)"', txt, re.I)
    scripts: dict[str, str] = {}
    for sm in re.finditer(r'^([a-zA-Z0-9_-]+)\s*=\s*"([^"]+)"', txt, re.M):
        if sm.group(1) in {"famas-validate", "famas-check-report"}:
            scripts[sm.group(1)] = sm.group(2)
    return {
        "project": {
            "name": name_m.group(1) if name_m else "",
            "version": ver_m.group(1) if ver_m else "",
            "requires-python": req_py_m.group(1) if req_py_m else "",
            "dependencies": deps,
            "scripts": scripts,
        }
    }, None


def run_validation(root: Path, strict: bool, yaml) -> int:
    prev_cwd = Path.cwd()
    os.chdir(root)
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

    try:
        # ---------- 1 语法 ----------
        yamls = sorted(glob.glob("**/*.yaml", recursive=True))
        jsons = sorted(
            set(glob.glob("**/*.json", recursive=True))
            | set(glob.glob(".claude-plugin/*.json"))
        )
        parsed: dict[str, object] = {}
        for p in yamls + jsons:
            try:
                parsed[rel(p)] = load(p)
            except Exception as e:  # noqa: BLE001
                err(f"[语法] {rel(p)}: {type(e).__name__}: {e}")

        pyproject_data: dict | None = None
        pyproject_path = Path("pyproject.toml")
        if pyproject_path.exists():
            pyproject_data, pyproject_err = load_pyproject(pyproject_path)
            if pyproject_err:
                err(f"[语法] pyproject.toml: {pyproject_err}")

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
        DISCLAIMER_EN = (
            "This report is for information structuring and suitability analysis only and does not constitute investment advice. "
            "Past performance does not predict future results. Markets carry risk; invest with care."
        )
        words = [
            l.strip() for l in Path("policies/forbidden-words.txt").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")
        ]

        # ---------- 2 引用 ----------
        produced = set()
        referenced_fields: set[str] = set()
        for c in caps:
            req = c.get("requires", []) or []
            opt_req = c.get("optional_requires", []) or []
            overlap = set(req) & set(opt_req)
            if overlap:
                err(f"[引用] 能力 {c['id']} 的 requires 与 optional_requires 重复声明字段: {sorted(overlap)}")
            for f in (*req, *opt_req):
                referenced_fields.add(f)
                if f not in fields_def:
                    err(f"[引用] 能力 {c['id']} 引用了未定义语义字段 {f}")
            for o in c.get("outputs", []):
                produced.add(o)
                if o not in blocks:
                    err(f"[引用] 能力 {c['id']} 的输出 {o} 没有契约块")
            if not Path(c.get("file", "")).exists():
                err(f"[引用] 能力 {c['id']} 的文件不存在: {c.get('file')}")
        for f in sorted(set(fields_def) - referenced_fields):
            err(f"[引用] 语义字段 {f} 未被任何能力的 requires 或 optional_requires 引用（孤立字段）")
        for b in blocks:
            if b not in produced and not (blocks[b] or {}).get("runtime_supplied"):
                warn(f"[引用] 契约块 {b} 不由任何能力产出且未标记 runtime_supplied")

        veto_doc = parsed.get("judgment/veto-rules.yaml") or {}
        for v in (veto_doc.get("vetoes") or []) if isinstance(veto_doc, dict) else []:
            vid = v.get("id", "<unknown>")
            fpath = v.get("field", "")
            parts = fpath.split(".") if isinstance(fpath, str) else []
            if len(parts) != 2 or not all(parts):
                err(f"[引用] veto-rules.yaml 规则 {vid} 的 field 路径格式非法（须为 block.field 或 envelope.prop）: {fpath}")
                continue
            blk, fld = parts
            if blk == "envelope":
                if fld not in envelope_props:
                    err(f"[引用] veto-rules.yaml 规则 {vid} 引用了不存在的契约字段 {fpath}")
            elif blk not in blocks:
                err(f"[引用] veto-rules.yaml 规则 {vid} 引用了不存在的契约块 {blk} ({fpath})")
            elif fld not in blocks[blk].get("fields", []):
                err(f"[引用] veto-rules.yaml 规则 {vid} 引用了契约块 {blk} 中不存在的字段 {fld} ({fpath})")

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
            # 被 include 的子工作流：抑制 synthesis 与 devils_advocate，只保留事实层步骤
            if stack:
                seq = [
                    s for s in seq
                    if s.get("use") not in {"synthesis", "devils_advocate"}
                ]
            return seq


        def unconditional_indices(steps: list, cap_id: str) -> list[int]:
            return [
                i for i, s in enumerate(steps)
                if isinstance(s, dict) and s.get("use") == cap_id
            ]


        def step_indices_containing(steps: list, cap_id: str) -> list[int]:
            return [
                i for i, s in enumerate(steps)
                if isinstance(s, dict) and cap_id in collect_uses(s)
            ]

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
            steps = d.get("steps", [])
            for t in includes(steps):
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
            if "synthesis" in uses:
                if uses[-1] != "synthesis":
                    err(f"[编排] {wid} 的 synthesis 不是最后一个业务步骤")
                if "devils_advocate" not in uses:
                    err(f"[编排] {wid} 调用了 synthesis 但缺少前置 devils_advocate")
                elif uses.index("devils_advocate") > uses.index("synthesis"):
                    err(f"[编排] {wid} 的 devils_advocate 排在 synthesis 之后")
            if "synthesis" in uses:
                uncond_da = unconditional_indices(steps, "devils_advocate")
                syn_steps = step_indices_containing(steps, "synthesis")
                if not uncond_da:
                    if "devils_advocate" not in uses:
                        err(f"[编排] {wid} 调用了 synthesis 但缺少前置的无条件 devils_advocate 步骤")
                    else:
                        err(f"[编排] {wid} 的 devils_advocate 必须作为 synthesis 之前的无条件顶层步骤，不能仅置于 conditional/branch/parallel/loop 中")
                elif syn_steps and not any(i < syn_steps[0] for i in uncond_da):
                    err(f"[编排] {wid} 在 synthesis 之前缺少无条件顶层 devils_advocate 步骤")
            expanded = expand(wid, ())
            exp_uses = [u for u in collect_uses(expanded) if u != "noop"]
            n_syn = exp_uses.count("synthesis")
            n_da = exp_uses.count("devils_advocate")
            if n_syn > 1:
                err(f"[编排] {wid} 展开后含 {n_syn} 个 synthesis（include 抑制规则失效）")
            if n_syn == 1 and exp_uses[-1] != "synthesis":
                err(f"[编排] {wid} 展开后 synthesis 不是最后一步")
            if n_da > 1:
                err(f"[编排] {wid} 展开后含 {n_da} 个 devils_advocate（include 抑制规则失效）")
            if n_syn >= 1:
                exp_uncond_da = unconditional_indices(expanded, "devils_advocate")
                exp_syn_steps = step_indices_containing(expanded, "synthesis")
                if not exp_uncond_da or (exp_syn_steps and not any(i < exp_syn_steps[0] for i in exp_uncond_da)):
                    err(f"[编排] {wid} 展开后在 synthesis 之前缺少无条件顶层 devils_advocate 步骤")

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
        needed = {
            f
            for c in caps
            for f in (*(c.get("requires", []) or []), *(c.get("optional_requires", []) or []))
        }
        assumption_driven = {
            f for f, meta in fields_def.items()
            if isinstance(meta, dict) and meta.get("source_type") == "assumption-driven"
        }
        user_input = {
            f for f, meta in fields_def.items()
            if isinstance(meta, dict) and meta.get("source_type") == "user-input"
        }
        for f in sorted(needed - covered - assumption_driven - user_input):
            err(f"[覆盖] 语义字段 {f} 无任何 provider 声明覆盖，且未标 assumption-driven / user-input")
        for f in sorted(assumption_driven):
            if "assumptions" not in Path("capabilities/cost_model.md").read_text(encoding="utf-8"):
                err(f"[覆盖] 假设驱动字段 {f} 缺少能力侧的 assumptions 处理说明")

        # ---------- 6 文档 ----------
        for doc in [
            "README.md", "README.en.md", "SKILL.md", "AGENTS.md",
            "MIGRATION.md", "SETUP.md", "core/SKILL.md",
            "workflows/_schema.md", "judgment/README.md",
        ]:
            txt = Path(doc).read_text(encoding="utf-8")
            for link in re.findall(r"\[[^\]]*\]\(([^)#]+\.(?:md|json|yaml|txt))\)", txt):
                if link.startswith(("http://", "https://")):
                    continue
                target = Path(os.path.normpath(os.path.join(os.path.dirname(doc), link)))
                if not target.exists() and not Path(link).exists():
                    err(f"[文档] {doc} 断链 -> {link}")
        for doc in ["policies/compliance.md", "README.md", "AGENTS.md", "core/SKILL.md", "SKILL.md"]:
            if DISCLAIMER not in Path(doc).read_text(encoding="utf-8"):
                err(f"[文档] {doc} 的固定免责声明未逐字一致")
        if DISCLAIMER_EN not in Path("README.en.md").read_text(encoding="utf-8"):
            err("[文档] README.en.md 的英文固定免责声明未逐字一致")

        core_fm, core_fm_err = parse_frontmatter(Path("core/SKILL.md"), yaml)
        if core_fm_err:
            err(f"[文档] core/SKILL.md frontmatter 解析失败: {core_fm_err}")
        core_meta = (
            core_fm.get("metadata")
            if isinstance(core_fm, dict) and isinstance(core_fm.get("metadata"), dict)
            else {}
        )
        expected_ver = str(core_meta.get("version") or "").strip() or None
        if expected_ver and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", expected_ver):
            err(f"[文档] core/SKILL.md metadata.version 格式非法: {expected_ver}")
            expected_ver = None

        root_fm: dict | None = None
        if Path("SKILL.md").exists():
            root_fm, root_fm_err = parse_frontmatter(Path("SKILL.md"), yaml)
            if root_fm_err:
                err(f"[文档] SKILL.md frontmatter 解析失败: {root_fm_err}")

        if expected_ver:
            expected_minor = ".".join(expected_ver.split(".")[:2])
            root_meta = (
                root_fm.get("metadata")
                if isinstance(root_fm, dict) and isinstance(root_fm.get("metadata"), dict)
                else {}
            )
            if str(root_meta.get("version") or "").strip() != expected_ver:
                err(f"[文档] SKILL.md metadata.version 未同步到 {expected_ver}")
            versions = {
                "contracts/famas.contract.json": f'"version": "{expected_ver}"',
                "core/capability-registry.yaml": f'version: "{expected_ver}"',
                "data/semantic-fields.yaml": f'version: "{expected_ver}"',
                "triggers/rules.yaml": f'version: "{expected_ver}"',
                "judgment/lenses.yaml": f'version: "{expected_ver}"',
                "judgment/veto-rules.yaml": f'version: "{expected_ver}"',
                "AGENTS.md": f"v{expected_ver}",
            }
            for p, needle in versions.items():
                if needle not in Path(p).read_text(encoding="utf-8"):
                    err(f"[文档] {p} 版本号未同步到 {expected_ver}")
            if not pyproject_path.exists():
                err("[文档] 缺少仓库根 pyproject.toml")
            elif isinstance(pyproject_data, dict):
                proj = pyproject_data.get("project") if isinstance(pyproject_data.get("project"), dict) else {}
                if str(proj.get("version") or "").strip() != expected_ver:
                    err(f"[文档] pyproject.toml project.version 未同步到 {expected_ver}")
                if not str(proj.get("name") or "").strip():
                    err("[文档] pyproject.toml 缺少 project.name")
                if not str(proj.get("requires-python") or "").strip():
                    err("[文档] pyproject.toml 缺少 project.requires-python")
                deps = proj.get("dependencies") if isinstance(proj.get("dependencies"), list) else []
                if not any(isinstance(dep, str) and re.match(r"^\s*pyyaml(?:\b|[=<>!~])", dep, re.I) for dep in deps):
                    err("[文档] pyproject.toml project.dependencies 未声明 PyYAML 依赖")
                scripts = proj.get("scripts") if isinstance(proj.get("scripts"), dict) else {}
                for cmd in ("famas-validate", "famas-check-report"):
                    if not str(scripts.get(cmd) or "").strip():
                        err(f"[文档] pyproject.toml project.scripts 缺少命令入口 {cmd}")
            plugin_cfg = parsed.get(".claude-plugin/plugin.json")
            if not isinstance(plugin_cfg, dict):
                err("[文档] 缺少或无法解析 .claude-plugin/plugin.json")
            elif str(plugin_cfg.get("version") or "").strip() != expected_ver:
                err(f"[文档] .claude-plugin/plugin.json version 未同步到 {expected_ver}")
            marketplace_cfg = parsed.get(".claude-plugin/marketplace.json")
            if not isinstance(marketplace_cfg, dict):
                err("[文档] 缺少或无法解析 .claude-plugin/marketplace.json")
            else:
                mp_meta = marketplace_cfg.get("metadata") if isinstance(marketplace_cfg.get("metadata"), dict) else {}
                if str(mp_meta.get("version") or "").strip() != expected_ver:
                    err(f"[文档] .claude-plugin/marketplace.json metadata.version 未同步到 {expected_ver}")
                mp_plugins = marketplace_cfg.get("plugins") if isinstance(marketplace_cfg.get("plugins"), list) else []
                famas_plugins = [pl for pl in mp_plugins if isinstance(pl, dict) and pl.get("name") == "famas"]
                if not famas_plugins:
                    err("[文档] .claude-plugin/marketplace.json plugins 未声明 famas")
                elif any(str(pl.get("version") or "").strip() != expected_ver for pl in famas_plugins):
                    err(f"[文档] .claude-plugin/marketplace.json famas 插件 version 未同步到 {expected_ver}")
            mcp_cfg = parsed.get("mcp.json")
            if not isinstance(mcp_cfg, dict) or str(mcp_cfg.get("_version", "")) != expected_ver:
                err(f"[文档] mcp.json _version 未同步到 {expected_ver}")
            release_badge_re = re.compile(
                rf"release-v(?:{re.escape(expected_ver)}|{re.escape(expected_minor)})-"
            )
            for doc in ("README.md", "README.en.md"):
                if not release_badge_re.search(Path(doc).read_text(encoding="utf-8")):
                    err(f"[文档] {doc} 的 release badge 版本未同步到 v{expected_minor} / v{expected_ver}")
        else:
            err("[文档] core/SKILL.md 未声明 metadata.version")

        provider_files = sorted(glob.glob("data/providers/*.yaml"))
        doc_count_checks = {
            "README.md": [
                ("工作流(badge)", r"workflows-(\d+)-", len(workflows)),
                ("工作流(副标题)", r"(\d+)\s*条自由组合的工作流", len(workflows)),
                ("工作流(对比表)", r"\*\*(\d+)\s*条声明式 YAML\*\*", len(workflows)),
                ("工作流(标题)", r"^##\s+(\d+)\s*条工作流", len(workflows)),
                ("工作流(统计)", r"(\d+)\s*工作流", len(workflows)),
                ("工作流(目录)", r"workflows/\s+#\s*(\d+)\s*条声明式 YAML", len(workflows)),
                ("能力", r"(\d+)\s*能力", len(cap_ids)),
                ("语义字段(正文)", r"(\d+)\s*个语义字段", len(fields_def)),
                ("语义字段(统计)", r"(\d+)\s*语义字段", len(fields_def)),
                ("契约块", r"(\d+)\s*契约块", len(blocks)),
                ("模板(统计)", r"(\d+)\s*模板", len(templates)),
                ("模板(目录)", r"templates/\s+#\s*(\d+)\s*个渲染模板", len(templates)),
                ("provider(统计)", r"(\d+)\s*provider", len(provider_files)),
                ("provider(目录)", r"providers/（(\d+)\s*家）", len(provider_files)),
                ("禁止词", r"(\d+)\s*禁止词", len(words)),
            ],
            "README.en.md": [
                ("workflows(badge)", r"workflows-(\d+)-", len(workflows)),
                ("workflows(tagline)", r"(\d+)\s*composable workflows", len(workflows)),
                ("workflows(table)", r"\*\*(\d+)\s*declarative YAMLs\*\*", len(workflows)),
                ("workflows(heading)", r"^##\s+(\d+)\s*workflows", len(workflows)),
                ("workflows(summary)", r"(\d+)\s*workflows", len(workflows)),
                ("workflows(layout)", r"workflows/\s+#\s*(\d+)\s*declarative YAMLs", len(workflows)),
                ("capabilities", r"(\d+)\s*capabilities", len(cap_ids)),
                ("semantic fields", r"(\d+)\s*semantic fields", len(fields_def)),
                ("contract blocks", r"(\d+)\s*contract blocks", len(blocks)),
                ("templates(summary)", r"(\d+)\s*templates", len(templates)),
                ("templates(layout)", r"templates/\s+#\s*(\d+)\s*render-only templates", len(templates)),
                ("providers(summary)", r"(\d+)\s*providers", len(provider_files)),
                ("providers(layout)", r"providers/\s*\((\d+)\)", len(provider_files)),
                ("forbidden terms", r"(\d+)\s*forbidden terms", len(words)),
            ],
        }
        lenses_doc = parsed.get("judgment/lenses.yaml") or {}
        lenses_map = lenses_doc.get("lenses") if isinstance(lenses_doc, dict) else None
        valid_lenses = set(lenses_map.keys()) if isinstance(lenses_map, dict) else set()
        if not valid_lenses:
            err("[文档] judgment/lenses.yaml 未定义 lenses 键")
        else:
            readme_lens_patterns = {
                "README.md": r"^\d+\.\s+\*\*视角切换\*\*.*$",
                "README.en.md": r"^\d+\.\s+\*\*Lenses\*\*.*$",
            }
            for doc, pattern in readme_lens_patterns.items():
                dtxt = Path(doc).read_text(encoding="utf-8")
                m = re.search(pattern, dtxt, re.M)
                if not m:
                    err(f"[文档] {doc} 未找到 lens 视角切换说明行")
                    continue
                tokens = re.findall(r"`([^`]+)`", m.group(0))
                if not tokens:
                    err(f"[文档] {doc} 的 lens 视角切换说明行未列出任何 lens 标识")
                    continue
                for tok in tokens:
                    if tok not in valid_lenses:
                        err(f"[文档] {doc} 引用了未在 judgment/lenses.yaml 定义的 lens: `{tok}`")

        # 工作流分类计数（README.md / README.en.md）与清单一致性（workflows/_schema.md / core/router.md）
        actual_cat_counts: Counter[str] = Counter()
        for wid, d in workflows.items():
            path_cat = wid.split("/", 1)[0]
            declared_cat = d.get("category")
            if declared_cat and declared_cat != path_cat:
                err(f"[文档] 工作流 {wid} 的 category ({declared_cat}) 与路径分类 ({path_cat}) 不一致")
            actual_cat_counts[path_cat] += 1

        for doc in ("README.md", "README.en.md"):
            dtxt = Path(doc).read_text(encoding="utf-8")
            cat_rows = re.findall(
                r"^\|\s*`([a-z0-9-]+)`\s*\|\s*(\d+)\s*\|",
                dtxt, re.M,
            )
            if not cat_rows:
                err(f"[文档] {doc} 缺少可解析的工作流分类统计表")
            else:
                declared_cats: dict[str, int] = {}
                for cat, cnt_str in cat_rows:
                    if cat in declared_cats:
                        err(f"[文档] {doc} 工作流分类表重复声明分类 {cat}")
                    declared_cats[cat] = int(cnt_str)
                for cat in sorted(set(actual_cat_counts) - set(declared_cats)):
                    err(f"[文档] {doc} 工作流分类表缺少分类 {cat}（实际 {actual_cat_counts[cat]}）")
                for cat in sorted(set(declared_cats) - set(actual_cat_counts)):
                    err(f"[文档] {doc} 工作流分类表包含不存在的分类 {cat}（声明 {declared_cats[cat]}）")
                for cat in sorted(set(declared_cats) & set(actual_cat_counts)):
                    if declared_cats[cat] != actual_cat_counts[cat]:
                        err(
                            f"[文档] {doc} 分类 {cat} 工作流数量不一致："
                            f"声明 {declared_cats[cat]}，实际 {actual_cat_counts[cat]}"
                        )
                if sum(declared_cats.values()) != len(workflows):
                    err(
                        f"[文档] {doc} 工作流总数不一致："
                        f"分类表合计 {sum(declared_cats.values())}，实际 {len(workflows)}"
                    )
            heading_m = re.search(r"^##\s+(\d+)\s*(?:条工作流|workflows)\b", dtxt, re.M)
            if heading_m and int(heading_m.group(1)) != len(workflows):
                err(
                    f"[文档] {doc} 标题工作流总数不一致："
                    f"声明 {heading_m.group(1)}，实际 {len(workflows)}"
                )

        schema_txt = Path("workflows/_schema.md").read_text(encoding="utf-8")
        schema_rows = re.findall(
            r"^\|\s*([a-z0-9-]+)\s*\((\d+)\)\s*\|\s*([^|\n]+?)\s*\|\s*$",
            schema_txt, re.M,
        )
        if not schema_rows:
            err("[文档] workflows/_schema.md 缺少可解析的场景清单表")
        else:
            schema_wids: list[str] = []
            for cat, cnt_str, names_cell in schema_rows:
                names = re.findall(r"`([^`\s|]+)`", names_cell)
                if len(names) != int(cnt_str):
                    err(
                        f"[文档] workflows/_schema.md 分类 {cat} 声明数量 {cnt_str} "
                        f"与列出条目数 {len(names)} 不一致"
                    )
                for name in names:
                    schema_wids.append(f"{cat}/{name}")
            schema_dups = sorted(w for w, c in Counter(schema_wids).items() if c > 1)
            if schema_dups:
                err(f"[文档] workflows/_schema.md 存在重复工作流 ID: {schema_dups}")
            schema_set = set(schema_wids)
            missing_schema = sorted(set(workflows) - schema_set)
            extra_schema = sorted(schema_set - set(workflows))
            if missing_schema:
                err(f"[文档] workflows/_schema.md 缺少工作流: {missing_schema}")
            if extra_schema:
                err(f"[文档] workflows/_schema.md 包含不存在的工作流: {extra_schema}")

        router_txt = Path("core/router.md").read_text(encoding="utf-8")
        router_wids = re.findall(r"^\|\s*`([^`\s|]+/[^`\s|]+)`\s*\|", router_txt, re.M)
        if not router_wids:
            err("[文档] core/router.md 缺少可解析的意图路由表")
        else:
            router_dups = sorted(w for w, c in Counter(router_wids).items() if c > 1)
            if router_dups:
                err(f"[文档] core/router.md 存在重复工作流 ID: {router_dups}")
            router_set = set(router_wids)
            missing_router = sorted(set(workflows) - router_set)
            extra_router = sorted(router_set - set(workflows))
            if missing_router:
                err(f"[文档] core/router.md 缺少工作流: {missing_router}")
            if extra_router:
                err(f"[文档] core/router.md 包含不存在的工作流: {extra_router}")
        for doc, checks in doc_count_checks.items():
            dtxt = Path(doc).read_text(encoding="utf-8")
            for label, pattern, expected_count in checks:
                matches = re.findall(pattern, dtxt, re.M)
                if not matches:
                    err(f"[文档] {doc} 缺少 {label} 数量声明")
                    continue
                for m in matches:
                    if int(m) != expected_count:
                        err(f"[文档] {doc} 声明的 {label} 数量 {m} != 实际 {expected_count}")

        core_docs = [
            "README.md", "README.en.md", "MIGRATION.md", "SETUP.md", "SKILL.md",
            "AGENTS.md", "core/SKILL.md", "judgment/README.md",
            "capabilities/synthesis.md", "templates/decision_memo.md",
        ]
        ver_token = r"v?\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9]+)?"
        self_transition_patterns = [
            (
                "相同版本自迁移",
                re.compile(
                    rf"(?<![A-Za-z0-9_.-])({ver_token})\s*(?:→|->|到)\s*\1(?![A-Za-z0-9_.-])",
                    re.I,
                ),
            ),
            (
                "相同版本表头对比",
                re.compile(rf"\|\s*({ver_token})\s*\|\s*\1\s*\|", re.I),
            ),
            (
                "相同版本分层重复",
                re.compile(
                    rf"(?<![A-Za-z0-9_.-])({ver_token})\s*(?:的)?架构层\s*\+\s*\1\s*(?:的)?判断层",
                    re.I,
                ),
            ),
            (
                "相同版本接口自矛盾",
                re.compile(
                    rf"(?<![A-Za-z0-9_.-])({ver_token})\s*(?:只|已)预留(?:接口|的)\s*(?:[，,]?\s*)?\1(?![A-Za-z0-9_.-])",
                    re.I,
                ),
            ),
        ]
        for doc in core_docs:
            dp = Path(doc)
            if not dp.exists():
                continue
            for lineno, line in enumerate(dp.read_text(encoding="utf-8").splitlines(), 1):
                for label, pat in self_transition_patterns:
                    m = pat.search(line)
                    if m:
                        err(f"[文档] {doc}:{lineno} 存在{label}: {m.group(0).strip()}")

        self_ref_patterns = [
            (r"v(\d+\.\d+(?:\.\d+)?)\s*(?:→|->)\s*v\1\b", "自指版本迁移"),
            (r"\|\s*v(\d+\.\d+(?:\.\d+)?)\s*\|\s*v\1\s*\|", "自指版本对比表头"),
            (r"v(\d+\.\d+)\s*(?:的)?架构层\s*\+\s*v\1\s*(?:的)?判断层", "重复版本层表述"),
            (r"v(\d+\.\d+)\s*(?:只|已)预留[^\n。]{0,12}v\1\b", "自指版本预留表述"),
            (r"统一到\s*(\d+\.\d+\.\d+)[^\n。]{0,20}仍标\s*\1\b", "自指版本统一表述"),
        ]
        tbl_row_re = re.compile(r"^\s*\|.*\|\s*$")
        tbl_sep_re = re.compile(r"^\s*\|(?:\s*:?-+:?\s*\|)+\s*$")
        jinja_ctrl_re = re.compile(r"^\s*\{%.*%\}\s*$")
        for md in sorted(glob.glob("**/*.md", recursive=True)):
            mtxt = Path(md).read_text(encoding="utf-8")
            for pat, label in self_ref_patterns:
                for m in re.finditer(pat, mtxt):
                    err(f"[文档] {rel(md)} 存在{label}: {m.group(0)}")
            lines = mtxt.splitlines()
            in_code = False
            in_table = False
            i = 0
            while i < len(lines):
                line = lines[i]
                if line.strip().startswith("```"):
                    in_code = not in_code
                    in_table = False
                    i += 1
                    continue
                if in_code:
                    i += 1
                    continue
                if tbl_row_re.match(line):
                    if not in_table:
                        if i + 1 < len(lines) and tbl_sep_re.match(lines[i + 1]):
                            in_table = True
                            i += 2
                            continue
                        err(f"[文档] {rel(md)}:{i + 1} 存在无表头的断裂表格行")
                        in_table = True
                    i += 1
                elif in_table and jinja_ctrl_re.match(line):
                    i += 1
                else:
                    in_table = False
                    i += 1

        # ---------- 7 合规闸 ----------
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
        if expected_ver:
            for wid, d in workflows.items():
                if str(d.get("version", "")) != expected_ver:
                    err(f"[一致性] 工作流 {wid} 版本 {d.get('version')} 与 core/SKILL.md {expected_ver} 不一致")

        provider_ids: set[str] = set()
        for p in provider_files:
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            pid = d.get("id")
            if not pid:
                err(f"[一致性] provider {rel(p)} 缺少 id")
            else:
                provider_ids.add(str(pid))
            cov_set = set(d.get("coverage", []) or [])
            gaps_set = set(d.get("known_gaps", []) or [])
            overlap = cov_set & gaps_set
            if overlap:
                err(f"[一致性] provider {rel(p)} 的 coverage 与 known_gaps 冲突: {sorted(overlap)}")
            for k, v in (d.get("trust_by_source_type") or {}).items():
                if v not in {"L1", "L2", "L3", "L4"}:
                    err(f"[一致性] provider {rel(p)} 的 trust_by_source_type.{k} 非法等级 {v}")
            for f in d.get("known_gaps", []) or []:
                if f not in fields_def:
                    err(f"[一致性] provider {rel(p)} 的 known_gaps 含未定义字段 {f}")
            raw_partial = d.get("partial_coverage_notes")
            if raw_partial is not None:
                if not isinstance(raw_partial, dict):
                    err(f"[一致性] provider {rel(p)} 的 partial_coverage_notes 必须为映射")
                else:
                    for f in raw_partial:
                        if f not in fields_def:
                            err(f"[一致性] provider {rel(p)} 的 partial_coverage_notes 含未定义字段 {f}")
                    orphan_partial = set(raw_partial) - cov_set
                    if orphan_partial:
                        err(f"[一致性] provider {rel(p)} 的 partial_coverage_notes 含未列入 coverage 的字段: {sorted(orphan_partial)}")
            raw_na = d.get("not_applicable")
            if raw_na is not None:
                if isinstance(raw_na, dict):
                    na_set = set(raw_na.keys())
                elif isinstance(raw_na, list):
                    na_set = set(raw_na)
                else:
                    err(f"[一致性] provider {rel(p)} 的 not_applicable 必须为映射或列表")
                    na_set = set()
                for f in sorted(na_set):
                    if f not in fields_def:
                        err(f"[一致性] provider {rel(p)} 的 not_applicable 含未定义字段 {f}")
                if na_set & cov_set:
                    err(f"[一致性] provider {rel(p)} 的 not_applicable 与 coverage 冲突: {sorted(na_set & cov_set)}")
                if na_set & gaps_set:
                    err(f"[一致性] provider {rel(p)} 的 not_applicable 与 known_gaps 冲突: {sorted(na_set & gaps_set)}")

        mcp_cfg = parsed.get("mcp.json")
        if not isinstance(mcp_cfg, dict):
            err("[一致性] 缺少或无法解析 mcp.json")
        else:
            mcp_servers = set((mcp_cfg.get("mcpServers") or {}).keys())
            mcp_optional = set(mcp_cfg.get("_optional_providers") or [])
            dup_providers = sorted(mcp_servers & mcp_optional)
            if dup_providers:
                err(f"[一致性] mcp.json 中 mcpServers 与 _optional_providers 重复声明: {dup_providers}")
            mcp_all = mcp_servers | mcp_optional
            missing_in_mcp = sorted(provider_ids - mcp_all)
            if missing_in_mcp:
                err(f"[一致性] data/providers/ 中存在未在 mcp.json 登记的 provider: {missing_in_mcp}")
            extra_in_mcp = sorted(mcp_all - provider_ids)
            if extra_in_mcp:
                err(f"[一致性] mcp.json 声明了未在 data/providers/ 定义的 provider: {extra_in_mcp}")

        rule_anchors = {
            "judgment/veto-rules.yaml": ["cross_document_recall", "benchmark_version_change"],
            "capabilities/periodic_report_reader.md": ["document_title_match", "rejected_cross_document"],
            "capabilities/devils_advocate.md": ["⑥ 来源身份反证"],
            "capabilities/performance_metrics.md": ["基准版本核对"],
            "contracts/famas.contract.json": ["六类反证模式"],
            "core/capability-registry.yaml": ["六类模式"],
            "judgment/devils-advocate.md": ["六类模式检查清单", "⑥ 来源身份", "六类均无实质发现"],
            "judgment/framework.md": ["六类反证均无实质发现"],
            "judgment/README.md": ["六类反证检查清单"],
            "workflows/judgment/thesis_challenge.yaml": ["check_all_modes: true", "六类反证", "来源身份"],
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

        stale_five_mode_patterns = [
            ("check_all_five_modes", re.compile(r"check_all_five_modes")),
            ("五类反证", re.compile(r"五类反证")),
            ("五类模式", re.compile(r"五类模式")),
            ("五类均无", re.compile(r"五类均无")),
            ("five-mode/five modes", re.compile(r"\bfive[-_ ]modes?\b", re.I)),
        ]
        active_mode_files = sorted(set(
            glob.glob("capabilities/*.md")
            + glob.glob("contracts/*.json")
            + glob.glob("core/*.md")
            + glob.glob("core/*.yaml")
            + glob.glob("judgment/*.md")
            + glob.glob("judgment/*.yaml")
            + glob.glob("judgment/*.json")
            + glob.glob("workflows/**/*.yaml", recursive=True)
            + ["MIGRATION.md", "README.md", "README.en.md", "SKILL.md", "AGENTS.md"]
        ))
        for p in active_mode_files:
            if not Path(p).exists():
                continue
            txt = Path(p).read_text(encoding="utf-8")
            for label, pat in stale_five_mode_patterns:
                if pat.search(txt):
                    err(f"[一致性] {rel(p)} 仍包含过期五类反证表述: {label}")

        gate = Path("tools/check_report.py")
        if not gate.exists():
            err("[一致性] 缺少输出闸 tools/check_report.py")
        else:
            try:
                ast.parse(gate.read_text(encoding="utf-8"))
            except SyntaxError as e:
                err(f"[一致性] 输出闸语法错误: {e}")
            else:
                try:
                    spec = importlib.util.spec_from_file_location("famas_check_report", gate)
                    if spec is None or spec.loader is None:
                        err("[一致性] 无法加载输出闸 tools/check_report.py")
                    else:
                        gate_mod = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(gate_mod)
                        if not callable(getattr(gate_mod, "self_test", None)) or not callable(getattr(gate_mod, "forbidden_words", None)):
                            err("[一致性] 输出闸缺少 self_test() 或 forbidden_words()")
                        else:
                            for problem in gate_mod.self_test(gate_mod.forbidden_words()):
                                err(f"[一致性] 输出闸自检失败: {problem}")
                except Exception as e:  # noqa: BLE001
                    err(f"[一致性] 输出闸自检异常: {type(e).__name__}: {e}")

        probe_providers: dict[str, list[tuple[str, dict]]] = {}
        for p in sorted(glob.glob("data/providers/*.yaml")):
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            m_probe = re.search(r"(runs/[^\s）)\"']+/field_probe\.md)", str(d.get("facts_source", "")))
            if m_probe:
                probe_providers.setdefault(m_probe.group(1), []).append((rel(p), d))

        probe_files = sorted(
            set(probe_providers.keys())
            | ({"runs/2026-11-07/field_probe.md"} if Path("runs/2026-11-07/field_probe.md").exists() else set())
        )
        for probe_rel in probe_files:
            probe = Path(probe_rel)
            if not probe.exists():
                err(f"[一致性] facts_source 引用的探测表不存在: {probe_rel}")
                continue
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
            for prov_rel, d in probe_providers.get(probe_rel, []):
                cov_set = set(d.get("coverage", []) or [])
                partial_set = (
                    set(d["partial_coverage_notes"].keys())
                    if isinstance(d.get("partial_coverage_notes"), dict)
                    else set()
                )
                gaps_set = set(d.get("known_gaps", []) or [])
                raw_na = d.get("not_applicable")
                na_set = (
                    set(raw_na.keys())
                    if isinstance(raw_na, dict)
                    else (set(raw_na) if isinstance(raw_na, list) else set())
                )
                for field, status in rows:
                    if field not in fields_def:
                        err(f"[一致性] {probe_rel} 含未定义语义字段 {field}")
                        continue
                    if status == "OK":
                        if field not in cov_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: OK 字段 {field} 未列入 coverage")
                        if field in partial_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: OK 字段 {field} 不应出现在 partial_coverage_notes")
                        if field in gaps_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: OK 字段 {field} 不应出现在 known_gaps")
                        if field in na_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: OK 字段 {field} 不应出现在 not_applicable")
                    elif status == "PARTIAL":
                        if field not in cov_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: PARTIAL 字段 {field} 未列入 coverage")
                        if field not in partial_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: PARTIAL 字段 {field} 缺少 partial_coverage_notes")
                        if field in gaps_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: PARTIAL 字段 {field} 不应出现在 known_gaps")
                        if field in na_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: PARTIAL 字段 {field} 不应出现在 not_applicable")
                    elif status == "MISS":
                        if field not in gaps_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: MISS 字段 {field} 未列入 known_gaps")
                        if field in cov_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: MISS 字段 {field} 不应出现在 coverage")
                        if field in partial_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: MISS 字段 {field} 不应出现在 partial_coverage_notes")
                        if field in na_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: MISS 字段 {field} 不应出现在 not_applicable")
                    elif status == "N/A":
                        if field not in na_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: N/A 字段 {field} 未列入 not_applicable")
                        if field in cov_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: N/A 字段 {field} 不应出现在 coverage")
                        if field in partial_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: N/A 字段 {field} 不应出现在 partial_coverage_notes")
                        if field in gaps_set:
                            err(f"[一致性] {prov_rel} vs {probe_rel}: N/A 字段 {field} 不应出现在 known_gaps")

        router_path = Path("core/router.md")
        if not router_path.exists():
            err("[一致性] 缺少路由表文件 core/router.md")
        else:
            router_txt = router_path.read_text(encoding="utf-8")
            in_map_section = False
            router_rows: dict[str, str] = {}
            for line in router_txt.splitlines():
                stripped = line.strip()
                if stripped.startswith("## 二、"):
                    in_map_section = True
                    continue
                if in_map_section and stripped.startswith("## "):
                    break
                if not in_map_section or not stripped.startswith("|"):
                    continue
                cols = [c.strip() for c in stripped.strip("|").split("|")]
                if len(cols) < 3:
                    continue
                if cols[0] == "workflow_id" or all(set(c) <= {"-", ":", " "} for c in cols):
                    continue
                wid_m = re.fullmatch(r"`([^`]+)`", cols[0])
                wid = wid_m.group(1).strip() if wid_m else cols[0]
                if wid in router_rows:
                    err(f"[一致性] core/router.md 映射表重复声明工作流 {wid}")
                    continue
                router_rows[wid] = cols[2]

            if not router_rows:
                err("[一致性] core/router.md 未解析到意图 → 工作流映射表行")
            else:
                for wid in sorted(set(workflows) - set(router_rows)):
                    err(f"[一致性] 工作流 {wid} 未出现在 core/router.md 映射表中")
                for wid in sorted(set(router_rows) - set(workflows)):
                    err(f"[一致性] core/router.md 引用了不存在的工作流 {wid}")

                opt_note_re = re.compile(r"[（(]\s*(?:可选|optional)[^）)]*[）)]", re.I)
                param_re = re.compile(r"`([A-Za-z_][A-Za-z_0-9]*)`")

                for wid in sorted(set(workflows) & set(router_rows)):
                    cell = router_rows[wid]
                    inputs_def = workflows[wid].get("inputs") or {}
                    yaml_all = set(inputs_def.keys())
                    yaml_required = {
                        k for k, v in inputs_def.items()
                        if isinstance(v, dict) and v.get("required") is True
                    }

                    router_all = set(param_re.findall(cell))
                    for param in sorted(router_all - yaml_all):
                        err(f"[一致性] core/router.md 中工作流 {wid} 引用了未定义参数 {param}")

                    req_expr = opt_note_re.sub("", cell)
                    branches = [set(param_re.findall(b)) for b in req_expr.split("或")]
                    if len(branches) == 1:
                        router_unconditional = branches[0]
                    else:
                        router_unconditional = set.intersection(*branches) if branches else set()

                    for param in sorted(yaml_required - router_unconditional):
                        err(f"[一致性] core/router.md 中工作流 {wid} 遗漏必填参数 {param}")
                    for param in sorted((router_unconditional & yaml_all) - yaml_required):
                        err(f"[一致性] core/router.md 中工作流 {wid} 将可选参数 {param} 标为必填")

        veto_doc = parsed.get("judgment/veto-rules.yaml") or {}
        vetoes = veto_doc.get("vetoes", []) if isinstance(veto_doc, dict) else []
        syn_txt = Path("capabilities/synthesis.md").read_text(encoding="utf-8")
        for v in vetoes:
            if not isinstance(v, dict):
                continue
            vid = v.get("id", "<unknown>")
            fpath = str(v.get("field", ""))
            parts = fpath.split(".")
            valid_field = False
            if len(parts) == 2:
                blk, fld = parts
                if blk == "envelope":
                    valid_field = fld in envelope_props
                elif blk in blocks:
                    valid_field = fld in blocks[blk].get("fields", [])
            if not valid_field:
                err(f"[一致性] veto-rules.yaml 规则 {vid} 的 field '{fpath}' 不在 contracts/famas.contract.json 中")
            if vid and vid not in syn_txt:
                err(f"[一致性] veto-rules.yaml 规则 {vid} 未在 capabilities/synthesis.md 中列出")

        dl_contract = set((blocks.get("decision_log") or {}).get("fields", []))
        dl_schema_doc = parsed.get("judgment/decision-log.schema.json") or {}
        dl_schema = set(((dl_schema_doc.get("properties") or {}) if isinstance(dl_schema_doc, dict) else {}).keys())
        if dl_contract != dl_schema:
            only_c = sorted(dl_contract - dl_schema)
            only_s = sorted(dl_schema - dl_contract)
            err(f"[一致性] decision_log 字段不一致: 仅在 contract={only_c}，仅在 decision-log.schema.json={only_s}")

        five_mode_re = re.compile(
            r"五类(?:反证|模式|均无)|5\s*类(?:反证|模式)|check_all_five_modes|five[- ]modes?",
            re.I,
        )
        active_mode_docs = sorted(
            {
                "contracts/famas.contract.json",
                "core/capability-registry.yaml",
                "core/SKILL.md",
                "MIGRATION.md",
                *glob.glob("judgment/*.md"),
                *glob.glob("capabilities/*.md"),
                *glob.glob("workflows/**/*.yaml", recursive=True),
            }
        )
        for p in active_mode_docs:
            if not Path(p).exists():
                continue
            ptxt = Path(p).read_text(encoding="utf-8")
            m_five = five_mode_re.search(ptxt)
            if m_five:
                err(f"[一致性] {rel(p)} 仍包含五类反证表述 '{m_five.group(0)}'（应为六类模式）")

        mig_path = Path("MIGRATION.md")
        val_txt = Path("tools/validate.py").read_text(encoding="utf-8")
        actual_check_groups = len(re.findall(r"^\s*# -{5,}\s*\d+\s+", val_txt, re.M))
        if mig_path.exists():
            mig_txt = mig_path.read_text(encoding="utf-8")
            actual_workflows = len(workflows)

            # 工作流总数与新增数（与 workflows/**/*.yaml 实际文件数核对）
            m_readme_wf = re.search(r"「(\d+)\s*条工作流」", mig_txt)
            if not m_readme_wf:
                err("[一致性] MIGRATION.md 缺少可解析的 README 工作流表引用数")
            elif int(m_readme_wf.group(1)) != actual_workflows:
                err(
                    f"[一致性] MIGRATION.md 引用「{m_readme_wf.group(1)} 条工作流」表，"
                    f"与 workflows/ 实际 {actual_workflows} 条不一致"
                )

            m_tbl_wf = re.search(
                r"\|\s*工作流\s*\|\s*(\d+)\s*条\s*/\s*\d+\s*类\s*\|\s*\*\*(\d+)\s*条\s*/\s*\d+\s*类\*\*",
                mig_txt,
            )
            if not m_tbl_wf:
                err("[一致性] MIGRATION.md 缺少可解析的工作流对比表行")
            else:
                base_wf, cur_wf = int(m_tbl_wf.group(1)), int(m_tbl_wf.group(2))
                if cur_wf != actual_workflows:
                    err(
                        f"[一致性] MIGRATION.md 对比表声明 {cur_wf} 条工作流，"
                        f"与 workflows/ 实际 {actual_workflows} 条不一致"
                    )
                m_added_wf = re.search(r"workflows/judgment/`[^\n]*?新增\s*(\d+)\s*条工作流", mig_txt)
                if not m_added_wf:
                    err("[一致性] MIGRATION.md 缺少可解析的判断层新增工作流数")
                else:
                    added_wf = int(m_added_wf.group(1))
                    if added_wf != cur_wf - base_wf:
                        err(
                            f"[一致性] MIGRATION.md 声明新增 {added_wf} 条工作流，"
                            f"与 {base_wf} -> {cur_wf} 差值 {cur_wf - base_wf} 不一致"
                        )

            m_unify_wf = re.search(r"\*\*(\d+)\s*条工作流版本统一", mig_txt)
            if not m_unify_wf:
                err("[一致性] MIGRATION.md 缺少可解析的工作流版本统一总数")
            elif int(m_unify_wf.group(1)) != actual_workflows:
                err(
                    f"[一致性] MIGRATION.md 声明统一 {m_unify_wf.group(1)} 条工作流版本，"
                    f"与 workflows/ 实际 {actual_workflows} 条不一致"
                )

            # 实测口径陷阱规则数（与 data/gateway.md 实测口径陷阱表行数核对）
            gw_txt = Path("data/gateway.md").read_text(encoding="utf-8")
            trap_sec = re.search(r"^###\s+实测口径陷阱.*?\n(.*?)(?=\n---|\n##\s|\Z)", gw_txt, re.M | re.S)
            if not trap_sec:
                err("[一致性] data/gateway.md 缺少「实测口径陷阱」章节")
            else:
                trap_rows = [
                    line for line in trap_sec.group(1).splitlines()
                    if line.strip().startswith("|")
                    and not re.match(r"^\|\s*[-:|\s]+\|$", line.strip())
                ]
                actual_trap_rules = max(0, len(trap_rows) - 1)
                m_trap = re.search(r"「实测口径陷阱」[^|\n]*?(\d+)\s*条规则", mig_txt)
                if not m_trap:
                    err("[一致性] MIGRATION.md 缺少可解析的「实测口径陷阱」规则数声明")
                elif int(m_trap.group(1)) != actual_trap_rules:
                    err(
                        f"[一致性] MIGRATION.md 声明实测口径陷阱 {m_trap.group(1)} 条规则，"
                        f"与 data/gateway.md 实际 {actual_trap_rules} 条不一致"
                    )

            # validate.py 检查组数（与本脚本实际检查组数核对）
            m_groups = re.search(r"`tools/validate\.py`（[^）\n]*?\*{0,2}(\d+)\s*组\*{0,2}）", mig_txt)
            if not m_groups:
                err("[一致性] MIGRATION.md 缺少可解析的 tools/validate.py 检查组数声明")
            elif int(m_groups.group(1)) != actual_check_groups:
                err(
                    f"[一致性] MIGRATION.md 声明 validate.py {m_groups.group(1)} 组检查，"
                    f"与实际 {actual_check_groups} 组不一致"
                )

        wf_cat_counts = Counter(wid.split("/")[0] for wid in workflows)
        for doc in ("README.md", "README.en.md"):
            dtxt = Path(doc).read_text(encoding="utf-8")
            wf_sec = re.search(
                r"^##\s+(\d+)\s+(?:条工作流|workflows)\s*$(.*?)(?=^---|\Z)",
                dtxt, re.M | re.S,
            )
            if not wf_sec:
                err(f"[一致性] {doc} 缺少工作流数量章节")
                continue
            heading_total = int(wf_sec.group(1))
            if heading_total != len(workflows):
                err(f"[一致性] {doc} 工作流标题数量 {heading_total} != 实际 {len(workflows)}")
            rows = re.findall(r"^\|\s*`([a-z0-9-]+)`\s*\|\s*(\d+)\s*\|", wf_sec.group(2), re.M)
            declared_cats = {cat: int(cnt) for cat, cnt in rows}
            if not declared_cats:
                err(f"[一致性] {doc} 未能解析工作流分类统计表")
                continue
            if set(declared_cats) != set(wf_cat_counts):
                err(f"[一致性] {doc} 工作流分类集合不一致：声明 {sorted(declared_cats)}，实际 {sorted(wf_cat_counts)}")
            for cat, actual_cnt in sorted(wf_cat_counts.items()):
                if declared_cats.get(cat) != actual_cnt:
                    err(f"[一致性] {doc} 分类 {cat} 声明 {declared_cats.get(cat)} != 实际 {actual_cnt}")
            if sum(declared_cats.values()) != len(workflows):
                err(f"[一致性] {doc} 工作流分类合计 {sum(declared_cats.values())} != 实际 {len(workflows)}")

        lenses_doc = parsed.get("judgment/lenses.yaml") or {}
        canonical_lenses = set((lenses_doc.get("lenses") or {}).keys())
        for doc, marker in (("README.md", "视角切换"), ("README.en.md", "Lenses")):
            dtxt = Path(doc).read_text(encoding="utf-8")
            lens_lines = [l for l in dtxt.splitlines() if marker in l]
            if not lens_lines:
                err(f"[一致性] {doc} 缺少 lens 说明行（{marker}）")
                continue
            declared_lenses = set(re.findall(r"`([A-Za-z0-9_-]+)`", lens_lines[0]))
            if declared_lenses != canonical_lenses:
                err(
                    f"[一致性] {doc} lens ID 与 judgment/lenses.yaml 不一致："
                    f"声明 {sorted(declared_lenses)}，规范 {sorted(canonical_lenses)}"
                )

        skill_txt = Path("core/SKILL.md").read_text(encoding="utf-8")
        m_gate = re.search(r"Step\s+(\d+)\b[^\n]*policies/compliance\.md", skill_txt)
        if not m_gate:
            err("[一致性] core/SKILL.md 未声明 policies/compliance.md 对应的 Step 编号")
        else:
            gate_step = m_gate.group(1)
            for p in ("policies/compliance.md", "policies/forbidden-words.txt"):
                ptxt = Path(p).read_text(encoding="utf-8")
                found_steps = re.findall(r"Step\s+(\d+)", ptxt)
                if not found_steps:
                    err(f"[一致性] {p} 未声明合规过闸 Step 编号")
                for s in found_steps:
                    if s != gate_step:
                        err(f"[一致性] {p} 引用 Step {s}，与 core/SKILL.md 的 Step {gate_step} 不一致")

        render_txt = Path("templates/_render.md").read_text(encoding="utf-8")
        actual_consumers: dict[str, set[str]] = {t: set() for t in templates}
        for wid, d in workflows.items():
            tpl = d.get("render")
            if tpl in actual_consumers:
                actual_consumers[tpl].add(wid)
        declared_consumers: dict[str, set[str]] = {}
        for line in render_txt.splitlines():
            m_row = re.match(r"^\|\s*`([a-z0-9_]+)\.md`\s*\|[^|]+\|([^|]+)\|", line)
            if not m_row:
                continue
            tpl_name, consumers_col = m_row.group(1), m_row.group(2)
            tokens = re.findall(r"`([a-z0-9-]+/[a-z0-9_*]+)`", consumers_col)
            wildcards = [t for t in tokens if "*" in t]
            if wildcards:
                err(f"[一致性] templates/_render.md 中 {tpl_name}.md 不应使用模糊通配消费方: {wildcards}")
            declared_consumers[tpl_name] = set(tokens)
        for tpl_name in sorted(templates):
            if tpl_name not in declared_consumers:
                err(f"[一致性] templates/_render.md 缺少模板 {tpl_name}.md 的索引行")
            elif declared_consumers[tpl_name] != actual_consumers[tpl_name]:
                missing = sorted(actual_consumers[tpl_name] - declared_consumers[tpl_name])
                extra = sorted(declared_consumers[tpl_name] - actual_consumers[tpl_name])
                err(
                    f"[一致性] templates/_render.md 中 {tpl_name}.md 消费方不一致："
                    f"遗漏 {missing}，多余 {extra}"
                )

        # ---------- 9 单一入口（平台无关） ----------
        root_skill = Path("SKILL.md")
        if not root_skill.exists():
            err("[入口] 缺少仓库根 SKILL.md（唯一 Skill 入口）")
        else:
            rtxt = root_skill.read_text(encoding="utf-8")
            if 'core/SKILL.md' not in rtxt:
                err("[入口] 根 SKILL.md 未指向 core/SKILL.md 逻辑源")
            if re.search(r'Agent Harness|平台无关|platform-agnostic', rtxt, re.I) is None:
                err("[入口] 根 SKILL.md 未声明平台无关/通用 Agent Harness")

        for skill_rel, fm_doc, require_arg_hint in (
            ("SKILL.md", root_fm, True),
            ("core/SKILL.md", core_fm, False),
        ):
            if not isinstance(fm_doc, dict):
                continue
            extra_keys = sorted(set(fm_doc.keys()) - AGENTSKILLS_ALLOWED_TOP_KEYS)
            if extra_keys:
                err(f"[入口] {skill_rel} frontmatter 含非 agentskills.io 规范顶层字段: {extra_keys}")
            if fm_doc.get("name") != "famas":
                err(f"[入口] {skill_rel} frontmatter name 必须为 famas")
            desc_val = fm_doc.get("description")
            if not isinstance(desc_val, str) or not desc_val.strip() or len(desc_val) > 1024:
                err(f"[入口] {skill_rel} frontmatter description 缺失或超出 1024 字符限制")
            lic_val = fm_doc.get("license")
            if not isinstance(lic_val, str) or lic_val.strip() != "MIT":
                err(f"[入口] {skill_rel} frontmatter 缺少标准字段 license: MIT")
            compat_val = fm_doc.get("compatibility")
            if not isinstance(compat_val, str) or not compat_val.strip() or len(compat_val) > 500:
                err(f"[入口] {skill_rel} frontmatter compatibility 缺失或超出 500 字符限制")
            meta_val = fm_doc.get("metadata")
            if not isinstance(meta_val, dict):
                err(f"[入口] {skill_rel} frontmatter 缺少标准 metadata 映射")
            else:
                for mk, mv in meta_val.items():
                    if not isinstance(mk, str) or not isinstance(mv, str):
                        err(f"[入口] {skill_rel} frontmatter metadata.{mk} 必须为字符串键值")
                if not str(meta_val.get("version") or "").strip():
                    err(f"[入口] {skill_rel} frontmatter metadata.version 缺失")
                if require_arg_hint:
                    if not str(meta_val.get("argument_hint") or "").strip():
                        err(f"[入口] {skill_rel} frontmatter metadata.argument_hint 缺失")
                    if not str(meta_val.get("repository") or "").strip():
                        err(f"[入口] {skill_rel} frontmatter metadata.repository 缺失")

        plugin_json_path = Path(".claude-plugin/plugin.json")
        if not plugin_json_path.exists():
            err("[入口] 缺少插件清单 .claude-plugin/plugin.json")
        else:
            plugin_cfg = parsed.get(".claude-plugin/plugin.json")
            if isinstance(plugin_cfg, dict):
                if plugin_cfg.get("name") != "famas":
                    err("[入口] .claude-plugin/plugin.json name 必须为 famas")
                if plugin_cfg.get("license") != "MIT":
                    err("[入口] .claude-plugin/plugin.json license 必须为 MIT")
                if not str(plugin_cfg.get("description") or "").strip():
                    err("[入口] .claude-plugin/plugin.json 缺少 description")
                if not str(plugin_cfg.get("repository") or "").strip():
                    err("[入口] .claude-plugin/plugin.json 缺少 repository")
                if plugin_cfg.get("skills") not in {"./", ".", "./SKILL.md", "SKILL.md"}:
                    err("[入口] .claude-plugin/plugin.json skills 必须指向仓库根入口 ./")

        marketplace_json_path = Path(".claude-plugin/marketplace.json")
        if not marketplace_json_path.exists():
            err("[入口] 缺少插件市场清单 .claude-plugin/marketplace.json")
        else:
            marketplace_cfg = parsed.get(".claude-plugin/marketplace.json")
            if isinstance(marketplace_cfg, dict):
                mp_plugins = marketplace_cfg.get("plugins") if isinstance(marketplace_cfg.get("plugins"), list) else []
                famas_entry = next(
                    (pl for pl in mp_plugins if isinstance(pl, dict) and pl.get("name") == "famas"),
                    None,
                )
                if famas_entry is None:
                    err("[入口] .claude-plugin/marketplace.json plugins 缺少 famas 入口")
                else:
                    if famas_entry.get("license") != "MIT":
                        err("[入口] .claude-plugin/marketplace.json famas 插件 license 必须为 MIT")
                    if famas_entry.get("source") not in {"./", "."}:
                        err("[入口] .claude-plugin/marketplace.json famas 插件 source 必须为 ./")
                    mp_skills = famas_entry.get("skills")
                    if not isinstance(mp_skills, list) or not any(s in {"./", ".", "./SKILL.md"} for s in mp_skills):
                        err("[入口] .claude-plugin/marketplace.json famas 插件 skills 必须包含根入口 ./")

        for dead in (".trae", ".claude", ".agents"):
            if Path(dead).exists():
                err(f"[入口] 平台目录 {dead} 不应存在（已收窄为单一入口）")
        for doc in ("README.md", "README.en.md"):
            dtxt = Path(doc).read_text(encoding="utf-8")
            if "`SKILL.md`" not in dtxt:
                err(f"[入口] {doc} 未写明唯一入口 SKILL.md")
            harnesses = (
                ["ZCode", "WorkBuddy", "千问办公", "Claude Code", "Codex CLI", "TRAE"]
                if doc == "README.md"
                else ["ZCode", "WorkBuddy", "Qwen Office", "Claude Code", "Codex CLI", "TRAE"]
            )
            for harness in harnesses:
                if harness not in dtxt:
                    err(f"[入口] {doc} 未声明兼容 {harness}")

        # ---------- 10 入门文档与配置同步防漂移 ----------
        def iter_non_comment_strings(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if isinstance(k, str) and k.startswith("_"):
                        continue
                    yield from iter_non_comment_strings(v)
            elif isinstance(node, list):
                for v in node:
                    yield from iter_non_comment_strings(v)
            elif isinstance(node, str):
                yield node


        provider_ids: set[str] = set()
        for p in sorted(glob.glob("data/providers/*.yaml")):
            d = parsed.get(rel(p)) or {}
            pid = d.get("id") if isinstance(d, dict) and d.get("id") else Path(p).stem
            provider_ids.add(pid)

        mcp_cfg = parsed.get("mcp.json")
        if not isinstance(mcp_cfg, dict):
            err("[同步] 缺少或无法解析仓库根 mcp.json")
        else:
            mcp_servers = mcp_cfg.get("mcpServers") if isinstance(mcp_cfg.get("mcpServers"), dict) else {}
            optional_providers = (
                mcp_cfg.get("_optional_providers")
                if isinstance(mcp_cfg.get("_optional_providers"), list)
                else []
            )
            mcp_referenced = set(mcp_servers.keys()) | {
                item for item in optional_providers if isinstance(item, str)
            }
            for pid in sorted(provider_ids - mcp_referenced):
                err(f"[同步] data/providers/{pid}.yaml 未在 mcp.json（mcpServers 或 _optional_providers）中引用")
            for pid in sorted(mcp_referenced - provider_ids):
                err(f"[同步] mcp.json 引用了未在 data/providers/ 定义的 provider: {pid}")

            for pid, server_cfg in mcp_servers.items():
                expected_var = f"FAMAS_{pid.upper().replace('-', '_')}_TOKEN"
                for text_val in iter_non_comment_strings(server_cfg):
                    for placeholder in re.findall(r"\$\{([^}]+)\}", text_val):
                        if placeholder != expected_var:
                            err(
                                f"[同步] mcp.json 中 {pid} 的凭据占位符 ${{{placeholder}}} "
                                f"不符合规范 ${{{expected_var}}}"
                            )

        setup_path = Path("SETUP.md")
        if not setup_path.exists():
            err("[同步] 缺少仓库根 SETUP.md")
        else:
            setup_txt = setup_path.read_text(encoding="utf-8")
            for harness in ("ZCode", "WorkBuddy", "千问办公", "Claude Code", "Codex CLI", "TRAE"):
                if harness not in setup_txt:
                    err(f"[同步] SETUP.md 未列出支持的 Agent Harness: {harness}")

        req_path = Path("requirements.txt")
        if not req_path.exists():
            err("[同步] 缺少仓库根 requirements.txt")
        else:
            req_txt = req_path.read_text(encoding="utf-8")
            if re.search(r"^\s*pyyaml(?:\b|[=<>!~])", req_txt, re.I | re.M) is None:
                err("[同步] requirements.txt 未声明 PyYAML 依赖")

        for doc in ("SETUP.md", "README.md", "README.en.md"):
            doc_path = Path(doc)
            if doc_path.exists():
                dtxt = doc_path.read_text(encoding="utf-8")
                if re.search(r"pyyaml", dtxt, re.I) is None:
                    err(f"[同步] {doc} 未提及 PyYAML 依赖")

        # ---------- 汇总 ----------
        non_dot_files = [p for p in glob.glob("**/*", recursive=True) if os.path.isfile(p)]
        print(f"FAMAS v2.0 校验 | 非隐藏文件 {len(non_dot_files)}（不含 .gitignore 等 dotfiles） "
              f"| YAML {len(yamls)} | JSON {len(jsons)} | 工作流 {len(workflows)} "
              f"| 能力 {len(cap_ids)} | 语义字段 {len(fields_def)} | 契约块 {len(blocks)} "
              f"| 模板 {len(templates)} | provider {len(glob.glob('data/providers/*.yaml'))}")
        print(f"{actual_check_groups} 组检查完成 | 错误 {len(errors)} | 警告 {len(warnings)} | "
              f"禁止词 {len(words)} 条（越界样例命中 {len(hits_bad)}）")
        for e in errors:
            print("  ERROR  ", e)
        for w in warnings:
            print("  WARN   ", w)
        if errors:
            print("结论：未通过")
            return 1
        if strict and warnings:
            print("结论：--strict 模式下警告视为失败")
            return 2
        print("结论：通过")
        return 0
    finally:
        os.chdir(prev_cwd)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FAMAS v2.0 一致性校验器")
    ap.add_argument("--strict", action="store_true", help="警告也视为失败")
    ap.add_argument("--root", default=None, help="FAMAS 仓库根目录（默认自动从当前目录或脚本路径定位）")
    args = ap.parse_args(argv)

    try:
        import yaml
    except ImportError:
        print("缺少依赖 PyYAML，请先执行: pip install -e .（或 pip install pyyaml / pip install -r requirements.txt）")
        return 2

    root = resolve_repo_root(args.root)
    return run_validation(root=root, strict=args.strict, yaml=yaml)


if __name__ == "__main__":
    sys.exit(main())
