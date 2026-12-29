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
4. 数据缺口与来源分歧（即使为空也要写"无"或显式列出）
5. 固定免责声明（逐字、末尾）
```

## 规则

| # | 规则 |
|---|---|
| R1 | 任何数值占位符渲染时必须同时输出 `provenance()`；缺 provenance 则渲染为「数据未覆盖」 |
| R2 | `estimated: true` 的字段渲染时追加「（估算）」 |
| R3 | `second_hand: true` 追加「非一手来源，需核实原文」 |
| R4 | `missing_fields` 非空时，在正文对应位置标「该维度数据未覆盖」，不得留白 |
| R5 | `source_conflicts` 非空时，渲染成「来源分歧」表，列全部来源与取值 |
| R6 | 模板不得包含评价性措辞、交易信号或投资建议性措辞 |
| R7 | 渲染完成后由 Core 执行 `policies/compliance.md` 输出前检查清单 |
| R8 | **逐工作流契约块绑定**：模板中无条件引用的契约块，必须由每个指定该 `render` 的工作流（含 `include` 展开与显式 `runtime_blocks`）产出；仅部分工作流产出的块必须用 `{% if <block> %}...{% endif %}` 条件包裹 |
| R9 | **输入与循环字段契约化**：模板引用 `{{ envelope.inputs.<key> }}` 时，无条件引用须在全部消费该模板的工作流 `inputs` 中声明，条件引用（`{% if envelope.inputs.<key> %}`）须至少在一个消费工作流中声明；运行期元数据一律定义在 `envelope.properties`；`{% for var in collection %}` 的元素属性须在 `contracts/famas.contract.json` 的 `item_fields` 或 `items_block` 中声明 |
| R10 | **判断层合规**：被 `category: judgment` 工作流指定的模板，必须同时引用四段式字段（`synthesis.hypothesis`、`synthesis.evidence_refs`、`synthesis.counter_evidence`、`synthesis.invalidation_conditions`）与 `counter_evidence.confidence_cap` |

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

## 确定性 HTML 可视化渲染与 PDF 导出

全部 7 类报告渲染模板与 24 条工作流均可将符合 `contracts/famas.contract.json` 的运行产物 JSON（含 `envelope` 与 `blocks`）及可选 Markdown 正文，通过零重依赖的 `tools/render_report.py` 确定性渲染为单文件离线可用 HTML，并支持打印级 A4 PDF 导出：

```bash
# 按 workflow_id 自动映射模板生成单文件 HTML，并默认联动 tools/check_report.py 合规闸
python tools/render_report.py run_output.json -o report.html

# 显式指定模板、附加 Markdown 正文，并在宿主具备无头浏览器时同步导出 A4 PDF
python tools/render_report.py run_output.json -o report.html \
  --template periodic_report_memo \
  --markdown report.md \
  --pdf report.pdf \
  --strict
```

- 渲染器内置纯 Python 内联 SVG 图表引擎（业绩对比条图、净值回撤折线图、前十大重仓与行业水平条图、资产配置占比图、相关性矩阵热力图），无外部 CDN 依赖；缺失维度自动渲染「该维度数据未覆盖」。
- 所有动态文本严格转义，R1–R7 规则、`confidence_cap = weak/invalid` 隐去星级与适配度分档约束以及交付卫生检查（防本地路径泄露、防无溯源图表块）均在渲染出口自动强制执行。
