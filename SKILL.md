---
name: "famas"
description: "FAMAS 基金分析决策支持系统唯一入口。分析基金、基金评级、筛选基金、对比基金、诊断持仓、组合再平衡、基金监控预警、定投适配、换基金评估、份额选择、读季报/半年报/年报、研报观点核对、结论压力测试、季度校准、多源数据校验时，统一使用本技能。"
license: "MIT"
compatibility: "Works with any Agent Harness supporting the standard SKILL.md convention (Claude Code, Codex CLI, Cursor, ZCode, WorkBuddy, Qwen Office, TRAE); optional Python 3.10+ with PyYAML for local validation scripts."
metadata:
  version: "2.0.0"
  argument_hint: "[自然语言描述你的基金分析需求]"
  repository: "https://github.com/xiangyupaiso/FAMAS-Skill"
---

# FAMAS — 唯一 Skill 入口

这是 FAMAS 的**唯一 Skill 入口**，平台无关。适用于任何支持标准 `SKILL.md` 约定的 Agent Harness（ZCode、WorkBuddy、千问办公、Claude Code、Codex CLI、TRAE 等）。

本文件**只做入口接入**，不含分析流程、能力定义或合规条款。全部执行逻辑的唯一定义处是 [`core/SKILL.md`](core/SKILL.md)。

## 执行指令

1. 读取仓库根目录下的 `core/SKILL.md`（相对于本文件为 `core/SKILL.md`）。
2. 严格按 `core/SKILL.md` 的「加载顺序」与「执行协议」执行。
3. 意图判定读 `core/router.md`；命中的工作流从 `workflows/` 读取；能力定义从 `capabilities/` 读取。
4. 交付前必须按 `policies/compliance.md` 完成输出前检查，并让渲染产物通过 `tools/check_report.py` 输出闸。

## 约束

- 不得在本文件复制、改写或缓存 core 的流程
- 不得绕过 core 直接调用 `capabilities/`
- 不得在本文件放置数据源配置或密钥
- 本 Skill 不代用户登录、不持有密钥；MCP 授权由宿主客户端完成（见 `SETUP.md`）

> 完整文档见仓库根 `README.md`；MCP 登录引导见 `SETUP.md`；v1 迁移见 `MIGRATION.md`。

---

> 本报告仅作信息整理与适配度分析，不构成投资建议。基金过往业绩不预示未来表现。市场有风险，投资需谨慎。
