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
  5 覆盖        能力所需语义字段的 provider 覆盖、可信度门控、未引用字段、提示词对齐
  6 文档        markdown 相对链接、固定免责声明、版本号一致性
  7 合规闸      禁止词表能拦截越界样例且不误杀合规样例
  8 一致性补强  工作流版本、provider 自洽与优先级、mcp.json 同步、探针对账、契约路径、规则锚点
  9 单一入口    根 SKILL.md 存在且平台无关、三平台目录已删、双语 README 声明兼容

退出码：0 = 通过；1 = 有错误；2 = --strict 且有警告。
本脚本只做结构验证，不取任何行情数据、不产出任何数值结论。
"""
from __future__ import annotations

import argparse
import ast
import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    import yaml
except ImportError:
    print("缺少依赖 PyYAML，请先执行: pip install pyyaml")
    sys.exit(2)

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
)

TRUST_ORDER: dict[str, int] = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}
EXEMPT_SOURCE_TYPES = {"assumption-driven", "user_input"}


def load(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f) if path.endswith(".json") else yaml.safe_load(f)


def rel(path: str) -> str:
    return path.replace("\\", "/")


def stricter_trust(*levels: str | None) -> str:
    """返回多个可信度等级中更严（数值更小、等级更高）的一个。"""
    valid = [lvl for lvl in levels if lvl in TRUST_ORDER]
    if not valid:
        return "L4"
    return min(valid, key=lambda lvl: TRUST_ORDER[lvl])


def provider_effective_trust(provider: dict, field_meta: dict | None) -> str:
    """按 trust_by_source_type（混合模式）或 trust（严格模式）计算 provider 对字段的有效可信度。"""
    base = provider.get("trust")
    tbst = provider.get("trust_by_source_type")
    if isinstance(tbst, dict) and tbst:
        source_type = field_meta.get("source_type") if isinstance(field_meta, dict) else None
        if source_type and source_type in tbst and tbst[source_type] in TRUST_ORDER:
            return tbst[source_type]
        candidates = [v for v in tbst.values() if v in TRUST_ORDER]
        if base in TRUST_ORDER:
            candidates.append(base)
        if candidates:
            return min(candidates, key=lambda lvl: TRUST_ORDER[lvl])
    return base if base in TRUST_ORDER else "L4"


def run_validation(root: Path = ROOT) -> tuple[list[str], list[str], dict[str, int]]:
    errors: list[str] = []
    warnings: list[str] = []

    def err(msg: str) -> None:
        errors.append(msg)

    def warn(msg: str) -> None:
        warnings.append(msg)

    old_cwd = os.getcwd()
    os.chdir(root)
    try:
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
        templates = {
            Path(p).stem for p in glob.glob("templates/*.md")
        } - {"_render"}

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

        providers_by_id: dict[str, dict] = {}
        provider_paths = sorted(glob.glob("data/providers/*.yaml"))
        for p in provider_paths:
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            pid = d.get("id")
            if not pid:
                err(f"[引用] provider {rel(p)} 缺少 id")
                pid = Path(p).stem
            providers_by_id[str(pid)] = d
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

        all_inputs = {k for d in workflows.values() for k in (d.get("inputs") or {})}

        # ---------- 3 模板占位符 ----------
        loopvars = {"f", "h", "r", "a", "x", "s", "i", "level"}
        envelope_allowed = envelope_props | all_inputs | {"inputs", "alerts"}
        for p in sorted(glob.glob("templates/*.md")):
            if p.endswith("_render.md"):
                continue
            txt = Path(p).read_text(encoding="utf-8")
            for raw in re.findall(r"\{\{\s*([^}]+?)\s*\}\}", txt):
                expr = raw.split("|")[0].strip()
                if expr == "fixed_disclaimer":
                    continue
                target = expr
                if expr.startswith("provenance("):
                    target = expr[len("provenance("):].rstrip(")")
                m = re.search(r"([A-Za-z_][A-Za-z_0-9]*)\.([A-Za-z_][A-Za-z_0-9]*)", target)
                if not m:
                    continue
                b, f = m.group(1), m.group(2)
                if b in loopvars:
                    continue
                if b == "envelope":
                    if f not in envelope_allowed:
                        err(f"[模板] {rel(p)}: envelope.{f} 未在契约或工作流 inputs 中定义")
                    continue
                if b not in blocks:
                    err(f"[模板] {rel(p)}: 未知契约块 {b} (表达式 {expr})")
                    continue
                if f not in blocks[b].get("fields", []):
                    err(f"[模板] {rel(p)}: {b}.{f} 不在契约字段清单")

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

        for wid, d in workflows.items():
            for t in includes(d.get("steps", [])):
                if t not in workflows:
                    err(f"[编排] {wid} include 目标不存在: {t}")
            if d.get("render") not in templates:
                err(f"[编排] {wid} 的 render 模板不存在: {d.get('render')}")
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

        # ---------- 5 字段覆盖、可信度门控与提示词对齐 ----------
        covered: set[str] = set()
        for pdata in providers_by_id.values():
            covered |= set(pdata.get("coverage", []))
        needed = {f for c in caps for f in c.get("requires", [])}
        assumption_driven = {
            f for f, meta in fields_def.items()
            if isinstance(meta, dict) and meta.get("source_type") == "assumption-driven"
        }
        user_input_fields = {
            f for f, meta in fields_def.items()
            if isinstance(meta, dict) and meta.get("source_type") == "user_input"
        }
        exempt_fields = assumption_driven | user_input_fields

        for f in sorted(needed - covered - exempt_fields):
            err(f"[覆盖] 语义字段 {f} 无任何 provider 声明覆盖，且未标 assumption-driven")
        for f in sorted(assumption_driven):
            cost_doc = Path("capabilities/cost_model.md")
            if not cost_doc.exists() or "assumptions" not in cost_doc.read_text(encoding="utf-8"):
                err(f"[覆盖] 假设驱动字段 {f} 缺少能力侧的 assumptions 处理说明")

        # 5a 可信度门控资格检查（L1 > L2 > L3 > L4）
        cap_trust_by_field: dict[str, list[str]] = defaultdict(list)
        for c in caps:
            ctrust = c.get("trust_min")
            for f in c.get("requires", []):
                if ctrust in TRUST_ORDER:
                    cap_trust_by_field[f].append(ctrust)

        for f in sorted(fields_def):
            if f in exempt_fields:
                continue
            meta = fields_def.get(f) or {}
            if not isinstance(meta, dict):
                continue
            eff_min = stricter_trust(meta.get("trust_min"), *cap_trust_by_field.get(f, []))
            covering = [
                (pid, pdata)
                for pid, pdata in sorted(providers_by_id.items())
                if f in (pdata.get("coverage") or [])
            ]
            eligible: list[str] = []
            for pid, pdata in covering:
                eff_trust = provider_effective_trust(pdata, meta)
                if TRUST_ORDER[eff_trust] <= TRUST_ORDER[eff_min]:
                    eligible.append(pid)
                else:
                    warn(
                        f"[覆盖] provider {pid} 声明覆盖 {f}，但有效可信度 {eff_trust} "
                        f"低于门控要求 {eff_min}"
                    )
            if f in needed and covering and not eligible:
                err(
                    f"[覆盖] 必需语义字段 {f} 要求可信度 >= {eff_min}，"
                    f"但严格/混合模式下可用源数为 0（声明覆盖: {[pid for pid, _ in covering]}）"
                )

        # 5b 未被任何能力引用的语义字段
        for f in sorted(set(fields_def) - needed):
            meta = fields_def.get(f) or {}
            if isinstance(meta, dict) and meta.get("source_type") in EXEMPT_SOURCE_TYPES:
                continue
            warn(f"[覆盖] 语义字段 {f} 未被 core/capability-registry.yaml 任何能力 requires 引用")

        # 5c 提示词对齐检查（provider_hints vs capability_hints）
        all_field_hints = {
            h
            for f, meta in fields_def.items()
            if isinstance(meta, dict) and meta.get("source_type") != "user_input"
            for h in (meta.get("provider_hints") or [])
        }
        all_provider_hints = {
            h
            for pdata in providers_by_id.values()
            for h in (pdata.get("capability_hints") or [])
        }
        for h in sorted(all_field_hints - all_provider_hints):
            warn(f"[提示词] semantic-fields.yaml 存在孤立 provider_hints '{h}'（无 provider 声明对应 capability_hints）")
        for h in sorted(all_provider_hints - all_field_hints):
            warn(f"[提示词] provider 存在孤立 capability_hints '{h}'（无语义字段声明对应 provider_hints）")
        for pid, pdata in sorted(providers_by_id.items()):
            p_hints = set(pdata.get("capability_hints") or [])
            for f in pdata.get("coverage") or []:
                if f not in fields_def:
                    continue
                meta = fields_def.get(f) or {}
                f_hints = set(meta.get("provider_hints") or []) if isinstance(meta, dict) else set()
                if f_hints and not (p_hints & f_hints):
                    warn(
                        f"[提示词] provider {pid} 覆盖字段 {f}，但 capability_hints 与 "
                        f"provider_hints 零重叠（字段提示: {sorted(f_hints)}）"
                    )

        # ---------- 6 文档 ----------
        for doc in ["README.md", "MIGRATION.md", "SETUP.md", "core/SKILL.md",
                    "workflows/_schema.md", "judgment/README.md"]:
            if not Path(doc).exists():
                err(f"[文档] 缺少文档 {doc}")
                continue
            txt = Path(doc).read_text(encoding="utf-8")
            for link in re.findall(r"\[[^\]]*\]\(([^)#]+\.(?:md|json|yaml|txt))\)", txt):
                target = Path(os.path.normpath(os.path.join(os.path.dirname(doc), link)))
                if not target.exists() and not Path(link).exists():
                    err(f"[文档] {doc} 断链 -> {link}")
        for doc in ["policies/compliance.md", "README.md", "AGENTS.md", "core/SKILL.md"]:
            if not Path(doc).exists():
                err(f"[文档] 缺少文档 {doc}")
                continue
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
            if not Path(p).exists() or needle not in Path(p).read_text(encoding="utf-8"):
                err(f"[文档] {p} 版本号未同步到 2.0.0")

        # ---------- 7 合规闸 ----------
        forbidden_path = Path("policies/forbidden-words.txt")
        words = [
            l.strip() for l in forbidden_path.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")
        ] if forbidden_path.exists() else []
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
        core_skill_path = Path("core/SKILL.md")
        core_ver = (
            re.search(r'version:\s*"([0-9.]+)"', core_skill_path.read_text(encoding="utf-8"))
            if core_skill_path.exists() else None
        )
        if core_ver:
            for wid, d in workflows.items():
                if str(d.get("version", "")) != core_ver.group(1):
                    err(f"[一致性] 工作流 {wid} 版本 {d.get('version')} 与 core/SKILL.md {core_ver.group(1)} 不一致")
        else:
            err("[一致性] core/SKILL.md 未声明 version")

        priority_map: dict[int, list[str]] = defaultdict(list)
        for p in provider_paths:
            d = parsed.get(rel(p)) or {}
            if not isinstance(d, dict):
                continue
            pid = str(d.get("id") or Path(p).stem)
            if d.get("priority") is not None:
                priority_map[d["priority"]].append(pid)
            overlap = set(d.get("coverage", [])) & set(d.get("known_gaps", []))
            if overlap:
                err(f"[一致性] provider {rel(p)} 的 coverage 与 known_gaps 冲突: {sorted(overlap)}")
            for k, v in (d.get("trust_by_source_type") or {}).items():
                if v not in TRUST_ORDER:
                    err(f"[一致性] provider {rel(p)} 的 trust_by_source_type.{k} 非法等级 {v}")
            for f in d.get("known_gaps", []):
                if f not in fields_def:
                    err(f"[一致性] provider {rel(p)} 的 known_gaps 含未定义字段 {f}")

        # 8a provider priority 唯一性检查
        for prio, pids in sorted(priority_map.items()):
            if len(pids) > 1:
                warn(f"[一致性] 多个 provider 声明了相同优先级 priority={prio}: {sorted(pids)}")

        # 8b mcp.json 与 data/providers/*.yaml 交叉同步检查
        mcp_doc = parsed.get("mcp.json")
        if not isinstance(mcp_doc, dict):
            err("[一致性] 缺少有效的 mcp.json 清单")
        else:
            mcp_servers = set((mcp_doc.get("mcpServers") or {}).keys())
            opt_providers = set(mcp_doc.get("_optional_providers") or [])
            mcp_ids = mcp_servers | opt_providers
            provider_ids = set(providers_by_id.keys())
            for pid in sorted(provider_ids - mcp_ids):
                err(f"[一致性] provider '{pid}' 未在 mcp.json 的 mcpServers 或 _optional_providers 中声明")
            for mid in sorted(mcp_ids - provider_ids):
                err(f"[一致性] mcp.json 中声明的 '{mid}' 在 data/providers/ 下无对应配置（悬空条目）")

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
            if not Path(p).exists():
                err(f"[一致性] 缺少规则锚点文件 {p}")
                continue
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

        # 8c field_probe.md 统计核对与 wind-alice.yaml 探针对账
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

            wa = parsed.get("data/providers/wind-alice.yaml")
            if isinstance(wa, dict):
                wa_cov = set(wa.get("coverage") or [])
                wa_gaps = set(wa.get("known_gaps") or [])
                wa_pnotes = set((wa.get("partial_coverage_notes") or {}).keys())
                for f, st in rows:
                    if st == "MISS":
                        if f in wa_cov:
                            err(
                                f"[一致性] 探针硬冲突：field_probe.md 标 {f} 为 MISS，"
                                f"但 wind-alice.yaml 仍在 coverage 中声明"
                            )
                        elif f not in wa_gaps:
                            warn(
                                f"[一致性] 探针软漂移：field_probe.md 标 {f} 为 MISS，"
                                f"但 wind-alice.yaml 的 known_gaps 漏列"
                            )
                    elif st == "PARTIAL" and f not in wa_pnotes:
                        warn(
                            f"[一致性] 探针软漂移：field_probe.md 标 {f} 为 PARTIAL，"
                            f"但 wind-alice.yaml 缺少 partial_coverage_notes 说明"
                        )
                for f in sorted(wa_pnotes):
                    if f not in wa_cov and f not in wa_gaps:
                        err(
                            f"[一致性] 探针硬冲突：wind-alice.yaml 的 partial_coverage_notes "
                            f"引用了未在 coverage 也未在 known_gaps 的字段 {f}"
                        )

        # 8d veto-rules.yaml 契约路径校验 & gateway/规范 envelope 质量字段校验
        veto_doc = parsed.get("judgment/veto-rules.yaml")
        if isinstance(veto_doc, dict):
            for rule in veto_doc.get("vetoes") or []:
                if not isinstance(rule, dict):
                    continue
                rid = rule.get("id", "<unknown>")
                fpath = str(rule.get("field") or "")
                parts = fpath.split(".")
                if len(parts) != 2:
                    err(
                        f"[契约] veto-rules.yaml 规则 {rid} 的 field 路径 '{fpath}' "
                        f"在 contracts/famas.contract.json 中不存在"
                    )
                    continue
                prefix, fname = parts
                if prefix == "envelope":
                    if fname not in envelope_props:
                        err(
                            f"[契约] veto-rules.yaml 规则 {rid} 引用了未定义的契约字段 "
                            f"envelope.{fname}"
                        )
                elif prefix in blocks:
                    if fname not in (blocks[prefix].get("fields") or []):
                        err(
                            f"[契约] veto-rules.yaml 规则 {rid} 引用了未定义的契约字段 "
                            f"{prefix}.{fname}"
                        )
                else:
                    err(
                        f"[契约] veto-rules.yaml 规则 {rid} 引用了未知契约块 '{prefix}' "
                        f"(路径 '{fpath}')"
                    )

        referenced_envelope_fields: dict[str, set[str]] = defaultdict(set)
        gw_path = Path("data/gateway.md")
        if gw_path.exists():
            gtxt = gw_path.read_text(encoding="utf-8")
            for fname in re.findall(r"(?:列入|写入|记入)\s*`([a-z][a-z0-9_]+)`", gtxt):
                referenced_envelope_fields[fname].add("data/gateway.md")
            for fname in re.findall(r"\benvelope\.([a-z][a-z0-9_]+)\b", gtxt):
                referenced_envelope_fields[fname].add("data/gateway.md")
        trust_doc_path = Path("policies/source-trust.md")
        if trust_doc_path.exists():
            ttxt = trust_doc_path.read_text(encoding="utf-8")
            for fname in re.findall(r"\benvelope\.([a-z][a-z0-9_]+)\b", ttxt):
                referenced_envelope_fields[fname].add("policies/source-trust.md")
        for fname, sources in sorted(referenced_envelope_fields.items()):
            if fname not in envelope_props:
                err(
                    f"[契约] {', '.join(sorted(sources))} 引用的 envelope 质量字段 "
                    f"'{fname}' 未在 contracts/famas.contract.json 的 envelope.properties 中定义"
                )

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
            if not Path(doc).exists():
                err(f"[入口] 缺少 {doc}")
                continue
            dtxt = Path(doc).read_text(encoding="utf-8")
            if "`SKILL.md`" not in dtxt:
                err(f"[入口] {doc} 未写明唯一入口 SKILL.md")
            for harness in (["ZCode", "WorkBuddy", "千问办公"] if doc == "README.md" else ["ZCode", "WorkBuddy", "Qwen Office"]):
                if harness not in dtxt:
                    err(f"[入口] {doc} 未声明兼容 {harness}")

        stats = {
            "files": len([p for p in glob.glob("**/*", recursive=True) if os.path.isfile(p)]),
            "yamls": len(yamls),
            "jsons": len(jsons),
            "workflows": len(workflows),
            "caps": len(cap_ids),
            "fields": len(fields_def),
            "blocks": len(blocks),
            "templates": len(templates),
            "providers": len(provider_paths),
            "words": len(words),
            "hits_bad": len(hits_bad),
        }
        return errors, warnings, stats
    finally:
        os.chdir(old_cwd)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FAMAS v2.0 一致性校验器")
    ap.add_argument("--strict", action="store_true", help="警告也视为失败")
    ap.add_argument("--root", default=None, help="指定待校验仓库根目录（默认当前仓库）")
    args = ap.parse_args(argv)

    target_root = Path(args.root).resolve() if args.root else ROOT
    errors, warnings, stats = run_validation(target_root)

    print(
        f"FAMAS v2.0 校验 | 文件 {stats['files']} "
        f"| YAML {stats['yamls']} | JSON {stats['jsons']} | 工作流 {stats['workflows']} "
        f"| 能力 {stats['caps']} | 语义字段 {stats['fields']} | 契约块 {stats['blocks']} "
        f"| 模板 {stats['templates']} | provider {stats['providers']}"
    )
    print(
        f"9 组检查完成 | 错误 {len(errors)} | 警告 {len(warnings)} | "
        f"禁止词 {stats['words']} 条（越界样例命中 {stats['hits_bad']}）"
    )
    for e in errors:
        print("  ERROR  ", e)
    for w in warnings:
        print("  WARN   ", w)
    if errors:
        print("结论：未通过")
        return 1
    if args.strict and warnings:
        print("结论：--strict 模式下警告视为失败")
        return 2
    print("结论：通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
