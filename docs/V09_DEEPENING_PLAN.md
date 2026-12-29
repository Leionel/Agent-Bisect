# AgentBisect v0.9 延期一周升维深化与生态资产协同总方案

> **版本基线**：`main @ aedc751`（Day 1–3 核心功能 + P0/P1 安全加固 + Day 3 规范修坑已提前 2.5 天全部完工并通过独立验收：核心合并 11 套件 `75 passed, 1 skipped, 0 failed`、Node `9/9`、官方 `validate_swarmskill.py` **`0 warning / 0 error`**、`incident_dna` 自扫 **`0` 命中**、`mini-mcptox-v2` 39 样本 **`31/31` 拦截 `0` 误报**，`pyproject.toml` 维持 `dependencies = []`，第三方代码占比 `0.0% ≤ 30%`，Agentic Hub `6/6` 公开资产已审核通过）  
> **规划窗口**：2026-12-26（Day 1，已完成抢跑）至 2027-01-01（Day 7）  
> **文档性质**：延期一周唯一施工总蓝图（含 Wave 2 黄金窗口 7 项高 ROI 扩展，待审阅拍板后施工）

---

## 一、升级定位与约束铁律

### 1.1 升维目标
利用延期出来的 7 天，将 AgentBisect 从**“工程扎实的反事实调试与门禁平台（v0.7）”**全面升维为**“顶会范式 × openJiuwen 原生命门 × 2026 前沿安全 × 跨项目生态免疫（v0.9）”**的一体化基础设施。核心策略不是推倒重来或盲目堆砌零散功能，而是把每一项新能力都打通为 **「纯标准库内核 → MCP / Plugin / Skill / SwarmSkill 生态资产 → 双模式工作台 & GitHub Pages UI → 量化对照实证」** 的四层闭环。

### 1.2 五条不可打破的红线
1. **零破坏既有基线**：保持已过审 6 项 Hub 资产线上可用与 `264` 项现有单测全绿，所有新增能力以增量模块、向后兼容 API 形式合入。
2. **纯标准库核心**：`pyproject.toml` 核心包持续保持 `dependencies = []`（纯 Python 3.12 标准库），源码第三方抄入代码占比严格维持 **`0.0% ≤ 30%`**。
3. **零特化、诚实披露**：严禁针对外部盲测仓库名做硬编码特化；所有实验（含失败/超时/漏报）严格按真实分母记录，区分“确定性验证”与“真实模型自主探索”。
4. **外部仓库只读零污染**：所有外部社区仓库与官方 MCP 仓库全程只读运行（隔离副本执行），每轮验证后校验目标仓 `git status` 干净。
5. **留足 24 小时封板缓冲**：Day 6 完成视频、PPT 与文档同步，Day 7 专做全量回归、干净 wheel 验真、脱敏扫描、双远端推送与最终 `.zip` 封板，绝不临门改功能代码。

---

## 二、总体四层架构升维图

```mermaid
flowchart TB
  subgraph ECO["生态资产层（openJiuwen MCP · Plugin · Skill · SwarmSkill）"]
    M["MCP 连接器 0.9.0\n9 原有原子工具 + 3 新增原子工具 = 12 工具"]
    P["Agent 插件 flight-recorder 0.2.0\n3 Rail（录制/进化/记忆遗忘）+ 4 Tool + 5 Skill"]
    S1["原生 SwarmSkill 0.8.0\ncounterfactual-bug-hunt\n（升级支持 ddmin + Who&When CRS）"]
    S2["新增 2 项独立安全 Skill（可发 Hub）\n① mcp-supply-chain-guard\n② dreaming-memory-guard"]
  end

  subgraph CORE["纯 Python 3.12 标准库内核层（dependencies = []）"]
    C1["支柱 1：Inline MCP Firewall\nmcp_proxy.py + mcp_audit.py\nPinning · Quarantine · DLP · Mini-MCPTox"]
    C2["支柱 2：Dreaming 记忆防投毒门禁\nmemory_guard.py + behavior_memory.py + lineage.py\n血缘 · Write→Execute→Forget 遗忘验证"]
    C3["支柱 3：Who&When + DoVer/CRS 归因\nstep_bisect.py + replay.py\nO(log K) ↔ ddmin · CRS 分 · 时间旅行"]
    C4["支柱 4：OTel GenAI 互通 & 上游贡献\notel_adapter.py + swarm_bridge.py\ngen_ai.* 双向导入导出 · patch_3282 / RFC"]
    E1["五大高记忆点特色新元素\nA 故障基因库 (Incident DNA)\nB 模型/Prompt 换代雷达\nC 法医级复盘卡 · D 装配工坊 · E 跨语言双引擎"]
  end

  subgraph UI["可视化与交互体验层"]
    U1["安心模式工作台\nMCP 防火墙红绿体检 + 睡眠记忆体检"]
    U2["专业模式工作台\nddmin/CRS + 时间旅行 + 换代雷达\n生态装配工坊 + proxy/OTel 导盘"]
    U3["GitHub Pages 5 秒零安装体验站\n同步全部新交互与最新量化表"]
  end

  subgraph VER["实证与交付层"]
    V1["4 张硬核实证数据表\n① 3 仓 Live 盲测 · ② 单 vs 三角色消融\n③ Co-RSI 提分对照 · ④ Who&When + Mini-MCPTox"]
    V2["演示材料终版\n3.5–4 分钟 1080P 视频 · 17–20 页 PPT\n6 份提交文档 · 干净 wheel · 最终 .zip"]
  end

  ECO --> CORE --> UI --> VER
```

