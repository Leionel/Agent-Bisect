# Flight Recorder 插件（飞行记录与反事实审计）

面向 `openJiuwen-ai/agent-plugin` 规范的无侵入可观测、自演进门禁与反事实审计插件（`package_type: "plugin"`）。

## English

Non-intrusive execution tracing, self-evolution gating, delivery/SQLite inspection tools, and counterfactual auditing skills for openJiuwen agents. All optional `agentbisect` imports are loaded lazily and degrade gracefully (`success=false` with installation hint) when the dependency is absent.

## 前置依赖与优雅降级

```powershell
# 运行录制 Rail 与 3 个检测 Tool 所需
pip install "agentbisect[openjiuwen]"

# 如需配合 mcp-server-audit / patch-verify-and-guard 两个技能执行 9 工具闭环审计，请同时配置 agentbisect-mcp
pip install "agentbisect[mcp]"
```

- **import 期零副作用**：所有 `tools/` 与 `rails/` 不在模块顶层导入 `agentbisect`，不联网、不起子进程、不写文件系统。
- **缺依赖降级**：未安装 `agentbisect` 时，插件可正常加载与实例化；Tool 调用返回 `{"success": false, "error": "..."}`，不会崩溃；`FlightEvolutionGateRail.verify_pending` 返回 `allow_write: false`（`missing_dependency:agentbisect`）。

## 环境变量

- `FLIGHT_RECORDER=0`：一键关闭轨迹录制（零副作用）。
- `FLIGHT_RECORDER_DIR=<path>`：自定义 `RunStore` 落盘目录（默认 `~/.agentbisect/flight-recorder`）。
- `FLIGHT_RECORDER_WORKSPACE=<path>`：无活跃会话工作区时指定 `FlightRecorderRail` 快照根目录。
- `EVOLUTION_GATE=0`：一键关闭自演进门禁。
- `EVOLUTION_GATE_WORKSPACE=<path>`：无活跃会话工作区时指定 `FlightEvolutionGateRail` 工作区根目录。

## 内置组件

- **2 Rails**：
  - `FlightRecorderRail`（`priority=100`）：复用 `AgentBisectRail`，落盘 `run.json`、`events.jsonl` 与工作区文件差分。
  - `FlightEvolutionGateRail`（`priority=88`）：在官方 `EvolutionInterruptRail`（`priority=89`）放行后，对拟写入的 `SKILL.md` 做密钥/空内容/可选回归用例门禁校验。
- **3 Tools**：
  - `RecorderDiffRunsTool`：对比两次 `RunStore` 运行记录，定位首次行为分叉与文件差分。
  - `RecorderCheckDeliveryTool`：外发前递归检查 `.pptx`/`.xlsx`/`.docx`/`.zip` 的批注、隐藏表、嵌套附件与敏感模式。
  - `RecorderSqliteReadbackTool`：只读核对本地 SQLite 文件的表行数与内容摘要。
- **3 Skills**：
  - `skills/flight-recorder/SKILL.md`：录制、对比与一键熔断操作指南。
  - `skills/mcp-server-audit/SKILL.md`：面向任意 Python MCP Server 的 4 类静默缺陷反事实审计 SOP（搭配 `agentbisect-mcp` 使用）。
  - `skills/patch-verify-and-guard/SKILL.md`：交付前补丁双副本对撞验真与持续回归守护 SOP（搭配 `agentbisect-mcp` 使用）。

## 安全与规范

- 写入路径仅来自入参、`get_workspace()` 或用户显式配置的环境变量，绝不使用 `Path.cwd()`。
- 零密钥入库，支持 `python scripts/validate.py --only flight-recorder --require-hot-load` 三层校验。
