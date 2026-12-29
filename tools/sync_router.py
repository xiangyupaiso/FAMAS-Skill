#!/usr/bin/env python3
"""
FAMAS v2.0 路由表同步器

从 workflows/**/*.yaml 确定性生成 core/router.md 第二节（意图 → 工作流映射）表格，
保持 core/router.md 其余所有章节逐字节不变。

用法（在仓库任意位置）：
    python tools/sync_router.py          # 原地同步 core/router.md
    python tools/sync_router.py --check  # 仅校验是否同步，不同步则退出码 1
"""
from __future__ import annotations

import glob
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

CATEGORY_ORDER = [
    "core",
    "asset-classes",
    "lifecycle",
    "events",
    "research",
    "data-quality",
    "judgment",
]

CATEGORY_LABELS = {
    "core": "核心",
    "asset-classes": "资产类别",
    "lifecycle": "生命周期",
    "events": "事件",
    "research": "深度研究",
    "data-quality": "数据质量",
    "judgment": "判断层",
}

SECTION_TWO_RE = re.compile(
    r"(^## 二、意图 → 工作流映射\r?\n\r?\n)"
    r"(\|[^\n]*\r?\n(?:\|[^\n]*\r?\n)*)"
    r"(\r?\n## 三、)",
    re.M,
)


def load_workflows(root: Path = ROOT) -> list[dict]:
    """Load all workflow YAMLs in deterministic (category_order, id) order."""
    workflows: list[dict] = []
    pattern = str(root / "workflows" / "**" / "*.yaml")
    for path in sorted(glob.glob(pattern, recursive=True)):
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if isinstance(data, dict) and data.get("id"):
            workflows.append(data)

    def sort_key(wf: dict) -> tuple[int, str]:
        cat = str(wf.get("category", ""))
        cat_idx = CATEGORY_ORDER.index(cat) if cat in CATEGORY_ORDER else len(CATEGORY_ORDER)
        return (cat_idx, str(wf.get("id", "")))

    workflows.sort(key=sort_key)
    return workflows


def format_required_params(wf: dict) -> str:
    """Format the 必填参数 column from workflow inputs and optional required_any_of."""
    inputs = wf.get("inputs") or {}
    required_names = [
        name
        for name, spec in inputs.items()
        if isinstance(spec, dict) and spec.get("required") is True
    ]
    any_of = wf.get("required_any_of") or []

    parts: list[str] = [f"`{name}`" for name in required_names]

    if any_of:
        group_strs: list[str] = []
        for group in any_of:
            if isinstance(group, list) and group:
                group_strs.append(" + ".join(f"`{name}`" for name in group))
        if group_strs:
            any_of_expr = " 或 ".join(group_strs)
            if parts:
                parts.append(f"({any_of_expr})")
            else:
                parts.append(any_of_expr)

    if not parts:
        return "无（全部可选）"
    return " + ".join(parts)


def render_router_table(workflows: list[dict]) -> str:
    """Render the Section Two markdown routing table deterministically."""
    lines = [
        "| workflow_id | 意图词 / 触发语 | 必填参数 | 分类 |",
        "|---|---|---|---|",
    ]
    for wf in workflows:
        wid = wf["id"]
        intents = "、".join(str(x) for x in (wf.get("intent") or []))
        req_params = format_required_params(wf)
        cat = str(wf.get("category", ""))
        cat_label = CATEGORY_LABELS.get(cat, cat)
        lines.append(f"| `{wid}` | {intents} | {req_params} | {cat_label} |")
    return "\n".join(lines) + "\n"


def sync_router_content(router_text: str, workflows: list[dict]) -> str:
    """Replace only Section Two's table in core/router.md text."""
    table = render_router_table(workflows)
    match = SECTION_TWO_RE.search(router_text)
    if not match:
        raise ValueError("无法在 core/router.md 中定位「## 二、意图 → 工作流映射」表格区块")
    return (
        router_text[: match.start(2)]
        + table
        + router_text[match.end(2) :]
    )


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    check_only = "--check" in args

    router_path = ROOT / "core" / "router.md"
    workflows = load_workflows(ROOT)
    current = router_path.read_text(encoding="utf-8")
    updated = sync_router_content(current, workflows)

    if current == updated:
        print(f"core/router.md 已与 {len(workflows)} 条工作流保持同步。")
        return 0

    if check_only:
        print("core/router.md 与 workflows/**/*.yaml 不同步，请运行: python tools/sync_router.py")
        return 1

    router_path.write_text(updated, encoding="utf-8")
    print(f"已更新 core/router.md 第二节路由表（共 {len(workflows)} 条工作流）。")
    return 0


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main())
