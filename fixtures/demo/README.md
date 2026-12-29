# FAMAS 离线演练夹具（`fixtures/demo/`）

> **SIMULATED / 离线模拟演练数据，非真实市场事实**

本目录仅存放 **100% 虚构的合成样例数据**，用于在**断网、无 API Key、无付费机构账号**环境下演练 FAMAS 的完整投研链路：

- 契约结构校验（对齐 `contracts/famas.contract.json`）
- 事实块组装与定量指标计算（基础档案、净值序列、费率表、模拟季报片段）
- 跨文档误召回边界拦截（`document_title_match` / `rejected_cross_document`）
- 六类反证引擎（`devils_advocate`）与一票否决规则（`judgment/veto-rules.yaml`）
- 合规输出闸校验（`tools/check_report.py --strict`）

## 文件清单

| 文件 | 用途 | 数据性质 |
|---|---|---|
| `sample_fund_990001.json` | 虚构基金 `990001.OF`（演练示例均衡混合A）全量合成夹具，含多源口径分歧与跨文档误召回边界用例 | 100% 虚构合成 |

## 严格红线

1. 本目录严禁写入任何真实持牌数据商的行情明细、研报全文、基金公告原文或个人凭据。
2. 正常生产路由（查询真实基金代码且未开启演练模式时）**严禁静默回退**到本目录夹具。
3. 任何基于本目录生成的报告均须在标题、摘要与每个数据块显式标注 `SIMULATED / 离线模拟演练数据，非真实市场事实`。

## 快速运行

```bash
python3 tools/demo_runner.py
```
