# money_market_profile — 货币基金现金管理体检（事实层）

> `layer: fact` · 无 persona · 只输出收益与流动性安全垫事实，不承诺流动性或收益 · 输出块见 `contracts/famas.contract.json#/blocks/money_market_profile`

## 输入

`fund_code`（6 位货币市场基金代码）

## 语义字段

- 必填（`requires`）：`fund_basic` `fund_classification` `mmf_yield_metrics` `mmf_shadow_deviation`
- 可选（`optional_requires`）：`holder_structure` `scale_history` `fee_schedule`

## 计算与整理口径

| 项目 | 口径 |
|---|---|
| 收益与稳定性 | 七日年化收益率（`yield_7d_annualized`）、每万份基金已实现收益（`yield_per_10k`）、近 30/90 日七日年化波动率（`yield_7d_volatility`）与同类货基分位（`yield_peer_percentile`） |
| 影子定价偏离度 | 报告期影子定价与摊余成本法偏离度绝对值及极值区间（`shadow_pricing_deviation`）；当偏离度绝对值逼近或超过工作流 `defaults.shadow_deviation_veto_pct`（默认 0.50%）时置 `shadow_deviation_flag: true`，供 `judgment/veto-rules.yaml#mmf_shadow_deviation_breach` 核验 |
| 剩余期限约束 | 组合平均剩余期限（`avg_remaining_maturity_days`，天）与合同/监管上限（`remaining_term_limit_days`，通常 120 天或按摊余成本/T+0 约定） |
| 流动性安全垫 | 高流动性资产占比（`high_liquidity_asset_ratio`，现金/国债/央行票据/5 个交易日内到期资产）与机构投资者持有比例（`institutional_holder_ratio`，用于衡量大额赎回集中度） |

## 缺失降级规则

- 影子定价偏离度、平均剩余期限或七日年化数据缺失时，必须写入 `envelope.missing_fields`，对应字段标 `status: "unavailable"` 并触发 `missing_critical_fields` 降级，**严禁以模型记忆填补**
- 区分日频收益数据（`as_of`）与季报披露的偏离度/剩余期限/持有人快照（`report_period`，报告期末快照非实时）

## 输出要求

- 结构化输出 `money_market_profile` 块；每个数值带 `source`、`as_of`、`confidence`
- 标明收益摊余口径与季报快照时点

## 禁止

- 不得使用「绝对安全」「无风险」「随时可赎无损」等承诺性表述
- 不得对监管合规性下定性法律结论，仅列示观测值与阈值对照
- 不得夹带任何适配度、评级或观点（属 `synthesis`）
