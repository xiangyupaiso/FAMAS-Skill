#!/usr/bin/env python3
"""
FAMAS tools/state_cli.py 离线单元测试与跨进程集成测试（纯标准库 unittest）

覆盖：
  1. 自选列表与基线快照跨进程持久化（FAMAS_STATE_DIR 隔离、provenance 校验、snapshot diff）
  2. triggers/rules.yaml 全部 6 条规则的三值判定（triggered / not_triggered / unknown）
  3. 5 个可覆盖阈值参数生效与非法参数拦截
  4. 告警命中周期去重、冷却窗口抑制、状态解除重置、unknown 不误解除
  5. 输出 JSON 与 contracts/famas.contract.json (blocks.alert / envelope.alert_summary) 契约对齐
  6. 防篡改决策日志授权校验、禁止项拦截、哈希链核验与篡改行精确定位
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "state_cli.py"
CONTRACT = json.loads((ROOT / "contracts" / "famas.contract.json").read_text(encoding="utf-8"))
FORBIDDEN_WORDS = [
    line.strip()
    for line in (ROOT / "policies" / "forbidden-words.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.strip().startswith("#")
]


def _prov(as_of: str = "2026-12-20", source: str = "Wind Alice 季报接口", confidence: str = "L1") -> dict:
    return {"source": source, "as_of": as_of, "confidence": confidence}


def _baseline_payload(as_of: str = "2026-09-30") -> dict:
    return {
        "provenance": _prov(as_of=as_of),
        "data": {
            "fund_name": "测试稳健混合A",
            "manager_roster": ["张三"],
            "scale_yi": 20.0,
            "style_drift_distance": 0.12,
            "style_center": 0.10,
            "style_std": 0.05,
            "style_method": "holdings_based",
            "quarterly_excess_returns": [0.01, -0.01],
            "benchmark_name": "沪深300*70%+中债综合*30%",
            "peer_rank_percentile": 0.32,
            "peer_group": "偏股混合型",
            "fee_schedule": {
                "management_fee": 0.012,
                "custody_fee": 0.002,
                "service_fee": 0.0,
            },
            "fund_announcements": [],
        },
    }


def _valid_decision_record(log_id: str = "famas-20261229-001", fund_code: str = "005827.OF") -> dict:
    return {
        "log_id": log_id,
        "workflow_id": "core/a_single_fund",
        "fund_code": fund_code,
        "as_of": "2026-12-20",
        "lens": "retail",
        "hypothesis": "该基金在价值风格周期内具备较低回撤与费用优势，适配稳健型持有需求",
        "evidence_refs": ["cost_model.tcr_3y", "performance_metrics.max_drawdown"],
        "counter_evidence_ref": "counter_evidence.weakest_assumptions",
        "confidence_cap": "moderate",
        "conclusion": "对稳健型投资者适配度为中等，需持续跟踪规模与经理稳定性",
        "invalidation_conditions": ["在任基金经理离任", "连续两个季度跑输业绩基准超过5%"],
        "review_due": "2027-03-31",
        "privacy": {"local_only": True, "user_authorized": True},
    }


class StateCLITestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "famas_state"
        self.env = os.environ.copy()
        self.env["FAMAS_STATE_DIR"] = str(self.state_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str, expect_ok: bool = True) -> tuple[int, dict]:
        proc = subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=str(ROOT),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
        payload = json.loads(raw) if raw else {}
        if expect_ok:
            self.assertEqual(
                proc.returncode,
                0,
                f"CLI failed ({proc.returncode}): stdout={proc.stdout}\nstderr={proc.stderr}",
            )
        else:
            self.assertNotEqual(proc.returncode, 0, f"Expected CLI failure, got 0: {proc.stdout}")
        return proc.returncode, payload

    # ---------- 1. Watchlist & Snapshot ----------

    def test_watchlist_crud_and_override_validation(self) -> None:
        _, added = self.run_cli(
            "watchlist",
            "add",
            "--fund-code",
            "005827.OF",
            "--fund-name",
            "易方达蓝筹精选",
            "--overrides",
            json.dumps({"scale_change.threshold": 0.25, "check_interval": "weekly"}),
        )
        self.assertEqual(added["action"], "added")
        self.assertEqual(added["rule_overrides"]["scale_change.threshold"], 0.25)

        _, listed = self.run_cli("watchlist", "list")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["fund_codes"], ["005827.OF"])

        # 非法覆盖参数必须被拦截
        _, bad = self.run_cli(
            "watchlist",
            "add",
            "--fund-code",
            "005827.OF",
            "--overrides",
            json.dumps({"unknown_param": 1}),
            expect_ok=False,
        )
        self.assertEqual(bad["error"], "invalid_override_key")

        _, removed = self.run_cli("watchlist", "remove", "--fund-code", "005827.OF")
        self.assertTrue(removed["removed"])
        _, listed2 = self.run_cli("watchlist", "list")
        self.assertEqual(listed2["count"], 0)

    def test_snapshot_save_get_diff_cross_process_and_provenance(self) -> None:
        # 拒绝 L4 来源
        bad_snap = _baseline_payload()
        bad_snap["provenance"]["confidence"] = "L4"
        _, err_res = self.run_cli(
            "snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(bad_snap), expect_ok=False
        )
        self.assertEqual(err_res["error"], "invalid_provenance")

        # 保存两期快照并跨进程读取与对比
        snap1 = _baseline_payload("2026-09-30")
        _, s1 = self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(snap1))
        self.assertEqual(s1["action"], "saved")

        snap2 = _baseline_payload("2026-12-20")
        snap2["data"]["scale_yi"] = 28.5
        snap2["data"]["manager_roster"] = ["张三", "李四"]
        _, s2 = self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(snap2))
        self.assertGreater(s2["snapshot_id"], s1["snapshot_id"])

        _, got = self.run_cli("snapshot", "get", "--fund-code", "005827.OF")
        self.assertTrue(got["found"])
        self.assertEqual(got["snapshot"]["provenance"]["as_of"], "2026-12-20")
        self.assertEqual(got["snapshot"]["data"]["scale_yi"], 28.5)

        _, diff = self.run_cli("snapshot", "diff", "--fund-code", "005827.OF")
        self.assertTrue(diff["has_changes"])
        self.assertIn("scale_yi", diff["changes"]["modified"])
        self.assertIn("manager_roster", diff["changes"]["modified"])
        self.assertEqual(diff["baseline"]["provenance"]["as_of"], "2026-09-30")
        self.assertEqual(diff["current"]["provenance"]["as_of"], "2026-12-20")

        # 状态文件只写入 state_dir，不污染仓库目录
        self.assertTrue((self.state_dir / "state.sqlite").exists())
        self.assertFalse((ROOT / "state.sqlite").exists())

    # ---------- 2. All 6 Rules: Triggered / Not Triggered / Unknown ----------

    def test_all_six_rules_not_triggered(self) -> None:
        self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(_baseline_payload("2026-09-30")))
        curr = _baseline_payload("2026-12-20")
        curr["data"]["scale_yi"] = 22.0  # +10% < 30%
        _, res = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "005827.OF",
            "--data",
            json.dumps(curr),
            "--eval-date",
            "2026-12-29",
            "--now",
            "2026-12-29T09:00:00Z",
        )
        self.assertEqual(res["status_summary"], {"triggered": 0, "not_triggered": 6, "unknown": 0, "suppressed": 0})
        self.assertEqual(res["alerts"], [])
        self.assertEqual(res["alert_summary"], {"high": 0, "medium": 0, "low": 0})
        self.assertEqual(res["high_priority_alerts_count"], 0)
        self.assertIsNone(res["first_high_alert_id"])

    def test_all_six_rules_triggered_and_contract_compliance(self) -> None:
        self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(_baseline_payload("2026-09-30")))
        curr = _baseline_payload("2026-12-20")
        curr["data"]["manager_roster"] = ["张三", "李四"]  # manager_change (high)
        curr["data"]["scale_yi"] = 105.0  # scale_change: +425% & >= 100亿 (high)
        curr["data"]["style_drift_distance"] = 0.25  # z = (0.25-0.10)/0.05 = 3.0 >= 1.0 (medium)
        curr["data"]["quarterly_excess_returns"] = [-0.06, -0.07]  # performance_lag (high)
        curr["data"]["fee_schedule"]["management_fee"] = 0.015  # fee_change (medium)
        curr["data"]["fund_announcements"] = [
            {"title": "关于暂停大额申购业务的公告", "category": "purchase_limit", "published_at": "2026-12-18"}
        ]  # announcement_risk (high)

        _, res = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "005827.OF",
            "--data",
            json.dumps(curr),
            "--eval-date",
            "2026-12-29",
            "--now",
            "2026-12-29T09:00:00Z",
        )
        self.assertEqual(res["status_summary"]["triggered"], 6)
        self.assertEqual(len(res["alerts"]), 6)
        self.assertEqual(res["alert_summary"], {"high": 4, "medium": 2, "low": 0})
        self.assertEqual(res["high_priority_alerts_count"], 4)
        self.assertIsNotNone(res["first_high_alert_id"])
        self.assertTrue(res["first_high_alert_id"].startswith("alert-005827.OF-"))

        expected_alert_fields = set(CONTRACT["blocks"]["alert"]["fields"])
        for alert in res["alerts"]:
            self.assertEqual(set(alert.keys()), expected_alert_fields)
            obs = alert["observed_value"]
            self.assertIn("provenance", obs)
            self.assertIn("source", obs["provenance"])
            self.assertIn("as_of", obs["provenance"])
            self.assertIn("confidence", obs["provenance"])
            text = f"{alert['details']} {alert['suggested_watch']}"
            for w in FORBIDDEN_WORDS:
                self.assertNotIn(w, text, f"Alert leaked forbidden word {w}")

    def test_unknown_on_missing_baseline_stale_data_and_source_conflict(self) -> None:
        # 1. 无基线快照 -> 依赖基线的规则必须返回 unknown
        curr = _baseline_payload("2026-12-20")
        _, res_no_base = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "009999.OF",
            "--data",
            json.dumps(curr),
            "--rules",
            "manager_change,scale_change,fee_change",
            "--eval-date",
            "2026-12-29",
        )
        self.assertEqual(res_no_base["status_summary"]["unknown"], 3)
        self.assertEqual(res_no_base["alerts"], [])
        self.assertIn("baseline.manager_roster", res_no_base["missing_fields"])
        self.assertIn("baseline.scale_history", res_no_base["missing_fields"])
        self.assertIn("baseline.fee_schedule", res_no_base["missing_fields"])

        # 2. 数据过期（stale） -> 强制返回 unknown
        self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(_baseline_payload("2025-01-01")))
        stale_curr = _baseline_payload("2025-06-30")
        _, res_stale = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "005827.OF",
            "--data",
            json.dumps(stale_curr),
            "--eval-date",
            "2026-12-29",
            "--max-age-days",
            "120",
        )
        self.assertEqual(res_stale["status_summary"]["unknown"], 6)
        for ev in res_stale["evaluations"]:
            self.assertEqual(ev["status"], "unknown")
            self.assertTrue(any("stale_data" in r for r in ev["unknown_reasons"]))

        # 3. 多源冲突 -> 对应规则强制返回 unknown
        conflict_curr = _baseline_payload("2026-12-20")
        conflict_curr["source_conflicts"] = [{"field": "scale_history", "detail": "Wind vs 东方财富差值 15%"}]
        _, res_conflict = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "005827.OF",
            "--data",
            json.dumps(conflict_curr),
            "--rules",
            "scale_change",
            "--eval-date",
            "2026-12-29",
        )
        self.assertEqual(res_conflict["evaluations"][0]["status"], "unknown")
        self.assertIn("source_conflict", res_conflict["evaluations"][0]["unknown_reasons"])

        # 4. performance_lag 缺同类划分口径 -> unknown
        no_caliber = _baseline_payload("2026-12-20")
        no_caliber["data"]["peer_rank_percentile"] = 0.75
        no_caliber["data"]["peer_group"] = ""
        _, res_caliber = self.run_cli(
            "alert",
            "evaluate",
            "--fund-code",
            "005827.OF",
            "--data",
            json.dumps(no_caliber),
            "--rules",
            "performance_lag",
            "--eval-date",
            "2026-12-29",
        )
        self.assertEqual(res_caliber["evaluations"][0]["status"], "unknown")
        self.assertIn("missing_peer_caliber", res_caliber["evaluations"][0]["unknown_reasons"])

    def test_rule_threshold_overrides(self) -> None:
        self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(_baseline_payload("2026-09-30")))
        curr = _baseline_payload("2026-12-20")
        curr["data"]["scale_yi"] = 24.0  # +20%: 默认 30% 不触发，覆盖为 15% 触发

        _, r1 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(curr),
            "--rules", "scale_change", "--eval-date", "2026-12-29",
        )
        self.assertEqual(r1["evaluations"][0]["status"], "not_triggered")

        _, r2 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(curr),
            "--rules", "scale_change", "--overrides", json.dumps({"scale_change.threshold": 0.15}),
            "--eval-date", "2026-12-29",
        )
        self.assertEqual(r2["evaluations"][0]["status"], "triggered")

    # ---------- 3. Cooldown Deduplication & Reset Logic ----------

    def test_cooldown_dedup_unknown_preserves_and_resolution_resets(self) -> None:
        self.run_cli("snapshot", "save", "--fund-code", "005827.OF", "--data", json.dumps(_baseline_payload("2026-09-30")))
        trig = _baseline_payload("2026-12-20")
        trig["data"]["manager_roster"] = ["张三", "李四"]

        # 第一次命中：产出告警
        _, t1 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(trig),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-29", "--now", "2026-12-29T08:00:00Z",
        )
        self.assertEqual(t1["high_priority_alerts_count"], 1)
        self.assertFalse(t1["evaluations"][0]["suppressed_by_cooldown"])

        # 冷却期内（+24h）重复评估同一事件：被去重抑制，不产生新告警
        _, t2 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(trig),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-30", "--now", "2026-12-30T08:00:00Z",
        )
        self.assertEqual(t2["high_priority_alerts_count"], 0)
        self.assertEqual(t2["alerts"], [])
        self.assertTrue(t2["evaluations"][0]["suppressed_by_cooldown"])
        self.assertEqual(t2["status_summary"]["suppressed"], 1)

        # 中间出现一次 unknown（字段缺失）：不应解除活跃冷却周期
        unk = _baseline_payload("2026-12-20")
        unk["data"]["manager_roster"] = []
        _, t_unk = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(unk),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-30", "--now", "2026-12-30T10:00:00Z",
        )
        self.assertEqual(t_unk["evaluations"][0]["status"], "unknown")

        _, t3 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(trig),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-30", "--now", "2026-12-30T12:00:00Z",
        )
        self.assertTrue(t3["evaluations"][0]["suppressed_by_cooldown"])

        # 状态恢复为 not_triggered：解除活跃周期并重置
        normal = _baseline_payload("2026-12-20")
        _, t_res = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(normal),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-30", "--now", "2026-12-30T14:00:00Z",
        )
        self.assertEqual(t_res["evaluations"][0]["status"], "not_triggered")

        # 重置后再次触发：立即产出新告警
        _, t4 = self.run_cli(
            "alert", "evaluate", "--fund-code", "005827.OF", "--data", json.dumps(trig),
            "--rules", "manager_change", "--cooldown-hours", "72",
            "--eval-date", "2026-12-30", "--now", "2026-12-30T16:00:00Z",
        )
        self.assertEqual(t4["high_priority_alerts_count"], 1)
        self.assertFalse(t4["evaluations"][0]["suppressed_by_cooldown"])

        # alert history 可查询
        _, hist = self.run_cli("alert", "history", "--fund-code", "005827.OF", "--rule-id", "manager_change")
        self.assertEqual(hist["count"], 6)
        self.assertEqual(len(hist["active_cycles"]), 1)

    # ---------- 4. Tamper-Evident Decision Log ----------

    def test_decision_append_rejects_unauthorized_and_forbidden(self) -> None:
        # 1. user_authorized == false 被拒绝
        unauth = _valid_decision_record()
        unauth["privacy"]["user_authorized"] = False
        _, e1 = self.run_cli("decision", "append", "--data", json.dumps(unauth), expect_ok=False)
        self.assertEqual(e1["error"], "unauthorized_decision_log")

        # 2. 缺少必填字段被拒绝
        incomplete = _valid_decision_record()
        del incomplete["invalidation_conditions"]
        _, e2 = self.run_cli("decision", "append", "--data", json.dumps(incomplete), expect_ok=False)
        self.assertEqual(e2["error"], "missing_required_fields")

        # 3. 含交易建议/禁止词被拒绝
        bad_signal = _valid_decision_record()
        bad_signal["conclusion"] = "该基金值得入手，建议加仓"
        _, e3 = self.run_cli("decision", "append", "--data", json.dumps(bad_signal), expect_ok=False)
        self.assertEqual(e3["error"], "forbidden_content")

        # 4. 含禁止键（目标价 / 凭据 / PII）被拒绝
        bad_key = _valid_decision_record()
        bad_key["target_price"] = 2.5
        _, e4 = self.run_cli("decision", "append", "--data", json.dumps(bad_key), expect_ok=False)
        self.assertEqual(e4["error"], "forbidden_content")

        bad_pii = _valid_decision_record()
        bad_pii["calibration_notes"] = "联系邮箱 investor@example.com"
        _, e5 = self.run_cli("decision", "append", "--data", json.dumps(bad_pii), expect_ok=False)
        self.assertEqual(e5["error"], "forbidden_content")

    def test_decision_hash_chain_query_diff_and_tamper_detection(self) -> None:
        rec1 = _valid_decision_record("famas-20261229-001", "005827.OF")
        rec2 = _valid_decision_record("famas-20261229-002", "005827.OF")
        rec2["review_due"] = "2027-06-30"
        rec2["confidence_cap"] = "weak"
        rec2["conclusion"] = "规模变化与风格暴露需进一步核验，适配度结论暂降级为弱"

        _, a1 = self.run_cli("decision", "append", "--data", json.dumps(rec1))
        _, a2 = self.run_cli("decision", "append", "--data", json.dumps(rec2))
        self.assertEqual(a2["prev_hash"], a1["record_hash"])

        # 校验通过
        _, v_ok = self.run_cli("decision", "verify")
        self.assertTrue(v_ok["valid"])
        self.assertEqual(v_ok["total_records"], 2)

        # 按 review_due 检索到期记录
        _, q_due = self.run_cli("decision", "query", "--review-due", "2027-03-31")
        self.assertTrue(q_due["verified"])
        self.assertEqual(q_due["decision_log_refs"], ["famas-20261229-001"])

        # 历史差异对比
        _, diff = self.run_cli("decision", "diff", "--fund-code", "005827.OF")
        self.assertTrue(diff["has_changes"])
        self.assertIn("confidence_cap", diff["changes"]["modified"])

        # 人为篡改第 1 行历史记录 -> decision verify 立即报错并定位第 1 行
        ledger = self.state_dir / "decision_log.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        tampered = json.loads(lines[0])
        tampered["conclusion"] = "篡改后的结论"
        lines[0] = json.dumps(tampered, ensure_ascii=False)
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")

        _, v_bad = self.run_cli("decision", "verify", expect_ok=False)
        self.assertEqual(v_bad["details"]["corrupted_line"], 1)
        self.assertEqual(v_bad["error"], "record_hash_mismatch")

        # 账本损坏后禁止继续追加
        rec3 = _valid_decision_record("famas-20261229-003", "005827.OF")
        _, a3_err = self.run_cli("decision", "append", "--data", json.dumps(rec3), expect_ok=False)
        self.assertEqual(a3_err["error"], "corrupted_ledger")


if __name__ == "__main__":
    unittest.main()