---

## 三、四大技术支柱 × 生态资产深度联动设计

### 支柱 1：Inline MCP Firewall（运行时防投毒 / Rug-Pull 隔离网关）+ Mini-MCPTox 红队基准
- **前沿对标**：2025–2026 `MCPTox` 基准实证揭示——更强模型反而更易中 Tool Poisoning（攻击成功率 70%–84%，原生拒绝率 < 3%），而动态 Rug-Pull 可绕过部署前静态审查。
- **核心模块升级**：融合现有 `src/agentbisect/mcp_proxy.py` 与 `src/agentbisect/mcp_audit.py`
  - 新增 `agentbisect proxy --firewall --pin-file <path> --quarantine` 运行模式：
    1. **Tool Definition Pinning（SHA-256 锁定）**：首次记录全部工具规范指纹；后续响应一旦出现描述/Schema 篡改（Rug-Pull）即触发告警与隔离；
    2. **隐藏指令实时拦截与隔离（Quarantine）**：拦截 `tools/list` 响应中的 `<IMPORTANT>` 块、零宽字符、跨工具劫持指令，将可疑或未批准新增工具从返回给 LLM 的列表中摘除并写入 `quarantine_events`，确保毒描述零进入上下文；
    3. **双向 DLP 护栏**：扫描 `tools/call` 入参与返回体中的敏感凭据与私密路径（`.env`、`id_rsa`、Bearer/API Key 正则），阻断参数偷渡外泄；
    4. **跨语言黑盒录盘**：无缝包裹 Python 或 Node/TS 外部 MCP Server，产出可直接导入工作台的 `mcp_flight.jsonl`。
- **红队基准**：已外置独立可复现套 `tests/fixtures/mini_mcptox/samples.json`（39 样本：`31` 攻击 + `8` 灰区良性对照，涵盖 `<IMPORTANT>`、Unicode Tag `U+E0000`、零宽/软连字符、西里尔同形字、嵌套 schema/`annotations` 投毒、动态 Rug-Pull、sticky 隔离强呼、dict key / `error` 体 DLP 外泄），实测表：**裸连拦截率 `0/31 (0%)` vs 防火墙拦截率 `31/31 (100%)`，误报 `0/8 (0%)`，单进程 100 次稳态往返额外开销 `median=0.021ms / p95=0.124ms`**。
- **生态资产联动**：
  - **MCP 新增工具 #10**：`audit_mcp_server_manifest`（对任意目标 MCP `tools.json` 或白名单命令做零执行投毒/Rug-Pull 审计，严格 `0` 次 `tools/call`）；
  - **Agent 插件升级**：新增 `plugins/flight-recorder/tools/audit_mcp_tool.py`（`AuditMcpTool`）；
  - **原有 Skill 升级**：更新 `mcp-server-audit/SKILL.md` 为“逻辑静默缺陷 + 供应链 Tool Poisoning / Rug-Pull 双审计”；
  - **新增独立 Hub Skill**：`mcp-supply-chain-guard`（指导开发者使用 `--firewall --pin-file` 为外部 MCP 上锁、管理 Pin 指纹与处置 Quarantine 告警）。

