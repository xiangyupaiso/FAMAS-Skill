---
name: "famas"
version: "2.0.0"
description: "FAMAS 基金分析决策支持系统唯一入口。分析基金、基金评级、筛选基金、对比基金、诊断持仓、组合再平衡、基金监控预警、定投适配、换基金评估、份额选择、读季报/半年报/年报、研报观点核对、结论压力测试、季度校准、多源数据校验时，统一使用本技能。"
argument-hint: "[自然语言描述你的基金分析需求]"
---

# FAMAS — 唯一 Skill 入口

这是 FAMAS 的**唯一 Skill 入口**，平台无关。适用于任何支持标准 `SKILL.md` 约定的 Agent Harness（ZCode、WorkBuddy、千问办公、Claude Code、Codex CLI、TRAE 等）。

本文件**只做入口接入**，不含分析流程、能力定义或合规条款。全部执行逻辑的唯一定义处是 [`core/SKILL.md`](core/SKILL.md)。

## 执行指令

### 默认路径（支持 Shell 的宿主 — 一跳编译执行包）

1. **识别工作流**：根据用户需求确定 `workflow_id`；如需查看全部 24 条工作流的触发词与必填参数，运行：
   ```bash
   python3 tools/resolve_workflow.py --list-workflows
   ```
2. **一跳编译执行包**：运行离线上下文编译器，一次性获取展开后的 DAG、必填参数、最小语义字段子集、裁剪后契约块、取数护栏、合规硬约束与渲染模板路径（无需再逐个预读全部核心脚手架文档）：
   ```bash
   python3 tools/resolve_workflow.py <workflow_id>
   # 若用户仅关注部分维度（临时拼装），追加 --capabilities：
   python3 tools/resolve_workflow.py <workflow_id> --capabilities cost_model,people
   # 如需机器可读 JSON：追加 --format json
   ```
3. **按包执行与过闸**：仅按需读取执行包中列出的 `capabilities/*.md` 与目标 `templates/<render>.md`，完成取数、判断与渲染；交付前必须按 `policies/compliance.md` 完成输出前检查，并让渲染产物通过 `tools/check_report.py` 输出闸。

### 静态回退路径（无 Shell 环境的纯对话宿主）

若当前宿主不支持命令行执行，回退至静态按需加载流程：

1. 读取仓库根目录下的 `core/SKILL.md`（相对于本文件为 `core/SKILL.md`）。
2. 严格按 `core/SKILL.md` 的「加载顺序」与「执行协议」按需读取 `core/router.md`、命中工作流 `workflows/` 与对应 `capabilities/`。
3. 交付前必须按 `policies/compliance.md` 完成输出前检查，并在具备执行环境时通过 `tools/check_report.py` 输出闸。

## 约束

- 不得在本文件复制、改写或缓存 core 的流程
- 不得绕过 core 直接调用 `capabilities/`
- 不得在本文件放置数据源配置或密钥
- 本 Skill 不代用户登录、不持有密钥；MCP 授权由宿主客户端完成（见 `SETUP.md`）

> 完整文档见仓库根 `README.md`；MCP 登录引导见 `SETUP.md`；v1 迁移见 `MIGRATION.md`。

---

> 本报告仅作信息整理与适配度分析，不构成投资建议。基金过往业绩不预示未来表现。市场有风险，投资需谨慎。
