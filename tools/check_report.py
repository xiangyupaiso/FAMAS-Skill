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
  * 按二级/三级标题切分报告章节，核查含数值表格或关键指标的事实章节的分节溯源，
    并检查 source_conflicts 冲突范围标注与 data_quality_flags 汇总段落。
  * 不取任何行情数据、不联网、不修改被扫描文件。
"""
from __future__ import annotations

import argparse
import html as html_lib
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
    r"\b\d{4}-\d{2}(?:-\d{2})?\b|\b\d{4}(?:Q[1-4]|H[12])\b|\d{4}年|报告期|时点|截止|截至"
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
QUALITY_FLAG_MARKERS = (
    "implausible_value",
    "unit_mismatch",
    "unverified_metric",
    "rejected_cross_document",
)

NON_REPORT_MARKER_RE = re.compile(
    r"能力探测记录|首启自检\s*/\s*能力探测|一次性会话观测记录",
)

NON_FACT_SECTION_RE = re.compile(
    r"合规闸|合规自检|核心风险提示|风险提示|免责声明|数据说明|数据缺口|来源分歧|"
    r"source_conflicts|data_quality_flags|数据质量标记|质量标记汇总|"
    r"反证与四段式|反证引擎|四段式判断|首屏结论|判断层结果|字段覆盖与判断|"
    r"本轮跑出的真实问题|真实问题",
    re.I,
)

SECTION_SOURCE_RE = re.compile(
    r"来源|数据源|provenance|接口|季报|年报|中期报告|招募说明书|公告",
    re.I,
)
SECTION_TIME_RE = re.compile(
    r"20\d{2}-\d{2}-\d{2}|20\d{2}[QH][1-4]|20\d{2}\s*年|YYYYQ|报告期|时点|截止|截至|披露日|as_of",
    re.I,
)
SECTION_TRUST_RE = re.compile(r"\bL[123]\b")

NUMERIC_TABLE_RE = re.compile(
    r"\|[^\n]*-?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*%|\s*亿元|\s*万元|\s*百万元|\s*份|\s*pp|\s*元|\s*/\s*\d+)[^\n]*\||"
    r"\|[^|\n]*-?\d+\.\d+[^|\n]*\|"
)
KEY_METRIC_RE = re.compile(
    r"(?:回报|收益|净值|回撤|夏普|卡玛|波动率|管理费|托管费|费率|规模|资产净值|份额|占净值比|占比|市值|利润|排名|换手率|集中度)"
    r"[^\n]{0,24}(?<![A-Za-z0-9-])(?<!20\d{2}-)-?\d+(?:,\d{3})*(?:\.\d+)?(?![-\d])|"
    r"-?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|亿元|万元|百万元|pp)"
)

CONFLICT_SECTION_RE = re.compile(r"来源分歧|source_conflicts|口径分歧|数据缺口与来源分歧", re.I)
CONFLICT_SCOPE_RE = re.compile(
    r"同源内部冲突|同源分歧|同源不同调用|单源内部冲突|单源分歧|"
    r"跨源分歧|跨源冲突|多源分歧|多源冲突|多源交叉|"
    r"same_source|cross_source|conflict_scope",
    re.I,
)
NO_CONFLICT_RE = re.compile(r"无分歧|暂无分歧|未发现分歧|无来源分歧|source_conflicts\s*[:：=]\s*(?:无|空|\[\])", re.I)

DATA_QUALITY_SUMMARY_HEADING_RE = re.compile(
    r"data_quality_flags|数据质量标记|质量标记汇总",
    re.I,
)
DATA_QUALITY_SUMMARY_LABEL_RE = re.compile(
    r"(?:^|\n)\s*(?:[-*]\s*)?(?:\*{0,2}`?data_quality_flags`?\*{0,2}|"
    r"\*{0,2}数据质量标记(?:汇总)?\*{0,2})\s*[:：]",
    re.I,
)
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


def html_to_markdown_sections(raw: str) -> str:
    """将 HTML 去标签并保留 <h2>/<h3> 章节边界与表格行，供分节扫描复用。"""
    txt = re.sub(r"<(style|script)\b[^>]*>.*?</\1>", "", raw, flags=re.S | re.I)

    def _heading(m: re.Match[str]) -> str:
        level = int(m.group(1))
        inner = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        prefix = "##" if level == 2 else "###"
        return f"\n{prefix} {inner}\n"

    txt = re.sub(r"<h([23])\b[^>]*>(.*?)</h\1>", _heading, txt, flags=re.S | re.I)
    txt = re.sub(r"<tr\b[^>]*>", "\n| ", txt, flags=re.I)
    txt = re.sub(r"</t[hd]>", " | ", txt, flags=re.I)
    txt = re.sub(r"</tr>", "\n", txt, flags=re.I)
    txt = re.sub(r"<(?:br|p|div|li|section|header|footer)\b[^>]*>", "\n", txt, flags=re.I)
    txt = re.sub(r"</(?:p|div|li|section|header|footer|ul|ol|table)>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", "", txt)
    return html_lib.unescape(txt)


def split_sections(text: str, is_html: bool = False) -> list[tuple[str, str]]:
    """按二级（##）和三级（###）标题切分报告章节。"""
    normalized = html_to_markdown_sections(text) if is_html else text
    matches = list(re.finditer(r"^(#{2,3})\s+(.+?)\s*$", normalized, re.M))
    if not matches:
        return []
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        title = m.group(2).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(normalized)
        content = normalized[start:end].strip()
        if content:
            sections.append((title, content))
    return sections


