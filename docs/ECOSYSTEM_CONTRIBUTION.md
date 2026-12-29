# AgentBisect × openJiuwen 生态使用与贡献说明

本文档面向 openJiuwen 智能体创新大赛评审，系统梳理 AgentBisect 对 openJiuwen 核心架构的原生使用深度、面向社区的可复用插件/工具产出，以及零依赖盲测与长时稳健性验证结果。

## 1. openJiuwen 原生架构使用深度

| 能力层 | 使用的 openJiuwen 原生组件 | AgentBisect 集成方式与工程价值 |
| --- | --- | --- |
| 生命周期无侵入观测 | `AgentRail` / `DeepAgentRail`、`CallbackFramework` (`ContextEvents`, `MemoryEvents`) | `AgentBisectRail` 与 `FlightRecorderRail`（`priority=100`）以零改码方式落盘 `run.json`、`events.jsonl`、工具 Schema 与工作区文件差分，支持 `FLIGHT_RECORDER=0` 一键关闭。 |
| 工具级反事实与影子预演 | `ctx.extra["_skip_tool_calls"]`、`ToolMessage`、`Interventions` | `ShadowDryRunLedger` 在 `before_tool_call` 拦截高风险外部写工具（如发邮件、写生产库、发起支付），以影子台账记录参数与影响面而不产生真实外部副作用。 |
| 自进化沙箱门禁 | `EvolutionInterruptRail`（`priority=89`）协作机制 | `EvolutionGateRail` 与插件封装 `FlightEvolutionGateRail` 以 `priority=88` 在官方 89 钩子之后运行，在隔离沙箱验证 `SKILL.md` 候选写入（含敏感密钥扫描与回归评估），支持 `EVOLUTION_GATE=0` 一键关闭。 |
| 会话检查点与分支分叉 | `JsonlBackend`、`Session`、`ContextEngine`、`SkillTool` | `checkpoint.py` 将会话、VCS 日志、工作区文件与 SQLite 账本绑定为可冷恢复的检查点，支持从任意历史步骤分叉（`fork`）做局部对照实验。 |
| 多 Agent 与宿主互操作 | `JiuwenSwarm` MCP (`agentbisect-mcp`)、`ReActAgent`、官方 v3 轨迹归档与 RSI 接口 | 0.9.0 通过 `--universal --allow-root <项目目录>` 提供 **12 个通用工具**（`scan_agent_repo`、`snapshot_workspace`、`diff_snapshots`、`compare_runs`、`inspect_container_artifact`、`run_isolated_trial`、`verify_patch_candidate`、`export_repro_test`、`run_ci_gate_check`、`audit_mcp_server_manifest`、`verify_memory_forgetting`、`attribute_failure_causes`）；支持只读导入官方 v3 `.trajectory.zip`/`.jsonl` 并关联 `DiagnosisRecord`，支持默认单 Agent → 按需三角色独立复核（原生 5 文件 `SwarmSkill` `counterfactual-bug-hunt`），并从单次已实证事故双产出 `guard_fix` `pytest` 与官方 `engine_validate_input` 通过的 RSI `cases.json`。 |

## 2. 面向 openJiuwen 社区的可复用贡献

1. **标准 `agent-plugin` 插件包 (`plugins/flight-recorder/`)**
   - 包含 `manifest.json`、三条可插拔 Rail（`FlightRecorderRail` + `FlightEvolutionGateRail` + `DreamingMemoryGuardRail`，分别负责运行录制、候选验收和记忆写入前检查）、4 个独立工具（`RecorderDiffRunsTool`、`RecorderCheckDeliveryTool`、`RecorderSqliteReadbackTool`、`RecorderAuditMcpTool`）及配套 5 个 Skill（`flight-recorder`、`mcp-server-audit`、`patch-verify-and-guard`、`dreaming-memory-guard`、`mcp-supply-chain-guard`）。
   - 开箱即用且具备 Fail-Closed 安全默认与环境变量开关，已通过官方 `openjiuwen.harness.resources.load_plugin_package` 加载验证。
