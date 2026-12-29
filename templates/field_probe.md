# `<Provider Name>`（`<provider-id>`）连接器首启自检 / 能力探测记录

> 日期：`<YYYY-MM-DD>`（`<星期 / 交易日或休市状态>`） · 对应工作流：`data-quality/cross_source_verify`（轻量模式 / 双源比对） · 目标标的：`<如 005827.OF>`
> **性质声明**：本文件是**一次性会话观测记录**，不是静态映射表。按 `data/gateway.md` 第八节，工具名一律由运行时 `tools/list` 探测，禁止写回仓库作为路由依据；**禁止写入真实端点 URL、API Key、OAuth Token 或客户凭据**。本记录仅用于沉淀「哪些语义字段当前真的取得到、可信度如何划分、跨源分歧在哪里」。

## 一、连接状态与混合可信度判定（`trust_by_source_type`）

| 项 | 结果 |
|---|---|
| 宿主连接器 / Provider ID | `<connector-name>` · `<provider-id>` · **已连接、已授权** |
| 授权方式 | `<OAuth 2.1 + PKCE / API Key / 宿主托管连接器>`（凭据由宿主保管，本仓库不存放） |
| 本轮成功调用类别 | `<如：基金档案、净值序列、持仓、财务、公告与定期报告检索等（写能力类别，不写静态工具名映射）>` |
| 返回形态 | `<如：结构化表（带 unit）/ 一手披露文档片段（title + date + doc_type + content）>` |
| 整体可信度（`trust`） | `<L1 / L2 / L3>` |
| 混合可信度判定（`trust_by_source_type`） | `<若同时返回一手披露原文与结构化接口，须声明 disclosure_original: L1 与 structured_api: L2，避免 trust_min: L1 字段被误过滤；若仅提供单一来源类型，注明原因>` |

## 二、48 个语义字段 → 实测覆盖

图例：`OK` 取到可用值 · `PARTIAL` 取到但空值/口径存疑/仅片段 · `MISS` 本轮未取到 · `N/A` 不适用或走豁免

> 使用说明：归档至 `runs/<YYYY-MM-DD>/field_probe_<provider>.md` 时，将下表每行的 `<OK / PARTIAL / MISS / N/A>` 替换为实际单一状态词（`OK`、`PARTIAL`、`MISS` 或 `N/A`），并同步更新表尾 `**统计**` 行，运行 `python tools/validate.py --strict` 自动核对 48 项总数与分项计数。

