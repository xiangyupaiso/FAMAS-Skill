#!/usr/bin/env python3
"""
FAMAS 输出闸 — 对运行产物做「合规 + 口径 + 溯源」扫描

用法（在仓库任意位置）：
    python tools/check_report.py                     # 扫描 runs/ 下全部 .md/.html
    python tools/check_report.py --path PATH        # 指定文件或目录
    python tools/check_report.py --strict           # 警告也视为失败

与 tools/validate.py 的分工：
    validate.py   = 结构验证（仓库自身的 YAML/JSON/引用/编排）
    check_report  = 输出验证（实际交付给用户的报告能不能放行）

设计要点：
  * 禁止词扫描针对「交易指令语义」，不是词面。合规自检段落里引用 C1/C3 等编号、
    或用 <!-- compliance-meta:start/end --> 包裹的元描述，属于描述规则而非输出建议，
    因此豁免（这是 2026-11-07 首跑发现的自误伤根因）。
  * 口径规则来自 data/gateway.md 第四节与 decision 层规则，逐条落成可执行检查。
  * 不取任何行情数据、不联网、不修改被扫描文件。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
)

COMPLIANCE_SECTION_HEADING = re.compile(
    r"^\s*(?:#{2,4}\s*(?:[一二三四五六七八九十\d]+[、.\s]*)?"
    r"(?:合规闸|合规自检|合规检查(?:清单)?).*|"
    r"<h[2-4][^>]*>\s*(?:[一二三四五六七八九十\d]+[、.\s]*)?"
    r"(?:合规闸|合规自检|合规检查(?:清单)?)\s*</h[2-4]>\s*)$",
    re.I,
)
COMPLIANCE_META_MARKER = re.compile(
    r"^\s*<!--\s*compliance-meta:(?:start|end)\s*-->\s*$",
    re.I,
)
COMPLIANCE_ITEM_LINE = re.compile(
    r"^\s*(?:(?:[-*>]|\d+[.)]|\[[ xX]\])\s*|(?:<(?:p|li)\b[^>]*>\s*))*C[1-8]\b",
    re.I,
)
SECTION_BOUNDARY_LINE = re.compile(
    r"^\s*(?:---+|#{1,6}\s|<h[1-6]\b|<footer\b|</(?:div|body|html)>)",
    re.I,
)
TRAILING_ONLY_LINE = re.compile(
    r"^\s*(?:---+|(?:</?(?:div|body|html|footer)\b[^>]*>\s*)+)$",
    re.I,
)
MAX_COMPLIANCE_SECTION_LINES = 25

DATE_MARKER_RE = re.compile(
    r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{4}(?:Q[1-4]|H[12])\b|\d{4}年|报告期|时点|截止"
)
LOW_CONFIDENCE_RE = re.compile(
    r"(?:confidence_cap|(?:本轮)?结论强度|置信度上限)[*`'\"]*\s*(?:为\s*|[:：=|]\s*)[*`'\"]*(weak|invalid)\b",
    re.I,
)
CONFIDENCE_CAP_RE = LOW_CONFIDENCE_RE

DOC_IDENTITY_MARKERS = (
    "document_title_match", "rejected_cross_document", "not_retrievable",
    "cross_document_recall",
)
BENCHMARK_MARKERS = (
    "生效日", "版本核对", "benchmark_version", "基准变更", "未核对", "versioning",
)
QUALITY_FLAG_TYPES = (
    "unit_mismatch", "unverified_metric", "rejected_cross_document",
    "benchmark_version_break", "implausible_value",
)
QUALITY_ACTION_MARKERS = (
    "处置", "action_taken", "剔除", "不进事实块", "不入结论",
    "弃用", "以一手文档为准", "采用", "降级", "待办", "标注",
)
MD_TABLE_SEP_RE = re.compile(
    r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*(?::?-{3,}:?\s*\|?)?\s*$"
)
EMPTY_ACTION_VALUES = {
    "", "-", "--", "---", "—", "–", "/", "n/a", "na", "none", "null", "tbd",
    "无", "暂无", "待定", "待补", "未处置", "未处理", "空",
}
VETO_BANNER_RE = re.compile(
    r"前提不成立(?:（一票否决）|\(一票否决\))?(?:\*\*)?\s*[:：]"
    r"|一票否决项已触发"
)
RATING_OR_TIER_RE = re.compile(
    r"星级\s*[:：]\s*(?:[1-5]|★+)|适配度\s*(?:[:：]\s*|\s+)(?:高|中|低)"
)


def forbidden_words() -> list[str]:
    p = ROOT / "policies" / "forbidden-words.txt"
    return [
        line.strip() for line in p.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _is_valid_trailing_tail(tail_lines: list[str]) -> bool:
    """确认合规检查清单段落之后只剩分隔线、免责声明或页脚闭合标签。"""
    in_footer = False
    for line in tail_lines:
        s = line.strip()
        if not s:
            continue
        if re.search(r"<footer\b", s, re.I):
            in_footer = True
            if re.search(r"</footer>", s, re.I):
                in_footer = False
            continue
        if in_footer:
            if re.search(r"</footer>", s, re.I):
                in_footer = False
            continue
        if DISCLAIMER in s:
            continue
        if TRAILING_ONLY_LINE.match(s):
            continue
        return False
    return True


def strip_meta(text: str) -> str:
    """仅豁免报告末尾有界合规检查清单段内的 C1-C8 规则自检行，阻断正文绕过。"""
    lines = text.splitlines()
    heading_idx = None
    for idx, line in enumerate(lines):
        if COMPLIANCE_SECTION_HEADING.match(line):
            heading_idx = idx
    if heading_idx is None:
        return text

    section_end = len(lines)
    for idx in range(heading_idx + 1, len(lines)):
        line = lines[idx]
        if DISCLAIMER in line or SECTION_BOUNDARY_LINE.match(line):
            section_end = idx
            break

    section_lines = lines[heading_idx + 1 : section_end]
    non_empty_count = sum(1 for line in section_lines if line.strip())
    if non_empty_count == 0 or non_empty_count > MAX_COMPLIANCE_SECTION_LINES:
        return text
    if not _is_valid_trailing_tail(lines[section_end:]):
        return text

    cleaned_section = [
        line for line in section_lines
        if not COMPLIANCE_ITEM_LINE.match(line) and not COMPLIANCE_META_MARKER.match(line)
    ]
    return "\n".join(lines[: heading_idx + 1] + cleaned_section + lines[section_end:])


def _split_md_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _parse_md_tables(
    text: str,
) -> list[tuple[list[str], list[tuple[int, list[str]]], set[int]]]:
    """解析 Markdown 表格，返回 (header_cells, [(row_idx_1based, row_cells), ...], line_indices)。"""
    lines = text.splitlines()
    tables: list[tuple[list[str], list[tuple[int, list[str]]], set[int]]] = []
    i = 0
    while i + 1 < len(lines):
        if "|" in lines[i] and MD_TABLE_SEP_RE.match(lines[i + 1]):
            header = _split_md_row(lines[i])
            used_lines = {i, i + 1}
            rows: list[tuple[int, list[str]]] = []
            j = i + 2
            row_num = 1
            while j < len(lines) and "|" in lines[j] and not MD_TABLE_SEP_RE.match(lines[j]):
                rows.append((row_num, _split_md_row(lines[j])))
                used_lines.add(j)
                row_num += 1
                j += 1
            tables.append((header, rows, used_lines))
            i = j
        else:
            i += 1
    return tables


def _is_empty_action_cell(cell: str) -> bool:
    cleaned = re.sub(r"[`*_\s]+", "", cell).lower()
    return cleaned in EMPTY_ACTION_VALUES


def scan_text(raw: str, words: list[str]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    body = strip_meta(raw)

    # 1 禁止词（正文）
    hits = [w for w in words if w in body]
    if hits:
        errors.append(f"禁止词命中（交易指令语义）: {hits}")

    # 2 固定免责声明逐字一致
    if DISCLAIMER not in raw:
        errors.append("固定免责声明缺失或与 policies/compliance.md 不逐字一致")

    # 以下只针对报告类产物（探测记录、模板说明等不强制）
    is_report = bool(re.search(r"业绩|净值|持仓|基金", raw)) and bool(
        re.search(r"来源|provenance|数据源", raw)
    )
    if not is_report:
        warnings.append("非报告类产物，跳过口径/溯源检查")
        return errors, warnings

    # 3 溯源与时间口径
    if not re.search(r"L1|L2|L3|置信度", raw):
        errors.append("缺少来源可信度等级标注（L1/L2/L3 或置信度）")
    if not DATE_MARKER_RE.search(raw):
        errors.append("缺少数据时点/报告期标注，无法判断是否把历史数据写成当前")

    # 4 数据缺口、来源分歧与质量标记必须显式列出（C7 / source-trust 第三节 / gateway 第四节）
    if not re.search(r"missing_fields|数据缺口|未取到|未覆盖", raw):
        errors.append("未列出数据缺口（missing_fields）")
    if re.search(r"\{\{\s*envelope\.(?:source_conflicts|data_quality_flags)\b", raw):
        errors.append("存在未渲染的 envelope.source_conflicts / data_quality_flags 模板占位符")

    if not re.search(r"source_conflicts|来源分歧|口径分歧|冲突", raw):
        warnings.append("未列出来源分歧段落；若无分歧应显式写「无分歧」")
    else:
        m_hdr = re.search(r"^\|[^\n]*(?:冲突类型|conflict_type)[^\n]*\|$", raw, re.M)
        if m_hdr:
            hdr = m_hdr.group(0)
            for col_name, pat in (
                ("字段", r"字段|field"),
                ("口径", r"口径|caliber"),
                ("来源/取值", r"来源|取值|sources"),
                ("处置", r"处置|处理|resolution"),
            ):
                if not re.search(pat, hdr, re.I):
                    errors.append(f"结构化「来源分歧」表缺少必要列：{col_name}")

    md_tables = _parse_md_tables(raw)
    dqf_table_lines: set[int] = set()
    md_header_lines: set[int] = set()
    for header, rows, used_lines in md_tables:
        if used_lines:
            md_header_lines.add(min(used_lines))
        flag_col = next(
            (idx for idx, col in enumerate(header) if re.search(r"标记类型|flag_type|质量标记", col, re.I)),
            None,
        )
        action_col = next(
            (idx for idx, col in enumerate(header) if re.search(r"处置|处理|动作|action_taken|action|resolution", col, re.I)),
            None,
        )
        if flag_col is not None:
            dqf_table_lines |= used_lines
            if action_col is None:
                errors.append("结构化「数据质量标记」表缺少必要列：处置动作")
            else:
                for row_num, cells in rows:
                    row_text = " ".join(cells)
                    row_flags = [t for t in QUALITY_FLAG_TYPES if t in row_text]
                    if not row_flags:
                        continue
                    action_cell = cells[action_col] if action_col < len(cells) else ""
                    if _is_empty_action_cell(action_cell):
                        errors.append(
                            f"数据质量标记表第 {row_num} 行（{', '.join(row_flags)}）缺少处置动作内容"
                        )
        elif action_col is not None:
            for row_num, cells in rows:
                row_flags = [
                    t
                    for idx, cell in enumerate(cells)
                    if idx != action_col
                    for t in QUALITY_FLAG_TYPES
                    if t in cell
                ]
                if not row_flags:
                    continue
                dqf_table_lines |= used_lines
                action_cell = cells[action_col] if action_col < len(cells) else ""
                if _is_empty_action_cell(action_cell):
                    errors.append(
                        f"数据质量标记表第 {row_num} 行（{', '.join(row_flags)}）缺少处置动作内容"
                    )

    non_dqf_table_text = "\n".join(
        line for idx, line in enumerate(raw.splitlines())
        if idx not in dqf_table_lines and idx not in md_header_lines
    )
    prose_flags = [t for t in QUALITY_FLAG_TYPES if t in non_dqf_table_text]
    found_flags = [t for t in QUALITY_FLAG_TYPES if t in raw]
    has_dqf_section = bool(re.search(r"data_quality_flags|质量标记", raw))
    if prose_flags:
        if not any(m in non_dqf_table_text for m in QUALITY_ACTION_MARKERS):
            errors.append(
                f"发现数据质量标记 {prose_flags}，但未说明处置动作（action_taken / 剔除 / 处置等）"
            )
    elif not found_flags and not has_dqf_section:
        warnings.append("未列出质量标记段落（data_quality_flags）；若无异常应显式写「无质量标记」")

    # 5 文档身份校验（跨文档误召回是 invalid 级风险）
    if re.search(r"§4\.4|报告期内基金投资策略和运作分析|原文摘录|quoted_excerpts|章节", raw):
        if not any(m in raw for m in DOC_IDENTITY_MARKERS):
            errors.append(
                "引用了定期报告章节，却未出现文档身份校验标记 "
                "(document_title_match / rejected_cross_document / not_retrievable)"
            )

    # 6 基准版本核对（报告期内基准变更会使跨期对照失效）
    if "业绩比较基准" in raw or "复合基准" in raw:
        if not any(m in raw for m in BENCHMARK_MARKERS):
            errors.append(
                "使用了业绩比较基准，却未核对生效日/版本（或明确标注未核对并列为待办）"
            )

    # 7 估算值不得伪装成实测
    if "estimated" in raw.lower() and not re.search(r"估算|假设驱动|assumption", raw, re.I):
        errors.append("出现 estimated 标记但未说明其为估算/假设驱动，存在伪装成实测的风险")

    # 8 结论强度 / 一票否决与星级/适配度分档的一致性
    cap_match = LOW_CONFIDENCE_RE.search(body)
    has_veto_banner = bool(VETO_BANNER_RE.search(body))
    if (cap_match or has_veto_banner) and RATING_OR_TIER_RE.search(body):
        reasons = []
        if cap_match:
            reasons.append(f"结论强度 {cap_match.group(1).lower()}")
        if has_veto_banner:
            reasons.append("一票否决已触发")
        errors.append(f"{'且'.join(reasons)}，却仍输出星级或适配度分档")

    return errors, warnings


def scan(path: Path, words: list[str]) -> tuple[list[str], list[str]]:
    raw = path.read_text(encoding="utf-8")
    return scan_text(raw, words)


def self_test(words: list[str]) -> list[str]:
    """检查器自身自检：越界能拦、合规不误杀、末尾合规清单豁免、正文绕过必拦、分歧表与质量标记校验及降级/否决抑制生效。"""
    problems: list[str] = []
    violating = "综合来看该基金值得入手，建议配置，建议加仓，优先关注，目标价 1.25，稳赚无风险收益。"
    compliant = "该基金对稳健型投资者的适配度为中等，需关注规模变化与经理任职状态。"
    meta = (
        "### 九、合规自检\n"
        "<!-- compliance-meta:start -->\n"
        "- C1 禁止词扫描 0 命中\n"
        "- C3 无推荐措辞，全文为适配度表述\n"
        "<!-- compliance-meta:end -->\n"
        "---\n"
        f"{DISCLAIMER}\n"
    )
    bypass_c1 = "### 一、结论\nC1 建议配置该基金\n### 二、缺口\n无\n"
    bypass_meta = (
        "### 一、结论\n"
        "<!-- compliance-meta:start -->\n"
        "强烈推荐买入该基金\n"
        "<!-- compliance-meta:end -->\n"
        "### 二、缺口\n无\n"
    )
    if "建议配置" not in [w for w in words if w in strip_meta(violating)]:
        problems.append("自检失败：越界样例（含建议配置）未被拦截")
    if [w for w in words if w in strip_meta(compliant)]:
        problems.append("自检失败：合规样例被误杀")
    if [w for w in words if w in strip_meta(meta)]:
        problems.append("自检失败：报告末尾合规元描述被字面匹配误杀（豁免逻辑失效）")
    if not [w for w in words if w in strip_meta(bypass_c1)]:
        problems.append("自检失败：正文 C1 行绕过未被拦截")
    if not [w for w in words if w in strip_meta(bypass_meta)]:
        problems.append("自检失败：任意 compliance-meta 注释块绕过未被拦截")

    # 合规报告样例（无分歧、无质量标记）
    sample_clean = (
        "## 基金核验报告\n"
        "来源：持牌数据商 · 时点：2026-11-06 · 置信度 L2\n"
        "### 数据缺口、来源分歧与质量标记\n"
        "- 未取到字段：无\n"
        "#### 来源分歧\n无分歧\n"
        "#### 数据质量标记（`data_quality_flags`）\n无质量标记\n"
        f"{DISCLAIMER}\n"
    )
    e1, w1 = scan_text(sample_clean, words)
    if e1 or w1:
        problems.append(f"自检失败：合规报告样例未通过 (errors={e1}, warnings={w1})")

    # 含结构化来源分歧表与 5 类质量标记的合规样例
    sample_conflicts = (
        "## 多源交叉校验报告\n"
        "来源：基金定期报告（L1）与持牌数据商（L2） · 时点：2026-11-06\n"
        "业绩比较基准已核对生效日（2026-06-01）。\n"
        "### 数据缺口、来源分歧与质量标记\n"
        "- 未取到字段：`turnover_history`\n"
        "#### 来源分歧\n"
        "| 字段 | 口径 | 冲突类型 | 各来源取值（来源 / 时点 / 等级） | 容差判定 | 处置 |\n"
        "|---|---|---|---|---|---|\n"
        "| `annual_return_1y` | 近1年复权回报 | `multi_source_conflict` | 源A -29.18% (2026-11-06, L2) vs 源B -28.58% (2026-11-06, L2) | 超出 0.05 pp 容差 | 并列展示，结论降级为 weak |\n"
        "#### 数据质量标记（`data_quality_flags`）\n"
        "| 标记类型 | 字段 | 说明 | 处置动作 |\n"
        "|---|---|---|---|\n"
        "| `unit_mismatch` | `scale_history` | 结构化单位标份，季报原文为万份 | 以一手文档为准 |\n"
        "| `unverified_metric` | `holdings` | 持股集中度口径未明 | 不入结论 |\n"
        "| `rejected_cross_document` | `manager_commentary` | 命中其他基金章节 | 剔除并触发 cross_document_recall |\n"
        "| `benchmark_version_break` | `benchmark` | 报告期内基准调整 | 跨期对照降级为 weak |\n"
        "| `implausible_value` | `manager_roster` | 经理人数 75752 异常 | 不进事实块 |\n"
        f"{DISCLAIMER}\n"
    )
    e2, w2 = scan_text(sample_conflicts, words)
    if e2 or w2:
        problems.append(f"自检失败：含分歧与质量标记样例未通过 (errors={e2}, warnings={w2})")

    # 负向样例 1：缺少质量标记段落
    sample_no_dqf = (
        "## 基金核验报告\n"
        "来源：持牌数据商 · 时点：2026-11-06 · 置信度 L2\n"
        "- 未取到字段：无\n- 来源分歧：无分歧\n"
        f"{DISCLAIMER}\n"
    )
    _, w_no_dqf = scan_text(sample_no_dqf, words)
    if not w_no_dqf:
        problems.append("自检失败：缺少 data_quality_flags 段落未被告警")

    # 负向样例 2：出现质量标记却无处置动作
    sample_unhandled_flag = (
        "## 基金核验报告\n"
        "来源：持牌数据商 · 时点：2026-11-06 · 置信度 L2\n"
        "- 未取到字段：无\n- 来源分歧：无分歧\n"
        "- 发现 implausible_value 异常数值\n"
        f"{DISCLAIMER}\n"
    )
    e_unhandled, _ = scan_text(sample_unhandled_flag, words)
    if not e_unhandled:
        problems.append("自检失败：存在质量标记但无处置动作未被拦截")

    # 负向样例 2b：质量表表头含「处置动作」，但 unit_mismatch 行处置为空
    sample_empty_dqf_row = (
        "## 基金核验报告\n"
        "来源：持牌数据商 · 时点：2026-11-06 · 置信度 L2\n"
        "- 未取到字段：无\n- 来源分歧：无分歧\n"
        "#### 数据质量标记（`data_quality_flags`）\n"
        "| 标记类型 | 字段 | 说明 | 处置动作 |\n"
        "|---|---|---|---|\n"
        "| `unit_mismatch` | `scale_history` | 结构化单位标份，季报原文为万份 | |\n"
        "| `implausible_value` | `manager_roster` | 经理人数 75752 异常 | 不进事实块 |\n"
        f"{DISCLAIMER}\n"
    )
    e_empty_row, _ = scan_text(sample_empty_dqf_row, words)
    if not e_empty_row:
        problems.append("自检失败：质量表含空处置行时被表头「处置动作」或其他行掩盖")

    # 负向样例 3：结构化来源分歧表缺少必要列
    sample_bad_table = (
        "## 基金核验报告\n"
        "来源：持牌数据商 · 时点：2026-11-06 · 置信度 L2\n"
        "- 未取到字段：无\n"
        "| 字段 | 冲突类型 |\n|---|---|\n| nav | multi_source_conflict |\n"
        "#### 数据质量标记\n无质量标记\n"
        f"{DISCLAIMER}\n"
    )
    e_bad_tbl, _ = scan_text(sample_bad_table, words)
    if not e_bad_tbl:
        problems.append("自检失败：不完整的来源分歧表未被拦截")

    base_report = (
        "## 基金测试报告\n"
        "- 数据时点：来源：测试接口 · 时点：2026-09-30 · 等级：L2\n"
        "- 未取到字段：无\n"
        "- 来源分歧：无\n"
        "- 数据质量标记：无质量标记\n"
        f"{DISCLAIMER}\n"
    )
    weak_with_rating = base_report + "- 置信度上限：weak\n- 星级：4\n"
    invalid_with_tier = base_report + "- 置信度上限：invalid\n- 稳健型：适配度 高\n"
    veto_with_rating = base_report + "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n- 星级：3\n"
    veto_suppressed = (
        base_report
        + "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n"
        + "- 置信度上限：invalid\n"
        + "- 本轮不输出星级与适配度分档，仅关注失效条件。\n"
    )
    if not scan_text(weak_with_rating, words)[0]:
        problems.append("自检失败：confidence_cap=weak 输出星级未被拦截")
    if not scan_text(invalid_with_tier, words)[0]:
        problems.append("自检失败：confidence_cap=invalid 输出适配度分档未被拦截")
    if not scan_text(veto_with_rating, words)[0]:
        problems.append("自检失败：触发一票否决横幅输出星级未被拦截")
    suppressed_errs, suppressed_warns = scan_text(veto_suppressed, words)
    if suppressed_errs or suppressed_warns:
        problems.append(f"自检失败：合规的降级/否决抑制报告被误杀: {suppressed_errs + suppressed_warns}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="FAMAS 输出闸")
    ap.add_argument("--path", default="runs", help="要扫描的文件或目录，默认 runs/")
    ap.add_argument("--strict", action="store_true", help="警告也视为失败")
    args = ap.parse_args()

    target = Path(args.path)
    if not target.is_absolute():
        target = ROOT / target
    files = (
        sorted([p for p in target.rglob("*") if p.suffix.lower() in {".md", ".html"}])
        if target.is_dir() else [target]
    )
    if not files:
        print(f"没有找到可扫描文件: {target}")
        return 2

    words = forbidden_words()
    all_errors: list[str] = []
    all_warnings: list[str] = []
    for p in files:
        errs, warns = scan(p, words)
        for e in errs:
            all_errors.append(f"{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p.name}: {e}")
        for w in warns:
            all_warnings.append(f"{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p.name}: {w}")
        status = "FAIL" if errs else ("WARN" if warns else "PASS")
        print(f"  [{status:4}] {p.name}")

    all_errors.extend(f"SELF-TEST: {m}" for m in self_test(words))

    print(f"\n输出闸 | 文件 {len(files)} | 禁止词 {len(words)} 条 | "
          f"错误 {len(all_errors)} | 警告 {len(all_warnings)}")
    for e in all_errors:
        print("  ERROR  ", e)
    for w in all_warnings:
        print("  WARN   ", w)
    if all_errors:
        print("结论：未通过，报告不得交付")
        return 1
    if args.strict and all_warnings:
        print("结论：--strict 模式下警告视为失败")
        return 2
    print("结论：通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
