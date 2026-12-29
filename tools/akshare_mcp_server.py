#!/usr/bin/env python3
"""
FAMAS v2.0 本地 AKShare stdio MCP 适配器（零 API 密钥，可信度 L3）

用法：
    pip install -e ".[mcp]"
    python3 tools/akshare_mcp_server.py
    # 或通过 console script / uvx 启动：
    famas-akshare-mcp
    uvx --from . --with mcp --with akshare famas-akshare-mcp

覆盖 data/providers/akshare.yaml 声明的 6 个基础语义字段：
  1. fund_basic         -> get_fund_basic
  2. fund_nav_history   -> get_fund_nav_history
  3. fund_nav           -> get_fund_nav
  4. index_quotes       -> get_index_quotes
  5. fund_universe      -> list_fund_universe
  6. fund_announcements -> get_fund_announcements

约束（严格遵守 policies/source-trust.md 与 contracts/famas.contract.json）：
  - 所有返回记录强制注入 provenance：confidence="L3"、second_hand=True 及精确北京时间抓取时点；
  - 仅作为 L3 补充源，不得覆写或绕过 trust_min: L1 或 L2 的能力门槛；
  - 不存储、不打包、不再分发抓取数据。
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from typing import Any

BEIJING_TZ = dt.timezone(dt.timedelta(hours=8))
TRUST_BOUNDARY_NOTICE = (
    "L3 补充源（second_hand=true），无 SLA、无商业数据再分发授权；"
    "不得覆写或绕过 trust_min: L1 或 trust_min: L2 的能力门槛，"
    "不满足可信度要求的字段仍须进入 missing_fields。"
)

SEMANTIC_FIELD_TOOLS = {
    "fund_basic": "get_fund_basic",
    "fund_nav_history": "get_fund_nav_history",
    "fund_nav": "get_fund_nav",
    "index_quotes": "get_index_quotes",
    "fund_universe": "list_fund_universe",
    "fund_announcements": "get_fund_announcements",
}


def _now_beijing() -> dt.datetime:
    return dt.datetime.now(BEIJING_TZ)


def normalize_fund_code(fund_code: str) -> str:
    """Normalize codes like '005827.OF' or ' 005827 ' to 6-digit '005827'."""
    cleaned = fund_code.strip().upper()
    cleaned = re.sub(r"\.(OF|SH|SZ|BJ)$", "", cleaned)
    return cleaned


def build_l3_provenance(
    ak_func: str,
    as_of: str | None = None,
    *,
    method_detail: str = "",
) -> dict[str, Any]:
    """
    Build provenance metadata strictly conforming to
    contracts/famas.contract.json#/$defs/provenance and policies/source-trust.md.
    """
    now = _now_beijing()
    fetched_at = now.isoformat(timespec="seconds")
    as_of_val = as_of.strip() if isinstance(as_of, str) and as_of.strip() else now.strftime("%Y-%m-%d")
    method_parts = [f"akshare local stdio scrape via {ak_func}", f"fetched_at={fetched_at}"]
    if method_detail:
        method_parts.append(method_detail)
    return {
        "source": f"AKShare ({ak_func})",
        "as_of": as_of_val,
        "confidence": "L3",
        "second_hand": True,
        "estimated": False,
        "method": "; ".join(method_parts),
    }


def wrap_l3_response(
    *,
    semantic_field: str,
    ak_func: str,
    data: Any,
    as_of: str | None = None,
    method_detail: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Wrap any tool payload with mandatory L3 provenance and trust boundary metadata."""
    now_iso = _now_beijing().isoformat(timespec="seconds")
    provenance = build_l3_provenance(ak_func, as_of=as_of, method_detail=method_detail)
    payload: dict[str, Any] = {
        "provider_id": "akshare",
        "semantic_field": semantic_field,
        "fetched_at": now_iso,
        "confidence": "L3",
        "second_hand": True,
        "redistribution_prohibited": True,
        "trust_boundary": TRUST_BOUNDARY_NOTICE,
        "provenance": provenance,
        "data": data,
    }
    if extra:
        payload.update(extra)
    return payload


