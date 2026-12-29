# 判断层压力测试备忘 — 示例蓝筹精选混合（005827）

> 工作流：`judgment/thesis_challenge` · 生成时点：2026-11-10 · 离线黄金回归样例

### 核心风险提示（前置）

- 本备忘仅作判断层反证检验与失效条件记录，不构成投资建议。
- 本轮反证检查命中来源身份一票否决（`cross_document_recall`），本轮结论强度为 `invalid`，按框架不输出星级或适配度分档。

### 一、四段式综合判断

- **核心假设（`hypothesis`）**：原论点假设该基金凭借低换手集中持股持续跑赢业绩比较基准（生效日 2020-09-05，已做版本核对）。
- **证据引用（`evidence_refs`）**：`fund_profile.benchmark`、`performance_metrics.alpha`（来源：模拟一手公告与持牌数据商 · 2026-11-10 · 置信度 L1/L2）。
- **反证与替代解释（`counter_evidence`）**：已完成六类反证模式（① 样本期、② 基准敏感、③ 风格漂移、④ 规模容量、⑤ 持有人结构、⑥ 来源身份）逐类排查；其中 ⑥ 来源身份发现待核验文本存在跨文档误召回（`rejected_cross_document`），目标基金 §4.4 章节标记 `not_retrievable`。
- **失效条件（`invalidation_conditions`）**：在补齐经 `document_title_match` 校验的一手管理人运作说明前，原论点不成立；若连续 4 个季度相对合同基准与替代基准双跑输，原假设彻底失效。

### 二、结论强度与数据说明

- `confidence_cap = invalid`（不输出星级或适配度分档）。
- `missing_fields`（数据缺口）：`manager_strategy_text`（目标基金 §4.4 检索不可达）
- `source_conflicts`（来源分歧）：无分歧

---

本报告仅作信息整理与适配度分析，不构成投资建议。基金过往业绩不预示未来表现。市场有风险，投资需谨慎。
