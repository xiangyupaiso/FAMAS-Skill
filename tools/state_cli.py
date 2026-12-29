#!/usr/bin/env python3
"""
FAMAS v2.0 本地状态与三值告警 CLI（纯 Python 标准库，零第三方依赖）

默认状态目录位于仓库外的 ~/.famas/，可通过环境变量 FAMAS_STATE_DIR 或 --state-dir 覆盖：
  - <state_dir>/state.sqlite        自选清单、基线快照、三值告警周期去重与历史
  - <state_dir>/decision_log.jsonl  防篡改只追加 SHA-256 哈希链决策日志

子命令：
  watchlist add / remove / list
  snapshot  save / get / diff
  alert     evaluate / history
  decision  append / list / query / verify / diff

合规与边界：
  - 不持有后台定时器或守护进程（遵守 triggers/rules.yaml skill_does_not_hold_timers: true）
  - 所有状态默认存储在仓库外，不写入 Git 跟踪路径
  - 告警只描述事实与触发条件，不含交易建议；决策日志强制校验授权标志与禁止项
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# ---------- 供 tools/validate.py 一致性校验导出的契约常量 ----------
RULE_IDS: tuple[str, ...] = (
    "manager_change",
    "scale_change",
    "style_drift",
    "performance_lag",
    "fee_change",
    "announcement_risk",
)

RULE_PRIORITIES: dict[str, str] = {
    "manager_change": "high",
    "scale_change": "high",
    "style_drift": "medium",
    "performance_lag": "high",
    "fee_change": "medium",
    "announcement_risk": "high",
}

RULE_FIELDS: dict[str, tuple[str, ...]] = {
    "manager_change": ("manager_roster", "fund_announcements"),
    "scale_change": ("scale_history",),
    "style_drift": ("holdings", "fund_nav_history"),
    "performance_lag": ("fund_nav_history", "index_quotes"),
    "fee_change": ("fee_schedule", "fund_announcements"),
    "announcement_risk": ("fund_announcements",),
}

OVERRIDABLE_PARAMS: tuple[str, ...] = (
    "scale_change.threshold",
    "style_drift.sigma",
    "performance_lag.quarters",
    "performance_lag.threshold",
    "check_interval",
)

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "scale_change.threshold": 0.30,
    "style_drift.sigma": 1.0,
    "performance_lag.quarters": 2,
    "performance_lag.threshold": 0.05,
    "check_interval": "daily",
}

SCALE_CAPACITY_THRESHOLD_YI = 100.0
SCALE_LIQUIDATION_THRESHOLD_YI = 2.0
PEER_RANK_BOTTOM_THRESHOLD = 0.50

THREE_VALUED_STATES: tuple[str, ...] = ("triggered", "not_triggered", "unknown")

ALERT_BLOCK_FIELDS: tuple[str, ...] = (
    "alert_id",
    "fund_code",
    "fund_name",
    "alert_type",
    "priority",
    "trigger_condition",
    "observed_value",
    "baseline_value",
    "details",
    "detected_at",
    "suggested_watch",
)

DECISION_REQUIRED_FIELDS: tuple[str, ...] = (
    "log_id",
    "workflow_id",
    "as_of",
    "hypothesis",
    "conclusion",
    "invalidation_conditions",
    "review_due",
)

VALID_CONFIDENCE = {"L1", "L2", "L3"}
VALID_LENSES = {"retail", "fund_manager", "fof", "risk", "advisor"}
VALID_CONFIDENCE_CAPS = {"strong", "moderate", "weak", "invalid"}
VALID_ERROR_LAYERS = {"none", "data", "caliber", "framework", "mixed"}

GENESIS_HASH = "0" * 64

FORBIDDEN_DECISION_KEYS = {
    "trade_signal",
    "trading_signal",
    "target_price",
    "return_forecast",
    "expected_return_target",
    "user_pii",
    "id_card",
    "phone",
    "mobile",
    "email",
    "raw_report_text",
    "full_report",
    "report_full_text",
    "api_key",
    "access_token",
    "secret",
    "password",
    "credentials",
    "数据源凭据",
    "用户身份信息",
    "原始研报全文",
    "交易信号",
    "目标价",
    "收益预测",
}

FORBIDDEN_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("收益预测", re.compile(r"(?:预计|预期|预测)(?:收益|涨幅|上涨|回报)\s*\d+\s*%|年化收益可达\s*\d+%", re.I)),
    ("目标价", re.compile(r"目标(?:价|净值)\s*[:：]?\s*\d+(?:\.\d+)?", re.I)),
    ("数据源凭据", re.compile(r"(?:Bearer\s+[A-Za-z0-9._\-]{16,}|sk-[A-Za-z0-9]{16,}|FAMAS_[A-Z0-9_]+_TOKEN\s*=\s*\S+)", re.I)),
    ("用户身份信息(身份证号)", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    ("用户身份信息(手机号)", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("用户身份信息(邮箱)", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
)

RISK_ANNOUNCEMENT_CATEGORIES = {
    "large_redemption",
    "liquidation_risk",
    "corporate_action",
    "suspension",
    "purchase_limit",
    "dividend",
    "split",
}

RISK_ANNOUNCEMENT_KEYWORDS = (
    "大额赎回",
    "清盘",
    "终止基金合同",
    "暂停申购",
    "暂停大额申购",
    "限购",
    "分红",
    "收益分配",
    "份额拆分",
    "份额折算",
)

FALLBACK_FORBIDDEN_WORDS = (
    "买入", "卖出", "加仓", "减仓", "清仓", "建仓", "抄底", "止盈", "止损",
    "建议买", "建议卖", "可以入手", "值得入手", "赶紧", "抓紧配置", "建议配置",
    "推荐", "强烈推荐", "优先关注", "首选", "必买", "闭眼买", "目标价",
    "看涨到", "预计涨", "保本", "稳赚", "无风险收益",
)

MAX_DECISION_FIELD_LENGTH = 4000


class CLIError(Exception):
    """可控的命令行错误，统一输出结构化 JSON 并返回非零退出码。"""

    def __init__(self, message: str, *, code: str = "error", details: Any = None, exit_code: int = 1):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details
        self.exit_code = exit_code


# ---------- 公共工具函数 ----------

def load_forbidden_words() -> list[str]:
    p = ROOT / "policies" / "forbidden-words.txt"
    if p.exists():
        return [
            line.strip()
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    return list(FALLBACK_FORBIDDEN_WORDS)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now_iso(now_override: str | None = None) -> str:
    if now_override:
        parsed = parse_iso_datetime(now_override)
        if parsed is None:
            raise CLIError(f"无法解析时间戳: {now_override}", code="invalid_timestamp")
        return parsed.isoformat()
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def parse_iso_datetime(raw: str) -> dt.datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        try:
            d = dt.date.fromisoformat(s)
            return dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc)
        except ValueError:
            return None


def parse_as_of_date(as_of: Any) -> dt.date | None:
    if not isinstance(as_of, str) or not as_of.strip():
        return None
    s = as_of.strip()
    m_date = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m_date:
        try:
            return dt.date(int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3)))
        except ValueError:
            return None
    m_q = re.fullmatch(r"(\d{4})Q([1-4])", s, re.I)
    if m_q:
        year, q = int(m_q.group(1)), int(m_q.group(2))
        quarter_end = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}[q]
        return dt.date(year, quarter_end[0], quarter_end[1])
    m_h = re.fullmatch(r"(\d{4})H([12])", s, re.I)
    if m_h:
        year, h = int(m_h.group(1)), int(m_h.group(2))
        return dt.date(year, 6, 30) if h == 1 else dt.date(year, 12, 31)
    return None


def resolve_state_dir(cli_state_dir: str | None = None) -> Path:
    raw = cli_state_dir or os.environ.get("FAMAS_STATE_DIR") or str(Path.home() / ".famas")
    state_dir = Path(raw).expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir


def load_json_input(data_str: str | None, input_path: str | None) -> dict[str, Any]:
    if data_str and input_path:
        raise CLIError("不能同时指定 --data 与 --input", code="invalid_arguments")
    raw_text: str
    if data_str is not None:
        raw_text = data_str
    elif input_path is not None:
        if input_path == "-":
            raw_text = sys.stdin.read()
        else:
            p = Path(input_path)
            if not p.exists():
                raise CLIError(f"输入文件不存在: {input_path}", code="file_not_found")
            raw_text = p.read_text(encoding="utf-8")
    else:
        raise CLIError("必须通过 --data 或 --input 提供 JSON 数据", code="missing_input")
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CLIError(f"JSON 解析失败: {exc}", code="invalid_json") from exc
    if not isinstance(parsed, dict):
        raise CLIError("输入 JSON 顶层必须是对象", code="invalid_json_type")
    return parsed


def validate_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(overrides, dict):
        raise CLIError("rule_overrides 必须是 JSON 对象", code="invalid_overrides")
    invalid = sorted(set(overrides.keys()) - set(OVERRIDABLE_PARAMS))
    if invalid:
        raise CLIError(
            f"包含不可覆盖的规则参数: {invalid}",
            code="invalid_override_key",
            details={"allowed": list(OVERRIDABLE_PARAMS)},
        )
    cleaned: dict[str, Any] = {}
    for k, v in overrides.items():
        if k in {"scale_change.threshold", "style_drift.sigma", "performance_lag.threshold"}:
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                raise CLIError(f"参数 {k} 必须为正数", code="invalid_override_value")
            cleaned[k] = float(v)
        elif k == "performance_lag.quarters":
            if not isinstance(v, int) or isinstance(v, bool) or v < 1:
                raise CLIError(f"参数 {k} 必须为正整数", code="invalid_override_value")
            cleaned[k] = int(v)
        elif k == "check_interval":
            if not isinstance(v, str) or not v.strip():
                raise CLIError("参数 check_interval 必须为非空字符串", code="invalid_override_value")
            cleaned[k] = v.strip()
    return cleaned


def validate_provenance(prov: Any, *, field_label: str = "provenance") -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if not isinstance(prov, dict):
        return False, [f"{field_label}: missing_or_not_object"]
    source = prov.get("source")
    as_of = prov.get("as_of")
    confidence = prov.get("confidence")
    if not isinstance(source, str) or not source.strip():
        reasons.append(f"{field_label}.source: missing")
    if not isinstance(as_of, str) or parse_as_of_date(as_of) is None:
        reasons.append(f"{field_label}.as_of: invalid_or_missing")
    if confidence not in VALID_CONFIDENCE:
        reasons.append(f"{field_label}.confidence: must_be_L1_L2_or_L3")
    return len(reasons) == 0, reasons


# ---------- SQLite 数据库初始化 ----------

def get_db(state_dir: Path) -> sqlite3.Connection:
    db_path = state_dir / "state.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS watchlist (
            fund_code TEXT PRIMARY KEY,
            fund_name TEXT NOT NULL DEFAULT '',
            rule_overrides_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            fund_code TEXT NOT NULL,
            as_of TEXT NOT NULL,
            provenance_json TEXT NOT NULL,
            data_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_snapshots_fund_time
            ON snapshots(fund_code, snapshot_id DESC);

        CREATE TABLE IF NOT EXISTS alert_cycles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fund_code TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            trigger_fingerprint TEXT NOT NULL,
            alert_id TEXT NOT NULL,
            priority TEXT NOT NULL,
            first_triggered_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            cooldown_until TEXT NOT NULL,
            hit_count INTEGER NOT NULL DEFAULT 1,
            active INTEGER NOT NULL DEFAULT 1,
            resolved_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_alert_cycles_active
            ON alert_cycles(fund_code, rule_id, active);

        CREATE TABLE IF NOT EXISTS alert_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id TEXT,
            fund_code TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            status TEXT NOT NULL,
            priority TEXT NOT NULL,
            trigger_fingerprint TEXT,
            suppressed INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL,
            evaluated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_alert_history_fund
            ON alert_history(fund_code, evaluated_at DESC);
        """
    )
    conn.commit()
    return conn


