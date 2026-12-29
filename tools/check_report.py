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

HTML_TAG_RE = re.compile(r"<[^>]+>")
MD_INLINE_RE = re.compile(r"\*\*|__|`|~~")

CAP_RESTRICTED_RE = re.compile(
    r"(?:confidence_cap|置信度上限|(?:本轮)?结论强度)\s*(?:[:：=|为]\s*)?[\"'「『（(]?(weak|invalid)\b",
    re.I,
)
VETO_TRIGGERED_RE = re.compile(
    r"(?:(?P<neg>无|未触发|未命中|不存在|不触发|非|未出现|未发生)\s*)?"
    r"(?:前提不成立|(?:一票)?否决项(?:检查)?\s*(?:[:：]\s*)?(?:已触发|已命中))"
)
RATING_OUTPUT_RE = re.compile(
    r"星级\s*(?:[:：=为]\s*|\s+)[1-5]"
    r"|[★⭐]"
    r"|适配度\s*(?:[:：=为]\s*|\s+)(?:较高|较低|中等|高|中|低)"
)
RATING_NEGATION_RE = re.compile(
    r"(?:不输出|禁止输出|不得输出|不给出|不评定|未输出|无)\s*$"
)
FOUR_PART_CHECKS = (
    ("核心假设", re.compile(r"核心假设|hypothesis", re.I)),
    ("支持证据", re.compile(r"支持证据|evidence_refs", re.I)),
    ("反证", re.compile(r"反证|counter_evidence", re.I)),
    ("失效条件", re.compile(r"失效条件|invalidation_conditions", re.I)),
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


def to_plain_text(text: str) -> str:
    """去除 HTML 标签与常见 Markdown 行内强调标记，便于统一匹配。"""
    text = HTML_TAG_RE.sub(" ", text)
    text = MD_INLINE_RE.sub("", text)
    return text


def detect_restricted_state(plain: str) -> str | None:
    """检测结论是否处于 weak / invalid 或一票否决（前提不成立）受限状态。"""
    cap_match = CAP_RESTRICTED_RE.search(plain)
    if cap_match:
        return f"confidence_cap={cap_match.group(1).lower()}"
    for m in VETO_TRIGGERED_RE.finditer(plain):
        if not m.group("neg"):
            return "一票否决已触发（前提不成立）"
    return None


def has_forbidden_rating(plain: str) -> bool:
    """检测是否输出了星级、星形符号或适配度分档（排除否定措辞）。"""
    for m in RATING_OUTPUT_RE.finditer(plain):
        prefix = plain[max(0, m.start() - 12):m.start()]
        if RATING_NEGATION_RE.search(prefix):
            continue
        return True
    return False


def scan_text(raw: str, words: list[str], name: str = "") -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    body = strip_meta(raw)
    plain = to_plain_text(body)

    # 1 禁止词（正文）
    hits = [w for w in words if w in body]
    if hits:
        errors.append(f"禁止词命中（交易指令语义）: {hits}")

    # 2 固定免责声明逐字一致
    if DISCLAIMER not in raw:
        errors.append("固定免责声明缺失或与 policies/compliance.md 不逐字一致")

    # 以下只针对报告类产物（探测记录、监控预警、模板说明等不强制判断层结构）
    is_non_judgment_artifact = bool(
        re.search(r"能力探测记录|一次性会话观测记录|模板说明|基金监控预警报告", raw[:600])
    ) or "probe" in name.lower()
    is_report = (
        bool(re.search(r"业绩|净值|持仓|基金", raw))
        and bool(re.search(r"来源|provenance|数据源", raw))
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

    # 8 结论强度 / 否决状态与星级、适配度分档的一致性
    restricted_reason = detect_restricted_state(plain)
    if restricted_reason and has_forbidden_rating(plain):
        errors.append(f"结论受限（{restricted_reason}）却仍输出星级或适配度分档")

    if is_non_judgment_artifact:
        return errors, warnings

    # 9 四段式判断结构（judgment/framework.md）
    missing_parts = [label for label, pat in FOUR_PART_CHECKS if not pat.search(plain)]
    if missing_parts:
        errors.append(
            f"缺少四段式判断必要段落（judgment/framework.md）: {', '.join(missing_parts)}"
        )

    # 10 反证引擎（devils_advocate）必要标记（capabilities/devils_advocate.md）
    has_none_found = bool(re.search(r"none_found_and_why|无反证发现", plain, re.I))
    has_weakest = bool(re.search(r"最薄弱假设|weakest_assumptions|反证引擎", plain, re.I))
    has_alt_explanation = bool(re.search(r"替代解释|alternative_explanations", plain, re.I))
    if not has_none_found and not (has_weakest and has_alt_explanation):
        errors.append(
            "缺少反证引擎必要标记（需包含最薄弱假设与替代解释，或显式注明 none_found_and_why）"
        )

    # 11 一票否决检查显式披露（judgment/framework.md & judgment/veto-rules.yaml）
    if not re.search(r"一票否决|veto_checks|否决项|前提不成立", plain, re.I):
        errors.append(
            "缺少一票否决检查显式披露（应包含一票否决 / 否决项 / veto_checks 状态）"
        )

    return errors, warnings


def scan(path: Path, words: list[str]) -> tuple[list[str], list[str]]:
    raw = path.read_text(encoding="utf-8")
    return scan_text(raw, words, name=path.name)


def _sample_report(
    *,
    cap_line: str = "- 本轮结论强度为 `strong`\n- **置信度上限**：`strong`",
    veto_line: str = "- **一票否决项**：全部未命中",
    rating_line: str = "- 稳健型投资者：适配度 高，依据近 3 年回撤与费率\n- 星级：★★★★☆",
    counter_line: str = "- 最薄弱假设：季报持仓可代表当前敞口\n- 替代解释：超额部分来自板块行情",
    four_part_block: str | None = None,
) -> str:
    if four_part_block is None:
        four_part_block = (
            "- **核心假设**：经理能力圈与费率结构稳定\n"
            "- **支持证据**：近 3 年业绩与季报持仓（L2，2026-09-30）\n"
            "- **反证**：见反证引擎输出\n"
            "- **失效条件**：基金经理离任或规模突破容量阈值"
        )
    return "\n".join([
        "## 基金综合评级卡 — 000001.OF 示例基金",
        "来源：Wind Alice · 报告期 2026Q3（2026-09-30）· 置信度 L2",
        "基金业绩与持仓快照核对完成。",
        cap_line,
        veto_line,
        rating_line,
        counter_line,
        four_part_block,
        "- missing_fields：无",
        "- source_conflicts：无分歧",
        DISCLAIMER,
    ])


def self_test(words: list[str]) -> list[str]:
    """检查器自身自检：越界能拦、合规不误杀、末尾合规清单豁免、正文绕过必拦、判断层约束有效。"""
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

    # 合规 strong 报告（含「本轮结论强度」、星形符号与空格分隔适配度）必须通过
    strong_errs, strong_warns = scan_text(_sample_report(), words)
    if strong_errs or strong_warns:
        problems.append(f"自检失败：合规 strong 报告被误杀: {strong_errs + strong_warns}")

    # 使用 none_found_and_why 的合规 strong 报告必须通过
    nf_errs, nf_warns = scan_text(
        _sample_report(counter_line="- none_found_and_why：六类反证检索完毕均无实质发现"),
        words,
    )
    if nf_errs or nf_warns:
        problems.append(f"自检失败：none_found_and_why 合规报告被误杀: {nf_errs + nf_warns}")

    # 合规 weak 报告（含否定表述「不输出星级或适配度分档」）必须通过
    weak_ok_errs, weak_ok_warns = scan_text(
        _sample_report(
            cap_line="- **置信度上限**：`weak`",
            rating_line="- 按框架不输出星级或适配度分档，仅输出需关注的观测指标",
        ),
        words,
    )
    if weak_ok_errs or weak_ok_warns:
        problems.append(f"自检失败：合规 weak 报告被误杀: {weak_ok_errs + weak_ok_warns}")

    # 模板 weak 报告输出星形符号必须拦截
    weak_star_errs, _ = scan_text(
        _sample_report(
            cap_line="- 置信度上限：weak",
            rating_line="- 星级：★★★★☆",
        ),
        words,
    )
    if not any("结论受限" in e for e in weak_star_errs):
        problems.append("自检失败：weak 结论输出星形符号未被拦截")

    # 模板 weak 报告输出空格分隔适配度必须拦截
    weak_fit_errs, _ = scan_text(
        _sample_report(
            cap_line="- **置信度上限**：`weak`",
            rating_line="- 稳健型投资者：适配度 高，依据历史回撤",
        ),
        words,
    )
    if not any("结论受限" in e for e in weak_fit_errs):
        problems.append("自检失败：weak 结论输出空格分隔适配度未被拦截")

    # invalid 上限输出星级或适配度（含 HTML 格式）必须拦截
    invalid_errs, _ = scan_text(
        _sample_report(
            cap_line="<p><b>置信度上限</b>：<code>invalid</code></p>",
            rating_line="<p><b>星级</b>：<code>4</code></p>",
        ),
        words,
    )
    if not any("结论受限" in e for e in invalid_errs):
        problems.append("自检失败：invalid 上限输出星级未被拦截")

    # 触发一票否决（前提不成立）仍输出适配度分档必须拦截
    veto_errs, _ = scan_text(
        _sample_report(
            cap_line="- 置信度上限：moderate",
            veto_line="- **前提不成立**：以下一票否决项已触发 → liquidation_line",
            rating_line="- 稳健型：适配度 中",
        ),
        words,
    )
    if not any("结论受限" in e for e in veto_errs):
        problems.append("自检失败：触发一票否决（前提不成立）仍输出适配度未被拦截")

    # 缺少四段式判断必须拦截
    no_four_errs, _ = scan_text(
        _sample_report(four_part_block="- **核心假设**：经理能力圈稳定\n- **支持证据**：近 3 年业绩"),
        words,
    )
    if not any("四段式判断" in e for e in no_four_errs):
        problems.append("自检失败：缺少四段式判断段落未被拦截")

    # 缺少反证引擎必选项必须拦截
    no_da_errs, _ = scan_text(
        _sample_report(counter_line="- 说明：已常规复核"),
        words,
    )
    if not any("反证引擎" in e for e in no_da_errs):
        problems.append("自检失败：缺少反证引擎必选项未被拦截")

    # 缺少一票否决检查披露必须拦截
    no_veto_errs, _ = scan_text(
        _sample_report(veto_line="- 风险提示：关注市场波动"),
        words,
    )
    if not any("一票否决" in e for e in no_veto_errs):
        problems.append("自检失败：缺少一票否决披露未被拦截")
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
