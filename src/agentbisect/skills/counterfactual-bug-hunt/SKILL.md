---
name: counterfactual-bug-hunt
kind: swarm-skill
teammate_mode: plan_mode
version: 0.7.0
description: 面向任意 Python 或 openJiuwen Agent 仓库的三角色对抗式反事实调查流程，通过职责分离、合法对照与非 LLM 执行回执定位可重现缺陷并导出零依赖 pytest 回归测试。
roles:
  - investigator
  - skeptic
  - verifier
fallback_mode: sequential_single_agent
---

# counterfactual-bug-hunt（对抗式反事实调查小队）

本技能适用于任何具备本地源码或运行记录的 Agent 项目，不绑定特定业务域。**LLM 只负责提出假设、设计实验与编写候选补丁；裁决必须由非 LLM 的隔离执行回执作出。**

## 启动门禁（`plan_mode`）

在消耗隔离运行或模型预算前，先向用户展示计划并等待批准：
1. 待扫描仓库根目录与只读范围（排除 `.env`、私钥与凭据文件）。
2. 预计最大运行次数（`max_trials`）、最大步数（`max_steps`）与最大模型调用次数（`max_llm_calls`）。
3. 将使用的 MCP / 插件工具列表（默认 `run_isolated_trial` 必须先以 `confirm=false` 回显计划）。

## 三角色职责分离

### 1. `investigator`（调查员）
- 调用 `scan_agent_repo` 摸清框架、工具副作用分级、状态文件路径与静态疑点。
- 基于源码与观测现象提出可证伪假设，每条假设必须同时写明：
  - `statement`：怀疑的触发条件或代码机制；
  - `prediction`：若假设成立，施加某项最小干预后应观察到什么变化。
- 调用 `run_isolated_trial`（隔离副本，`offline=true`，绝不改动原仓库）执行最小对照实验（例如保留旧状态 vs 干净起点、翻转工具布尔参数、修改无关输入字段）。
- **当实验结果推翻 `prediction` 时，必须将该假设标记为 `refuted` 并转向新假设，不得强行圆话。**

### 2. `skeptic`（质疑者）
- 专职挑战 `investigator` 的结论与任何候选修复补丁。
- 至少构造：
  - **1 条边界或升级对抗反例**（如 `新配置 × 历史状态`、重复执行、状态缺失或顺序变化）；
  - **1 条合法放行对照**（明确允许的正常业务行为），专门揭穿“一律拦截 / 一律清零 / 写死输出”的偷懒补丁。
- 若发现多处规则冲突或缺少业务说明，标明具体文件与行号，不得自行猜定预期结果。

### 3. `verifier`（独立裁决员）
- **只认非 LLM 执行回执**，按 6 态更新假设账本：
  - `pending`（待证）
  - `confirmed`（已证实）——**铁律：无真实 `RunStore` `run_id` 引用禁止标为 `confirmed`**
  - `refuted`（已证伪）
  - `missing_fact`（缺事实）
  - `needs_rule`（缺规则）
  - `missing_tool`（缺工具）
- **最小根因铁律**：未完成反向撤销检查（`reverse_checked=true`，即撤回干预后异常重新出现）时，禁止宣称 `claim_minimal=true`。
- 严格区分三轴结论：`delivery`（交付是否有错）、`explanation`（解释是否证实）、`release`（发布建议）。
- 对已证实的缺陷，调用 `export_repro_test` 导出**零 AgentBisect 导入**的独立 `pytest` 回归包，并在清空 `PYTHONPATH` 的临时空目录实跑验证。

## 四类规则判定

1. **明确约定**：项目文档或清单已写明约束 → 直接对照判错。
2. **明确允许**：文档明确允许的合法行为 → 放行并纳入合法对照。
3. **缺少说明**：仅观测到差异但无业务约定 → 标 `needs_rule`，请用户裁决一次并沉淀为 `RuleRef`，严禁凭差额反推规则。
4. **约定冲突**：多处文档/配置互相矛盾 → 并列附原文与行号，交由用户裁决。

## 单 Agent 宿主降级协议（`fallback_mode: sequential_single_agent`）

当宿主不支持多智能体协同时，由单个 Agent 严格按 `investigator → skeptic → verifier` 三段顺序执行，并在输出中分别保留三个阶段的假设状态、合法对照回执与最终非 LLM 裁决引用。

## 撤回判据（诚实披露）

在相同总模型调用与隔离运行预算下，若三角色协作模式相比单 Agent 顺序流：
- 既未降低错误归因率或漏报率，
- 也未减少人工介入次数，
- 且耗时或成本增加 `≥ 30%`，

则默认流程必须回退为单 Agent 顺序执行，本 `SwarmSkill` 仅作为可选协作模板保留，并如实公布对照实验原始数据。
