"""Tests for offline demo fixtures, tools/demo_runner.py, and tools/akshare_mcp_server.py."""
from __future__ import annotations

import asyncio
import copy
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import akshare_mcp_server  # noqa: E402
import check_report  # noqa: E402
import demo_runner  # noqa: E402


class _FakeDataFrame:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def to_dict(self, orient: str = "records") -> list[dict]:
        assert orient == "records"
        return list(self._rows)


def _make_fake_akshare() -> types.SimpleNamespace:
    return types.SimpleNamespace(
        fund_individual_basic_info_xq=lambda symbol: _FakeDataFrame(
            [
                {"item": "基金名称", "value": f"模拟测试基金-{symbol}"},
                {"item": "基金类型", "value": "混合型-偏股"},
                {"item": "成立时间", "value": "2020-01-01"},
            ]
        ),
        fund_open_fund_info_em=lambda symbol, indicator="单位净值走势": _FakeDataFrame(
            [
                {"净值日期": "2026-11-11", "单位净值": 1.2100, "日增长率": 0.42},
                {"净值日期": "2026-11-12", "单位净值": 1.2250, "日增长率": 1.24},
                {"净值日期": "2026-11-13", "单位净值": 1.2350, "日增长率": 0.82},
            ]
        ),
        index_zh_hist_em=lambda symbol, period="daily", start_date="", end_date="": _FakeDataFrame(
            [
                {"日期": "2026-11-12", "开盘": 3900.0, "收盘": 3920.5},
                {"日期": "2026-11-13", "开盘": 3921.0, "收盘": 3945.2},
            ]
        ),
        fund_name_em=lambda: _FakeDataFrame(
            [
                {"基金代码": "005827", "基金简称": "示例成长混合A", "基金类型": "混合型-偏股"},
                {"基金代码": "000001", "基金简称": "示例债券A", "基金类型": "债券型-长债"},
            ]
        ),
        fund_announcement_report_em=lambda symbol: _FakeDataFrame(
            [
                {"基金代码": symbol, "公告标题": "2026年第3季度报告", "公告日期": "2026-10-25"},
            ]
        ),
    )


class TestDemoFixturesAndRunner(unittest.TestCase):
    def test_fixture_passes_contract_validation(self) -> None:
        contract = demo_runner.load_json(ROOT / "contracts" / "famas.contract.json")
        fixture = demo_runner.load_json(demo_runner.DEFAULT_FIXTURE)
        errors = demo_runner.validate_fixture_against_contract(fixture, contract)
        self.assertEqual(errors, [])

    def test_fixture_rejects_invalid_confidence_or_missing_simulated_flag(self) -> None:
        contract = demo_runner.load_json(ROOT / "contracts" / "famas.contract.json")
        fixture = copy.deepcopy(demo_runner.load_json(demo_runner.DEFAULT_FIXTURE))
        fixture["metadata"]["simulated"] = False
        fixture["nav_series"]["provenance"]["confidence"] = "L4"
        errors = demo_runner.validate_fixture_against_contract(fixture, contract)
        self.assertTrue(any("simulated" in e for e in errors), errors)
        self.assertTrue(any("L4" in e for e in errors), errors)

    def test_end_to_end_demo_runner_and_output_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "demo_report.md"
            code, report = demo_runner.run_demo(
                fixture_path=demo_runner.DEFAULT_FIXTURE,
                output_path=out_path,
                strict_gate=True,
                run_gate=True,
            )
            self.assertEqual(code, 0)
            self.assertTrue(out_path.exists())

            # Watermark in title, summary, and every major data block
            self.assertIn(demo_runner.WATERMARK, report.splitlines()[0])
            self.assertGreaterEqual(report.count(demo_runner.WATERMARK), 10)

            # Cross-document recall boundary and 6-mode devils_advocate checks
            self.assertIn("document_title_match", report)
            self.assertIn("rejected_cross_document", report)
            self.assertIn("990002.OF", report)
            self.assertIn("⑥ 来源身份", report)
            self.assertIn("confidence_cap = weak", report)
            self.assertIn(check_report.DISCLAIMER, report)

            # Verify via check_report.py CLI in strict mode
            proc = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "check_report.py"), "--path", str(out_path), "--strict"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")

    def test_no_source_degradation_never_silently_uses_demo_fixture(self) -> None:
        resp = demo_runner.build_no_source_degradation_response("005827.OF")
        self.assertIn("数据源未覆盖", resp)
        self.assertIn("005827.OF", resp)
        self.assertIn("tools/demo_runner.py", resp)
        self.assertIn("tools/akshare_mcp_server.py", resp)
        self.assertNotIn("990001.OF", resp)
        self.assertNotIn("演练示例均衡混合", resp)
        self.assertIn(check_report.DISCLAIMER, resp)