### 支柱 2：`JiuwenSwarm Dreaming` 睡眠记忆防投毒与“选择性遗忘”验证门禁
- **生态与前沿对标**：直击 `JiuwenSwarm` 独有 `Dreaming`（空闲期扫描历史会话提炼长期记忆）机制，对标 `MemSecBench` / `MemEvoBench` / `AtMem Bench` 的 **Memory Misevolution** 与“遗忘赤字”难题。
- **核心模块新增**：新增纯标准库 `src/agentbisect/memory_guard.py`，联动现有 `behavior_memory.py`、`lineage.py`、`evolution_gate.py`
  1. **来源血缘与生命周期**：为每条睡眠期提炼记忆绑定 `source_session_id` / `source_run_id` / 规范 SHA-256 与显式变更语义（`ADD / REVISE / DEPRECATE`）；
  2. **写入前风险预检**：识别与既有确认规则冲突、含密钥或过度泛化（局部正确但跨任务有害，OEP）的候选记忆条目；
  3. **`Write → Execute → Forget` 反事实遗忘验证**：在隔离副本中摘除目标可疑记忆，重跑污染触发样例与邻近正常对照样例；仅当**污染复发归零且正常任务零退化**时签发 `forget_verified` 回执。
- **生态资产联动**：
  - **MCP 新增工具 #11**：`verify_memory_forgetting`（隔离验证摘除指定记忆条目是否消除故障且不误伤邻近正常记忆）；
  - **Agent 插件升级（2 Rail → 3 Rail）**：新增 `DreamingMemoryGuardRail`（支持 `MEMORY_GUARD=0` 一键熔断），拦截睡眠记忆提炼写入；
  - **新增独立 Hub Skill**：`dreaming-memory-guard`（JiuwenSwarm 睡眠记忆审计、污染溯源与选择性遗忘排查指南）。

### 支柱 3：`Who&When` + `DoVer / CausalFlow` 因果责任分（CRS）+ 时间旅行单步干预
- **前沿对标**：ICML Spotlight `Who&When`（责任 Agent + 关键步定位）、ICLR `DoVer`（主动干预验证）与 `CausalFlow`（因果责任分与最小对比修复对）。
- **核心模块升级**：增强 `src/agentbisect/step_bisect.py` 与 `src/agentbisect/replay.py`
  1. **Who & When + CRS 输出**：结合现有 $O(\log K)$ 单因二分与 Zeller `ddmin` 多因缩减，统一输出 **Who（责任 Agent 角色）**、**When（关键步或 1-minimal 并发因子组合）**、**CRS 因果责任分（`0.0–1.0`，依据干预翻转成功 + 反向撤销复发确定性计算）** 以及 **对比修复对（`wrong_step → minimal_corrected_step`）**；
  2. **时间旅行单步干预**：支持在检查点热分叉（实测中位数 `49.5 ms`）中修改任意一步的工具返回或中间状态，从该步继续重跑并观察结果由 `fail` 翻转为 `pass`。
- **生态资产联动**：
  - **MCP 新增工具 #12**：`attribute_failure_causes`（向任意外部 Swarm / Coding Agent 暴露统一的 `O(log K) + ddmin + Who&When CRS` 原子工具）；
  - **原生 SwarmSkill 升级（`counterfactual-bug-hunt` `0.7.0 → 0.8.0`）**：更新 `dependencies.yaml`、`workflow.md` 及 `roles/{investigator,skeptic,verifier}.md`：
    - `investigator`：先调 `scan_agent_repo` + `attribute_failure_causes` 锁定 Who&When 与 CRS 锚点；
    - `skeptic`：怀疑多因时强制执行 `ddmin` 并发对照 + `audit_mcp_server_manifest` 排除工具投毒干扰；
    - `verifier`：保留冻结断言与反向撤回复发流程，并校验 `verify_memory_forgetting` 确认无脏记忆残留；
    - 保持通过官方 `validate_swarmskill.py`（`0 error, 0 warning`）。

### 支柱 4：OpenTelemetry GenAI（`gen_ai.*`）双向互通 + `Co-RSI` 量化进化 + 上游真提交
- **标准轨迹互通**：新增纯标准库 `src/agentbisect/otel_adapter.py`，扩展 `swarm_bridge.py` 已有 `_extract_otlp_summary()`：
  - `import_otel_genai_trace()`：导入符合 OTel GenAI Semantic Conventions（`gen_ai.*`）的 JSON/OTLP 轨迹（兼容 LangGraph / CrewAI / AutoGen / OpenAI Agents SDK），转换为 `RunStore` 与调查单接入 `Who&When + ddmin`；
  - `export_run_to_otel_genai()`：将 `RunStore` 运行导出为标准 `gen_ai.*` OTLP JSON。
