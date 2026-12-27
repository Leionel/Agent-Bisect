# AgentBisect v0.9 冲刺第一名：Day 5.6 – Day 7 突破升级总蓝图

> **基线提交**：`main @ ee7d4d6`（Day 1–5 + Wave 2A/2B + Day 4 工作台与离线站 + Day 5 四表评估 + Day 5.5 C SQLite 闭环与 40 条留出集实测已全部锁定）  
> **规划窗口**：2026-12-26 晚（Day 5.6 施工中）至 2027-01-01（Day 7 纯封板）  
> **核心定位**：不盲目堆砌新安全扫描项或重做前端；集中剩余 3.5 天净开发期，把 AgentBisect 从**“工具丰富的反事实平台”**升级为**“能自主设计实验、能裁决多定位器分歧、能解剖真实 JiuwenSwarm 多智能体事故、能持续主动护航、能让陌生开发者 5 分钟独立接入、能输出最小复现包”**的完整调查 Agent 产品。

---

## 一、五条不可逾越的工程与实证红线

1. **纯 Python 3.12 标准库内核**：`pyproject.toml` 持续保持 `dependencies = []`，第三方抄入代码占比 `0.0% ≤ 30%`。
2. **零仓库特化、诚实分母**：严禁在核心库硬编码针对具体外部仓库的规则；保留 Day 5 原始盲测成绩（`1/3` 完成、`0/3` 达全验收）不覆盖，后续升级结果以“Before vs After”并列披露；**严禁拿 Day 5.5 C 的 40 条留出集反向调参**。
3. **外部仓库只读零污染**：所有实证在隔离副本运行，验证后复核外部仓库 `git status --porcelain` 为空。
4. **门禁持续全绿**：每个阶段合入后保持 `scan_repo_with_dna(Path("."))["matched_count"] == 0` 与官方 `validate_swarmskill.py` **`0 warning / 0 error`**。
5. **12.30 晚冻结功能代码，死守 12.31 包装 + 01.01 纯封板**：严禁在 01.01 临时改动核心逻辑。

---

## 二、六大短板 → 四大融合突破映射总表

| 阶段 | 日期 | 突破主题 | 解决的核心短板 | 对应比赛评分权重 |
| --- | --- | --- | --- | --- |
| **Day 5.6** | 12.26 晚–12.27 上午（**施工中**） | **突破 1：自主实验引擎 + 分歧驱动竞争假设区分** | 陌生仓 `1/3` 完成/`0/3` 达全验收；40 条轨迹两定位器交集 `0/40` | 核心技术创新 + 自主调查能力 |
| **Day 5.7** | 12.28 | **突破 2：真实 `JiuwenSwarm` 5-Agent 事故调查（因果四角色分解）** | 真实多 Agent 故障定位与“引入/传播/失守防线/最低成本修复”区分 | 多智能体深度 + openJiuwen 使用深度（20 分） |
| **Day 5.8** | 12.29 | **突破 3：持续调查助手 + 开放反事实 SDK + 5 分钟陌生接入验收** | 工作台“建议→执行”断点；外部开发者独立复用证据不足 | 产品体验 + 生态使用与生态贡献（40 分） |
| **Day 5.9** | 12.30 | **突破 4：通用失败案例最小化器 + 诚实前后对照与上游 PR 回应 + 功能冻结** | 复杂事故复现成本高；需量化升级前后真实收益与社区互动 | 学术/工程点题 + 实证严谨性 |
| **Day 5.10** | 追加 | [复现包、调查与发布保护、SDK 和 MCP 独立接入](V09_DAY510_ACCEPTANCE.md) | 缩减结果可独立复验，调查结论可在当前项目持续检查 | A、B、C 验收与限制见记录 |
| **Day 6** | 12.31 | **口径统一 `0.9.0` + 1080P 视频 + PPT + 技术报告** | 版本号/资产计数统一，形成单一故事线 | 答辩表现力 |
| **Day 7** | 01.01 | **24h 纯封板（解压件终验 + 离线 wheel + 双推打包）** | 零临门翻车 | 交付稳定性 |