class TestAkshareMcpServer(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_ak = _make_fake_akshare()

    def _assert_l3_provenance(self, payload: dict, expected_field: str) -> None:
        self.assertEqual(payload["provider_id"], "akshare")
        self.assertEqual(payload["semantic_field"], expected_field)
        self.assertEqual(payload["confidence"], "L3")
        self.assertIs(payload["second_hand"], True)
        self.assertIs(payload["redistribution_prohibited"], True)
        self.assertIn("trust_min: L1", payload["trust_boundary"])

        prov = payload["provenance"]
        self.assertEqual(prov["confidence"], "L3")
        self.assertIs(prov["second_hand"], True)
        self.assertIs(prov["estimated"], False)
        self.assertTrue(prov["source"].startswith("AKShare ("))
        self.assertRegex(prov["as_of"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIn("fetched_at=", prov["method"])

    def test_all_six_semantic_fields_inject_l3_provenance(self) -> None:
        basic = akshare_mcp_server.fetch_fund_basic("005827.OF", ak_module=self.fake_ak)
        self._assert_l3_provenance(basic, "fund_basic")
        self.assertEqual(basic["data"]["fund_code"], "005827")

        nav_hist = akshare_mcp_server.fetch_fund_nav_history("005827.OF", limit=2, ak_module=self.fake_ak)
        self._assert_l3_provenance(nav_hist, "fund_nav_history")
        self.assertEqual(len(nav_hist["data"]), 2)
        self.assertEqual(nav_hist["provenance"]["as_of"], "2026-11-13")

        nav_latest = akshare_mcp_server.fetch_fund_nav("005827.OF", ak_module=self.fake_ak)
        self._assert_l3_provenance(nav_latest, "fund_nav")
        self.assertEqual(nav_latest["data"]["净值日期"], "2026-11-13")

        idx = akshare_mcp_server.fetch_index_quotes("000300", limit=2, ak_module=self.fake_ak)
        self._assert_l3_provenance(idx, "index_quotes")
        self.assertEqual(len(idx["data"]), 2)

        uni = akshare_mcp_server.fetch_fund_universe(keyword="成长", ak_module=self.fake_ak)
        self._assert_l3_provenance(uni, "fund_universe")
        self.assertEqual(uni["matched_count"], 1)

        ann = akshare_mcp_server.fetch_fund_announcements("005827.OF", ak_module=self.fake_ak)
        self._assert_l3_provenance(ann, "fund_announcements")
        self.assertEqual(len(ann["data"]), 1)

    def test_mcp_stdio_tools_list_exposes_all_six_tools(self) -> None:
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError:
            self.skipTest("optional mcp SDK not installed")

        async def _probe() -> set[str]:
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "tools" / "akshare_mcp_server.py")],
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    res = await session.list_tools()
                    return {t.name for t in res.tools}

        names = asyncio.run(_probe())
        self.assertEqual(names, set(akshare_mcp_server.SEMANTIC_FIELD_TOOLS.values()))


if __name__ == "__main__":
    unittest.main()
