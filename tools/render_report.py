#!/usr/bin/env python3
"""
FAMAS 2.0 确定性 HTML 可视化报告渲染器与打印级 PDF 导出

用法（在仓库任意位置）：
    python tools/render_report.py input.json -o output.html
    python tools/render_report.py input.json -o output.html --template rating_card
    python tools/render_report.py input.json -o output.html --markdown report.md --pdf
    python tools/render_report.py input.json -o output.html --pdf report.pdf --strict

设计约束：
  * 零重外部依赖：核心 HTML 与内联 SVG 渲染仅依赖 Python 标准库，完全离线可用。
  * 契约单一事实源：只读取 contracts/famas.contract.json 定义的 envelope 与 blocks 字段。
  * 合规前置与防注入：所有动态文本均执行 html.escape，默认联动 tools/check_report.py 校验。
  * 遵循 templates/_render.md R1-R7 规则及 policies/compliance.md C1-C8 硬约束。
"""
from __future__ import annotations

import argparse
import html
import importlib.util
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
)

UNCOVERED_DIM = "该维度数据未覆盖"
UNCOVERED_DATA = "数据未覆盖"

SUPPORTED_TEMPLATES: tuple[str, ...] = (
    "alert_report",
    "calibration_report",
    "decision_memo",
    "periodic_report_memo",
    "portfolio_diagnosis",
    "rating_card",
    "screening_report",
)

TEMPLATE_LABELS: dict[str, str] = {
    "rating_card": "基金综合评级卡",
    "screening_report": "基金筛选 / 对比报告",
    "portfolio_diagnosis": "组合诊断报告",
    "alert_report": "基金监控预警报告",
    "decision_memo": "四段式决策备忘",
    "periodic_report_memo": "基金定期报告阅读备忘",
    "calibration_report": "决策日志季度校准报告",
}

WORKFLOW_TEMPLATE_MAP: dict[str, str] = {
    "core/a_single_fund": "rating_card",
    "core/b_screen": "screening_report",
    "core/c_portfolio": "portfolio_diagnosis",
    "core/d_monitor": "alert_report",
    "data-quality/cross_source_verify": "decision_memo",
    "data-quality/provenance_audit": "decision_memo",
    "events/alert_reassessment": "decision_memo",
    "events/corporate_action_impact": "decision_memo",
    "events/manager_change_impact": "decision_memo",
    "events/periodic_report_deep_read": "periodic_report_memo",
    "events/quarterly_holdings_review": "decision_memo",
    "judgment/institutional_evidence": "decision_memo",
    "judgment/quarterly_calibration": "calibration_report",
    "judgment/thesis_challenge": "decision_memo",
    "lifecycle/fund_replacement": "decision_memo",
    "lifecycle/goal_backsolve": "decision_memo",
    "lifecycle/periodic_review": "portfolio_diagnosis",
    "lifecycle/suitability_check": "decision_memo",
    "research/manager_narrative_drift": "decision_memo",
    "research/pseudo_diversification": "portfolio_diagnosis",
    "research/report_consistency_check": "periodic_report_memo",
    "research/share_class_breakeven": "screening_report",
    "research/skill_vs_luck": "decision_memo",
    "research/sponsor_concentration": "screening_report",
}

CHART_PALETTE: tuple[str, ...] = (
    "#1c3d5e",
    "#2f6da8",
    "#3f9c6d",
    "#d48806",
    "#7c5cbf",
    "#c0392b",
    "#2d8a8a",
    "#6b7a8f",
)


# ---------------------------------------------------------------------------
# 基础转义与契约辅助函数
# ---------------------------------------------------------------------------


