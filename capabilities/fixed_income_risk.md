# fixed_income_risk — 债基与固收+风险画像（事实层）

> `layer: fact` · 无 persona · 只输出固收结构化事实与风险暴露，不预测利率方向 · 输出块见 `contracts/famas.contract.json#/blocks/fixed_income_risk`

## 输入

`fund_code`（6 位纯债、一级债基、二级债基或固收+基金代码）· 可选 `report_period`

## 语义字段

- 必填（`requires`）：`fund_basic` `fund_classification` `bond_duration_convexity` `credit_rating_distribution` `bond_leverage_repo` `bond_static_ytm_cb`
- 可选（`optional_requires`）：`holdings` `macro_rates` `periodic_report_full`

## 计算与整理口径

| 项目 | 口径 |
|---|---|
| 久期与凸性 | 修正久期（`modified_duration`）、麦考利久期（`macaulay_duration`）、凸性（`convexity`）与利率变动 ±25bp/±50bp 净值敏感度测算（`interest_rate_sensitivity`）；注明取自定期报告利率风险附注或持仓估算（估算须标 `estimated: true`） |
| 信用评级分布 | 按 AAA / AA+ / AA / AA-及以下 / 无评级 / 利率债拆分占比（`credit_rating_mix`），注明分母口径（占债券市值或占基金净值）与 `report_period` |
| 信用下沉标记 | 低评级及无评级信用债暴露超过工作流 `defaults.low_grade_warning_ratio`（默认 15%）或出现持仓主体评级下迁时置 `credit_migration_flag: true`，供 `judgment/veto-rules.yaml#bond_credit_migration` 核验 |
| 杠杆与正回购 | 总资产/净资产比率（`leverage_ratio`）与卖出回购金融资产占净值比（`repo_ratio`）；超过工作流 `defaults.max_leverage_ratio`（默认 1.40）时置 `leverage_breach_flag: true`，供 `judgment/veto-rules.yaml#bond_leverage_breach` 核验 |
| 静态 YTM 与转债/权益暴露 | 组合静态到期收益率（`static_ytm`）、可转债占净值比（`convertible_bond_ratio`）、加权转股溢价率（`cb_premium_rate`）与股票仓位（`equity_exposure_ratio`） |

## 缺失降级规则

- 久期、信用评级分布、杠杆率、静态 YTM 或可转债条款任一字段缺失时，必须写入 `envelope.missing_fields`，跳过对应计算并按 `judgment/veto-rules.yaml#missing_critical_fields` 降级，**严禁以模型记忆估算填充**
- 季报/年报披露的债券数据为**报告期末快照，非实时**，必须在输出中显式标注 `report_period`

## 输出要求

- 结构化输出 `fixed_income_risk` 块；每个数值带 `source`、`as_of`、`confidence`
- 明确区分纯债与含权固收+（可转债/股票暴露）口径

## 禁止

- 不得预测利率走势、信用利差收窄/走阔方向或债券违约概率
- 不得把季末快照写成实时久期或实时杠杆率
- 不得夹带任何适配度、评级或观点（属 `synthesis`）
