# Core — 意图路由表

> 唯一职责：把用户的一句话变成 `workflow_id + 参数 + lens`。本文件不含执行流程、不含合规条款。

## 一、路由优先级

1. 用户显式点名工作流 ID 或命令（如 `/famas a_single_fund`）→ 直接命中
2. 意图词命中下表 → 取匹配度最高的一条
3. 复合意图 → 拆成多条工作流按序执行（见第三节）
4. 无法命中 → 尝试临时拼装；仍不成立则明确说明"该场景尚未定义"

## 二、意图 → 工作流映射

| workflow_id | 意图词 / 触发语 | 必填参数 | 分类 |
|---|---|---|---|
| `core/a_single_fund` | 分析基金、基金评级、这只基金怎么样、深度分析、看看某只基金 | `fund_code` | 核心 |
| `core/b_screen` | 筛选基金、找基金、哪只基金、科技主题、红利低波 | `preference` | 核心 |
| `core/c_portfolio` | 诊断持仓、组合诊断、再平衡、持仓体检、我的组合怎么样 | `holdings` | 核心 |
| `core/d_monitor` | 监控基金、基金预警、异动提醒、设置巡检、帮我盯着 | `watchlist` | 核心 |
| `core/e_compare` | 基金对比、横向对比、对比这几只基金、多基金对比、哪只更合适 | `fund_codes` | 核心 |
| `asset-classes/bond_analysis` | 债基分析、纯债基金、固收+、二级债基、久期、信用评级、债基杠杆、可转债风险 | `fund_code` | 资产类别 |
| `asset-classes/etf_deep_dive` | ETF 分析、场内 ETF、折溢价率、跟踪误差、ETF 流动性、指数基金评估 | `fund_code` | 资产类别 |
| `asset-classes/money_market_check` | 货币基金、货基体检、七日年化、万份收益、影子定价偏离度、现金管理 | `fund_code` | 资产类别 |
| `lifecycle/fund_replacement` | 要不要换基金、换成哪只、替换评估、赎回换仓成本、和现持仓比 | `held_fund` + `candidate_fund` + `hold_period` | 生命周期 |
| `lifecycle/goal_backsolve` | 教育金、养老金、20 年后要用、目标反推、攒够 X 万 | `goal` + `horizon` + `risk_profile` | 生命周期 |
| `lifecycle/periodic_review` | 定期复查、季度体检、订阅复查、每月看一次、和上次比 | `holdings` | 生命周期 |
| `lifecycle/suitability_check` | 我适合买吗、定投适配、风险测评、能不能配、适不适合我 | `fund_code` + `investor_profile` | 生命周期 |
| `events/alert_reassessment` | 预警之后怎么办、重新评估、异动影响、要不要调整、这个预警严重吗 | `alert_id` 或 `fund_code` + `alert_type` | 事件 |
| `events/corporate_action_impact` | 分红、拆分、限购、暂停申购、大额赎回条款、公告影响 | `fund_code` + `event_type` | 事件 |
| `events/manager_change_impact` | 经理换了、基金经理离职、新增共管、共管解除、换人影响 | `fund_code` + `change_event` | 事件 |
| `events/periodic_report_deep_read` | 读季报、读半年报、中期报告、读年报、基金报告、定期报告、这份报告讲了什么 | `fund_code` + `report_type` + `report_period` | 事件 |
| `events/quarterly_holdings_review` | 季报解读、年报解读、重仓变化、经理说了什么做了什么、持仓变动 | `fund_code` + `report_period` | 事件 |
| `research/manager_narrative_drift` | 说的和做的一致吗、管理人表述、叙事漂移、上期说的现在还算数吗、风格说法变了 | `fund_code` | 深度研究 |
| `research/pseudo_diversification` | 伪分散、看着分散其实集中、真实相关性、持仓穿透、是不是买重了 | `holdings` | 深度研究 |
| `research/report_consistency_check` | 有没有超仓位、符合合同吗、条款一致性、港股通权限用了吗、基准偏离、合规核对 | `fund_code` + `report_period` | 深度研究 |
| `research/share_class_breakeven` | A 类还是 C 类、场内 ETF 还是场外联接、持有多久划算、份额选择 | `fund_codes` + `horizon` | 深度研究 |
| `research/sip_backtest` | 定投回测、定投测算、每月定投、定投 XIRR、定投收益率、定投最大浮亏 | `fund_code` + `sip_schedule` | 深度研究 |
| `research/skill_vs_luck` | 运气还是能力、超额稳不稳、基准换一个还成立吗、业绩归因稳健性 | `fund_code` | 深度研究 |
| `research/sponsor_concentration` | 同一家基金公司、管理人集中度、迷你基金、清盘风险扫描 | `holdings` 或 `sponsor` | 深度研究 |
| `data-quality/cross_source_verify` | 数据对不上、两个平台数字不一样、核对一下、多源校验、检查一下数据源 | 无（全部可选） | 数据质量 |
| `data-quality/provenance_audit` | 这个数字哪来的、报告溯源、出处审计、可信吗、数据可靠吗 | `report_ref` | 数据质量 |
| `judgment/institutional_evidence` | 研报怎么说、关键假设、机构观点、假设表回溯、卖方观点核对、假设变了吗 | `fund_code` + `question` | 判断层 |
| `judgment/quarterly_calibration` | 季度复盘、之前判断对不对、校准、决策日志、回看一下历史结论 | `decision_log_refs` + `review_period` | 判断层 |
| `judgment/thesis_challenge` | 这个结论靠谱吗、压力测试、找反证、最薄弱假设、挑战一下这个判断、换个角度看 | `fund_code` | 判断层 |

