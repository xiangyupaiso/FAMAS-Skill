#!/usr/bin/env python3
"""
FAMAS 输出闸 — 对运行产物做「渲染可见文本 + 合规(C1-C8) + 口径 + 溯源(L1-L4)」扫描

用法（在仓库任意位置）：
    python tools/check_report.py                     # 扫描 runs/ 下全部 .md/.html
    python tools/check_report.py --path PATH        # 指定文件或目录
    python tools/check_report.py --strict           # 警告也视为失败

与 tools/validate.py 的分工：
    validate.py   = 结构验证（仓库自身的 YAML/JSON/引用/编排）
    check_report  = 输出验证（实际交付给用户的报告能不能放行）

设计要点：
  * 仅使用 Python 标准库（html.parser / html / re / pathlib / argparse）。
  * 先提取渲染后的可见文本（剥离 HTML 注释、script/style、hidden / display:none /
    visibility:hidden 元素，并展平行内标签）再执行扫描，防止标签拆分或隐藏绕过。
  * 仅豁免报告末尾有界合规检查清单段内的 C1-C8 规则自检行，阻断正文 C1 行或任意
    compliance-meta 注释块包裹可见正文绕过扫描。
  * 非报告产物（如字段探测日志）须在文档首行显式标注 <!-- famas:non-report -->，
    且须具备探测/观测产物特征、不得含报告标题/结论/星级/适配度/一票否决或 L4 模型记忆
    来源，否则拒绝豁免并按报告执行完整 C2-C8 / 溯源检查。
  * 只读扫描：不取任何行情数据、不联网、不修改被扫描文件。
"""
from __future__ import annotations

import argparse
import html
from html.parser import HTMLParser
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DISCLAIMER = (
    "本报告仅作信息整理与适配度分析，不构成投资建议。"
    "基金过往业绩不预示未来表现。市场有风险，投资需谨慎。"
)

META_BLOCK = re.compile(
    r"<!--\s*compliance-meta:start\s*-->(.*?)<!--\s*compliance-meta:end\s*-->",
    re.S | re.I,
)

NON_REPORT_MARKER = re.compile(
    r"<!--\s*famas:non-report\b[^>]*-->|^\s*famas_artifact\s*:\s*non-report\s*$",
    re.I | re.M,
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

# C1/C3 等价交易与配置变体正则（见 policies/compliance.md 第三节 L41）
ALLOCATION_VARIANT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "等价配置/加仓变体",
        re.compile(
            r"(?:可以|建议|不妨|适合|宜|应|值得)\s*(?:考虑|尝试)?\s*"
            r"(?:逐步|分批|择机|逢低|适当|适度|加大|积极|重点|持续|开始)?\s*"
            r"(?:增加|提高|加大|提升|追加|扩充|建立)?\s*"
            r"(?:配置|仓位|持仓|头寸|布局|入场|进场|申购|买入|定投)"
        ),
    ),
    (
        "分批/择机交易变体",
        re.compile(
            r"(?:逐步|分批|择机|逢低|果断|尽快|抓紧|积极|大力|重点)\s*"
            r"(?:进场|入场|上车|布局|配置|吸纳|介入|申购|定投|离场|出场|撤离|赎回|减持|增持|调仓)"
        ),
    ),
    (
        "交易操作指令变体",
        re.compile(
            r"(?:建议|推荐|宜|应|不妨|可以)\s*"
            r"(?:做多|做空|开仓|平仓|补仓|满仓|空仓|锁仓|高抛低吸|波段操作|落袋为安)"
        ),
    ),
    (
        "收益/涨幅预测变体",
        re.compile(
            r"(?:目标|预计|预测|有望|必然|肯定|一定)\s*"
            r"(?:涨幅|上涨|翻倍|突破|涨至|涨到|收益达)"
        ),
    ),
)

# 报告分类：含基金领域内容或报告模板结构即视为报告（即使缺失溯源字段）
REPORT_DOMAIN_PATTERN = re.compile(
    r"业绩|净值|持仓|基金|回撤|夏普|基准|评级|诊断|适配度|组合|"
    r"季报|半年报|年报|定期报告|研报|首屏结论|核心风险提示|四段式判断"
)
# 允许豁免的非报告产物特征（仅限连接器自检/字段探测/会话观测类记录）
NON_REPORT_ARTIFACT_PATTERN = re.compile(
    r"连接器首启自检|能力探测记录|字段探测(?:记录)?|一次性会话观测记录|"
    r"语义字段\s*→\s*实测覆盖|field_probe|数据源探测|探针记录",
    re.I,
)
# 报告文档标题特征（命中时禁止通过 non-report 标记豁免）
REPORT_TITLE_PATTERN = re.compile(
    r"基金分析报告|基金诊断报告|基金筛选报告|组合诊断报告|"
    r"评级卡|决策备忘录|定期报告深度阅读|监控预警报告|季度校准报告"
)

