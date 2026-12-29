## 资产类别专项分析报告 — {{ fund_profile.fund_code }} {{ fund_profile.fund_name }}

**工作流**：{{ envelope.workflow_id }} · **生成时间**：{{ envelope.generated_at }} · **视角**：{{ envelope.lens }}

### 数据说明
- 基础档案时点：{{ provenance(fund_profile.fund_basic) }}
- 季报/年报披露数据均为报告期末快照，非实时；缺失字段统一列于文末，不以估算填补

### 核心风险提示（前置）
{% for r in synthesis.key_risks %}
- {{ r.description }}（等级：{{ r.severity }}）— 观测指标：{{ r.monitoring }}
{% endfor %}
{% if synthesis.veto_checks.triggered %}
- **前提不成立（一票否决）**：{{ synthesis.veto_checks.triggered }}
{% endif %}

### 一、基础档案
- 基金类型 / 份额类别：{{ fund_profile.fund_type }} / {{ fund_profile.share_classes }}
- 业绩比较基准：{{ fund_profile.benchmark }}（权重 {{ fund_profile.benchmark_weights }}）
- 投资范围与特殊条款：{{ fund_profile.investment_scope }} · {{ fund_profile.special_clauses }}

{% if etf_mechanics %}
### 二、场内 ETF 交易与跟踪机制
| 指标 | 数值 | 来源 · 时点 · 等级 |
|---|---|---|
| 标的指数 | {{ etf_mechanics.index_benchmark }} | {{ provenance(etf_mechanics.index_benchmark) }} |
| 盘中/收盘 IOPV 折溢价率 | {{ etf_mechanics.iopv_premium_rate }}（分位 {{ etf_mechanics.premium_percentile }} · 标记 {{ etf_mechanics.premium_flag }}） | {{ provenance(etf_mechanics.iopv_premium_rate) }} |
| 1 年 / 3 年年化跟踪误差 | {{ etf_mechanics.tracking_error_1y }} / {{ etf_mechanics.tracking_error_3y }} | {{ provenance(etf_mechanics.tracking_error_1y) }} |
| 日均跟踪偏离度 | {{ etf_mechanics.daily_tracking_diff_mean }} | {{ provenance(etf_mechanics.daily_tracking_diff_mean) }} |
| 场内流动性与价差 | 日均成交额 {{ etf_mechanics.avg_daily_turnover }} · 买卖价差 {{ etf_mechanics.bid_ask_spread }} · 分层 {{ etf_mechanics.intraday_liquidity_tier }} | {{ provenance(etf_mechanics.avg_daily_turnover) }} |
| 场内/场外联接费率对照 | {{ etf_mechanics.etf_linkage_cost_diff }} | {{ provenance(etf_mechanics.as_of) }} |
{% endif %}

{% if fixed_income_risk %}
### 二、债基与固收+风险画像（报告期 {{ fixed_income_risk.report_period }}）
| 指标 | 数值 | 来源 · 时点 · 等级 |
|---|---|---|
| 修正久期 / 麦考利久期 / 凸性 | {{ fixed_income_risk.modified_duration }} / {{ fixed_income_risk.macaulay_duration }} / {{ fixed_income_risk.convexity }} | {{ provenance(fixed_income_risk.modified_duration) }} |
| 利率变动敏感度 | {{ fixed_income_risk.interest_rate_sensitivity }} | {{ provenance(fixed_income_risk.interest_rate_sensitivity) }} |
| 信用评级分布与低评级暴露 | {{ fixed_income_risk.credit_rating_mix }}（低评级占比 {{ fixed_income_risk.low_grade_ratio }} · 标记 {{ fixed_income_risk.credit_migration_flag }}） | {{ provenance(fixed_income_risk.credit_rating_mix) }} |
| 杠杆率与正回购占比 | 杠杆 {{ fixed_income_risk.leverage_ratio }} · 正回购 {{ fixed_income_risk.repo_ratio }}（越线标记 {{ fixed_income_risk.leverage_breach_flag }}） | {{ provenance(fixed_income_risk.leverage_ratio) }} |
| 静态 YTM 与转债/权益暴露 | YTM {{ fixed_income_risk.static_ytm }} · 可转债 {{ fixed_income_risk.convertible_bond_ratio }}（转股溢价率 {{ fixed_income_risk.cb_premium_rate }}） · 股票仓位 {{ fixed_income_risk.equity_exposure_ratio }} | {{ provenance(fixed_income_risk.static_ytm) }} |
{% endif %}