| 语义字段 | 状态 | 实测说明（含时点、口径与权限边界） |
|---|---|---|
| `fund_basic` | `<OK / PARTIAL / MISS / N/A>` | `<代码、全称、类型、成立日、管理人、托管人>` |
| `fund_classification` | `<OK / PARTIAL / MISS / N/A>` | `<分类标准、风格属性、份额类别>` |
| `benchmark` | `<OK / PARTIAL / MISS / N/A>` | `<合同基准原文、是否带生效日与变更公告（benchmark_version）>` |
| `fee_schedule` | `<OK / PARTIAL / MISS / N/A>` | `<管理费/托管费/销售服务费/申赎费分档>` |
| `holder_structure` | `<OK / PARTIAL / MISS / N/A>` | `<机构/个人持有比例、集中度、近 2 期变化>` |
| `fund_announcements` | `<OK / PARTIAL / MISS / N/A>` | `<公告列表、标题、发布日期、类型>` |
| `fund_nav_history` | `<OK / PARTIAL / MISS / N/A>` | `<历史单位/累计/复权净值窗口、频率、场外/场内通道说明>` |
| `fund_nav` | `<OK / PARTIAL / MISS / N/A>` | `<最新净值及交易状态/休市快照标注>` |
| `index_quotes` | `<OK / PARTIAL / MISS / N/A>` | `<基准指数/风格指数行情快照或序列>` |
| `peer_nav` | `<OK / PARTIAL / MISS / N/A>` | `<同类基金净值序列及分类口径>` |
| `holdings` | `<OK / PARTIAL / MISS / N/A>` | `<季报/半年报/年报持仓明细与 report_period>` |
| `turnover_history` | `<OK / PARTIAL / MISS / N/A>` | `<历史换手率与年化/半年口径>` |
| `scale_history` | `<OK / PARTIAL / MISS / N/A>` | `<历史资产净值与份额变化序列（注意单位核验）>` |
| `trading_costs` | `N/A` | `assumption-driven`，按合规约束不输出无依据估算 |
| `fund_universe` | `<OK / PARTIAL / MISS / N/A>` | `<全市场基金筛选与样本量>` |
| `etf_linkage` | `<OK / PARTIAL / MISS / N/A>` | `<场内 ETF 与场外联接映射、流动性与费率>` |
| `manager_roster` | `<OK / PARTIAL / MISS / N/A>` | `<在任经理名单与逐人任职起止日>` |
| `manager_history` | `<OK / PARTIAL / MISS / N/A>` | `<历史管理产品、共管与离任记录>` |
| `manager_performance` | `<OK / PARTIAL / MISS / N/A>` | `<各任职区间业绩与回撤（须带窗口）>` |
| `macro_rates` | `<OK / PARTIAL / MISS / N/A>` | `<利率/国债收益率曲线及指标级权限情况>` |
| `macro_fx` | `<OK / PARTIAL / MISS / N/A>` | `<人民币汇率走势与窗口>` |
| `style_index` | `<OK / PARTIAL / MISS / N/A>` | `<大盘/小盘、价值/成长风格指数相对强度>` |
| `policy_text` | `<OK / PARTIAL / MISS / N/A>` | `<监管/宏观政策原文或二手转述标注>` |
| `research_reports` | `<OK / PARTIAL / MISS / N/A>` | `<研报全文或摘录（二手须标 L3 + second_hand，仅作 opinion_ref）>` |
| `assumption_tables` | `<OK / PARTIAL / MISS / N/A>` | `<研报关键假设表及版本日期>` |
| `corporate_actions` | `<OK / PARTIAL / MISS / N/A>` | `<分红/拆分/限购/暂停申购等公司行动公告>` |
| `dividend_history` | `<OK / PARTIAL / MISS / N/A>` | `<历史分红记录（注意区分无分红与 null/无数据）>` |
| `portfolio_input` | `N/A` | `用户输入字段，非外部取数` |
| `periodic_report_full` | `<OK / PARTIAL / MISS / N/A>` | `<定期报告原文/章节检索可达性及 document_title_match 校验结果>` |
| `manager_commentary` | `<OK / PARTIAL / MISS / N/A>` | `<管理人运作分析与后市展望（未命中标 not_retrievable，误召回标 rejected_cross_document）>` |
| `portfolio_report` | `<OK / PARTIAL / MISS / N/A>` | `<报告内资产组合与原始行业分类口径>` |
| `financial_statements` | `<OK / PARTIAL / MISS / N/A>` | `<资产负债表/利润表/净值变动表及是否经审计>` |
| `auditor_opinion` | `<OK / PARTIAL / MISS / N/A>` | `<年报审计意见与会计师事务所（季报标 N/A）>` |
| `report_holder_changes` | `<OK / PARTIAL / MISS / N/A>` | `<报告期份额变动与机构占比变化>` |
| `material_events` | `<OK / PARTIAL / MISS / N/A>` | `<重大事项、关联交易、诉讼、处罚与治理变更>` |
| `report_fee_detail` | `<OK / PARTIAL / MISS / N/A>` | `<报告内计提费用明细（与 fee_schedule 交叉核验）>` |
| `prospectus_terms` | `<OK / PARTIAL / MISS / N/A>` | `<招募说明书/基金合同投资范围与组合限制原文>` |
| `narrative_history` | `<OK / PARTIAL / MISS / N/A>` | `<跨期管理人表述序列（用于叙事漂移检验）>` |
| `etf_iopv_premium` | `<OK / PARTIAL / MISS / N/A>` | `<场内 ETF 盘中/收盘 IOPV 折溢价率与历史分位>` |
| `tracking_error_metrics` | `<OK / PARTIAL / MISS / N/A>` | `<ETF / 指数基金年化跟踪误差与日均跟踪偏离度>` |
| `intraday_liquidity` | `<OK / PARTIAL / MISS / N/A>` | `<场内 ETF 日均成交额、换手率与买卖价差>` |
| `bond_duration_convexity` | `<OK / PARTIAL / MISS / N/A>` | `<债基修正久期、麦考利久期与凸性（区分披露与估算）>` |
| `credit_rating_distribution` | `<OK / PARTIAL / MISS / N/A>` | `<持仓债券信用评级分布与利率债/信用债占比>` |
| `bond_leverage_repo` | `<OK / PARTIAL / MISS / N/A>` | `<债基总资产/净资产杠杆率与正回购占比>` |
| `bond_static_ytm_cb` | `<OK / PARTIAL / MISS / N/A>` | `<组合静态 YTM、可转债占比与加权转股溢价率>` |
| `mmf_yield_metrics` | `<OK / PARTIAL / MISS / N/A>` | `<货币基金七日年化收益率与每万份已实现收益>` |
| `mmf_shadow_deviation` | `<OK / PARTIAL / MISS / N/A>` | `<货币基金影子定价偏离度与组合平均剩余期限>` |
| `sip_schedule_input` | `N/A` | `用户输入定投计划参数，非外部取数` |