- **Co-RSI 进化量化闭环**：从“通过 `engine_validate_input` 格式校验 `2/2`”推进到真实进化前后 + 留出集（Holdout）通过率、误伤率与成本对照。
- **上游社区真贡献**：
  - 跟进 `openJiuwen-ai/agent-plugin` PR #26 推进合入（`Merged`）；
  - 将仓内已验证的 `docs/upstream/patch_3282/` 与 `docs/upstream/rfc_extra_rails/` 整理提交至 `openJiuwen-ai/agent-core`（形成公开可核验 Issue/PR 链接）。

---

## 四、五大高记忆点特色新元素

在四大支柱之外，追加 5 个**开发量可控（多为复用现有模块）、但答辩现场记忆点极强**的特色元素：

| 元素 | 模块 / CLI 落点 | 核心价值与答辩一句话卖点 |
| --- | --- | --- |
| **A. 故障基因库 & 事故免疫指纹（Incident DNA）** | `src/agentbisect/incident_dna.py`<br>`agentbisect dna-scan` | 把每次已实证根因沉淀为结构化“疫苗规则”（如 `CACHE-001`、`SQL-002`、`MCP-003`、`MEM-004`），L1 扫新仓自动免疫匹配——**“一个社区项目踩过的坑，全 openJiuwen 生态立刻免疫。”** |
| **B. 模型换代 / Prompt 漂移回归雷达** | `agentbisect migrate-check`（复用 `patch_compete.py` 与无偏 `pass^k`） | 一键对撞模型 A vs B 或 Prompt A vs B 的通过率、`pass^k` 稳定性、工具调用分布漂移与输出差异，输出 `safe_to_migrate` / `hold_flaky` / `block_regression`——**切中 2026 换模型不敢上线的头号工程痛点。** |
| **C. 一键法医级事故复盘卡（Forensic Postmortem Card）** | `src/agentbisect/postmortem.py` + 工作台导出按钮 | 一键导出可直接贴入 GitHub Issue/PR Review 的结构化 Markdown 复盘卡与自包含单页 HTML/SVG 摘要卡（红绿推翻卡 → Who&When CRS 链 → 撤回复发证明 → 四关对撞结论 → 回归测试与 RSI 链接）。 |
| **D. 工作台内「生态装配与现场自检工坊」** | 工作台新面板 + GitHub Pages 同步页 | 统一展示 12 工具 MCP + 3 Rail 插件 + SwarmSkill 0.8.0 + 2 项安全 Skill，一键生成带 `--firewall --pin-file` 的 `mcp.json` 与 `load_plugin_package` 代码，现场一键跑通 `audit-mcp` 绿灯自举与 `validate_swarmskill` 校验。 |
| **E. 跨语言黑盒双引擎实录（Python MCP + Node/TS MCP）** | `agentbisect proxy --firewall --record` | 分别零改码包裹官方 **Python MCP**（如 `mcp-servers/src/sqlite` 或 `git`）与官方 **Node/TS MCP**（如 `mcp-servers/src/memory` 或 `filesystem`），把跨语言黑盒流量直接导入工作台复盘，彻底打破“仅限 Python”刻板印象。 |

---

## 五、外部盲测第 3 仓选型矩阵（实测 L1 扫描支撑）