{% if money_market_profile %}
### 二、货币基金收益与流动性安全垫（报告期 {{ money_market_profile.report_period }}）
| 指标 | 数值 | 来源 · 时点 · 等级 |
|---|---|---|
| 七日年化收益率 / 每万份收益 | {{ money_market_profile.yield_7d_annualized }} / {{ money_market_profile.yield_per_10k }} | {{ provenance(money_market_profile.yield_7d_annualized) }} |
| 收益稳定性与同类分位 | 波动率 {{ money_market_profile.yield_7d_volatility }} · 同类分位 {{ money_market_profile.yield_peer_percentile }} | {{ provenance(money_market_profile.yield_peer_percentile) }} |
| 影子定价偏离度 | {{ money_market_profile.shadow_pricing_deviation }}（阈值标记 {{ money_market_profile.shadow_deviation_flag }}） | {{ provenance(money_market_profile.shadow_pricing_deviation) }} |
| 组合平均剩余期限 | {{ money_market_profile.avg_remaining_maturity_days }} 天（上限 {{ money_market_profile.remaining_term_limit_days }} 天） | {{ provenance(money_market_profile.avg_remaining_maturity_days) }} |
| 高流动性资产 / 机构持有占比 | {{ money_market_profile.high_liquidity_asset_ratio }} / {{ money_market_profile.institutional_holder_ratio }} | {{ provenance(money_market_profile.as_of) }} |
{% endif %}

{% if sip_backtest %}
### 二、定投历史回测摘要（窗口 {{ sip_backtest.window }}）
| 指标 | 数值 | 来源 · 时点 · 等级 |
|---|---|---|
| 定投计划与投入统计 | {{ sip_backtest.sip_schedule }} · 共 {{ sip_backtest.installment_count }} 期 · 累计投入 {{ sip_backtest.total_invested }} · 期末市值 {{ sip_backtest.ending_value }} | {{ provenance(sip_backtest.total_invested) }} |
| 定投 XIRR / 简单收益率 | {{ sip_backtest.xirr }} / {{ sip_backtest.simple_return }} | {{ provenance(sip_backtest.xirr) }} |
| 最大浮亏与水下周期 | 最大浮亏 {{ sip_backtest.max_floating_loss }}（发生日 {{ sip_backtest.max_floating_loss_date }}） · 最长水下 {{ sip_backtest.longest_underwater_days }} 天 · 正收益占比 {{ sip_backtest.positive_return_ratio }} | {{ provenance(sip_backtest.max_floating_loss) }} |
| 对照与费率拖累 | 期初一次性投入 {{ sip_backtest.lump_sum_return }} · 基准定投 XIRR {{ sip_backtest.benchmark_xirr }} · 费率拖累 {{ sip_backtest.fee_drag }} | {{ provenance(sip_backtest.lump_sum_return) }} |
- 回测参数假设：{{ sip_backtest.assumptions }}
{% endif %}

{% if performance_metrics %}
### 三、业绩与成本参考
- 净值窗口（{{ performance_metrics.window }}）：近 3 年年化 {{ performance_metrics.annual_return_3y }} · 最大回撤 {{ performance_metrics.max_drawdown }} · 夏普 {{ performance_metrics.sharpe_ratio }}（{{ provenance(performance_metrics.annual_return_3y) }}）
{% endif %}
{% if cost_model %}
- 持有成本与规模：3 年 TCR {{ cost_model.tcr_3y }} · 当前规模 {{ cost_model.current_scale }} · 容量标记 {{ cost_model.capacity_flag }} · 清盘线标记 {{ cost_model.liquidation_line_flag }}（{{ provenance(cost_model.tcr_3y) }}）
{% endif %}
{% if macro_context %}
- 利率与宏观背景：10 年国债 {{ macro_context.bond_10y }} · 策略暴露参考 {{ macro_context.strategy_exposure_table }}（{{ provenance(macro_context.bond_10y) }}）
{% endif %}

### 四、四段式判断（适配度框架）
- **核心假设**：{{ synthesis.hypothesis }}
- **支持证据**：{{ synthesis.evidence_refs }}
- **反证**：{{ synthesis.counter_evidence }}
- **失效条件**：{{ synthesis.invalidation_conditions }}
- **置信度上限**：{{ counter_evidence.confidence_cap }}

{% if not synthesis.veto_checks.triggered and counter_evidence.confidence_cap not in ["weak", "invalid"] %}
### 五、适配度结论（非投资建议）
- 适配投资者类型：{{ synthesis.suitable_for }}（{{ synthesis.adaptability }}）
- 不适合：{{ synthesis.unsuitable_for }}
- 风险等级 / 适配持有期：{{ synthesis.risk_level }} / {{ synthesis.horizon_fit }}
{% else %}
### 五、结论降级说明（已抑制适配度分档）
- 置信度上限：`{{ counter_evidence.confidence_cap }}`，当前触发一票否决或置信度不足，按 `judgment/framework.md` 不输出适配度分档，仅关注风险提示与失效条件。
{% endif %}

### 六、数据缺口与来源分歧
- 未取到字段：{{ envelope.missing_fields }}
- 来源分歧：{{ envelope.source_conflicts }}

---
{{ fixed_disclaimer }}