def _import_akshare(ak_module: Any = None) -> Any:
    if ak_module is not None:
        return ak_module
    try:
        import akshare as ak  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "缺少依赖 akshare，请先执行: pip install -e '.[mcp]'"
        ) from exc
    return ak


def _df_to_records(df: Any) -> list[dict[str, Any]]:
    """Convert pandas DataFrame (or list of dicts) to JSON-serializable records."""
    if df is None:
        return []
    if isinstance(df, list):
        return [dict(r) for r in df]
    if hasattr(df, "to_dict"):
        raw_records = df.to_dict(orient="records")
        cleaned: list[dict[str, Any]] = []
        for row in raw_records:
            item: dict[str, Any] = {}
            for k, v in row.items():
                if hasattr(v, "isoformat"):
                    item[str(k)] = v.isoformat()
                elif v != v:  # NaN check
                    item[str(k)] = None
                else:
                    item[str(k)] = v
            cleaned.append(item)
        return cleaned
    return []


def _extract_date_from_records(records: list[dict[str, Any]]) -> str | None:
    date_keys = ("净值日期", "日期", "date", "公告日期", "披露日期", "trade_date")
    for rec in reversed(records):
        for k in date_keys:
            val = rec.get(k)
            if val:
                return str(val)[:10]
    return None


def fetch_fund_basic(fund_code: str, *, ak_module: Any = None) -> dict[str, Any]:
    """Semantic field: fund_basic — 基金基础档案信息（L3）。"""
    ak = _import_akshare(ak_module)
    code = normalize_fund_code(fund_code)
    ak_func = "fund_individual_basic_info_xq"
    if hasattr(ak, ak_func):
        df = getattr(ak, ak_func)(symbol=code)
        records = _df_to_records(df)
        profile: dict[str, Any] = {"fund_code": code}
        for row in records:
            key = row.get("item") or row.get("项目") or row.get("key")
            val = row.get("value") or row.get("内容") or row.get("值")
            if key is not None:
                profile[str(key)] = val
        return wrap_l3_response(
            semantic_field="fund_basic",
            ak_func=ak_func,
            data=profile,
            method_detail=f"fund_code={code}",
        )

    ak_func = "fund_name_em"
    df = getattr(ak, ak_func)()
    records = [r for r in _df_to_records(df) if str(r.get("基金代码", "")) == code]
    return wrap_l3_response(
        semantic_field="fund_basic",
        ak_func=ak_func,
        data=records[0] if records else {"fund_code": code, "found": False},
        method_detail=f"fund_code={code} fallback via fund_name_em",
    )


def fetch_fund_nav_history(
    fund_code: str,
    indicator: str = "单位净值走势",
    limit: int = 60,
    *,
    ak_module: Any = None,
) -> dict[str, Any]:
    """Semantic field: fund_nav_history — 开放式基金历史净值序列（L3）。"""
    ak = _import_akshare(ak_module)
    code = normalize_fund_code(fund_code)
    ak_func = "fund_open_fund_info_em"
    df = getattr(ak, ak_func)(symbol=code, indicator=indicator)
    records = _df_to_records(df)
    total_count = len(records)
    if limit > 0 and len(records) > limit:
        records = records[-limit:]
    as_of = _extract_date_from_records(records)
    return wrap_l3_response(
        semantic_field="fund_nav_history",
        ak_func=ak_func,
        data=records,
        as_of=as_of,
        method_detail=f"fund_code={code}, indicator={indicator}, frequency=daily, returned={len(records)}/{total_count}",
        extra={"fund_code": code, "indicator": indicator, "total_points": total_count},
    )


def fetch_fund_nav(fund_code: str, *, ak_module: Any = None) -> dict[str, Any]:
    """Semantic field: fund_nav — 最近一个交易日基金净值快照（L3）。"""
    ak = _import_akshare(ak_module)
    code = normalize_fund_code(fund_code)
    ak_func = "fund_open_fund_info_em"
    df = getattr(ak, ak_func)(symbol=code, indicator="单位净值走势")
    records = _df_to_records(df)
    latest = records[-1] if records else {"fund_code": code, "found": False}
    as_of = _extract_date_from_records([latest]) if records else None
    return wrap_l3_response(
        semantic_field="fund_nav",
        ak_func=ak_func,
        data=latest,
        as_of=as_of,
        method_detail=f"fund_code={code}, latest available trading day snapshot (non-intraday)",
        extra={"fund_code": code},
    )


