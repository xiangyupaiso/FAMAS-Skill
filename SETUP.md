# SETUP — 引导接入权威金融数据 MCP

> 目标：让用户**一次性登录数据源**，之后 FAMAS 自动探测能力、按语义字段取数、按可信度路由、带出处输出。
> 本文件是登录引导的唯一入口，被 `core/SKILL.md` 在数据源不可用时引用。

---

## 0. 先把边界说清楚（很重要）

**一句话：FAMAS 没有账号、没有登录入口、也不需要登录。唯一要登录的是金融数据源的 MCP —— 在你的宿主客户端里完成一次授权。** 安装 FAMAS 只是复制文件，不涉及任何账号体系。

| 能做 | 不能做 |
|---|---|
| Skill 引导你完成授权、探测 `tools/list`、生成字段映射、自动调用已授权的数据源 | Skill **不能替你登录**：OAuth 2.1 + PKCE 的浏览器授权、账号口令、令牌保管都由宿主客户端（ZCode / WorkBuddy / 千问办公 / Claude Code / Codex CLI / TRAE 等）完成 |
| 在报告里标注每个数字的来源、时点、可信度等级 | Skill 文件里**不存放任何密钥**；也不要把 token 提交进仓库 |
| 未连接时给出本文件的一次性引导并降级 | 不会静默改用模型记忆编数字 |

所以产品体验是「**安装一次 + 登录一次 + 之后自动调用**」，不是"全自动登录"。MCP 授权规范基于 OAuth 2.1（PKCE 必选、RFC 8707 resource indicator、授权响应 `iss` 校验；2026-07-28 版起客户端注册推荐 CIMD 而非 DCR），这些由宿主实现，Skill 只消费结果。

---

## 1. 选数据源

FAMAS 不绑定厂商。按你的账号条件选一个或多个，Core 会按 `policies/source-trust.md` 自动挑优先级最高的可用源。

| 组合 | 适合 | 包含 |
|---|---|---|
| **零账号离线演练** | 刚克隆仓库、无任何密钥，3 分钟跑通完整框架与输出闸 | 内置 `fixtures/demo/` 虚构合成夹具 + `tools/demo_runner.py`（全报告带 `SIMULATED` 水印） |
| **免费起步** | 个人用户想用免费公开行情试跑基础档案与历史净值 | 内置 `akshare` 本地 stdio MCP（`tools/akshare_mcp_server.py`，零密钥、L3）+ 可选 `tushare`（需 token） |
| **基金分析推荐** | 个人投资者做基金深度分析 | 基金评价类（`shzq-jihui`）+ 综合行情类（`ifind` 或 `eastmoney-miaoxiang`）+ `tushare` 兜底 |
| **专业投研** | 已有机构终端账号 | `wind-alice` / `wind-aifin` + `juyuan`（高互补）或 `ifind` + `swhy-research`（机构客户）+ `xinhua-finance` |

> 各厂商覆盖字段、授权方式、等级见 `data/providers/*.yaml`。**接入地址、工具名、额度与开通条件以厂商官方文档为准**，本仓库只声明语义需求，不内置端点。

### 1.1 零账号起步：离线演练与免费本地 AKShare MCP

#### 方式一：离线模拟演练（断网、零密钥、3 分钟跑通）

```bash
# 1. 安装基础依赖（含 PyYAML）
pip install -e .

# 2. 校验仓库结构（严格模式）
python3 tools/validate.py --strict

# 3. 运行端到端离线演练（自动执行契约校验、六类反证、一票否决与 check_report 输出闸）
python3 tools/demo_runner.py
```

演练报告默认输出至 `runtime/demo_report.md`（已被 `.gitignore` 忽略），并在标题、摘要与每个数据块显式标注 `SIMULATED / 离线模拟演练数据，非真实市场事实`。未开启演练模式查询真实基金时，系统绝不静默回退到模拟夹具。

#### 方式二：一键启动免费本地 AKShare stdio MCP（L3 补充源，无需 API Key）

```bash
# 1. 安装基础依赖与可选 MCP 组（含 mcp SDK 与 akshare）
pip install -e ".[mcp]"

# 2. 离线自检工具清单与 L3 provenance 结构
python3 tools/akshare_mcp_server.py --self-check

# 3. 启动本地 stdio MCP 服务（任选其一）
python3 tools/akshare_mcp_server.py
# 或安装后直接运行 console script：
famas-akshare-mcp
# 或通过 uvx 单命令启动：
uvx --from . --with mcp --with akshare famas-akshare-mcp
```

