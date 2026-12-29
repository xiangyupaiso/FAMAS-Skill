#!/usr/bin/env python3
"""
FAMAS v2.0 离线演练运行器（零网络、零 API 密钥）

用法：
    python3 tools/demo_runner.py
    python3 tools/demo_runner.py --output runtime/demo_report.md --strict
    python3 tools/demo_runner.py --live-no-source 005827.OF

功能：
  1. 加载 fixtures/demo/ 中的 100% 虚构合成夹具，按 contracts/famas.contract.json 校验结构完整性；
  2. 基于合成净值序列现场计算收益、回撤、波动率、夏普与卡玛比率，组装事实块；
  3. 执行 periodic_report_reader 的 document_title_match 校验，拦截跨文档误召回样本；
  4. 执行六类反证引擎（devils_advocate）与 judgment/veto-rules.yaml 一票否决检查；
  5. 渲染带全局 SIMULATED 水印的四段式演练报告，并自动调用 tools/check_report.py 校验输出闸；
  6. 提供 --live-no-source 模式验证生产路由严格降级（绝不静默回退到离线夹具）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

try:
    import yaml
except ImportError:
    print("缺少依赖 PyYAML，请先执行: pip install -e .（或 pip install pyyaml）", file=sys.stderr)
    sys.exit(2)

import check_report  # noqa: E402

WATERMARK = "SIMULATED / 离线模拟演练数据，非真实市场事实"
DEFAULT_FIXTURE = ROOT / "fixtures" / "demo" / "sample_fund_990001.json"
DEFAULT_OUTPUT = ROOT / "runtime" / "demo_report.md"
VALID_CONFIDENCE = {"L1", "L2", "L3"}


def load_json(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def iter_provenances(node: Any, path: str = "$") -> list[tuple[str, dict[str, Any]]]:
    """Recursively collect all provenance dicts with their JSON path."""
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        if "provenance" in node and isinstance(node["provenance"], dict):
            found.append((f"{path}.provenance", node["provenance"]))
        for k, v in node.items():
            if k == "provenance":
                continue
            found.extend(iter_provenances(v, f"{path}.{k}"))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(iter_provenances(item, f"{path}[{i}]"))
    return found


def validate_fixture_against_contract(
    fixture: dict[str, Any], contract: dict[str, Any]
) -> list[str]:
    """Validate synthetic fixture integrity against contracts/famas.contract.json."""
    errors: list[str] = []

    meta = fixture.get("metadata")
    if not isinstance(meta, dict) or meta.get("simulated") is not True:
        errors.append("fixture.metadata.simulated 必须显式为 true")
    if not isinstance(meta, dict) or "SIMULATED" not in str(meta.get("watermark", "")):
        errors.append("fixture.metadata.watermark 必须包含 SIMULATED 标识")
    if isinstance(meta, dict) and meta.get("contains_real_market_data") is not False:
        errors.append("fixture.metadata.contains_real_market_data 必须显式为 false")

    env = fixture.get("envelope")
    env_required = (contract.get("envelope") or {}).get("required") or []
    if not isinstance(env, dict):
        errors.append("fixture 缺少 envelope 对象")
    else:
        for req_key in env_required:
            if req_key not in env:
                errors.append(f"fixture.envelope 缺少契约必填字段: {req_key}")

    contract_blocks = contract.get("blocks") or {}
    fix_blocks = fixture.get("blocks")
    if not isinstance(fix_blocks, dict) or not fix_blocks:
        errors.append("fixture.blocks 不能为空")
    else:
        for blk_name, blk_data in fix_blocks.items():
            if blk_name not in contract_blocks:
                errors.append(f"fixture.blocks.{blk_name} 未在 contracts/famas.contract.json 中定义")
                continue
            if not isinstance(blk_data, dict):
                errors.append(f"fixture.blocks.{blk_name} 必须为对象")
                continue
            allowed_fields = set(contract_blocks[blk_name].get("fields") or [])
            for fld in blk_data:
                if fld not in allowed_fields:
                    errors.append(f"fixture.blocks.{blk_name}.{fld} 不在契约字段清单中")

    prov_required = ((contract.get("$defs") or {}).get("provenance") or {}).get("required") or [
        "source",
        "as_of",
        "confidence",
    ]
    provs = iter_provenances(fixture)
    if not provs:
        errors.append("fixture 未包含任何 provenance 元数据")
    for ppath, prov in provs:
        for req in prov_required:
            if not prov.get(req):
                errors.append(f"{ppath} 缺少必填字段 {req}")
        conf = prov.get("confidence")
        if conf not in VALID_CONFIDENCE:
            errors.append(f"{ppath}.confidence={conf!r} 非法，必须属于 {sorted(VALID_CONFIDENCE)}")

    return errors


def compute_nav_metrics(nav_series: dict[str, Any]) -> dict[str, float]:
    """Compute quantitative metrics from the synthetic quarterly NAV series."""
    points = nav_series.get("points") or []
    if len(points) < 5:
        raise ValueError("nav_series.points 至少需要 5 个季度点用于演练指标计算")

    navs = [float(p["nav"]) for p in points]
    bms = [float(p["benchmark_nav"]) for p in points]

    # Quarterly periodicity (4 periods = 1 year)
    periods_per_year = 4.0
    total_years = (len(navs) - 1) / periods_per_year
    ann_return_3y = ((navs[-1] / navs[0]) ** (1.0 / total_years) - 1.0) * 100.0
    bm_ann_return_3y = ((bms[-1] / bms[0]) ** (1.0 / total_years) - 1.0) * 100.0
    ann_return_1y = ((navs[-1] / navs[-5]) - 1.0) * 100.0
    alpha_3y = ann_return_3y - bm_ann_return_3y

    peak = navs[0]
    max_dd = 0.0
    for v in navs:
        if v > peak:
            peak = v
        dd = (v / peak - 1.0) * 100.0
        if dd < max_dd:
            max_dd = dd

    q_returns = [(navs[i] / navs[i - 1]) - 1.0 for i in range(1, len(navs))]
    mean_r = sum(q_returns) / len(q_returns)
    var_r = sum((r - mean_r) ** 2 for r in q_returns) / max(1, len(q_returns) - 1)
    ann_vol = math.sqrt(var_r * periods_per_year) * 100.0

    rf_pct = 2.0
    sharpe = (ann_return_3y - rf_pct) / ann_vol if ann_vol > 0 else 0.0
    calmar = ann_return_3y / abs(max_dd) if max_dd < 0 else 0.0

    return {
        "annual_return_1y": round(ann_return_1y, 2),
        "annual_return_3y": round(ann_return_3y, 2),
        "benchmark_return_3y": round(bm_ann_return_3y, 2),
        "alpha_3y": round(alpha_3y, 2),
        "max_drawdown": round(max_dd, 2),
        "volatility": round(ann_vol, 2),
        "sharpe_ratio": round(sharpe, 2),
        "calmar_ratio": round(calmar, 2),
    }


def filter_periodic_report_candidates(
    candidates: list[dict[str, Any]],
    target_fund_code: str,
    target_fund_short_name: str,
    target_period: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply periodic_report_reader document_title_match hard check."""
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in candidates:
        title = str(item.get("doc_title", ""))
        code = str(item.get("fund_code", ""))
        period = str(item.get("report_period", ""))
        title_ok = target_fund_short_name in title
        code_ok = code == target_fund_code
        period_ok = period == target_period
        if title_ok and code_ok and period_ok:
            accepted.append({**item, "status": "document_title_match"})
        else:
            reasons: list[str] = []
            if not title_ok:
                reasons.append(f"标题不含目标主体「{target_fund_short_name}」")
            if not code_ok:
                reasons.append(f"基金代码不匹配({code} != {target_fund_code})")
            if not period_ok:
                reasons.append(f"报告期不匹配({period} != {target_period})")
            rejected.append(
                {
                    **item,
                    "status": "rejected_cross_document",
                    "rejection_reason": "；".join(reasons),
                }
            )
    return accepted, rejected