def fetch_index_quotes(
    symbol: str = "000300",
    start_date: str = "",
    end_date: str = "",
    limit: int = 60,
    *,
    ak_module: Any = None,
) -> dict[str, Any]:
    """Semantic field: index_quotes — 基准/市场指数历史行情（L3）。"""
    ak = _import_akshare(ak_module)
    sym = symbol.strip()
    end_dt = end_date.strip() or _now_beijing().strftime("%Y%m%d")
    start_dt = start_date.strip() or (_now_beijing() - dt.timedelta(days=180)).strftime("%Y%m%d")

    ak_func = ""
    df = None
    if hasattr(ak, "index_zh_hist_em"):
        ak_func = "index_zh_hist_em"
        df = ak.index_zh_hist_em(symbol=sym, period="daily", start_date=start_dt, end_date=end_dt)
    elif hasattr(ak, "index_zh_a_hist"):
        ak_func = "index_zh_a_hist"
        df = ak.index_zh_a_hist(symbol=sym, period="daily", start_date=start_dt, end_date=end_dt)
    elif hasattr(ak, "index_zh_daily_em"):
        ak_func = "index_zh_daily_em"
        df = ak.index_zh_daily_em(symbol=sym, start_date=start_dt, end_date=end_dt)
    elif hasattr(ak, "stock_zh_index_daily_em"):
        ak_func = "stock_zh_index_daily_em"
        df = ak.stock_zh_index_daily_em(symbol=sym)
    else:
        raise RuntimeError("当前安装的 akshare 版本未找到支持的指数历史行情接口")

    records = _df_to_records(df)
    total_count = len(records)
    if limit > 0 and len(records) > limit:
        records = records[-limit:]
    as_of = _extract_date_from_records(records)
    return wrap_l3_response(
        semantic_field="index_quotes",
        ak_func=ak_func,
        data=records,
        as_of=as_of,
        method_detail=f"symbol={sym}, period=daily, range={start_dt}..{end_dt}",
        extra={"symbol": sym, "total_points": total_count},
    )


def fetch_fund_universe(
    keyword: str = "",
    fund_type: str = "",
    limit: int = 50,
    *,
    ak_module: Any = None,
) -> dict[str, Any]:
    """Semantic field: fund_universe — 全市场公募基金列表与筛选（L3）。"""
    ak = _import_akshare(ak_module)
    ak_func = "fund_name_em"
    df = getattr(ak, ak_func)()
    records = _df_to_records(df)
    total_universe = len(records)

    kw = keyword.strip().lower()
    ft = fund_type.strip().lower()
    filtered: list[dict[str, Any]] = []
    for row in records:
        name_text = f"{row.get('基金代码', '')} {row.get('基金简称', '')}".lower()
        type_text = str(row.get("基金类型", "")).lower()
        if kw and kw not in name_text:
            continue
        if ft and ft not in type_text:
            continue
        filtered.append(row)

    matched_count = len(filtered)
    if limit > 0 and len(filtered) > limit:
        filtered = filtered[:limit]

    return wrap_l3_response(
        semantic_field="fund_universe",
        ak_func=ak_func,
        data=filtered,
        method_detail=f"keyword={keyword!r}, fund_type={fund_type!r}, matched={matched_count}/{total_universe}",
        extra={"total_universe": total_universe, "matched_count": matched_count},
    )


def fetch_fund_announcements(
    fund_code: str,
    category: str = "report",
    limit: int = 20,
    *,
    ak_module: Any = None,
) -> dict[str, Any]:
    """Semantic field: fund_announcements — 基金公告检索（定期报告/人事/分红，L3）。"""
    ak = _import_akshare(ak_module)
    code = normalize_fund_code(fund_code)
    func_map = {
        "report": "fund_announcement_report_em",
        "personnel": "fund_announcement_personnel_em",
        "dividend": "fund_announcement_dividend_em",
    }
    ak_func = func_map.get(category.strip().lower(), "fund_announcement_report_em")
    if not hasattr(ak, ak_func):
        raise RuntimeError(f"当前安装的 akshare 版本未提供 {ak_func}")

    df = getattr(ak, ak_func)(symbol=code)
    records = _df_to_records(df)
    total_count = len(records)
    if limit > 0 and len(records) > limit:
        records = records[:limit]
    as_of = _extract_date_from_records(records)
    return wrap_l3_response(
        semantic_field="fund_announcements",
        ak_func=ak_func,
        data=records,
        as_of=as_of,
        method_detail=f"fund_code={code}, category={category}, returned={len(records)}/{total_count}",
        extra={"fund_code": code, "category": category, "total_announcements": total_count},
    )