在宿主客户端本地未跟踪配置（如 `mcp.local.json`）中填入以下片段即可通过 `tools/list` 探测 6 个基础语义字段（`fund_basic` / `fund_nav_history` / `fund_nav` / `index_quotes` / `fund_universe` / `fund_announcements`）：

```json
{
  "mcpServers": {
    "akshare": {
      "command": "python3",
      "args": ["tools/akshare_mcp_server.py"],
      "env": {}
    }
  }
}
```

> **L3 可信度边界**：`tools/akshare_mcp_server.py` 返回的所有记录强制携带 `confidence: L3`、`second_hand: true` 与精确抓取时点，仅作补充源，**不得覆写或绕过 `trust_min: L1` 或 `trust_min: L2` 的能力门槛**；不满足可信度要求的字段仍会按 `data/gateway.md` 写入 `missing_fields`。

---

## 2. 三种授权方式

### A. 远程 MCP + OAuth 2.1（推荐）

1. 在宿主客户端的 MCP/连接器管理里新增服务器，填入厂商提供的 MCP 地址。
2. 客户端打开浏览器授权页，**你登录并确认 scopes**（唯一的人工步骤）。
3. 客户端保存短期令牌并自动刷新；FAMAS 此后无需再问。
4. 若返回 401 或授权页卡在 localhost 回调，见第 6 节。

### B. 本地 stdio MCP + API Key

1. 在厂商平台注册账号，取得 API Key / Token（各厂商命名不同，如万得 AIFin Market 的 `WIND_API_KEY`、Tushare 的 `TUSHARE_TOKEN`）。
2. 把 Key 放进**环境变量或本地未跟踪的配置文件**，在 `mcp.json` 模板中统一按 `FAMAS_<PROVIDER>_TOKEN` 命名（`<PROVIDER>` 为 provider ID 大写且 `-` 转 `_`，例如 `wind-aifin` 对应 `FAMAS_WIND_AIFIN_TOKEN`，其值填入厂商提供的 `WIND_API_KEY`）：

```bash
export FAMAS_<PROVIDER>_TOKEN="你的key"
# 示例：wind-aifin（对应厂商 API Key: WIND_API_KEY）
# export FAMAS_WIND_AIFIN_TOKEN="你的 WIND_API_KEY"
```

3. 按厂商文档配置启动命令，写入宿主客户端的 MCP 配置（可参照仓库根 `mcp.json` 模板）。
4. **不要**把 key 写进 `mcp.json` 后提交；模板里全是 `${...}` 占位符。

### C. 平台一键安装

部分数据商提供"一键复制到 AI 客户端"或 `skill.md` 安装指引（如 iFinD MCP 提供客户端一键接入、万得 AIFin Market 提供注册即用的接入说明）。按厂商页面操作即可，完成后回到第 5 节自检。

---

## 3. 配置 mcp.json 模板

仓库根 `mcp.json` 是**结构模板**，不是可直接运行的配置：

```json
{
  "mcpServers": {
    "<provider-id>": {
      "url": "https://<PROVIDER_MCP_ENDPOINT>/mcp",
      "headers": { "Authorization": "Bearer ${FAMAS_<PROVIDER>_TOKEN}" }
    }
  }
}
```

要点：
- `<...>` 与 `${...}` 必须替换为厂商文档给出的真实值和你自己的凭据；**真实值只放在本地**，可复制为 `mcp.local.json` 并加入 `.gitignore`。
- 使用 stdio 型 MCP 时改为 `command` / `args` / `env` 三件套，同样用环境变量传密钥。
- 远程 HTTP 型优先走 OAuth（A 方式），此时**不需要**手写 Authorization 头。
- 各客户端配置位置不同，按宿主文档放置；修改后重启/重连客户端使其生效。

---

## 4. 打通链路：语义字段 → 厂商工具

FAMAS 的工作流只写"我需要 `fund_nav_history`"，不写任何厂商工具名。链路如下：

```
workflows/*.yaml 声明 requires: [fund_nav_history, ...]
        |
data/gateway.md 读取 data/semantic-fields.yaml 得到字段定义与 trust_min
        |
按 data/providers/*.yaml 的 priority 选可用数据源
        |
调用 tools/list 运行时探测该数据源实际提供的工具（不硬编码工具名）
        |
生成 语义字段 -> 工具名 的本次会话映射表
        |
取数、口径归一、冲突检测 -> 输出带 provenance 的事实块
```