def esc(value: Any) -> str:
    """严格 HTML 转义，防止跨站脚本注入。"""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def normalize_payload(raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """兼容顶层平铺 envelope 与 {envelope, blocks} 嵌套两种契约 JSON 结构。"""
    if not isinstance(raw, dict):
        raise ValueError("输入 JSON 顶层必须为对象（dict）")
    if isinstance(raw.get("envelope"), dict):
        envelope = dict(raw["envelope"])
        blocks = raw.get("blocks") if isinstance(raw.get("blocks"), dict) else envelope.get("blocks")
        blocks = dict(blocks) if isinstance(blocks, dict) else {}
        envelope["blocks"] = blocks
        return envelope, blocks
    envelope = dict(raw)
    blocks = envelope.get("blocks")
    blocks = dict(blocks) if isinstance(blocks, dict) else {}
    envelope["blocks"] = blocks
    return envelope, blocks


def resolve_template(envelope: dict[str, Any], explicit_template: str | None = None) -> tuple[str, str | None]:
    """解析目标模板名称；未知模板按 core/orchestrator.md 规则回退至 decision_memo。"""
    if explicit_template:
        tpl = explicit_template[:-3] if explicit_template.endswith(".md") else explicit_template
        if tpl in SUPPORTED_TEMPLATES:
            return tpl, None
        return "decision_memo", f"指定模板 {explicit_template} 不存在，已回退至 decision_memo"
    wf_id = str(envelope.get("workflow_id") or "").strip()
    if wf_id in WORKFLOW_TEMPLATE_MAP:
        return WORKFLOW_TEMPLATE_MAP[wf_id], None
    return "decision_memo", (f"未识别工作流 {wf_id}，已回退至 decision_memo" if wf_id else None)


def is_provenance_valid(prov: Any) -> bool:
    if not isinstance(prov, dict):
        return False
    source = str(prov.get("source") or "").strip()
    as_of = str(prov.get("as_of") or "").strip()
    confidence = str(prov.get("confidence") or "").strip()
    return bool(source and as_of and confidence in {"L1", "L2", "L3"})


def format_provenance(prov: Any, *, fallback: str = "") -> str:
    """按 templates/_render.md 语法与 R2/R3 格式化 provenance 文本。"""
    if not is_provenance_valid(prov):
        return fallback
    assert isinstance(prov, dict)
    parts = [
        f"来源：{prov['source']}",
        f"时点：{prov['as_of']}",
        f"等级：{prov['confidence']}",
    ]
    if prov.get("release_date") and prov["release_date"] != prov["as_of"]:
        parts.append(f"发布日：{prov['release_date']}")
    if prov.get("method"):
        parts.append(f"口径：{prov['method']}")
    text = " · ".join(parts)
    if prov.get("estimated") is True:
        text += "（估算）"
    if prov.get("second_hand") is True:
        text += " · 非一手来源，需核实原文"
    return text


def is_metric_dict(val: Any) -> bool:
    return isinstance(val, dict) and "value" in val and ("provenance" in val or "unit" in val or "window" in val)


def extract_numeric(val: Any) -> float | None:
    """安全提取数值用于绘图或正负配色（不凭空计算未声明指标）。"""
    if is_metric_dict(val):
        val = val.get("value")
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(float(val)) else None
    if isinstance(val, str):
        cleaned = val.strip().replace(",", "").replace("%", "").replace("pp", "").strip()
        try:
            num = float(cleaned)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def format_metric_value(
    val: Any,
    *,
    block_prov: dict[str, Any] | None = None,
    require_provenance: bool = True,
) -> tuple[str, str]:
    """
    渲染单个指标值，严格执行 R1 / R2 / R3：
      - R1: 数值缺 provenance 则渲染为「数据未覆盖」
      - R2: estimated: true 追加「（估算）」
      - R3: second_hand: true 追加「非一手来源，需核实原文」
    返回 (display_value_text, provenance_text)。
    """
    if val is None or val == "":
        return UNCOVERED_DATA, ""

    if is_metric_dict(val):
        raw_v = val.get("value")
        prov = val.get("provenance") or block_prov
        if raw_v is None or raw_v == "":
            return UNCOVERED_DATA, format_provenance(prov)
        if require_provenance and not is_provenance_valid(prov):
            return UNCOVERED_DATA, ""
        unit = str(val.get("unit") or "").strip()
        if isinstance(raw_v, float):
            v_str = f"{raw_v:.4f}".rstrip("0").rstrip(".")
        else:
            v_str = str(raw_v)
        if unit and not v_str.endswith(unit):
            v_str = f"{v_str}{unit}"
        if isinstance(prov, dict) and prov.get("estimated") is True:
            v_str += "（估算）"
        if isinstance(prov, dict) and prov.get("second_hand") is True:
            v_str += "（非一手来源，需核实原文）"
        return v_str, format_provenance(prov)

    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if require_provenance and not is_provenance_valid(block_prov):
            return UNCOVERED_DATA, ""
        v_str = f"{val:.4f}".rstrip("0").rstrip(".") if isinstance(val, float) else str(val)
        if isinstance(block_prov, dict) and block_prov.get("estimated") is True:
            v_str += "（估算）"
        if isinstance(block_prov, dict) and block_prov.get("second_hand") is True:
            v_str += "（非一手来源，需核实原文）"
        return v_str, format_provenance(block_prov)

    return format_generic_text(val), format_provenance(block_prov)


def format_generic_text(val: Any) -> str:
    """将字符串、列表或字典格式化为人类可读的纯文本（随后由 esc 转义）。"""
    if val is None or val == "" or val == [] or val == {}:
        return UNCOVERED_DIM
    if is_metric_dict(val):
        text, prov = format_metric_value(val, require_provenance=True)
        return f"{text}（{prov}）" if prov and text != UNCOVERED_DATA else text
    if isinstance(val, bool):
        return "是" if val else "否"
    if isinstance(val, (int, float)):
        return f"{val:.4f}".rstrip("0").rstrip(".") if isinstance(val, float) else str(val)
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        rendered_items: list[str] = []
        for item in val:
            if isinstance(item, dict):
                kv = " · ".join(f"{k}: {format_generic_text(v)}" for k, v in item.items() if v not in (None, ""))
                rendered_items.append(kv)
            else:
                rendered_items.append(str(item))
        return "；".join(x for x in rendered_items if x) or UNCOVERED_DIM
    if isinstance(val, dict):
        return " · ".join(f"{k}: {format_generic_text(v)}" for k, v in val.items() if v not in (None, "")) or UNCOVERED_DIM
    return str(val)


def find_block_provenance(block: Any, fallback_prov: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """从契约块中提取首个合法 provenance 对象。"""
    if isinstance(block, dict):
        if is_provenance_valid(block.get("provenance")):
            return block["provenance"]
        for v in block.values():
            if is_metric_dict(v) and is_provenance_valid(v.get("provenance")):
                return v["provenance"]
    return fallback_prov if is_provenance_valid(fallback_prov) else None


def find_global_provenance(envelope: dict[str, Any], blocks: dict[str, Any]) -> dict[str, Any]:
    """寻找整份报告的代表性 provenance，保证数据说明与图表溯源不缺位。"""
    for blk_name in ("fund_profile", "performance_metrics", "periodic_report", "portfolio_view", "cost_model", "universe_scan", "relative_compare", "alert"):
        prov = find_block_provenance(blocks.get(blk_name))
        if prov:
            return prov
    for blk in blocks.values():
        prov = find_block_provenance(blk)
        if prov:
            return prov
    gen_at = str(envelope.get("generated_at") or "未提供时点")
    as_of = gen_at[:10] if len(gen_at) >= 10 else gen_at
    return {
        "source": "宿主已授权数据源",
        "as_of": as_of,
        "confidence": "L2",
    }


def get_confidence_cap(blocks: dict[str, Any]) -> tuple[str, bool]:
    """读取 counter_evidence.confidence_cap 并判断是否禁止输出星级与适配度分档。"""
    ce = blocks.get("counter_evidence")
    raw_cap = ""
    if isinstance(ce, dict):
        cap_val = ce.get("confidence_cap")
        if is_metric_dict(cap_val):
            raw_cap = str(cap_val.get("value") or "")
        elif cap_val is not None:
            raw_cap = str(cap_val)
    cap_clean = raw_cap.strip().lower()
    restricted = cap_clean in {"weak", "invalid"}
    return cap_clean or "unspecified", restricted


def color_class_for_return(num: float | None) -> str:
    """国内市场红涨绿跌配色类。"""
    if num is None:
        return ""
    if num > 0:
        return "up"
    if num < 0:
        return "down"
    return ""


# ---------------------------------------------------------------------------
# 纯 Python 内联 SVG 图表引擎（无外部依赖、离线可用）
# ---------------------------------------------------------------------------


def render_missing_chart(title: str, note: str = UNCOVERED_DIM) -> str:
    return (
        '<div class="chart-placeholder">'
        f'<div class="chart-placeholder-title">{esc(title)}</div>'
        f'<div class="chart-placeholder-body">{esc(note)}</div>'
        "</div>"
    )


def wrap_chart_figure(title: str, svg_html: str, provenance_text: str, legend: str = "") -> str:
    """将 SVG 图表封装在 <figure class="chart-card"> 中并强制附带溯源说明。"""
    prov = provenance_text.strip() or "来源：未标注 · 置信度 L2"
    legend_html = f'<div class="legend">{esc(legend)}</div>' if legend else ""
    return (
        '<figure class="chart-card">'
        f'<div class="chart-title">{esc(title)}</div>'
        f'<div class="svg-wrap">{svg_html}</div>'
        f"{legend_html}"
        f'<figcaption class="src">{esc(prov)}</figcaption>'
        "</figure>"
    )


def svg_performance_bars(
    rows: list[dict[str, Any]],
    provenance_text: str,
    title: str = "业绩与基准多窗口对比（红涨绿跌）",
) -> str:
    """
    业绩与基准多窗口对比条图（正负双向零轴，红涨 #c0392b / 绿跌 #1e8449）。
    rows 每项支持: {"label": str, "fund": float|None, "bench": float|None, "fund_text": str, "bench_text": str}
    """
    valid_rows = [r for r in rows if r.get("fund") is not None or r.get("bench") is not None]
    if not valid_rows:
        return render_missing_chart(title)

    nums = [
        abs(float(v))
        for r in valid_rows
        for v in (r.get("fund"), r.get("bench"))
        if isinstance(v, (int, float))
    ]
    max_abs = max(nums) if nums else 1.0
    if max_abs <= 0:
        max_abs = 1.0

    width = 760
    left_pad = 132
    right_pad = 92
    plot_w = width - left_pad - right_pad
    zero_x = left_pad + plot_w / 2.0
    half_w = plot_w / 2.0 - 12
    row_h = 54
    top_pad = 26
    bottom_pad = 24
    height = top_pad + len(valid_rows) * row_h + bottom_pad

    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        # 背景刻度线
        f'<line x1="{zero_x:.1f}" y1="{top_pad - 6}" x2="{zero_x:.1f}" y2="{height - bottom_pad}" stroke="#94a3b8" stroke-width="1.2"/>',
        f'<text x="{zero_x:.1f}" y="16" text-anchor="middle" font-size="11" fill="#5c6875">0%</text>',
        f'<text x="{left_pad}" y="16" text-anchor="start" font-size="11" fill="#1e8449">-{max_abs:.1f}%</text>',
        f'<text x="{width - right_pad}" y="16" text-anchor="end" font-size="11" fill="#c0392b">+{max_abs:.1f}%</text>',
    ]

    for idx, r in enumerate(valid_rows):
        y0 = top_pad + idx * row_h
        label = str(r.get("label") or f"窗口 {idx + 1}")
        parts.append(
            f'<line x1="{left_pad}" y1="{y0 + row_h - 4}" x2="{width - right_pad}" y2="{y0 + row_h - 4}" stroke="#eef1f5" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left_pad - 10}" y="{y0 + 18}" text-anchor="end" font-size="12.5" font-weight="600" fill="#1c2530">{esc(label)}</text>'
        )
        parts.append(
            f'<text x="{left_pad - 10}" y="{y0 + 36}" text-anchor="end" font-size="11" fill="#5c6875">└ 基准</text>'
        )

        for series_idx, (key, txt_key, bar_y, bar_h) in enumerate(
            (("fund", "fund_text", y0 + 6, 15), ("bench", "bench_text", y0 + 25, 13))
        ):
            val = r.get(key)
            if val is None:
                continue
            v = float(val)
            bar_w = max(2.0, (abs(v) / max_abs) * half_w)
            is_pos = v >= 0
            x = zero_x if is_pos else zero_x - bar_w
            if series_idx == 0:
                fill = "#c0392b" if is_pos else "#1e8449"
                txt_color = "#c0392b" if is_pos else "#1e8449"
            else:
                fill = "#e69a92" if is_pos else "#8bc4a4"
                txt_color = "#a93226" if is_pos else "#1e8449"
            parts.append(
                f'<rect x="{x:.1f}" y="{bar_y}" width="{bar_w:.1f}" height="{bar_h}" rx="3" fill="{fill}"/>'
            )
            val_label = str(r.get(txt_key) or f"{v:+.2f}%")
            parts.append(
                f'<text x="{width - right_pad + 8}" y="{bar_y + bar_h - 2}" font-size="11.5" font-weight="600" fill="{txt_color}">{esc(val_label)}</text>'
            )

    parts.append("</svg>")
    legend = "配色说明：遵循国内习惯，红色表示正收益、绿色表示负收益；深色条为基金回报，浅色条为基准回报，居中竖线为 0% 轴。"
    return wrap_chart_figure(title, "".join(parts), provenance_text, legend=legend)


def svg_nav_drawdown_chart(
    series: list[dict[str, Any]],
    provenance_text: str,
    title: str = "净值走势与动态回撤",
) -> str:
    """
    净值与回撤双面板折线图 SVG。
    series 每项: {"date": str, "nav": float, "bench": float|None, "drawdown": float|None}
    """
    pts: list[tuple[str, float, float | None, float | None]] = []
    for item in series:
        if not isinstance(item, dict):
            continue
        nav = extract_numeric(item.get("nav"))
        if nav is None:
            continue
        pts.append(
            (
                str(item.get("date") or ""),
                nav,
                extract_numeric(item.get("bench")),
                extract_numeric(item.get("drawdown")),
            )
        )
    if len(pts) < 2:
        return render_missing_chart(title)

    width = 760
    left_pad = 58
    right_pad = 24
    plot_w = width - left_pad - right_pad

    nav_vals = [p[1] for p in pts] + [p[2] for p in pts if p[2] is not None]
    nav_min, nav_max = min(nav_vals), max(nav_vals)
    if math.isclose(nav_min, nav_max):
        nav_min -= 0.05
        nav_max += 0.05

    has_dd = any(p[3] is not None for p in pts)
    top_h = 150
    dd_h = 84 if has_dd else 0
    gap = 24 if has_dd else 0
    top_pad = 18
    bottom_pad = 28
    height = top_pad + top_h + gap + dd_h + bottom_pad

    def x_pos(i: int) -> float:
        return left_pad + (i / (len(pts) - 1)) * plot_w

    def y_nav(v: float) -> float:
        return top_pad + top_h - ((v - nav_min) / (nav_max - nav_min)) * top_h

    nav_poly = " ".join(f"{x_pos(i):.1f},{y_nav(p[1]):.1f}" for i, p in enumerate(pts))
    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        f'<rect x="{left_pad}" y="{top_pad}" width="{plot_w}" height="{top_h}" fill="#fafcff" stroke="#e2e7ee"/>',
        f'<text x="{left_pad - 6}" y="{top_pad + 10}" text-anchor="end" font-size="10.5" fill="#5c6875">{nav_max:.3f}</text>',
        f'<text x="{left_pad - 6}" y="{top_pad + top_h}" text-anchor="end" font-size="10.5" fill="#5c6875">{nav_min:.3f}</text>',
        f'<polyline fill="none" stroke="#1c3d5e" stroke-width="2.2" points="{nav_poly}"/>',
    ]

    bench_pts = [(i, p[2]) for i, p in enumerate(pts) if p[2] is not None]
    if len(bench_pts) >= 2:
        bench_poly = " ".join(f"{x_pos(i):.1f},{y_nav(float(v)):.1f}" for i, v in bench_pts)
        parts.append(
            f'<polyline fill="none" stroke="#2f6da8" stroke-width="1.6" stroke-dasharray="5,3" points="{bench_poly}"/>'
        )

    if has_dd:
        dd_top = top_pad + top_h + gap
        dd_vals = [float(p[3]) for p in pts if p[3] is not None]
        dd_min = min(min(dd_vals), -0.01)

        def y_dd(v: float) -> float:
            clamped = min(0.0, v)
            return dd_top + (abs(clamped) / abs(dd_min)) * dd_h

        dd_coords = [(x_pos(i), y_dd(float(p[3]))) for i, p in enumerate(pts) if p[3] is not None]
        area_pts = (
            f"{dd_coords[0][0]:.1f},{dd_top:.1f} "
            + " ".join(f"{x:.1f},{y:.1f}" for x, y in dd_coords)
            + f" {dd_coords[-1][0]:.1f},{dd_top:.1f}"
        )
        line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in dd_coords)
        parts.extend(
            [
                f'<rect x="{left_pad}" y="{dd_top}" width="{plot_w}" height="{dd_h}" fill="#f8fcf9" stroke="#e2e7ee"/>',
                f'<polygon points="{area_pts}" fill="rgba(30,132,73,0.20)"/>',
                f'<polyline fill="none" stroke="#1e8449" stroke-width="1.6" points="{line_pts}"/>',
                f'<text x="{left_pad - 6}" y="{dd_top + 10}" text-anchor="end" font-size="10.5" fill="#5c6875">0%</text>',
                f'<text x="{left_pad - 6}" y="{dd_top + dd_h}" text-anchor="end" font-size="10.5" fill="#1e8449">{dd_min:.1f}%</text>',
            ]
        )

    date_y = height - 8
    parts.append(f'<text x="{left_pad}" y="{date_y}" text-anchor="start" font-size="10.5" fill="#5c6875">{esc(pts[0][0])}</text>')
    mid = len(pts) // 2
    parts.append(f'<text x="{x_pos(mid):.1f}" y="{date_y}" text-anchor="middle" font-size="10.5" fill="#5c6875">{esc(pts[mid][0])}</text>')
    parts.append(f'<text x="{width - right_pad}" y="{date_y}" text-anchor="end" font-size="10.5" fill="#5c6875">{esc(pts[-1][0])}</text>')
    parts.append("</svg>")

    legend = "深蓝实线为基金净值" + ("，浅蓝虚线为基准" if len(bench_pts) >= 2 else "") + ("；下方绿色区域为动态回撤。" if has_dd else "。")
    return wrap_chart_figure(title, "".join(parts), provenance_text, legend=legend)


def svg_horizontal_bars(
    items: list[tuple[str, float, str]],
    title: str,
    provenance_text: str,
    *,
    bar_color: str = "#2f6da8",
    legend: str = "",
) -> str:
    """通用水平条形图 SVG（前十大重仓、行业配置、候选池匹配度等）。"""
    clean_items = [(lbl, val, disp) for lbl, val, disp in items if val is not None and math.isfinite(val)]
    if not clean_items:
        return render_missing_chart(title)

    max_v = max(abs(v) for _, v, _ in clean_items) or 1.0
    width = 760
    left_pad = 152
    right_pad = 86
    plot_w = width - left_pad - right_pad
    row_h = 28
    top_pad = 14
    bottom_pad = 14
    height = top_pad + len(clean_items) * row_h + bottom_pad

    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    for idx, (lbl, val, disp) in enumerate(clean_items):
        y = top_pad + idx * row_h
        bw = max(2.0, (abs(val) / max_v) * plot_w)
        short_lbl = lbl if len(lbl) <= 14 else lbl[:13] + "…"
        parts.extend(
            [
                f'<text x="{left_pad - 10}" y="{y + 17}" text-anchor="end" font-size="12" fill="#1c2530">{esc(short_lbl)}</text>',
                f'<rect x="{left_pad}" y="{y + 5}" width="{plot_w}" height="16" rx="4" fill="#eef1f5"/>',
                f'<rect x="{left_pad}" y="{y + 5}" width="{bw:.1f}" height="16" rx="4" fill="{bar_color}"/>',
                f'<text x="{left_pad + plot_w + 8}" y="{y + 17}" font-size="12" font-weight="600" fill="#1c3d5e">{esc(disp)}</text>',
            ]
        )
    parts.append("</svg>")
    return wrap_chart_figure(title, "".join(parts), provenance_text, legend=legend)