def _has_numeric_or_metric(content: str) -> bool:
    return bool(NUMERIC_TABLE_RE.search(content) or KEY_METRIC_RE.search(content))


def _check_section_provenance(sections: list[tuple[str, str]], errors: list[str]) -> None:
    for title, content in sections:
        if NON_FACT_SECTION_RE.search(title):
            continue
        if not _has_numeric_or_metric(content):
            continue
        missing: list[str] = []
        if not SECTION_SOURCE_RE.search(content):
            missing.append("来源")
        if not SECTION_TIME_RE.search(content):
            missing.append("时点/报告期")
        if not SECTION_TRUST_RE.search(content):
            missing.append("可信度等级(L1/L2/L3)")
        if missing:
            errors.append(
                f"事实章节「{title}」包含数值表格或关键指标，但缺少分节溯源标注（缺: {'、'.join(missing)}）"
            )


def _check_source_conflicts_scope(
    sections: list[tuple[str, str]],
    body: str,
    warnings: list[str],
) -> None:
    conflict_blocks: list[str] = []
    for title, content in sections:
        if CONFLICT_SECTION_RE.search(title):
            conflict_blocks.append(content)
    if not conflict_blocks:
        # 兼容未设独立分歧标题、但在正文中列出 source_conflicts 条目的报告
        m = re.search(
            r"(?:`?source_conflicts`?|来源分歧|口径分歧)[^\n]*\n?(?:.*\n){0,12}",
            body,
            re.I,
        )
        if m:
            conflict_blocks.append(m.group(0))

    if not conflict_blocks:
        return

    combined = "\n".join(conflict_blocks)
    if NO_CONFLICT_RE.search(combined) and not re.search(r"\|.*\|.*\n\|[-:| ]+\|", combined):
        return

    has_conflict_entries = bool(
        re.search(r"\|[^\n]+\|[^\n]+\|", combined)
        or re.search(r"(?:^|\n)\s*(?:[-*]|\d+[.)])\s+.*(?:分歧|冲突|vs|不一致)", combined, re.I)
        or re.search(r"(?:分歧|冲突).*(?:vs|不一致|source_conflicts)", combined, re.I)
    )
    if has_conflict_entries and not CONFLICT_SCOPE_RE.search(combined):
        warnings.append(
            "来源分歧（source_conflicts）列出分歧条目但未显式标注冲突范围"
            "（如「同源内部冲突」或「跨源分歧」），避免将单源多次调用分歧误记为跨源验证"
        )


def _check_data_quality_flags(
    sections: list[tuple[str, str]],
    body: str,
    errors: list[str],
) -> None:
    found = [m for m in QUALITY_FLAG_MARKERS if m in body]
    if not found:
        return
    has_summary_heading = any(
        DATA_QUALITY_SUMMARY_HEADING_RE.search(title) for title, _ in sections
    )
    has_summary_label = bool(DATA_QUALITY_SUMMARY_LABEL_RE.search(body))
    if not (has_summary_heading or has_summary_label):
        errors.append(
            f"正文出现异常质量标记 {found}，但缺少显式的 data_quality_flags 汇总段落"
        )


def scan_text(
    raw: str,
    words: list[str],
    *,
    name: str = "",
    is_html: bool = False,
) -> tuple[list[str], list[str]]:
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

    # 豁免探测记录等已知非报告产物（如 runs/2026-11-07/field_probe.md）
    if "field_probe" in name.lower() or NON_REPORT_MARKER_RE.search(raw):
        return errors, warnings

    # 以下只针对报告类产物（模板说明等不强制）
    is_report = bool(re.search(r"业绩|净值|持仓|基金", raw)) and bool(
        re.search(r"来源|provenance|数据源", raw)
    )
    if not is_report:
        warnings.append("非报告类产物，跳过口径/溯源检查")
        return errors, warnings

    plain_body = html_to_markdown_sections(body) if is_html else body
    sections = split_sections(body, is_html=is_html)

    # 3 溯源与时间口径（全文 + 分节）
    if not re.search(r"L1|L2|L3|置信度", raw):
        errors.append("缺少来源可信度等级标注（L1/L2/L3 或置信度）")
    if not DATE_MARKER_RE.search(raw):
        errors.append("缺少数据时点/报告期标注，无法判断是否把历史数据写成当前")
    if sections:
        _check_section_provenance(sections, errors)

    # 4 数据缺口与来源分歧必须显式列出（C7 / source-trust 第三节）
    if not re.search(r"missing_fields|数据缺口|未取到|未覆盖", raw):
        errors.append("未列出数据缺口（missing_fields）")
    if not re.search(r"source_conflicts|来源分歧|口径分歧|冲突", raw):
        warnings.append("未列出来源分歧段落；若无分歧应显式写「无分歧」")
    else:
        _check_source_conflicts_scope(sections, plain_body, warnings)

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

    # 9 data_quality_flags 异常标记汇总段落校验
    _check_data_quality_flags(sections, plain_body, errors)

    return errors, warnings


