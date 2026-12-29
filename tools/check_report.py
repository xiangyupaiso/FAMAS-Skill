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
VETO_BANNER_RE = re.compile(
    r"前提不成立(?:（一票否决）|\(一票否决\))?(?:\*\*)?\s*[:：]"
    r"|一票否决项已触发"
)
RATING_OR_TIER_RE = re.compile(
    r"星级\s*[:：]\s*(?:[1-5]|★+)|适配度\s*(?:[:：]\s*|\s+)(?:高|中|低)"
)

LOCAL_PATH_LEAK_RE = re.compile(
    r"(?:"
    r"file://[^\s\"'<>)]+"
    r"|(?<![A-Za-z0-9_.:/-])/(?:Users|home|var/folders|private/var)/[^\s\"'<>)]+"
    r"|[A-Za-z]:\\(?:Users|Documents and Settings)\\[^\s\"'<>)]+"
    r")",
    re.I,
)
FIGURE_BLOCK_RE = re.compile(r"<figure\b[^>]*>.*?</figure>", re.I | re.S)
SVG_TAG_RE = re.compile(r"<svg\b", re.I)
CHART_PROVENANCE_SRC_RE = re.compile(r"来源|provenance|数据源", re.I)
CHART_PROVENANCE_TRUST_RE = re.compile(r"\bL[123]\b|置信度")


def find_local_path_leaks(text: str) -> list[str]:
    """检测本地文件路径泄露（file://、/Users/、/home/、Windows 绝对路径等）。"""
    seen: list[str] = []
    for m in LOCAL_PATH_LEAK_RE.finditer(text):
        hit = m.group(0)
        if hit not in seen:
            seen.append(hit)
    return seen


def find_unattributed_charts(html_text: str) -> list[str]:
    """检测 HTML 中缺少溯源标注（来源 + 置信度等级）的图表块。"""
    issues: list[str] = []
    figures = list(FIGURE_BLOCK_RE.finditer(html_text))
    for idx, m in enumerate(figures, 1):
        block = m.group(0)
        if not SVG_TAG_RE.search(block) and "chart" not in block.lower():
            continue
        has_src = bool(CHART_PROVENANCE_SRC_RE.search(block))
        has_trust = bool(CHART_PROVENANCE_TRUST_RE.search(block))
        if not (has_src and has_trust):
            issues.append(f"图表块 #{idx} 缺少溯源标注（需同时包含来源与 L1/L2/L3 置信度等级）")

    stripped_figures = FIGURE_BLOCK_RE.sub("", html_text)
    bare_svgs = len(SVG_TAG_RE.findall(stripped_figures))
    if bare_svgs:
        issues.append(f"存在 {bare_svgs} 个未封装在带溯源说明 <figure> 内的裸 <svg> 图表块")
    return issues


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


def scan_text(raw: str, words: list[str], *, is_html: bool = False) -> tuple[list[str], list[str]]:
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

    # 4 数据缺口与来源分歧必须显式列出（C7 / source-trust 第三节）
    if not re.search(r"missing_fields|数据缺口|未取到|未覆盖", raw):
        errors.append("未列出数据缺口（missing_fields）")
    if not re.search(r"source_conflicts|来源分歧|口径分歧|冲突", raw):
        warnings.append("未列出来源分歧段落；若无分歧应显式写「无分歧」")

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

    # 9 交付卫生检查：本地文件路径泄露拦截
    leaks = find_local_path_leaks(raw)
    if leaks:
        errors.append(f"交付卫生不通过：检测到本地文件路径泄露: {leaks[:5]}")

    # 10 交付卫生检查：HTML 无溯源图表块拦截
    if is_html:
        for chart_issue in find_unattributed_charts(raw):
            errors.append(f"交付卫生不通过：{chart_issue}")

    return errors, warnings


def scan(path: Path, words: list[str]) -> tuple[list[str], list[str]]:
    raw = path.read_text(encoding="utf-8")
    return scan_text(raw, words, is_html=path.suffix.lower() == ".html")


def self_test(words: list[str]) -> list[str]:
    """检查器自身自检：越界能拦、合规不误杀、末尾合规清单豁免、正文绕过必拦、降级/否决抑制生效。"""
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
    if not find_local_path_leaks("数据路径 file:///Users/alice/report.html 与 /home/bob/data.json"):
        problems.append("自检失败：本地文件路径泄露未被拦截")
    if find_local_path_leaks("仓库相对路径 runs/2026-11-07/first_run_report.html 属于合法引用"):
        problems.append("自检失败：仓库相对路径被误判为本地路径泄露")
    if not find_unattributed_charts('<figure class="chart-card"><svg></svg></figure>'):
        problems.append("自检失败：无溯源图表块未被拦截")
    if find_unattributed_charts(
        '<figure class="chart-card"><svg></svg><figcaption class="src">来源：Wind Alice · 时点：2026-11-06 · 等级：L2</figcaption></figure>'
    ):
        problems.append("自检失败：带完整溯源的图表块被误杀")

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