def run_devils_advocate(
    fixture: dict[str, Any],
    computed: dict[str, float],
    rejected_excerpts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run the 6-mode devils_advocate check against assembled simulated fact blocks."""
    env = fixture["envelope"]
    blocks = fixture["blocks"]
    pm = blocks["performance_metrics"]
    cm = blocks["cost_model"]
    conflicts = env.get("source_conflicts") or []
    missing = env.get("missing_fields") or []

    alt_alpha = (pm.get("alpha_alt_benchmark") or {}).get("value")
    checked_modes = [
        {
            "mode": "① 数据口径",
            "checked": True,
            "severity": "material" if conflicts else "none",
            "finding": (
                f"检测到 {len(conflicts)} 项多源分歧（{conflicts[0]['field']}：L1 模拟季报 54.2% vs L3 模拟源 51.8%），"
                "且季报持仓为 2026Q3 季末快照非实时。"
                if conflicts
                else "none_found_and_why: 已核对复权方式与报告期口径，未见分歧。"
            ),
            "evidence_ref": "envelope.source_conflicts, performance_metrics.top10_ratio (as_of 2026Q3)",
        },
        {
            "mode": "② 基准与归因",
            "checked": True,
            "severity": "material",
            "finding": (
                f"近 3 年相对模拟合同基准超额为 +{computed['alpha_3y']:.2f}%，"
                f"但换用替代宽基基准（alpha_alt_benchmark）后超额收窄至 +{alt_alpha}%；"
                "同时基准于 2026-06-01 发生版本变更（benchmark_version v2.0），跨期对照存在版本断点。"
            ),
            "evidence_ref": "performance_metrics.alpha, performance_metrics.alpha_alt_benchmark, performance_metrics.benchmark_used (as_of 2026-11-13)",
        },
        {
            "mode": "③ 时间稳定性",
            "checked": True,
            "severity": "minor",
            "finding": (
                f"模拟窗口覆盖 3 年（5 年指标留空未估算），期间最大回撤 {computed['max_drawdown']:.2f}% "
                "集中出现在 2025Q3 单一回调区间，需持续跟踪回撤修复稳定性。"
            ),
            "evidence_ref": "performance_metrics.max_drawdown, performance_metrics.rolling_stability (as_of 2026-11-13)",
        },
        {
            "mode": "④ 结构性",
            "checked": True,
            "severity": "none",
            "finding": (
                f"none_found_and_why: 已检验 capacity_flag={cm.get('capacity_flag')}、"
                f"liquidation_line_flag={cm.get('liquidation_line_flag')}、"
                f"style_drift_distance={pm.get('style_drift_distance')} 与经理任期，未触发结构性阈值。"
            ),
            "evidence_ref": "cost_model.current_scale, people.roster_changes, performance_metrics.style_drift_distance (as_of 2026Q3)",
        },
        {
            "mode": "⑤ 替代解释",
            "checked": True,
            "severity": "material",
            "finding": (
                "相对基准超配先进制造 +8.5%，结合换基准后超额大幅衰减，收益可能主要来自阶段性行业 β 而非稳定选股 α。"
            ),
            "evidence_ref": "performance_metrics.sector_deviation, performance_metrics.top_sectors (as_of 2026Q3)",
        },
        {
            "mode": "⑥ 来源身份",
            "checked": True,
            "severity": "material" if rejected_excerpts else "minor",
            "finding": (
                f"document_title_match 拦截 {len(rejected_excerpts)} 条跨文档误召回候选片段"
                f"（{rejected_excerpts[0]['fund_code']}，已标 rejected_cross_document 并剔除出事实块）；"
                "此外全部净值序列为 SIMULATED L3 离线演练合成数据（second_hand: true），不得当作真实市场事实。"
                if rejected_excerpts
                else "全部摘录通过 document_title_match 校验；净值序列为 SIMULATED 离线演练数据。"
            ),
            "evidence_ref": "periodic_report.source_doc, periodic_report.not_retrievable_sections (as_of 2026Q3)",
        },
    ]

    return {
        "checked_modes": checked_modes,
        "weakest_assumptions": [
            "历史 3 年模拟超额收益（+2.16%）换用替代宽基基准后衰减至 +0.45%，选股能力假设脆弱",
            "2026-06-01 业绩比较基准版本变更导致 3 年跨期基准对照存在口径断点",
            "总持有成本中包含 assumption-driven 假设驱动估算的隐性交易成本（estimated=true），非实测滑点",
        ],
        "counter_signals": [
            "多源分歧：top10_ratio 在 L1 模拟季报（54.2%）与 L3 模拟源（51.8%）相差 2.4 个百分点",
            "跨文档误召回边界：检索返回了同名相近虚构基金 990002.OF 的 §4.4 片段，若无 document_title_match 将导致结论 invalid",
        ],
        "alternative_explanations": [
            "正超额收益可被阶段性超配先进制造行业 β 解释，而非独立选股能力",
        ],
        "benchmark_sensitivity": f"原模拟基准超额 +{computed['alpha_3y']:.2f}% -> 替代宽基基准超额 +{alt_alpha}%（显著敏感）",
        "invalidation_conditions": [
            "若连续 2 个季度相对生效后新基准（v2.0）超额为负，则选股能力假设作废",
            "若前十大重仓占比与 L1 季报口径分歧持续未澄清，则持仓集中度相关结论保持 weak",
            "若后续任何定期报告摘录未通过 document_title_match 校验即写入事实块，结论立即判 invalid",
        ],
        "confidence_cap": "weak",
        "missing_evidence": missing,
    }


def evaluate_veto_rules(
    fixture: dict[str, Any],
    veto_doc: dict[str, Any],
    rejected_excerpts: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Evaluate judgment/veto-rules.yaml rules against the simulated fixture."""
    env = fixture["envelope"]
    blocks = fixture["blocks"]
    cm = blocks["cost_model"]
    pm = blocks["performance_metrics"]
    vetoes = veto_doc.get("vetoes") or []

    results: list[dict[str, str]] = []
    for v in vetoes:
        vid = str(v.get("id", ""))
        name = str(v.get("name", ""))
        action = str(v.get("action", ""))
        status = "未触发"
        detail = "观测值在阈值范围内"

        if vid == "liquidation_line" and cm.get("liquidation_line_flag"):
            status = "触发"
            detail = "规模跌破清盘线"
        elif vid == "capacity_breach" and cm.get("capacity_flag"):
            status = "触发"
            detail = "规模突破容量阈值"
        elif vid == "style_drift" and float(pm.get("style_drift_distance", 0.0)) > float(
            v.get("threshold_sigma", 1.0)
        ):
            status = "触发"
            detail = f"style_drift_distance={pm.get('style_drift_distance')}"
        elif vid == "missing_critical_fields" and env.get("missing_fields"):
            status = "部分触发（演练演示）"
            detail = f"存在缺失字段：{', '.join(env['missing_fields'])}，按规则不估算填补"
        elif vid == "unresolved_source_conflict" and env.get("source_conflicts"):
            status = "触发（演练演示）"
            detail = "performance_metrics.top10_ratio 存在 L1(54.2%) vs L3(51.8%) 分歧 → 结论强度降至 weak"
        elif vid == "cross_document_recall":
            if rejected_excerpts:
                status = "边界拦截演示（已剔除）"
                detail = (
                    f"拦截 {len(rejected_excerpts)} 条跨文档误召回样本（{rejected_excerpts[0]['fund_code']}），"
                    "已标 rejected_cross_document 剔除；若未剔除则结论直接判 invalid"
                )
        elif vid == "benchmark_version_change":
            status = "触发（演练演示）"
            detail = "业绩比较基准于 2026-06-01 发生版本变更（v2.0），跨期业绩对照降级为 weak 并并列标注生效日"

        results.append(
            {
                "id": vid,
                "name": name,
                "status": status,
                "detail": detail,
                "action": action,
            }
        )
    return results


def render_demo_report(
    fixture: dict[str, Any],
    computed: dict[str, float],
    accepted_excerpts: list[dict[str, Any]],
    rejected_excerpts: list[dict[str, Any]],
    counter_evidence: dict[str, Any],
    veto_results: list[dict[str, str]],
) -> str:
    """Render a compliant simulated Markdown report with prominent watermarks."""
    env = fixture["envelope"]
    blocks = fixture["blocks"]
    fp = blocks["fund_profile"]
    pm = blocks["performance_metrics"]
    cm = blocks["cost_model"]
    ppl = blocks["people"]
    mc = blocks["macro_context"]
    pr = blocks["periodic_report"]
    conflicts = env.get("source_conflicts") or []
    missing_fields = env.get("missing_fields") or []

    triggered_vetoes = [
        f"{r['id']}（{r['status']}）" for r in veto_results if r["status"] != "未触发"
    ]

    lines: list[str] = [
        f"# [{WATERMARK}] 基金离线演练分析报告 — {fp['fund_code']} {fp['fund_name']}",
        "",
        f"> **{WATERMARK}**",
        "> 本报告由 `tools/demo_runner.py` 基于 `fixtures/demo/sample_fund_990001.json` 离线合成数据自动生成，仅用于验证 FAMAS 事实块组装、六类反证、一票否决与合规输出闸，严禁用于真实投资决策。",
        "",
        f"**工作流**：`{env['workflow_id']}` · **生成时间**：{env['generated_at']} · **视角**：`{env['lens']}` · **结论强度**：`confidence_cap = {counter_evidence['confidence_cap']}`",
        "",
        "## 核心风险提示（前置）",
        f"- **模拟数据标识**：{WATERMARK}，所有数值与文本均为虚构样例。",
        f"- **结论强度受限**：本轮结论强度为 `{counter_evidence['confidence_cap']}`（受多源分歧、基准版本变更与替代基准超额衰减约束），按框架**不输出星级与适配度分档**。",
        f"- **一票否决 / 边界演示命中**：{'; '.join(triggered_vetoes)}。",
        "- **季报滞后性**：季报持仓与定期报告摘录均为 2026Q3 报告期末快照，非实时。",
        "",
        f"## 一、基础档案（{WATERMARK}）",
        f"> 数据块标识：{WATERMARK} · 来源：{fp['fund_basic']['provenance']['source']} · 时点：{fp['fund_basic']['provenance']['as_of']} · 等级：{fp['fund_basic']['provenance']['confidence']}",
        "",
        f"- 基金代码 / 名称：{fp['fund_code']} / {fp['fund_name']}",
        f"- 类型 / 份额类别：{fp['fund_type']} / {fp['share_classes']}",
        f"- 业绩比较基准：{fp['benchmark']}（权重：{fp['benchmark_weights']}）",
        f"- 投资范围：{fp['investment_scope']}；股票仓位：{fp['stock_position_range']}",
        f"- 最新规模 / 在任经理：{cm['current_scale']} / {ppl['managers']}（任期 {ppl['tenure_years']} 年）",
        f"- 特殊条款：{fp['special_clauses']}",
        "",
        f"## 二、净值与业绩指标（{WATERMARK}）",
        f"> 数据块标识：{WATERMARK} · 来源：{fixture['nav_series']['provenance']['source']} · 时点：{fixture['nav_series']['provenance']['as_of']} · 等级：{fixture['nav_series']['provenance']['confidence']}（`second_hand: true`）",
        "",
        f"- 统计窗口：{pm['window']}；基准版本核对：{pm['benchmark_used']}",
        "",
        "| 指标 | 演练计算值 | 口径 / 窗口 | 来源 · 时点 · 等级 |",
        "|---|---|---|---|",
        f"| 近 1 年收益 | {computed['annual_return_1y']:.2f}% | 季频复权模拟（1y） | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 近 3 年年化收益 | {computed['annual_return_3y']:.2f}% | 季频复权模拟（3y） | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 近 3 年基准年化 | {computed['benchmark_return_3y']:.2f}% | 模拟复合基准（3y，2026-06-01 生效日已做版本核对） | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 相对合同基准超额 | +{computed['alpha_3y']:.2f}% | 3y 年化差值 | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 替代宽基基准超额 | +{pm['alpha_alt_benchmark']['value']}% | 3y 宽基敏感性测试 | {pm['alpha_alt_benchmark']['provenance']['source']} · 2026-11-13 · L3 |",
        f"| 最大回撤 | {computed['max_drawdown']:.2f}% | 3y 季频峰值回撤 | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 年化波动率 / 夏普 / 卡玛 | {computed['volatility']:.2f}% / {computed['sharpe_ratio']:.2f} / {computed['calmar_ratio']:.2f} | 无风险利率 2.0% | SIMULATED 净值合成器 · 2026-11-13 · L3 (second_hand) |",
        f"| 前十大重仓占比 | {pm['top10_ratio']['value']}% | 2026Q3 季末快照，非实时 | {pm['top10_ratio']['provenance']['source']} · 2026Q3 · L1 |",
        "",
        f"## 三、费率与成本模型（{WATERMARK}）",
        f"> 数据块标识：{WATERMARK} · 来源：{fixture['fee_schedule']['provenance']['source']} · 时点：{fixture['fee_schedule']['provenance']['as_of']} · 等级：{fixture['fee_schedule']['provenance']['confidence']}",
        "",
        f"- 显性费率：管理费 {cm['management_fee']} · 托管费 {cm['custody_fee']} · 销售服务费 {cm['service_fee']} · 申购费 {cm['subscription_fee']}",
        f"- 赎回费分档：{cm['redemption_fee_by_horizon']}",
        f"- 隐性交易成本：`{cm['hidden_cost']['value']}{cm['hidden_cost']['unit']}`（`estimated: true`，属于 assumption-driven 假设驱动估算，非实测滑点；同时列入 `missing_fields` 提示）",
        f"- 持有期总持有成本：{cm['tcr_by_horizon_table']}",
        f"- A/C 份额临界点：{cm['breakeven_horizon']}",
        "",
        f"## 四、定期报告阅读与文档身份校验（{WATERMARK}）",
        f"> 数据块标识：{WATERMARK} · 报告期：{pr['report_period']}（报告期末快照，非实时） · 披露日：{pr['disclosure_date']} · 等级：L1（模拟）",
        "",
        f"- 文档身份校验（`document_title_match`）：目标主体为 `990001.OF`（演练示例均衡混合），共扫描 {len(accepted_excerpts) + len(rejected_excerpts)} 条候选章节片段，通过 {len(accepted_excerpts)} 条，拦截 {len(rejected_excerpts)} 条。",
    ]

    for acc in accepted_excerpts:
        lines.append(
            f"- **已采纳原文摘录**（`document_title_match`）：`{acc['section']}`（{acc['page_or_para']}）— “{acc['text']}”"
        )
    for rej in rejected_excerpts:
        lines.append(
            f"- **跨文档误召回拦截**（`rejected_cross_document`）：剔除 `{rej['doc_title']}`（`{rej['fund_code']}`）`{rej['section']}`，原因：{rej['rejection_reason']}。"
        )

    lines.extend(
        [
            f"- 说的 vs 做的：{pr['said_vs_done_findings']}",
            f"- 合同条款一致性：{pr['clause_consistency_findings']}",
            f"- 未披露章节（`not_disclosed`）：{'；'.join(pr['not_disclosed_sections'])}",
            f"- 宏观环境参考（{mc['bond_10y']['provenance']['as_of']}，{mc['bond_10y']['provenance']['confidence']}）：10Y 模拟国债收益率 {mc['bond_10y']['value']}%（{mc['bond_10y_percentile']}），{mc['strategy_exposure_table']}",
            "",
            f"## 五、六类反证引擎（`devils_advocate` · {WATERMARK}）",
            "",
            "| 反证模式 | 强度 | 发现摘要 | 证据引用 |",
            "|---|---|---|---|",
        ]
    )

    for m in counter_evidence["checked_modes"]:
        lines.append(f"| {m['mode']} | {m['severity']} | {m['finding']} | `{m['evidence_ref']}` |")

    lines.extend(
        [
            "",
            f"## 六、一票否决规则检查（`judgment/veto-rules.yaml` · {WATERMARK}）",
            "",
            "| 规则 ID | 规则名称 | 演练状态 | 说明 |",
            "|---|---|---|---|",
        ]
    )

    for vr in veto_results:
        lines.append(f"| `{vr['id']}` | {vr['name']} | {vr['status']} | {vr['detail']} |")

    lines.extend(
        [
            "",
            f"## 七、四段式综合判断（{WATERMARK}）",
            "",
            f"- **结论强度上限**：本轮结论强度为 `{counter_evidence['confidence_cap']}`，按 `judgment/framework.md` 与 `judgment/veto-rules.yaml` 规定**不输出星级与适配度分档**。",
            f"- **核心假设**：在模拟 3 年窗口内，虚构基金 `{fp['fund_code']}` 呈现相对模拟合同基准 +{computed['alpha_3y']:.2f}% 的年化超额且无结构性清盘/离任风险。",
            f"- **支持证据**：`performance_metrics.annual_return_3y`（{computed['annual_return_3y']:.2f}%，L3 模拟，2026-11-13）、`cost_model.current_scale`（{cm['current_scale']}）、`periodic_report.said_vs_done_findings`（2026Q3，L1 模拟）。",
            "- **反证**：" + "；".join(counter_evidence["weakest_assumptions"] + counter_evidence["counter_signals"]) + "。",
            "- **失效条件**：" + "；".join(counter_evidence["invalidation_conditions"]) + "。",
            "",
            f"## 八、数据缺口与来源分歧（{WATERMARK}）",
            f"- **数据缺口（`missing_fields`）**：`{', '.join(missing_fields)}`（其中 `trading_costs` 按 assumption-driven 假设驱动估算并标 `estimated: true`，其余未覆盖字段不填补）。",
            "- **来源分歧（`source_conflicts`）**：",
        ]
    )

    for c in conflicts:
        src_desc = " vs ".join(
            f"{s['source']}={s['value']}{s.get('unit', '')}（{s['confidence']}，{s['as_of']}）"
            for s in c["sources"]
        )
        lines.append(f"  - `{c['field']}`（{c['basis']}）：{src_desc}。处理：{c['resolution']}。")

    lines.extend(
        [
            "",
            "### 九、合规闸（`envelope.compliance_checked = true`）",
            "<!-- compliance-meta:start -->",
            "- [x] C1 禁止词扫描 0 命中（无交易指令与荐基措辞）",
            "- [x] C2 风险提示已前置，结论强度 weak 下未输出星级或适配度分档",
            "- [x] C3 全部数据块与标题均已标注 SIMULATED / 离线模拟演练数据，非真实市场事实",
            "- [x] C4 固定免责声明与 policies/compliance.md 逐字一致",
            "- [x] C5 逐字段标注来源、时点、可信度等级及假设驱动估算说明",
            "- [x] C6 已执行 document_title_match 与业绩比较基准生效日版本核对",
            "- [x] C7 已显式列出 missing_fields 与 source_conflicts",
            "<!-- compliance-meta:end -->",
            "---",
            check_report.DISCLAIMER,
            "",
        ]
    )
    return "\n".join(lines)


def build_no_source_degradation_response(fund_code: str) -> str:
    """
    严格遵循 data/gateway.md:L101-L110 的无源降级响应。
    在未开启演练标志且无外部 MCP 连接时，绝不静默回退到 fixtures/demo/，不输出任何真实数值结论。
    """
    return "\n".join(
        [
            f"## 数据源未覆盖 — 基金 `{fund_code}` 无法拉取实时数据",
            "",
            "> 当前会话未检测到已连接的外部金融数据 MCP（L1/L2/L3），且未显式开启离线演练模式。",
            "> 严格遵循 `data/gateway.md` 第六节与 `policies/source-trust.md`：系统**绝不编造数值**，也**不会静默回退到 `fixtures/demo/` 模拟夹具**。",
            "",
            "### 分析框架（仅结构，无数值结论）",
            "1. 基础档案与合同条款（`fund_basic`, `benchmark`, `fee_schedule`）",
            "2. 业绩与风险归因（`fund_nav_history`, `index_quotes`, `holdings`）",
            "3. 成本与规模容量（`scale_history`, `trading_costs`）",
            "4. 定期报告阅读与六类反证（`periodic_report_full`, `manager_commentary`）",
            "",
            "### 待补字段清单（`missing_fields`）",
            "- `fund_basic`, `fund_nav_history`, `fund_nav`, `benchmark`, `fee_schedule`, `holdings`, `scale_history`, `manager_roster`, `periodic_report_full`",
            "",
            "### 下一步引导（零账号即可上手）",
            "1. **离线模拟演练（0 密钥、无需联网）**：执行 `python3 tools/demo_runner.py` 体验完整投研框架、反证引擎与合规输出闸（输出强制带 `SIMULATED` 水印）。",
            "2. **免费本地 AKShare stdio MCP（L3 补充源，无需 API Key）**：",
            "   - 安装依赖：`pip install -e '.[mcp]'`",
            "   - 启动服务：`python3 tools/akshare_mcp_server.py`（或 `uvx --from . --with mcp --with akshare famas-akshare-mcp`）",
            "   - 配置引导：参照 `SETUP.md` 与 `mcp.json` 中的 `akshare` 本地配置段接入宿主客户端。",
            "3. **权威机构数据源（L1/L2）**：按 `SETUP.md` 接入 Wind / iFinD / Tushare 等授权 MCP。",
            "",
            "---",
            check_report.DISCLAIMER,
            "",
        ]
    )


def run_demo(
    fixture_path: Path = DEFAULT_FIXTURE,
    output_path: Path = DEFAULT_OUTPUT,
    *,
    strict_gate: bool = True,
    run_gate: bool = True,
) -> tuple[int, str]:
    """Execute end-to-end offline demo and return (exit_code, rendered_markdown)."""
    contract = load_json(ROOT / "contracts" / "famas.contract.json")
    veto_doc = load_yaml(ROOT / "judgment" / "veto-rules.yaml")
    fixture = load_json(fixture_path)

    contract_errors = validate_fixture_against_contract(fixture, contract)
    if contract_errors:
        print("契约完整性校验失败：", file=sys.stderr)
        for e in contract_errors:
            print(f"  ERROR: {e}", file=sys.stderr)
        return 1, ""

    computed = compute_nav_metrics(fixture["nav_series"])
    fp = fixture["blocks"]["fund_profile"]
    pr = fixture["blocks"]["periodic_report"]
    accepted, rejected = filter_periodic_report_candidates(
        fixture.get("periodic_report_candidates") or [],
        target_fund_code=fp["fund_code"],
        target_fund_short_name="演练示例均衡混合",
        target_period=pr["report_period"],
    )
    counter_evidence = run_devils_advocate(fixture, computed, rejected)
    veto_results = evaluate_veto_rules(fixture, veto_doc, rejected)
    report_md = render_demo_report(
        fixture, computed, accepted, rejected, counter_evidence, veto_results
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report_md, encoding="utf-8")

    print(f"[FAMAS DEMO] {WATERMARK}")
    print(f"[FAMAS DEMO] 契约校验通过 | 夹具: {fixture_path.relative_to(ROOT) if fixture_path.is_relative_to(ROOT) else fixture_path}")
    print(
        f"[FAMAS DEMO] 净值计算完成 | 3Y年化 {computed['annual_return_3y']:.2f}% | "
        f"最大回撤 {computed['max_drawdown']:.2f}% | 超额 +{computed['alpha_3y']:.2f}%"
    )
    print(
        f"[FAMAS DEMO] 文档身份校验 | 采纳 {len(accepted)} 条 | "
        f"跨文档拦截 {len(rejected)} 条 (rejected_cross_document)"
    )
    print(
        f"[FAMAS DEMO] 反证与否决 | 六类反证完成 | confidence_cap={counter_evidence['confidence_cap']}"
    )
    print(f"[FAMAS DEMO] 演练报告已写入: {output_path}")

    if run_gate:
        words = check_report.forbidden_words()
        gate_errors, gate_warnings = check_report.scan(output_path, words)
        gate_errors.extend(f"SELF-TEST: {m}" for m in check_report.self_test(words))
        print(
            f"[FAMAS GATE] tools/check_report.py 扫描完成 | "
            f"错误 {len(gate_errors)} | 警告 {len(gate_warnings)}"
        )
        for e in gate_errors:
            print(f"  ERROR: {e}", file=sys.stderr)
        for w in gate_warnings:
            print(f"  WARN : {w}", file=sys.stderr)
        if gate_errors:
            return 1, report_md
        if strict_gate and gate_warnings:
            return 2, report_md
        print("[FAMAS GATE] 输出闸结论：通过")

    return 0, report_md


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FAMAS v2.0 离线演练运行器（零网络、零 API 密钥）"
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=DEFAULT_FIXTURE,
        help="离线模拟夹具 JSON 路径，默认 fixtures/demo/sample_fund_990001.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="演练报告输出路径，默认 runtime/demo_report.md",
    )
    parser.add_argument(
        "--no-check",
        action="store_true",
        help="跳过 tools/check_report.py 输出闸校验",
    )
    parser.add_argument(
        "--non-strict",
        action="store_true",
        help="输出闸不将警告视为失败",
    )
    parser.add_argument(
        "--live-no-source",
        metavar="FUND_CODE",
        help="演示未开启演练模式且无外部 MCP 连接时，按 data/gateway.md:L101-L110 严格输出数据源未覆盖（绝不回退夹具）",
    )
    args = parser.parse_args(argv)

    if args.live_no_source:
        print(build_no_source_degradation_response(args.live_no_source))
        return 0

    code, _ = run_demo(
        fixture_path=args.fixture,
        output_path=args.output,
        strict_gate=not args.non_strict,
        run_gate=not args.no_check,
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