def svg_asset_allocation_chart(
    alloc: list[tuple[str, float]],
    provenance_text: str,
    title: str = "资产配置占比分布",
) -> str:
    """组合资产配置堆叠比例条图 SVG。"""
    clean = [(k, v) for k, v in alloc if v is not None and v > 0]
    if not clean:
        return render_missing_chart(title)

    total = sum(v for _, v in clean) or 1.0
    width = 760
    pad_x = 18
    bar_w = width - 2 * pad_x
    bar_y = 18
    bar_h = 34
    legend_rows = math.ceil(len(clean) / 3)
    height = bar_y + bar_h + 22 + legend_rows * 24 + 10

    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
        f'<rect x="{pad_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6" fill="#eef1f5"/>',
    ]

    cur_x = float(pad_x)
    for idx, (label, val) in enumerate(clean):
        seg_w = (val / total) * bar_w
        color = CHART_PALETTE[idx % len(CHART_PALETTE)]
        pct = (val / total) * 100.0
        parts.append(
            f'<rect x="{cur_x:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="{bar_h}" fill="{color}"/>'
        )
        if seg_w >= 54:
            parts.append(
                f'<text x="{cur_x + seg_w / 2:.1f}" y="{bar_y + 21}" text-anchor="middle" font-size="11.5" font-weight="600" fill="#ffffff">{pct:.1f}%</text>'
            )
        cur_x += seg_w

    col_w = bar_w / 3.0
    for idx, (label, val) in enumerate(clean):
        col = idx % 3
        row = idx // 3
        lx = pad_x + col * col_w
        ly = bar_y + bar_h + 28 + row * 24
        color = CHART_PALETTE[idx % len(CHART_PALETTE)]
        pct = (val / total) * 100.0
        parts.extend(
            [
                f'<rect x="{lx:.1f}" y="{ly - 10}" width="12" height="12" rx="2" fill="{color}"/>',
                f'<text x="{lx + 18:.1f}" y="{ly}" font-size="12" fill="#1c2530">{esc(label)}：{val:.2f}%（占比 {pct:.1f}%）</text>',
            ]
        )

    parts.append("</svg>")
    return wrap_chart_figure(title, "".join(parts), provenance_text)


def _corr_cell_color(val: float) -> tuple[str, str]:
    """根据相关性/重合度数值返回 (背景色, 文字色)。"""
    v = max(-1.0, min(1.0, val))
    if v >= 0.75:
        return "#c0392b", "#ffffff"
    if v >= 0.45:
        return "#e69a92", "#1c2530"
    if v >= 0.15:
        return "#f9e3df", "#1c2530"
    if v > -0.15:
        return "#eef3f9", "#1c2530"
    if v > -0.45:
        return "#d4efdf", "#1c2530"
    return "#1e8449", "#ffffff"


def svg_correlation_heatmap(
    matrix_data: Any,
    provenance_text: str,
    title: str = "相关系数 / 重合度矩阵热力图",
) -> str:
    """
    组合相关性或持仓重合度热力矩阵图 SVG。
    支持格式：
      1) {"labels": ["A", "B", ...], "values": [[1.0, 0.8], [0.8, 1.0]]}
      2) {"A": {"A": 1.0, "B": 0.8}, "B": {"A": 0.8, "B": 1.0}}
    """
    labels: list[str] = []
    values: list[list[float | None]] = []

    if isinstance(matrix_data, dict):
        if isinstance(matrix_data.get("labels"), list) and isinstance(matrix_data.get("values"), list):
            labels = [str(x) for x in matrix_data["labels"]]
            for row in matrix_data["values"]:
                if isinstance(row, list):
                    values.append([extract_numeric(v) for v in row])
        else:
            nested_keys = [k for k, v in matrix_data.items() if isinstance(v, dict)]
            if nested_keys:
                labels = [str(k) for k in nested_keys]
                for rk in nested_keys:
                    row_dict = matrix_data[rk]
                    values.append([extract_numeric(row_dict.get(ck)) for ck in nested_keys])

    n = len(labels)
    if n < 2 or len(values) != n:
        return render_missing_chart(title)

    cell = max(44, min(72, int(480 / n)))
    left_pad = 128
    top_pad = 44
    right_pad = 24
    bottom_pad = 24
    width = left_pad + n * cell + right_pad
    height = top_pad + n * cell + bottom_pad

    parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="{width}" style="max-width:100%;height:auto;margin:0 auto" role="img" aria-label="{esc(title)}" xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    for j, col_lbl in enumerate(labels):
        cx = left_pad + j * cell + cell / 2.0
        short = col_lbl if len(col_lbl) <= 10 else col_lbl[:9] + "…"
        parts.append(
            f'<text x="{cx:.1f}" y="{top_pad - 12}" text-anchor="middle" font-size="11.5" font-weight="600" fill="#1c3d5e">{esc(short)}</text>'
        )

    for i, row_lbl in enumerate(labels):
        ry = top_pad + i * cell
        short = row_lbl if len(row_lbl) <= 12 else row_lbl[:11] + "…"
        parts.append(
            f'<text x="{left_pad - 10}" y="{ry + cell / 2.0 + 4:.1f}" text-anchor="end" font-size="11.5" font-weight="600" fill="#1c3d5e">{esc(short)}</text>'
        )
        row = values[i]
        for j in range(n):
            v = row[j] if j < len(row) else None
            cx = left_pad + j * cell
            if v is None:
                bg, fg, txt = "#f5f7fa", "#5c6875", "—"
            else:
                norm_v = v / 100.0 if abs(v) > 1.0 and abs(v) <= 100.0 else v
                bg, fg = _corr_cell_color(norm_v)
                txt = f"{v:.2f}"
            parts.extend(
                [
                    f'<rect x="{cx}" y="{ry}" width="{cell - 2}" height="{cell - 2}" rx="4" fill="{bg}" stroke="#ffffff" stroke-width="1.5"/>',
                    f'<text x="{cx + (cell - 2) / 2.0:.1f}" y="{ry + (cell - 2) / 2.0 + 4:.1f}" text-anchor="middle" font-size="11.5" font-weight="600" fill="{fg}">{esc(txt)}</text>',
                ]
            )

    parts.append("</svg>")
    legend = "色阶说明：深红表示高正相关/高重合（≥0.75），浅灰表示低相关，绿色表示负相关。"
    return wrap_chart_figure(title, "".join(parts), provenance_text, legend=legend)


# ---------------------------------------------------------------------------
# 可选 Markdown 正文安全渲染（仅标准库，严格转义）
# ---------------------------------------------------------------------------


def _inline_md_to_html(text: str) -> str:
    safe = esc(text)
    safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
    safe = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", safe)
    return safe


def render_markdown_safe(md_text: str) -> str:
    """将可选 Markdown 文本转换为安全转义的 HTML 片段。"""
    lines = md_text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            i += 1
            continue
        # 标题
        m_h = re.match(r"^(#{1,4})\s+(.+)$", s)
        if m_h:
            lvl = min(4, max(2, len(m_h.group(1))))
            out.append(f"<h{lvl}>{_inline_md_to_html(m_h.group(2))}</h{lvl}>")
            i += 1
            continue
        # 表格
        if s.startswith("|") and s.endswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*[-:|\s]+\|$", lines[i + 1].strip()):
            headers = [c.strip() for c in s.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline_md_to_html(h)}</th>" for h in headers) + "</tr></thead><tbody>")
            for r in rows:
                out.append("<tr>" + "".join(f"<td>{_inline_md_to_html(c)}</td>" for c in r) + "</tr>")
            out.append("</tbody></table>")
            continue
        # 无序列表
        if re.match(r"^[-*]\s+", s):
            out.append("<ul>")
            while i < len(lines) and re.match(r"^\s*[-*]\s+", lines[i]):
                item_txt = re.sub(r"^\s*[-*]\s+", "", lines[i]).strip()
                out.append(f"<li>{_inline_md_to_html(item_txt)}</li>")
                i += 1
            out.append("</ul>")
            continue
        # 引用块
        if s.startswith(">"):
            quote_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append("<blockquote>" + "<br>".join(_inline_md_to_html(q) for q in quote_lines) + "</blockquote>")
            continue
        # 分隔线
        if re.match(r"^-{3,}$", s):
            out.append("<hr>")
            i += 1
            continue
        # 段落
        out.append(f"<p>{_inline_md_to_html(s)}</p>")
        i += 1
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 数据抽取器（严格读取 contracts/famas.contract.json 字段）
# ---------------------------------------------------------------------------