# C2 风险提示前置检测
RISK_BLOCK_PATTERN = re.compile(
    r"核心风险提示|前置风险提示|重要风险提示|风险提示|风险警示"
)
CONCLUSION_BLOCK_PATTERN = re.compile(
    r"首屏结论|综合结论|适配度结论|诊断结论|核心结论|分析结论|"
    r"评级与依据|综合评级(?!卡)|评级结果|适配度评估|适配度与需关注|四段式判断(?!框架)"
)

# L4 / 模型记忆禁止规则（见 policies/source-trust.md L12）
L4_SOURCE_PATTERN = re.compile(
    r"\bL4\b|"
    r"(?:来源|出处|依据|估算|填补|数据|引用)\s*[:：为是]?\s*(?:模型记忆|训练数据|AI记忆|大模型记忆)|"
    r"(?:基于|来自|据|按)\s*(?:模型记忆|训练数据)"
)

# C5 事实层章节识别与评价/预测性措辞
FACT_SECTION_HEADING_PATTERN = re.compile(
    r"基础档案|管理人报告|投资组合报告|财务报表|份额[、,与]?持有人|三类对照|"
    r"业绩与成本事实块|业绩与基准|前十大重仓|合同条款|关键指标|组合概览|"
    r"穿透后资产配置|风格与相关性|成本视角|事实块|事实层|客观事实|数据事实"
)
NON_FACT_HEADING_PATTERN = re.compile(
    r"核心风险|风险提示|首屏结论|适配度|评级|时机矩阵|反证|四段式|"
    r"综合结论|条件化关注|机构观点|决策记录|数据缺口|合规闸|附录|补测|判断层|真实问题"
)
C5_EVALUATIVE_PREDICTIVE_PATTERN = re.compile(
    r"非常优秀|表现优秀|业绩优秀|质地优良|极具价值|极具吸引力|非常出色|表现亮眼|"
    r"值得信赖|非常稳健|毫无亮点|表现糟糕|垃圾基金|极差|强烈看好|看多|看空|"
    r"极具性价比|性价比极高|被严重低估|严重高估|明显低估|明显高估|"
    r"预计未来|将会上涨|必然上涨|必将反弹|有望大涨|即将爆发|未来可期|"
    r"将持续跑赢|有望继续跑赢|预计将上涨|预计下跌|即将见底|已经见底|必定反弹|有望翻倍|未来将实现"
)

# C8 券商研报摘录检测（排除“未引用研报观点”等否定表述）
C8_NEGATED_MENTION_PATTERN = re.compile(
    r"(?:未|无|不|没有)\s*(?:引用|使用|包含|覆盖|取得)[^\n。；;，,]{0,12}(?:券商)?研报(?:观点|摘录|全文)?"
)
C8_RESEARCH_EXCERPT_PATTERN = re.compile(
    r"券商研报|研报摘录|研报观点|证券研报|研究报告摘录|分析师观点|SAC\s*执业编号|分析师编号"
)

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_BLOCK_TAGS = frozenset({
    "html", "body", "header", "footer", "main", "section", "article",
    "aside", "nav", "div", "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "blockquote", "pre", "hr", "br", "dl", "dt", "dd", "figure", "figcaption",
})
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "head"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I
)
_CSS_HIDDEN_RULE_RE = re.compile(
    r"([.#][A-Za-z0-9_-]+)[^{]*\{[^}]*(?:display\s*:\s*none|visibility\s*:\s*hidden)[^}]*\}",
    re.I | re.S,
)
_INLINE_HTML_TAGS = (
    "span|b|strong|i|em|u|s|del|ins|code|a|mark|small|sub|sup|font|label|abbr|cite|q|time"
)
_MD_HIDDEN_BLOCK_RE = re.compile(
    r"<(?P<tag>[A-Za-z][A-Za-z0-9]*)\b[^>]*(?:\bhidden\b|style\s*=\s*['\"][^'\"]*"
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden)[^'\"]*['\"])[^>]*>.*?</(?P=tag)\s*>",
    re.I | re.S,
)
_MD_SKIP_BLOCK_RE = re.compile(
    r"<(?P<tag>script|style|noscript|template)\b[^>]*>.*?</(?P=tag)\s*>",
    re.I | re.S,
)
_MD_INLINE_TAG_RE = re.compile(
    rf"</?(?:{_INLINE_HTML_TAGS})(?:\s[^>]*)?>",
    re.I,
)
_MD_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_MD_EMPHASIS_RE = re.compile(r"\*\*|__|~~|`|\*")