def scan(path: Path, words: list[str]) -> tuple[list[str], list[str]]:
    raw = path.read_text(encoding="utf-8")
    return scan_text(
        raw,
        words,
        name=path.name,
        is_html=path.suffix.lower() == ".html",
    )


def self_test(words: list[str]) -> list[str]:
    """检查器自身自检：越界能拦、合规不误杀、末尾合规清单豁免、正文绕过必拦、降级/否决抑制、分节溯源、冲突范围、质量标记汇总与 HTML 兼容。"""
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

    # 1) 完整合规报告应 0 错误 0 警告
    good_report = (
        "# 基金分析报告\n\n"
        "## 一、业绩表现\n"
        "来源：Wind Alice · 基金业绩接口 · 截止 2026-11-06 · 置信度 L2。\n"
        "| 窗口 | 基金回报 |\n|---|---:|\n| 近1年 | -10.50% |\n\n"
        "## 二、数据缺口与来源分歧\n"
        "- `missing_fields`：turnover_history\n"
        "- `source_conflicts`（同源内部冲突）：\n"
        "| 分歧 | 处置 |\n|---|---|\n| 回报 -10.5% vs -10.2% | 采用带窗口版本 |\n\n"
        "## 三、data_quality_flags\n"
        "- `implausible_value`：基金经理人数异常，已剔除。\n\n"
        f"{DISCLAIMER}\n"
    )
    errs, warns = scan_text(good_report, words, name="good.md")
    if errs or warns:
        problems.append(f"自检失败：合规报告样例应通过，但返回 errs={errs}, warns={warns}")

    # 2) 分节缺溯源应报 ERROR
    bad_section = (
        "# 基金分析报告\n\n"
        "## 一、业绩表现\n"
        "来源：Wind Alice · 截止 2026-11-06 · L2。\n"
        "| 窗口 | 基金回报 |\n|---|---:|\n| 近1年 | -10.50% |\n\n"
        "## 二、持仓明细\n"
        "| 证券 | 占净值比 |\n|---|---:|\n| 贵州茅台 | 6.37% |\n\n"
        "## 三、数据缺口与来源分歧\n"
        "- `missing_fields`：无\n- `source_conflicts`：无分歧\n\n"
        f"{DISCLAIMER}\n"
    )
    errs, _ = scan_text(bad_section, words, name="bad_section.md")
    if not any("持仓明细" in e for e in errs):
        problems.append("自检失败：缺少分节溯源的事实章节未被拦截")

    # 3) source_conflicts 缺冲突范围应报 WARN
    bad_conflict = good_report.replace("（同源内部冲突）", "")
    _, warns = scan_text(bad_conflict, words, name="bad_conflict.md")
    if not any("冲突范围" in w for w in warns):
        problems.append("自检失败：缺少冲突范围标注的 source_conflicts 未触发警告")

    # 4) 出现异常标记但缺 data_quality_flags 汇总段落应报 ERROR
    bad_flags = good_report.replace("## 三、data_quality_flags\n", "## 三、其他说明\n")
    errs, _ = scan_text(bad_flags, words, name="bad_flags.md")
    if not any("data_quality_flags" in e for e in errs):
        problems.append("自检失败：出现 implausible_value 但缺 data_quality_flags 汇总段落未被拦截")

    # 5) HTML 报告应正确去标签切分章节
    html_report = (
        "<html><body>"
        "<h2>一、业绩表现</h2>"
        "<p>来源：Wind Alice · 截止 2026-11-06 · L2</p>"
        "<table><tr><th>窗口</th><th>回报</th></tr><tr><td>近1年</td><td>-10.50%</td></tr></table>"
        "<h2>二、数据缺口与来源分歧</h2>"
        "<p>missing_fields：无；source_conflicts：无分歧</p>"
        f"<footer>{DISCLAIMER}</footer>"
        "</body></html>"
    )
    errs, warns = scan_text(html_report, words, name="good.html", is_html=True)
    if errs or warns:
        problems.append(f"自检失败：合规 HTML 报告样例应通过，但返回 errs={errs}, warns={warns}")

    # 6) 降级 / 一票否决抑制星级与适配度分档
    base_report = (
        "## 基金测试报告\n"
        "- 数据时点：来源：测试接口 · 时点：2026-09-30 · 等级：L2\n"
        "- 未取到字段：无\n"
        "- 来源分歧：无\n"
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="FAMAS 输出闸")
    ap.add_argument("--path", default="runs", help="要扫描的文件或目录，默认 runs/")
    ap.add_argument("--strict", action="store_true", help="警告也视为失败")
    args = ap.parse_args(argv)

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