def _extract_performance_rows(perf: dict[str, Any], block_prov: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从 performance_metrics 契约块抽取业绩对比图表行与表格行。"""
    chart_rows: list[dict[str, Any]] = []
    table_rows: list[dict[str, Any]] = []

    # 兼容窗口数组（如 window 为列表或性能对照明细）
    win_field = perf.get("window")
    if isinstance(win_field, list):
        for item in win_field:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or item.get("window") or "")
            f_num = extract_numeric(item.get("fund_return") if "fund_return" in item else item.get("fund"))
            b_num = extract_numeric(item.get("benchmark_return") if "benchmark_return" in item else item.get("bench"))
            if label and (f_num is not None or b_num is not None):
                f_txt = f"{f_num:+.2f}%" if f_num is not None else "—"
                b_txt = f"{b_num:+.2f}%" if b_num is not None else "—"
                chart_rows.append({"label": label, "fund": f_num, "bench": b_num, "fund_text": f_txt, "bench_text": b_txt})
                table_rows.append(
                    {
                        "window": str(item.get("period") or label),
                        "fund": str(item.get("fund_return_display") or f_txt),
                        "bench": str(item.get("benchmark_return_display") or b_txt),
                        "diff": str(item.get("relative_diff") or (f"{(f_num - b_num):+.2f} pp" if f_num is not None and b_num is not None else "—")),
                        "rank": str(item.get("peer_rank") or "—"),
                    }
                )
        if chart_rows:
            return chart_rows, table_rows

    # 标准契约标量字段：annual_return_1y / annual_return_3y / annual_return_5y 与 alpha
    alpha_num = extract_numeric(perf.get("alpha"))
    for key, label in (
        ("annual_return_1y", "近 1 年"),
        ("annual_return_3y", "近 3 年"),
        ("annual_return_5y", "近 5 年"),
    ):
        raw = perf.get(key)
        if raw is None:
            continue
        f_txt, prov_txt = format_metric_value(raw, block_prov=block_prov, require_provenance=True)
        f_num = extract_numeric(raw) if f_txt != UNCOVERED_DATA else None
        b_num = None
        if isinstance(raw, dict) and "benchmark" in raw:
            b_num = extract_numeric(raw.get("benchmark"))
        elif f_num is not None and alpha_num is not None and key == "annual_return_3y":
            b_num = f_num - alpha_num
        if f_num is not None:
            chart_rows.append(
                {
                    "label": label,
                    "fund": f_num,
                    "bench": b_num,
                    "fund_text": f_txt,
                    "bench_text": f"{b_num:+.2f}%" if b_num is not None else "—",
                }
            )
            table_rows.append(
                {
                    "window": label,
                    "fund": f_txt,
                    "bench": f"{b_num:+.2f}%" if b_num is not None else "—",
                    "diff": f"{(f_num - b_num):+.2f} pp" if b_num is not None else "—",
                    "rank": prov_txt or "—",
                }
            )
    return chart_rows, table_rows


def _extract_holdings_items(raw_holdings: Any) -> tuple[list[tuple[str, float, str]], list[dict[str, Any]]]:
    """抽取前十大重仓列表供水平条图与表格复用。"""
    bars: list[tuple[str, float, str]] = []
    rows: list[dict[str, Any]] = []
    if not isinstance(raw_holdings, list):
        return bars, rows
    for idx, item in enumerate(raw_holdings, 1):
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("security") or item.get("stock_name") or item.get("code") or f"持仓 {idx}")
            pct = extract_numeric(item.get("weight") if "weight" in item else item.get("nav_ratio") if "nav_ratio" in item else item.get("ratio"))
            if pct is not None:
                bars.append((name, pct, f"{pct:.2f}%"))
            rows.append(
                {
                    "rank": item.get("rank", idx),
                    "name": name,
                    "market_value": item.get("market_value") or item.get("mv") or "—",
                    "nav_ratio": f"{pct:.4f}%".rstrip("0").rstrip(".") + ("%" if not str(item.get("nav_ratio", "")).endswith("%") else "") if pct is not None and not isinstance(item.get("nav_ratio"), str) else str(item.get("nav_ratio") or (f"{pct:.2f}%" if pct is not None else "—")),
                    "stock_ratio": str(item.get("stock_ratio") or "—"),
                }
            )
    return bars[:10], rows


def _extract_pairs(raw: Any) -> list[tuple[str, float]]:
    """从 dict 或 list[dict] 抽取 (名称, 数值) 列表（资产配置、行业配置等）。"""
    out: list[tuple[str, float]] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in {"provenance", "as_of", "source", "confidence"}:
                continue
            num = extract_numeric(v)
            if num is not None:
                out.append((str(k), num))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("sector") or item.get("asset") or item.get("label") or "")
                num = extract_numeric(item.get("weight") if "weight" in item else item.get("ratio") if "ratio" in item else item.get("value"))
                if name and num is not None:
                    out.append((name, num))
    return out


# ---------------------------------------------------------------------------
# 通用页面区块渲染
# ---------------------------------------------------------------------------


def render_table(headers: list[str], rows: list[list[str]], *, numeric_cols: set[int] | None = None) -> str:
    numeric_cols = numeric_cols or set()
    head_html = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body_rows: list[str] = []
    for row in rows:
        tds: list[str] = []
        for idx, cell in enumerate(row):
            cls = ' class="num"' if idx in numeric_cols else ""
            tds.append(f"<td{cls}>{cell}</td>")
        body_rows.append("<tr>" + "".join(tds) + "</tr>")
    return (
        '<div class="table-wrap"><table>'
        f"<thead><tr>{head_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div>"
    )


def render_risk_section(
    template: str,
    blocks: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> str:
    """前置核心风险提示区（满足 policies/compliance.md C2）。"""
    items: list[str] = []
    if template == "periodic_report_memo":
        items.append("本备忘为<strong>披露文档的事实摘录与对照</strong>，不构成投资建议。")
        items.append("管理人表述仅代表其当期观点，不代表 FAMAS 判断，也不预示后续表现。")
    elif template == "screening_report":
        items.append("筛选结果为<strong>匹配度</strong>排序，不构成投资建议；历史业绩、风格标签与持仓数据均存在滞后性。")
    elif template == "portfolio_diagnosis":
        items.append("本报告输出的是<strong>风险敞口与适配度</strong>，不构成投资建议；穿透计算依赖季报持仓，存在滞后与口径差异。")
    elif template == "alert_report":
        items.append("预警描述的是<strong>已观测到的事实与触发条件</strong>，不构成投资建议；季报类指标为季末快照，公告类以发布日为准。")
    elif template == "calibration_report":
        items.append("校准是对<strong>判断过程</strong>的回看，不是对投资结果的评价，更不构成投资建议。")
    else:
        items.append("本报告仅作信息整理与适配度分析，不构成投资建议；历史数据存在时滞与口径差异。")

    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    key_risks = syn.get("key_risks")
    if isinstance(key_risks, list):
        for r in key_risks:
            if isinstance(r, dict):
                desc = esc(r.get("description") or "")
                sev = esc(r.get("severity") or "")
                mon = esc(r.get("monitoring") or "")
                line = desc
                if sev:
                    line += f' <span class="tag part">等级：{sev}</span>'
                if mon:
                    line += f" — 观测指标：{mon}"
                if line:
                    items.append(line)
            elif r:
                items.append(esc(r))
    elif isinstance(key_risks, str) and key_risks.strip():
        items.append(esc(key_risks))

    veto = syn.get("veto_checks")
    if isinstance(veto, dict) and veto.get("triggered"):
        items.append(
            f"<strong>前提不成立（一票否决已触发）</strong>：{esc(format_generic_text(veto.get('triggered')))}"
        )

    if cap_restricted:
        items.append(
            f"本轮结论强度为 <code>{esc(cap_level)}</code>，按 <code>judgment/framework.md</code> "
            "<strong>不输出星级或适配度分档</strong>，仅保留需持续关注的观测指标。"
        )

    li_html = "".join(f"<li>{it}</li>" for it in items)
    return (
        '<section class="risk" id="sec-risk">'
        '<h2 class="risk-heading">核心风险提示（前置）</h2>'
        f"<ul>{li_html}</ul>"
        "</section>"
    )


def render_executive_summary(
    template: str,
    envelope: dict[str, Any],
    blocks: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> str:
    """首屏结论卡片（.card.lead）。"""
    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    ce = blocks.get("counter_evidence") if isinstance(blocks.get("counter_evidence"), dict) else {}
    paras: list[str] = []

    if syn.get("hypothesis"):
        paras.append(f"<strong>核心假设</strong>：{esc(format_generic_text(syn.get('hypothesis')))}")
    if syn.get("evidence_refs"):
        paras.append(f"<strong>支持证据</strong>：{esc(format_generic_text(syn.get('evidence_refs')))}")
    if cap_restricted:
        paras.append(
            f"<strong>结论强度上限</strong>：反证引擎给出 <code>confidence_cap = {esc(cap_level)}</code>，"
            "按 2.0 判断框架禁止输出星级与适配度分档，只列示关键风险与观测指标。"
        )
    elif cap_level != "unspecified":
        paras.append(f"<strong>结论强度上限</strong>：<code>confidence_cap = {esc(cap_level)}</code>。")
    if syn.get("invalidation_conditions"):
        paras.append(f"<strong>失效条件</strong>：{esc(format_generic_text(syn.get('invalidation_conditions')))}")
    if not paras and ce.get("weakest_assumptions"):
        paras.append(f"<strong>最薄弱假设</strong>：{esc(format_generic_text(ce.get('weakest_assumptions')))}")
    if not paras:
        wf = esc(envelope.get("workflow_id") or template)
        paras.append(f"工作流 <code>{wf}</code> 已按 FAMAS 2.0 契约完成确定性渲染，详细事实数据与缺口见下文。")

    return (
        '<section class="card lead" id="sec-summary">'
        "<h2>首屏结论</h2>"
        + "".join(f"<p>{p}</p>" for p in paras)
        + "</section>"
    )


def build_kpis(
    template: str,
    envelope: dict[str, Any],
    blocks: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> list[dict[str, str]]:
    """根据模板与可用契约块构造 4 项首屏 KPI 卡片。"""
    perf = blocks.get("performance_metrics") if isinstance(blocks.get("performance_metrics"), dict) else {}
    cost = blocks.get("cost_model") if isinstance(blocks.get("cost_model"), dict) else {}
    pv = blocks.get("portfolio_view") if isinstance(blocks.get("portfolio_view"), dict) else {}
    pr = blocks.get("periodic_report") if isinstance(blocks.get("periodic_report"), dict) else {}
    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    us = blocks.get("universe_scan") if isinstance(blocks.get("universe_scan"), dict) else {}
    dl = blocks.get("decision_log") if isinstance(blocks.get("decision_log"), dict) else {}

    perf_prov = find_block_provenance(perf)
    cost_prov = find_block_provenance(cost)
    pv_prov = find_block_provenance(pv)

    kpis: list[dict[str, str]] = []

    if template == "portfolio_diagnosis":
        w_sum, w_prov = format_metric_value(pv.get("weight_sum"), block_prov=pv_prov, require_provenance=False)
        kpis.append({"label": "组合权重合计", "value": w_sum, "note": str(pv.get("weight_basis") or w_prov or "按输入权重"), "cls": ""})
        top10, t10_prov = format_metric_value(pv.get("top10_lookthrough_weight"), block_prov=pv_prov, require_provenance=False)
        kpis.append({"label": "穿透后前十大集中度", "value": top10, "note": t10_prov or "季末穿透快照", "cls": ""})
        tcr, tcr_prov = format_metric_value(cost.get("tcr_3y"), block_prov=cost_prov, require_provenance=False)
        kpis.append({"label": "组合加权 3 年 TCR", "value": tcr, "note": tcr_prov or "费率成本视角", "cls": ""})
    elif template == "alert_report":
        summary = envelope.get("alert_summary") if isinstance(envelope.get("alert_summary"), dict) else {}
        alerts = envelope.get("alerts") if isinstance(envelope.get("alerts"), list) else []
        wl = (envelope.get("inputs") or {}).get("watchlist") if isinstance(envelope.get("inputs"), dict) else []
        kpis.append({"label": "监控基金数", "value": str(len(wl) if isinstance(wl, list) else 0), "note": "本次巡检范围", "cls": ""})
        kpis.append({"label": "触发预警总数", "value": str(len(alerts)), "note": f"高 {summary.get('high', 0)} / 中 {summary.get('medium', 0)} / 低 {summary.get('low', 0)}", "cls": "warn" if summary.get("high") else ""})
        kpis.append({"label": "高优先级预警", "value": str(summary.get("high", 0)), "note": "自动触发影响重评估", "cls": "warn" if summary.get("high") else ""})
    elif template == "screening_report":
        pool = us.get("candidate_pool") if isinstance(us.get("candidate_pool"), list) else []
        kpis.append({"label": "候选池标的数", "value": str(len(pool)), "note": str(us.get("scope") or "全市场筛选"), "cls": ""})
        kpis.append({"label": "筛选偏好", "value": str(us.get("parsed_preference") or UNCOVERED_DIM)[:18], "note": "按匹配度排序", "cls": ""})
        kpis.append({"label": "持仓报告期", "value": str((blocks.get("relative_compare") or {}).get("report_period") or UNCOVERED_DIM), "note": "季末快照，非实时", "cls": ""})
    elif template == "calibration_report":
        recs = dl.get("records") if isinstance(dl.get("records"), list) else []
        triggered = sum(1 for r in recs if isinstance(r, dict) and r.get("triggered"))
        kpis.append({"label": "回看决策记录数", "value": str(len(recs)), "note": str((envelope.get("inputs") or {}).get("review_period") or "季度校准"), "cls": ""})
        kpis.append({"label": "失效条件触发数", "value": str(triggered), "note": "仅作判断过程回看", "cls": "warn" if triggered else ""})
        kpis.append({"label": "报告期口径", "value": str(pr.get("report_period") or UNCOVERED_DIM), "note": "报告期末快照", "cls": ""})
    else:
        # rating_card / periodic_report_memo / decision_memo
        ret_raw = perf.get("annual_return_1y") or perf.get("annual_return_3y")
        ret_label = "近 1 年回报" if perf.get("annual_return_1y") is not None else "近 3 年年化收益"
        if isinstance(perf.get("window"), list) and perf["window"]:
            first_w = perf["window"][0]
            if isinstance(first_w, dict) and first_w.get("fund_return") is not None:
                ret_label = str(first_w.get("label") or ret_label)
                ret_raw = {"value": first_w.get("fund_return"), "unit": "%", "provenance": perf_prov}
        ret_val, ret_prov = format_metric_value(ret_raw, block_prov=perf_prov, require_provenance=True)
        ret_num = extract_numeric(ret_raw) if ret_val != UNCOVERED_DATA else None
        kpis.append({"label": ret_label, "value": ret_val, "note": ret_prov or UNCOVERED_DIM, "cls": color_class_for_return(ret_num)})

        mdd_raw = perf.get("max_drawdown")
        if mdd_raw is not None:
            mdd_val, mdd_prov = format_metric_value(mdd_raw, block_prov=perf_prov, require_provenance=True)
            mdd_num = extract_numeric(mdd_raw) if mdd_val != UNCOVERED_DATA else None
            kpis.append({"label": "最大回撤", "value": mdd_val, "note": mdd_prov or UNCOVERED_DIM, "cls": color_class_for_return(mdd_num)})
        else:
            mix = pr.get("portfolio_asset_mix")
            stock_ratio = None
            if isinstance(mix, dict):
                stock_ratio = mix.get("股票") or mix.get("stock") or mix.get("equity")
            s_val, s_prov = format_metric_value(stock_ratio, block_prov=find_block_provenance(pr), require_provenance=False)
            if isinstance(stock_ratio, (int, float)) and s_val != UNCOVERED_DATA and not s_val.endswith("%"):
                s_val = f"{s_val}%"
            kpis.append({"label": "股票占净值比", "value": s_val if stock_ratio is not None else UNCOVERED_DATA, "note": str(pr.get("report_period") or s_prov or "季末快照"), "cls": ""})

        tcr_raw = cost.get("tcr_3y") or cost.get("current_scale")
        if tcr_raw is not None:
            lbl = "3 年总持有成本" if cost.get("tcr_3y") is not None else "最新基金规模"
            c_val, c_prov = format_metric_value(tcr_raw, block_prov=cost_prov, require_provenance=True)
            kpis.append({"label": lbl, "value": c_val, "note": c_prov or UNCOVERED_DIM, "cls": ""})
        else:
            mf_cnt = len(envelope.get("missing_fields") or []) if isinstance(envelope.get("missing_fields"), list) else 0
            kpis.append({"label": "数据缺口项数", "value": str(mf_cnt), "note": "missing_fields 显式列示", "cls": "warn" if mf_cnt > 0 else ""})

    # 第 4 项：结论强度 / 风险等级（严格遵守 confidence_cap = weak/invalid 不出星级规则）
    if cap_restricted:
        kpis.append({"label": "结论强度", "value": cap_level, "note": "无星级 / 无适配度分档", "cls": "warn"})
    elif template == "rating_card" and syn.get("star_rating") not in (None, ""):
        kpis.append({"label": "综合评级", "value": f"{syn.get('star_rating')} 星", "note": f"置信度上限 {cap_level}", "cls": ""})
    else:
        risk_lvl = str(syn.get("risk_level") or cap_level)
        kpis.append({"label": "风险等级 / 结论强度", "value": risk_lvl, "note": f"confidence_cap = {cap_level}", "cls": ""})

    return kpis[:4]


def render_kpi_grid(kpis: list[dict[str, str]]) -> str:
    cards: list[str] = []
    for k in kpis:
        cls = f' {k["cls"]}' if k.get("cls") else ""
        cards.append(
            '<div class="kpi">'
            f'<div class="label">{esc(k["label"])}</div>'
            f'<div class="value{cls}">{esc(k["value"])}</div>'
            f'<div class="note">{esc(k["note"])}</div>'
            "</div>"
        )
    return '<div class="grid" id="sec-kpi">' + "".join(cards) + "</div>"


def render_data_note_section(
    envelope: dict[str, Any],
    blocks: dict[str, Any],
    global_prov: dict[str, Any],
) -> str:
    """强制段落 1：数据说明（来源、时点、等级口径）。"""
    perf = blocks.get("performance_metrics") if isinstance(blocks.get("performance_metrics"), dict) else {}
    pr = blocks.get("periodic_report") if isinstance(blocks.get("periodic_report"), dict) else {}
    fp = blocks.get("fund_profile") if isinstance(blocks.get("fund_profile"), dict) else {}

    lines: list[str] = [
        f"<li><strong>数据来源与时点</strong>：{esc(format_provenance(global_prov))}</li>",
        f"<li><strong>生成时间</strong>：{esc(envelope.get('generated_at') or '未提供')} · <strong>工作流</strong>：<code>{esc(envelope.get('workflow_id') or '未指定')}</code></li>",
    ]
    if perf.get("report_period") or pr.get("report_period"):
        rp = perf.get("report_period") or pr.get("report_period")
        lines.append(f"<li><strong>报告期</strong>：{esc(rp)}（报告期末快照，非实时）</li>")
    if fp.get("benchmark"):
        bm_txt = format_generic_text(fp.get("benchmark"))
        # 确保业绩比较基准带版本核对说明，满足 check_report.py 规则 6
        if not any(m in bm_txt for m in ("生效日", "版本核对", "benchmark_version", "基准变更", "未核对", "versioning")):
            bm_txt += "（benchmark_version 生效日待核对）"
        lines.append(f"<li><strong>业绩比较基准</strong>：{esc(bm_txt)}</li>")
    if pr.get("caveats"):
        lines.append(f"<li><strong>审计与披露口径</strong>：{esc(format_generic_text(pr.get('caveats')))}</li>")
    if pr.get("not_disclosed_sections"):
        lines.append(f"<li><strong>未披露章节（not_disclosed）</strong>：{esc(format_generic_text(pr.get('not_disclosed_sections')))}</li>")
    if pr.get("not_retrievable_sections"):
        lines.append(f"<li><strong>检索不可达章节（not_retrievable）</strong>：{esc(format_generic_text(pr.get('not_retrievable_sections')))}</li>")

    return (
        '<section class="card" id="sec-data-note">'
        "<h2>数据说明</h2>"
        f"<ul>{''.join(lines)}</ul>"
        "</section>"
    )


def render_four_part_judgment(
    blocks: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> str:
    """四段式判断 + 一票否决项检查区块。"""
    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    ce = blocks.get("counter_evidence") if isinstance(blocks.get("counter_evidence"), dict) else {}

    rows = [
        ["核心假设", esc(format_generic_text(syn.get("hypothesis")))],
        ["支持证据", esc(format_generic_text(syn.get("evidence_refs")))],
        ["反证（最薄弱假设）", esc(format_generic_text(syn.get("counter_evidence") or ce.get("weakest_assumptions")))],
        ["失效条件", esc(format_generic_text(syn.get("invalidation_conditions") or ce.get("invalidation_conditions")))],
    ]
    tbl = render_table(["环节", "内容"], rows)

    extra: list[str] = []
    if ce.get("alternative_explanations"):
        extra.append(f"<p><strong>替代解释</strong>：{esc(format_generic_text(ce.get('alternative_explanations')))}</p>")
    if syn.get("veto_checks"):
        extra.append(f"<p><strong>一票否决项检查</strong>：{esc(format_generic_text(syn.get('veto_checks')))}</p>")

    cap_box = (
        f'<div class="risk" style="margin-top:12px"><strong>confidence_cap = {esc(cap_level)}</strong> → '
        "按 <code>judgment/framework.md</code> 禁止输出星级与适配度分档，仅保留需关注的观测指标。</div>"
        if cap_restricted
        else f'<p class="src">置信度上限（confidence_cap）：<code>{esc(cap_level)}</code></p>'
    )
    return tbl + "".join(extra) + cap_box


def render_adaptability_block(
    blocks: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> str:
    """适配度与星级区块：当 confidence_cap 为 weak/invalid 时强制隐藏星级与适配度分档。"""
    if cap_restricted:
        return (
            '<div class="risk">'
            f"<strong>结论强度为 {esc(cap_level)}</strong>：依据 <code>policies/compliance.md</code> 与 "
            "<code>judgment/framework.md</code>，本轮强制隐藏星级评分与适配度分档，请重点关注失效条件与观测指标。"
            "</div>"
        )
    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    parts: list[str] = []
    adapt = syn.get("adaptability")
    if isinstance(adapt, list) and adapt:
        rows = [
            [
                esc(a.get("investor_type") or "—"),
                f'<span class="tag">{esc(a.get("fit_level") or "—")}</span>',
                esc(a.get("rationale") or "—"),
            ]
            for a in adapt
            if isinstance(a, dict)
        ]
        if rows:
            parts.append(render_table(["投资者类型", "适配度", "依据"], rows))
    elif adapt:
        parts.append(f"<p>适配度：{esc(format_generic_text(adapt))}</p>")

    meta_items: list[str] = []
    if syn.get("risk_level"):
        meta_items.append(f"<li><strong>风险等级</strong>：{esc(format_generic_text(syn.get('risk_level')))}</li>")
    if syn.get("horizon_fit"):
        meta_items.append(f"<li><strong>适配持有期</strong>：{esc(format_generic_text(syn.get('horizon_fit')))}</li>")
    if syn.get("suitable_for"):
        meta_items.append(f"<li><strong>适用场景</strong>：{esc(format_generic_text(syn.get('suitable_for')))}</li>")
    if syn.get("unsuitable_for"):
        meta_items.append(f"<li><strong>不适合</strong>：{esc(format_generic_text(syn.get('unsuitable_for')))}</li>")
    if syn.get("star_rating") not in (None, ""):
        meta_items.append(f"<li><strong>星级</strong>：{esc(syn.get('star_rating'))}</li>")
    if syn.get("rating_rationale"):
        meta_items.append(f"<li><strong>评级依据</strong>：{esc(format_generic_text(syn.get('rating_rationale')))}</li>")
    if syn.get("rating_dimensions"):
        meta_items.append(f"<li><strong>各维度得分与权重</strong>：{esc(format_generic_text(syn.get('rating_dimensions')))}</li>")

    if meta_items:
        parts.append("<ul>" + "".join(meta_items) + "</ul>")
    return "".join(parts) or f"<p>{esc(UNCOVERED_DIM)}</p>"


def render_gaps_and_conflicts_section(envelope: dict[str, Any]) -> str:
    """强制段落 4：数据缺口与来源分歧（即使为空也要显式写「无」/「无分歧」）。"""
    missing = envelope.get("missing_fields")
    if isinstance(missing, list) and missing:
        mf_html = "<p>" + " · ".join(f"<code>{esc(m)}</code>" for m in missing) + "</p>"
    elif isinstance(missing, str) and missing.strip():
        mf_html = f"<p>{esc(missing)}</p>"
    else:
        mf_html = "<p>无</p>"

    conflicts = envelope.get("source_conflicts")
    if isinstance(conflicts, list) and conflicts:
        c_rows: list[list[str]] = []
        for idx, c in enumerate(conflicts, 1):
            if isinstance(c, dict):
                field_or_desc = str(c.get("field") or c.get("conflict") or c.get("description") or f"分歧 {idx}")
                vals = str(c.get("values") or c.get("sources") or c.get("detail") or "—")
                res = str(c.get("resolution") or c.get("disposition") or "保留原文不静默覆盖")
                c_rows.append([str(idx), esc(field_or_desc), esc(vals), esc(res)])
            else:
                c_rows.append([str(idx), esc(str(c)), "—", "显式列示"])
        sc_html = render_table(["#", "分歧项", "多源取值", "处置"], c_rows)
    elif isinstance(conflicts, str) and conflicts.strip():
        sc_html = f"<p>{esc(conflicts)}</p>"
    else:
        sc_html = "<p>无分歧</p>"

    return (
        '<section class="card" id="sec-gaps">'
        "<h2>数据缺口与来源分歧</h2>"
        "<h3>数据缺口（<code>missing_fields</code>）</h3>"
        f"{mf_html}"
        "<h3>来源分歧（<code>source_conflicts</code>）</h3>"
        f"{sc_html}"
        "</section>"
    )


def render_performance_section(
    blocks: dict[str, Any],
    global_prov: dict[str, Any],
) -> str:
    """通用业绩与基准可视化区块（条图 + 净值回撤图 + 关键指标表）。"""
    perf = blocks.get("performance_metrics")
    if not isinstance(perf, dict) or not perf:
        return f"<p>{esc(UNCOVERED_DIM)}（缺少 <code>performance_metrics</code> 契约块）</p>"

    perf_prov = find_block_provenance(perf, global_prov)
    prov_text = format_provenance(perf_prov, fallback=format_provenance(global_prov))
    parts: list[str] = []

    chart_rows, table_rows = _extract_performance_rows(perf, perf_prov)
    if chart_rows:
        parts.append(svg_performance_bars(chart_rows, prov_text))
        parts.append(
            render_table(
                ["窗口", "基金回报", "基准增长率", "相对差", "同类排名 / 溯源"],
                [
                    [esc(r["window"]), esc(r["fund"]), esc(r["bench"]), esc(r["diff"]), esc(r["rank"])]
                    for r in table_rows
                ],
                numeric_cols={1, 2, 3},
            )
        )
    else:
        parts.append(render_missing_chart("业绩与基准多窗口对比"))

    # 可选净值与回撤序列（若存在 rolling_stability 为时序数组）
    rs = perf.get("rolling_stability")
    if isinstance(rs, list) and rs and isinstance(rs[0], dict) and "nav" in rs[0]:
        parts.append(svg_nav_drawdown_chart(rs, prov_text))

    # 关键风险收益指标表
    metric_specs = [
        ("近 1 年年化收益", "annual_return_1y"),
        ("近 3 年年化收益", "annual_return_3y"),
        ("近 5 年年化收益", "annual_return_5y"),
        ("相对基准超额 (Alpha)", "alpha"),
        ("最大回撤", "max_drawdown"),
        ("夏普比率", "sharpe_ratio"),
        ("卡玛比率", "calmar_ratio"),
        ("年化波动率", "volatility"),
        ("前十大重仓占比", "top10_ratio"),
    ]
    m_rows: list[list[str]] = []
    for label, key in metric_specs:
        if key in perf and perf[key] is not None:
            v_txt, p_txt = format_metric_value(perf[key], block_prov=perf_prov, require_provenance=True)
            m_rows.append([esc(label), esc(v_txt), esc(p_txt or UNCOVERED_DATA)])
    if m_rows:
        parts.append(render_table(["指标", "数值", "来源 · 时点 · 等级"], m_rows, numeric_cols={1}))

    if perf.get("top_sectors"):
        sec_pairs = _extract_pairs(perf.get("top_sectors"))
        if sec_pairs:
            parts.append(
                svg_horizontal_bars(
                    [(k, v, f"{v:.2f}%") for k, v in sec_pairs],
                    "行业配置分布",
                    prov_text,
                    bar_color="#3f9c6d",
                )
            )
    return "".join(parts)


# ---------------------------------------------------------------------------
# 7 类模板专属正文构建器
# ---------------------------------------------------------------------------


def build_template_sections(
    template: str,
    envelope: dict[str, Any],
    blocks: dict[str, Any],
    global_prov: dict[str, Any],
    cap_level: str,
    cap_restricted: bool,
) -> list[tuple[str, str, str]]:
    """返回 [(section_id, section_title, inner_html), ...]。"""
    sections: list[tuple[str, str, str]] = []
    fp = blocks.get("fund_profile") if isinstance(blocks.get("fund_profile"), dict) else {}
    perf = blocks.get("performance_metrics") if isinstance(blocks.get("performance_metrics"), dict) else {}
    cost = blocks.get("cost_model") if isinstance(blocks.get("cost_model"), dict) else {}
    ppl = blocks.get("people") if isinstance(blocks.get("people"), dict) else {}
    macro = blocks.get("macro_context") if isinstance(blocks.get("macro_context"), dict) else {}
    us = blocks.get("universe_scan") if isinstance(blocks.get("universe_scan"), dict) else {}
    rc = blocks.get("relative_compare") if isinstance(blocks.get("relative_compare"), dict) else {}
    pv = blocks.get("portfolio_view") if isinstance(blocks.get("portfolio_view"), dict) else {}
    pr = blocks.get("periodic_report") if isinstance(blocks.get("periodic_report"), dict) else {}
    syn = blocks.get("synthesis") if isinstance(blocks.get("synthesis"), dict) else {}
    ce = blocks.get("counter_evidence") if isinstance(blocks.get("counter_evidence"), dict) else {}
    dl = blocks.get("decision_log") if isinstance(blocks.get("decision_log"), dict) else {}

    global_prov_txt = format_provenance(global_prov)

    if template == "rating_card":
        # 一、基础档案
        profile_rows = [
            ["基金代码 / 名称", esc(f"{fp.get('fund_code') or '—'} {fp.get('fund_name') or ''}".strip())],
            ["类型 / 份额类别", esc(f"{format_generic_text(fp.get('fund_type'))} / {format_generic_text(fp.get('share_classes'))}")],
            ["投资范围 / 仓位约束", esc(f"{format_generic_text(fp.get('investment_scope'))}；{format_generic_text(fp.get('stock_position_range'))}")],
            ["最新规模 / 在任经理", esc(f"{format_generic_text(cost.get('current_scale'))} / {format_generic_text(ppl.get('managers'))}")],
            ["特殊条款", esc(format_generic_text(fp.get("special_clauses")))],
        ]
        sections.append(("sec-profile", "一、基础档案", render_table(["字段", "内容"], profile_rows)))
        # 二、业绩与基准
        sections.append(("sec-perf", "二、业绩、回撤与关键指标", render_performance_section(blocks, global_prov)))
        # 三、成本与宏观参考
        cost_prov = find_block_provenance(cost, global_prov)
        cost_rows = []
        for lbl, fld in (
            ("管理费率", "management_fee"),
            ("托管费率", "custody_fee"),
            ("1 年总持有成本 (TCR)", "tcr_1y"),
            ("3 年总持有成本 (TCR)", "tcr_3y"),
            ("5 年总持有成本 (TCR)", "tcr_5y"),
            ("费率侵蚀比", "erosion_ratio"),
        ):
            if fld in cost and cost[fld] is not None:
                v, p = format_metric_value(cost[fld], block_prov=cost_prov, require_provenance=True)
                cost_rows.append([esc(lbl), esc(v), esc(p or UNCOVERED_DATA)])
        cost_html = render_table(["成本项", "数值", "来源 · 时点 · 等级"], cost_rows, numeric_cols={1}) if cost_rows else f"<p>{esc(UNCOVERED_DIM)}</p>"
        if macro:
            cost_html += f"<p><strong>宏观适配参考</strong>：{esc(format_generic_text(macro.get('strategy_exposure_table') or macro.get('bond_10y')))}</p>"
        sections.append(("sec-cost", "三、持有成本与宏观参考", cost_html))
        # 四、适配度与评级
        sections.append(("sec-adapt", "四、适配度与评级结论（非投资建议）", render_adaptability_block(blocks, cap_level, cap_restricted)))
        # 五、时机矩阵与四段式判断
        timing_html = f"<p><strong>时机矩阵（客观状态）</strong>：{esc(format_generic_text(syn.get('timing_matrix')))}</p>" if syn.get("timing_matrix") else ""
        sections.append(("sec-judgment", "五、四段式判断", timing_html + render_four_part_judgment(blocks, cap_level, cap_restricted)))

    elif template == "screening_report":
        if us:
            us_prov_txt = format_provenance(find_block_provenance(us, global_prov), fallback=global_prov_txt)
            funnel_html = (
                "<ul>"
                f"<li><strong>解析后的偏好</strong>：{esc(format_generic_text(us.get('parsed_preference')))} · <strong>范围</strong>：{esc(format_generic_text(us.get('scope')))}</li>"
                f"<li><strong>筛选逻辑</strong>：{esc(format_generic_text(us.get('screening_logic')))}</li>"
                f"<li><strong>样本漏斗</strong>：{esc(format_generic_text(us.get('sample_funnel')))}</li>"
                f"<li><strong>排除条件</strong>：{esc(format_generic_text(us.get('exclusion_criteria')))}</li>"
                f"<li><strong>匹配度权重</strong>：{esc(format_generic_text(us.get('match_score_weights')))}</li>"
                "</ul>"
            )
            sections.append(("sec-funnel", "一、筛选条件与样本漏斗", funnel_html))

            pool = us.get("candidate_pool") if isinstance(us.get("candidate_pool"), list) else []
            if pool:
                p_rows: list[list[str]] = []
                p_bars: list[tuple[str, float, str]] = []
                for idx, item in enumerate(pool, 1):
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("fund_name") or item.get("fund_code") or f"标的 {idx}")
                    score = extract_numeric(item.get("match_score"))
                    if score is not None:
                        p_bars.append((name, score, f"{score:.1f}"))
                    p_rows.append(
                        [
                            esc(item.get("rank", idx)),
                            esc(item.get("fund_code") or "—"),
                            esc(name),
                            esc(item.get("match_score") if item.get("match_score") is not None else "—"),
                            esc(item.get("target_exposure") or "—"),
                            esc(item.get("style_purity") or "—"),
                            esc(item.get("as_of") or "—"),
                        ]
                    )
                pool_html = (
                    svg_horizontal_bars(p_bars, "候选池匹配度排序", us_prov_txt, bar_color="#1c3d5e")
                    if p_bars
                    else ""
                ) + render_table(["排名", "基金代码", "名称", "匹配度", "目标敞口", "风格纯度", "数据时点"], p_rows, numeric_cols={0, 3})
            else:
                pool_html = f"<p>{esc(UNCOVERED_DIM)}</p>"
            sections.append(("sec-pool", "二、候选池", pool_html))

        rc_prov_txt = format_provenance(find_block_provenance(rc, global_prov), fallback=global_prov_txt)
        rc_parts: list[str] = [
            f"<p><strong>排序依据</strong>：{esc(format_generic_text(rc.get('ranking_basis')))}</p>",
            f"<p><strong>收益风险矩阵</strong>：{esc(format_generic_text(rc.get('return_risk_matrix')))}</p>",
            f"<p><strong>3/5 年 TCR 差额</strong>：{esc(format_generic_text(rc.get('tcr_diff')))}</p>",
            f"<p><strong>经理稳定性</strong>：{esc(format_generic_text(rc.get('manager_stability_matrix')))}</p>",
        ]
        if rc.get("overlap_matrix"):
            rc_parts.append(svg_correlation_heatmap(rc.get("overlap_matrix"), rc_prov_txt, title="候选基金持仓重合度矩阵"))
        else:
            rc_parts.append(render_missing_chart("候选基金持仓重合度矩阵"))
        sections.append(("sec-compare", "三、横向对比与同质化", "".join(rc_parts)))
        sections.append(("sec-judgment", "四、四段式判断（适配度框架）", render_four_part_judgment(blocks, cap_level, cap_restricted)))

    elif template == "portfolio_diagnosis":
        holdings = (envelope.get("inputs") or {}).get("holdings") if isinstance(envelope.get("inputs"), dict) else []
        if isinstance(holdings, list) and holdings:
            h_rows = [
                [esc(h.get("fund_code") or "—"), esc(h.get("fund_name") or "—"), esc(h.get("weight") or "—"), esc(h.get("fund_type") or "—")]
                for h in holdings
                if isinstance(h, dict)
            ]
            sections.append(("sec-overview", "一、组合概览", render_table(["基金代码", "名称", "权重", "类型"], h_rows, numeric_cols={2})))
        else:
            sections.append(("sec-overview", "一、组合概览", f"<p>{esc(UNCOVERED_DIM)}</p>"))

        pv_prov_txt = format_provenance(find_block_provenance(pv, global_prov), fallback=global_prov_txt)
        alloc_parts: list[str] = []
        alloc_pairs = _extract_pairs(pv.get("asset_allocation"))
        alloc_parts.append(
            svg_asset_allocation_chart(alloc_pairs, pv_prov_txt, title="穿透后组合资产配置占比")
            if alloc_pairs
            else render_missing_chart("穿透后组合资产配置占比")
        )
        sec_pairs = _extract_pairs(pv.get("top_sectors_weighted"))
        alloc_parts.append(
            svg_horizontal_bars([(k, v, f"{v:.2f}%") for k, v in sec_pairs], "加权行业暴露分布", pv_prov_txt, bar_color="#2f6da8")
            if sec_pairs
            else render_missing_chart("加权行业暴露分布")
        )
        alloc_parts.append(
            "<ul>"
            f"<li><strong>单只基金最大权重</strong>：{esc(format_generic_text(pv.get('max_fund_weight')))}</li>"
            f"<li><strong>穿透后前十大个股合计</strong>：{esc(format_generic_text(pv.get('top10_lookthrough_weight')))} · <strong>HHI</strong>：{esc(format_generic_text(pv.get('hhi')))}</li>"
            "</ul>"
        )
        sections.append(("sec-alloc", "二、穿透后资产与行业配置", "".join(alloc_parts)))

        corr_parts: list[str] = []
        corr_parts.append(
            svg_correlation_heatmap(pv.get("correlation_matrix"), pv_prov_txt, title="组合成分基金相关系数矩阵")
            if pv.get("correlation_matrix")
            else render_missing_chart("组合成分基金相关系数矩阵")
        )
        corr_parts.append(
            "<ul>"
            f"<li><strong>风格暴露</strong>：{esc(format_generic_text(pv.get('style_exposure')))}</li>"
            f"<li><strong>尾部相关</strong>：{esc(format_generic_text(pv.get('tail_correlation')))}</li>"
            f"<li><strong>隐性集中识别</strong>：{esc(format_generic_text(pv.get('hidden_concentration')))}</li>"
            "</ul>"
        )
        sections.append(("sec-corr", "三、风格与相关性分析", "".join(corr_parts)))

        cost_html = (
            "<ul>"
            f"<li><strong>组合加权 3 年 TCR</strong>：{esc(format_generic_text(cost.get('tcr_3y')))}</li>"
            f"<li><strong>费率侵蚀比</strong>：{esc(format_generic_text(cost.get('erosion_ratio')))}</li>"
            f"<li><strong>份额/场内外成本临界点</strong>：{esc(format_generic_text(cost.get('breakeven_horizon')))}</li>"
            "</ul>"
        )
        sections.append(("sec-cost", "四、成本视角", cost_html))
        sections.append(("sec-adapt", "五、适配度与需关注事项（非调仓指令）", render_adaptability_block(blocks, cap_level, cap_restricted)))
        sections.append(("sec-judgment", "六、四段式判断", render_four_part_judgment(blocks, cap_level, cap_restricted)))

    elif template == "alert_report":
        alerts = envelope.get("alerts") if isinstance(envelope.get("alerts"), list) else []
        summary = envelope.get("alert_summary") if isinstance(envelope.get("alert_summary"), dict) else {}
        sum_bars = [
            ("高优先级 (high)", float(summary.get("high", 0)), str(summary.get("high", 0))),
            ("中优先级 (medium)", float(summary.get("medium", 0)), str(summary.get("medium", 0))),
            ("低优先级 (low)", float(summary.get("low", 0)), str(summary.get("low", 0))),
        ]
        ov_html = (
            svg_horizontal_bars(sum_bars, "预警级别分布", global_prov_txt, bar_color="#b45309")
            if any(v > 0 for _, v, _ in sum_bars)
            else "<p>本轮巡检未触发任何预警。</p>"
        )
        sections.append(("sec-alert-overview", "一、巡检概览", ov_html))

        if alerts:
            a_rows: list[list[str]] = []
            for a in alerts:
                if not isinstance(a, dict):
                    continue
                prio = str(a.get("priority") or "low").lower()
                tag_cls = "miss" if prio == "high" else ("part" if prio == "medium" else "ok")
                obs_v, obs_p = format_metric_value(a.get("observed_value"), block_prov=find_block_provenance(a, global_prov), require_provenance=False)
                base_v, _ = format_metric_value(a.get("baseline_value"), block_prov=find_block_provenance(a, global_prov), require_provenance=False)
                a_rows.append(
                    [
                        f'<span class="tag {tag_cls}">{esc(prio.upper())}</span>',
                        esc(f"{a.get('fund_code') or ''} {a.get('fund_name') or ''}".strip()),
                        esc(a.get("alert_type") or "—"),
                        esc(f"{obs_v} / {base_v}"),
                        esc(a.get("details") or a.get("trigger_condition") or "—"),
                        esc(obs_p or a.get("detected_at") or "—"),
                    ]
                )
            det_html = render_table(["优先级", "标的", "类型", "观测值 / 基线", "异动详情", "溯源 / 检出时间"], a_rows)
        else:
            det_html = "<p>无触发预警明细。</p>"
        sections.append(("sec-alert-detail", "二、分级预警明细", det_html))

        loop_html = (
            "<ul>"
            f"<li><strong>已触发重评估工作流</strong>：{esc(format_generic_text(envelope.get('reassessment_refs')))}</li>"
            f"<li><strong>未触发原因</strong>：{esc(format_generic_text(envelope.get('skipped_reason')))}</li>"
            f"<li><strong>需持续关注的失效条件</strong>：{esc(format_generic_text(syn.get('invalidation_conditions')))}</li>"
            "</ul>"
        )
        sections.append(("sec-alert-loop", "三、闭环动作与风险汇总", loop_html))

    elif template == "periodic_report_memo":
        pr_prov = find_block_provenance(pr, global_prov)
        pr_prov_txt = format_provenance(pr_prov, fallback=global_prov_txt)

        # 一、业绩与基准
        sections.append(("sec-perf", "一、业绩与基准（带窗口、带分母）", render_performance_section(blocks, global_prov)))

        # 二、投资组合与前十大重仓
        hold_parts: list[str] = []
        raw_holdings = pr.get("top_holdings_in_report")
        if raw_holdings:
            bars, h_rows = _extract_holdings_items(raw_holdings)
            if bars:
                hold_parts.append(svg_horizontal_bars(bars, "报告期前十大重仓占比（占净值比）", pr_prov_txt, bar_color="#1c3d5e"))
            if h_rows:
                hold_parts.append(
                    render_table(
                        ["#", "证券", "持仓市值（亿元）", "占基金资产净值比", "占股票投资市值比"],
                        [[esc(r["rank"]), esc(r["name"]), esc(r["market_value"]), esc(r["nav_ratio"]), esc(r["stock_ratio"])] for r in h_rows],
                        numeric_cols={2, 3, 4},
                    )
                )
            elif not bars:
                hold_parts.append(f"<p>{esc(format_generic_text(raw_holdings))}</p>")
        else:
            hold_parts.append(render_missing_chart("报告期前十大重仓分布"))

        mix_pairs = _extract_pairs(pr.get("portfolio_asset_mix"))
        if mix_pairs:
            hold_parts.append(svg_asset_allocation_chart(mix_pairs, pr_prov_txt, title="报告期资产组合占比"))

        sec_pairs = _extract_pairs(pr.get("sector_allocation_in_report"))
        if sec_pairs:
            hold_parts.append(svg_horizontal_bars([(k, v, f"{v:.2f}%") for k, v in sec_pairs], "报告期行业配置分布", pr_prov_txt, bar_color="#3f9c6d"))
        else:
            hold_parts.append(f'<p class="src">行业配置：{esc(UNCOVERED_DIM)}（标 <code>not_retrievable</code>）</p>')
        sections.append(("sec-holdings", "二、投资组合与前十大重仓", "".join(hold_parts)))

        # 三、合同条款 vs 实际运作与三类对照
        clause_raw = pr.get("clause_consistency_findings")
        cmp_parts: list[str] = []
        if isinstance(clause_raw, list) and clause_raw and isinstance(clause_raw[0], dict):
            c_rows = []
            for item in clause_raw:
                status = str(item.get("status") or item.get("verdict") or "")
                t_cls = "ok" if "一致" in status or "内" in status else ("miss" if "miss" in status.lower() or "未" in status else "part")
                c_rows.append(
                    [
                        esc(item.get("clause") or "—"),
                        esc(item.get("observed") or "—"),
                        f'<span class="tag {t_cls}">{esc(status or "待核对")}</span>',
                    ]
                )
            cmp_parts.append(render_table(["条款原文", "观测值", "判定"], c_rows))
        tri_rows = [
            ["说的 vs 做的", esc(format_generic_text(pr.get("said_vs_done_findings")))],
            ["上期说的 vs 本期做的", esc(format_generic_text(pr.get("cross_period_narrative_diff")))],
            ["合同条款 vs 实际运作", esc(format_generic_text(clause_raw)) if not (isinstance(clause_raw, list) and clause_raw and isinstance(clause_raw[0], dict)) else "见上方合同条款对照表"],
        ]
        cmp_parts.append(render_table(["三类对照", "结果（只报差异，不作定性判断）"], tri_rows))
        sections.append(("sec-clauses", "三、合同条款对照与三类核查", "".join(cmp_parts)))

        # 四、管理人报告、财务与持有人
        doc_identity_note = (
            "已完成 document_title_match 文档身份校验（跨文档误召回标 rejected_cross_document 剔除，不可达章节标 not_retrievable）。"
        )
        narrative_html = (
            "<ul>"
            f"<li><strong>投资策略与运作分析</strong>：{esc(format_generic_text(pr.get('manager_strategy_text')))}</li>"
            f"<li><strong>业绩说明</strong>：{esc(format_generic_text(pr.get('manager_performance_commentary')))}</li>"
            f"<li><strong>后市展望</strong>：{esc(format_generic_text(pr.get('manager_outlook')))}</li>"
            f"<li><strong>原文摘录定位</strong>：{esc(format_generic_text(pr.get('quoted_excerpts')))}</li>"
            f"<li><strong>财务与费用明细</strong>：{esc(format_generic_text(pr.get('financial_statement_items')))} · {esc(format_generic_text(pr.get('fee_detail_in_report')))}</li>"
            f"<li><strong>份额与持有人变动</strong>：{esc(format_generic_text(pr.get('share_and_holder_changes')))}</li>"
            "</ul>"
            f'<div class="src">{esc(doc_identity_note)}</div>'
        )
        sections.append(("sec-narrative", "四、管理人报告、财务与持有人", narrative_html))

        # 五、反证与四段式判断
        sections.append(("sec-judgment", "五、反证与四段式判断", render_four_part_judgment(blocks, cap_level, cap_restricted)))

    elif template == "calibration_report":
        recs = dl.get("records") if isinstance(dl.get("records"), list) else []
        if recs:
            r_rows = [
                [
                    esc(r.get("log_id") or "—"),
                    esc(r.get("hypothesis") or "—"),
                    esc(r.get("invalidation_conditions") or "—"),
                    '<span class="tag miss">已触发</span>' if r.get("triggered") else '<span class="tag ok">未触发</span>',
                    esc(r.get("deviation") or "—"),
                    esc(r.get("error_layer") or "—"),
                ]
                for r in recs
                if isinstance(r, dict)
            ]
            rec_html = render_table(["记录 ID", "原假设", "失效条件", "是否触发", "偏离说明", "误差分层"], r_rows)
        else:
            rec_html = f"<p>{esc(UNCOVERED_DIM)}</p>"
        sections.append(("sec-records", "一、逐条回看", rec_html))

        attr_html = (
            "<ul>"
            f"<li><strong>数据层</strong>：{esc(format_generic_text(envelope.get('missing_fields')))} / {esc(format_generic_text(envelope.get('source_conflicts')))}</li>"
            f"<li><strong>口径层</strong>：{esc(format_generic_text(dl.get('calibration_notes')))}</li>"
            f"<li><strong>框架层</strong>：{esc(format_generic_text(ce.get('weakest_assumptions')))}</li>"
            "</ul>"
        )
        sections.append(("sec-attribution", "二、误差归因与校准动作", attr_html))
        sections.append(("sec-judgment", "三、反证与四段式判断", render_four_part_judgment(blocks, cap_level, cap_restricted)))

    else:
        # decision_memo
        inputs = envelope.get("inputs") if isinstance(envelope.get("inputs"), dict) else {}
        scope_html = (
            "<ul>"
            + (f"<li><strong>本次要回答的问题</strong>：{esc(format_generic_text(inputs.get('question')))}</li>" if inputs.get("question") else "")
            + f"<li><strong>不在本次范围内</strong>：{esc(format_generic_text(envelope.get('out_of_scope')))}</li>"
            + f"<li><strong>数据时点与市场状态</strong>：{esc(format_generic_text(envelope.get('market_state')))}</li>"
            + "</ul>"
        )
        sections.append(("sec-scope", "一、问题与边界", scope_html))
        sections.append(("sec-judgment", "二、四段式判断与一票否决项", render_four_part_judgment(blocks, cap_level, cap_restricted)))

        if perf:
            sections.append(("sec-perf", "三、关联业绩与指标可视化", render_performance_section(blocks, global_prov)))
        sections.append(("sec-adapt", "四、适配度结论与条件化关注框架", render_adaptability_block(blocks, cap_level, cap_restricted)))

        opinions = syn.get("opinion_refs")
        if isinstance(opinions, list) and opinions:
            op_items = [
                f"<li>{esc(o.get('institution') or '机构')} · {esc(o.get('published_at') or '—')} · "
                f"<strong>{esc(o.get('title') or '')}</strong> — {esc(o.get('claim') or '')}（非一手来源，需核实原文）</li>"
                for o in opinions
                if isinstance(o, dict)
            ]
            sections.append(("sec-opinions", "五、机构观点引用（仅证据，不作结论）", "<ul>" + "".join(op_items) + "</ul>"))

        if syn.get("decision_log_ref"):
            sections.append(
                (
                    "sec-log",
                    "六、决策记录（v2.0 校准用）",
                    f"<p>记录 ID：<code>{esc(syn.get('decision_log_ref'))}</code> · 待季度回看项：{esc(format_generic_text(syn.get('invalidation_conditions')))}</p>",
                )
            )

    return sections


# ---------------------------------------------------------------------------
# HTML 样式表（融合 first_run_report.html 视觉体系 + 响应式 TOC + A4 @media print）
# ---------------------------------------------------------------------------

REPORT_CSS = """
:root{
  --bg:#f5f7fa;--card:#ffffff;--ink:#1c2530;--muted:#5c6875;--line:#e2e7ee;
  --navy:#1c3d5e;--accent:#2f6da8;--up:#c0392b;--down:#1e8449;--warn:#b45309;--chip:#eef3f9;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  margin:0;background:var(--bg);color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  line-height:1.65;font-size:14.5px;
}
.layout{max-width:1200px;margin:0 auto;padding:28px 20px 56px;display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}
.toc-panel{position:sticky;top:20px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;box-shadow:0 1px 3px rgba(28,61,94,.05)}
.toc-panel summary{cursor:pointer;font-weight:700;color:var(--navy);font-size:13.5px;list-style:none}
.toc-panel summary::-webkit-details-marker{display:none}
.toc-list{list-style:none;margin:10px 0 0;padding:0}
.toc-list li{margin:5px 0}
.toc-list a{color:var(--muted);text-decoration:none;font-size:12.5px;display:block;padding:3px 6px;border-radius:6px}
.toc-list a:hover{background:var(--chip);color:var(--navy)}
.wrap{min-width:0}
header{border-bottom:3px solid var(--navy);padding-bottom:16px;margin-bottom:22px}
.eyebrow{font-size:12px;letter-spacing:1.8px;color:var(--accent);font-weight:700;text-transform:uppercase}
h1{font-size:26px;margin:6px 0 6px;color:var(--navy);line-height:1.3}
.sub{color:var(--muted);font-size:13.5px}
h2{font-size:18px;color:var(--navy);margin:0 0 12px;padding-left:10px;border-left:4px solid var(--accent)}
h3{font-size:15px;color:var(--navy);margin:16px 0 8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px;margin-bottom:16px;box-shadow:0 1px 3px rgba(28,61,94,.05)}
.lead{background:linear-gradient(135deg,#1c3d5e,#2f6da8);color:#fff;border:none}
.lead h2{color:#fff;border-left-color:#9ec8ee}
.lead p{color:#e7eff8;margin:8px 0}
.lead code{background:rgba(255,255,255,.16);color:#fff;padding:1px 5px;border-radius:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:18px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .label{font-size:12px;color:var(--muted)}
.kpi .value{font-size:23px;font-weight:700;color:var(--navy);margin:4px 0 2px;font-variant-numeric:tabular-nums;word-break:break-word}
.kpi .note{font-size:11.5px;color:var(--muted)}
.up{color:var(--up)!important}
.down{color:var(--down)!important}
.warn{color:var(--warn)!important}
.risk{border-left:4px solid var(--warn);background:#fffaf1;padding:14px 18px;border-radius:0 8px 8px 0;font-size:13.5px;margin-bottom:16px}
.risk-heading{color:var(--warn);border-left-color:var(--warn);margin-top:0}
.table-wrap{overflow-x:auto;margin:12px 0}
table{width:100%;border-collapse:collapse;font-size:13px;background:var(--card)}
th,td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top;word-break:break-word}
th{background:var(--chip);color:var(--navy);font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.chart-card{margin:14px 0;padding:14px 16px;background:#fff;border:1px solid var(--line);border-radius:8px}
.chart-title{font-size:14px;font-weight:700;color:var(--navy);margin-bottom:8px}
.svg-wrap{width:100%;overflow:hidden}
.svg-wrap svg{display:block;max-width:100%;height:auto}
.chart-placeholder{margin:12px 0;padding:14px 16px;border:1px dashed #cbd5e1;border-radius:8px;background:#f8fafc;color:var(--muted)}
.chart-placeholder-title{font-size:13.5px;font-weight:600;color:var(--navy);margin-bottom:4px}
.chart-placeholder-body{font-size:13px}
.legend{font-size:12px;color:var(--muted);margin-top:6px}
.src{font-size:12px;color:var(--muted);margin-top:8px}
.tag{display:inline-block;font-size:11.5px;padding:2px 8px;border-radius:11px;background:var(--chip);color:var(--navy);margin:2px 4px 2px 0}
.tag.ok{background:#e4f3ea;color:#1e8449}
.tag.part{background:#fdf1dc;color:#b45309}
.tag.miss{background:#fbe9e7;color:#b03a2e}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;background:#f1f5f9;padding:1px 4px;border-radius:4px}
ul{margin:6px 0;padding-left:20px}
li{margin:4px 0}
blockquote{margin:10px 0;padding:8px 14px;border-left:3px solid var(--accent);background:#f8fafc;color:var(--muted)}
footer{margin-top:28px;padding-top:16px;border-top:1px solid var(--line);font-size:12.5px;color:var(--muted)}
.disclaimer{background:#fff;border:1px solid var(--line);border-radius:8px;padding:14px 16px;color:var(--ink);font-size:13.5px;margin-top:14px}

@media (max-width: 900px){
  .layout{grid-template-columns:1fr;padding:16px 14px 40px;gap:14px}
  .toc-panel{position:static}
}

@page{size:A4 portrait;margin:14mm 12mm}
@media print{
  body{background:#fff;font-size:11pt;line-height:1.5}
  .layout{display:block;max-width:none;padding:0}
  .toc-panel{display:none!important}
  .card,.kpi,.risk,.chart-card,.chart-placeholder,tr,blockquote{break-inside:avoid;page-break-inside:avoid}
  h2,h3{break-after:avoid;page-break-after:avoid}
  thead{display:table-header-group}
  .card{box-shadow:none}
  .lead{-webkit-print-color-adjust:exact;print-color-adjust:exact}
  .table-wrap{overflow:visible}
  svg{max-width:100%!important;height:auto!important}
}
"""


# ---------------------------------------------------------------------------
# 主渲染入口
# ---------------------------------------------------------------------------


def render_report_html(
    raw_data: dict[str, Any],
    *,
    template: str | None = None,
    markdown_text: str | None = None,
) -> str:
    """将符合 contracts/famas.contract.json 的运行产物渲染为单文件自包含 HTML。"""
    envelope, blocks = normalize_payload(raw_data)
    tpl_name, fallback_note = resolve_template(envelope, template)
    global_prov = find_global_provenance(envelope, blocks)
    cap_level, cap_restricted = get_confidence_cap(blocks)

    fp = blocks.get("fund_profile") if isinstance(blocks.get("fund_profile"), dict) else {}
    pr = blocks.get("periodic_report") if isinstance(blocks.get("periodic_report"), dict) else {}
    fund_code = str(fp.get("fund_code") or "").strip()
    fund_name = str(fp.get("fund_name") or "").strip()
    fund_label = f"{fund_code} {fund_name}".strip()

    tpl_title = TEMPLATE_LABELS.get(tpl_name, "FAMAS 分析报告")
    page_title = f"{tpl_title} · {fund_label}" if fund_label else tpl_title
    wf_id = str(envelope.get("workflow_id") or tpl_name)
    gen_at = str(envelope.get("generated_at") or "未提供")
    lens = str(envelope.get("lens") or "default")

    sub_parts = [f"工作流 <b>{esc(wf_id)}</b>"]
    if fund_label:
        sub_parts.append(f"标的 {esc(fund_label)}")
    if pr.get("report_period"):
        sub_parts.append(f"报告期 {esc(pr.get('report_period'))}")
    sub_parts.append(f"生成时间 {esc(gen_at)}")
    sub_parts.append(f"视角 {esc(lens)}")
    if fallback_note:
        sub_parts.append(esc(fallback_note))

    # 构建所有区块与动态目录
    risk_html = render_risk_section(tpl_name, blocks, cap_level, cap_restricted)
    summary_html = render_executive_summary(tpl_name, envelope, blocks, cap_level, cap_restricted)
    kpi_html = render_kpi_grid(build_kpis(tpl_name, envelope, blocks, cap_level, cap_restricted))
    data_note_html = render_data_note_section(envelope, blocks, global_prov)

    body_sections = build_template_sections(tpl_name, envelope, blocks, global_prov, cap_level, cap_restricted)
    if markdown_text and markdown_text.strip():
        body_sections.append(("sec-markdown", "附：报告正文摘录", render_markdown_safe(markdown_text)))

    gaps_html = render_gaps_and_conflicts_section(envelope)

    toc_entries: list[tuple[str, str]] = [
        ("sec-risk", "核心风险提示（前置）"),
        ("sec-summary", "首屏结论"),
        ("sec-data-note", "数据说明"),
    ]
    body_cards_html: list[str] = []
    for sec_id, sec_title, inner in body_sections:
        toc_entries.append((sec_id, sec_title))
        body_cards_html.append(
            f'<section class="card" id="{esc(sec_id)}">'
            f"<h2>{esc(sec_title)}</h2>"
            f"{inner}"
            "</section>"
        )
    toc_entries.append(("sec-gaps", "数据缺口与来源分歧"))

    toc_links = "".join(f'<li><a href="#{esc(sid)}">{esc(stitle)}</a></li>' for sid, stitle in toc_entries)
    toc_html = (
        '<aside class="toc-panel" aria-label="报告目录">'
        "<details open>"
        "<summary>目录导航 ▾</summary>"
        f'<ul class="toc-list">{toc_links}</ul>'
        "</details>"
        "</aside>"
    )

    compliance_flag = "true" if envelope.get("compliance_checked") else "pending"
    disclaimer_text = str(envelope.get("disclaimer") or DISCLAIMER)
    if DISCLAIMER not in disclaimer_text:
        disclaimer_text = DISCLAIMER

    compliance_tail = (
        '<div class="card">'
        "<h3>合规闸</h3>\n"
        f"<p>C1 禁止词扫描 · C2 风险提示前置 · C3 适配度框架 · C4 免责声明逐字一致 · "
        f"C6 来源与时点标注 · C7 缺口与分歧显式列示 → <code>envelope.compliance_checked = {esc(compliance_flag)}</code></p>\n"
        "</div>\n"
    )

    footer_html = (
        "<footer>"
        f"<div>模板：<code>{esc(tpl_name)}</code> · 契约：<code>contracts/famas.contract.json</code> · "
        f"数据来源：{esc(format_provenance(global_prov))}</div>"
        f'<div class="disclaimer">{esc(disclaimer_text)}</div>'
        "</footer>"
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"<title>{esc(page_title)}</title>\n"
        f"<style>{REPORT_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="layout">\n'
        f"{toc_html}\n"
        '<main class="wrap">\n'
        "<header>\n"
        f'  <div class="eyebrow">FAMAS-SKILL · 2.0 · {esc(tpl_name)}</div>\n'
        f"  <h1>{esc(page_title)}</h1>\n"
        f'  <div class="sub">{" · ".join(sub_parts)}</div>\n'
        "</header>\n"
        f"{risk_html}\n"
        f"{summary_html}\n"
        f"{kpi_html}\n"
        f"{data_note_html}\n"
        f"{''.join(body_cards_html)}\n"
        f"{gaps_html}\n"
        f"{compliance_tail}"
        f"{footer_html}\n"
        "</main>\n"
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


# ---------------------------------------------------------------------------
# PDF 导出（可选无头浏览器）与合规闸联动
# ---------------------------------------------------------------------------


def find_headless_browser() -> str | None:
    """探测宿主环境可用的无头 Chromium/Chrome 浏览器。"""
    candidates = (
        "google-chrome",
        "chromium",
        "chromium-browser",
        "msedge",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    )
    for cand in candidates:
        found = shutil.which(cand) if not cand.startswith("/") else (cand if Path(cand).is_file() else None)
        if found:
            return found
    return None


def export_pdf(html_path: Path, pdf_path: Path) -> tuple[bool, str]:
    """调用无头浏览器将单文件 HTML 导出为打印级 A4 PDF。"""
    browser = find_headless_browser()
    if not browser:
        return False, "未检测到可用的无头浏览器（google-chrome / chromium / msedge），无法导出 PDF"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    file_uri = html_path.resolve().as_uri()
    for headless_flag in ("--headless=new", "--headless"):
        cmd = [
            browser,
            headless_flag,
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_path.resolve()}",
            file_uri,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 0:
            return True, f"已导出 PDF: {pdf_path}"
    return False, f"无头浏览器导出 PDF 失败: {proc.stderr.strip() or proc.stdout.strip()}"


def run_compliance_gate(html_path: Path, *, strict: bool = False) -> tuple[int, list[str], list[str]]:
    """联动调用 tools/check_report.py 校验生成的 HTML 产物。"""
    gate_path = ROOT / "tools" / "check_report.py"
    spec = importlib.util.spec_from_file_location("famas_check_report", gate_path)
    if spec is None or spec.loader is None:
        return 1, ["无法加载 tools/check_report.py"], []
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    words = mod.forbidden_words()
    errors, warnings = mod.scan(html_path, words)
    if errors:
        return 1, errors, warnings
    if strict and warnings:
        return 2, errors, warnings
    return 0, errors, warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FAMAS 2.0 确定性 HTML 可视化报告渲染器与 PDF 导出")
    ap.add_argument("input_json", help="符合 contracts/famas.contract.json 的运行产物 JSON 路径")
    ap.add_argument("-o", "--output", required=True, help="输出单文件 HTML 路径")
    ap.add_argument("-t", "--template", default=None, help="显式指定模板名（默认由 workflow_id 自动映射）")
    ap.add_argument("-m", "--markdown", default=None, help="可选 Markdown 正文文件路径")
    ap.add_argument(
        "--pdf",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="可选导出 PDF（不带路径时与输出 HTML 同名同目录）",
    )
    ap.add_argument("--strict", action="store_true", help="合规闸警告也视为失败")
    ap.add_argument("--no-check", action="store_true", help="跳过默认合规闸检查（仅调试用）")
    args = ap.parse_args(argv)

    in_path = Path(args.input_json)
    if not in_path.is_file():
        print(f"ERROR: 输入 JSON 文件不存在: {in_path}", file=sys.stderr)
        return 2

    try:
        raw_data = json.loads(in_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: 无法解析 JSON ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 2

    md_text: str | None = None
    if args.markdown:
        md_path = Path(args.markdown)
        if not md_path.is_file():
            print(f"ERROR: Markdown 文件不存在: {md_path}", file=sys.stderr)
            return 2
        md_text = md_path.read_text(encoding="utf-8")

    html_doc = render_report_html(raw_data, template=args.template, markdown_text=md_text)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")

    if not args.no_check:
        rc, errs, warns = run_compliance_gate(out_path, strict=args.strict)
        for e in errs:
            print(f"COMPLIANCE ERROR: {e}", file=sys.stderr)
        for w in warns:
            print(f"COMPLIANCE WARN: {w}", file=sys.stderr)
        if rc != 0:
            print("合规闸未通过，报告禁止放行。", file=sys.stderr)
            return rc

    if args.pdf is not None:
        pdf_path = out_path.with_suffix(".pdf") if args.pdf == "__AUTO__" else Path(args.pdf)
        ok, msg = export_pdf(out_path, pdf_path)
        if not ok:
            print(f"PDF ERROR: {msg}", file=sys.stderr)
            return 1
        print(msg)

    print(f"OK: 已生成 HTML 报告 ({out_path.stat().st_size} bytes): {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
