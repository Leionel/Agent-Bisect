# AgentBisect × openJiuwen 生态使用与贡献报告

## 1. openJiuwen 生态深度使用（源码级集成，非表面调 API）

AgentBisect 针对 `openjiuwen 0.1.22` 的核心运行时机制做了四层深度对接，同时保持核心定位引擎零顶层强依赖（无 `openjiuwen` 环境仍可独立运行 CLI/CI/MCP）：

| 生态组件 | 源码接入位置 | 解决的实际工程问题 |
| --- | --- | --- |
| **DeepAgentRail 拦截链** | `src/agentbisect/rail.py`、`plugins/flight-recorder/rails/flight_recorder_rail.py` | 零改业务代码记录工具调用、模型响应与文件/数据库副作用，写入统一 `RunStore`。 |
| **`_skip_tool_calls` 干跑护栏** | `src/agentbisect/rail.py`、`src/agentbisect/shadow_replay.py` | 在 `before_tool_call` 阶段拦截外部写工具（发信、Webhook、外部写入），生成合成回执并记录完整载荷到 `ShadowDryRunLedger`，实现**真实外发 0 次**。 |
| **自演进优先级链条（`89 -> 88`）** | `plugins/flight-recorder/rails/evolution_gate_rail.py`、`src/agentbisect/evolution_gate.py` | 利用 `openjiuwen` Rail 优先级顺序，将 `FlightEvolutionGateRail` 置于 `priority=88`，在官方 `EvolutionInterruptRail (priority=89)` 之后对 `SKILL.md` 写入做回归与防泄露验真，并支持 `EVOLUTION_GATE=0` 一键熔断。 |
| **ReActAgent 受控定位、官方轨迹桥接与通用 MCP** | `src/agentbisect/investigator.py`、`src/agentbisect/swarm_bridge.py`、`src/agentbisect/connector.py` | 支持受控预算上限（`max_steps` / `max_llm_calls`）的 `stub` 与 `live` 双模式调查，支持只读导入官方 v3 `.trajectory.zip`/`.jsonl` 与 `DiagnosisRecord`、按需升级三角色独立复核并导出 RSI `cases.json`，通过 `agentbisect-mcp --universal` 向任意兼容 MCP 的客户端暴露 **9 个通用原子工具**。 |

## 2. 可复用生态资产贡献

1. **标准 `agent-plugin` 插件包（`plugins/flight-recorder/`）**：
   - 包含 `manifest.json`、飞行记录仪 Rail 与 `FlightEvolutionGateRail (priority=88)`，开箱即可挂载到任意 `openJiuwen` DeepAgent 项目。
2. **通用 9 工具 MCP 服务端（`agentbisect-mcp --universal`）与原生 5 文件 `SwarmSkill`**：
   - 提供 `scan_agent_repo`、`snapshot_workspace`、`diff_snapshots`、`compare_runs`、`inspect_container_artifact`、`run_isolated_trial`、`verify_patch_candidate`、`export_repro_test`、`run_ci_gate_check` 9 个零业务域硬编码工具，已通过真实 `JiuwenSwarm` 宿主端到端调用；配套 `counterfactual-bug-hunt` 5 文件原生 `SwarmSkill` 通过官方 `validate_swarmskill.py`（0 error / 0 warning），且 6 项资产已公开提交至 openJiuwen Agentic Hub（详见 `docs/ECOSYSTEM_CONTRIBUTION.md`）。
3. **上游缺陷修复与扩展点提案（`docs/upstream/`）**：
   - `docs/upstream/patch_3282/`：针对上游相关问题的最小修复方案与复现测试；
   - `docs/upstream/rfc_extra_rails/`：`OPENJIUWEN_EXTRA_RAILS` 环境变量扩展点 RFC，支持外部插件在不侵入宿主入口代码的前提下动态注入治理 Rail。

## 3. 实测前后对比与可验证证据索引

| 验证维度 | 传统做法 / 接入前 | 接入 AgentBisect 后（实测证据） |
| --- | --- | --- |
| **陌生仓故障定位** | 人工翻日志或被动 LLM 总结，难以区分状态缓存污染与逻辑错误 | 3 个脚本生成的零导入样例覆盖状态漂移、波动和正常对照。仅状态漂移样例用预设判据进行提交二分（`evidence/P2/blind_summary.json`） |
| **随机波动防误判** | 单次跑过即放行，容易被 LLM 随机性误导 | 精确 `pass^k` 统计标定，`2/3` 波动（$\text{pass}^2 = 1/3$）自动触发 `flaky` 并强制 `hold` |
| **自演进防退化** | 仅靠人工在 `priority=89` 肉眼审批，易放过偷懒/过拟合或含密钥写入 | `priority=88` 隔离门禁检查过拟合与密钥泄露写入，合法改进附带确定性回执放行（`evidence/P2/evolution_gate_e2e.json`） |
| **外发副作用与隐私合规** | 测试误触外发或证据包夹带本机路径/密钥 | Shadow 护栏真实外发 `0` 次；自动脱敏卫士输出 `0` 高危残留回执（`evidence/P2/sanitize_receipt.json`）与双击即看离线证据页（`evidence/P2/blind_incident.html`） |