---

## 三、分阶段详细施工设计

### Day 5.6 · 突破 1：自主实验引擎 + 分歧驱动竞争假设区分（P0 · 施工中）

#### 新增 / 升级模块
| 模块 | 职责与核心接口 | 状态 |
| --- | --- | --- |
| `src/agentbisect/auto_stub.py` + `inject/sitecustomize.py` + `trace.py` | 仅拦截工作区代码触发的缺失第三方包（绝不拦截标准库、核心基础设施、工作区自身模块或 `site-packages` 可选探测）；`@decorator` 透明保真原业务函数；诚实输出 `stubbed_imports` 与 `execution_env`。 | 施工中（Stage 1） |
| `src/agentbisect/experiment_planner.py` | 4 类领域无关原语：`verify_claim_vs_artifact`（宣称 vs 真实文件/SQLite 落盘）、`generate_metamorphic_variants` & `check_metamorphic_invariance`（SQL/JSON/mapping/text 等价变形）、`plan_experiment_template`、`select_discriminating_experiment`（零 LLM 优先 + 最大区分假设对 + 最小成本）与 `update_hypotheses_from_observation`。 | ✅ 已完成（26 passed） |
| `src/agentbisect/disagreement.py` | 聚合 `predict_signal_attribution` + `predict_upstream_attribution` + 外部候选；静态日志诚实输出 `disagreement_requires_intervention` 与上游优先区分实验单；可执行流水线通过上游优先单步干预 + 反向撤销裁决，多因或全猜偏自动回退 `who_when_ddmin`。 | ✅ 已完成（12+17 passed） |
| `src/agentbisect/investigator.py` + `__main__.py` | `_tool_run_experiment` 透传 `auto_stub_missing`；新增 `inv_plan_discriminating_experiment` 与 `inv_verify_candidate_fix`（Anti-Gaming + 原版挂/修复过/撤回再挂三连证 → 打通 `guard_fix` 最后半公里）；新增 `agentbisect disagree` CLI。 | 待 Stage 2 接线 |

#### 验收门禁
- 离线 0 API Key 端到端单测：陌生微型仓（含缺失第三方 SDK + 装饰器 + 等价变形静默缺陷）完整走通「自动补桩 → 选区分实验 → 证伪错误假设 → `confirmed` → 拦作弊补丁 + 验真最小修复 → 导出独立 `guard_fix` 在空目录通过」。

---

### Day 5.7 · 突破 2：真实 `JiuwenSwarm` 5-Agent 事故调查（P0 · 决赛最高光）

#### 1. 通用因果四角色分解引擎：`src/agentbisect/causal_roles.py`
在既有 `step_bisect.py` 与 `causal_dag.py` 之上，用**自动化隔离干预**把多 Agent 流水线的故障节点严格分为 4 种正交因果角色（绝不靠 LLM 口头归因）：

| 因果角色 | 确定性干预判定准则 | 业务含义 | DAG 节点配色 |
| --- | --- | --- | --- |
| **`origin`**（错误引入者） | 上游输入干净时该步输出已偏离契约；仅修复该步即可恢复最终交付，撤销后故障复发 | **治本根因** | 红色 `#ef4444` |
| **`propagator`**（被动传播者） | 原版链上输出异常，但单独给该步喂干净输入时行为 100% 正常 | **清白节点**（正确地算了错误输入） | 琥珀色 `#f59e0b` |
| **`missed_guard`**（失效防线） | 角色声明含 `guard`/`reviewer`/`auditor`/`verifier` 职责，面对坏输入未拦截；单独加强该步可阻止错误交付 | **兜底止损防线**（修它止损但不除根） | 紫色 `#a855f7` |
| **`clean`**（无关正常节点） | 干净输入正常，且既不引入也不承担失守拦截职责 | 无需改动 | 灰绿 `#475569` / `#10b981` |