2. **原生 5 文件 `SwarmSkill`（`src/agentbisect/skills/counterfactual-bug-hunt/`）与 12 工具通用 MCP 连接器（`hub/agentbisect/`）**
   - 补齐 `SKILL.md`、`workflow.md`、`bind.md`、`dependencies.yaml`、`roles/{investigator,skeptic,verifier}.md`，通过官方 `validate_swarmskill.py`（`0 warning(s), 0 error(s)`）。
   - 0.9.0 的 stdio 连接器在独立环境发现 12 个工具，接入场景 D 通过 7/7 检查。见[终检](V09_FINAL_RECHECK.md)。
   - 历史验证中，Hub 0.8.0 连接器通过真实 `JiuwenSwarm` 宿主端到端调用全部 9 个通用原子工具；`tomato-reviewer` 真实社区项目双向闭环完成验证（v3 归档推翻下载器误判 → 三角色复核 → 独立过期题通过 → CI `block→allow→block` → RSI `cases.json` `2/2` 校验通过 → 进化门禁 4 候选行为验收）。
3. **纯标准库核心分层（零顶层 `openjiuwen` 强依赖）**
   - `operators.py`、`checks.py`（无偏组合 $\text{pass}^k = \binom{c}{k}/\binom{n}{k}$ 与 Wilson 95% 置信区间）、`bisect_git.py`、`behavior_memory.py`（Markdown + YAML Frontmatter + SQLite FTS5 + 中文回退）、`swarm_bridge.py`、`evolution_gate.py`、`sanitize.py`、`bundle.py`、`ci_gate.py`（SARIF 2.1.0 + PR Markdown）全部仅依赖 Python 3.12 标准库。
   - 导出的独立回归测试（`test_repro.py`）与离线交互式证据页（`bundle.html`）可单独复验。测试需要 pytest 和被测项目所需的依赖，无需安装 AgentBisect。
4. **上游问题复现与对照材料 (`docs/upstream/3282.md`)**
   - 针对 `openJiuwen` 检查点恢复与跨会话一致性边界，沉淀了最小可复现脚本与 `selfcheck` 对照基准。
- **双模式与 CLI 全量打通**：
  - 专业模式覆盖「项目（L1 静态读仓 → 一键带入 L3 调查 + 跨版本行为记忆含 `superseded` 替代） / 调试（L3 调查单 + Shadow 护栏卡 + `O(log N)` Git 二分进度轨） / 验证（L4 四关补丁对撞矩阵 + `pass^k` + Diff 展开）」，并补齐 `agentbisect patch-compete` CLI。
  - 安心模式提供发前红黄绿体检、**「先演习、不真发」安全演习确认单（真实外发 0 次 + 爆炸半径 + 一键拦下写入规则本）** 与「我的规则本」，与专业模式共享同一份行为记忆账本。

## 3. openJiuwen Agentic Hub 公开资产（8/8 通过审核）

