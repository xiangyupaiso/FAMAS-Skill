# 工作流 YAML 规范（DSL）

> 工作流只声明「做什么 + 按什么顺序 + 输出成什么」，**不含执行流程、能力定义、字段定义、合规条款**。这四类内容分别归 `core/orchestrator.md`、`capabilities/`、`contracts/`、`policies/`。

## 顶层字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 与文件路径一致（如 `core/a_single_fund`），被 `core/router.md` 引用 |
| `version` | 是 | 工作流定义版本 |
| `name` | 是 | 人类可读名称 |
| `category` | 是 | `core` / `asset-classes` / `lifecycle` / `events` / `research` / `data-quality` / `judgment` |
| `intent` | 是 | 意图词数组，作为 `core/router.md` 第二节路由表的单一事实源（修改后运行 `python tools/sync_router.py` 同步） |
| `inputs` | 是 | 参数定义，含 `type` / `required` / `default` |
| `required_any_of` | 否 | 可选条件必填参数组（二维数组，组内为「且」`+`，组间为「或」），用于接受多组替代入参的工作流（如 `events/alert_reassessment` 的 `[[alert_id], [fund_code, alert_type]]`、`research/sponsor_concentration` 的 `[[holdings], [sponsor]]`） |
| `defaults` | 否 | 阈值与窗口等可调参数，用户可覆盖 |
| `steps` | 是 | 步骤数组，类型见 `core/orchestrator.md` |
| `render` | 是 | `templates/` 下的模板名（不含扩展名） |
| `runtime_blocks` | 否 | 运行时注入的契约块列表（如 `alert`、`decision_log`），须在 `contracts/famas.contract.json` 中标明 `runtime_supplied: true` |
| `scheduler` | 否 | 仅监控型工作流使用，指向 `triggers/rules.yaml` |
| `notes` | 否 | 设计说明与 v1 对应关系 |

## steps 合法类型

```
- use: <capability_id>               # 调用已登记能力
  with: {param: "$inputs.xxx"}       # 可选参数覆盖
- parallel: [<capability_id>, ...]   # 并行，内部不得互相依赖
- conditional:
    when: "<简单条件表达式>"
    use: <capability_id>
- branch:
    cases: [{"when": "...", "use": "..."}]
    default: <capability_id>
- loop:
    over: "$inputs.holdings"
    use: <capability_id>
    with: {param: "..."}             # 可选，透传给每次迭代的参数
    as: <结果别名>
- include:
    workflow: <workflow_id>
    with: {参数覆盖}
```

## 变量引用规则

- 仅允许使用 `$inputs.<name>`、`$steps[.<step_id>[.<field>]]`、`$runtime.<key>` 三类变量引用（以及由它们组成的列表字面量如 `"[$inputs.held_fund, $inputs.candidate_fund]"`）
- 标量（`string` / `number` / `integer` / `boolean`）与 `list` 类型的 `$inputs` **禁止点号解引用**；`$steps.<step_id>.<field>` 的 `<field>` 必须在 `contracts/famas.contract.json` 中存在且禁止深层点号解引用
- `$runtime.<key>` 必须使用 `core/orchestrator.md` 第四节已登记的运行时上下文键（如 `$runtime.as_of`、`$runtime.latest_annual_period`、`$runtime.resolved_alert_fund_code` 等）

## 硬性规则

1. 每个 `use` 必须存在于 `core/capability-registry.yaml`，否则编排器拒绝执行
2. `synthesis` 若出现，必须是**最后一个业务步骤**（其后只能有 `render`）
3. `render` 必须存在于 `templates/`；缺失时回退 `decision_memo` 并说明
4. 不得在 YAML 中写厂商工具名、端点、密钥
5. 不得在 YAML 中定义字段或改写合规条款
6. `include` 展开后不得成环
7. 阈值类参数一律放 `defaults`，便于用户覆盖，不硬编码在条件表达式里
8. 条件表达式只允许简单比较与逻辑组合，不执行任意代码
9. 凡调用 `synthesis` 的工作流，必须在其正前方显式声明无条件顶层 `devils_advocate` 步骤（不得仅置于 `conditional` / `branch` / `parallel` / `loop` 内）；纯计算型工作流若想跳过 `devils_advocate`，必须省略 `synthesis` 只走事实层
10. 判断层工作流（`category: judgment`）必须产出 `counter_evidence` 与 `synthesis`，其 `render` 模板必须同时呈现四段式字段（`synthesis.hypothesis`、`synthesis.evidence_refs`、`synthesis.counter_evidence`、`synthesis.invalidation_conditions`）与置信度上限（`counter_evidence.confidence_cap`）
11. `include` 展开时，被调用工作流的 `devils_advocate`、`synthesis` 与 `render` 自动跳过（见 `core/orchestrator.md` 第 10 条），保证全 DAG 至多一个反证引擎与一个综合层
12. **逐工作流模板绑定**：工作流展开 `include` 后的产出契约块（能力 `outputs` 并上显式声明的 `runtime_blocks`）必须覆盖其 `render` 模板中全部无条件引用的契约块；模板中无条件引用的 `envelope.inputs.<key>` 必须在该工作流的 `inputs` 中声明（详见 `templates/_render.md`）

## 临时拼装

用户指定部分维度时，编排器按 `core/orchestrator.md` 第三节裁剪本 DAG，**不生成新文件**。同一组合反复出现时才提升为正式工作流。

## 场景清单（29 条）

| 分类 | 工作流 |
|---|---|
| core (5) | `a_single_fund` `b_screen` `c_portfolio` `d_monitor` `e_compare` |
| asset-classes (3) | `etf_deep_dive` `bond_analysis` `money_market_check` |
| lifecycle (4) | `suitability_check` `fund_replacement` `goal_backsolve` `periodic_review` |
| events (5) | `quarterly_holdings_review` `alert_reassessment` `corporate_action_impact` `manager_change_impact` `periodic_report_deep_read` |
| research (7) | `share_class_breakeven` `pseudo_diversification` `skill_vs_luck` `sponsor_concentration` `manager_narrative_drift` `report_consistency_check` `sip_backtest` |
| data-quality (2) | `cross_source_verify` `provenance_audit` |
| judgment (3) | `thesis_challenge` `quarterly_calibration` `institutional_evidence` |