因此**换数据源不用改任何工作流**：新增一个 `data/providers/<id>.yaml` 即可。映射表在会话内生成，不写回仓库。

---

## 5. 首启自检（一次性，约 1 分钟）

连接完成后对 FAMAS 说：**"检查一下数据源"**（或直接跑 `data-quality/cross_source_verify` 的轻量模式）。Core 会输出：

```
已连接数据源：<id> / 授权方式 / 可信度等级
可用语义字段：<列表>
需补字段：<列表>          <- 对应能力会被跳过并列入 missing_fields
未连接数据源：<列表>       <- 给出本文件对应章节
映射冲突：<列表>           <- 同一字段多源口径不一致
```

自检通过后即可正常使用；此后每次触发自动走第 4 节链路，无需再操作。

### 5.1 已验证连接器（2026-11-07 实测）

宿主连接器 **`wind-finance`（Wind Alice 万得金融数据）** 已完成授权并跑通首跑，声明见 [`data/providers/wind-alice.yaml`](data/providers/wind-alice.yaml)，逐字段实测见 [`runs/2026-11-07/field_probe.md`](runs/2026-11-07/field_probe.md)。

- 登录对象仍是数据源方账号；授权与令牌保管在宿主完成，FAMAS 侧无需任何配置。
- 该连接器**混合可信度**：公告 / 基金定期报告 / 招募说明书原文片段按 L1，结构化接口按 L2，见 `data/gateway.md` 第三节。
- 实测可跑通：档案、业绩、净值序列、持仓、财务、持有人、指数快照、全市场筛选、管理人公司、公告与定期报告片段、合同条款；38 个语义字段中 **10 项完整可用、12 项部分可用**（补测后）。
- **已知限制**：文档检索能取到季报/中期报告/招募说明书片段，但**跨文档误召回严重**——以章节标题检索时返回的常是其他基金的同名章节。必须做 `document_title_match` 硬校验；目标文档章节未命中时「说的 vs 做的」「叙事漂移」两条判断链路输出"无法对照"并下调结论强度，不会编造管理人表述。
- **口径注意**：`benchmark` 需核对生效日与变更公告；场外基金（`.OF`）净值序列走业绩接口的净值族，不走 K 线接口；宏观 EDB 存在指标级权限差异；新闻检索可能夹带券商研报摘录，按 L3 二手处理。详见 `data/gateway.md` 第四节。
- 首次运行本地校验脚本前需安装 `PyYAML` 依赖（`pip install -r requirements.txt` 或 `pip install pyyaml`）；交付前与推送前请在仓库根目录执行 `python3 tools/validate.py --strict && python3 tools/check_report.py --strict`（也可用 `python3 tools/check_report.py --path <文件或目录> --strict` 指定目标），前者负责全仓结构与跨层一致性校验并实跑输出闸，后者负责对 `runs/` 下产物做合规、口径与溯源门禁。仓库的 GitHub Actions CI（[`.github/workflows/validate.yml`](.github/workflows/validate.yml)）会在每次 `push` 与 `pull_request` 上自动执行这两条 `--strict` 检查。
- 该记录是一次性会话观测，**不是静态工具名映射**；实际调用仍以运行时 `tools/list` 探测为准。

其他连接器按第 2 节授权后，走同一套第 5 节自检即可，不需要改工作流。

### 5.2 新增数据源标准探针流程

接入任意第二商业数据源（如高互补的 `juyuan` 或 `ifind`）并希望沉淀可核验的实测记录时，按以下 5 步执行，**不需要修改任何 `workflows/*.yaml`**：