# ---------- Watchlist 操作 ----------

def cmd_watchlist_add(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    if not fund_code:
        raise CLIError("fund_code 不能为空", code="invalid_fund_code")
    overrides: dict[str, Any] = {}
    if args.overrides:
        try:
            raw_ov = json.loads(args.overrides)
        except json.JSONDecodeError as exc:
            raise CLIError(f"--overrides JSON 解析失败: {exc}", code="invalid_json") from exc
        overrides = validate_overrides(raw_ov)
    now = utc_now_iso()
    existing = conn.execute(
        "SELECT fund_code, fund_name, rule_overrides_json, created_at FROM watchlist WHERE fund_code = ?",
        (fund_code,),
    ).fetchone()
    if existing:
        merged_overrides = json.loads(existing["rule_overrides_json"])
        merged_overrides.update(overrides)
        fund_name = args.fund_name if args.fund_name is not None else existing["fund_name"]
        conn.execute(
            "UPDATE watchlist SET fund_name = ?, rule_overrides_json = ?, updated_at = ? WHERE fund_code = ?",
            (fund_name, canonical_json(merged_overrides), now, fund_code),
        )
        conn.commit()
        return {
            "action": "updated",
            "fund_code": fund_code,
            "fund_name": fund_name,
            "rule_overrides": merged_overrides,
            "updated_at": now,
        }
    fund_name = args.fund_name or ""
    conn.execute(
        "INSERT INTO watchlist(fund_code, fund_name, rule_overrides_json, created_at, updated_at) VALUES(?, ?, ?, ?, ?)",
        (fund_code, fund_name, canonical_json(overrides), now, now),
    )
    conn.commit()
    return {
        "action": "added",
        "fund_code": fund_code,
        "fund_name": fund_name,
        "rule_overrides": overrides,
        "created_at": now,
    }


def cmd_watchlist_remove(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    cur = conn.execute("DELETE FROM watchlist WHERE fund_code = ?", (fund_code,))
    conn.commit()
    return {
        "action": "removed" if cur.rowcount else "not_found",
        "fund_code": fund_code,
        "removed": cur.rowcount > 0,
    }


def cmd_watchlist_list(conn: sqlite3.Connection, _args: argparse.Namespace) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT fund_code, fund_name, rule_overrides_json, created_at, updated_at FROM watchlist ORDER BY fund_code"
    ).fetchall()
    items = [
        {
            "fund_code": r["fund_code"],
            "fund_name": r["fund_name"],
            "rule_overrides": json.loads(r["rule_overrides_json"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    return {"count": len(items), "watchlist": items, "fund_codes": [i["fund_code"] for i in items]}


# ---------- Snapshot 操作 ----------

def _save_snapshot_record(
    conn: sqlite3.Connection,
    fund_code: str,
    payload: dict[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    prov = payload.get("provenance")
    ok, reasons = validate_provenance(prov)
    if not ok:
        raise CLIError("快照缺少合法 provenance", code="invalid_provenance", details=reasons)
    data = payload.get("data")
    if data is None:
        # 允许直接把字段放在顶层（除去 provenance / fund_code / fund_name）
        data = {k: v for k, v in payload.items() if k not in {"provenance", "fund_code"}}
    if not isinstance(data, dict):
        raise CLIError("快照 data 必须是 JSON 对象", code="invalid_snapshot_data")
    as_of = prov["as_of"]
    created_at = now or utc_now_iso()
    cur = conn.execute(
        "INSERT INTO snapshots(fund_code, as_of, provenance_json, data_json, created_at) VALUES(?, ?, ?, ?, ?)",
        (fund_code, as_of, canonical_json(prov), canonical_json(data), created_at),
    )
    conn.commit()
    return {
        "snapshot_id": cur.lastrowid,
        "fund_code": fund_code,
        "as_of": as_of,
        "provenance": prov,
        "data": data,
        "created_at": created_at,
    }


def _row_to_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "snapshot_id": row["snapshot_id"],
        "fund_code": row["fund_code"],
        "as_of": row["as_of"],
        "provenance": json.loads(row["provenance_json"]),
        "data": json.loads(row["data_json"]),
        "created_at": row["created_at"],
    }


def cmd_snapshot_save(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    if not fund_code:
        raise CLIError("fund_code 不能为空", code="invalid_fund_code")
    payload = load_json_input(args.data, args.input)
    rec = _save_snapshot_record(conn, fund_code, payload)
    return {"action": "saved", **rec}


def cmd_snapshot_get(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    if args.snapshot_id is not None:
        row = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? AND snapshot_id = ?",
            (fund_code, args.snapshot_id),
        ).fetchone()
        if not row:
            raise CLIError(f"未找到快照: fund_code={fund_code}, snapshot_id={args.snapshot_id}", code="not_found")
        return {"found": True, "snapshot": _row_to_snapshot(row)}

    if args.as_of:
        row = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? AND as_of = ? ORDER BY snapshot_id DESC LIMIT 1",
            (fund_code, args.as_of),
        ).fetchone()
        if not row:
            return {"found": False, "fund_code": fund_code, "as_of": args.as_of, "snapshot": None}
        return {"found": True, "snapshot": _row_to_snapshot(row)}

    if args.history:
        rows = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? ORDER BY snapshot_id DESC LIMIT ?",
            (fund_code, args.limit),
        ).fetchall()
        return {"fund_code": fund_code, "count": len(rows), "snapshots": [_row_to_snapshot(r) for r in rows]}

    row = conn.execute(
        "SELECT * FROM snapshots WHERE fund_code = ? ORDER BY snapshot_id DESC LIMIT 1",
        (fund_code,),
    ).fetchone()
    if not row:
        return {"found": False, "fund_code": fund_code, "snapshot": None}
    return {"found": True, "snapshot": _row_to_snapshot(row)}


def _diff_dicts(base: dict[str, Any], curr: dict[str, Any]) -> dict[str, Any]:
    added: dict[str, Any] = {}
    removed: dict[str, Any] = {}
    modified: dict[str, dict[str, Any]] = {}
    all_keys = sorted(set(base.keys()) | set(curr.keys()))
    for k in all_keys:
        if k not in base:
            added[k] = curr[k]
        elif k not in curr:
            removed[k] = base[k]
        elif base[k] != curr[k]:
            modified[k] = {"baseline": base[k], "current": curr[k]}
    return {"added": added, "removed": removed, "modified": modified}


def cmd_snapshot_diff(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    if args.from_id is not None and args.to_id is not None:
        r_from = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? AND snapshot_id = ?",
            (fund_code, args.from_id),
        ).fetchone()
        r_to = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? AND snapshot_id = ?",
            (fund_code, args.to_id),
        ).fetchone()
        if not r_from or not r_to:
            raise CLIError("指定的快照 ID 不存在", code="not_found")
        base_snap, curr_snap = _row_to_snapshot(r_from), _row_to_snapshot(r_to)
    else:
        rows = conn.execute(
            "SELECT * FROM snapshots WHERE fund_code = ? ORDER BY snapshot_id DESC LIMIT 2",
            (fund_code,),
        ).fetchall()
        if len(rows) < 2:
            raise CLIError(f"基金 {fund_code} 快照不足两条，无法对比", code="insufficient_snapshots")
        curr_snap, base_snap = _row_to_snapshot(rows[0]), _row_to_snapshot(rows[1])

    changes = _diff_dicts(base_snap["data"], curr_snap["data"])
    has_changes = bool(changes["added"] or changes["removed"] or changes["modified"])
    return {
        "fund_code": fund_code,
        "has_changes": has_changes,
        "baseline": {
            "snapshot_id": base_snap["snapshot_id"],
            "as_of": base_snap["as_of"],
            "provenance": base_snap["provenance"],
        },
        "current": {
            "snapshot_id": curr_snap["snapshot_id"],
            "as_of": curr_snap["as_of"],
            "provenance": curr_snap["provenance"],
        },
        "changes": changes,
    }


# ---------- 三值告警评估与去重冷却 ----------

def _get_field_provenance(
    payload: dict[str, Any],
    field_candidates: tuple[str, ...],
) -> dict[str, Any] | None:
    fp = payload.get("field_provenance")
    if isinstance(fp, dict):
        for name in field_candidates:
            if isinstance(fp.get(name), dict):
                return fp[name]
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    for name in field_candidates:
        val = data.get(name)
        if isinstance(val, dict) and isinstance(val.get("provenance"), dict):
            return val["provenance"]
    top_prov = payload.get("provenance")
    return top_prov if isinstance(top_prov, dict) else None


def _unwrap_value(data: dict[str, Any], key: str) -> Any:
    val = data.get(key)
    if isinstance(val, dict) and "value" in val and "provenance" in val:
        return val["value"]
    return val


def _has_source_conflict(
    source_conflicts: list[Any],
    rule_fields: tuple[str, ...],
    extra_keys: tuple[str, ...] = (),
) -> bool:
    watch_keys = set(rule_fields) | set(extra_keys)
    for item in source_conflicts:
        if isinstance(item, str) and item in watch_keys:
            return True
        if isinstance(item, dict):
            f = item.get("field") or item.get("semantic_field")
            if f in watch_keys:
                return True
    return False


def _check_freshness_and_provenance(
    prov: dict[str, Any] | None,
    *,
    eval_date: dt.date,
    max_age_days: int,
    label: str,
) -> tuple[bool, list[str], list[str]]:
    """返回 (ok, unknown_reasons, missing_fields)."""
    ok, prov_reasons = validate_provenance(prov, field_label=label)
    if not ok:
        return False, ["invalid_provenance", *prov_reasons], [label]
    assert prov is not None
    as_of_date = parse_as_of_date(prov["as_of"])
    if as_of_date is None:
        return False, ["invalid_provenance"], [label]
    age_days = (eval_date - as_of_date).days
    if age_days > max_age_days:
        return False, [f"stale_data: {label} as_of={prov['as_of']} age={age_days}d > {max_age_days}d"], [label]
    return True, [], []


def _metric_obj(value: Any, provenance: dict[str, Any] | None) -> dict[str, Any]:
    return {"value": value, "provenance": provenance}


def _evaluate_rule(
    rule_id: str,
    *,
    fund_code: str,
    fund_name: str,
    current_payload: dict[str, Any],
    baseline_snapshot: dict[str, Any] | None,
    thresholds: dict[str, Any],
    eval_date: dt.date,
    max_age_days: int,
    source_conflicts: list[Any],
) -> dict[str, Any]:
    curr_data = current_payload.get("data") if isinstance(current_payload.get("data"), dict) else current_payload
    base_data = baseline_snapshot["data"] if baseline_snapshot else None
    base_prov = baseline_snapshot["provenance"] if baseline_snapshot else None
    rule_fields = RULE_FIELDS[rule_id]
    priority = RULE_PRIORITIES[rule_id]

    curr_prov = _get_field_provenance(current_payload, rule_fields)

    def make_unknown(missing: list[str], reasons: list[str]) -> dict[str, Any]:
        return {
            "rule_id": rule_id,
            "priority": priority,
            "status": "unknown",
            "missing_fields": sorted(set(missing)),
            "unknown_reasons": reasons,
            "trigger_fingerprint": None,
            "alert_payload": None,
        }

    def make_not_triggered() -> dict[str, Any]:
        return {
            "rule_id": rule_id,
            "priority": priority,
            "status": "not_triggered",
            "missing_fields": [],
            "unknown_reasons": [],
            "trigger_fingerprint": None,
            "alert_payload": None,
        }

    def make_triggered(
        *,
        trigger_condition: str,
        observed_value: Any,
        baseline_value: Any,
        details: str,
        suggested_watch: str,
        fingerprint_payload: Any,
    ) -> dict[str, Any]:
        fp = sha256_hex(canonical_json({"rule_id": rule_id, "fund_code": fund_code, "fp": fingerprint_payload}))[:24]
        return {
            "rule_id": rule_id,
            "priority": priority,
            "status": "triggered",
            "missing_fields": [],
            "unknown_reasons": [],
            "trigger_fingerprint": fp,
            "alert_payload": {
                "fund_code": fund_code,
                "fund_name": fund_name,
                "alert_type": rule_id,
                "priority": priority,
                "trigger_condition": trigger_condition,
                "observed_value": _metric_obj(observed_value, curr_prov),
                "baseline_value": _metric_obj(baseline_value, base_prov) if baseline_value is not None else None,
                "details": details,
                "suggested_watch": suggested_watch,
            },
        }

    # 1. 多源冲突检查
    extra_keys_map: dict[str, tuple[str, ...]] = {
        "manager_change": ("managers", "manager_roster"),
        "scale_change": ("current_scale", "scale", "scale_yi"),
        "style_drift": ("style_drift_distance", "style_drift_sigma", "style_center", "style_std"),
        "performance_lag": ("quarterly_excess_returns", "peer_rank_percentile"),
        "fee_change": ("fee_schedule", "management_fee", "custody_fee", "service_fee"),
        "announcement_risk": ("fund_announcements", "announcements"),
    }
    if _has_source_conflict(source_conflicts, rule_fields, extra_keys_map.get(rule_id, ())):
        return make_unknown(list(rule_fields), ["source_conflict"])

    # 2. 当期 provenance 与时效性检查
    ok_prov, prov_reasons, prov_missing = _check_freshness_and_provenance(
        curr_prov,
        eval_date=eval_date,
        max_age_days=max_age_days,
        label=rule_fields[0],
    )
    if not ok_prov:
        return make_unknown(prov_missing, prov_reasons)

    # 3. 逐规则三值评估
    if rule_id == "manager_change":
        curr_roster = _unwrap_value(curr_data, "manager_roster")
        if curr_roster is None:
            curr_roster = _unwrap_value(curr_data, "managers")
        if not isinstance(curr_roster, list) or not curr_roster:
            return make_unknown(["manager_roster"], ["missing_field"])
        if base_data is None:
            return make_unknown(["baseline.manager_roster"], ["missing_baseline"])
        base_roster = _unwrap_value(base_data, "manager_roster")
        if base_roster is None:
            base_roster = _unwrap_value(base_data, "managers")
        if not isinstance(base_roster, list) or not base_roster:
            return make_unknown(["baseline.manager_roster"], ["missing_baseline_field"])

        curr_set = sorted({str(m).strip() for m in curr_roster if str(m).strip()})
        base_set = sorted({str(m).strip() for m in base_roster if str(m).strip()})
        added = sorted(set(curr_set) - set(base_set))
        removed = sorted(set(base_set) - set(curr_set))
        co_before = len(base_set) > 1
        co_after = len(curr_set) > 1
        co_changed = co_before != co_after

        if added or removed or co_changed:
            conds = []
            if added or removed:
                conds.append("在任经理名单较上期发生增删")
            if co_changed:
                conds.append("共管关系建立或解除")
            ann_date = curr_prov.get("release_date") or curr_prov.get("as_of")
            details = (
                f"在任经理名单由 {base_set} 变更为 {curr_set}"
                f"（新增: {added or '无'}，离任: {removed or '无'}；"
                f"公告/截点: {ann_date}，来源: {curr_prov['source']}）"
            )
            return make_triggered(
                trigger_condition="；".join(conds),
                observed_value=curr_set,
                baseline_value=base_set,
                details=details,
                suggested_watch="持续观测新任基金经理历史管理风格、后续季报持仓变动及团队稳定性指标",
                fingerprint_payload={"base": base_set, "curr": curr_set},
            )
        return make_not_triggered()

    if rule_id == "scale_change":
        curr_scale = _unwrap_value(curr_data, "scale_yi")
        if curr_scale is None:
            curr_scale = _unwrap_value(curr_data, "current_scale")
        if curr_scale is None:
            curr_scale = _unwrap_value(curr_data, "scale_history")
            if isinstance(curr_scale, list) and curr_scale:
                curr_scale = curr_scale[-1]
        if not isinstance(curr_scale, (int, float)) or isinstance(curr_scale, bool) or curr_scale < 0:
            return make_unknown(["scale_history"], ["missing_field"])
        if base_data is None:
            return make_unknown(["baseline.scale_history"], ["missing_baseline"])
        base_scale = _unwrap_value(base_data, "scale_yi")
        if base_scale is None:
            base_scale = _unwrap_value(base_data, "current_scale")
        if base_scale is None:
            base_scale = _unwrap_value(base_data, "scale_history")
            if isinstance(base_scale, list) and base_scale:
                base_scale = base_scale[-1]
        if not isinstance(base_scale, (int, float)) or isinstance(base_scale, bool) or base_scale <= 0:
            return make_unknown(["baseline.scale_history"], ["missing_baseline_field"])

        threshold = float(thresholds["scale_change.threshold"])
        change_ratio = (float(curr_scale) - float(base_scale)) / float(base_scale)
        triggered_conds: list[str] = []
        fp_flags: list[str] = []
        if abs(change_ratio) >= threshold:
            triggered_conds.append(f"单季度规模变化绝对值 >= {threshold * 100:.1f}%")
            fp_flags.append(f"ratio_{'up' if change_ratio > 0 else 'down'}")
        if float(curr_scale) >= SCALE_CAPACITY_THRESHOLD_YI:
            triggered_conds.append(f"规模突破策略容量阈值 {SCALE_CAPACITY_THRESHOLD_YI:.0f} 亿")
            fp_flags.append("above_capacity")
        if float(curr_scale) <= SCALE_LIQUIDATION_THRESHOLD_YI:
            triggered_conds.append(f"规模跌破清盘线阈值 {SCALE_LIQUIDATION_THRESHOLD_YI:.0f} 亿")
            fp_flags.append("below_liquidation")

        if triggered_conds:
            details = (
                f"上期规模 {base_scale:.2f} 亿元，本期规模 {curr_scale:.2f} 亿元，"
                f"变动比例 {change_ratio * 100:+.2f}%，触发条件：{'；'.join(triggered_conds)}"
            )
            return make_triggered(
                trigger_condition="；".join(triggered_conds),
                observed_value=round(float(curr_scale), 4),
                baseline_value=round(float(base_scale), 4),
                details=details,
                suggested_watch="持续观测季度申赎净流量、前十大持仓流动性与策略容量匹配度指标",
                fingerprint_payload={"flags": sorted(fp_flags), "base": round(float(base_scale), 2), "curr": round(float(curr_scale), 2)},
            )
        return make_not_triggered()

    if rule_id == "style_drift":
        drift_dist = _unwrap_value(curr_data, "style_drift_distance")
        center = _unwrap_value(curr_data, "style_center")
        std = _unwrap_value(curr_data, "style_std")
        method = _unwrap_value(curr_data, "style_method") or "holdings_based"
        if drift_dist is None or center is None or std is None:
            missing = [
                f
                for f, v in (
                    ("style_drift_distance", drift_dist),
                    ("style_center", center),
                    ("style_std", std),
                )
                if v is None
            ]
            return make_unknown(missing, ["missing_field"])
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (drift_dist, center, std)) or float(std) <= 0:
            return make_unknown(["style_std"], ["invalid_field_value"])

        sigma_threshold = float(thresholds["style_drift.sigma"])
        z_score = abs(float(drift_dist) - float(center)) / float(std)
        base_dist = _unwrap_value(base_data, "style_drift_distance") if base_data else None
        delta_z = (
            (float(drift_dist) - float(base_dist)) / float(std)
            if isinstance(base_dist, (int, float)) and not isinstance(base_dist, bool)
            else None
        )

        triggered_conds = []
        fp_flags = []
        if z_score >= sigma_threshold:
            triggered_conds.append(f"风格偏离历史中枢 >= {sigma_threshold:.2f} 个标准差")
            fp_flags.append("center_deviation")
        if delta_z is not None and delta_z >= sigma_threshold:
            triggered_conds.append("季度风格漂移距离较上期显著增大")
            fp_flags.append("qoq_increase")

        if triggered_conds:
            details = (
                f"本期漂移距离 {float(drift_dist):.3f}（历史中枢 {float(center):.3f}，标准差 {float(std):.3f}，"
                f"偏离 {z_score:.2f}σ；方法: {method}）"
            )
            return make_triggered(
                trigger_condition="；".join(triggered_conds),
                observed_value=round(float(drift_dist), 4),
                baseline_value=round(float(base_dist), 4) if base_dist is not None else round(float(center), 4),
                details=details,
                suggested_watch="持续观测季报行业集中度、前十大重仓风格暴露及基准偏离度指标",
                fingerprint_payload={"flags": sorted(fp_flags), "as_of": curr_prov["as_of"]},
            )
        return make_not_triggered()

    if rule_id == "performance_lag":
        excess_list = _unwrap_value(curr_data, "quarterly_excess_returns")
        benchmark_name = _unwrap_value(curr_data, "benchmark_name") or ""
        peer_rank_pct = _unwrap_value(curr_data, "peer_rank_percentile")
        peer_group = _unwrap_value(curr_data, "peer_group")

        req_quarters = int(thresholds["performance_lag.quarters"])
        lag_threshold = float(thresholds["performance_lag.threshold"])

        has_excess = (
            isinstance(excess_list, list)
            and len(excess_list) >= req_quarters
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in excess_list[-req_quarters:])
        )
        has_peer = (
            isinstance(peer_rank_pct, (int, float))
            and not isinstance(peer_rank_pct, bool)
            and 0.0 <= float(peer_rank_pct) <= 1.0
            and isinstance(peer_group, str)
            and bool(peer_group.strip())
        )
        # 若提供了同类排名但未声明同类划分口径，按规则必须返回 unknown
        if peer_rank_pct is not None and not (isinstance(peer_group, str) and peer_group.strip()):
            return make_unknown(["peer_group"], ["missing_peer_caliber"])

        if not has_excess and not has_peer:
            missing = []
            if not has_excess:
                missing.append("fund_nav_history/index_quotes")
            if not has_peer:
                missing.append("peer_rank_percentile")
            return make_unknown(missing, ["missing_field"])

        triggered_conds = []
        fp_flags = []
        recent_excess = [float(x) for x in excess_list[-req_quarters:]] if has_excess else []
        if has_excess and all(x <= -lag_threshold for x in recent_excess):
            triggered_conds.append(
                f"连续 {req_quarters} 个季度跑输合同业绩基准 >= {lag_threshold * 100:.1f}%"
            )
            fp_flags.append("benchmark_lag")
        if has_peer and float(peer_rank_pct) > PEER_RANK_BOTTOM_THRESHOLD:
            triggered_conds.append(f"同类排名下滑至后 50%（口径：{peer_group}）")
            fp_flags.append("peer_bottom_half")

        if triggered_conds:
            obs = {
                "quarterly_excess_returns": recent_excess if has_excess else None,
                "peer_rank_percentile": float(peer_rank_pct) if has_peer else None,
            }
            details = (
                f"逐季超额收益: {[round(x * 100, 2) for x in recent_excess]}%"
                f"（基准: {benchmark_name or '未声明'}）；"
                f"同类分位: {f'{float(peer_rank_pct) * 100:.1f}%' if has_peer else '未提供'}"
                f"（口径: {peer_group or '未提供'}）"
            )
            return make_triggered(
                trigger_condition="；".join(triggered_conds),
                observed_value=obs,
                baseline_value={"lag_threshold": -lag_threshold, "peer_threshold": PEER_RANK_BOTTOM_THRESHOLD},
                details=details,
                suggested_watch="持续观测季度超额收益归因、基准版本一致性及同类分位滚动变化指标",
                fingerprint_payload={"flags": sorted(fp_flags), "as_of": curr_prov["as_of"]},
            )
        return make_not_triggered()

    if rule_id == "fee_change":
        curr_fees = _unwrap_value(curr_data, "fee_schedule")
        if not isinstance(curr_fees, dict) or not curr_fees:
            return make_unknown(["fee_schedule"], ["missing_field"])
        if base_data is None:
            return make_unknown(["baseline.fee_schedule"], ["missing_baseline"])
        base_fees = _unwrap_value(base_data, "fee_schedule")
        if not isinstance(base_fees, dict) or not base_fees:
            return make_unknown(["baseline.fee_schedule"], ["missing_baseline_field"])

        core_fee_keys = ("management_fee", "custody_fee", "service_fee")
        changed_core: dict[str, dict[str, Any]] = {}
        for k in core_fee_keys:
            if k in base_fees and k in curr_fees and base_fees[k] != curr_fees[k]:
                changed_core[k] = {"baseline": base_fees[k], "current": curr_fees[k]}
        added_fees = {k: curr_fees[k] for k in sorted(set(curr_fees) - set(base_fees))}

        if changed_core or added_fees:
            conds = []
            if changed_core:
                conds.append("管理费率 / 托管费率 / 销售服务费率发生调整")
            if added_fees:
                conds.append("新增费用项目")
            details = (
                f"费率变动明细：{canonical_json(changed_core) if changed_core else '无'}；"
                f"新增费用项：{canonical_json(added_fees) if added_fees else '无'}；"
                f"来源：{curr_prov['source']}（截点 {curr_prov['as_of']}）"
            )
            return make_triggered(
                trigger_condition="；".join(conds),
                observed_value=curr_fees,
                baseline_value=base_fees,
                details=details,
                suggested_watch="持续观测综合持有成本率（TCR）及费率生效日后的同类费率分位变化",
                fingerprint_payload={"changed": changed_core, "added": added_fees},
            )
        return make_not_triggered()

    if rule_id == "announcement_risk":
        anns = _unwrap_value(curr_data, "fund_announcements")
        if anns is None:
            anns = _unwrap_value(curr_data, "announcements")
        if not isinstance(anns, list):
            return make_unknown(["fund_announcements"], ["missing_field"])

        matched: list[dict[str, Any]] = []
        for item in anns:
            if isinstance(item, str):
                title, category, issuer, pub_date, excerpt = item, "", curr_prov["source"], curr_prov["as_of"], ""
            elif isinstance(item, dict):
                title = str(item.get("title", "")).strip()
                category = str(item.get("category", "")).strip().lower()
                issuer = str(item.get("issuer") or curr_prov["source"]).strip()
                pub_date = str(item.get("published_at") or item.get("date") or curr_prov["as_of"]).strip()
                excerpt = str(item.get("excerpt", "")).strip()
            else:
                continue

            hit_cat = category in RISK_ANNOUNCEMENT_CATEGORIES
            hit_kw = any(kw in title for kw in RISK_ANNOUNCEMENT_KEYWORDS)
            if hit_cat or hit_kw:
                matched.append(
                    {
                        "title": title,
                        "category": category or "keyword_match",
                        "issuer": issuer,
                        "published_at": pub_date,
                        "excerpt": excerpt,
                    }
                )

        if matched:
            titles = [m["title"] for m in matched]
            details = "；".join(
                f"《{m['title']}》（发布机构: {m['issuer']}，发布日期: {m['published_at']}"
                + (f"，关键条款: {m['excerpt']}" if m["excerpt"] else "")
                + "）"
                for m in matched
            )
            return make_triggered(
                trigger_condition="命中大额赎回 / 清盘风险 / 暂停申购或限购 / 分红拆分等公司行动公告",
                observed_value=matched,
                baseline_value=None,
                details=details,
                suggested_watch="持续观测公告后续生效进展、申赎状态变更及最新份额规模变动指标",
                fingerprint_payload=sorted((m["title"], m["published_at"]) for m in matched),
            )
        return make_not_triggered()

    raise CLIError(f"未知规则 ID: {rule_id}", code="unknown_rule")


def _check_alert_compliance(alert_obj: dict[str, Any], forbidden: list[str]) -> None:
    text = f"{alert_obj.get('details', '')} {alert_obj.get('suggested_watch', '')}"
    hits = [w for w in forbidden if w in text]
    if hits:
        raise CLIError(
            f"告警文本命中合规禁止词: {hits}",
            code="compliance_violation",
            details={"hits": hits},
        )


def cmd_alert_evaluate(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    fund_code = args.fund_code.strip()
    if not fund_code:
        raise CLIError("fund_code 不能为空", code="invalid_fund_code")
    payload = load_json_input(args.data, args.input)

    wl_row = conn.execute(
        "SELECT fund_name, rule_overrides_json FROM watchlist WHERE fund_code = ?",
        (fund_code,),
    ).fetchone()
    fund_name = (
        payload.get("fund_name")
        or (payload.get("data", {}).get("fund_name") if isinstance(payload.get("data"), dict) else None)
        or (wl_row["fund_name"] if wl_row else "")
        or ""
    )

    thresholds = dict(DEFAULT_THRESHOLDS)
    if wl_row:
        thresholds.update(json.loads(wl_row["rule_overrides_json"]))
    if args.overrides:
        try:
            cli_ov = json.loads(args.overrides)
        except json.JSONDecodeError as exc:
            raise CLIError(f"--overrides JSON 解析失败: {exc}", code="invalid_json") from exc
        thresholds.update(validate_overrides(cli_ov))

    now_iso = utc_now_iso(args.now)
    now_dt = parse_iso_datetime(now_iso)
    assert now_dt is not None
    if args.eval_date:
        eval_date = parse_as_of_date(args.eval_date)
        if eval_date is None:
            raise CLIError(f"无效 --eval-date: {args.eval_date}", code="invalid_date")
    else:
        eval_date = now_dt.date()

    snap_row = conn.execute(
        "SELECT * FROM snapshots WHERE fund_code = ? ORDER BY snapshot_id DESC LIMIT 1",
        (fund_code,),
    ).fetchone()
    baseline_snapshot = _row_to_snapshot(snap_row) if snap_row else None

    source_conflicts = payload.get("source_conflicts")
    if not isinstance(source_conflicts, list):
        source_conflicts = []

    target_rules = (
        [r.strip() for r in args.rules.split(",") if r.strip()]
        if args.rules
        else list(RULE_IDS)
    )
    for r in target_rules:
        if r not in RULE_IDS:
            raise CLIError(f"未知规则: {r}", code="unknown_rule", details={"allowed": list(RULE_IDS)})

    forbidden = load_forbidden_words()
    cooldown_delta = dt.timedelta(hours=float(args.cooldown_hours))

    evaluations: list[dict[str, Any]] = []
    emitted_alerts: list[dict[str, Any]] = []
    all_missing_fields: set[str] = set()
    status_summary = {"triggered": 0, "not_triggered": 0, "unknown": 0, "suppressed": 0}
    alert_summary = {"high": 0, "medium": 0, "low": 0}

    for rule_id in target_rules:
        res = _evaluate_rule(
            rule_id,
            fund_code=fund_code,
            fund_name=fund_name,
            current_payload=payload,
            baseline_snapshot=baseline_snapshot,
            thresholds=thresholds,
            eval_date=eval_date,
            max_age_days=int(args.max_age_days),
            source_conflicts=source_conflicts,
        )
        status = res["status"]
        fp = res["trigger_fingerprint"]
        suppressed = False
        cooldown_until_iso: str | None = None
        emitted_alert_id: str | None = None

        if status == "triggered":
            status_summary["triggered"] += 1
            active_cycle = conn.execute(
                """
                SELECT * FROM alert_cycles
                WHERE fund_code = ? AND rule_id = ? AND trigger_fingerprint = ? AND active = 1
                ORDER BY id DESC LIMIT 1
                """,
                (fund_code, rule_id, fp),
            ).fetchone()

            if active_cycle:
                cd_dt = parse_iso_datetime(active_cycle["cooldown_until"])
                if cd_dt is not None and now_dt < cd_dt:
                    suppressed = True
                    status_summary["suppressed"] += 1
                    cooldown_until_iso = active_cycle["cooldown_until"]
                    conn.execute(
                        "UPDATE alert_cycles SET last_seen_at = ?, hit_count = hit_count + 1 WHERE id = ?",
                        (now_iso, active_cycle["id"]),
                    )
                else:
                    # 冷却窗口已过，允许再次触发并刷新冷却期
                    conn.execute(
                        "UPDATE alert_cycles SET active = 0, resolved_at = ? WHERE id = ?",
                        (now_iso, active_cycle["id"]),
                    )

            if not suppressed:
                alert_id = f"alert-{fund_code}-{rule_id}-{fp[:8]}-{now_dt.strftime('%Y%m%d%H%M%S')}"
                emitted_alert_id = alert_id
                cooldown_until_iso = (now_dt + cooldown_delta).isoformat()
                alert_obj = {
                    "alert_id": alert_id,
                    **res["alert_payload"],
                    "detected_at": now_iso,
                }
                _check_alert_compliance(alert_obj, forbidden)
                emitted_alerts.append(alert_obj)
                alert_summary[alert_obj["priority"]] += 1

                # 将同一 (fund_code, rule_id) 下的旧活跃周期关闭，开启新周期
                conn.execute(
                    "UPDATE alert_cycles SET active = 0, resolved_at = ? WHERE fund_code = ? AND rule_id = ? AND active = 1",
                    (now_iso, fund_code, rule_id),
                )
                conn.execute(
                    """
                    INSERT INTO alert_cycles(
                        fund_code, rule_id, trigger_fingerprint, alert_id, priority,
                        first_triggered_at, last_seen_at, cooldown_until, hit_count, active
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, 1)
                    """,
                    (
                        fund_code,
                        rule_id,
                        fp,
                        alert_id,
                        res["priority"],
                        now_iso,
                        now_iso,
                        cooldown_until_iso,
                    ),
                )
        elif status == "not_triggered":
            status_summary["not_triggered"] += 1
            # 状态解除：关闭活跃命中周期，使未来再次发生时重新告警
            conn.execute(
                "UPDATE alert_cycles SET active = 0, resolved_at = ? WHERE fund_code = ? AND rule_id = ? AND active = 1",
                (now_iso, fund_code, rule_id),
            )
        else:
            # unknown：不解除既有活跃周期，也不伪装为 not_triggered
            status_summary["unknown"] += 1
            all_missing_fields.update(res["missing_fields"])

        eval_record = {
            "rule_id": rule_id,
            "priority": res["priority"],
            "status": status,
            "suppressed_by_cooldown": suppressed,
            "cooldown_until": cooldown_until_iso,
            "trigger_fingerprint": fp,
            "alert_id": emitted_alert_id,
            "missing_fields": res["missing_fields"],
            "unknown_reasons": res["unknown_reasons"],
        }
        evaluations.append(eval_record)

        conn.execute(
            """
            INSERT INTO alert_history(
                alert_id, fund_code, rule_id, status, priority,
                trigger_fingerprint, suppressed, payload_json, evaluated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                emitted_alert_id,
                fund_code,
                rule_id,
                status,
                res["priority"],
                fp,
                1 if suppressed else 0,
                canonical_json(eval_record),
                now_iso,
            ),
        )

    conn.commit()

    saved_snapshot_id: int | None = None
    if args.save_snapshot:
        snap_rec = _save_snapshot_record(conn, fund_code, payload, now=now_iso)
        saved_snapshot_id = snap_rec["snapshot_id"]

    high_alerts = [a for a in emitted_alerts if a["priority"] == "high"]
    return {
        "fund_code": fund_code,
        "fund_name": fund_name,
        "evaluated_at": now_iso,
        "baseline_snapshot_id": baseline_snapshot["snapshot_id"] if baseline_snapshot else None,
        "saved_snapshot_id": saved_snapshot_id,
        "thresholds_used": thresholds,
        "evaluations": evaluations,
        "alerts": emitted_alerts,
        "alert_summary": alert_summary,
        "status_summary": status_summary,
        "high_priority_alerts_count": len(high_alerts),
        "first_high_alert_id": high_alerts[0]["alert_id"] if high_alerts else None,
        "missing_fields": sorted(all_missing_fields),
        "source_conflicts": source_conflicts,
    }


def cmd_alert_history(conn: sqlite3.Connection, args: argparse.Namespace) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if args.fund_code:
        clauses.append("fund_code = ?")
        params.append(args.fund_code.strip())
    if args.rule_id:
        clauses.append("rule_id = ?")
        params.append(args.rule_id.strip())
    if args.status:
        clauses.append("status = ?")
        params.append(args.status.strip())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(args.limit)
    rows = conn.execute(
        f"SELECT * FROM alert_history {where} ORDER BY id DESC LIMIT ?",
        params,
    ).fetchall()
    history = [
        {
            "id": r["id"],
            "alert_id": r["alert_id"],
            "fund_code": r["fund_code"],
            "rule_id": r["rule_id"],
            "status": r["status"],
            "priority": r["priority"],
            "trigger_fingerprint": r["trigger_fingerprint"],
            "suppressed": bool(r["suppressed"]),
            "evaluated_at": r["evaluated_at"],
            "details": json.loads(r["payload_json"]),
        }
        for r in rows
    ]
    cycle_rows = conn.execute(
        "SELECT * FROM alert_cycles WHERE active = 1 ORDER BY id DESC"
    ).fetchall()
    active_cycles = [
        {
            "fund_code": r["fund_code"],
            "rule_id": r["rule_id"],
            "trigger_fingerprint": r["trigger_fingerprint"],
            "alert_id": r["alert_id"],
            "priority": r["priority"],
            "cooldown_until": r["cooldown_until"],
            "hit_count": r["hit_count"],
        }
        for r in cycle_rows
        if not args.fund_code or r["fund_code"] == args.fund_code.strip()
    ]
    return {"count": len(history), "history": history, "active_cycles": active_cycles}


# ---------- 防篡改只追加决策日志（SHA-256 哈希链） ----------

def _decision_log_path(state_dir: Path) -> Path:
    return state_dir / "decision_log.jsonl"


def _compute_record_hash(entry_without_hash: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(entry_without_hash))


def _verify_decision_chain(log_path: Path) -> tuple[bool, list[dict[str, Any]], dict[str, Any]]:
    """校验整条 decision_log.jsonl 哈希链；若损坏返回精确的 1-based 行号。"""
    if not log_path.exists():
        return True, [], {"valid": True, "total_records": 0, "head_hash": GENESIS_HASH}

    lines = log_path.read_text(encoding="utf-8").splitlines()
    records: list[dict[str, Any]] = []
    expected_prev = GENESIS_HASH

    for idx, raw_line in enumerate(lines, 1):
        if not raw_line.strip():
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "empty_line",
                "message": f"第 {idx} 行为空行，破坏只追加账本格式",
            }
        try:
            entry = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "invalid_json",
                "message": f"第 {idx} 行 JSON 解析失败: {exc}",
            }
        if not isinstance(entry, dict):
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "invalid_record_type",
                "message": f"第 {idx} 行不是 JSON 对象",
            }
        if entry.get("seq") != idx:
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "seq_mismatch",
                "message": f"第 {idx} 行序号不匹配: 期望 {idx}，实际 {entry.get('seq')}",
            }
        if entry.get("prev_hash") != expected_prev:
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "prev_hash_mismatch",
                "message": f"第 {idx} 行 prev_hash 断裂: 期望 {expected_prev}，实际 {entry.get('prev_hash')}",
            }
        stored_hash = entry.get("record_hash")
        body = {k: v for k, v in entry.items() if k != "record_hash"}
        recomputed = _compute_record_hash(body)
        if stored_hash != recomputed:
            return False, records, {
                "valid": False,
                "corrupted_line": idx,
                "error": "record_hash_mismatch",
                "message": f"第 {idx} 行 record_hash 校验失败（内容疑似被篡改）",
                "expected_hash": recomputed,
                "stored_hash": stored_hash,
            }
        expected_prev = stored_hash
        records.append(entry)

    return True, records, {
        "valid": True,
        "total_records": len(records),
        "head_hash": expected_prev,
    }


def _scan_decision_forbidden(obj: Any, forbidden_words: list[str], path: str = "") -> list[str]:
    violations: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_str = str(k)
            full_path = f"{path}.{key_str}" if path else key_str
            if key_str.lower() in FORBIDDEN_DECISION_KEYS or key_str in FORBIDDEN_DECISION_KEYS:
                violations.append(f"禁止字段: {full_path}")
            violations.extend(_scan_decision_forbidden(v, forbidden_words, full_path))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            violations.extend(_scan_decision_forbidden(item, forbidden_words, f"{path}[{i}]"))
    elif isinstance(obj, str):
        if len(obj) > MAX_DECISION_FIELD_LENGTH:
            violations.append(f"字段 {path} 长度超过 {MAX_DECISION_FIELD_LENGTH} 字符，疑似包含原始研报全文")
        for w in forbidden_words:
            if w in obj:
                violations.append(f"字段 {path} 命中禁止词 '{w}'")
        for label, pat in FORBIDDEN_CONTENT_PATTERNS:
            if pat.search(obj):
                violations.append(f"字段 {path} 命中禁止内容({label})")
    return violations


def _validate_decision_record(record: dict[str, Any], existing_ids: set[str], next_seq: int) -> dict[str, Any]:
    # 1. 强制用户授权与仅本地标志
    privacy = record.get("privacy")
    if not isinstance(privacy, dict) or privacy.get("user_authorized") is not True:
        raise CLIError(
            "决策日志写入被拒绝：必须满足 privacy.user_authorized == true",
            code="unauthorized_decision_log",
        )
    if privacy.get("local_only") is False:
        raise CLIError(
            "决策日志写入被拒绝：privacy.local_only 必须为 true",
            code="local_only_required",
        )

    # 2. 自动补齐或校验 log_id
    normalized = dict(record)
    normalized["privacy"] = {"local_only": True, "user_authorized": True}
    if not normalized.get("log_id"):
        today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
        normalized["log_id"] = f"famas-{today_str}-{next_seq:03d}"

    # 3. 校验必填字段（对应 judgment/decision-log.schema.json）
    missing = [f for f in DECISION_REQUIRED_FIELDS if not normalized.get(f)]
    if missing:
        raise CLIError(
            f"决策日志缺少必填字段: {missing}",
            code="missing_required_fields",
            details={"missing": missing},
        )
    if normalized["log_id"] in existing_ids:
        raise CLIError(
            f"决策日志 log_id 已存在: {normalized['log_id']}",
            code="duplicate_log_id",
        )
    if not isinstance(normalized["invalidation_conditions"], list) or not all(
        isinstance(x, str) and x.strip() for x in normalized["invalidation_conditions"]
    ):
        raise CLIError(
            "invalidation_conditions 必须是非空字符串数组",
            code="invalid_invalidation_conditions",
        )
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(normalized["review_due"])):
        raise CLIError("review_due 必须符合 YYYY-MM-DD 格式", code="invalid_review_due")

    # 4. 校验枚举字段
    if "lens" in normalized and normalized["lens"] not in VALID_LENSES:
        raise CLIError(f"非法 lens: {normalized['lens']}", code="invalid_lens")
    if "confidence_cap" in normalized and normalized["confidence_cap"] not in VALID_CONFIDENCE_CAPS:
        raise CLIError(f"非法 confidence_cap: {normalized['confidence_cap']}", code="invalid_confidence_cap")
    if "error_layer" in normalized and normalized["error_layer"] not in VALID_ERROR_LAYERS:
        raise CLIError(f"非法 error_layer: {normalized['error_layer']}", code="invalid_error_layer")
    if "outcome_checked" not in normalized:
        normalized["outcome_checked"] = False

    # 5. 禁止项与合规词检查
    forbidden_words = load_forbidden_words()
    violations = _scan_decision_forbidden(normalized, forbidden_words)
    if violations:
        raise CLIError(
            "决策日志包含禁止项，已拒绝写入",
            code="forbidden_content",
            details={"violations": violations},
        )

    return normalized


def cmd_decision_append(state_dir: Path, args: argparse.Namespace) -> dict[str, Any]:
    log_path = _decision_log_path(state_dir)
    ok, existing_records, verify_info = _verify_decision_chain(log_path)
    if not ok:
        raise CLIError(
            "现有决策日志哈希链已损坏，拒绝追加新记录",
            code="corrupted_ledger",
            details=verify_info,
        )

    payload = load_json_input(args.data, args.input)
    existing_ids = {str(r.get("log_id")) for r in existing_records}
    next_seq = len(existing_records) + 1
    validated = _validate_decision_record(payload, existing_ids, next_seq)

    prev_hash = verify_info["head_hash"]
    entry_body = {
        **validated,
        "seq": next_seq,
        "recorded_at": utc_now_iso(),
        "prev_hash": prev_hash,
    }
    record_hash = _compute_record_hash(entry_body)
    full_entry = {**entry_body, "record_hash": record_hash}

    with log_path.open("a", encoding="utf-8") as f:
        f.write(canonical_json(full_entry) + "\n")

    return {
        "action": "appended",
        "log_id": full_entry["log_id"],
        "seq": next_seq,
        "prev_hash": prev_hash,
        "record_hash": record_hash,
        "recorded_at": full_entry["recorded_at"],
    }


def cmd_decision_verify(state_dir: Path, _args: argparse.Namespace) -> dict[str, Any]:
    log_path = _decision_log_path(state_dir)
    ok, _records, info = _verify_decision_chain(log_path)
    if not ok:
        raise CLIError(info.get("message", "决策日志哈希链校验失败"), code=info.get("error", "corrupted_ledger"), details=info)
    return info


def cmd_decision_list(state_dir: Path, args: argparse.Namespace) -> dict[str, Any]:
    log_path = _decision_log_path(state_dir)
    ok, records, info = _verify_decision_chain(log_path)
    if not ok:
        raise CLIError(info.get("message", "决策日志哈希链校验失败"), code="corrupted_ledger", details=info)
    sliced = records[-args.limit :] if args.limit and args.limit > 0 else records
    return {
        "verified": True,
        "total_records": len(records),
        "count": len(sliced),
        "decision_log_refs": [r["log_id"] for r in sliced],
        "records": sliced,
    }


def cmd_decision_query(state_dir: Path, args: argparse.Namespace) -> dict[str, Any]:
    log_path = _decision_log_path(state_dir)
    ok, records, info = _verify_decision_chain(log_path)
    if not ok:
        raise CLIError(info.get("message", "决策日志哈希链校验失败"), code="corrupted_ledger", details=info)

    matched: list[dict[str, Any]] = []
    for r in records:
        if args.log_id and r.get("log_id") != args.log_id:
            continue
        if args.fund_code and r.get("fund_code") != args.fund_code:
            continue
        if args.workflow_id and r.get("workflow_id") != args.workflow_id:
            continue
        if args.review_due and str(r.get("review_due", "")) > args.review_due:
            continue
        if args.outcome_checked is not None:
            want = args.outcome_checked == "true"
            if bool(r.get("outcome_checked", False)) != want:
                continue
        matched.append(r)

    return {
        "verified": True,
        "head_hash": info["head_hash"],
        "count": len(matched),
        "decision_log_refs": [r["log_id"] for r in matched],
        "records": matched,
    }


def cmd_decision_diff(state_dir: Path, args: argparse.Namespace) -> dict[str, Any]:
    log_path = _decision_log_path(state_dir)
    ok, records, info = _verify_decision_chain(log_path)
    if not ok:
        raise CLIError(info.get("message", "决策日志哈希链校验失败"), code="corrupted_ledger", details=info)

    by_id = {r["log_id"]: r for r in records}
    if args.from_id and args.to_id:
        if args.from_id not in by_id or args.to_id not in by_id:
            raise CLIError("指定的 log_id 不存在", code="not_found")
        rec_a, rec_b = by_id[args.from_id], by_id[args.to_id]
    elif args.fund_code:
        fund_recs = [r for r in records if r.get("fund_code") == args.fund_code]
        if len(fund_recs) < 2:
            raise CLIError(f"基金 {args.fund_code} 决策记录不足两条，无法对比", code="insufficient_records")
        rec_a, rec_b = fund_recs[-2], fund_recs[-1]
    else:
        raise CLIError("请提供 --from-id 与 --to-id，或提供 --fund-code", code="invalid_arguments")

    ignore_keys = {"seq", "recorded_at", "prev_hash", "record_hash"}
    clean_a = {k: v for k, v in rec_a.items() if k not in ignore_keys}
    clean_b = {k: v for k, v in rec_b.items() if k not in ignore_keys}
    changes = _diff_dicts(clean_a, clean_b)
    return {
        "verified": True,
        "from_log_id": rec_a["log_id"],
        "to_log_id": rec_b["log_id"],
        "has_changes": bool(changes["added"] or changes["removed"] or changes["modified"]),
        "changes": changes,
    }


# ---------- CLI 参数解析 ----------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="state_cli.py",
        description="FAMAS v2.0 本地状态、三值告警与防篡改决策日志 CLI（纯标准库）",
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        help="覆盖本地状态目录（优先级高于 FAMAS_STATE_DIR，默认 ~/.famas）",
    )
    sub = parser.add_subparsers(dest="group", required=True)

    # watchlist
    p_wl = sub.add_parser("watchlist", help="自选基金列表与阈值覆盖管理")
    wl_sub = p_wl.add_subparsers(dest="action", required=True)

    p_wl_add = wl_sub.add_parser("add", help="新增或更新自选基金")
    p_wl_add.add_argument("--fund-code", required=True, help="基金代码，如 005827.OF")
    p_wl_add.add_argument("--fund-name", default=None, help="基金名称（可选）")
    p_wl_add.add_argument("--overrides", default=None, help="规则阈值覆盖 JSON 对象")

    p_wl_rm = wl_sub.add_parser("remove", help="移除自选基金")
    p_wl_rm.add_argument("--fund-code", required=True)

    wl_sub.add_parser("list", help="列出全部自选基金")

    # snapshot
    p_sn = sub.add_parser("snapshot", help="带 provenance 溯源的基线快照管理")
    sn_sub = p_sn.add_subparsers(dest="action", required=True)

    p_sn_save = sn_sub.add_parser("save", help="保存基线快照")
    p_sn_save.add_argument("--fund-code", required=True)
    p_sn_save.add_argument("--data", default=None, help="快照 JSON 字符串（含 provenance 与 data）")
    p_sn_save.add_argument("--input", default=None, help="快照 JSON 文件路径，或 '-' 从 stdin 读取")

    p_sn_get = sn_sub.add_parser("get", help="读取基线快照")
    p_sn_get.add_argument("--fund-code", required=True)
    p_sn_get.add_argument("--snapshot-id", type=int, default=None)
    p_sn_get.add_argument("--as-of", default=None)
    p_sn_get.add_argument("--history", action="store_true")
    p_sn_get.add_argument("--limit", type=int, default=20)

    p_sn_diff = sn_sub.add_parser("diff", help="对比两期基线快照差异")
    p_sn_diff.add_argument("--fund-code", required=True)
    p_sn_diff.add_argument("--from-id", type=int, default=None)
    p_sn_diff.add_argument("--to-id", type=int, default=None)

    # alert
    p_al = sub.add_parser("alert", help="三值告警评估与去重冷却")
    al_sub = p_al.add_subparsers(dest="action", required=True)

    p_al_eval = al_sub.add_parser("evaluate", help="按 triggers/rules.yaml 执行三值告警评估")
    p_al_eval.add_argument("--fund-code", required=True)
    p_al_eval.add_argument("--data", default=None, help="本期观测 JSON 字符串")
    p_al_eval.add_argument("--input", default=None, help="本期观测 JSON 文件路径或 '-'")
    p_al_eval.add_argument("--overrides", default=None, help="本次会话阈值覆盖 JSON")
    p_al_eval.add_argument("--rules", default=None, help="逗号分隔的规则 ID（默认全部 6 条）")
    p_al_eval.add_argument("--cooldown-hours", type=float, default=168.0, help="去重冷却窗口（小时，默认 168）")
    p_al_eval.add_argument("--max-age-days", type=int, default=120, help="数据时效上限（天，默认 120）")
    p_al_eval.add_argument("--eval-date", default=None, help="评估基准日 YYYY-MM-DD（默认当日）")
    p_al_eval.add_argument("--now", default=None, help="评估时间戳 ISO 8601（用于离线确定性测试）")
    p_al_eval.add_argument("--save-snapshot", action="store_true", help="评估后同步保存本期快照作为下期基线")

    p_al_hist = al_sub.add_parser("history", help="查询告警历史与活跃冷却周期")
    p_al_hist.add_argument("--fund-code", default=None)
    p_al_hist.add_argument("--rule-id", default=None)
    p_al_hist.add_argument("--status", choices=THREE_VALUED_STATES, default=None)
    p_al_hist.add_argument("--limit", type=int, default=50)

    # decision
    p_dc = sub.add_parser("decision", help="防篡改只追加决策日志（SHA-256 哈希链）")
    dc_sub = p_dc.add_subparsers(dest="action", required=True)

    p_dc_app = dc_sub.add_parser("append", help="校验并追加一条决策记录")
    p_dc_app.add_argument("--data", default=None, help="决策记录 JSON 字符串")
    p_dc_app.add_argument("--input", default=None, help="决策记录 JSON 文件路径或 '-'")

    p_dc_list = dc_sub.add_parser("list", help="列出决策记录（先核验哈希链）")
    p_dc_list.add_argument("--limit", type=int, default=50)

    p_dc_query = dc_sub.add_parser("query", help="按条件检索决策记录（先核验哈希链）")
    p_dc_query.add_argument("--log-id", default=None)
    p_dc_query.add_argument("--fund-code", default=None)
    p_dc_query.add_argument("--workflow-id", default=None)
    p_dc_query.add_argument("--review-due", default=None, help="筛选 review_due <= YYYY-MM-DD 的到期记录")
    p_dc_query.add_argument("--outcome-checked", choices=["true", "false"], default=None)

    dc_sub.add_parser("verify", help="验证决策日志整条哈希链完整性")

    p_dc_diff = dc_sub.add_parser("diff", help="对比两条决策记录的历史差异")
    p_dc_diff.add_argument("--from-id", default=None)
    p_dc_diff.add_argument("--to-id", default=None)
    p_dc_diff.add_argument("--fund-code", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        state_dir = resolve_state_dir(args.state_dir)
        if args.group == "decision":
            handlers = {
                "append": cmd_decision_append,
                "list": cmd_decision_list,
                "query": cmd_decision_query,
                "verify": cmd_decision_verify,
                "diff": cmd_decision_diff,
            }
            result = handlers[args.action](state_dir, args)
        else:
            conn = get_db(state_dir)
            try:
                if args.group == "watchlist":
                    handlers = {
                        "add": cmd_watchlist_add,
                        "remove": cmd_watchlist_remove,
                        "list": cmd_watchlist_list,
                    }
                    result = handlers[args.action](conn, args)
                elif args.group == "snapshot":
                    handlers = {
                        "save": cmd_snapshot_save,
                        "get": cmd_snapshot_get,
                        "diff": cmd_snapshot_diff,
                    }
                    result = handlers[args.action](conn, args)
                elif args.group == "alert":
                    handlers = {
                        "evaluate": cmd_alert_evaluate,
                        "history": cmd_alert_history,
                    }
                    result = handlers[args.action](conn, args)
                else:
                    raise CLIError(f"未知命令组: {args.group}", code="unknown_group")
            finally:
                conn.close()

        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except CLIError as exc:
        err_payload: dict[str, Any] = {"error": exc.code, "message": exc.message}
        if exc.details is not None:
            err_payload["details"] = exc.details
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    sys.exit(main())