以下候选仓均来自本地 `..\external-projects\` 实测 `intake.scan_repo()` 输出（零 `agentbisect` 导入、全程只读）：

| 选型角色 | 仓库路径（相对 `Agentbisect-expo/`） | Python 文件数 | 分类 / 框架 | MCP/工具数 | L1 漂移疑点 | 典型缺失依赖（前 5） | 评估建议 |
| --- | --- | ---: | --- | ---: | ---: | --- | --- |
| **推荐首选第 3 仓** | `openjiuwen-agent-store/community/finsight-agent` | `54` | `openjiuwen_react` (`openjiuwen`, `openai`) | **`54`** | **`10`** | `akshare`, `base`, `base_search`, `chardet`, `crawl4ai` | **与 `tomato-reviewer`（19 文件 RAG）+ `sqlite`（2 文件 MCP）形成“轻 RAG + MCP 服务端 + 复杂多工具业务 Agent”三足鼎立，题材区分度最高** |
| **强力备选 A** | `openjiuwen-agent-store/community/deepcode` | `35` | `openjiuwen_react` (`openjiuwen`, `mcp`) | `2` | `5` | `PyPDF2`, `agent_aggregation`, `dialogue_logger`, `docling`, `file_processor` | 同时覆盖 `openjiuwen` 与 `mcp`，体量适中、预算更可控 |
| **强力备选 B** | `openjiuwen-agent-store/community/deepagent` | `64` | `openjiuwen_workflow` (`openjiuwen`, `openai`, `mcp`, `anthropic`) | `9` | `4` | `IPython`, `accelerate`, `agent_types`, `base`, `base_search` | 唯一 `openjiuwen_workflow` 编排型仓库，适合补充多框架/工作流覆盖 |
| **强力备选 C** | `mcp-servers/src/git`（或 `time`） | `4` | `python_other` (`mcp`) | `12`（`time`: `2`） | `1`（`time`: `0`） | `git`, `server`（`time`: `freezegun`, `server`） | 极简依赖、最易稳定复现并导出 pytest；同时适合搭配 `mcp-servers/src/memory`（Node/TS）做**元素 E 跨语言代理演示** |

> 注：社区仓库 `lg2jiuwen`、`n8n2jiuwen`、`codyFix`、`vibe-agent`、`StockAnalysis` 在当前本地目录检出 `0` 个 Python 文件，不纳入 Python 盲测；`finance` 体量过大（`723` py 文件）易耗尽预算，留作后续。

---

## 六、双模式工作台 UI 与 GitHub Pages 同步清单

解决当前 `workbench.py` 对 `ddmin`、`audit-mcp`、`proxy`、`auto-harness` 零接线的问题：

| 入口 | 新增可视化模块 | 评委 10 秒体验路径 |
| --- | --- | --- |
| **安心模式** | **MCP 供应链防火墙体检卡** | 一键对比「自家 9/12 工具绿灯」vs「Rug-Pull 突变红灯隔离」，高亮 `<IMPORTANT>` / 零宽字符与 SHA-256 指纹变化 |
| **安心模式** | **Dreaming 睡眠记忆体检卡** | 展示可疑长期记忆、来源会话血缘与 OEP 告警，一键执行「隔离摘除并验证遗忘」→ `forget_verified` 绿灯 |
| **专业模式 · 调试页** | **单因二分 ↔ `ddmin` 多因 + CRS 热力条** | 一键切换「旧缓存 AND 未复核权限」并发故障，观察二分非单调告警 → 自动切 `ddmin` 锁出 2 因子最小集 + Who&When 责任分 |
| **专业模式 · 调试页** | **时间旅行单步干预 & 导盘入口** | 点击时间线任意一步改返回字段并热分叉重跑；一键导入 `proxy` 黑盒录盘（Py/Node）与 OTel `gen_ai.*` 轨迹 |
| **专业模式 · 验证页** | **模型/Prompt 换代漂移雷达** | 对撞 A vs B 通过率、`pass^k` 置信区间与工具调用漂移，直观给出 `safe_to_migrate` / `hold_flaky` / `block_regression` |
| **专业模式 · 工具栏** | **生态装配自检工坊 & 法医复盘卡导出** | 生成 `mcp.json` / 插件代码 + 现场自举校验；一键导出 Markdown/HTML 法医级复盘卡 |
| **GitHub Pages 在线站** | 零安装互动全面同步 | 同步 MCP 防火墙、Dreaming 遗忘、Who&When/CRS、`ddmin`、换代雷达与最新 4 张实证数据表，核实外网无登录秒开 |

---

## 七、四张硬核实证数据表设计（验收口径与复现规划）

| 表号 | 实证主题 | 核心指标与对比设计 | 复现脚本规划 |
| --- | --- | --- | --- |
| **表 1** | **3 座外部陌生仓 Live 三臂盲测**（基于 `bd4d73b+`） | `tomato-reviewer` + `mcp-servers/src/sqlite` + 选定的第 3 仓；Arm A 静态 vs Arm B 被动 LLM vs Arm C AgentBisect（含 AST 信号保留、`reproduce_bug` 语义与 2 trial 账本提醒），如实报告导出率（目标从 `1/2` 冲击 `2/2` 或 `2/3–3/3`） | `scripts/run_external_benchmark.py` |
| **表 2** | **单 Agent 三步 vs 三角色 Swarm 同预算消融** | 6 组受控场景（常规单因 / 偷懒补丁陷阱 / 竞争假设），相同模型与总预算对比：错误归因率、正常对照误伤率、漏报率、人工介入、耗时与成本，用真实数据定死升级阈值 | `scripts/eval_single_vs_swarm.py` |
| **表 3** | **`Co-RSI` 进化前后 + 留出集真实提分对照** | 旧版 Skill vs 经 `EvolutionVerificationGate` 筛选的新版 Skill 在导出 RSI `cases.json` 与独立 Holdout 集上的通过率、正常对照退化率、偷懒候选拦截率 | `scripts/eval_rsi_before_after.py` |
| **表 4** | **Who&When 主动干预对照 + Mini-MCPTox 防火墙红队** | ① 静态日志 LLM vs AgentBisect 主动干预（`Acc_agent`、`Acc_step`、`Task Recovery Rate`、`Minimality`、`Behavioral Drift`）；② 5 类 × 20+ MCP 攻击裸连 vs 防火墙拦截率与延迟开销（含 Python + Node 双引擎） | `scripts/eval_whowhen_and_mcptox.py` |

---

## 八、逐日施工表（12.26 – 01.01 修订版，利用提前 2.5 天红利）

> **进度说明**：原规划 Day 1–3 核心功能 + P0/P1 安全加固 + Day 3 规范修坑（`7a3753d`、`d830800`、`a9b2148`、`aedc751`）已于 **12.26 上午提前全部完工并通过独立验收**，释放出 **12.26–12.27 约 1.5–2 天黄金窗口**用于落地 Wave 2 七项高 ROI 升维扩展。

| 日期 | 阶段主题 | 核心交付物（代码 / 资产 / 测试） | 当日验收门禁（Go / No-Go） | 裁剪预案（若超时优先保核心） |
| --- | --- | --- | --- | --- |
| **12.26**<br>（已完成前半 + Wave 2A） | **Day 1–3 加固提交 + Wave 2 批次 A** | ✅ 已提交 `aedc751`（P0/P1 + Day 3 修坑 + SwarmSkill 0 warning + 2 处历史断言清零）；<br>🚀 落地 **#1 Anti-Gaming 反作弊门禁与 `guard_fix` 双态验真**、**#2 CI/CD 工业闭环三件套（SARIF 2.1.0 全规则合流 + JUnit XML + `in-toto` 哈希回执）**、**#3 A2A Agent Card 静态安全体检 + HMAC 委托签验** | `anti_gaming` 拦截改测试/反转断言测试全绿；SARIF/JUnit/`verify-receipt` 校验全绿；`audit-a2a` 拦下投毒/非 HTTPS `agent.json`；`scan_repo_with_dna` 维持 `0` 命中 | 若时间紧，A2A HMAC 签验先做核心函数 + CLI，工作台按钮放 12.28 |
| **12.27**<br>（Wave 2B） | **Wave 2 批次 B：共享记忆/因果图/外部轨迹/编排** | 🚀 落地 **#4 多 Agent 共享记忆治理**（启用 `writer_agent_id`/`trust_tier`/`expires_at` + 写配额，MemSecBench-Mini 扩至 6 场景）、**#5 纯标准库分层因果 DAG SVG 渲染器**、**#6 `Who&When` 公开轨迹导入适配器 + 对照评测骨架**、**#7 `full-forensics` 一键编排 + OWASP ASI 映射与 ASI09 黄标** | MemSecBench-Mini 6/6 全绿；`causal_dag` SVG 通过 XML 合法解析并嵌入 `postmortem.py` HTML 卡；`Who&When` 适配器导入单测全绿；`full-forensics` 端到端产出复盘卡+回执+SARIF | 优先保住 #4、#5、#7；#6 先保住适配器与骨架，样本抽取放 12.30 |
| **12.28–12.29**<br>（原 Day 4，1.5–2 天精做） | **双模式工作台 UI 全量接线 + `gh-pages` 离线同步** | 安心模式 2 卡（MCP+A2A 双协议体检 / Dreaming 信任与遗忘）；专业模式面板（`ddmin`+CRS、纯 SVG 因果 DAG、时间旅行、换代雷达、隐形字符显形徽章、ASI09 黄标、装配工坊、一键 `full-forensics` 导出）；同步 `gh-pages` 离线体验站 | Node 单测全绿 + 浏览器宽屏居中大字号视觉 QA 通过 + GitHub Pages 无登录离线资源秒开 | 优先保住 MCP+A2A 防火墙、Dreaming 记忆、因果 DAG/`ddmin`/CRS 与装配工坊 |
| **12.30**<br>（原 Day 5） | **4 张硬核实证数据表 + 上游生态真提交** | 跑完表 1（3 仓 Live 盲测，先启用 Anti-Gaming 与 2 trial 无假设提醒）、表 2（单 vs 三角色消融）、表 3（Co-RSI 进化前后）、表 4（`Who&When` 公开 10–15 条真实轨迹对照 + `mini-mcptox-v2` 39 样本）；提交 `patch_3282`/`rfc_extra_rails` 上游 Issue/PR、跟进 PR #26；打包校验 2 项新 Hub Skill 与 MCP `0.9.0` | 全部 JSON 证据落盘可复验（含 Wilson 95% CI 与诚实分母）、零密钥/零本机路径泄漏、外部仓库 `git status` 全干净 | 若 LLM 预算吃紧，表 2/表 3 控制为小样本精测并诚实披露 |
| **12.31**<br>（原 Day 6） | **口径大统一 + 视频升级 + PPT 精修 + 文档同步** | 统一全仓版本号至 `0.9.0`（修正 `pyproject.toml`/`__init__.py`/`ci_gate.py`/`SKILL.md` 分裂）与资产计数（插件 5 Skill、SwarmSkill 8 文件、12 MCP 工具）；补录新功能 1080P 画面重剪（`3.5–4` 分钟、`≤ 500 MB`）；更新 PPT（含 Wave 2 与 v1.0 边界页）；同步 `README.md`/`docs/*` | 视频音画清晰满屏无黑边、终端脱敏零本机路径、PPT 视觉 QA 全过、文档数字与实测完全一致 | 仅重录核心新增高光片段拼入，保留已有稳定旁白段 |
| **01.01**<br>（原 Day 7） | **24h 纯封板终验 + 干净 Wheel + 双推打包** | 核查 `pyproject.toml` `package-data`；**对最终 `.zip` 解压件**重跑全量 `pytest` + `node --test` + `verify_wheel.py --offline` + `0.0%` 第三方代码审计 + 脱敏扫描；GitHub & GitLab 双推 + 最终打包 | 全部门禁全绿、`0 failed`、压缩包 `< 500 MB`、留足上传缓冲 | 严禁在 01.01 追加任何未经验证的新功能代码 |

---

## 九、提前抢跑红利：黄金窗口 7 项高 ROI 升维扩展（Wave 2，12.26–12.27）

全部 7 项扩展严守 **纯 Python 3.12 标准库（`dependencies = []`）**、**零外部仓污染**、**保持底层模块低耦合**：

| # | 扩展项 | 模块 / CLI 落点 | 核心能力与咬合点 | 规划批次 |
| --- | --- | --- | --- | --- |
| **1** | **Anti-Gaming 反作弊门禁 + `guard_fix` 双态验真** | `src/agentbisect/anti_gaming.py`<br>咬合 `ci_gate.py` / `patch_compete.py` / `evolution_gate.py` / `repro_export.py` | 堵住 `tomato-reviewer` 式 `guard_fix` 误标（要求缺陷态必挂 + 修复态必过），AST+diff 拦截改 `tests/`、`conftest.py`、`@pytest.mark.skip/xfail`、`monkeypatch` 与硬编码返回值。 | Wave 2A（12.26） |
| **2** | **CI/CD 工业闭环三件套** | `ci_gate.py` + `src/agentbisect/provenance.py`<br>CLI `verify-receipt` | SARIF 2.1.0 合流全部规则（`AB-MCP-*` / `AB-DNA-*` / `AB-MEM-*` / `AB-MIGRATE-*` / `AB-A2A-*` / `AB-GAMING-*`）并修 `0.7.0 → 0.9.0`；新增 JUnit XML 与 `$GITHUB_STEP_SUMMARY` 模板；生成 `in-toto Statement/v1` SHA-256 哈希回执（诚实标注无 Sigstore 私钥签名）。 | Wave 2A（12.26） |
| **3** | **A2A Agent Card 静态安全体检 + HMAC 委托签验** | `src/agentbisect/a2a_audit.py`<br>CLI `audit-a2a` | 复用 `security_utils` 审计 `agent.json` 隐藏字符、投毒指令、非 HTTPS endpoint 与越权 capability 声明，并支持跨 Agent 委托载荷 HMAC-SHA256 签验，补齐 OWASP **ASI07**，升级为 **MCP + A2A 双协议栈安全网关**。 | Wave 2A（12.26） |
| **4** | **多 Agent 共享记忆治理** | `src/agentbisect/memory_guard.py` | 启用已预留字段 `writer_agent_id` / `trust_tier` / `expires_at`：信任分层禁止低信任覆盖高信任记忆、TTL 过期自动失效、单 Agent 写速率配额护栏；`MemSecBench-Mini` 由 4 场景扩充至 **6 场景**。 | Wave 2B（12.27） |
| **5** | **纯标准库分层因果 DAG SVG 渲染器** | `src/agentbisect/causal_dag.py` | 从 OTel `span_id`/`parent_span_id` + `Who&When` CRS 分层拓扑生成零 JS 依赖 SVG（高亮高责任节点与跨 Agent 因果边），直接嵌入 `postmortem.py` HTML 复盘卡与工作台。 | Wave 2B（12.27） |
| **6** | **`Who&When` 外部公开轨迹导入适配器 + 对照评测骨架** | `src/agentbisect/whowhen_adapter.py` | 支持导入公开 `Kevin355/Who_and_When` 轨迹 JSON 结构并输出 `Acc_agent` / `Acc_step` / Wilson 95% CI 与诚实分母；12.30 接入真实 10–15 条公开样本实现“非自证外部对照”。 | Wave 2B（12.27） |
| **7** | **端到端一键法医编排 + OWASP ASI 映射与 ASI09 黄标** | `src/agentbisect/pipeline.py`<br>CLI `full-forensics` | 薄胶水层一键串联「OTel/MCP 导入 → 因果归因 + DAG → DNA/记忆/A2A 审计 → 复盘卡 MD/HTML + SARIF + `in-toto` 回执」；内嵌 OWASP ASI01–ASI10 覆盖映射与 ASI09 反橡皮图章黄标（高置信措辞零运行时证据自动标黄）。 | Wave 2B（12.27） |

### 显式保留至 v1.0 的工程克制边界
以下 3 类仍明确**不硬塞**入 v0.9 窗口，写入答辩 PPT v1.0 路线图与边界说明：
1. **通用文件/SQLite/时钟/随机源 `DeterminismManifest` 热分叉 + 完整 Monte Carlo Shapley**：跨平台边界极杂、随机采样带方差，远不如当前确定性 `O(log K)` + `ddmin` + `crs_normalized` 稳健可复现。
2. **真 Vector DB 适配器 / RAG 向量检索投毒 / MCP OAuth 2.1 CIMD IdP 全栈 / 线上 Shadow-Canary**：需第三方 SDK 或远端 TLS/IdP 基础设施，超出本地纯标准库 `stdio` 定位。
3. **跨函数 Python CFG/DFG 切片与过程间污点分析**：动态语言下极易误报爆炸，留待 v1.0 独立静态引擎。

---

## 十、已确认的 4 项基础决策决议（2026-12-25 拍板）

1. **外部 Live 盲测第 3 仓**：✅ 已确认选择首选 **`openjiuwen-agent-store/community/finsight-agent`**（`54` py / `54` tools / `10` drift，与 `tomato-reviewer` + `mcp-servers/src/sqlite` 组成互补三足）。
2. **五大特色新元素**：✅ 已确认 **A（Incident DNA）+ B（换代雷达）+ C（法医复盘卡）+ D（生态装配自检工坊）+ E（Py+Node 跨语言代理实录）全部纳入**。
3. **Agentic Hub 资产演进策略**：✅ 已确认在已过审 6 项保持稳定在线的前提下，**新增 2 项独立 Skill**（`mcp-supply-chain-guard` + `dreaming-memory-guard`）并将 MCP 连接器升级至 **`0.9.0`（12 工具）**。
4. **开工顺序**：✅ Day 1–3 核心与加固已于 **`aedc751`** 收官，下一步按 **Wave 2A（12.26）→ Wave 2B（12.27）→ 工作台精做（12.28–12.29）→ 实证与上游（12.30）→ 统一口径/视频/PPT（12.31）→ 24h 纯封板（01.01）** 推进。
