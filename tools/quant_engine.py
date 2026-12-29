#!/usr/bin/env python3
"""
FAMAS v2.0 零依赖纯 Python 量化计算引擎 CLI

用法（在仓库任意位置）：
    python3 tools/quant_engine.py performance --input data.json
    python3 tools/quant_engine.py cost < data.json
    python3 tools/quant_engine.py portfolio --input portfolio.json
    python3 tools/quant_engine.py goal_backsolve --input goal.json
    python3 tools/quant_engine.py sip --input sip.json

设计原则：
  * 零第三方依赖：仅使用 Python 3 标准库（argparse / datetime / json / math / statistics / sys / typing）。
  * 读而不存、无网络调用：仅从 stdin 或本地临时 JSON 文件读取，仅向 stdout 输出确定性 JSON。
  * 合规与事实层边界：只输出客观数值、状态标记与方法溯源，不输出任何评价性或交易指令文案。
  * 严禁静默填补与自动归一化：样本不足标 insufficient_history，未修复标 not_recovered，
    基准跨版本变更标 benchmark_version_break，组合权重非 100% 返回校验错误与 weight_sum，
    分母为零返回 null 与明确原因。
  * 输出结构对齐 contracts/famas.contract.json ($defs/metric 与 $defs/provenance)。

退出码：0 = 计算成功；2 = 输入校验错误（如空输入、权重合计不为 100%、日期或数值非法）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import statistics
import sys
from typing import Any

ENGINE_VERSION = "2.0.0"
SUBCOMMANDS = ("performance", "cost", "portfolio", "goal_backsolve", "sip")

PERIODS_PER_YEAR: dict[str, int] = {
    "daily": 252,
    "weekly": 52,
    "monthly": 12,
}

DEFAULT_RISK_FREE_RATE = 0.015
DEFAULT_ONE_WAY_TRADING_COST = 0.003
DEFAULT_TAIL_QUANTILE = 0.05
DEFAULT_BREAKEVEN_STEP = 0.25
DEFAULT_BREAKEVEN_MAX_HORIZON = 10.0
CAPACITY_THRESHOLD_YI = 100.0
LIQUIDATION_THRESHOLD_YI = 2.0
VALID_CONFIDENCE = {"L1", "L2", "L3"}


# ---------------------------------------------------------------------------
# Common Helpers
# ---------------------------------------------------------------------------


def _clean_float(val: float | None, ndigits: int = 6) -> float | None:
    if val is None:
        return None
    if not isinstance(val, (int, float)) or math.isnan(val) or math.isinf(val):
        return None
    rounded = round(float(val), ndigits)
    if rounded == 0.0:
        return 0.0
    return rounded


def _parse_date(raw: Any) -> datetime.date:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"invalid date string: {raw!r}")
    s = raw.strip()
    if len(s) >= 10:
        s = s[:10]
    return datetime.date.fromisoformat(s)


def _normalize_confidence(raw: Any) -> str:
    if isinstance(raw, str) and raw in VALID_CONFIDENCE:
        return raw
    return "L2"


def _make_provenance(
    source: str,
    as_of: str,
    confidence: str,
    method: str,
    *,
    estimated: bool = False,
) -> dict[str, Any]:
    return {
        "source": source or "quant_engine_input",
        "as_of": as_of or "",
        "confidence": _normalize_confidence(confidence),
        "estimated": bool(estimated),
        "method": method,
    }


def _make_metric(
    value: Any,
    unit: str,
    window: str,
    provenance: dict[str, Any],
    *,
    status: str = "ok",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "value": value,
        "unit": unit,
        "window": window,
        "status": status,
        "provenance": provenance,
    }
    if details is not None:
        out["details"] = details
    return out


def _error_response(
    subcommand: str,
    code: str,
    message: str,
    *,
    as_of: str = "",
    source: str = "quant_engine_input",
    confidence: str = "L2",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resp: dict[str, Any] = {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": subcommand,
        "status": code,
        "error": message,
        "provenance": _make_provenance(
            source,
            as_of,
            confidence,
            f"validation failed ({code}): {message}",
            estimated=False,
        ),
    }
    if extra:
        resp.update(extra)
    return resp


def _parse_series(
    raw_series: Any,
    value_key: str,
    *,
    require_positive: bool = True,
) -> list[tuple[datetime.date, float]]:
    if not isinstance(raw_series, list):
        raise ValueError(f"expected list for series ({value_key})")
    by_date: dict[datetime.date, float] = {}
    for idx, item in enumerate(raw_series):
        if not isinstance(item, dict):
            raise ValueError(f"series item at index {idx} must be an object")
        d = _parse_date(item.get("date"))
        raw_val = item.get(value_key)
        if raw_val is None and value_key != "value":
            raw_val = item.get("value")
        if raw_val is None or isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"invalid numeric {value_key} at date {d.isoformat()}")
        val = float(raw_val)
        if math.isnan(val) or math.isinf(val):
            raise ValueError(f"non-finite {value_key} at date {d.isoformat()}")
        if require_positive and val <= 0.0:
            raise ValueError(f"non-positive {value_key} ({val}) at date {d.isoformat()}")
        if d in by_date:
            raise ValueError(f"duplicate date {d.isoformat()} in series")
        by_date[d] = val
    return sorted(by_date.items(), key=lambda x: x[0])


def _period_returns(series: list[tuple[datetime.date, float]]) -> list[tuple[datetime.date, float]]:
    out: list[tuple[datetime.date, float]] = []
    for i in range(1, len(series)):
        prev_val = series[i - 1][1]
        curr_val = series[i][1]
        out.append((series[i][0], (curr_val / prev_val) - 1.0))
    return out


def _cagr(start_date: datetime.date, start_val: float, end_date: datetime.date, end_val: float) -> float | None:
    days = (end_date - start_date).days
    if days <= 0 or start_val <= 0.0 or end_val <= 0.0:
        return None
    return (end_val / start_val) ** (365.0 / float(days)) - 1.0


def _slice_window(
    series: list[tuple[datetime.date, float]],
    years: int,
) -> tuple[list[tuple[datetime.date, float]] | None, str]:
    """Return sub-series covering the trailing `years` calendar years, or None if insufficient."""
    if len(series) < 2:
        return None, "insufficient_history"
    end_date = series[-1][0]
    start_date = series[0][0]
    total_days = (end_date - start_date).days
    min_required_days = years * 365 - (5 * years)
    if total_days < min_required_days:
        return None, "insufficient_history"
    target_start = end_date - datetime.timedelta(days=years * 365)
    # Find latest point on or before target_start, or earliest point within 10 days after target_start
    candidates_before = [i for i, (d, _) in enumerate(series) if d <= target_start]
    if candidates_before:
        idx = candidates_before[-1]
    else:
        idx = 0
    sliced = series[idx:]
    if len(sliced) < 2:
        return None, "insufficient_history"
    return sliced, "ok"


def _month_end_series(series: list[tuple[datetime.date, float]]) -> list[tuple[str, datetime.date, float]]:
    by_ym: dict[str, tuple[datetime.date, float]] = {}
    for d, v in series:
        ym = f"{d.year:04d}-{d.month:02d}"
        if ym not in by_ym or d > by_ym[ym][0]:
            by_ym[ym] = (d, v)
    return [(ym, dv[0], dv[1]) for ym, dv in sorted(by_ym.items())]


def _pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    var_x = sum(a * a for a in dx)
    var_y = sum(b * b for b in dy)
    if var_x <= 0.0 or var_y <= 0.0:
        return None
    cov_xy = sum(a * b for a, b in zip(dx, dy))
    corr = cov_xy / math.sqrt(var_x * var_y)
    # Clamp numerical overshoot
    if corr > 1.0:
        corr = 1.0
    elif corr < -1.0:
        corr = -1.0
    return corr


def _sample_cov_var(xs: list[float], ys: list[float]) -> tuple[float | None, float | None]:
    if len(xs) != len(ys) or len(xs) < 2:
        return None, None
    n = len(xs)
    mx = statistics.fmean(xs)
    my = statistics.fmean(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / float(n - 1)
    var_y = sum((y - my) ** 2 for y in ys) / float(n - 1)
    return cov, var_y


def _synthesize_benchmark(
    payload: dict[str, Any],
    *,
    components_key: str = "benchmark_components",
    series_key: str = "benchmark_series",
    name_key: str = "benchmark_name",
) -> tuple[list[tuple[datetime.date, float]] | None, str | None, str | None]:
    """
    Build benchmark level series either from direct series or weighted components.
    Returns (series, benchmark_label, error_message).
    Never silently normalizes component weights.
    """
    raw_components = payload.get(components_key)
    if raw_components:
        if not isinstance(raw_components, list):
            return None, None, f"{components_key} must be a list"
        parsed_comps: list[tuple[str, float, dict[datetime.date, float]]] = []
        weight_sum = 0.0
        for idx, comp in enumerate(raw_components):
            if not isinstance(comp, dict):
                return None, None, f"{components_key}[{idx}] must be an object"
            cname = str(comp.get("name") or f"component_{idx + 1}")
            w = comp.get("weight")
            if w is None or isinstance(w, bool) or not isinstance(w, (int, float)):
                return None, None, f"invalid weight in {components_key}[{idx}]"
            wf = float(w)
            weight_sum += wf
            cseries = _parse_series(comp.get("series"), "value", require_positive=True)
            if len(cseries) < 2:
                return None, None, f"{components_key}[{idx}] needs at least 2 points"
            parsed_comps.append((cname, wf, dict(cseries)))
        if abs(weight_sum - 1.0) > 1e-4:
            return None, None, f"{components_key} weight sum is {weight_sum:.6f}, expected 1.0 (auto-normalization forbidden)"
        common_dates = sorted(set.intersection(*(set(m.keys()) for _, _, m in parsed_comps)))
        if len(common_dates) < 2:
            return None, None, f"{components_key} has fewer than 2 common dates"
        level = 1.0
        synth: list[tuple[datetime.date, float]] = [(common_dates[0], level)]
        for i in range(1, len(common_dates)):
            d_prev = common_dates[i - 1]
            d_curr = common_dates[i]
            comp_ret = 0.0
            for _, wf, cmap in parsed_comps:
                comp_ret += wf * ((cmap[d_curr] / cmap[d_prev]) - 1.0)
            level *= 1.0 + comp_ret
            synth.append((d_curr, level))
        label = payload.get(name_key) or " + ".join(f"{n}*{w:.4f}" for n, w, _ in parsed_comps)
        return synth, str(label), None

    raw_series = payload.get(series_key)
    if raw_series:
        parsed = _parse_series(raw_series, "value", require_positive=True)
        label = str(payload.get(name_key) or series_key)
        return parsed, label, None

    return None, None, None


def _detect_benchmark_breaks(
    benchmark_versions: Any,
    window_start: datetime.date,
    window_end: datetime.date,
) -> list[dict[str, Any]]:
    if not isinstance(benchmark_versions, list) or not benchmark_versions:
        return []
    breaks: list[dict[str, Any]] = []
    for item in benchmark_versions:
        if not isinstance(item, dict) or not item.get("effective_date"):
            continue
        eff = _parse_date(item["effective_date"])
        if window_start < eff <= window_end:
            breaks.append(
                {
                    "effective_date": eff.isoformat(),
                    "name": item.get("name", ""),
                    "version": item.get("version", ""),
                }
            )
    breaks.sort(key=lambda x: x["effective_date"])
    return breaks


# ---------------------------------------------------------------------------
# Subcommand 1: performance
# ---------------------------------------------------------------------------


def compute_performance(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return _error_response("performance", "validation_error", "empty input payload")

    source = str(payload.get("source") or "quant_engine_input")
    confidence = _normalize_confidence(payload.get("confidence"))
    frequency = str(payload.get("frequency") or "daily").lower()
    if frequency not in PERIODS_PER_YEAR:
        return _error_response(
            "performance",
            "validation_error",
            f"unsupported frequency {frequency!r}; expected one of {sorted(PERIODS_PER_YEAR)}",
            source=source,
            confidence=confidence,
        )
    periods_per_year = PERIODS_PER_YEAR[frequency]
    adjustment_method = str(payload.get("adjustment_method") or "adjusted_nav")
    missing_policy = str(payload.get("missing_value_policy") or "strict_no_fill")
    rf = float(payload.get("risk_free_rate", DEFAULT_RISK_FREE_RATE))
    target_return = float(payload.get("target_return", 0.0))

    raw_nav = payload.get("nav_series")
    if not raw_nav:
        return _error_response(
            "performance",
            "validation_error",
            "nav_series is required and must be non-empty",
            source=source,
            confidence=confidence,
        )
    try:
        nav_series = _parse_series(raw_nav, "nav", require_positive=True)
    except ValueError as exc:
        return _error_response(
            "performance",
            "validation_error",
            str(exc),
            source=source,
            confidence=confidence,
        )

    as_of = str(payload.get("as_of") or nav_series[-1][0].isoformat())
    if len(nav_series) < 2:
        return _error_response(
            "performance",
            "insufficient_history",
            "nav_series requires at least 2 data points",
            as_of=as_of,
            source=source,
            confidence=confidence,
        )

    start_date, start_nav = nav_series[0]
    end_date, end_nav = nav_series[-1]
    full_window = f"{start_date.isoformat()}..{end_date.isoformat()}"
    base_spec = (
        f"adjustment={adjustment_method}, frequency={frequency} ({periods_per_year}/yr), "
        f"window={full_window}, missing_value_handling={missing_policy}"
    )

    def prov(method: str, *, estimated: bool = False) -> dict[str, Any]:
        return _make_provenance(source, as_of, confidence, f"{method}; {base_spec}", estimated=estimated)

    # 1. Geometric annualized returns (1y / 3y / 5y / inception)
    inception_cagr = _cagr(start_date, start_nav, end_date, end_nav)
    annual_returns: dict[str, dict[str, Any]] = {}
    for yrs in (1, 3, 5):
        key = f"annual_return_{yrs}y"
        sliced, st = _slice_window(nav_series, yrs)
        if sliced is None:
            annual_returns[key] = _make_metric(
                "insufficient_history",
                "ratio",
                f"{yrs}y",
                prov(f"geometric CAGR (365d/yr): span {(end_date - start_date).days}d < required {yrs}y"),
                status="insufficient_history",
            )
        else:
            val = _cagr(sliced[0][0], sliced[0][1], sliced[-1][0], sliced[-1][1])
            annual_returns[key] = _make_metric(
                _clean_float(val),
                "ratio",
                f"{yrs}y",
                prov(f"geometric CAGR (365d/yr) over {sliced[0][0].isoformat()}..{sliced[-1][0].isoformat()}"),
                status="ok",
            )

    annual_return_inception = _make_metric(
        _clean_float(inception_cagr),
        "ratio",
        "inception",
        prov("geometric CAGR (365d/yr) over full input series"),
        status="ok" if inception_cagr is not None else "insufficient_history",
    )

    # 2. Max drawdown & recovery days
    peak_nav = nav_series[0][1]
    peak_date = nav_series[0][0]
    mdd = 0.0
    mdd_peak_date = peak_date
    mdd_peak_nav = peak_nav
    mdd_trough_date = peak_date
    mdd_trough_idx = 0
    for idx, (d, v) in enumerate(nav_series):
        if v > peak_nav:
            peak_nav = v
            peak_date = d
        dd = (v - peak_nav) / peak_nav
        if dd < mdd:
            mdd = dd
            mdd_peak_date = peak_date
            mdd_peak_nav = peak_nav
            mdd_trough_date = d
            mdd_trough_idx = idx

    recovery_date: datetime.date | None = None
    if mdd < 0.0:
        for d, v in nav_series[mdd_trough_idx + 1 :]:
            if v >= mdd_peak_nav:
                recovery_date = d
                break

    max_drawdown_metric = _make_metric(
        _clean_float(mdd),
        "ratio",
        full_window,
        prov("peak-to-trough max drawdown (negative ratio)"),
        details={
            "peak_date": mdd_peak_date.isoformat(),
            "trough_date": mdd_trough_date.isoformat(),
            "recovery_date": recovery_date.isoformat() if recovery_date else None,
        },
    )

    if mdd == 0.0:
        recovery_metric = _make_metric(
            0,
            "days",
            full_window,
            prov("no drawdown observed in window"),
            status="ok",
        )
    elif recovery_date is None:
        recovery_metric = _make_metric(
            "not_recovered",
            "days",
            full_window,
            prov(f"drawdown trough on {mdd_trough_date.isoformat()} not recovered by {end_date.isoformat()}"),
            status="not_recovered",
        )
    else:
        rec_days = (recovery_date - mdd_trough_date).days
        recovery_metric = _make_metric(
            rec_days,
            "days",
            full_window,
            prov(f"calendar days from trough {mdd_trough_date.isoformat()} to recovery {recovery_date.isoformat()}"),
            status="ok",
        )

    # 3. Volatility, Downside Risk, Sharpe, Calmar, Sortino
    nav_rets_pairs = _period_returns(nav_series)
    nav_rets = [r for _, r in nav_rets_pairs]

    if len(nav_rets) >= 2:
        period_std = statistics.stdev(nav_rets)
        ann_vol = period_std * math.sqrt(periods_per_year)
    else:
        ann_vol = 0.0

    volatility_metric = _make_metric(
        _clean_float(ann_vol),
        "ratio",
        full_window,
        prov("sample std dev of period returns * sqrt(periods_per_year)"),
    )

    # Target semi-deviation (downside risk)
    period_target = (1.0 + target_return) ** (1.0 / float(periods_per_year)) - 1.0
    downside_sq = [min(0.0, r - period_target) ** 2 for r in nav_rets]
    downside_dev_period = math.sqrt(sum(downside_sq) / float(len(nav_rets))) if nav_rets else 0.0
    ann_downside = downside_dev_period * math.sqrt(periods_per_year)

    downside_risk_metric = _make_metric(
        _clean_float(ann_downside),
        "ratio",
        full_window,
        prov(f"annualized target semi-deviation with annualized target_return={target_return}"),
    )

    # Sharpe ratio
    if ann_vol <= 0.0 or inception_cagr is None:
        sharpe_metric = _make_metric(
            None,
            "ratio",
            full_window,
            prov(f"sharpe=(annual_return - rf)/volatility, rf={rf}; zero volatility denominator"),
            status="zero_denominator",
        )
    else:
        sharpe_val = (inception_cagr - rf) / ann_vol
        sharpe_metric = _make_metric(
            _clean_float(sharpe_val),
            "ratio",
            full_window,
            prov(f"sharpe=(annual_return - rf)/volatility with risk_free_rate={rf}"),
        )

    # Calmar ratio
    if mdd >= 0.0 or inception_cagr is None:
        calmar_metric = _make_metric(
            None,
            "ratio",
            full_window,
            prov("calmar=annual_return/abs(max_drawdown); zero max_drawdown denominator"),
            status="zero_denominator",
        )
    else:
        calmar_val = inception_cagr / abs(mdd)
        calmar_metric = _make_metric(
            _clean_float(calmar_val),
            "ratio",
            full_window,
            prov("calmar=annual_return/abs(max_drawdown)"),
        )

    # Sortino ratio
    if ann_downside <= 0.0 or inception_cagr is None:
        sortino_metric = _make_metric(
            None,
            "ratio",
            full_window,
            prov(f"sortino=(annual_return - target_return)/downside_risk, target={target_return}; zero downside_risk denominator"),
            status="zero_denominator",
        )
    else:
        sortino_val = (inception_cagr - target_return) / ann_downside
        sortino_metric = _make_metric(
            _clean_float(sortino_val),
            "ratio",
            full_window,
            prov(f"sortino=(annual_return - target_return)/downside_risk with target_return={target_return}"),
        )

    # 4. Benchmark synthesis, version break detection, alpha, alt alpha, IR, Beta
    try:
        bm_series, bm_label, bm_err = _synthesize_benchmark(payload)
    except ValueError as exc:
        return _error_response("performance", "validation_error", str(exc), as_of=as_of, source=source, confidence=confidence)
    if bm_err:
        return _error_response("performance", "validation_error", bm_err, as_of=as_of, source=source, confidence=confidence)

    bm_breaks = _detect_benchmark_breaks(payload.get("benchmark_versions"), start_date, end_date)
    has_bm_break = len(bm_breaks) > 0

    benchmark_used_metric = _make_metric(
        bm_label if bm_label else None,
        "text",
        full_window,
        prov("contract benchmark label and version check"),
        status="benchmark_version_break" if has_bm_break else ("ok" if bm_label else "missing"),
        details={
            "benchmark_versions": payload.get("benchmark_versions") or [],
            "version_breaks_in_window": bm_breaks,
        },
    )

    alpha_val_num: float | None = None
    bm_ret_map: dict[datetime.date, float] = {}

    if has_bm_break:
        break_dates = ", ".join(b["effective_date"] for b in bm_breaks)
        break_msg = f"benchmark version changed within window on {break_dates}; cross-period comparison prohibited"
        alpha_metric = _make_metric("benchmark_version_break", "ratio", full_window, prov(break_msg), status="benchmark_version_break", details={"breaks": bm_breaks})
        ir_metric = _make_metric("benchmark_version_break", "ratio", full_window, prov(break_msg), status="benchmark_version_break", details={"breaks": bm_breaks})
        beta_metric = _make_metric("benchmark_version_break", "ratio", full_window, prov(break_msg), status="benchmark_version_break", details={"breaks": bm_breaks})
    elif bm_series is not None:
        nav_map = dict(nav_series)
        bm_map = dict(bm_series)
        common_dates = sorted(set(nav_map.keys()) & set(bm_map.keys()))
        if len(common_dates) < 2:
            alpha_metric = _make_metric("insufficient_history", "ratio", full_window, prov("fewer than 2 aligned fund/benchmark dates"), status="insufficient_history")
            ir_metric = _make_metric("insufficient_history", "ratio", full_window, prov("fewer than 2 aligned fund/benchmark dates"), status="insufficient_history")
            beta_metric = _make_metric("insufficient_history", "ratio", full_window, prov("fewer than 2 aligned fund/benchmark dates"), status="insufficient_history")
        else:
            aligned_nav = [(d, nav_map[d]) for d in common_dates]
            aligned_bm = [(d, bm_map[d]) for d in common_dates]
            p_cagr = _cagr(aligned_nav[0][0], aligned_nav[0][1], aligned_nav[-1][0], aligned_nav[-1][1])
            b_cagr = _cagr(aligned_bm[0][0], aligned_bm[0][1], aligned_bm[-1][0], aligned_bm[-1][1])
            alpha_val_num = (p_cagr - b_cagr) if (p_cagr is not None and b_cagr is not None) else None
            alpha_metric = _make_metric(
                _clean_float(alpha_val_num),
                "ratio",
                f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}",
                prov(f"annualized excess return (fund CAGR - benchmark CAGR) vs {bm_label}"),
                details={
                    "fund_cagr": _clean_float(p_cagr),
                    "benchmark_cagr": _clean_float(b_cagr),
                },
            )

            p_rets = [r for _, r in _period_returns(aligned_nav)]
            b_rets_pairs = _period_returns(aligned_bm)
            bm_ret_map = dict(b_rets_pairs)
            b_rets = [r for _, r in b_rets_pairs]
            active_rets = [pr - br for pr, br in zip(p_rets, b_rets)]

            if len(active_rets) >= 2:
                te = statistics.stdev(active_rets) * math.sqrt(periods_per_year)
            else:
                te = 0.0

            if te <= 0.0 or alpha_val_num is None:
                ir_metric = _make_metric(
                    None,
                    "ratio",
                    f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}",
                    prov("information_ratio=annualized_excess_return/tracking_error; zero tracking error"),
                    status="zero_denominator",
                )
            else:
                ir_metric = _make_metric(
                    _clean_float(alpha_val_num / te),
                    "ratio",
                    f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}",
                    prov(f"information_ratio=annualized_excess_return/tracking_error (TE={te:.6f})"),
                    details={"tracking_error": _clean_float(te)},
                )

            cov_pb, var_b = _sample_cov_var(p_rets, b_rets)
            if var_b is None or var_b <= 0.0 or cov_pb is None:
                beta_metric = _make_metric(
                    None,
                    "ratio",
                    f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}",
                    prov("beta=cov(fund, benchmark)/var(benchmark); zero benchmark variance"),
                    status="zero_denominator",
                )
            else:
                beta_metric = _make_metric(
                    _clean_float(cov_pb / var_b),
                    "ratio",
                    f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}",
                    prov("beta=sample_cov(fund_returns, benchmark_returns)/sample_var(benchmark_returns)"),
                )
    else:
        alpha_metric = _make_metric(None, "ratio", full_window, prov("benchmark series not provided"), status="missing")
        ir_metric = _make_metric(None, "ratio", full_window, prov("benchmark series not provided"), status="missing")
        beta_metric = _make_metric(None, "ratio", full_window, prov("benchmark series not provided"), status="missing")

    # Alternative benchmark sensitivity
    try:
        alt_series, alt_label, alt_err = _synthesize_benchmark(
            payload,
            components_key="alt_benchmark_components",
            series_key="alt_benchmark_series",
            name_key="alt_benchmark_name",
        )
    except ValueError as exc:
        return _error_response("performance", "validation_error", str(exc), as_of=as_of, source=source, confidence=confidence)
    if alt_err:
        return _error_response("performance", "validation_error", alt_err, as_of=as_of, source=source, confidence=confidence)

    if alt_series is not None:
        nav_map = dict(nav_series)
        alt_map = dict(alt_series)
        common_alt = sorted(set(nav_map.keys()) & set(alt_map.keys()))
        if len(common_alt) >= 2:
            p_cagr_alt = _cagr(common_alt[0], nav_map[common_alt[0]], common_alt[-1], nav_map[common_alt[-1]])
            a_cagr = _cagr(common_alt[0], alt_map[common_alt[0]], common_alt[-1], alt_map[common_alt[-1]])
            alt_alpha = (p_cagr_alt - a_cagr) if (p_cagr_alt is not None and a_cagr is not None) else None
            diff_val = (
                (alpha_val_num - alt_alpha)
                if (alpha_val_num is not None and alt_alpha is not None)
                else None
            )
            alpha_alt_metric = _make_metric(
                _clean_float(diff_val if diff_val is not None else alt_alpha),
                "ratio",
                f"{common_alt[0].isoformat()}..{common_alt[-1].isoformat()}",
                prov(f"benchmark sensitivity: primary_alpha - alt_alpha (alt={alt_label})"),
                details={
                    "alt_benchmark_name": alt_label,
                    "alt_alpha": _clean_float(alt_alpha),
                    "primary_alpha": _clean_float(alpha_val_num),
                    "alpha_diff": _clean_float(diff_val),
                },
            )
        else:
            alpha_alt_metric = _make_metric("insufficient_history", "ratio", full_window, prov("fewer than 2 aligned alt benchmark dates"), status="insufficient_history")
    else:
        alpha_alt_metric = _make_metric(None, "ratio", full_window, prov("alternative benchmark not provided"), status="missing")

    # 5. Rolling 12-month stability & monthly win rate
    me_nav = _month_end_series(nav_series)
    monthly_rets: list[tuple[str, float]] = []
    for i in range(1, len(me_nav)):
        monthly_rets.append((me_nav[i][0], (me_nav[i][2] / me_nav[i - 1][2]) - 1.0))

    if len(monthly_rets) >= 1:
        pos_months = sum(1 for _, r in monthly_rets if r > 0.0)
        neg_months = sum(1 for _, r in monthly_rets if r < 0.0)
        pos_ratio = pos_months / float(len(monthly_rets))

        # Relative monthly win rate if benchmark available and no version break
        win_rate_val: float | None = None
        win_method = "fraction of positive monthly returns (no active benchmark)"
        if bm_series is not None and not has_bm_break:
            me_bm = _month_end_series(bm_series)
            bm_monthly = {
                me_bm[i][0]: (me_bm[i][2] / me_bm[i - 1][2]) - 1.0
                for i in range(1, len(me_bm))
            }
            aligned_m = [(ym, r, bm_monthly[ym]) for ym, r in monthly_rets if ym in bm_monthly]
            if aligned_m:
                wins = sum(1 for _, pr, br in aligned_m if pr > br)
                win_rate_val = wins / float(len(aligned_m))
                win_method = f"fraction of months where fund monthly return > benchmark monthly return (n={len(aligned_m)})"
        if win_rate_val is None:
            win_rate_val = pos_ratio

        monthly_win_rate_metric = _make_metric(
            _clean_float(win_rate_val),
            "ratio",
            full_window,
            prov(win_method),
            details={
                "months_count": len(monthly_rets),
                "positive_months": pos_months,
                "negative_months": neg_months,
                "positive_month_ratio": _clean_float(pos_ratio),
            },
        )
    else:
        monthly_win_rate_metric = _make_metric(
            "insufficient_history",
            "ratio",
            full_window,
            prov("requires at least 2 month-end observations for monthly returns"),
            status="insufficient_history",
        )

    if len(monthly_rets) >= 12:
        rolling_12m: list[float] = []
        for i in range(11, len(monthly_rets)):
            prod = 1.0
            for j in range(i - 11, i + 1):
                prod *= 1.0 + monthly_rets[j][1]
            rolling_12m.append(prod - 1.0)
        rolling_pos = sum(1 for r in rolling_12m if r > 0.0) / float(len(rolling_12m))
        rolling_stability_metric = _make_metric(
            {
                "count": len(rolling_12m),
                "min": _clean_float(min(rolling_12m)),
                "median": _clean_float(statistics.median(rolling_12m)),
                "mean": _clean_float(statistics.fmean(rolling_12m)),
                "max": _clean_float(max(rolling_12m)),
                "std": _clean_float(statistics.stdev(rolling_12m)) if len(rolling_12m) >= 2 else 0.0,
                "positive_ratio": _clean_float(rolling_pos),
            },
            "distribution",
            "rolling_12m",
            prov("rolling 12-month compounded monthly returns distribution"),
        )
    else:
        rolling_stability_metric = _make_metric(
            "insufficient_history",
            "distribution",
            "rolling_12m",
            prov(f"requires >= 12 monthly returns, observed {len(monthly_rets)}"),
            status="insufficient_history",
        )

    # 6. Quarterly style drift distance
    style_method = str(payload.get("style_method") or "holdings_based")
    style_snapshots = payload.get("style_snapshots")
    if isinstance(style_snapshots, list) and len(style_snapshots) >= 1:
        ordered_styles = sorted(style_snapshots, key=lambda x: str(x.get("period", "")))
        latest_style = ordered_styles[-1]
        style_tilt_val = {
            k: _clean_float(v) if isinstance(v, (int, float)) else v
            for k, v in latest_style.items()
            if k != "period"
        }
        style_tilt_metric = _make_metric(
            style_tilt_val,
            "exposure",
            str(latest_style.get("period") or full_window),
            prov(f"latest style exposure snapshot ({style_method})"),
        )
        if len(ordered_styles) >= 2:
            # Extract numeric factor keys common across snapshots
            factor_keys = sorted(
                set.intersection(
                    *(
                        {
                            k
                            for k, v in snap.items()
                            if k != "period" and isinstance(v, (int, float)) and not isinstance(v, bool)
                        }
                        for snap in ordered_styles
                    )
                )
            )
            if factor_keys:
                step_dists: list[float] = []
                for i in range(1, len(ordered_styles)):
                    d2 = sum(
                        (float(ordered_styles[i][k]) - float(ordered_styles[i - 1][k])) ** 2
                        for k in factor_keys
                    )
                    step_dists.append(math.sqrt(d2))
                centroid = {
                    k: statistics.fmean(float(s[k]) for s in ordered_styles)
                    for k in factor_keys
                }
                centroid_dists = [
                    math.sqrt(sum((float(s[k]) - centroid[k]) ** 2 for k in factor_keys))
                    for s in ordered_styles
                ]
                style_drift_metric = _make_metric(
                    _clean_float(step_dists[-1]),
                    "distance",
                    f"{ordered_styles[0].get('period', '')}..{ordered_styles[-1].get('period', '')}",
                    prov(f"Euclidean quarterly style drift distance ({style_method}) over factors {factor_keys}"),
                    details={
                        "latest_step_distance": _clean_float(step_dists[-1]),
                        "mean_step_distance": _clean_float(statistics.fmean(step_dists)),
                        "max_step_distance": _clean_float(max(step_dists)),
                        "latest_centroid_distance": _clean_float(centroid_dists[-1]),
                        "factors": factor_keys,
                    },
                )
            else:
                style_drift_metric = _make_metric(None, "distance", full_window, prov("no common numeric style factors"), status="missing")
        else:
            style_drift_metric = _make_metric("insufficient_history", "distance", full_window, prov("requires >= 2 quarterly style snapshots"), status="insufficient_history")
    else:
        style_tilt_metric = _make_metric(None, "exposure", full_window, prov("style_snapshots not provided"), status="missing")
        style_drift_metric = _make_metric(None, "distance", full_window, prov("style_snapshots not provided"), status="missing")

    style_method_metric = _make_metric(style_method, "text", full_window, prov("style analysis methodology declaration"))

    # 7. Sector HHI & benchmark deviation
    report_period = str(payload.get("report_period") or "")
    sector_weights = payload.get("sector_weights")
    bm_sector_weights = payload.get("benchmark_sector_weights")
    if isinstance(sector_weights, dict) and sector_weights:
        cleaned_sw = {str(k): float(v) for k, v in sector_weights.items()}
        sorted_sectors = sorted(cleaned_sw.items(), key=lambda x: (-x[1], x[0]))
        top3 = [{"sector": s, "weight": _clean_float(w)} for s, w in sorted_sectors[:3]]
        hhi_val = sum(w * w for w in cleaned_sw.values())
        snap_note = "quarterly snapshot (non-realtime)"
        top_sectors_metric = _make_metric(top3, "ratio", report_period or full_window, prov(f"top 3 sector weights, {snap_note}"))
        sector_hhi_metric = _make_metric(_clean_float(hhi_val), "hhi", report_period or full_window, prov(f"sector HHI = sum(w_i^2), {snap_note}"))
        if isinstance(bm_sector_weights, dict) and bm_sector_weights:
            all_secs = sorted(set(cleaned_sw.keys()) | set(bm_sector_weights.keys()))
            active_weights = {
                s: _clean_float(cleaned_sw.get(s, 0.0) - float(bm_sector_weights.get(s, 0.0)))
                for s in all_secs
            }
            active_share = 0.5 * sum(
                abs(cleaned_sw.get(s, 0.0) - float(bm_sector_weights.get(s, 0.0)))
                for s in all_secs
            )
            sector_dev_metric = _make_metric(
                _clean_float(active_share),
                "ratio",
                report_period or full_window,
                prov(f"sector active deviation = 0.5 * sum(|w_p - w_b|), {snap_note}"),
                details={"active_weights": active_weights},
            )
        else:
            sector_dev_metric = _make_metric(None, "ratio", report_period or full_window, prov("benchmark_sector_weights not provided"), status="missing")
    else:
        top_sectors_metric = _make_metric(None, "ratio", report_period or full_window, prov("sector_weights not provided"), status="missing")
        sector_hhi_metric = _make_metric(None, "hhi", report_period or full_window, prov("sector_weights not provided"), status="missing")
        sector_dev_metric = _make_metric(None, "ratio", report_period or full_window, prov("sector_weights not provided"), status="missing")

    # 8. Top-10 holdings ratio & retention rate, turnover trend
    holdings_history = payload.get("holdings_history")
    if isinstance(holdings_history, list) and holdings_history:
        ordered_hh = sorted(holdings_history, key=lambda x: str(x.get("period", "")))
        latest_hh = ordered_hh[-1]
        latest_top10 = latest_hh.get("top10") or []
        top10_sum = sum(float(h.get("weight", 0.0)) for h in latest_top10 if isinstance(h, dict))
        top10_ratio_metric = _make_metric(
            _clean_float(top10_sum),
            "ratio",
            str(latest_hh.get("period") or report_period or full_window),
            prov("sum of top-10 holding weights (quarterly snapshot, non-realtime)"),
        )
        if len(ordered_hh) >= 2:
            prev_top10 = ordered_hh[-2].get("top10") or []
            prev_codes = {str(h.get("code") or h.get("name")) for h in prev_top10 if isinstance(h, dict)}
            curr_codes = {str(h.get("code") or h.get("name")) for h in latest_top10 if isinstance(h, dict)}
            if prev_codes:
                retention = len(prev_codes & curr_codes) / float(len(prev_codes))
                retention_metric = _make_metric(
                    _clean_float(retention),
                    "ratio",
                    f"{ordered_hh[-2].get('period', '')}->{latest_hh.get('period', '')}",
                    prov("top-10 holdings retention rate = |prev_top10 & curr_top10| / |prev_top10|"),
                    details={
                        "retained_count": len(prev_codes & curr_codes),
                        "previous_count": len(prev_codes),
                        "retained_codes": sorted(prev_codes & curr_codes),
                    },
                )
            else:
                retention_metric = _make_metric(None, "ratio", full_window, prov("previous period top10 empty"), status="zero_denominator")
        else:
            retention_metric = _make_metric("insufficient_history", "ratio", full_window, prov("requires >= 2 periods of top10 holdings"), status="insufficient_history")
    else:
        top10_ratio_metric = _make_metric(None, "ratio", report_period or full_window, prov("holdings_history not provided"), status="missing")
        retention_metric = _make_metric(None, "ratio", report_period or full_window, prov("holdings_history not provided"), status="missing")

    turnover_history = payload.get("turnover_history")
    if isinstance(turnover_history, list) and turnover_history:
        ordered_th = sorted(turnover_history, key=lambda x: str(x.get("period", "")))
        tvals = [float(x["turnover"]) for x in ordered_th if isinstance(x, dict) and isinstance(x.get("turnover"), (int, float))]
        if tvals:
            turnover_trend_metric = _make_metric(
                {
                    "latest": _clean_float(tvals[-1]),
                    "mean": _clean_float(statistics.fmean(tvals)),
                    "delta": _clean_float(tvals[-1] - tvals[0]) if len(tvals) >= 2 else 0.0,
                    "series": [{"period": str(x.get("period", "")), "turnover": _clean_float(float(x["turnover"]))} for x in ordered_th if isinstance(x, dict) and isinstance(x.get("turnover"), (int, float))],
                },
                "ratio",
                f"{ordered_th[0].get('period', '')}..{ordered_th[-1].get('period', '')}",
                prov("historical turnover trend summary"),
            )
        else:
            turnover_trend_metric = _make_metric(None, "ratio", full_window, prov("no valid turnover records"), status="missing")
    else:
        turnover_trend_metric = _make_metric(None, "ratio", full_window, prov("turnover_history not provided"), status="missing")

    return {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": "performance",
        "status": "ok",
        "block": "performance_metrics",
        "as_of": as_of,
        "metrics": {
            "window": _make_metric(full_window, "window", full_window, prov("calculation date window")),
            "annual_return_1y": annual_returns["annual_return_1y"],
            "annual_return_3y": annual_returns["annual_return_3y"],
            "annual_return_5y": annual_returns["annual_return_5y"],
            "annual_return_inception": annual_return_inception,
            "benchmark_used": benchmark_used_metric,
            "alpha": alpha_metric,
            "alpha_alt_benchmark": alpha_alt_metric,
            "max_drawdown": max_drawdown_metric,
            "drawdown_recovery_days": recovery_metric,
            "sharpe_ratio": sharpe_metric,
            "calmar_ratio": calmar_metric,
            "volatility": volatility_metric,
            "downside_risk": downside_risk_metric,
            "sortino_ratio": sortino_metric,
            "information_ratio": ir_metric,
            "beta": beta_metric,
            "rolling_stability": rolling_stability_metric,
            "monthly_win_rate": monthly_win_rate_metric,
            "style_tilt": style_tilt_metric,
            "style_drift_distance": style_drift_metric,
            "style_method": style_method_metric,
            "top_sectors": top_sectors_metric,
            "sector_hhi": sector_hhi_metric,
            "sector_deviation": sector_dev_metric,
            "top10_ratio": top10_ratio_metric,
            "top10_retention_rate": retention_metric,
            "turnover_trend": turnover_trend_metric,
            "report_period": _make_metric(report_period or None, "period", report_period or full_window, prov("disclosed holdings report period")),
        },
    }


# ---------------------------------------------------------------------------
# Subcommand 2: cost
# ---------------------------------------------------------------------------


def _lookup_redemption_fee(schedule: list[dict[str, Any]], holding_days: int) -> float:
    """Lookup stepwise redemption fee for given holding_days using [min_days, max_days)."""
    if not schedule:
        return 0.0
    ordered = sorted(schedule, key=lambda b: float(b.get("min_days", 0)))
    for tier in ordered:
        min_d = int(tier.get("min_days", 0))
        max_d = tier.get("max_days")
        inclusive = bool(tier.get("max_days_inclusive", False))
        if holding_days < min_d:
            continue
        if max_d is None:
            return float(tier.get("fee", 0.0))
        max_di = int(max_d)
        if (inclusive and holding_days <= max_di) or (not inclusive and holding_days < max_di):
            return float(tier.get("fee", 0.0))
    return float(ordered[-1].get("fee", 0.0))


def _class_tcr(cfg: dict[str, Any], horizon_years: float, implicit_annual: float = 0.0) -> float:
    sub = float(cfg.get("subscription_fee", 0.0))
    mgmt = float(cfg.get("management_fee", 0.0))
    cust = float(cfg.get("custody_fee", 0.0))
    serv = float(cfg.get("service_fee", 0.0))
    qdii = float(cfg.get("qdii_annual_fee", 0.0))
    red_sched = cfg.get("redemption_schedule") or []
    days = int(round(horizon_years * 365.0))
    red = _lookup_redemption_fee(red_sched, days)
    return sub + horizon_years * (mgmt + cust + serv + qdii + implicit_annual) + red


def compute_cost(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return _error_response("cost", "validation_error", "empty input payload")

    source = str(payload.get("source") or "quant_engine_input")
    as_of = str(payload.get("as_of") or "")
    confidence = _normalize_confidence(payload.get("confidence"))

    mgmt_fee = float(payload.get("management_fee", 0.0))
    cust_fee = float(payload.get("custody_fee", 0.0))
    serv_fee = float(payload.get("service_fee", 0.0))
    sub_fee = float(payload.get("subscription_fee", 0.0))
    if any(x < 0.0 for x in (mgmt_fee, cust_fee, serv_fee, sub_fee)):
        return _error_response("cost", "validation_error", "fee rates cannot be negative", as_of=as_of, source=source, confidence=confidence)

    red_sched = payload.get("redemption_schedule") or []
    if not isinstance(red_sched, list):
        return _error_response("cost", "validation_error", "redemption_schedule must be a list", as_of=as_of, source=source, confidence=confidence)

    qdii_raw = payload.get("qdii_surcharge") or {}
    qdii_annual = (
        float(qdii_raw.get("fx_hedge_cost", 0.0))
        + float(qdii_raw.get("overseas_custody_fee", 0.0))
        + float(qdii_raw.get("other_fee", 0.0))
    ) if isinstance(qdii_raw, dict) else 0.0

    explicit_annual = mgmt_fee + cust_fee + serv_fee + qdii_annual

    # Implicit trading cost (ALWAYS estimated: true with assumptions)
    turnover_rate = float(payload.get("turnover_rate", 0.0))
    turnover_basis = str(payload.get("turnover_basis") or "double_sided")
    one_way_cost = float(payload.get("one_way_trading_cost", DEFAULT_ONE_WAY_TRADING_COST))
    one_way_cost_source = str(
        payload.get("one_way_trading_cost_source")
        or "default assumption (30 bps = market impact + bid-ask spread)"
    )
    if turnover_basis == "double_sided":
        # Annualized double-sided turnover * one_way_trading_cost
        implicit_annual = turnover_rate * one_way_cost
    else:
        implicit_annual = turnover_rate * 2.0 * one_way_cost

    assumptions = {
        "turnover_rate": _clean_float(turnover_rate),
        "turnover_basis": turnover_basis,
        "one_way_trading_cost": _clean_float(one_way_cost),
        "one_way_trading_cost_source": one_way_cost_source,
        "days_per_year": 365,
        "implicit_cost_formula": (
            "turnover_rate * one_way_trading_cost"
            if turnover_basis == "double_sided"
            else "turnover_rate * 2 * one_way_trading_cost"
        ),
    }

    def prov(method: str, *, estimated: bool = False) -> dict[str, Any]:
        return _make_provenance(source, as_of, confidence, method, estimated=estimated)

    # Redemption fee by standard horizons
    redemption_by_horizon = {
        f"{h}y": _clean_float(_lookup_redemption_fee(red_sched, int(round(h * 365))))
        for h in (1, 3, 5)
    }

    def tcr_for_horizon(h: float) -> dict[str, float]:
        days = int(round(h * 365))
        red = _lookup_redemption_fee(red_sched, days)
        exp_cum = h * explicit_annual
        imp_cum = h * implicit_annual
        total = sub_fee + exp_cum + imp_cum + red
        return {
            "horizon_years": h,
            "holding_days": days,
            "subscription_fee": _clean_float(sub_fee) or 0.0,
            "explicit_cumulative": _clean_float(exp_cum) or 0.0,
            "implicit_cumulative": _clean_float(imp_cum) or 0.0,
            "redemption_fee": _clean_float(red) or 0.0,
            "total_tcr": _clean_float(total) or 0.0,
        }

    tcr_1y_d = tcr_for_horizon(1.0)
    tcr_3y_d = tcr_for_horizon(3.0)
    tcr_5y_d = tcr_for_horizon(5.0)
    tcr_yearly_table = [tcr_for_horizon(float(y)) for y in range(1, 6)]

    # Erosion ratio = TCR / gross_return
    gross_returns = payload.get("gross_return_by_horizon") or {}
    erosion_details: dict[str, Any] = {}
    primary_erosion: float | None = None
    primary_erosion_status = "missing"
    for hkey, tcr_d in (("1y", tcr_1y_d), ("3y", tcr_3y_d), ("5y", tcr_5y_d)):
        if hkey in gross_returns and gross_returns[hkey] is not None:
            gr = float(gross_returns[hkey])
            if gr == 0.0:
                erosion_details[hkey] = {"value": None, "status": "zero_denominator"}
            else:
                er = tcr_d["total_tcr"] / gr
                erosion_details[hkey] = {"value": _clean_float(er), "status": "ok"}
                if hkey == "3y" or primary_erosion is None:
                    primary_erosion = er
                    primary_erosion_status = "ok"
    if not erosion_details:
        primary_erosion_status = "missing"
    elif primary_erosion is None:
        primary_erosion_status = "zero_denominator"

    # Peer comparison
    peer_tcrs_raw = payload.get("peer_tcrs")
    peer_category = str(payload.get("peer_category") or "unspecified_peer_group")
    peer_horizon = str(payload.get("peer_horizon") or "3y")
    target_tcr_for_peer = {"1y": tcr_1y_d["total_tcr"], "3y": tcr_3y_d["total_tcr"], "5y": tcr_5y_d["total_tcr"]}.get(
        peer_horizon, tcr_3y_d["total_tcr"]
    )
    if isinstance(peer_tcrs_raw, list) and peer_tcrs_raw:
        peers = sorted(float(x) for x in peer_tcrs_raw)
        peer_med = statistics.median(peers)
        # Empirical percentile: fraction of peers with TCR <= fund TCR
        le_count = sum(1 for p in peers if p <= target_tcr_for_peer)
        fee_pct = le_count / float(len(peers))
        peer_med_metric = _make_metric(
            _clean_float(peer_med),
            "ratio",
            peer_horizon,
            prov(f"peer median TCR for category={peer_category} (n={len(peers)})"),
        )
        fee_pct_metric = _make_metric(
            _clean_float(fee_pct),
            "percentile",
            peer_horizon,
            prov(f"empirical percentile rank of fund {peer_horizon} TCR within category={peer_category} (n={len(peers)})"),
        )
    else:
        peer_med_metric = _make_metric(None, "ratio", peer_horizon, prov("peer_tcrs not provided"), status="missing")
        fee_pct_metric = _make_metric(None, "percentile", peer_horizon, prov("peer_tcrs not provided"), status="missing")

    # Scale capacity (>100亿) & liquidation line (<2亿) flags
    current_scale = payload.get("current_scale_yi")
    scale_history = payload.get("scale_history_yi")
    if current_scale is not None:
        cs = float(current_scale)
        cap_flag = cs > CAPACITY_THRESHOLD_YI
        liq_flag = cs < LIQUIDATION_THRESHOLD_YI
        scale_metric = _make_metric(_clean_float(cs, 4), "yi_cny", "latest", prov("latest fund net asset scale (100M CNY)"))
        cap_flag_metric = _make_metric(
            cap_flag,
            "boolean",
            "latest",
            prov(f"capacity threshold check: current_scale_yi ({cs}) > {CAPACITY_THRESHOLD_YI}"),
        )
        liq_flag_metric = _make_metric(
            liq_flag,
            "boolean",
            "latest",
            prov(f"liquidation line threshold check: current_scale_yi ({cs}) < {LIQUIDATION_THRESHOLD_YI}"),
        )
    else:
        scale_metric = _make_metric(None, "yi_cny", "latest", prov("current_scale_yi not provided"), status="missing")
        cap_flag_metric = _make_metric(None, "boolean", "latest", prov("current_scale_yi not provided"), status="missing")
        liq_flag_metric = _make_metric(None, "boolean", "latest", prov("current_scale_yi not provided"), status="missing")

    if isinstance(scale_history, list) and scale_history:
        ordered_sh = sorted(scale_history, key=lambda x: str(x.get("period", "")))
        svals = [float(x["scale_yi"]) for x in ordered_sh if isinstance(x, dict) and isinstance(x.get("scale_yi"), (int, float))]
        scale_trend_metric = _make_metric(
            {
                "latest_yi": _clean_float(svals[-1], 4) if svals else None,
                "delta_yi": _clean_float(svals[-1] - svals[0], 4) if len(svals) >= 2 else 0.0,
                "series": ordered_sh,
            },
            "yi_cny",
            f"{ordered_sh[0].get('period', '')}..{ordered_sh[-1].get('period', '')}",
            prov("recent quarterly fund scale trend"),
        )
    else:
        scale_trend_metric = _make_metric(None, "yi_cny", "latest", prov("scale_history_yi not provided"), status="missing")

    # A/C Share Class (or ETF vs Feeder) Breakeven Horizon (0.25y step numerical solver)
    compare = payload.get("compare_share_classes")
    breakeven_metric = _make_metric(None, "years", "breakeven", prov("compare_share_classes not provided"), status="missing")
    tcr_table_out: Any = tcr_yearly_table
    if isinstance(compare, dict) and "class_a" in compare and "class_c" in compare:
        cfg_a = compare["class_a"]
        cfg_c = compare["class_c"]
        step = float(compare.get("step_years", DEFAULT_BREAKEVEN_STEP))
        max_h = float(compare.get("max_horizon_years", DEFAULT_BREAKEVEN_MAX_HORIZON))
        if step <= 0.0 or max_h <= 0.0:
            return _error_response("cost", "validation_error", "step_years and max_horizon_years must be positive", as_of=as_of, source=source, confidence=confidence)

        n_steps = int(round(max_h / step))
        grid_rows: list[dict[str, Any]] = []
        breakeven_h: float | None = None
        breakeven_note = f"no crossover found within [0.25, {max_h}] years at step={step}"
        prev_h: float | None = None
        prev_diff: float | None = None

        for i in range(1, n_steps + 1):
            h = round(i * step, 6)
            tcr_a = _class_tcr(cfg_a, h, implicit_annual=0.0)
            tcr_c = _class_tcr(cfg_c, h, implicit_annual=0.0)
            diff = tcr_a - tcr_c
            grid_rows.append(
                {
                    "horizon_years": _clean_float(h, 4),
                    "tcr_a": _clean_float(tcr_a),
                    "tcr_c": _clean_float(tcr_c),
                    "diff_a_minus_c": _clean_float(diff),
                }
            )
            if breakeven_h is None and diff <= 0.0:
                if prev_h is not None and prev_diff is not None and prev_diff > 0.0:
                    # Check if redemption fee jumped between prev_h and h
                    red_a_prev = _lookup_redemption_fee(cfg_a.get("redemption_schedule") or [], int(round(prev_h * 365)))
                    red_a_curr = _lookup_redemption_fee(cfg_a.get("redemption_schedule") or [], int(round(h * 365)))
                    red_c_prev = _lookup_redemption_fee(cfg_c.get("redemption_schedule") or [], int(round(prev_h * 365)))
                    red_c_curr = _lookup_redemption_fee(cfg_c.get("redemption_schedule") or [], int(round(h * 365)))
                    if red_a_prev == red_a_curr and red_c_prev == red_c_curr and (prev_diff - diff) > 0.0:
                        frac = prev_diff / (prev_diff - diff)
                        breakeven_h = prev_h + frac * (h - prev_h)
                        breakeven_note = f"numerical solver (step={step}y) with linear interpolation on continuous segment [{prev_h}, {h}]"
                    else:
                        breakeven_h = h
                        breakeven_note = f"numerical solver (step={step}y); crossover at stepwise redemption boundary h={h}y"
                else:
                    breakeven_h = h
                    breakeven_note = f"numerical solver (step={step}y); TCR_A <= TCR_C from h={h}y"
            prev_h = h
            prev_diff = diff

        # Sensitivity around breakeven
        sensitivity: list[dict[str, Any]] = []
        if breakeven_h is not None:
            for delta in (-step, 0.0, step):
                sh = round(max(step, breakeven_h + delta), 4)
                ta = _class_tcr(cfg_a, sh, implicit_annual=0.0)
                tc = _class_tcr(cfg_c, sh, implicit_annual=0.0)
                sensitivity.append(
                    {
                        "horizon_years": sh,
                        "tcr_a": _clean_float(ta),
                        "tcr_c": _clean_float(tc),
                        "diff_a_minus_c": _clean_float(ta - tc),
                    }
                )

        breakeven_metric = _make_metric(
            _clean_float(breakeven_h, 4) if breakeven_h is not None else "no_crossover_in_range",
            "years",
            f"0..{max_h}y",
            prov(breakeven_note),
            status="ok" if breakeven_h is not None else "no_crossover",
            details={
                "step_years": step,
                "max_horizon_years": max_h,
                "sensitivity": sensitivity,
            },
        )
        tcr_table_out = {
            "single_fund_yearly": tcr_yearly_table,
            "share_class_comparison": [r for r in grid_rows if abs(r["horizon_years"] - round(r["horizon_years"])) < 1e-6 or r["horizon_years"] <= 2.0],
        }

    return {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": "cost",
        "status": "ok",
        "block": "cost_model",
        "as_of": as_of,
        "metrics": {
            "management_fee": _make_metric(_clean_float(mgmt_fee), "ratio_annual", "annual", prov("disclosed annual management fee")),
            "custody_fee": _make_metric(_clean_float(cust_fee), "ratio_annual", "annual", prov("disclosed annual custody fee")),
            "service_fee": _make_metric(_clean_float(serv_fee), "ratio_annual", "annual", prov("disclosed annual sales service fee")),
            "subscription_fee": _make_metric(_clean_float(sub_fee), "ratio", "one_time", prov("front-end subscription fee")),
            "redemption_fee_by_horizon": _make_metric(redemption_by_horizon, "ratio", "1y/3y/5y", prov("stepwise redemption fee lookup by holding days")),
            "hidden_cost": _make_metric(
                _clean_float(implicit_annual),
                "ratio_annual",
                "annual",
                prov(f"estimated annual implicit trading cost = {assumptions['implicit_cost_formula']}", estimated=True),
                details=assumptions,
            ),
            "tcr_1y": _make_metric(tcr_1y_d["total_tcr"], "ratio", "1y", prov("TCR(1y) = subscription + 1*(explicit+implicit) + redemption(1y)", estimated=implicit_annual > 0.0), details=tcr_1y_d),
            "tcr_3y": _make_metric(tcr_3y_d["total_tcr"], "ratio", "3y", prov("TCR(3y) = subscription + 3*(explicit+implicit) + redemption(3y)", estimated=implicit_annual > 0.0), details=tcr_3y_d),
            "tcr_5y": _make_metric(tcr_5y_d["total_tcr"], "ratio", "5y", prov("TCR(5y) = subscription + 5*(explicit+implicit) + redemption(5y)", estimated=implicit_annual > 0.0), details=tcr_5y_d),
            "erosion_ratio": _make_metric(
                _clean_float(primary_erosion),
                "ratio",
                "3y",
                prov("cost erosion ratio = TCR / gross_return over matching horizon", estimated=implicit_annual > 0.0),
                status=primary_erosion_status,
                details=erosion_details,
            ),
            "peer_tcr_median": peer_med_metric,
            "fee_percentile": fee_pct_metric,
            "current_scale": scale_metric,
            "scale_trend": scale_trend_metric,
            "capacity_flag": cap_flag_metric,
            "liquidation_line_flag": liq_flag_metric,
            "qdii_surcharge": _make_metric(_clean_float(qdii_annual), "ratio_annual", "annual", prov("sum of QDII fx_hedge_cost, overseas_custody_fee, other_fee")),
            "assumptions": _make_metric(assumptions, "object", "all", prov("explicit assumption parameters for implicit cost estimation", estimated=True)),
            "breakeven_horizon": breakeven_metric,
            "tcr_by_horizon_table": _make_metric(tcr_table_out, "table", "1y..5y", prov("horizon-by-horizon TCR breakdown", estimated=implicit_annual > 0.0)),
        },
    }


# ---------------------------------------------------------------------------
# Subcommand 3: portfolio
# ---------------------------------------------------------------------------


def compute_portfolio(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return _error_response("portfolio", "validation_error", "empty input payload")

    source = str(payload.get("source") or "quant_engine_input")
    as_of = str(payload.get("as_of") or "")
    confidence = _normalize_confidence(payload.get("confidence"))
    weight_basis = str(payload.get("weight_basis") or "net_asset_value")
    weight_unit = str(payload.get("weight_unit") or "ratio").lower()
    if weight_unit not in {"ratio", "pct"}:
        return _error_response("portfolio", "validation_error", f"invalid weight_unit {weight_unit!r}; use 'ratio' or 'pct'", as_of=as_of, source=source, confidence=confidence)

    holdings = payload.get("holdings")
    if not isinstance(holdings, list) or not holdings:
        return _error_response("portfolio", "validation_error", "holdings must be a non-empty list", as_of=as_of, source=source, confidence=confidence)

    expected_sum = 100.0 if weight_unit == "pct" else 1.0
    tol = 1e-3 if weight_unit == "pct" else 1e-4

    raw_weights: list[float] = []
    for idx, h in enumerate(holdings):
        if not isinstance(h, dict):
            return _error_response("portfolio", "validation_error", f"holdings[{idx}] must be an object", as_of=as_of, source=source, confidence=confidence)
        w = h.get("weight")
        if w is None or isinstance(w, bool) or not isinstance(w, (int, float)) or float(w) < 0.0:
            return _error_response("portfolio", "validation_error", f"invalid weight in holdings[{idx}]", as_of=as_of, source=source, confidence=confidence)
        raw_weights.append(float(w))

    weight_sum_raw = sum(raw_weights)
    if abs(weight_sum_raw - expected_sum) > tol:
        return _error_response(
            "portfolio",
            "weight_sum_error",
            f"portfolio weight_sum={weight_sum_raw:.6f} != {expected_sum:.6f} ({weight_unit}); auto-normalization is prohibited",
            as_of=as_of,
            source=source,
            confidence=confidence,
            extra={
                "weight_sum": _make_metric(
                    _clean_float(weight_sum_raw),
                    weight_unit,
                    "snapshot",
                    _make_provenance(source, as_of, confidence, "strict weight sum check (no auto-normalization)"),
                    status="weight_sum_error",
                )
            },
        )

    # Convert to decimal fractions only AFTER strict validation passed
    scale_div = 100.0 if weight_unit == "pct" else 1.0
    norm_weights = [w / scale_div for w in raw_weights]

    def prov(method: str, *, estimated: bool = False) -> dict[str, Any]:
        return _make_provenance(source, as_of, confidence, method, estimated=estimated)

    # 1. Weighted asset allocation (equity / bond / cash / other)
    asset_totals: dict[str, float] = {"equity": 0.0, "bond": 0.0, "cash": 0.0, "other": 0.0}
    has_asset_mix = False
    report_periods: list[str] = []
    for h, w in zip(holdings, norm_weights):
        am = h.get("asset_mix")
        if isinstance(am, dict):
            has_asset_mix = True
            for k in ("equity", "bond", "cash", "other"):
                asset_totals[k] += w * float(am.get(k, 0.0))
        if h.get("report_period"):
            report_periods.append(str(h["report_period"]))

    asset_alloc_val = {k: _clean_float(v) for k, v in asset_totals.items()} if has_asset_mix else None
    asset_alloc_metric = _make_metric(
        asset_alloc_val,
        "ratio",
        ",".join(sorted(set(report_periods))) or "snapshot",
        prov("weighted sum of latest disclosed equity/bond/cash/other positions (not inferred from fund names)"),
        status="ok" if has_asset_mix else "missing",
    )

    # 2. Max fund weight & fund HHI
    max_fund_w = max(norm_weights)
    fund_hhi = sum(w * w for w in norm_weights)

    # 3. Weighted sectors
    sector_totals: dict[str, float] = {}
    for h, w in zip(holdings, norm_weights):
        sw = h.get("sector_weights")
        if isinstance(sw, dict):
            for sec, sw_val in sw.items():
                sector_totals[str(sec)] = sector_totals.get(str(sec), 0.0) + w * float(sw_val)
    sorted_secs = sorted(sector_totals.items(), key=lambda x: (-x[1], x[0]))
    top_sectors_weighted = [{"sector": s, "weight": _clean_float(v)} for s, v in sorted_secs[:5]]
    sector_hhi = sum(v * v for v in sector_totals.values()) if sector_totals else None

    # 4. Lookthrough stock overlap & hidden concentration
    stock_totals: dict[str, float] = {}
    stock_names: dict[str, str] = {}
    stock_fund_contribs: dict[str, list[dict[str, Any]]] = {}
    for h, w in zip(holdings, norm_weights):
        fcode = str(h.get("fund_code") or h.get("fund_name") or "unknown")
        th = h.get("top_holdings")
        if isinstance(th, list):
            for st in th:
                if not isinstance(st, dict):
                    continue
                scode = str(st.get("stock_code") or st.get("code") or st.get("stock_name") or st.get("name") or "")
                if not scode:
                    continue
                sname = str(st.get("stock_name") or st.get("name") or scode)
                sw_in_fund = float(st.get("weight", 0.0))
                contrib = w * sw_in_fund
                stock_totals[scode] = stock_totals.get(scode, 0.0) + contrib
                stock_names[scode] = sname
                stock_fund_contribs.setdefault(scode, []).append(
                    {
                        "fund_code": fcode,
                        "fund_weight": _clean_float(w),
                        "stock_weight_in_fund": _clean_float(sw_in_fund),
                        "lookthrough_weight": _clean_float(contrib),
                    }
                )

    sorted_stocks = sorted(stock_totals.items(), key=lambda x: (-x[1], x[0]))
    top10_stocks = [
        {
            "stock_code": sc,
            "stock_name": stock_names[sc],
            "lookthrough_weight": _clean_float(wt),
            "held_by_funds": len(stock_fund_contribs[sc]),
        }
        for sc, wt in sorted_stocks[:10]
    ]
    top10_lookthrough_sum = sum(wt for _, wt in sorted_stocks[:10]) if sorted_stocks else None
    lookthrough_stock_hhi = sum(wt * wt for _, wt in sorted_stocks) if sorted_stocks else None

    hidden_overlap = [
        {
            "stock_code": sc,
            "stock_name": stock_names[sc],
            "total_lookthrough_weight": _clean_float(wt),
            "fund_count": len(stock_fund_contribs[sc]),
            "breakdown": stock_fund_contribs[sc],
        }
        for sc, wt in sorted_stocks
        if len(stock_fund_contribs[sc]) >= 2
    ]

    # 5. Weighted style exposure
    style_totals: dict[str, float] = {}
    has_style = False
    for h, w in zip(holdings, norm_weights):
        se = h.get("style_exposure")
        if isinstance(se, dict):
            has_style = True
            for k, v in se.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    style_totals[str(k)] = style_totals.get(str(k), 0.0) + w * float(v)
    style_exposure_val = {k: _clean_float(v) for k, v in sorted(style_totals.items())} if has_style else None

    # 6. Correlation matrix & 5% quantile tail correlation
    tail_q = float(payload.get("tail_quantile", DEFAULT_TAIL_QUANTILE))
    if not (0.0 < tail_q < 0.5):
        return _error_response("portfolio", "validation_error", "tail_quantile must be in (0, 0.5)", as_of=as_of, source=source, confidence=confidence)

    fund_codes: list[str] = []
    fund_ret_maps: list[dict[datetime.date, float]] = []
    for idx, h in enumerate(holdings):
        fcode = str(h.get("fund_code") or f"fund_{idx + 1}")
        raw_ns = h.get("nav_series")
        if raw_ns:
            try:
                parsed_ns = _parse_series(raw_ns, "nav", require_positive=True)
            except ValueError as exc:
                return _error_response("portfolio", "validation_error", f"fund {fcode}: {exc}", as_of=as_of, source=source, confidence=confidence)
            fund_codes.append(fcode)
            fund_ret_maps.append(dict(_period_returns(parsed_ns)))

    corr_matrix: dict[str, dict[str, float | None]] | None = None
    tail_corr_matrix: dict[str, dict[str, float | None]] | None = None
    corr_window = "snapshot"
    sample_size = 0
    tail_sample_size = 0
    corr_status = "missing"
    tail_status = "missing"

    if len(fund_ret_maps) >= 2:
        common_dates = sorted(set.intersection(*(set(m.keys()) for m in fund_ret_maps)))
        sample_size = len(common_dates)
        if sample_size >= 2:
            corr_window = f"{common_dates[0].isoformat()}..{common_dates[-1].isoformat()}"
            series_by_code = {
                fc: [rm[d] for d in common_dates]
                for fc, rm in zip(fund_codes, fund_ret_maps)
            }
            corr_matrix = {}
            for fa in fund_codes:
                corr_matrix[fa] = {}
                for fb in fund_codes:
                    c = 1.0 if fa == fb else _pearson_corr(series_by_code[fa], series_by_code[fb])
                    corr_matrix[fa][fb] = _clean_float(c)
            corr_status = "ok"

            # Tail correlation: dates where portfolio-weighted return is in the bottom tail_q quantile
            # Map active weights to funds that have nav_series
            code_to_w = {
                str(h.get("fund_code") or f"fund_{i + 1}"): w
                for i, (h, w) in enumerate(zip(holdings, norm_weights))
            }
            port_rets = [
                sum(code_to_w.get(fc, 0.0) * series_by_code[fc][t] for fc in fund_codes)
                for t in range(sample_size)
            ]
            tail_count = max(1, int(math.floor(sample_size * tail_q)))
            indexed_pr = sorted(enumerate(port_rets), key=lambda x: x[1])
            cutoff_val = indexed_pr[tail_count - 1][1]
            tail_indices = [i for i, r in enumerate(port_rets) if r <= cutoff_val]
            tail_sample_size = len(tail_indices)
            if tail_sample_size >= 3:
                tail_corr_matrix = {}
                for fa in fund_codes:
                    tail_corr_matrix[fa] = {}
                    xs_tail = [series_by_code[fa][i] for i in tail_indices]
                    for fb in fund_codes:
                        ys_tail = [series_by_code[fb][i] for i in tail_indices]
                        c = 1.0 if fa == fb else _pearson_corr(xs_tail, ys_tail)
                        tail_corr_matrix[fa][fb] = _clean_float(c)
                tail_status = "ok"
            else:
                tail_status = "insufficient_history"
        else:
            corr_status = "insufficient_history"
            tail_status = "insufficient_history"

    return {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": "portfolio",
        "status": "ok",
        "block": "portfolio_view",
        "as_of": as_of,
        "metrics": {
            "weight_sum": _make_metric(_clean_float(weight_sum_raw), weight_unit, "snapshot", prov("strictly validated sum of fund weights")),
            "weight_basis": _make_metric(weight_basis, "text", "snapshot", prov("weight basis declaration")),
            "asset_allocation": asset_alloc_metric,
            "top_sectors_weighted": _make_metric(
                top_sectors_weighted if top_sectors_weighted else None,
                "ratio",
                "snapshot",
                prov("fund-weighted sector exposures"),
                status="ok" if top_sectors_weighted else "missing",
            ),
            "max_fund_weight": _make_metric(_clean_float(max_fund_w), "ratio", "snapshot", prov("maximum single-fund weight in portfolio")),
            "top10_lookthrough_weight": _make_metric(
                _clean_float(top10_lookthrough_sum),
                "ratio",
                "snapshot",
                prov("sum of top-10 lookthrough stock weights = sum(w_fund * w_stock_in_fund)"),
                status="ok" if top10_lookthrough_sum is not None else "missing",
                details={"top10_stocks": top10_stocks},
            ),
            "hhi": _make_metric(
                _clean_float(fund_hhi),
                "hhi",
                "snapshot",
                prov("portfolio HHI = sum(w_fund^2), with lookthrough stock & sector HHI in details"),
                details={
                    "fund_hhi": _clean_float(fund_hhi),
                    "lookthrough_stock_hhi": _clean_float(lookthrough_stock_hhi),
                    "sector_hhi": _clean_float(sector_hhi),
                },
            ),
            "style_exposure": _make_metric(
                style_exposure_val,
                "exposure",
                "snapshot",
                prov("fund-weighted style factor exposures"),
                status="ok" if has_style else "missing",
            ),
            "correlation_matrix": _make_metric(
                corr_matrix,
                "matrix",
                corr_window,
                prov(f"pairwise Pearson correlation of aligned fund period returns (n={sample_size})"),
                status=corr_status,
            ),
            "tail_correlation": _make_metric(
                tail_corr_matrix,
                "matrix",
                corr_window,
                prov(f"pairwise Pearson correlation conditioned on bottom {tail_q * 100:.1f}% portfolio return quantile (n_tail={tail_sample_size})"),
                status=tail_status,
                details={"tail_quantile": tail_q, "tail_sample_size": tail_sample_size},
            ),
            "hidden_concentration": _make_metric(
                hidden_overlap,
                "list",
                "snapshot",
                prov("lookthrough stocks held by >= 2 funds with per-fund contribution breakdown"),
                details={"overlapping_stock_count": len(hidden_overlap)},
            ),
            "window": _make_metric(corr_window, "window", corr_window, prov("aligned NAV return window")),
            "sample_size": _make_metric(sample_size, "count", corr_window, prov("number of aligned return observations")),
        },
    }


# ---------------------------------------------------------------------------
# Subcommand 4: goal_backsolve
# ---------------------------------------------------------------------------


def _fv_at_rate(
    initial_capital: float,
    periodic_contribution: float,
    periods_per_year: int,
    horizon_years: float,
    annual_rate: float,
    midway_withdrawals: list[tuple[float, float]],
) -> float:
    """Future value at end of horizon_years with end-of-period compounding."""
    n_periods = int(round(horizon_years * periods_per_year))
    if annual_rate <= -1.0:
        return -1e30
    r_p = (1.0 + annual_rate) ** (1.0 / float(periods_per_year)) - 1.0
    fv_init = initial_capital * ((1.0 + annual_rate) ** horizon_years)
    if abs(r_p) < 1e-12:
        fv_contrib = periodic_contribution * float(n_periods)
    else:
        fv_contrib = periodic_contribution * (((1.0 + r_p) ** n_periods - 1.0) / r_p)
    fv_withdrawals = sum(
        amt * ((1.0 + annual_rate) ** max(0.0, horizon_years - yr))
        for yr, amt in midway_withdrawals
        if 0.0 <= yr <= horizon_years
    )
    return fv_init + fv_contrib - fv_withdrawals


def compute_goal_backsolve(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return _error_response("goal_backsolve", "validation_error", "empty input payload")

    source = str(payload.get("source") or "quant_engine_input")
    as_of = str(payload.get("as_of") or "")
    confidence = _normalize_confidence(payload.get("confidence"))

    target_amount = payload.get("target_amount")
    horizon_years = payload.get("horizon_years")
    if target_amount is None or horizon_years is None:
        return _error_response("goal_backsolve", "validation_error", "target_amount and horizon_years are required", as_of=as_of, source=source, confidence=confidence)
    target = float(target_amount)
    horizon = float(horizon_years)
    if target <= 0.0 or horizon <= 0.0:
        return _error_response("goal_backsolve", "validation_error", "target_amount and horizon_years must be positive", as_of=as_of, source=source, confidence=confidence)

    initial_capital = float(payload.get("initial_capital", 0.0))
    periodic_contrib = float(payload.get("periodic_contribution", 0.0))
    contrib_freq = str(payload.get("contribution_frequency") or "monthly").lower()
    if contrib_freq not in {"monthly", "annual"}:
        return _error_response("goal_backsolve", "validation_error", "contribution_frequency must be 'monthly' or 'annual'", as_of=as_of, source=source, confidence=confidence)
    ppy = 12 if contrib_freq == "monthly" else 1
    annual_cost = float(payload.get("annual_cost_rate", 0.0))
    max_dd_tol = payload.get("max_drawdown_tolerance")
    assumed_return = payload.get("assumed_annual_return")

    withdrawals: list[tuple[float, float]] = []
    for w in payload.get("midway_withdrawals") or []:
        if isinstance(w, dict) and w.get("year") is not None and w.get("amount") is not None:
            withdrawals.append((float(w["year"]), float(w["amount"])))

    total_principal = initial_capital + periodic_contrib * int(round(horizon * ppy)) - sum(a for _, a in withdrawals)
    if initial_capital <= 0.0 and periodic_contrib <= 0.0:
        return _error_response(
            "goal_backsolve",
            "validation_error",
            "either initial_capital or periodic_contribution must be positive to solve required CAGR",
            as_of=as_of,
            source=source,
            confidence=confidence,
        )

    def prov(method: str, *, estimated: bool = True) -> dict[str, Any]:
        return _make_provenance(source, as_of, confidence, method, estimated=estimated)

    # Solve required net CAGR via bisection on [-0.95, 5.0]
    lo, hi = -0.95, 5.0
    f_lo = _fv_at_rate(initial_capital, periodic_contrib, ppy, horizon, lo, withdrawals) - target
    f_hi = _fv_at_rate(initial_capital, periodic_contrib, ppy, horizon, hi, withdrawals) - target
    req_net_cagr: float | None = None
    cagr_status = "ok"
    if f_lo <= 0.0 <= f_hi:
        for _ in range(120):
            mid = 0.5 * (lo + hi)
            f_mid = _fv_at_rate(initial_capital, periodic_contrib, ppy, horizon, mid, withdrawals) - target
            if abs(f_mid) < 1e-7 or (hi - lo) < 1e-10:
                req_net_cagr = mid
                break
            if f_mid < 0.0:
                lo = mid
            else:
                hi = mid
        if req_net_cagr is None:
            req_net_cagr = 0.5 * (lo + hi)
    else:
        cagr_status = "no_solution_in_range"

    req_gross_cagr = (req_net_cagr + annual_cost) if req_net_cagr is not None else None

    # Cost budget impact: ending wealth loss from annual_cost_rate at req_gross_cagr
    cost_impact_val: float | None = None
    if req_gross_cagr is not None and annual_cost > 0.0:
        fv_gross = _fv_at_rate(initial_capital, periodic_contrib, ppy, horizon, req_gross_cagr, withdrawals)
        cost_impact_val = fv_gross - target

    # Required periodic contribution & projected gap under assumed_annual_return (strictly assumption-driven)
    req_contrib_val: float | None = None
    projected_gap_val: float | None = None
    if assumed_return is not None:
        ar = float(assumed_return)
        net_ar = ar - annual_cost
        fv_current_plan = _fv_at_rate(initial_capital, periodic_contrib, ppy, horizon, net_ar, withdrawals)
        projected_gap_val = target - fv_current_plan
        # Solve required periodic contribution so FV == target
        fv_zero_contrib = _fv_at_rate(initial_capital, 0.0, ppy, horizon, net_ar, withdrawals)
        fv_unit_contrib = _fv_at_rate(0.0, 1.0, ppy, horizon, net_ar, [])
        if fv_unit_contrib > 0.0:
            req_contrib_val = max(0.0, (target - fv_zero_contrib) / fv_unit_contrib)

    # Volatility constraint heuristic from max_drawdown_tolerance (e.g. MDD ≈ 2 * sigma for long horizon -> sigma_cap ≈ MDD / 2)
    vol_cap_val: float | None = None
    if max_dd_tol is not None and float(max_dd_tol) > 0.0:
        vol_cap_val = float(max_dd_tol) / 2.0

    assumptions = {
        "output_mode": "constraints_only",
        "target_amount": _clean_float(target, 2),
        "initial_capital": _clean_float(initial_capital, 2),
        "periodic_contribution": _clean_float(periodic_contrib, 2),
        "contribution_frequency": contrib_freq,
        "horizon_years": _clean_float(horizon, 4),
        "annual_cost_rate": _clean_float(annual_cost),
        "assumed_annual_return": _clean_float(float(assumed_return)) if assumed_return is not None else None,
        "max_drawdown_tolerance": _clean_float(float(max_dd_tol)) if max_dd_tol is not None else None,
        "volatility_heuristic": "implied_annual_vol_ceiling = max_drawdown_tolerance / 2.0 (illustrative constraint only)",
    }

    win = f"{horizon:g}y"
    return {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": "goal_backsolve",
        "status": "ok",
        "output_mode": "constraints_only",
        "as_of": as_of,
        "metrics": {
            "required_net_cagr": _make_metric(
                _clean_float(req_net_cagr),
                "ratio_annual",
                win,
                prov("bisection solver on FV(initial, periodic_contribution, withdrawals, r) = target_amount", estimated=False),
                status=cagr_status,
            ),
            "required_gross_cagr": _make_metric(
                _clean_float(req_gross_cagr),
                "ratio_annual",
                win,
                prov(f"required_net_cagr + annual_cost_rate ({annual_cost})", estimated=annual_cost > 0.0),
                status=cagr_status,
            ),
            "total_principal": _make_metric(
                _clean_float(total_principal, 2),
                "currency",
                win,
                prov("initial_capital + sum(periodic_contributions) - sum(midway_withdrawals)", estimated=False),
            ),
            "required_periodic_contribution": _make_metric(
                _clean_float(req_contrib_val, 2),
                f"currency_per_{contrib_freq}",
                win,
                prov(f"assumption-driven required contribution at assumed_annual_return={assumed_return}, cost={annual_cost}", estimated=True),
                status="ok" if req_contrib_val is not None else "missing",
            ),
            "projected_gap": _make_metric(
                _clean_float(projected_gap_val, 2),
                "currency",
                win,
                prov("target_amount - projected_fv under assumed_annual_return (positive=shortfall, negative=surplus)", estimated=True),
                status="ok" if projected_gap_val is not None else "missing",
            ),
            "cost_budget_impact": _make_metric(
                _clean_float(cost_impact_val, 2),
                "currency",
                win,
                prov(f"compounded ending wealth difference attributable to annual_cost_rate={annual_cost}", estimated=True),
                status="ok" if cost_impact_val is not None else "missing",
            ),
            "volatility_constraint": _make_metric(
                _clean_float(vol_cap_val),
                "ratio_annual",
                win,
                prov("illustrative annualized volatility ceiling = max_drawdown_tolerance / 2.0", estimated=True),
                status="ok" if vol_cap_val is not None else "missing",
            ),
            "assumptions": _make_metric(assumptions, "object", win, prov("all goal_backsolve constraint parameters and assumptions", estimated=True)),
        },
    }


# ---------------------------------------------------------------------------
# Subcommand 5: sip (XIRR & SIP Backtest)
# ---------------------------------------------------------------------------


def _xnpv(rate: float, cashflows: list[tuple[datetime.date, float]]) -> float:
    d0 = cashflows[0][0]
    total = 0.0
    for d, cf in cashflows:
        t = (d - d0).days / 365.0
        total += cf / ((1.0 + rate) ** t)
    return total


def _xnpv_deriv(rate: float, cashflows: list[tuple[datetime.date, float]]) -> float:
    d0 = cashflows[0][0]
    total = 0.0
    for d, cf in cashflows:
        t = (d - d0).days / 365.0
        if t == 0.0:
            continue
        total += -t * cf / ((1.0 + rate) ** (t + 1.0))
    return total


def _solve_xirr(cashflows: list[tuple[datetime.date, float]]) -> tuple[float | None, str]:
    """
    Solve irregular cashflow XIRR using Newton-Raphson with bracketed bisection fallback.
    Handles negative returns down to -99.99% and high positive returns deterministically.
    """
    if len(cashflows) < 2:
        return None, "insufficient_history"
    ordered = sorted(cashflows, key=lambda x: x[0])
    has_pos = any(cf > 0.0 for _, cf in ordered)
    has_neg = any(cf < 0.0 for _, cf in ordered)
    if not (has_pos and has_neg):
        return None, "validation_error"
    if (ordered[-1][0] - ordered[0][0]).days <= 0:
        return None, "zero_denominator"

    # Attempt Newton-Raphson from multiple deterministic starting guesses
    for guess in (0.1, -0.2, 0.0, 0.5, -0.5):
        r = guess
        for _ in range(100):
            if r <= -0.999999:
                break
            try:
                f_val = _xnpv(r, ordered)
                df_val = _xnpv_deriv(r, ordered)
            except (OverflowError, ZeroDivisionError):
                break
            if abs(f_val) < 1e-9:
                return r, "ok"
            if abs(df_val) < 1e-14:
                break
            step = f_val / df_val
            r_next = r - step
            if r_next <= -0.999999 or r_next > 1e5 or math.isnan(r_next) or math.isinf(r_next):
                break
            if abs(r_next - r) < 1e-10 and abs(_xnpv(r_next, ordered)) < 1e-7:
                return r_next, "ok"
            r = r_next

    # Deterministic bracketed bisection fallback over [-0.9999, 100.0]
    grid = [-0.9999, -0.99, -0.95, -0.9, -0.75, -0.5, -0.25, -0.1, 0.0, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 50.0, 100.0]
    bracket: tuple[float, float] | None = None
    prev_r = grid[0]
    prev_f = _xnpv(prev_r, ordered)
    for curr_r in grid[1:]:
        curr_f = _xnpv(curr_r, ordered)
        if abs(curr_f) < 1e-9:
            return curr_r, "ok"
        if (prev_f > 0.0 and curr_f < 0.0) or (prev_f < 0.0 and curr_f > 0.0):
            bracket = (prev_r, curr_r)
            break
        prev_r, prev_f = curr_r, curr_f

    if bracket is None:
        return None, "no_convergence"

    lo, hi = bracket
    f_lo = _xnpv(lo, ordered)
    for _ in range(150):
        mid = 0.5 * (lo + hi)
        f_mid = _xnpv(mid, ordered)
        if abs(f_mid) < 1e-9 or (hi - lo) < 1e-10:
            return mid, "ok"
        if (f_lo > 0.0 and f_mid > 0.0) or (f_lo < 0.0 and f_mid < 0.0):
            lo, f_lo = mid, f_mid
        else:
            hi = mid
    return 0.5 * (lo + hi), "ok"


def compute_sip(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return _error_response("sip", "validation_error", "empty input payload")

    source = str(payload.get("source") or "quant_engine_input")
    confidence = _normalize_confidence(payload.get("confidence"))

    raw_cashflows = payload.get("cashflows")
    raw_contribs = payload.get("contributions")
    raw_nav = payload.get("nav_series")

    cashflows: list[tuple[datetime.date, float]] = []
    total_invested = 0.0
    ending_value = 0.0
    target_exit_stats: dict[str, Any] | None = None

    if raw_cashflows is not None:
        if not isinstance(raw_cashflows, list) or len(raw_cashflows) < 2:
            return _error_response("sip", "validation_error", "cashflows must be a list of at least 2 items", source=source, confidence=confidence)
        try:
            for item in raw_cashflows:
                if not isinstance(item, dict):
                    raise ValueError("each cashflow must be an object")
                d = _parse_date(item.get("date"))
                amt = float(item["amount"])
                if math.isnan(amt) or math.isinf(amt):
                    raise ValueError(f"non-finite cashflow amount at {d.isoformat()}")
                cashflows.append((d, amt))
        except (KeyError, TypeError, ValueError) as exc:
            return _error_response("sip", "validation_error", str(exc), source=source, confidence=confidence)
        cashflows.sort(key=lambda x: x[0])
        total_invested = sum(-cf for _, cf in cashflows if cf < 0.0)
        ending_value = sum(cf for _, cf in cashflows if cf > 0.0)
        as_of = str(payload.get("as_of") or cashflows[-1][0].isoformat())
    elif raw_contribs is not None and raw_nav is not None:
        try:
            nav_series = _parse_series(raw_nav, "nav", require_positive=True)
            if not isinstance(raw_contribs, list) or not raw_contribs:
                raise ValueError("contributions must be a non-empty list")
            contribs: list[tuple[datetime.date, float]] = []
            for item in raw_contribs:
                if not isinstance(item, dict):
                    raise ValueError("each contribution must be an object")
                d = _parse_date(item.get("date"))
                amt = float(item["amount"])
                if amt <= 0.0 or math.isnan(amt) or math.isinf(amt):
                    raise ValueError(f"contribution amount must be positive at {d.isoformat()}")
                contribs.append((d, amt))
            contribs.sort(key=lambda x: x[0])
        except (KeyError, TypeError, ValueError) as exc:
            return _error_response("sip", "validation_error", str(exc), source=source, confidence=confidence)

        nav_map = dict(nav_series)
        nav_dates = [d for d, _ in nav_series]
        shares = 0.0
        for cd, amt in contribs:
            if cd not in nav_map:
                return _error_response(
                    "sip",
                    "validation_error",
                    f"contribution date {cd.isoformat()} not found in nav_series (silent interpolation prohibited)",
                    source=source,
                    confidence=confidence,
                )
            shares += amt / nav_map[cd]
            total_invested += amt
            cashflows.append((cd, -amt))

        end_date = nav_dates[-1]
        end_nav = nav_map[end_date]
        ending_value = shares * end_nav
        cashflows.append((end_date, ending_value))
        as_of = str(payload.get("as_of") or end_date.isoformat())

        # Optional target-return threshold trigger backtest
        target_rate = payload.get("target_return_rate")
        if target_rate is None:
            target_rate = payload.get("take_profit_rate")
        if target_rate is not None:
            tr = float(target_rate)
            contrib_by_date: dict[datetime.date, float] = {}
            for cd, amt in contribs:
                contrib_by_date[cd] = contrib_by_date.get(cd, 0.0) + amt

            cycle_shares = 0.0
            cycle_invested = 0.0
            cycle_cfs: list[tuple[datetime.date, float]] = []
            triggers: list[dict[str, Any]] = []

            for d, nav in nav_series:
                if d in contrib_by_date:
                    amt = contrib_by_date[d]
                    cycle_shares += amt / nav
                    cycle_invested += amt
                    cycle_cfs.append((d, -amt))
                if cycle_invested > 0.0:
                    cur_val = cycle_shares * nav
                    cur_ret = (cur_val / cycle_invested) - 1.0
                    if cur_ret >= tr:
                        closed_cfs = cycle_cfs + [(d, cur_val)]
                        cyc_xirr, _ = _solve_xirr(closed_cfs)
                        triggers.append(
                            {
                                "start_date": cycle_cfs[0][0].isoformat(),
                                "trigger_date": d.isoformat(),
                                "holding_days": (d - cycle_cfs[0][0]).days,
                                "invested": _clean_float(cycle_invested, 2),
                                "realized_value": _clean_float(cur_val, 2),
                                "realized_return": _clean_float(cur_ret),
                                "cycle_xirr": _clean_float(cyc_xirr),
                            }
                        )
                        cycle_shares = 0.0
                        cycle_invested = 0.0
                        cycle_cfs = []

            target_exit_stats = {
                "target_return_rate": _clean_float(tr),
                "trigger_count": len(triggers),
                "triggers": triggers,
                "open_cycle_invested": _clean_float(cycle_invested, 2),
                "open_cycle_ending_value": _clean_float(cycle_shares * end_nav, 2),
            }
    else:
        return _error_response(
            "sip",
            "validation_error",
            "provide either cashflows or both contributions and nav_series",
            source=source,
            confidence=confidence,
        )

    xirr_val, xirr_status = _solve_xirr(cashflows)
    win = f"{cashflows[0][0].isoformat()}..{cashflows[-1][0].isoformat()}"

    def prov(method: str, *, estimated: bool = False) -> dict[str, Any]:
        return _make_provenance(source, as_of, confidence, method, estimated=estimated)

    simple_ret = ((ending_value - total_invested) / total_invested) if total_invested > 0.0 else None
    simple_status = "ok" if simple_ret is not None else "zero_denominator"

    return {
        "engine": "famas_quant_engine",
        "version": ENGINE_VERSION,
        "subcommand": "sip",
        "status": "ok" if xirr_status == "ok" else xirr_status,
        "block": "performance_metrics",
        "as_of": as_of,
        "metrics": {
            "sip_xirr": _make_metric(
                _clean_float(xirr_val),
                "ratio_annual",
                win,
                prov("irregular cashflow XIRR (365d/yr), Newton-Raphson with bracketed bisection fallback"),
                status=xirr_status,
            ),
            "sip_total_invested": _make_metric(
                _clean_float(total_invested, 2),
                "currency",
                win,
                prov("sum of cash outflows (contributions)"),
            ),
            "sip_ending_value": _make_metric(
                _clean_float(ending_value, 2),
                "currency",
                win,
                prov("sum of cash inflows / ending portfolio market value"),
            ),
            "sip_total_profit": _make_metric(
                _clean_float(ending_value - total_invested, 2),
                "currency",
                win,
                prov("sip_ending_value - sip_total_invested"),
            ),
            "sip_simple_return": _make_metric(
                _clean_float(simple_ret),
                "ratio",
                win,
                prov("(sip_ending_value - sip_total_invested) / sip_total_invested"),
                status=simple_status,
            ),
            "sip_target_return_backtest": _make_metric(
                target_exit_stats,
                "object",
                win,
                prov("historical target-return threshold trigger backtest on SIP schedule"),
                status="ok" if target_exit_stats is not None else "missing",
            ),
        },
    }


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

DISPATCH = {
    "performance": compute_performance,
    "cost": compute_cost,
    "portfolio": compute_portfolio,
    "goal_backsolve": compute_goal_backsolve,
    "sip": compute_sip,
}


def _read_json_input(input_path: str | None) -> Any:
    if input_path and input_path != "-":
        with open(input_path, encoding="utf-8") as f:
            raw = f.read()
    else:
        raw = sys.stdin.read()
    if not raw.strip():
        raise ValueError("empty JSON input")
    return json.loads(raw)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quant_engine.py",
        description="FAMAS v2.0 零依赖纯 Python 量化计算引擎 CLI（只读计算，无网络、不落盘）",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    for name in SUBCOMMANDS:
        sp = subparsers.add_parser(name, help=f"执行 {name} 确定性量化计算")
        sp.add_argument(
            "--input",
            "-i",
            default=None,
            help="输入 JSON 文件路径（省略或传 '-' 时从 stdin 读取）",
        )

    args = parser.parse_args(argv)
    sub = args.subcommand
    try:
        payload = _read_json_input(args.input)
    except Exception as exc:  # noqa: BLE001
        err_obj = _error_response(sub, "validation_error", f"failed to parse JSON input: {exc}")
        print(json.dumps(err_obj, ensure_ascii=False, indent=2, sort_keys=True))
        return 2

    result = DISPATCH[sub](payload)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if result.get("status") in {"validation_error", "weight_sum_error"}:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
