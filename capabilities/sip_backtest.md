# sip_backtest — 定投历史回测（事实层）

> `layer: fact` · 无 persona · 只输出可复算的历史情景测算，不预测未来收益 · 输出块见 `contracts/famas.contract.json#/blocks/sip_backtest`

## 输入

`fund_code`（6 位基金代码）· `sip_schedule`（用户输入的定投计划：每期金额、定投频率、起止区间、扣款日）

## 语义字段

- 必填（`requires`）：`sip_schedule_input` `fund_nav_history` `fee_schedule`
- 可选（`optional_requires`）：`dividend_history` `index_quotes` `benchmark`

## 计算与整理口径

| 项目 | 口径 |
|---|---|
| 现金流与总投入 | 按 `sip_schedule`（每期金额、周/双周/月频率、扣款日；非交易日顺延至下一交易日）逐期扣款，统计总期数（`installment_count`）、累计投入本金（`total_invested`）与期末市值（`ending_value`） |
| 收益指标 | 计算现金流内部收益率（`xirr`，年化 %）与累计简单收益率（`simple_return`）；须标明净值复权方式（分红再投资或现金分红） |
| 浮亏与持有体验 | 统计区间最大浮亏比例（`max_floating_loss`）及发生日期（`max_floating_loss_date`）、最长连续浮亏天数（`longest_underwater_days`）与期末/滚动正收益占比（`positive_return_ratio`） |
| 对照与费率拖累 | 同区间期初一次性投入收益率（`lump_sum_return`）、同现金流下业绩基准定投 XIRR（`benchmark_xirr`，若基准指数可得）以及申购费/赎回费与运作费率导致的费率拖累（`fee_drag`） |
| 参数假设透明化 | 扣款日顺延规则、申购费折扣假设、分红处理方式、是否计入期末赎回费一律写入 `assumptions` 子块 |

## 缺失降级规则

- 历史净值序列（`fund_nav_history`）覆盖不足所选回测区间时，不得外推补齐，须显式截断至实际可用窗口并写入 `envelope.missing_fields`
- `fee_schedule` 缺失申购费档位时，必须在 `assumptions` 中注明费率假设并标 `estimated: true`，同时列入 `missing_fields`

## 输出要求

- 结构化输出 `sip_backtest` 块；每个数值带 `source`、`as_of`、`confidence`
- 明确标注回测窗口（`window`），并说明「历史回测受起止时点影响显著，不预示未来表现」

## 禁止

- 不得将历史 XIRR 外推为未来年化预期收益
- 不得输出定投开启/暂停/加倍投入等交易择时指令
- 不得夹带任何适配度、评级或观点（属 `synthesis`）
