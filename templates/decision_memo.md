## 决策备忘 — {{ envelope.workflow_id }}

**生成时间**：{{ envelope.generated_at }} · **视角**：{{ envelope.lens }}{% if envelope.inputs.report_ref %} · **关联报告**：{{ envelope.inputs.report_ref }}{% endif %}

> 本模板承载四段式判断框架，由早期架构基线预留接口并在当前 v2.0 判断层实装：四段式结构、决策日志校准与机构语料引用均已生效。

### 数据说明
- 全部引用字段的来源、时点、等级见各 `evidence_refs` 标注（{{ provenance(synthesis.evidence_refs) }}）
- 数据缺口与分歧在文末统一列出

### 核心风险提示（前置）
{{ synthesis.key_risks }}
{% if synthesis.veto_checks.triggered %}
- **前提不成立（一票否决）**：{{ synthesis.veto_checks.triggered }}
{% endif %}

### 一、问题与边界
{% if envelope.inputs.question %}
- 本次要回答的问题：{{ envelope.inputs.question }}
{% endif %}
- 不在本次范围内：{{ envelope.out_of_scope }}
- 数据时点与市场状态：{{ envelope.market_state }}

### 二、四段式判断
| 环节 | 内容 |
|---|---|
| 核心假设 | {{ synthesis.hypothesis }} |
| 支持证据 | {{ synthesis.evidence_refs }} |
| 反证（最薄弱假设） | {{ synthesis.counter_evidence }} |
| 置信度上限 | {{ counter_evidence.confidence_cap }} |
| 失效条件 | {{ synthesis.invalidation_conditions }} |

### 三、一票否决项检查
{{ synthesis.veto_checks }}

{% if not synthesis.veto_checks.triggered and counter_evidence.confidence_cap not in ["weak", "invalid"] %}
### 四、适配度结论（非投资建议）
- 对 {{ synthesis.suitable_for }} 的适配度：{{ synthesis.adaptability }}
- 不适合：{{ synthesis.unsuitable_for }}
- 风险等级 / 持有期：{{ synthesis.risk_level }} / {{ synthesis.horizon_fit }}
{% else %}
### 四、结论降级说明（已抑制适配度分档）
- 置信度上限：`{{ counter_evidence.confidence_cap }}`，当前触发一票否决或置信度不足，按 `judgment/framework.md` 不输出星级与适配度分档，仅关注失效条件与观测指标。
{% endif %}

### 五、条件化关注框架
> 以"若 X 出现则本结论需重估"的形式给出可观测量，不给操作指令。

{{ synthesis.invalidation_conditions }}

### 六、机构观点引用（仅证据，不作结论）
{% for r in synthesis.opinion_refs %}
- {{ r.institution }} · {{ r.published_at }} · {{ r.title }} — {{ r.claim }}（非一手来源，需核实原文）
{% endfor %}

### 七、决策记录（v2.0 校准用）
- 记录 ID：{{ synthesis.decision_log_ref }}
- 待季度回看项：{{ synthesis.invalidation_conditions }}

### 八、数据缺口、来源分歧与质量标记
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