**统计**：OK `<n>` · PARTIAL `<n>` · MISS `<n>` · N/A `<n>`（共 48）。

## 三、跨源交叉校验与分歧样例（`source_conflicts`）

> 对应工作流：`workflows/data-quality/cross_source_verify.yaml`。按 `policies/source-trust.md` 第三节：先对齐统计周期、复权方式、单位、份额类别与报告期；口径一致仍不一致则写入 `source_conflicts`，按 L1 > L2 > L3 呈现，同等级并列展示、不静默取一。

| 语义字段 | 目标基金 | 口径对齐项（周期/复权/单位/报告期） | 源 A（如 `wind-alice`）取值与 provenance | 源 B（`<provider-id>`）取值与 provenance | 是否构成 `source_conflicts` | 处理结论 |
|---|---|---|---|---|---|---|
| `<如 fund_nav>` | `<005827.OF>` | `<交易日 / 单位净值 / 元>` | `<值 · 来源 · 时点 · L2>` | `<值 · 来源 · 时点 · L2>` | `<否 / 是>` | `<一致 / 列入分歧表并标敏感性>` |
| `<如 holdings>` | `<005827.OF>` | `<YYYYQn / 占净值比 %>` | `<值 · 来源 · 时点 · L2>` | `<值 · 来源 · 时点 · L2>` | `<否 / 是>` | `<一致 / 以 L1 披露原文消解>` |

- **双源覆盖结论**：`<记录本轮在多少个重叠核心字段上完成真实双源比对、是否解除单源降级、剩余单源瓶颈字段>`

## 四、本轮发现的口径陷阱与权限边界

1. **单位 / 量级异常（`unit_mismatch` / `implausible_value`）**：`<记录或写“本轮未发现”>`
2. **文档身份误召回（`document_title_match` / `rejected_cross_document`）**：`<记录或写“本轮未发现”>`
3. **基准版本核对（`benchmark_version_break` / `benchmark_version_unverified`）**：`<记录或写“本轮未发现”>`
4. **指标级权限差异 / 限流 / 窗口缺失**：`<记录或写“本轮未发现”>`

## 五、待回填至 `data/providers/<provider>.yaml` 清单

- [ ] 补全 `verified_on: "<YYYY-MM-DD>"` 与 `status` 实测摘要
- [ ] 如同时返回一手披露原文与结构化接口，声明 `trust_by_source_type`（`disclosure_original: L1` / `structured_api: L2`）
- [ ] 按实测结果更新 `coverage`、`partial_coverage_notes`、`known_gaps`（确保 `coverage` 与 `known_gaps` 无交集）
- [ ] 更新 `facts_source` 指向本探针报告路径，保持 `tool_names: "runtime-discovered via tools/list"`，不写回端点、密钥或厂商工具名
- [ ] 运行 `python tools/validate.py --strict` 与 `python tools/check_report.py --path runs/<YYYY-MM-DD>/field_probe_<provider>.md` 全部通过

---

本报告仅作信息整理与适配度分析，不构成投资建议。基金过往业绩不预示未来表现。市场有风险，投资需谨慎。