| 类型 | 包名 / 标识 | 最新显示名 | 版本与当前状态 | 链接 |
| --- | --- | --- | --- | --- |
| 连接器 (`agent-mcp`) | `agentbisect` | AgentBisect 调试与验证工具集 | `0.8.0` Published → `0.9.0` 已通过审核 | [查看](https://agentichub.openjiuwen.com/assets/2d34497d24ea4367b63f72e1e7c9ffab?version=0.9.0) |
| Agent 插件 (`agent-plugin`) | `flight-recorder` | Agent 运行记录与护栏插件 | `0.1.0` Published | [查看](https://agentichub.openjiuwen.com/assets/f14faa53f6764e45becc8ed534707dad?version=0.1.0) |
| Swarm Skill (`swarmskill`) | `counterfactual-bug-hunt` | 疑难 Bug 排查与复核小队 | `0.7.0` Published → `0.8.0` 已通过审核 | [查看](https://agentichub.openjiuwen.com/profile/plugins/67c972a8aa284f70b2854d9136f69e78) |
| Skill (`skill`) | `mcp-server-audit` | Python MCP 服务隐藏问题检查 | `0.8.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/2aeeccd4b29942ab8d4a3c8dd8841145) |
| Skill (`skill`) | `patch-verify-and-guard` | 代码补丁验收与回归检查 | `0.8.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/6e29a379d5f54889881e1f0bc31fc902) |
| Skill (`skill`) | `flight-recorder` | Agent 运行记录与故障排查指南 | `0.1.0` Published | [查看](https://agentichub.openjiuwen.com/profile/plugins/f613bdae63894686a3cc0ebeb1906a22) |
| Skill (`skill`) | `dreaming-memory-guard` | 睡眠记忆防投毒与遗忘验证 | `0.9.0` 已通过审核 | [查看](https://agentichub.openjiuwen.com/profile/plugins/8edd7f6adda648a39c841b5a74cbd970) |
| Skill (`skill`) | `mcp-supply-chain-guard` | MCP 工具链防投毒与 Rug-Pull 防火墙 | `0.9.0` 已通过审核 | [查看](https://agentichub.openjiuwen.com/profile/plugins/030d7197d2584c43bfc6a235f6c83274) |

2026-12-29 队伍确认，8 项资产全部通过审核。连接器和 Swarm Skill 均按资产计数，旧版本不重复计入。
- 上游 PR 贡献：`openJiuwen-ai/agent-plugin` [PR #26](https://github.com/openJiuwen-ai/agent-plugin/pull/26)（已按审查意见修复并更新至 `99be6a4`，`open`）。

## 4. 盲测与长时稳健性验证

压测为 12 月 23 日存档，日志由团队留存。

- **3 组零 import 盲测仓 (`tests/test_p2_5_blind_repos.py`)**：
  1. 隐蔽缓存缺陷仓（零 `agentbisect`/`openjiuwen` import）：L1 静态扫仓识别状态路径，CI 门禁生成仓库相对路径 SARIF 2.1.0，Git Commit Bisect 在 $O(\log N)$ 步内精准锁定首个引入缺陷的提交。
  2. 高风险布尔默认值与不稳定复跑仓：自动规划 `bool_param_flip` 算子，无偏 $\text{pass}^k$ 识别 `flaky` 并强制 Fail-Closed 输出 `release="hold"`。
  3. 纯净对照仓：L1 零捏造漂移疑点，Fail-Closed CI 门禁输出 `release="allow"`（退出码 `0`），验证零误报。
- **长时稳健性压测 (`scripts/soak_test.py`)**：
  - 连续循环执行 `RunStore` 读写、`BehaviorMemoryStore` 存取召回、`scan_repo`、`run_ci_gate`、敏感信息脱敏与离线 HTML 证据页渲染。
  - **30 分钟长时压测实测**（`evidence/Swarm-1225/soak_30min.json`）：实际连续运行 **`1833.69 s`**（30 分 34 秒）、完成 **`12,918` 轮**端到端全链路迭代、**`0` 错误**、延迟 **p50 `155.98 ms`** / **p95 `205.21 ms`**、峰值追踪内存 **`5065.4 KB`（~4.95 MB）**，无内存泄漏。
- **0.9.0 本地终检**。两轮去重后 Python 644/644，Node 22/22。独立安装 4 个场景 28 项检查通过。[核验方法与结果](V09_FINAL_RECHECK.md)
- [源码范围、外部依赖与字体授权](third_party_audit.md)

## 5. 上游协作

截至 12 月 29 日的核验记录，以下三项仍为 open。

- [agent-plugin PR #26](https://github.com/openJiuwen-ai/agent-plugin/pull/26) 提供飞行记录与护栏插件。冲突处理与 8 项测试在本地副本完成，尚未推送到该 PR。
- [agent-core PR #4210](https://github.com/openJiuwen-ai/agent-core/pull/4210) 处理会话恢复时已删除上下文重新出现的问题。
- [RFC #4211](https://github.com/openJiuwen-ai/agent-core/issues/4211) 讨论外部 Rail 声明式加载。`status/ACCEPTED` 表示提案受理，代码尚未合入。
