# 模板渲染规则

> 模板**只负责渲染**，不定义字段、不写计算口径、不写合规条款。所有占位符必须对应 `contracts/famas.contract.json` 中的字段。

## 语法

- `{{ block.field }}` — 契约字段
- `{{ envelope.* }}` — 信封字段（workflow_id、generated_at、missing_fields…）
- `{{ provenance(block.field) }}` — 渲染为 "来源：X · 时点：Y · 等级：Z"
- `{% if %}` / `{% for %}` — 仅条件与循环，不做运算
- `{{ fixed_disclaimer }}` — 固定免责声明，**逐字取自 `policies/compliance.md` 第四节**

## 强制段落（所有模板）

```
1. 数据说明（来源、时点、等级口径）
2. 核心风险提示（必须在综合结论之前）
3. 正文
4. 数据缺口、来源分歧与质量标记（即使为空也要写"无分歧 / 无质量标记"或显式列出）
5. 固定免责声明（逐字、末尾）
```

## 规则

| # | 规则 |
|---|---|
| R1 | 任何数值占位符渲染时必须同时输出 `provenance()`；缺 provenance 则渲染为「数据未覆盖」 |
| R2 | `estimated: true` 的字段渲染时追加「（估算）」 |
| R3 | `second_hand: true` 追加「非一手来源，需核实原文」 |
| R4 | `missing_fields` 非空时，在正文对应位置标「该维度数据未覆盖」，不得留白 |
| R5 | `source_conflicts` 非空时，渲染成「来源分歧」表，列字段、口径、冲突类型、各来源取值（含时点与等级）、容差判定与处置方式；为空时显式写「无分歧」 |
| R6 | 模板不得包含评价性措辞、交易信号或投资建议性措辞 |
| R7 | 渲染完成后由 Core 执行 `policies/compliance.md` 输出前检查清单 |
| R8 | **逐工作流契约块绑定**：模板中无条件引用的契约块，必须由每个指定该 `render` 的工作流（含 `include` 展开与显式 `runtime_blocks`）产出；仅部分工作流产出的块必须用 `{% if <block> %}...{% endif %}` 条件包裹 |
| R9 | **输入与循环字段契约化**：模板引用 `{{ envelope.inputs.<key> }}` 时，无条件引用须在全部消费该模板的工作流 `inputs` 中声明，条件引用（`{% if envelope.inputs.<key> %}`）须至少在一个消费工作流中声明；运行期元数据一律定义在 `envelope.properties`；`{% for var in collection %}` 的元素属性须在 `contracts/famas.contract.json` 的 `item_fields`、`items_block` 或 `$defs` 中声明 |
| R10 | **判断层合规**：被 `category: judgment` 工作流指定的模板，必须同时引用四段式字段（`synthesis.hypothesis`、`synthesis.evidence_refs`、`synthesis.counter_evidence`、`synthesis.invalidation_conditions`）与 `counter_evidence.confidence_cap` |
| R11 | `data_quality_flags` 非空时，渲染成「数据质量标记」表，列标记类型（`flag_type`）、字段（`field`）、说明（`detail`）与处置动作（`action_taken`）；为空时显式写「无质量标记」 |

## 模板索引

| 模板 | 用途 | 主要消费方 |
|---|---|---|
| `rating_card.md` | 综合评级卡 | `core/a_single_fund` |
| `screening_report.md` | 筛选 / 对比报告 | `core/b_screen`、`research/share_class_breakeven`、`research/sponsor_concentration` |
| `portfolio_diagnosis.md` | 组合诊断报告 | `core/c_portfolio`、`lifecycle/periodic_review`、`research/pseudo_diversification` |
| `alert_report.md` | 监控预警报告 | `core/d_monitor` |
| `decision_memo.md` | 四段式决策备忘（四段式框架） | `data-quality/cross_source_verify`、`data-quality/provenance_audit`、`events/alert_reassessment`、`events/corporate_action_impact`、`events/manager_change_impact`、`events/quarterly_holdings_review`、`judgment/institutional_evidence`、`judgment/thesis_challenge`、`lifecycle/fund_replacement`、`lifecycle/goal_backsolve`、`lifecycle/suitability_check`、`research/manager_narrative_drift`、`research/skill_vs_luck` |
| `periodic_report_memo.md` | 定期报告阅读备忘（季报/半年报/年报） | `events/periodic_report_deep_read`、`research/report_consistency_check` |
| `calibration_report.md` | 决策日志季度校准报告 | `judgment/quarterly_calibration` |
| `field_probe.md` | 新增数据源标准探针记录模板（归档至 `runs/<YYYY-MM-DD>/field_probe_<provider>.md`） | `SETUP.md` §5.2（非工作流 `render` 模板，用于实测探针归档） |