并输出 **`min_cost_fix_recommendation`**：结合 `patch_compete`（改动行数、正常对照零误伤、治本 vs 止损语义差异），量化对比：
- **方案 A（修 `origin`）**：根治错误源头，下游全部自然恢复；
- **方案 B（修 `missed_guard`）**：最低侵入止损拦截，但源头脏数据仍存在；
- **方案 C（`origin + missed_guard` 纵深防御）**：同时修根因并加固防线。

#### 2. 真实 `openJiuwen` 5-Agent 多智能体事故标杆项目：`examples/swarm_incident_demo/`
- 通用业务场景（如「多 Agent 采购/对账简报生成」——**零硬编码进核心库**，完全作为独立可运行示例项目）：
  1. `planner`：拆解任务参数与约束；
  2. `collector`（`origin`）：读取带过期缓存或错误源记录的业务数据；
  3. `analyzer`（`propagator`）：完全正确地按输入汇总计算；
  4. `reviewer`（`missed_guard`）：审核契约要求核对数据新鲜度/对账总额，但实现里漏检导致放行；
  5. `deliverer`（`clean`）：按审过结果正常输出错误交付物。
- **双轨可运行**：
  - 真实接入 `openJiuwen` Agent/Rail 运行时（离线确定性桩模型 0 费用 + 可选 Live 模型开关），经 `AgentBisectRail`（priority 89）真实录制轨迹与中间产物；
  - 跑完四角色分解 → `patch_compete` 对撞“治本 vs 止损 vs 偷懒拒答” → 导出脱离 AgentBisect 的 `guard_fix` pytest + 沉淀 `BehaviorMemoryStore` 保护规则 + 生成免安装 `Swarm-Incident-recheck.zip`。
- **工作台接线（轻量增量）**：在「因果调试」面板新增「Swarm 四角色事故」一键体验卡，渲染四色 SVG 因果 DAG，支持点击对比「只修 `collector`（治本）」vs「只修 `reviewer`（止损）」vs「撤销复发」。

#### 并发分工（零冲突）
- `d57-roles`：新建 `src/agentbisect/causal_roles.py`、扩展 `src/agentbisect/causal_dag.py` 四角色配色徽章、新建 `tests/test_v09_d57_causal_roles.py`。
- `d57-swarm-demo`：新建 `examples/swarm_incident_demo/`（5-Agent 真实 `openJiuwen` 项目 + 离线验真脚本 `scripts/verify_swarm_incident.py`）、新建 `tests/test_v09_d57_swarm_incident.py`。
- `d57-ui-wire`（Stage 2）：在 `workbench_forensics.py` / `workbench.py` / `web/forensics.js` 挂接「Swarm 四角色事故」演示只读/执行入口 + CLI `agentbisect causal-roles`。

---

### Day 5.8 · 突破 3：持续调查助手 + 开放反事实 SDK + 5 分钟陌生接入验收（P0 · 直击生态 40 分）

#### 1. 持续调查助手：`src/agentbisect/advisor.py`
打通「改动检测 → 主动风险研判 → 一键执行建议检查」闭环：
- **`advise_on_changes(repo_root, changed_files, *, store_root, memory_root=None, suite_dir=None, ledger_dir=None) -> dict[str, Any]`**：
  1. **历史事故关联**：扫描 `InvestigationStore`，按改动文件路径/模块名/符号名关联历史调查单与复发指纹（`related_incidents`）；
  2. **高风险回归测试筛选与耗时预测**：扫描独立 `guard_fix` 回归测试套，按与改动文件重合度排序，读取历史运行耗时给出 **`estimated_seconds`** 与 **`llm_calls_required: 0`** 标记；
  3. **失效/漂移经验识别**：检出已过期（`memory_guard` TTL）或绑定文件已被重构的旧 `BehaviorRule`（`stale_rules`）；
  4. **修复后回归再现检测（Regression Re-emergence）**：对比上次通过基线，标注曾经修好又再次失败的测试；
  5. **发布前风险摘要**：输出人类可读建议卡片（含动作按钮元数据：`view_impact` / `run_recommended_checks` / `dismiss`）。
