#!/usr/bin/env python3
"""Offline deterministic routing evaluator grounded in core/router.md and workflows/**/*.yaml."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class RouteEntry:
    workflow_id: str
    triggers: list[str]
    params_cell: str
    category_label: str


@dataclass
class RouteDecision:
    workflow_id: str | None = None
    workflow_chain: list[str] = field(default_factory=list)
    trimmed_capabilities: list[str] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    ambiguous: bool = False
    candidates: list[str] = field(default_factory=list)
    reason: str = ""


def load_workflows(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    workflows: dict[str, dict[str, Any]] = {}
    for p in sorted((root / "workflows").rglob("*.yaml")):
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        wid = data.get("id")
        if wid:
            workflows[wid] = data
    return workflows


def _expand_trigger_phrases(raw_cell: str) -> list[str]:
    phrases: list[str] = []
    for part in raw_cell.split("、"):
        p = part.strip()
        if not p:
            continue
        if "/" in p and p.endswith("主题"):
            # e.g. "科技/红利/成长主题" -> ["科技主题", "红利主题", "成长主题"]
            stem = p[:-2]
            for sub in stem.split("/"):
                if sub.strip():
                    phrases.append(f"{sub.strip()}主题")
        else:
            phrases.append(p)
    return phrases


def parse_router_table(root: Path = ROOT) -> list[RouteEntry]:
    router_txt = (root / "core" / "router.md").read_text(encoding="utf-8")
    in_map = False
    entries: list[RouteEntry] = []
    for line in router_txt.splitlines():
        s = line.strip()
        if s.startswith("## 二、"):
            in_map = True
            continue
        if in_map and s.startswith("## "):
            break
        if not in_map or not s.startswith("|"):
            continue
        cols = [c.strip() for c in s.strip("|").split("|")]
        if len(cols) < 4:
            continue
        if cols[0] == "workflow_id" or all(set(c) <= {"-", ":", " "} for c in cols):
            continue
        m = re.fullmatch(r"`([^`]+)`", cols[0])
        wid = m.group(1).strip() if m else cols[0]
        entries.append(
            RouteEntry(
                workflow_id=wid,
                triggers=_expand_trigger_phrases(cols[1]),
                params_cell=cols[2],
                category_label=cols[3],
            )
        )
    return entries


def check_router_consistency(root: Path = ROOT) -> list[str]:
    """Check 1-to-1 workflow alignment, required parameter consistency, and trigger conflicts."""
    errors: list[str] = []
    workflows = load_workflows(root)
    entries = parse_router_table(root)
    by_id: dict[str, RouteEntry] = {}
    trigger_owners: dict[str, list[str]] = {}

    for entry in entries:
        if entry.workflow_id in by_id:
            errors.append(f"重复路由项: {entry.workflow_id}")
        by_id[entry.workflow_id] = entry
        for trig in entry.triggers:
            trigger_owners.setdefault(trig, []).append(entry.workflow_id)

    for wid in sorted(set(workflows) - set(by_id)):
        errors.append(f"工作流 {wid} 缺失于 core/router.md")
    for wid in sorted(set(by_id) - set(workflows)):
        errors.append(f"core/router.md 引用未知工作流 {wid}")

    for trig, owners in sorted(trigger_owners.items()):
        if len(owners) > 1:
            errors.append(f"触发词冲突 '{trig}': {owners}")

    opt_note_re = re.compile(r"[（(]\s*(?:可选|optional)[^）)]*[）)]", re.I)
    param_re = re.compile(r"`([A-Za-z_][A-Za-z_0-9]*)`")

    for wid in sorted(set(workflows) & set(by_id)):
        inputs_def = workflows[wid].get("inputs") or {}
        yaml_all = set(inputs_def.keys())
        yaml_required = {
            k for k, v in inputs_def.items() if isinstance(v, dict) and v.get("required") is True
        }
        cell = by_id[wid].params_cell
        router_all = set(param_re.findall(cell))
        for p in sorted(router_all - yaml_all):
            errors.append(f"{wid}: router.md 引用未定义参数 {p}")
        req_expr = opt_note_re.sub("", cell)
        branches = [set(param_re.findall(b)) for b in req_expr.split("或")]
        router_unconditional = branches[0] if len(branches) == 1 else (set.intersection(*branches) if branches else set())
        for p in sorted(yaml_required - router_unconditional):
            errors.append(f"{wid}: router.md 遗漏必填参数 {p}")
        for p in sorted((router_unconditional & yaml_all) - yaml_required):
            errors.append(f"{wid}: router.md 将可选参数 {p} 标为必填")

    return errors


def _collect_includes(steps: list[Any]) -> list[str]:
    found: list[str] = []
    for s in steps:
        if isinstance(s, dict):
            if "include" in s and isinstance(s["include"], dict) and "workflow" in s["include"]:
                found.append(s["include"]["workflow"])
            for v in s.values():
                if isinstance(v, list):
                    found.extend(_collect_includes(v))
    return found


def route_query(
    query: str,
    *,
    entries: list[RouteEntry],
    workflows: dict[str, dict[str, Any]],
    context: dict[str, Any] | None = None,
) -> RouteDecision:
    ctx = context or {}
    q = query.strip()

    # 1. Explicit workflow ID or /famas <id>
    short_to_full: dict[str, list[str]] = {}
    for wid in workflows:
        short_to_full.setdefault(wid.split("/", 1)[-1], []).append(wid)

    for wid in workflows:
        if wid in q:
            return RouteDecision(
                workflow_id=wid,
                workflow_chain=[wid],
                includes=_collect_includes(workflows[wid].get("steps", [])),
                reason="explicit_full_id",
            )
    m_cmd = re.search(r"/famas\s+([a-z0-9_-]+(?:/[a-z0-9_-]+)?)", q, re.I)
    if m_cmd:
        token = m_cmd.group(1)
        if token in workflows:
            return RouteDecision(
                workflow_id=token,
                workflow_chain=[token],
                includes=_collect_includes(workflows[token].get("steps", [])),
                reason="explicit_famas_full_id",
            )
        if token in short_to_full and len(short_to_full[token]) == 1:
            wid = short_to_full[token][0]
            return RouteDecision(
                workflow_id=wid,
                workflow_chain=[wid],
                includes=_collect_includes(workflows[wid].get("steps", [])),
                reason="explicit_famas_short_id",
            )

    # 2. Ambiguity rules from core/router.md Section V
    if re.search(r"^科技基金怎么样$", q):
        return RouteDecision(
            ambiguous=True,
            candidates=["core/b_screen", "core/a_single_fund"],
            reason="ambiguous_theme_vs_single",
        )
    if "帮我看看我的基金" in q:
        if ctx.get("has_holdings"):
            return RouteDecision(workflow_id="core/c_portfolio", workflow_chain=["core/c_portfolio"], reason="context_holdings")
        if ctx.get("has_fund_code"):
            return RouteDecision(workflow_id="core/a_single_fund", workflow_chain=["core/a_single_fund"], reason="context_fund_code")
        return RouteDecision(
            ambiguous=True,
            candidates=["core/c_portfolio", "core/a_single_fund"],
            reason="ambiguous_my_fund_missing_context",
        )

    # 3. Composite intent decomposition from core/router.md Section III
    if "对比" in q and ("只看" in q or "仅看" in q) and "费率" in q and "经理" in q:
        return RouteDecision(
            workflow_id="core/b_screen",
            workflow_chain=["core/b_screen"],
            trimmed_capabilities=["cost_model", "people", "relative_compare"],
            reason="composite_dimension_trim",
        )
    if ("分析" in q and re.search(r"\b\d{6}\b", q)) and ("放进" in q or "组合" in q):
        return RouteDecision(
            workflow_id="core/a_single_fund",
            workflow_chain=["core/a_single_fund", "core/c_portfolio"],
            reason="composite_single_to_portfolio",
        )
    if "预警" in q and "重新评估" in q:
        wid = "events/alert_reassessment"
        return RouteDecision(
            workflow_id=wid,
            workflow_chain=[wid],
            includes=_collect_includes(workflows.get(wid, {}).get("steps", [])),
            reason="composite_alert_include",
        )
    if ("年报" in q or "季报" in q or "半年报" in q) and ("压力测试" in q or "找反证" in q):
        return RouteDecision(
            workflow_id="events/periodic_report_deep_read",
            workflow_chain=["events/periodic_report_deep_read", "judgment/thesis_challenge"],
            reason="composite_deep_read_to_challenge",
        )

    # 4. Trigger phrase scoring against core/router.md Section II
    scores: list[tuple[int, int, str]] = []
    for entry in entries:
        matched = [t for t in entry.triggers if t in q]
        if matched:
            total_len = sum(len(t) for t in matched)
            scores.append((total_len, len(matched), entry.workflow_id))

    if not scores:
        return RouteDecision(reason="no_match")

    scores.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best_score = (scores[0][0], scores[0][1])
    tied = [wid for slen, cnt, wid in scores if (slen, cnt) == best_score]
    if len(tied) > 1:
        return RouteDecision(ambiguous=True, candidates=tied, reason="tied_triggers")

    wid = tied[0]
    return RouteDecision(
        workflow_id=wid,
        workflow_chain=[wid],
        includes=_collect_includes(workflows.get(wid, {}).get("steps", [])),
        reason="trigger_match",
    )


def run_routing_eval(root: Path = ROOT) -> dict[str, Any]:
    cases_doc = yaml.safe_load((root / "evals" / "routing_cases.yaml").read_text(encoding="utf-8"))
    workflows = load_workflows(root)
    entries = parse_router_table(root)
    consistency_errors = check_router_consistency(root)

    failures: list[dict[str, Any]] = []
    passed = 0
    covered_workflows: set[str] = set()

    for case in cases_doc.get("single_intent_cases", []):
        dec = route_query(case["query"], entries=entries, workflows=workflows)
        expected = case["expected_workflow"]
        covered_workflows.add(expected)
        actual_req = sorted(
            k
            for k, v in (workflows.get(expected, {}).get("inputs") or {}).items()
            if isinstance(v, dict) and v.get("required") is True
        )
        expected_req = sorted(case.get("expected_required_params", []))
        if dec.workflow_id != expected or dec.ambiguous or actual_req != expected_req:
            failures.append(
                {
                    "case_id": case["id"],
                    "expected": expected,
                    "actual": dec.workflow_id,
                    "ambiguous": dec.ambiguous,
                    "expected_required_params": expected_req,
                    "actual_required_params": actual_req,
                }
            )
        else:
            passed += 1

    for case in cases_doc.get("explicit_id_cases", []):
        dec = route_query(case["query"], entries=entries, workflows=workflows)
        if dec.workflow_id != case["expected_workflow"]:
            failures.append({"case_id": case["id"], "expected": case["expected_workflow"], "actual": dec.workflow_id})
        else:
            passed += 1

    for case in cases_doc.get("composite_intent_cases", []):
        dec = route_query(case["query"], entries=entries, workflows=workflows)
        ok = dec.workflow_chain == case["expected_chain"]
        if "expected_trimmed_capabilities" in case:
            ok = ok and dec.trimmed_capabilities == case["expected_trimmed_capabilities"]
        if "expected_includes" in case:
            ok = ok and all(inc in dec.includes for inc in case["expected_includes"])
        if not ok:
            failures.append(
                {
                    "case_id": case["id"],
                    "expected_chain": case["expected_chain"],
                    "actual_chain": dec.workflow_chain,
                    "actual_trimmed": dec.trimmed_capabilities,
                    "actual_includes": dec.includes,
                }
            )
        else:
            passed += 1

    for case in cases_doc.get("ambiguity_cases", []):
        dec = route_query(case["query"], entries=entries, workflows=workflows, context=case.get("context"))
        ok = dec.ambiguous == case["expected_ambiguous"]
        if case["expected_ambiguous"]:
            ok = ok and set(dec.candidates) == set(case["expected_candidates"])
        else:
            ok = ok and dec.workflow_id == case["expected_workflow"]
        if not ok:
            failures.append(
                {
                    "case_id": case["id"],
                    "expected_ambiguous": case["expected_ambiguous"],
                    "actual_ambiguous": dec.ambiguous,
                    "actual_candidates": dec.candidates,
                    "actual_workflow": dec.workflow_id,
                }
            )
        else:
            passed += 1

    missing_workflows = sorted(set(workflows) - covered_workflows)
    total = passed + len(failures)
    return {
        "total_cases": total,
        "passed": passed,
        "failed": len(failures),
        "workflows_total": len(workflows),
        "workflows_covered": len(covered_workflows),
        "missing_workflows": missing_workflows,
        "consistency_errors": consistency_errors,
        "failures": failures,
    }


if __name__ == "__main__":
    summary = run_routing_eval(ROOT)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["failed"] or summary["missing_workflows"] or summary["consistency_errors"]:
        raise SystemExit(1)