1. **完成宿主授权与模板对齐**：参照根 [`mcp.json`](mcp.json) 模板与第 2 节在宿主客户端完成授权（凭据与真实端点只留在本地宿主或环境变量，禁止写入仓库）；确认 [`data/providers/`](data/providers/wind-alice.yaml) 对应声明文件的 `priority` 与其他数据源不冲突（同优先级消歧顺序见 [`data/gateway.md`](data/gateway.md) 第三节）。
2. **触发首启自检与跨源交叉校验**：对 FAMAS 说 **「检查一下数据源」** 或针对目标基金运行 `workflows/data-quality/cross_source_verify.yaml`。DataGateway 会在运行时调用 `tools/list` 探测实际工具（禁止静态写回工具名），并在多源重叠字段上输出口径对齐结果与 `source_conflicts`（不再走单源降级）。
3. **按统一模板归档探针报告**：复制 [`templates/field_probe.md`](templates/field_probe.md) 为 `runs/<YYYY-MM-DD>/field_probe_<provider>.md`，逐项填写：
   - 连接状态、授权方式与**混合可信度判定（`trust_by_source_type`）**（若同时返回一手披露原文与结构化接口，必须声明 `disclosure_original: L1` / `structured_api: L2`，防止 `trust_min: L1` 字段被整体 `L2` 误过滤）；
   - 全部 38 个语义字段的逐项状态（`OK` / `PARTIAL` / `MISS` / `N/A`）与表尾 `**统计**` 行；
   - 跨源交叉校验与分歧样例（`source_conflicts`），以及本轮发现的口径陷阱与权限边界。
4. **回填 `data/providers/<provider>.yaml`**：根据实测结果补全 `verified_on`、`trust_by_source_type`、`partial_coverage_notes`、`known_gaps`（不得与 `coverage` 存在交集）与 `facts_source`；保持 `tool_names: "runtime-discovered via tools/list"`，不写入任何厂商工具名、端点 URL 或密钥。
5. **运行自动化门禁**：执行以下两条命令，全部返回退出码 `0` 后再提交：
   ```bash
   python tools/validate.py --strict
   python tools/check_report.py --path runs/<YYYY-MM-DD>/field_probe_<provider>.md
   ```
   `validate.py` 会自动扫描全部 `runs/*/field_probe*.md` 核对 38 字段统计口径，并校验 `priority` 全局唯一性、`mcp.json` 与 `data/providers/*.yaml` 清单一致性以及 `templates/field_probe.md` 字段对齐。

---

## 6. 常见问题

| 现象 | 原因与处理 |
|---|---|
| 一直 401 / 授权循环 | 令牌过期或 scope 不足 → 在宿主里重新连接该 MCP，确认授权页勾选了所需 scopes |
| 浏览器停在 localhost 回调 | 桌面客户端回环端口被占用/拦截 → 检查端口占用与防火墙，重连一次 |
| `tools/list` 为空 | 该账号未开通对应数据模块 → 到厂商平台确认开通范围，或换备用源 |
| 有数据但字段对不上 | 口径差异（复权、单位、份额类别、报告期）→ 见 `policies/source-trust.md` 冲突处理，报告会列分歧 |
| 宏观指标返回 `code 1008`「受限指标已剔除」 | **指标级无权限**，不是整个 MCP 失效：该指标单独进 `missing_fields`，其他指标照用；「仅搜索」能定位指标不代表「仅提数」有权限 |
| 检索到的章节不是这只基金的 | **跨文档误召回**：文档检索会返回名称相近/同管理人产品的章节。必须先校验 `title` 主体、报告类型与报告期，不匹配标 `rejected_cross_document` 整条丢弃；详见 `capabilities/periodic_report_reader.md` |
| 额度/限流 | 部分数据源有每日调用或积分限制 → 降频、加缓存（能力 `cache_ttl`），或加一个兜底源 |
| 多个源数字不一样 | **不要手动选一个**：Core 会按 L1 > L2 > L3 呈现分歧表，并标出结论对该字段的敏感性 |
| 还没登录就想用 | 可以，FAMAS 会输出分析框架 + 待补字段清单，不输出数值结论，并指回本文件 |

---

## 7. 安全与合规

- 令牌、账号口令、client_secret 一律不进仓库、不进 Skill 文件、不写进报告
- 研报与行情按授权在运行时读取，仅用于本次分析并引用出处，**不落库、不再分发**
- 涉及用户持仓或机构级数据源时遵循"双重授权"：用户对 Skill 的授权 + 数据源方授权，缺一即跳过字段
- 详细约束见 `policies/compliance.md` 第五节与 `policies/source-trust.md`

---

> **版本说明**：厂商接入现状整理自 2026 年公开资料（东吴证券研报、万得官网、中国金融信息网、厂商公告等），**非实时核验**；实际接入前请以各厂商官方文档与开通条件为准。本仓库不对任何第三方服务的可用性、额度或数据准确性作担保。