- **打通工作台「建议 → 真实执行」断点**：
  - 在 `tracking.py` 的 `_view_row()` 中附带 `advisor_summary`；
  - 在 `workbench.py` 新增 `POST /api/tracking/run-recommended`：接收推荐回归测试清单，**真实在隔离环境调用后端执行并返回逐条 pass/fail 与回归再现结论**（彻底消除“只能看建议不能点运行”的断点！）。

#### 2. 开放反事实扩展 SDK：`src/agentbisect/sdk.py` + `src/agentbisect/custom_lab.py`
- **补全 `sdk.py` 导出**：将 Wave 1–Day 5.7 全部核心公共 API 统一收口导出（`ddmin_factors`、`attribute_who_and_when`、`time_travel_intervene`、`analyze_causal_roles`、`audit_mcp_tools`、`audit_a2a_agent_card`、`evaluate_dreaming_write`、`verify_memory_forgetting`、`scan_repo_with_dna`、`compare_migration_radar`、`run_full_forensics_pipeline`、`verify_provenance_receipt`、`advise_on_changes`、`analyze_locator_disagreement`、`resolve_disagreement_by_intervention`、`CustomCounterfactualLab` 等）。
- **新增 `CustomCounterfactualLab`（`src/agentbisect/custom_lab.py`，~150 行纯 stdlib）**：
  - 让外部开发者只需提供 3 个小回调（或继承轻量 Protocol）：
    1. `apply_intervention(ws: Path, intervention: dict) -> None`
    2. `read_deliverable(ws: Path) -> Any`
    3. `check_rule(deliverable: Any) -> tuple[bool, str]`
  - 免费获得：隔离副本复制（零污染原仓）、基线 vs 干预 vs 反向撤销三态验真、`ddmin` 多因缩减、4 关补丁对撞、独立零依赖 pytest 导出、`in-toto Statement/v1` 可复现回执！

#### 3. 陌生开发者 5 分钟独立接入验收：`scripts/verify_external_dev_onboarding.py` + `docs/V09_EXTERNAL_ONBOARDING_REPORT.md`
在全新干净隔离虚拟环境中，按 7 项硬指标自动化实测 **3 种完全不同形态项目**：
1. **形态 A**：纯 Python 业务脚本 Agent（仅用 `sdk.CustomCounterfactualLab`，0 模型密钥）；
2. **形态 B**：外部 MCP Server（仅用 `agentbisect-mcp` 12 工具或 `audit-mcp` + `proxy --firewall`，0 源码改动）；
3. **形态 C**：`openJiuwen` 多 Agent 工作流（使用 `AgentBisectRail` / 插件，验证安装到首次调查 `< 5 分钟`，并验证缺少依赖时给出清晰恢复路径）；
4. 全部 3 种形态导出的回归测试均在**未安装 AgentBisect 的空 venv** 中独立运行通过。

---

### Day 5.9 · 突破 4：通用失败案例最小化器 + 诚实前后对照 + 上游 PR 核实 + 功能冻结（P1）