def create_mcp_server() -> Any:
    """Create and configure the local stdio MCP server (compatible with mcp v1 & v2)."""
    try:
        from mcp.server.mcpserver import MCPServer as ServerClass  # type: ignore[import-not-found]
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as ServerClass  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "缺少依赖 mcp SDK，请先执行: pip install -e '.[mcp]'"
            ) from exc

    server = ServerClass("famas-akshare-local")

    @server.tool(
        name="get_fund_basic",
        description="获取单只基金基础档案信息（覆盖语义字段 fund_basic；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def get_fund_basic(fund_code: str) -> dict[str, Any]:
        return fetch_fund_basic(fund_code)

    @server.tool(
        name="get_fund_nav_history",
        description="获取开放式基金历史净值序列（覆盖语义字段 fund_nav_history；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def get_fund_nav_history(
        fund_code: str,
        indicator: str = "单位净值走势",
        limit: int = 60,
    ) -> dict[str, Any]:
        return fetch_fund_nav_history(fund_code, indicator=indicator, limit=limit)

    @server.tool(
        name="get_fund_nav",
        description="获取单只基金最近一个交易日净值快照（覆盖语义字段 fund_nav；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def get_fund_nav(fund_code: str) -> dict[str, Any]:
        return fetch_fund_nav(fund_code)

    @server.tool(
        name="get_index_quotes",
        description="获取基准/风格指数日频历史行情（覆盖语义字段 index_quotes；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def get_index_quotes(
        symbol: str = "000300",
        start_date: str = "",
        end_date: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        return fetch_index_quotes(symbol=symbol, start_date=start_date, end_date=end_date, limit=limit)

    @server.tool(
        name="list_fund_universe",
        description="检索全市场公募基金列表（覆盖语义字段 fund_universe；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def list_fund_universe(
        keyword: str = "",
        fund_type: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        return fetch_fund_universe(keyword=keyword, fund_type=fund_type, limit=limit)

    @server.tool(
        name="get_fund_announcements",
        description="检索基金定期报告/人事/分红公告列表（覆盖语义字段 fund_announcements；L3 开源补充源，强制标注 second_hand=true）。",
    )
    def get_fund_announcements(
        fund_code: str,
        category: str = "report",
        limit: int = 20,
    ) -> dict[str, Any]:
        return fetch_fund_announcements(fund_code, category=category, limit=limit)

    return server


def run_self_check() -> int:
    """Verify tool registration and L3 provenance schema without starting stdio loop."""
    sample = wrap_l3_response(
        semantic_field="fund_basic",
        ak_func="self_check",
        data={"fund_code": "000001"},
    )
    prov = sample["provenance"]
    assert prov["confidence"] == "L3"
    assert prov["second_hand"] is True
    assert prov["source"] and prov["as_of"]

    server = create_mcp_server()
    import asyncio

    tools = asyncio.run(server.list_tools())
    tool_names = {t.name for t in tools}
    expected = set(SEMANTIC_FIELD_TOOLS.values())
    missing = sorted(expected - tool_names)
    if missing:
        print(f"自检失败，缺少工具: {missing}", file=sys.stderr)
        return 1
    print(f"AKShare MCP 自检通过 | 已注册工具 ({len(tool_names)}): {sorted(tool_names)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="FAMAS v2.0 本地 AKShare stdio MCP 适配器（L3 开源补充源）"
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="离线校验工具注册清单与 L3 provenance 结构后退出",
    )
    args = parser.parse_args(argv)

    if args.self_check:
        return run_self_check()

    server = create_mcp_server()
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