## 三、资产类别路由画像（渐进披露与主链路隔离）

当用户仅给出单只基金代码（如“分析一下 510300”“看看 000171”）而未明确指定品类工作流时，路由器先通过轻量 `fund_classification` 识别资产类别，再分流至对应品类工作流：

| 资产类别（`fund_classification`） | 路由目标 | 专属事实能力 | 隔离原则 |
|---|---|---|---|
| 主动权益 / 偏股混合 / 灵活配置 | `core/a_single_fund` | `performance_metrics` + `cost_model` + `people` | **零加载** `workflows/asset-classes/` 下非权益能力规格 |
| 场内 ETF / 指数基金 | `asset-classes/etf_deep_dive` | `etf_mechanics` + `cost_model` | 仅按需加载 ETF 机制字段 |
| 纯债 / 一级债基 / 二级债基 / 固收+ | `asset-classes/bond_analysis` | `fixed_income_risk` + `macro_context` | 仅按需加载固收久期/评级/杠杆/转债字段 |
| 货币市场基金 | `asset-classes/money_market_check` | `money_market_profile` | 仅按需加载货基七日年化/万份收益/影子定价字段 |

- 调用 `core/a_single_fund` 或 `core/b_screen` 分析主动权益基金时，编排器不得加载 `workflows/asset-classes/` 下的非权益能力规格，保持原有渐进披露上下文预算。

## 四、复合意图拆解

- "帮我对比这 3 只，但只看费率和经理稳定性" → 直接命中 `core/e_compare`（无需 `preference` 参数），通过 `dimensions: ["cost", "people"]` 裁剪对比维度。
- "分析 020712 然后放进我的组合看看" → `core/a_single_fund` → `core/c_portfolio`，前者的输出作为后者 `holdings` 的补充输入。
- "上次那个预警，重新评估一下" → `events/alert_reassessment` 内部 `include: core/a_single_fund`，实现告警→重评估闭环。
- "把这份年报读了，再帮我压力测试一下里面的说法" → `events/periodic_report_deep_read` → `judgment/thesis_challenge`，管理人表述作为待检验假设进入反证引擎。

拆解后按序执行，每一步的输入输出以 `contracts/famas.contract.json` 为唯一契约。

## 五、参数抽取与追问

- `fund_code`：6 位数字；用户给名称时先经 `data/gateway.md` 的标识解析，无法确定则追问代码
- `fund_codes`：2–5 只 6 位基金代码列表，供 `core/e_compare` 或 `research/share_class_breakeven` 使用
- `sip_schedule`：定投计划（每期金额、定投频率、起止区间、扣款日）；缺失起止区间或金额时一次追问补齐，不自行假设
- `holdings`：代码 + 权重，权重合计应为 100%；缺失时追问，不默认等权
- `investor_profile`：风险等级、投资期限、资金属性（一次性/定投）、可承受回撤；缺失时**一次问完**，不逐轮挤牙膏
- `report_type`：`quarterly` / `interim` / `annual`；用户只说"报告"时追问类型，**不默认按季报处理**
- `report_period`：`YYYYQn` / `YYYYH1` / `YYYY`，与 `report_type` 一致
- `horizon`：持有期，单位统一为年
- `lens`：可选，默认 `retail`；可取值见 `capabilities/synthesis.md`

## 六、歧义处理

| 情况 | 处理 |
|---|---|
| "科技基金怎么样" | 可能命中 `core/b_screen`（找科技基金）或 `core/a_single_fund`（分析某只）→ 给出两个候选让用户选 |
| "帮我看看我的基金" | 有持仓列表 → `core/c_portfolio`；只有单只代码 → 按资产类别路由画像分流；都没有 → 追问 |
| 命中多条且无优先级 | 列出候选，不猜测、不默认第一条 |

## 七、禁止

- 不得在路由阶段给出任何分析结论
- 不得因为"看起来像"就把基金名称当成基金代码
- 不得静默忽略用户指定的维度裁剪要求