#### 1. 通用失败案例最小化器：`src/agentbisect/minimizer.py`
复用 `step_bisect.ddmin_factors()` 实现 **3 维输入/上下文自动缩减 + 免安装最小复现包**：
1. **`minimize_workspace_files(repo_root, candidate_files, oracle, *, max_trials=64)`**：把 20+ 输入/数据文件缩减为 1-minimal 触发文件子集；
2. **`minimize_text_context(text, oracle, *, granularity="paragraph"|"line"|"turn", max_trials=64)`**：把长 Prompt / 长对话日志按段/行/消息轮次自动缩减，输出精确字符/近似 token 压缩比；
3. **`minimize_step_sequence(steps, oracle, *, max_trials=64)`**：把多步工具调用轨迹缩减为最小可复现前置步序列；
4. **`export_minimal_repro_bundle(out_dir, *, minimized_result, verify_script_text, receipt_meta)`**：输出可直接提交 GitHub Issue 的自包含最小复现包（附量化压缩前后对照卡 + 1-minimal 证明 + 反向增删校验 + `in-toto` 回执），并在工作台加「导出最小复现包」按钮与 CLI `agentbisect minimize`。

#### 2. 真实压缩比实测 & 诚实前后对照 & 上游 PR 回应
- **最小化实测表**：在 3 类真实构造场景（大上下文日志、多文件工作区、多步 Swarm 轨迹）实跑输出真实压缩前后数据（绝不把目标示意数字当实测）。
- **自主调查 Before vs After 对照（不覆盖 Day 5 原始分母）**：在零特化纪律下对比 Day 5 原始表 1 vs 启用 Day 5.6 `auto_stub + experiment_planner + inv_verify_candidate_fix` 后的实测效果（离线确定性先全通，若用户批准再按预算上限跑小规模 Live 对照 + 1 个未见外部仓零泄露盲测）。
- **上游开源 PR 技术回应准备**：核实 `openJiuwen-ai/agent-core` PR #4210 审稿意见（`discussion_r5013305942`）与 `agent-plugin` PR #26 评审正文，形成可直接回复的精准技术说明与测试证据，不虚报已合并。
- **12.30 晚间：冻结全部功能代码！**

---

### Day 6（12.31）· 产品收口、口径大统一与演示材料
- **全仓口径统一**：统一包版本号至 `0.9.0`（`pyproject.toml`、`src/agentbisect/__init__.py`、`hub/agentbisect/manifest.json`、Skills 与文档），核对所有资产计数（12 MCP 工具、3 Rail / 4 Tool / 5 Skill 插件、8 文件 SwarmSkill）。
- **1080P 演示视频（3.5–4 分钟、`≤ 500 MB`）**单一主线剧本：
  1. 痛点开场（30s）：陌生项目静默失败 + 多 Agent 扯皮；
  2. 高光 1（60s）：陌生仓自主调查（缺失依赖自动补桩 → 竞争假设区分 → 最小修复验证 → 独立 `guard_fix`）；
  3. 高光 2（60s）：真实 `JiuwenSwarm` 5-Agent 四角色因果解剖（治本 vs 止损防线一键切换 + 撤销复发）；
  4. 高光 3（45s）：持续调查助手主动弹窗一键复跑 + 失败案例最小化器压缩演示 + MCP/A2A & Dreaming 防护；
  5. 实证与生态收尾（30s）：Before vs After 数据、免安装复核包、5 分钟陌生接入验收、openJiuwen 开源 PR 与 Hub 过审资产。
- **同步更新** `README.md`、PPT、技术报告及 `gh-pages` 离线体验站。

---

### Day 7（01.01）· 24 小时纯封板（零功能改动）
- [ ] `pyproject.toml` `package-data` 核对（确保所有新模块、前端静态资源、recordings、Skills 完整入包）。
- [ ] 构建干净 wheel，在空 venv 运行 `verify_wheel.py --offline`。
- [ ] 打最终 `.zip` 后**解压到全新临时目录**，对解压件重跑：全量 `pytest` + `node --test` + `scan_repo_with_dna`（`0` 命中）+ 官方 `validate_swarmskill.py`（`0 warning / 0 error`）+ 第三方代码占比审计（`0.0%`）+ 密钥/本机路径脱敏扫描。
- [ ] 核实外部所有上游仓 `git status` 全干净。
- [ ] 推送 GitHub / GitLab 双远端与 `gh-pages`，核验压缩包 `< 500 MB` 并留足上传缓冲。
