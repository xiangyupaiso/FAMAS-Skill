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

覆盖 11 组检查：
  1 语法        所有 YAML / JSON 可解析
  2 引用        能力注册 → 契约块 / 语义字段（含 optional_requires 与孤立字段检查）/ 能力文件；provider coverage；veto-rules 契约路径
  3 模板        Jinja {% for %}/{% if %} 作用域与循环变量 item_fields 校验、完整点路径、按渲染工作流校验 inputs 与契约块覆盖
  4 编排        include 展开（含 synthesis / devils_advocate 抑制）、嵌套 loop/conditional 递归、环检测、判断层顺序、render 存在
  5 覆盖        能力所需语义字段的 provider 覆盖（assumption-driven 允许豁免）
  6 文档        全仓 markdown 相对链接、中英文免责声明、动态版本号与 README 数量一致性
  7 合规闸      禁止词表能拦截越界样例且不误杀合规样例
  8 一致性补强  工作流版本、provider 与 mcp.json 占位符自洽、规则锚点、输出闸实跑（含自检）、动态 field_probe 统计、跨层路由/判断/触发校验
  9 单一入口    根 SKILL.md 存在且平台无关、三平台目录已删、双语 README 声明兼容
 10 同步防漂移  data/providers/*.yaml 与 mcp.json 对齐、token 占位符规范、SETUP.md 宿主列表、PyYAML 依赖说明
 11 路由与绑定  core/router.md 同步、能力必填入参满足、变量路径与 $runtime 合法性、include 展开去重、监控规则字段覆盖

退出码：0 = 通过；1 = 有错误；2 = --strict 且有警告。
本脚本只做结构验证，不取任何行情数据、不产出任何数值结论。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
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
        vocab_def = sem.get("capability_vocabulary") if isinstance(sem, dict) else None
        if not isinstance(vocab_def, dict) or not vocab_def:
            err("[引用] data/semantic-fields.yaml 缺少非空的 capability_vocabulary 受控词表")
            vocab_def = {}
        else:
            for hname, hmeta in vocab_def.items():
                if not isinstance(hmeta, dict) or not str(hmeta.get("desc", "")).strip():
                    err(f"[引用] capability_vocabulary.{hname} 缺少有效的 desc 说明")
        local_only_hints = {
            h for h, meta in vocab_def.items()
            if isinstance(meta, dict) and meta.get("local_only") is True
        }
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

        for fname, fmeta in fields_def.items():
            if not isinstance(fmeta, dict):
                continue
            ph = fmeta.get("provider_hints")
            if not isinstance(ph, list) or not ph:
                err(f"[引用] 语义字段 {fname} 缺少非空 provider_hints")
                continue
            for h in ph:
                if h not in vocab_def:
                    err(f"[引用] 语义字段 {fname} 的 provider_hints 包含未登记词 {h}")

        for p in sorted(glob.glob("data/providers/*.yaml")):
            d = parsed.get(rel(p)) or {}
            for f in d.get("coverage", []):
                if f not in fields_def:
                    err(f"[引用] provider {rel(p)} 覆盖未定义字段 {f}")
            ch = d.get("capability_hints")
            if not isinstance(ch, list) or not ch:
                err(f"[引用] provider {rel(p)} 缺少非空 capability_hints")
            else:
                for h in ch:
                    if h not in vocab_def:
                        err(f"[引用] provider {rel(p)} 的 capability_hints 包含未登记词 {h}")
                    elif h in local_only_hints:
                        err(f"[引用] provider {rel(p)} 的 capability_hints 不应声明仅本地提示词 {h}")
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

        # ---------- 3 模板占位符与合规（结构化解析：契约块 / envelope.inputs / 循环 item_fields / 合规守卫） ----------
        template_info: dict[str, dict] = {}
        TOKEN_RE = re.compile(r"(\{%.*?%\}|\{\{.*?\}\})", re.S)
        IDENT_PATH_RE = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*$")
        DOTTED_IN_EXPR_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)+")


        def check_template_guards(path_rel: str, txt: str) -> None:
            """检查评级/适配度模板是否无条件渲染 confidence_cap 且受一票否决与 confidence_cap 抑制守卫保护。"""
            has_rating_or_adapt = bool(re.search(r"\bsynthesis\.(?:star_rating|adaptability)\b", txt))
            if not has_rating_or_adapt:
                return

            guard_stack: list[tuple[str, bool]] = []  # (condition, in_else_branch)
            has_unconditional_cap = False
            for tok in TOKEN_RE.findall(txt):
                if tok.startswith("{%"):
                    inner = tok[2:-2].strip()
                    if inner.startswith("if "):
                        guard_stack.append((inner[3:].strip(), False))
                    elif inner.startswith("elif "):
                        if guard_stack:
                            guard_stack[-1] = (inner[5:].strip(), False)
                    elif inner == "else":
                        if guard_stack:
                            guard_stack[-1] = (guard_stack[-1][0], True)
                    elif inner == "endif":
                        if guard_stack:
                            guard_stack.pop()
                elif not guard_stack and re.search(r"\{\{\s*counter_evidence\.confidence_cap\b", tok):
                    has_unconditional_cap = True
                if re.search(r"\bsynthesis\.(?:star_rating|adaptability)\b", tok):
                    active_conds = [cond for cond, in_else in guard_stack if not in_else]
                    has_veto_guard = any("synthesis.veto_checks.triggered" in c for c in active_conds)
                    has_cap_guard = any(
                        "counter_evidence.confidence_cap" in c and "weak" in c and "invalid" in c
                        for c in active_conds
                    )
                    if not has_veto_guard:
                        err(f"[模板] {path_rel}: {tok.strip()} 缺少 synthesis.veto_checks.triggered 抑制守卫")
                    if not has_cap_guard:
                        err(f"[模板] {path_rel}: {tok.strip()} 缺少 counter_evidence.confidence_cap (weak/invalid) 抑制守卫")

            if not has_unconditional_cap:
                err(f"[模板] {path_rel}: 含评级/适配度段落但未无条件渲染 counter_evidence.confidence_cap")


        for p in sorted(glob.glob("templates/*.md")):
            if p.endswith("_render.md"):
                continue
            tpl_name = Path(p).stem
            txt = Path(p).read_text(encoding="utf-8")
            has_provenance = False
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
                        has_provenance = True
                        target = expr[len("provenance("):-1].strip()
                    if IDENT_PATH_RE.match(target):
                        validate_path(target, expr)

            if if_stack:
                err(f"[模板] {rel(p)}: 存在未闭合的 if 标签")
            if for_stack:
                err(f"[模板] {rel(p)}: 存在未闭合的 for 标签")

            static_txt = TOKEN_RE.sub("", txt)
            tpl_hits = [w for w in words if w in static_txt]
            if tpl_hits:
                err(f"[模板] {rel(p)}: 静态文本命中禁止词 {tpl_hits}")
            needs_provenance = any(
                blocks[b].get("provenance_required") or (b == "synthesis" and f == "evidence_refs")
                for b, f in referenced_block_fields
            )
            if needs_provenance and not has_provenance:
                err(f"[模板] {rel(p)}: 含需溯源指标/证据字段但缺少 provenance() 调用")
            check_template_guards(rel(p), txt)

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
        local_only_fields = {
            f for f, meta in fields_def.items()
            if isinstance(meta, dict)
            and isinstance(meta.get("provider_hints"), list)
            and meta.get("provider_hints")
            and all(h in local_only_hints for h in meta["provider_hints"])
        }
        for f in sorted(needed - covered - assumption_driven - user_input - local_only_fields):
            err(f"[覆盖] 语义字段 {f} 无任何 provider 声明覆盖，且未标 assumption-driven / user-input / local_only")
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

        all_provider_cap_hints: set[str] = set()
        provider_ids: set[str] = set()
        provider_priorities: dict[int, list[str]] = {}
        for p in provider_files:
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            pid = d.get("id")
            if not pid:
                err(f"[一致性] provider {rel(p)} 缺少 id")
            else:
                provider_ids.add(str(pid))
            prio = d.get("priority")
            if isinstance(prio, bool) or not isinstance(prio, int):
                err(f"[一致性] provider {rel(p)} 的 priority 必须为整数，当前为 {prio!r}")
            else:
                provider_priorities.setdefault(prio, []).append(f"{pid or Path(p).stem} ({rel(p)})")
            cov_list = d.get("coverage", []) or []
            cov_set = set(cov_list)
            gaps_set = set(d.get("known_gaps", []) or [])
            ch_list = d.get("capability_hints", []) or []
            ch_set = set(ch_list)
            all_provider_cap_hints |= ch_set
            overlap = cov_set & gaps_set
            if overlap:
                err(f"[一致性] provider {rel(p)} 的 coverage 与 known_gaps 冲突: {sorted(overlap)}")
            for k, v in (d.get("trust_by_source_type") or {}).items():
                if v not in {"L1", "L2", "L3", "L4"}:
                    err(f"[一致性] provider {rel(p)} 的 trust_by_source_type.{k} 非法等级 {v}")
            for f in d.get("known_gaps", []) or []:
                if f not in fields_def:
                    err(f"[一致性] provider {rel(p)} 的 known_gaps 含未定义字段 {f}")
            for f in cov_list:
                if f not in fields_def or not isinstance(fields_def[f], dict):
                    continue
                fh_set = set(fields_def[f].get("provider_hints") or [])
                if fh_set and not (ch_set & fh_set):
                    err(f"[一致性] provider {rel(p)} 覆盖字段 {f} 与 capability_hints 交集为空（字段需要 {sorted(fh_set)}）")
            for h in ch_list:
                if h not in vocab_def:
                    continue
                matched = [
                    f for f in cov_list
                    if f in fields_def and isinstance(fields_def[f], dict)
                    and h in (fields_def[f].get("provider_hints") or [])
                ]
                if not matched:
                    err(f"[一致性] provider {rel(p)} 的 capability_hints 含悬空提示 {h}（未命中任何已覆盖字段）")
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

        all_field_hints = {
            h for meta in fields_def.values()
            if isinstance(meta, dict)
            for h in (meta.get("provider_hints") or [])
        }
        for h in sorted(all_field_hints - all_provider_cap_hints - local_only_hints):
            err(f"[一致性] 语义字段提示词 {h} 未被任何 provider 声明且未标 local_only")
        for h in sorted(set(vocab_def) - all_field_hints):
            warn(f"[一致性] capability_vocabulary 中的提示词 {h} 未被任何语义字段引用")
        for prio, items in sorted(provider_priorities.items()):
            if len(items) > 1:
                err(f"[一致性] provider priority 冲突 ({prio}): {', '.join(items)}")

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
            "capabilities/synthesis.md": ["judgment/veto-rules.yaml"],
            "workflows/core/a_single_fund.yaml": ["judgment/veto-rules.yaml"],
            "contracts/famas.contract.json": ["六类反证模式"],
            "core/capability-registry.yaml": ["六类模式"],
            "judgment/devils-advocate.md": ["六类模式检查清单", "⑥ 来源身份", "六类均无实质发现"],
            "judgment/framework.md": ["六类反证均无实质发现"],
            "judgment/README.md": ["六类反证检查清单"],
            "workflows/judgment/thesis_challenge.yaml": ["check_all_modes: true", "六类反证", "来源身份"],
            "data/gateway.md": ["implausible_value", "指标级权限差异", "文档身份误召回", "已实测源优先"],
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

        # 8.1 否决项数量与 ID 唯一性（路径校验已由第 2 组覆盖）
        veto_doc_check = parsed.get("judgment/veto-rules.yaml") or {}
        vetoes_check = veto_doc_check.get("vetoes", []) if isinstance(veto_doc_check, dict) else []
        if not isinstance(vetoes_check, list) or len(vetoes_check) < 9:
            err(f"[一致性] judgment/veto-rules.yaml 否决项数量不足（期望 >=9，实际 {len(vetoes_check) if isinstance(vetoes_check, list) else 0}）")
        else:
            seen_veto_ids: set[str] = set()
            for v in vetoes_check:
                if not isinstance(v, dict):
                    err("[一致性] judgment/veto-rules.yaml 存在非字典否决项")
                    continue
                vid = v.get("id", "<missing>")
                if vid in seen_veto_ids:
                    err(f"[一致性] judgment/veto-rules.yaml 存在重复否决项 id: {vid}")
                seen_veto_ids.add(vid)

        # 8.2 decision-log.schema.json draft-07 合规、必填字段与 records.items 契约对齐
        DRAFT07_KEYWORDS = {
            "$schema", "$id", "$ref", "$comment", "title", "description", "default",
            "readOnly", "writeOnly", "examples", "type", "enum", "const",
            "multipleOf", "maximum", "exclusiveMaximum", "minimum", "exclusiveMinimum",
            "maxLength", "minLength", "pattern", "items", "additionalItems",
            "maxItems", "minItems", "uniqueItems", "contains", "maxProperties",
            "minProperties", "required", "properties", "patternProperties",
            "additionalProperties", "dependencies", "propertyNames", "if", "then",
            "else", "allOf", "anyOf", "oneOf", "not", "format", "contentMediaType",
            "contentEncoding", "definitions",
        }

        dl_schema_obj = parsed.get("judgment/decision-log.schema.json")
        dl_block = blocks.get("decision_log") if isinstance(blocks, dict) else None
        if not isinstance(dl_schema_obj, dict):
            err("[一致性] judgment/decision-log.schema.json 解析失败或非对象")
        else:
            if dl_schema_obj.get("$schema") != "http://json-schema.org/draft-07/schema#":
                err(f"[一致性] decision-log.schema.json 的 $schema 不是 draft-07: {dl_schema_obj.get('$schema')}")

            schema_defs = dl_schema_obj.get("definitions") if isinstance(dl_schema_obj.get("definitions"), dict) else {}

            def check_draft07(node: object, path: str) -> None:
                if not isinstance(node, dict):
                    return
                for k, v in node.items():
                    if k not in DRAFT07_KEYWORDS:
                        err(f"[一致性] decision-log.schema.json 含非 JSON Schema draft-07 关键字 {path}.{k}")
                        continue
                    if k == "$ref":
                        if not isinstance(v, str) or not v.startswith("#/definitions/"):
                            err(f"[一致性] decision-log.schema.json 的 $ref 格式非法: {v}")
                        else:
                            ref_name = v[len("#/definitions/"):]
                            if ref_name not in schema_defs:
                                err(f"[一致性] decision-log.schema.json 的 $ref 目标不存在: {v}")
                    elif k in ("properties", "definitions", "patternProperties") and isinstance(v, dict):
                        for subk, subv in v.items():
                            check_draft07(subv, f"{path}.{k}.{subk}")
                    elif k == "dependencies" and isinstance(v, dict):
                        for subk, subv in v.items():
                            if isinstance(subv, dict):
                                check_draft07(subv, f"{path}.{k}.{subk}")
                    elif k in ("items", "additionalItems", "additionalProperties", "contains",
                               "propertyNames", "if", "then", "else", "not"):
                        if isinstance(v, dict):
                            check_draft07(v, f"{path}.{k}")
                        elif isinstance(v, list):
                            for idx, item in enumerate(v):
                                check_draft07(item, f"{path}.{k}[{idx}]")
                    elif k in ("allOf", "anyOf", "oneOf") and isinstance(v, list):
                        for idx, item in enumerate(v):
                            check_draft07(item, f"{path}.{k}[{idx}]")

            check_draft07(dl_schema_obj, "$")

            dl_props = dl_schema_obj.get("properties") if isinstance(dl_schema_obj.get("properties"), dict) else {}
            dl_req = set(dl_schema_obj.get("required") or [])
            must_require = {
                "log_id", "workflow_id", "as_of", "hypothesis",
                "evidence_refs", "counter_evidence_ref", "confidence_cap",
                "conclusion", "invalidation_conditions", "review_due",
            }
            missing_req = sorted(must_require - dl_req)
            if missing_req:
                err(f"[一致性] decision-log.schema.json 的 required 缺少必填字段: {missing_req}")
            undef_req = sorted(dl_req - set(dl_props))
            if undef_req:
                err(f"[一致性] decision-log.schema.json 的 required 含未定义字段: {undef_req}")

            if isinstance(dl_block, dict):
                rec_schema = (dl_props.get("records") or {}).get("items") if isinstance(dl_props.get("records"), dict) else None
                if isinstance(rec_schema, dict) and "$ref" in rec_schema:
                    ref_target = rec_schema["$ref"]
                    if isinstance(ref_target, str) and ref_target.startswith("#/definitions/"):
                        rec_schema = schema_defs.get(ref_target[len("#/definitions/"):])
                schema_rec_fields = set((rec_schema.get("properties") or {}).keys()) if isinstance(rec_schema, dict) else set()
                contract_rec_fields = set((dl_block.get("item_fields") or {}).get("records", []))
                if not schema_rec_fields:
                    err("[一致性] decision-log.schema.json 未定义 records.items 字段结构")
                elif contract_rec_fields != schema_rec_fields:
                    only_c = sorted(contract_rec_fields - schema_rec_fields)
                    only_s = sorted(schema_rec_fields - contract_rec_fields)
                    err(f"[一致性] decision_log.records 明细字段在契约与 schema 间不一致: 仅契约 {only_c} / 仅 schema {only_s}")

        # 8.3 反漂移扫描：禁止废弃嵌套路径 cost_model.scale_assessment 与能力文档/工作流硬编码否决阈值
        forbidden_scale_ref = "cost_model." + "scale_assessment"
        hardcoded_veto_re = re.compile(r"(?:[<>≤≥]\s*(?:2|100)\s*亿|(?:默认\s*)?1(?:\.0)?\s*σ)")

        for ext in ("**/*.md", "**/*.yaml", "**/*.json"):
            for p in sorted(glob.glob(ext, recursive=True)):
                rp = rel(p)
                if rp.startswith("runs/") or rp.startswith(".git/"):
                    continue
                if forbidden_scale_ref in Path(p).read_text(encoding="utf-8"):
                    err(f"[一致性] {rp} 仍引用了不存在的嵌套路径 {forbidden_scale_ref}")

        for p in sorted(glob.glob("capabilities/*.md")):
            rp = rel(p)
            m_thr = hardcoded_veto_re.search(Path(p).read_text(encoding="utf-8"))
            if m_thr:
                err(f"[一致性] {rp} 硬编码了否决项数值阈值 ({m_thr.group(0)})，应统一指向 judgment/veto-rules.yaml")

        a_single = workflows.get("core/a_single_fund") or {}
        a_defaults = a_single.get("defaults") or {}
        for bad_k in ("style_drift_sigma", "capacity_threshold_yi", "liquidation_line_yi"):
            if bad_k in a_defaults:
                err(f"[一致性] workflows/core/a_single_fund.yaml 的 defaults 不应硬编码否决项阈值 {bad_k}，应指向 judgment/veto-rules.yaml")

        gate = Path("tools/check_report.py")
        if not gate.exists():
            err("[一致性] 缺少输出闸 tools/check_report.py")
        else:
            proc = subprocess.run(
                [sys.executable, str(gate), "--strict"],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
                summary = " | ".join(detail[-5:]) if detail else f"exit {proc.returncode}"
                err(f"[一致性] 输出闸 tools/check_report.py --strict 执行失败 (exit {proc.returncode}): {summary}")

        probe_tpl = Path("templates/field_probe.md")
        if not probe_tpl.exists():
            err("[一致性] 缺少标准探针模板 templates/field_probe.md")
        else:
            ttxt = probe_tpl.read_text(encoding="utf-8")
            tpl_fields = re.findall(r"^\|\s*`([a-z_]+)`\s*\|", ttxt, re.M)
            tpl_counts = Counter(tpl_fields)
            tpl_dups = sorted(f for f, c in tpl_counts.items() if c > 1)
            if tpl_dups:
                err(f"[一致性] templates/field_probe.md 存在重复语义字段: {tpl_dups}")
            tpl_missing = sorted(set(fields_def) - set(tpl_fields))
            if tpl_missing:
                err(f"[一致性] templates/field_probe.md 遗漏语义字段: {tpl_missing}")
            tpl_unknown = sorted(set(tpl_fields) - set(fields_def))
            if tpl_unknown:
                err(f"[一致性] templates/field_probe.md 含未定义语义字段: {tpl_unknown}")
            for anchor in ("trust_by_source_type", "source_conflicts", "**统计**：OK"):
                if anchor not in ttxt:
                    err(f"[一致性] templates/field_probe.md 缺少必备区块/锚点: {anchor}")

        probe_providers: dict[str, list[tuple[str, dict]]] = {}
        for p in provider_files:
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            m_probe = re.search(r"(runs/[^\s）)\"']+/field_probe[^/\s）)\"']*\.md)", str(d.get("facts_source", "")))
            if m_probe:
                probe_providers.setdefault(m_probe.group(1), []).append((rel(p), d))

        probe_files = sorted(
            set(probe_providers.keys())
            | {rel(p) for p in glob.glob("runs/*/field_probe*.md")}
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
            row_fields = [f for f, _ in rows]
            dup_fields = sorted(f for f, c in Counter(row_fields).items() if c > 1)
            if dup_fields:
                err(f"[一致性] {probe_rel} 覆盖表存在重复字段: {dup_fields}")
            unknown_fields = sorted(set(row_fields) - set(fields_def))
            if unknown_fields:
                err(f"[一致性] {probe_rel} 覆盖表含未定义字段: {unknown_fields}")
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
            wf_categories = {"core", "lifecycle", "events", "research", "data-quality", "judgment"}
            prose_wids = {
                m for m in re.findall(r"`([a-z0-9_-]+/[a-z0-9_-]+)`", router_txt)
                if not m.endswith((".md", ".yaml", ".yml", ".json", ".txt", ".py"))
                and m.split("/")[0] in wf_categories
            }
            for wid in sorted(prose_wids - set(workflows)):
                err(f"[一致性] core/router.md 正文引用了不存在的工作流: {wid}")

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

        # 跨层校验：judgment/lenses.yaml typical_workflows -> workflows
        lenses_wf_doc = parsed.get("judgment/lenses.yaml") or {}
        if isinstance(lenses_wf_doc, dict):
            for lid, ldata in (lenses_wf_doc.get("lenses") or {}).items():
                if not isinstance(ldata, dict):
                    continue
                for wid in ldata.get("typical_workflows", []):
                    if wid not in workflows:
                        err(f"[一致性] judgment/lenses.yaml 中 lens '{lid}' 引用了不存在的工作流: {wid}")

        # 跨层校验：triggers/rules.yaml -> data/semantic-fields.yaml
        triggers_doc = parsed.get("triggers/rules.yaml") or {}
        if isinstance(triggers_doc, dict):
            for r in triggers_doc.get("rules", []):
                if not isinstance(r, dict):
                    continue
                rid = r.get("id", "<unknown>")
                for f in r.get("fields", []):
                    if f not in fields_def:
                        err(f"[一致性] triggers/rules.yaml 规则 {rid} 引用了未定义语义字段: {f}")

        # 跨层校验：mcp.json 占位符安全检查（禁止字面 URL / 真实凭据）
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


        if isinstance(mcp_cfg, dict) and isinstance(mcp_cfg.get("mcpServers"), dict):
            for pid, cfg in mcp_cfg["mcpServers"].items():
                _check_mcp_placeholders(cfg, f"mcpServers.{pid}")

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

        # ---------- 11 路由与绑定 ----------
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import sync_router  # noqa: E402

        # 11.1 core/router.md 与 workflows/**/*.yaml 同步校验
        router_path = Path("core/router.md")
        if not router_path.exists():
            err("[路由] 缺少 core/router.md")
        else:
            router_txt = router_path.read_text(encoding="utf-8")
            try:
                expected_router = sync_router.sync_router_content(
                    router_txt, sync_router.load_workflows(root)
                )
                if router_txt != expected_router:
                    err("[路由] core/router.md 第二节路由表与 workflows/**/*.yaml 不同步（请运行 python tools/sync_router.py）")
            except ValueError as e:
                err(f"[路由] {e}")

        for wid, d in workflows.items():
            wf_inputs = d.get("inputs") or {}
            any_of = d.get("required_any_of")
            if any_of is not None:
                if not isinstance(any_of, list) or not any_of:
                    err(f"[路由] {wid} 的 required_any_of 必须为非空二维数组")
                else:
                    for grp in any_of:
                        if not isinstance(grp, list) or not grp:
                            err(f"[路由] {wid} 的 required_any_of 含非法分组: {grp}")
                            continue
                        for param in grp:
                            if param not in wf_inputs:
                                err(f"[路由] {wid} 的 required_any_of 引用了未声明参数: {param}")

        # 11.2 已登记 $runtime.* 键（从 core/orchestrator.md 解析）
        orch_txt = Path("core/orchestrator.md").read_text(encoding="utf-8")
        documented_runtime_keys = set(
            re.findall(r"^\|\s*`\$runtime\.([A-Za-z_][A-Za-z0-9_]*)`\s*\|", orch_txt, re.M)
        )
        if not documented_runtime_keys:
            err("[绑定] core/orchestrator.md 未登记任何 $runtime.* 上下文键")

        cap_map = {c["id"]: c for c in caps}
        CAP_DEFAULTS: dict[str, set[str]] = {
            "performance_metrics": {"lookback"},
            "cost_model": {"horizon"},
            "synthesis": {"lens"},
        }
        VAR_REF_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)")


        def extract_var_refs(obj) -> list[str]:
            refs: list[str] = []
            if isinstance(obj, str):
                refs.extend(VAR_REF_RE.findall(obj))
            elif isinstance(obj, dict):
                for v in obj.values():
                    refs.extend(extract_var_refs(v))
            elif isinstance(obj, list):
                for v in obj:
                    refs.extend(extract_var_refs(v))
            return refs


        def collect_step_outputs_from_workflow(wid: str, seen: tuple[str, ...] = ()) -> dict[str, str]:
            """Return mapping of step_ref (capability_id or loop.as) -> capability_id for an included workflow."""
            if wid in seen or wid not in workflows:
                return {}
            out: dict[str, str] = {}
            for st in workflows[wid].get("steps", []):
                if not isinstance(st, dict):
                    continue
                if "include" in st and isinstance(st["include"], dict):
                    target = st["include"].get("workflow")
                    if target:
                        out.update(collect_step_outputs_from_workflow(target, seen + (wid,)))
                if "use" in st and st["use"] not in {"synthesis", "devils_advocate"}:
                    out[st["use"]] = st["use"]
                if "parallel" in st and isinstance(st["parallel"], list):
                    for cid in st["parallel"]:
                        out[cid] = cid
                if "loop" in st and isinstance(st["loop"], dict):
                    cid = st["loop"].get("use")
                    if cid:
                        out[cid] = cid
                        if st["loop"].get("as"):
                            out[st["loop"]["as"]] = cid
                if "conditional" in st and isinstance(st["conditional"], dict):
                    cid = st["conditional"].get("use")
                    if cid:
                        out[cid] = cid
            return out


        def validate_var_ref(
            wid: str,
            ref: str,
            wf_inputs: dict,
            upstream_steps: dict[str, str],
        ) -> None:
            parts = ref.split(".")
            root = parts[0]
            if root == "inputs":
                if len(parts) < 2:
                    err(f"[绑定] {wid} 含不完整的 $inputs 引用: ${ref}")
                    return
                name = parts[1]
                if name not in wf_inputs:
                    err(f"[绑定] {wid} 引用了未声明的输入参数: ${ref}")
                    return
                if len(parts) > 2:
                    spec = wf_inputs.get(name)
                    itype = spec.get("type") if isinstance(spec, dict) else None
                    if itype != "object":
                        err(f"[绑定] {wid} 对非对象类型输入 ({itype}) 进行了非法点号解引用: ${ref}")
                    else:
                        props = spec.get("properties") if isinstance(spec, dict) else None
                        if not isinstance(props, dict) or parts[2] not in props:
                            err(f"[绑定] {wid} 对未声明子属性的对象输入进行了点号解引用: ${ref}")
            elif root == "steps":
                if len(parts) == 1:
                    return
                step_ref = parts[1]
                if step_ref not in upstream_steps:
                    err(f"[绑定] {wid} 引用了不存在或尚未执行的上游步骤: ${ref}")
                    return
                if len(parts) == 3:
                    cap_id = upstream_steps[step_ref]
                    cap = cap_map.get(cap_id, {})
                    valid_fields: set[str] = set()
                    for out_block in cap.get("outputs", []):
                        valid_fields |= set((blocks.get(out_block) or {}).get("fields", []))
                    if parts[2] not in valid_fields:
                        err(f"[绑定] {wid} 引用了契约块 {cap_id} 不存在的字段: ${ref}")
                elif len(parts) > 3:
                    err(f"[绑定] {wid} 对步骤输出字段进行了非法深层点号解引用: ${ref}")
            elif root == "runtime":
                if len(parts) != 2 or parts[1] not in documented_runtime_keys:
                    err(f"[绑定] {wid} 使用了未登记的 $runtime 变量: ${ref}")
            else:
                err(f"[绑定] {wid} 使用了未知变量命名空间: ${ref}")


        def check_cap_inputs(
            wid: str,
            cap_id: str,
            wf_inputs: dict,
            step_with: dict | None = None,
            implicit_keys: set[str] | None = None,
        ) -> None:
            cap = cap_map.get(cap_id)
            if not cap:
                return
            provided = set(wf_inputs.keys()) | CAP_DEFAULTS.get(cap_id, set())
            if isinstance(step_with, dict):
                provided |= set(step_with.keys())
            if implicit_keys:
                provided |= implicit_keys
            for req in cap.get("inputs", []):
                if req not in provided:
                    err(f"[绑定] {wid} 调用能力 {cap_id} 缺少必填入参: {req}")


        def expand_unconditional_uses(wid: str, stack: tuple[str, ...] = ()) -> list[str]:
            """Expand unconditional steps (excluding branch-guarded includes) to detect duplicate capabilities."""
            if wid in stack or wid not in workflows:
                return []
            out: list[str] = []
            for st in workflows[wid].get("steps", []):
                if not isinstance(st, dict):
                    continue
                if "include" in st and isinstance(st["include"], dict):
                    target = st["include"].get("workflow")
                    if target:
                        sub = expand_unconditional_uses(target, stack + (wid,))
                        out.extend(u for u in sub if u not in {"synthesis", "devils_advocate"})
                    continue
                if "use" in st and st["use"] != "noop":
                    out.append(st["use"])
                elif "parallel" in st and isinstance(st["parallel"], list):
                    out.extend(u for u in st["parallel"] if u != "noop")
                elif "loop" in st and isinstance(st["loop"], dict) and st["loop"].get("use"):
                    out.append(st["loop"]["use"])
                elif "conditional" in st and isinstance(st["conditional"], dict) and st["conditional"].get("use"):
                    out.append(st["conditional"]["use"])
            if stack:
                out = [u for u in out if u not in {"synthesis", "devils_advocate"}]
            return out


        # 11.3-11.5 逐工作流校验入参满足、变量路径、include 展开去重与触发规则字段覆盖
        for wid, d in workflows.items():
            wf_inputs = d.get("inputs") or {}
            upstream_steps: dict[str, str] = {}

            for st in d.get("steps", []):
                if not isinstance(st, dict):
                    continue

                # 校验本步骤中所有 $ 变量路径
                for ref in extract_var_refs(st):
                    validate_var_ref(wid, ref, wf_inputs, upstream_steps)

                if "include" in st and isinstance(st["include"], dict):
                    target = st["include"].get("workflow")
                    inc_with = st["include"].get("with") or {}
                    if target in workflows and isinstance(inc_with, dict):
                        target_inputs = workflows[target].get("inputs") or {}
                        for k in inc_with:
                            if k not in target_inputs:
                                err(f"[绑定] {wid} include {target} 传入了未声明参数: {k}")
                        upstream_steps.update(collect_step_outputs_from_workflow(target))

                if "use" in st:
                    cid = st["use"]
                    check_cap_inputs(wid, cid, wf_inputs, st.get("with"))
                    upstream_steps[cid] = cid

                if "parallel" in st and isinstance(st["parallel"], list):
                    for cid in st["parallel"]:
                        check_cap_inputs(wid, cid, wf_inputs)
                        upstream_steps[cid] = cid

                if "loop" in st and isinstance(st["loop"], dict):
                    cid = st["loop"].get("use")
                    if cid:
                        check_cap_inputs(
                            wid,
                            cid,
                            wf_inputs,
                            st["loop"].get("with"),
                            implicit_keys={"fund_code"},
                        )
                        upstream_steps[cid] = cid
                        if st["loop"].get("as"):
                            upstream_steps[st["loop"]["as"]] = cid

                if "conditional" in st and isinstance(st["conditional"], dict):
                    cid = st["conditional"].get("use")
                    if cid:
                        check_cap_inputs(wid, cid, wf_inputs, st["conditional"].get("with"))
                        upstream_steps[cid] = cid

                if "branch" in st and isinstance(st["branch"], dict):
                    for case in st["branch"].get("cases", []):
                        if not isinstance(case, dict):
                            continue
                        if "use" in case and case["use"] != "noop":
                            check_cap_inputs(wid, case["use"], wf_inputs, case.get("with"))
                        if "include" in case and isinstance(case["include"], dict):
                            target = case["include"].get("workflow")
                            inc_with = case["include"].get("with") or {}
                            if target in workflows and isinstance(inc_with, dict):
                                target_inputs = workflows[target].get("inputs") or {}
                                for k in inc_with:
                                    if k not in target_inputs:
                                        err(f"[绑定] {wid} branch include {target} 传入了未声明参数: {k}")
                    default_cap = st["branch"].get("default")
                    if default_cap not in (None, "noop"):
                        check_cap_inputs(wid, default_cap, wf_inputs)

            # include 展开后去重检查
            uncond_uses = expand_unconditional_uses(wid)
            dup_caps = [c for c, cnt in Counter(uncond_uses).items() if cnt > 1]
            for dup in sorted(dup_caps):
                err(f"[绑定] {wid} 展开 include 后重复执行能力: {dup}")

            # 监控工作流的 triggers/rules.yaml 字段覆盖检查
            sched = d.get("scheduler")
            if isinstance(sched, dict) and sched.get("rules_file"):
                rules_data = parsed.get(rel(sched["rules_file"])) or {}
                rule_fields = {
                    f
                    for rule in (rules_data.get("rules") or [])
                    if isinstance(rule, dict)
                    for f in (rule.get("fields") or [])
                }
                wf_covered_fields = {
                    f
                    for cid in uncond_uses
                    for f in (cap_map.get(cid) or {}).get("requires", [])
                }
                missing_rule_fields = sorted(rule_fields - wf_covered_fields)
                if missing_rule_fields:
                    err(f"[绑定] {wid} 未通过已登记能力覆盖 {sched['rules_file']} 所需字段: {missing_rule_fields}")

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
