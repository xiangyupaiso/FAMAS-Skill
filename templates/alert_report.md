## 基金监控预警报告 — {{ envelope.generated_at }}

**巡检范围**：{{ envelope.inputs.watchlist }} · **规则集**：triggers/rules.yaml · **间隔**：{{ envelope.inputs.check_interval }}

### 数据说明
- 本次巡检数据时点：{{ provenance(alert.observed_value) }}
- 基金档案来源：{{ provenance(fund_profile.fund_basic) }} · 净值窗口：{{ performance_metrics.window }}
- 上次 / 下次巡检：{{ envelope.last_check }} / {{ envelope.next_check }}

### 核心风险提示（前置）
- 预警描述的是**已观测到的事实与触发条件**，不是操作建议
- 季报类指标为季末快照，公告类以发布日为准
- 高优先级预警将自动触发 `events/alert_reassessment` 进行影响重评估
- {{ synthesis.key_risks }}

### 一、巡检概览
- 监控基金数：{{ envelope.inputs.watchlist | count }}
- 预警总数：{{ envelope.alerts | count }}（高 {{ envelope.alert_summary.high }} / 中 {{ envelope.alert_summary.medium }} / 低 {{ envelope.alert_summary.low }}）

{% for level in ["high", "medium", "low"] %}
### {{ level }} 优先级预警
{% for a in envelope.alerts if a.priority == level %}
#### {{ a.fund_code }} — {{ a.fund_name }}
- 预警类型：{{ a.alert_type }}
- 触发条件：{{ a.trigger_condition }}
- 观测值 / 基线：{{ a.observed_value }} / {{ a.baseline_value }} — {{ provenance(a.observed_value) }}
- 异动详情：{{ a.details }}
- 需关注的观测指标：{{ a.suggested_watch }}
{% endfor %}
{% endfor %}

### 二、闭环动作与风险汇总
- 已触发的重评估工作流：{{ envelope.reassessment_refs }}
- 未触发原因（如有）：{{ envelope.skipped_reason }}
- 需持续关注的失效条件：{{ synthesis.invalidation_conditions }}

### 三、数据缺口、来源分歧与质量标记
- 未取到字段：{{ envelope.missing_fields }}

#### 来源分歧
{% if envelope.source_conflicts %}
| 字段 | 口径 | 冲突类型 | 各来源取值（来源 / 时点 / 等级） | 容差判定 | 处置 |
|---|---|---|---|---|---|
{% for c in envelope.source_conflicts %}
| {{ c.field }} | {{ c.caliber }} | {{ c.conflict_type }} | {{ c.sources }} | {{ c.tolerance_applied }} | {{ c.resolution }} |
{% endfor %}
{% else %}
无分歧
{% endif %}

#### 数据质量标记（`data_quality_flags`）
{% if envelope.data_quality_flags %}
| 标记类型 | 字段 | 说明 | 处置动作 |
|---|---|---|---|
{% for q in envelope.data_quality_flags %}
| {{ q.flag_type }} | {{ q.field }} | {{ q.detail }} | {{ q.action_taken }} |
{% endfor %}
{% else %}
无质量标记
{% endif %}

---
{{ fixed_disclaimer }}
