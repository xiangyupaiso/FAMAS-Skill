# etf_mechanics — 场内 ETF 交易与跟踪机制（事实层）

> `layer: fact` · 无 persona · 只输出可溯源事实与机制指标，不输出交易指令 · 输出块见 `contracts/famas.contract.json#/blocks/etf_mechanics`

## 输入

`fund_code`（6 位场内 ETF 或指数基金代码）· 可选 `lookback`（默认 `1y`）

## 语义字段

- 必填（`requires`）：`fund_basic` `fund_classification` `etf_iopv_premium` `tracking_error_metrics` `intraday_liquidity`
- 可选（`optional_requires`）：`etf_linkage` `index_quotes` `fee_schedule`

## 计算与整理口径

| 项目 | 口径 |
|---|---|
| IOPV 折溢价率 | 收盘/盘中二级市场价格相对参考净值（IOPV）的偏离百分比（%），附历史分位与回看窗口；须标明交易所与交易状态 |
| 高折溢价标记 | 当折溢价率绝对值超过工作流 `defaults.premium_veto_pct`（默认 3.0%）时置 `premium_flag: true`，供 `judgment/veto-rules.yaml#etf_high_premium` 核验 |
| 跟踪误差与偏离度 | 1 年/3 年年化跟踪误差（%）、日均绝对跟踪偏离度与标的指数名称（`index_benchmark`），须注明复权方式与计算窗口 |
| 场内流动性 | 近 20/60 交易日日均成交额（`avg_daily_turnover`）、买卖价差（`bid_ask_spread`，bp）与流动性分层标签（`intraday_liquidity_tier`） |
| 场内/联接费率对照 | 若存在对应场外联接基金，对照两者显性年费、申赎档位与折溢价/价差口径差异（`etf_linkage_cost_diff`） |

## 缺失降级规则

- 任一必填字段在当前数据源未覆盖时，必须写入 `envelope.missing_fields`，对应输出字段标 `status: "unavailable"`，**严禁以模型记忆或同类 ETF 均值估算填补**
- 场外普通指数基金或联接基金无场内 IOPV 与买卖价差时，显式标 `not_applicable` 并仅计算跟踪误差与费率对照

## 输出要求

- 结构化输出 `etf_mechanics` 块；每个数值带 `source`、`as_of`、`confidence`
- 标明数据状态（盘中/盘后/休市）与回看窗口

## 禁止

- 不得输出折溢价套利操作指令或交易择时信号
- 不得用模型记忆估算折溢价率、跟踪误差或日均成交额
- 不得夹带任何适配度、评级或观点（属 `synthesis`）
