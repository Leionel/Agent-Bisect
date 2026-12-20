# AgentBisect × openJiuwen 生态使用与贡献说明

本文档面向 openJiuwen 智能体创新大赛评审，系统梳理 AgentBisect 对 openJiuwen 核心架构的原生使用深度、面向社区的可复用插件/工具产出，以及零依赖盲测与长时稳健性验证结果。

## 1. openJiuwen 原生架构使用深度

| 能力层 | 使用的 openJiuwen 原生组件 | AgentBisect 集成方式与工程价值 |
| --- | --- | --- |
| 生命周期无侵入观测 | `AgentRail` / `DeepAgentRail`、`CallbackFramework` (`ContextEvents`, `MemoryEvents`) | `AgentBisectRail` 与 `FlightRecorderRail`（`priority=100`）以零改码方式落盘 `run.json`、`events.jsonl`、工具 Schema 与工作区文件差分，支持 `FLIGHT_RECORDER=0` 一键关闭。 |
| 工具级反事实与影子预演 | `ctx.extra["_skip_tool_calls"]`、`ToolMessage`、`Interventions` | `ShadowDryRunLedger` 在 `before_tool_call` 拦截高风险外部写工具（如发邮件、写生产库、发起支付），以影子台账记录参数与影响面而不产生真实外部副作用。 |
| 自进化沙箱门禁 | `EvolutionInterruptRail`（`priority=89`）协作机制 | `EvolutionGateRail` 与插件封装 `FlightEvolutionGateRail` 以 `priority=88` 抢先运行，在隔离沙箱验证 `SKILL.md` 候选写入（含敏感密钥扫描与回归评估）通过后才进入人工审批，支持 `EVOLUTION_GATE=0` 一键关闭。 |
| 会话检查点与分支分叉 | `JsonlBackend`、`Session`、`ContextEngine`、`SkillTool` | `checkpoint.py` 将会话、VCS 日志、工作区文件与 SQLite 账本绑定为可冷恢复的检查点，支持从任意历史步骤分叉（`fork`）做局部对照实验。 |
| 多 Agent 与宿主互操作 | `JiuwenSwarm` MCP (`agentbisect-mcp`)、`ReActAgent` | 默认启用 `--universal --allow-root` 暴露 **7 个零业务硬编码通用原子工具**（`scan_agent_repo`、`snapshot_workspace`、`diff_snapshots`、`compare_runs`、`inspect_container_artifact`、`run_isolated_trial`、`export_repro_test`）；旧版 3 个工单演示工具仅在 `--include-demo-tools` 兼容开关下启用。L3 调查官基于 `ReActAgent` 驱动持久化假设账本、Bisect 二分与人工裁决。 |

## 2. 面向 openJiuwen 社区的可复用贡献

1. **标准 `agent-plugin` 插件包 (`plugins/flight-recorder/`)**
   - 包含 `manifest.json`、两条可插拔 Rail（`FlightRecorderRail` + `FlightEvolutionGateRail`）、3 个独立工具（`RecorderDiffRunsTool`、`RecorderCheckDeliveryTool`、`RecorderSqliteReadbackTool`）及配套 `skills/flight-recorder/`。
   - 开箱即用且具备 Fail-Closed 安全默认与环境变量开关，可直接装入任意 openJiuwen DeepAgent 项目。
2. **纯标准库核心分层（零顶层 `openjiuwen` 强依赖）**
   - `operators.py`、`checks.py`（无偏组合 $\text{pass}^k = \binom{c}{k}/\binom{n}{k}$ 与 Wilson 95% 置信区间）、`bisect_git.py`、`behavior_memory.py`（Markdown + YAML Frontmatter + SQLite FTS5 + 中文回退）、`sanitize.py`、`bundle.py`、`ci_gate.py`（SARIF 2.1.0 + PR Markdown）全部仅依赖 Python 3.12 标准库。
   - 导出的独立回归测试（`test_repro.py`）与离线交互式证据页（`bundle.html`）可在空目录、零外部依赖、零网络环境下直接复验。
3. **上游问题复现与对照材料 (`docs/upstream/3282.md`)**
   - 针对 `openJiuwen` 检查点恢复与跨会话一致性边界，沉淀了最小可复现脚本与 `selfcheck` 对照基准。
- **双模式与 CLI 全量打通**：
  - 专业模式覆盖「项目（L1 静态读仓 → 一键带入 L3 调查 + 跨版本行为记忆含 `superseded` 替代） / 调试（L3 调查单 + Shadow 护栏卡 + `O(log N)` Git 二分进度轨） / 验证（L4 四关补丁对撞矩阵 + `pass^k` + Diff 展开）」，并补齐 `agentbisect patch-compete` CLI。
  - 安心模式提供发前红黄绿体检、**「先演习、不真发」安全演习确认单（真实外发 0 次 + 爆炸半径 + 一键拦下写入规则本）** 与「我的规则本」，与专业模式共享同一份行为记忆账本。

## 3. 盲测与长时稳健性验证

- **3 组零 import 盲测仓 (`tests/test_p2_5_blind_repos.py`)**：
  1. 隐蔽缓存缺陷仓（零 `agentbisect`/`openjiuwen` import）：L1 静态扫仓识别状态路径，CI 门禁生成仓库相对路径 SARIF 2.1.0，Git Commit Bisect 在 $O(\log N)$ 步内精准锁定首个引入缺陷的提交。
  2. 高风险布尔默认值与不稳定复跑仓：自动规划 `bool_param_flip` 算子，无偏 $\text{pass}^k$ 识别 `flaky` 并强制 Fail-Closed 输出 `release="hold"`。
  3. 纯净对照仓：L1 零捏造漂移疑点，Fail-Closed CI 门禁输出 `release="allow"`（退出码 `0`），验证零误报。
- **长时稳健性压测 (`scripts/soak_test.py`)**：
  - 连续循环执行 `RunStore` 读写、`BehaviorMemoryStore` 存取召回、`scan_repo`、`run_ci_gate`、敏感信息脱敏与离线 HTML 证据页渲染。
  - 15 秒基准压测实测：75 轮端到端全链路迭代、0 错误、p50 延迟 204.37 ms、p95 延迟 235.58 ms、峰值追踪内存 1.25 MB；封版前可用 `--duration 1800` 执行 30 分钟长时压测。