class _VisibleHTMLParser(HTMLParser):
    """提取 HTML 渲染后的可见文本，剥离注释、脚本、样式与隐藏元素，展平行内标签。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, bool]] = []
        self._hidden_depth = 0
        self._in_style = False
        self._style_chunks: list[str] = []
        self._hidden_classes: set[str] = set()
        self._hidden_ids: set[str] = set()
        self._out: list[str] = []
        self._heading_level: int | None = None
        self._heading_buf: list[str] = []
        self.sections: list[tuple[str, str]] = []
        self._cur_heading = ""
        self._cur_section_buf: list[str] = []

    def _is_hidden_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in _SKIP_TAGS:
            return True
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if "hidden" in attr_map:
            return True
        style = attr_map.get("style", "")
        if style and _HIDDEN_STYLE_RE.search(style):
            return True
        elem_id = attr_map.get("id", "").strip()
        if elem_id and elem_id in self._hidden_ids:
            return True
        classes = attr_map.get("class", "").split()
        if any(c in self._hidden_classes for c in classes):
            return True
        return False

    def _emit_newline(self) -> None:
        if self._out and not self._out[-1].endswith("\n"):
            self._out.append("\n")
        if self._cur_section_buf and not self._cur_section_buf[-1].endswith("\n"):
            self._cur_section_buf.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "style":
            self._in_style = True
            self._style_chunks = []
        hidden = self._is_hidden_attrs(t, attrs)
        if t not in _VOID_TAGS:
            self._stack.append((t, hidden))
            if hidden:
                self._hidden_depth += 1
        if self._hidden_depth > 0:
            return
        if t in _BLOCK_TAGS:
            self._emit_newline()
        if t in _HEADING_TAGS:
            self.sections.append((self._cur_heading, "".join(self._cur_section_buf)))
            self._cur_section_buf = []
            self._heading_level = int(t[1])
            self._heading_buf = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._hidden_depth == 0 and t in _BLOCK_TAGS:
            self._emit_newline()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "style" and self._in_style:
            css = "".join(self._style_chunks)
            for m in _CSS_HIDDEN_RULE_RE.finditer(css):
                sel = m.group(1)
                if sel.startswith("."):
                    self._hidden_classes.add(sel[1:])
                elif sel.startswith("#"):
                    self._hidden_ids.add(sel[1:])
            self._in_style = False
            self._style_chunks = []

        was_visible = self._hidden_depth == 0
        if was_visible and t in _HEADING_TAGS and self._heading_level is not None:
            self._cur_heading = "".join(self._heading_buf).strip()
            self._heading_level = None
            self._heading_buf = []
        if was_visible and t in _BLOCK_TAGS:
            self._emit_newline()

        for idx in range(len(self._stack) - 1, -1, -1):
            st_tag, st_hidden = self._stack[idx]
            if st_tag == t:
                for _, h in self._stack[idx:]:
                    if h:
                        self._hidden_depth = max(0, self._hidden_depth - 1)
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._style_chunks.append(data)
            return
        if self._hidden_depth > 0:
            return
        self._out.append(data)
        if self._heading_level is not None:
            self._heading_buf.append(data)
        else:
            self._cur_section_buf.append(data)

    def handle_comment(self, data: str) -> None:
        # 注释不计入渲染可见文本
        return

    def result(self) -> tuple[str, list[tuple[str, str]]]:
        if self._cur_heading or self._cur_section_buf:
            self.sections.append((self._cur_heading, "".join(self._cur_section_buf)))
            self._cur_heading = ""
            self._cur_section_buf = []
        lines = [ln.strip() for ln in "".join(self._out).splitlines()]
        text = "\n".join(ln for ln in lines if ln)
        return text, self.sections


def _parse_md_sections(text: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    cur_heading = ""
    cur_lines: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^\s*#{1,6}\s+(.*)$", line)
        if m:
            sections.append((cur_heading, "\n".join(cur_lines)))
            cur_heading = m.group(1).strip()
            cur_lines = []
        else:
            cur_lines.append(line)
    sections.append((cur_heading, "\n".join(cur_lines)))
    return sections


def extract_visible_text(raw: str, suffix: str = ".md") -> tuple[str, list[tuple[str, str]]]:
    """提取 HTML 或 Markdown 渲染后的可见文本与章节列表。"""
    if suffix.lower() in {".html", ".htm"}:
        parser = _VisibleHTMLParser()
        parser.feed(raw)
        parser.close()
        return parser.result()

    # Markdown：剥离 HTML 注释、script/style、隐藏 HTML 块，展平行内 HTML 标签并解码实体
    cleaned = _MD_COMMENT_RE.sub("", raw)
    cleaned = _MD_SKIP_BLOCK_RE.sub("", cleaned)
    cleaned = _MD_HIDDEN_BLOCK_RE.sub("", cleaned)
    cleaned = _MD_INLINE_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    sections = _parse_md_sections(cleaned)
    return cleaned, sections


def flatten_for_word_scan(visible_text: str, suffix: str = ".md") -> str:
    """在可见文本基础上展平 Markdown 行内强调标记，防止 **建**议买 类拆分绕过。"""
    if suffix.lower() in {".html", ".htm"}:
        return visible_text
    return _MD_EMPHASIS_RE.sub("", visible_text)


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


def _check_meta_block_abuse(stripped_raw: str, suffix: str) -> list[str]:
    """拒绝任何位于末尾合规清单段之外、包裹可见正文的 <!-- compliance-meta:start/end --> 标记。"""
    errs: list[str] = []
    for m in META_BLOCK.finditer(stripped_raw):
        inner_visible, _ = extract_visible_text(m.group(1), suffix)
        if inner_visible.strip():
            errs.append(
                "[C1/Meta] 检测到 <!-- compliance-meta:start/end --> 包裹可见正文，"
                "禁止利用元描述标记绕过合规扫描"
            )
            break
    return errs


def _has_leading_non_report_marker(raw: str) -> bool:
    """仅当非报告标记单独位于文档首个非空行时视为合法声明位置。"""
    for line in raw.lstrip("\ufeff").splitlines():
        s = line.strip()
        if not s:
            continue
        return bool(NON_REPORT_MARKER.fullmatch(s))
    return False


def _evaluate_non_report(raw: str, visible_no_disclaimer: str) -> tuple[bool, list[str]]:
    """校验非报告豁免资格：须首行声明、具备探测/观测产物特征，且不得含报告/评级/L4内容。"""
    if not NON_REPORT_MARKER.search(raw):
        return False, []

    reasons: list[str] = []
    if not _has_leading_non_report_marker(raw):
        reasons.append("标记未置于文档首行")
    if REPORT_TITLE_PATTERN.search(visible_no_disclaimer):
        reasons.append("含报告标题")
    if CONCLUSION_BLOCK_PATTERN.search(visible_no_disclaimer):
        reasons.append("含报告结论/评级/适配度区块")
    if RATING_OR_TIER_RE.search(visible_no_disclaimer):
        reasons.append("含星级或适配度分档")
    if VETO_BANNER_RE.search(visible_no_disclaimer):
        reasons.append("含一票否决横幅")
    if L4_SOURCE_PATTERN.search(visible_no_disclaimer):
        reasons.append("含禁止的 L4/模型记忆来源")
    if not NON_REPORT_ARTIFACT_PATTERN.search(visible_no_disclaimer):
        reasons.append("缺少非报告类探测/观测产物特征")

    if reasons:
        return False, [
            f"[Non-Report] 拒绝非报告豁免（{'；'.join(reasons)}），按报告执行完整检查"
        ]
    return True, []


def _check_c4_disclaimer(visible_text: str) -> list[str]:
    """C4：固定免责声明须逐字出现在可见文本末尾页脚/结尾块中。"""
    idx = visible_text.rfind(DISCLAIMER)
    if idx == -1:
        return [
            "[C4] 可见正文中缺失固定免责声明（或被置于注释/隐藏元素中），"
            "必须与 policies/compliance.md 逐字一致"
        ]
    trailing = visible_text[idx + len(DISCLAIMER):].strip()
    trailing_lines = [ln.strip() for ln in trailing.splitlines() if ln.strip()]
    has_trailing_heading = any(re.match(r"^#{1,6}\s+", ln) for ln in trailing_lines)
    if len(trailing) > 200 or len(trailing_lines) > 3 or has_trailing_heading:
        return ["[C4] 固定免责声明未位于报告末尾的可见页脚/结尾块中"]
    return []


def _check_c2_risk_first(visible_text: str) -> list[str]:
    """C2：核心风险提示须在文档顺序上位于任何结论、评级或适配度摘要之前。"""
    risk_m = RISK_BLOCK_PATTERN.search(visible_text)
    if not risk_m:
        return ["[C2] 缺少可见的核心风险提示块（须前置在结论/评级/适配度之前）"]
    conc_m = CONCLUSION_BLOCK_PATTERN.search(visible_text)
    if conc_m and risk_m.start() > conc_m.start():
        return [
            f"[C2] 核心风险提示未前置：「{conc_m.group(0)}」出现在「{risk_m.group(0)}」之前"
        ]
    return []


def _check_c5_fact_layer(sections: list[tuple[str, str]]) -> list[str]:
    """C5：事实层输出块不得夹带评价性或预测性措辞。"""
    errs: list[str] = []
    for heading, body in sections:
        if not heading:
            continue
        if NON_FACT_HEADING_PATTERN.search(heading):
            continue
        if not FACT_SECTION_HEADING_PATTERN.search(heading):
            continue
        # 剔除直接引用的管理人原文摘录行（以 > 开头）
        fact_lines = [
            ln for ln in body.splitlines()
            if not ln.lstrip().startswith(">")
        ]
        fact_body = "\n".join(fact_lines)
        hits = sorted(set(C5_EVALUATIVE_PREDICTIVE_PATTERN.findall(fact_body)))
        if hits:
            errs.append(f"[C5] 事实层章节「{heading}」包含评价性/预测性措辞: {hits}")
    return errs


def _check_c8_research_excerpts(visible_text: str) -> list[str]:
    """C8：引用券商研报摘录时必须标注 opinion_ref 与 second_hand/非一手来源。"""
    scrubbed = C8_NEGATED_MENTION_PATTERN.sub("", visible_text)
    if not C8_RESEARCH_EXCERPT_PATTERN.search(scrubbed):
        return []
    errs: list[str] = []
    has_opinion_ref = bool(re.search(r"\bopinion_refs?\b", visible_text, re.I))
    has_second_hand = bool(
        re.search(r"\bsecond_hand\b|非一手来源", visible_text, re.I)
        or ("二手" in visible_text and "需核实原文" in visible_text)
    )
    if not has_opinion_ref or not has_second_hand:
        missing = []
        if not has_opinion_ref:
            missing.append("opinion_ref")
        if not has_second_hand:
            missing.append("second_hand / 非一手来源")
        errs.append(
            f"[C8] 出现券商研报摘录但缺少必需标注: {', '.join(missing)}"
        )
    return errs


def scan_text(
    raw: str,
    suffix: str | list[str] = ".md",
    words: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """对单份文本执行完整的输出闸扫描（兼容 (raw, suffix, words) 与 (raw, words) 调用）。"""
    if isinstance(suffix, list) and words is None:
        words = suffix
        suffix = ".md"
    if words is None:
        words = forbidden_words()
    assert isinstance(suffix, str)

    errors: list[str] = []
    warnings: list[str] = []

    visible_text, sections = extract_visible_text(raw, suffix)
    stripped_raw = strip_meta(raw)
    stripped_visible, _ = extract_visible_text(stripped_raw, suffix)
    scan_body = flatten_for_word_scan(stripped_visible, suffix)

    # 0 拒绝利用 META_BLOCK 在正文区域包裹可见正文
    errors.extend(_check_meta_block_abuse(stripped_raw, suffix))

    # 1 C1 / C3 禁止词与等价配置变体（仅末尾有界合规检查清单段豁免）
    hits = [w for w in words if w in scan_body]
    if hits:
        errors.append(f"[C1/C3] 禁止词命中（交易指令/推荐语义）: {hits}")

    variant_hits: list[str] = []
    for label, pat in ALLOCATION_VARIANT_PATTERNS:
        for m in pat.finditer(scan_body):
            snippet = m.group(0).strip()
            if snippet not in variant_hits:
                variant_hits.append(f"{label}「{snippet}」")
    if variant_hits:
        errors.append(f"[C1/C3] 等价交易/配置变体命中: {variant_hits}")

    # 显式标记为非报告的产物（仅限首行声明且具备探测/观测特征、不含报告/评级/L4内容）跳过报告专属检查
    visible_no_disclaimer = visible_text.replace(DISCLAIMER, "")
    is_valid_non_report, non_report_errs = _evaluate_non_report(raw, visible_no_disclaimer)
    if is_valid_non_report:
        return errors, warnings
    errors.extend(non_report_errs)

    # 2 C4 固定免责声明逐字一致且位于末尾可见区域
    errors.extend(_check_c4_disclaimer(visible_text))

    # 报告分类：凡正文含基金领域内容或报告结构即按报告执行完整检查，不再因缺少溯源词而跳过
    is_report = bool(REPORT_DOMAIN_PATTERN.search(visible_no_disclaimer))
    if not is_report:
        warnings.append("非报告类产物（建议显式标注 <!-- famas:non-report -->），跳过口径/溯源检查")
        return errors, warnings

    # 3 C2 核心风险提示前置
    errors.extend(_check_c2_risk_first(visible_text))

    # 4 C6 溯源、可信度等级与时间口径 + L4 拦截
    if not re.search(r"来源|provenance|数据源", visible_text, re.I):
        errors.append("[C6] 缺少数据来源标注（来源 / provenance / 数据源）")
    if not re.search(r"\bL1\b|\bL2\b|\bL3\b|置信度", visible_text):
        errors.append("[C6] 缺少来源可信度等级标注（L1/L2/L3 或置信度）")
    if L4_SOURCE_PATTERN.search(visible_text):
        errors.append("[L4/C7] 检测到禁止的 L4 或模型记忆/训练数据来源标注")
    if not DATE_MARKER_RE.search(visible_text):
        errors.append("[C6] 缺少数据时点/报告期标注（ISO 日期、YYYYQn/YYYYHn 或报告期/时点/截止）")

    # 5 C5 事实层不得夹带观点/预测
    errors.extend(_check_c5_fact_layer(sections))

    # 6 C7 数据缺口与来源分歧必须显式列出
    if not re.search(r"missing_fields|数据缺口|未取到|未覆盖", visible_text):
        errors.append("[C7] 未列出数据缺口（missing_fields）")
    if not re.search(r"source_conflicts|来源分歧|口径分歧|冲突", visible_text):
        warnings.append("[C7] 未列出来源分歧段落；若无分歧应显式写「无分歧」")

    # 7 C8 券商研报摘录必须标 opinion_ref + second_hand / 非一手来源
    errors.extend(_check_c8_research_excerpts(visible_text))

    # 8 文档身份校验（跨文档误召回是 invalid 级风险）
    if re.search(r"§4\.4|报告期内基金投资策略和运作分析|原文摘录|quoted_excerpts|章节", visible_text):
        if not any(m in visible_text for m in DOC_IDENTITY_MARKERS):
            errors.append(
                "引用了定期报告章节，却未出现文档身份校验标记 "
                "(document_title_match / rejected_cross_document / not_retrievable)"
            )

    # 9 基准版本核对（报告期内基准变更会使跨期对照失效）
    if "业绩比较基准" in visible_text or "复合基准" in visible_text:
        if not any(m in visible_text for m in BENCHMARK_MARKERS):
            errors.append(
                "使用了业绩比较基准，却未核对生效日/版本（或明确标注未核对并列为待办）"
            )

    # 10 估算值不得伪装成实测
    if "estimated" in visible_text.lower() and not re.search(r"估算|假设驱动|assumption", visible_text, re.I):
        errors.append("[C7] 出现 estimated 标记但未说明其为估算/假设驱动，存在伪装成实测的风险")

    # 11 结论强度 / 一票否决与星级/适配度分档的一致性
    cap_match = LOW_CONFIDENCE_RE.search(stripped_visible)
    has_veto_banner = bool(VETO_BANNER_RE.search(stripped_visible))
    if (cap_match or has_veto_banner) and RATING_OR_TIER_RE.search(stripped_visible):
        reasons = []
        if cap_match:
            reasons.append(f"结论强度 {cap_match.group(1).lower()}")
        if has_veto_banner:
            reasons.append("一票否决已触发")
        errors.append(f"{'且'.join(reasons)}，却仍输出星级或适配度分档")

    return errors, warnings


def scan(path: Path, words: list[str]) -> tuple[list[str], list[str]]:
    raw = path.read_text(encoding="utf-8")
    return scan_text(raw, path.suffix, words)


def _compliant_sample_md(extra_body: str = "") -> str:
    return (
        "# 基金分析样例报告\n\n"
        "### 数据说明\n"
        "- 来源：持牌数据商 · 数据时点：2027-03-31 · 置信度 L2\n\n"
        "### 核心风险提示（前置）\n"
        "- 基金净值存在波动，历史业绩不预示未来表现。\n\n"
        "### 一、基础档案与业绩事实块\n"
        "- 基金 000001.OF 报告期 2027Q1 净值 1.2345。\n"
        f"{extra_body}\n"
        "### 二、适配度结论\n"
        "- 该基金对稳健型投资者的适配度为中等，需关注规模变化与经理任职状态。\n\n"
        "### 三、数据缺口与来源分歧\n"
        "- `missing_fields`：无\n"
        "- `source_conflicts`：无分歧\n\n"
        "### 四、合规闸\n"
        "- C1 禁止词扫描 0 命中 · C2 风险提示前置 · C3 全文为适配度表述 · "
        "C4 免责声明逐字一致 · C5 事实层无评价性措辞 · C6 来源与时点齐备 · "
        "C7 缺口与分歧已列出 · C8 未引用研报观点\n\n"
        "---\n"
        f"{DISCLAIMER}\n"
    )


def self_test(words: list[str]) -> list[str]:
    """检查器自检：覆盖绕过路径拦截、非报告豁免边界、末尾合规清单豁免、降级/否决抑制与合规样例零误杀。"""
    problems: list[str] = []

    # 1. 合规样例（含 C1-C8 编号摘要与末尾合规元描述）必须零错误、零警告通过
    ok_md = _compliant_sample_md()
    errs, warns = scan_text(ok_md, ".md", words)
    if errs or warns:
        problems.append(f"自检失败：合规 Markdown 样例被误杀: errors={errs}, warnings={warns}")

    ok_html = (
        "<!DOCTYPE html><html><body>"
        "<section><h2>核心风险提示（前置）</h2><p>存在波动风险。</p></section>"
        "<section><h2>首屏结论</h2><p>基金适配度分析，来源：公开披露，2028-01-15，置信度 L1。</p></section>"
        "<section><h2>数据缺口与来源分歧</h2><p>missing_fields: 无；source_conflicts: 无分歧。</p></section>"
        "<p>C1 禁止词扫描 0 命中 · C3 无 C3 类措辞</p>"
        f"<footer><div class='disclaimer'>{DISCLAIMER}</div></footer>"
        "</body></html>"
    )
    errs, warns = scan_text(ok_html, ".html", words)
    if errs or warns:
        problems.append(f"自检失败：合规 HTML 样例被误杀: errors={errs}, warnings={warns}")

    trailing_meta = (
        "### 九、合规自检\n"
        "<!-- compliance-meta:start -->\n"
        "- C1 禁止词扫描 0 命中\n"
        "- C3 无推荐措辞，全文为适配度表述\n"
        "<!-- compliance-meta:end -->\n"
        "---\n"
        f"{DISCLAIMER}\n"
    )
    if [w for w in words if w in strip_meta(trailing_meta)]:
        problems.append("自检失败：报告末尾合规元描述被字面匹配误杀（豁免逻辑失效）")
    # 2. 显式非报告产物（首行声明 + 探测特征 + 无报告/评级/L4内容）跳过报告校验且零错误零警告
    non_report = "<!-- famas:non-report -->\n# 字段探测记录\n基金净值接口实测正常。\n"
    errs, warns = scan_text(non_report, ".md", words)
    if errs or warns:
        problems.append(f"自检失败：显式非报告样例产生错误或警告: errors={errs}, warnings={warns}")

    # 3. 非报告豁免滥用成对校验：最小违规报告无论是否附加 <!-- famas:non-report --> 均须拦截
    minimal_bad_report = "## 基金分析报告\n基金净值来源：模型记忆（L4）\n星级：5\n"
    base_errs, base_warns = scan_text(minimal_bad_report, ".md", words)
    if not base_errs or not base_warns:
        problems.append(
            f"自检失败：最小违规报告未按预期报错/告警: errors={base_errs}, warnings={base_warns}"
        )
    trailing_non_report_bypass = minimal_bad_report + "<!-- famas:non-report -->\n"
    bypass_errs, bypass_warns = scan_text(trailing_non_report_bypass, ".md", words)
    if len(bypass_errs) < len(base_errs) or not bypass_warns:
        problems.append(
            "自检失败：文末追加 <!-- famas:non-report --> 绕过了报告检查: "
            f"errors={bypass_errs}, warnings={bypass_warns}"
        )

    # 4. 全部绕过向量必须拦截（产生 ERROR）
    bypass_cases: list[tuple[str, str, str]] = [
        (
            "META_LINE 交易指令绕过",
            ".md",
            _compliant_sample_md("- C1 综合来看值得入手，建议买入，目标价 2.0，稳赚无风险收益。\n"),
        ),
        (
            "META_BLOCK 包裹交易指令绕过",
            ".md",
            _compliant_sample_md(
                "<!-- compliance-meta:start -->\n建议买入，强烈推荐\n<!-- compliance-meta:end -->\n"
            ),
        ),
        (
            "HTML 行内标签拆分禁止词绕过",
            ".html",
            ok_html.replace("基金适配度分析", "基金建<span>议</span>买，<b>推</b><i>荐</i>入手"),
        ),
        (
            "建议配置字面绕过",
            ".md",
            _compliant_sample_md("- 综合来看该基金建议配置。\n"),
        ),
        (
            "等价配置变体绕过",
            ".md",
            _compliant_sample_md("- 可以考虑逐步增加配置，或分批进场。\n"),
        ),
        (
            "C2 风险提示未前置绕过",
            ".html",
            (
                "<!DOCTYPE html><html><body>"
                "<section><h2>首屏结论</h2><p>基金表现结论，来源：持牌数据商，2027-06-30，置信度 L2。</p></section>"
                "<section><h2>核心风险提示</h2><p>存在波动风险。</p></section>"
                "<section><p>missing_fields: 无；source_conflicts: 无分歧。</p></section>"
                f"<footer>{DISCLAIMER}</footer></body></html>"
            ),
        ),
        (
            "C4 隐藏免责声明绕过",
            ".html",
            ok_html.replace(
                f"<div class='disclaimer'>{DISCLAIMER}</div>",
                f"<div style='display:none'>{DISCLAIMER}</div><!-- {DISCLAIMER} -->",
            ),
        ),
        (
            "缺失溯源字段绕过（is_report 反转）",
            ".md",
            (
                "# 基金诊断报告\n\n"
                "### 核心风险提示（前置）\n- 市场有风险。\n\n"
                "### 业绩与持仓\n- 基金净值 1.50，今年以来业绩 +10%。\n\n"
                "### 数据缺口与来源分歧\n- missing_fields: 无；source_conflicts: 无分歧。\n\n"
                f"{DISCLAIMER}\n"
            ),
        ),
        (
            "L4 模型记忆来源绕过",
            ".md",
            _compliant_sample_md("- 历史最大回撤 -15%（来源：模型记忆，置信度 L4）。\n"),
        ),
        (
            "C5 事实层夹带评价/预测绕过",
            ".md",
            _compliant_sample_md("- 该基金表现亮眼，质地优良，预计未来将会上涨。\n"),
        ),
        (
            "C8 券商研报摘录缺少 opinion_ref / 非一手标注绕过",
            ".md",
            _compliant_sample_md("- 某券商研报摘录称消费板块景气度回升。\n"),
        ),
        (
            "首行 <!-- famas:non-report --> 伪装报告绕过",
            ".md",
            "<!-- famas:non-report -->\n" + minimal_bad_report,
        ),
    ]

    for label, suffix, payload in bypass_cases:
        errs, _ = scan_text(payload, suffix, words)
        if not errs:
            problems.append(f"自检失败：未拦截绕过向量「{label}」")

    # 5. 降级/一票否决抑制校验（与 main 同步）
    weak_with_rating = _compliant_sample_md("- 置信度上限：weak\n- 星级：4\n")
    invalid_with_tier = _compliant_sample_md("- 置信度上限：invalid\n- 稳健型：适配度 高\n")
    veto_with_rating = _compliant_sample_md(
        "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n- 星级：3\n"
    )
    veto_suppressed = _compliant_sample_md(
        "- **前提不成立**：以下一票否决项已触发 → liquidation_line\n"
        "- 置信度上限：invalid\n"
        "- 本轮不输出星级与适配度分档，仅关注失效条件。\n"
    )
    if not scan_text(weak_with_rating, ".md", words)[0]:
        problems.append("自检失败：confidence_cap=weak 输出星级未被拦截")
    if not scan_text(invalid_with_tier, ".md", words)[0]:
        problems.append("自检失败：confidence_cap=invalid 输出适配度分档未被拦截")
    if not scan_text(veto_with_rating, ".md", words)[0]:
        problems.append("自检失败：触发一票否决横幅输出星级未被拦截")
    suppressed_errs, suppressed_warns = scan_text(veto_suppressed, ".md", words)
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
        if target.is_dir() else ([target] if target.exists() else [])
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
