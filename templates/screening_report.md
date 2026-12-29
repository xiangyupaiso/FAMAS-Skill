## 基金筛选 / 对比报告{% if universe_scan %} — {{ universe_scan.parsed_preference }}{% endif %}

**工作流**：{{ envelope.workflow_id }} · **生成时间**：{{ envelope.generated_at }}

### 数据说明
{% if universe_scan %}
- 全市场样本时点：{{ provenance(universe_scan.fund_universe) }}
- 同类划分口径：{{ universe_scan.screening_logic }}
{% endif %}
- 持仓报告期：{{ relative_compare.report_period }}（季末快照，非实时）

### 核心风险提示（前置）
- 筛选结果为**匹配度**排序，仅反映条件贴合程度，不构成配置建议
- 历史业绩、风格标签与持仓数据均存在滞后性
- {{ synthesis.key_risks }}

{% if universe_scan %}
### 一、筛选条件与样本漏斗
- 解析后的偏好：{{ universe_scan.parsed_preference }} · 范围：{{ universe_scan.scope }}
- 主/次筛选条件：{{ universe_scan.screening_logic }}
- 样本漏斗：{{ universe_scan.sample_funnel }}
- 排除条件与剔除数：{{ universe_scan.exclusion_criteria }}
- 匹配度评分权重：{{ universe_scan.match_score_weights }}

### 二、候选池
| 排名 | 基金代码 | 名称 | 匹配度 | 目标敞口占比 | 风格纯度 | 数据时点 |
|---|---|---|---|---|---|---|
{% for f in universe_scan.candidate_pool %}
| {{ f.rank }} | {{ f.fund_code }} | {{ f.fund_name }} | {{ f.match_score }} | {{ f.target_exposure }} | {{ f.style_purity }} | {{ f.as_of }} |
{% endfor %}
{% endif %}

### 三、横向对比
- 排序依据（可量化）：{{ relative_compare.ranking_basis }}
- 收益风险矩阵：{{ relative_compare.return_risk_matrix }}
- 持仓重合矩阵：{{ relative_compare.overlap_matrix }}
- 3/5 年 TCR 差额：{{ relative_compare.tcr_diff }}
- 经理稳定性：{{ relative_compare.manager_stability_matrix }}

{% if cost_model %}
### 成本临界点与规模约束
- 逐年 TCR 对比表：{{ cost_model.tcr_by_horizon_table }}
- 份额类别 / 场内场外成本临界点：{{ cost_model.breakeven_horizon }}
- 规模与阈值标记：{{ cost_model.current_scale }} · 容量标记 {{ cost_model.capacity_flag }} · 清盘线标记 {{ cost_model.liquidation_line_flag }}
- 假设参数：{{ cost_model.assumptions }}
{% endif %}

### 四、ETF 联接与同质化
{% if universe_scan %}
- 场内 ↔ 场外映射：{{ universe_scan.etf_linkage_map }}
- 伪主题 / 风格漂移标记：{{ universe_scan.pseudo_theme_flags }}
{% endif %}
- 同质化程度：{{ relative_compare.overlap_matrix }}（仅数值，不作分散性结论）

### 五、四段式判断（适配度框架）
- 核心假设：{{ synthesis.hypothesis }}
- 支持证据：{{ synthesis.evidence_refs }}
- 反证：{{ synthesis.counter_evidence }}
- 失效条件：{{ synthesis.invalidation_conditions }}

### 六、数据缺口、来源分歧与质量标记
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
